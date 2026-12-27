# -*- coding: utf-8 -*-
"""#306 : liaison operation d'ecriture -> (methode, chemin) ; refus avant reseau, audite."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
import reprise_gh

REPO = 'o/r'
# Pour chaque operation d'ecriture : un appel conforme et un appel d'une autre operation.
CASES = {
    'issue.comment': (('POST', '/repos/o/r/issues/3/comments'), ('POST', '/repos/o/r/pulls')),
    'issue.create': (('POST', '/repos/o/r/issues'), ('POST', '/repos/o/r/issues/3/comments')),
    'issue.close': (('PATCH', '/repos/o/r/issues/3'), ('POST', '/repos/o/r/issues/3/comments')),
    'pull.create': (('POST', '/repos/o/r/pulls'), ('PUT', '/repos/o/r/pulls/3/merge')),
    'pull.review': (('POST', '/repos/o/r/issues/3/comments'), ('PUT', '/repos/o/r/pulls/3/merge')),
    'pull.merge': (('PUT', '/repos/o/r/pulls/3/merge'), ('POST', '/repos/o/r/pulls')),
    # #299 L2.
    'issue.label': (('POST', '/repos/o/r/issues/3/labels'), ('POST', '/repos/o/r/issues/0/labels')),
    'issue.branch': (('POST', '/graphql'), ('POST', '/repos/o/r/issues/3/labels')),
    # #764.
    'ci.rerun_failed': (('POST', '/repos/o/r/actions/runs/3/rerun-failed-jobs'),
                        ('POST', '/repos/o/r/actions/runs/3/rerun')),
}
# Corps admis par les gardes propres a l'operation (_label_refusal, _graphql_refusal).
BODIES = {
    'issue.close': {'state': 'closed', 'state_reason': 'completed'},
    'issue.label': {'labels': ['agent:x']},
    'issue.branch': {'query': reprise_gh.GRAPHQL_LINKED_BRANCHES, 'variables': {}},
    'ci.rerun_failed': None,
}


class _Response(object):
    status = 201

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, size=-1):
        return b'{}'


class OpPathTableTest(unittest.TestCase):
    def test_chaque_operation_d_ecriture_a_une_entree(self):
        writes = set(reprise_gh.OPERATIONS) - {'read', 'api.raw'}
        self.assertEqual(writes, set(reprise_gh.OP_PATHS))
        self.assertEqual(set(CASES), {op for op, entries in reprise_gh.OP_PATHS.items() if entries})

    def test_matches(self):
        for op, (good, bad) in CASES.items():
            with self.subTest(op=op):
                self.assertEqual(reprise_gh.op_path_matches(op, good[0], good[1], REPO), (True, None))
                self.assertEqual(reprise_gh.op_path_matches(op, bad[0], bad[1], REPO),
                                 (False, 'path_op_mismatch'))

    def test_variantes_refusees(self):
        m = reprise_gh.op_path_matches
        for method, path in (('POST', '/repos/o/r/issues/3/comments/'),
                             ('POST', '/repos/o/r/issues/3/comments?x=1'),
                             ('POST', '/repos/o/r/issues/0/comments'),
                             ('POST', '/repos/o/r/issues/3/comments/9'),
                             ('POST', '/repos/o/../issues/3/comments'),
                             ('POST', '/repos/o/r%2Fx/issues/3/comments'),
                             ('PATCH', '/repos/o/r/issues/3/comments'),
                             ('POST', '/repos/o/r/labels'), ('DELETE', '/repos/o/r')):
            with self.subTest(method=method, path=path):
                self.assertFalse(m('issue.comment', method, path, REPO)[0])
        self.assertEqual(m('issue.comment', 'POST', '/repos/x/y/issues/3/comments', REPO),
                         (False, 'path_repo_mismatch'))
        self.assertEqual(m('issue.comment', 'POST', '/repos/O/R/issues/3/comments', REPO), (True, None))
        self.assertEqual(m('ci.sweep', 'POST', '/repos/o/r/issues', REPO), (False, 'path_op_mismatch'))
        self.assertEqual(m('repo.delete', 'DELETE', '/repos/o/r', REPO), (False, 'path_op_unmapped'))
        # #299 L2 : retrait nominatif agent:/work: seulement ; issue.claim sans chemin propre.
        self.assertEqual(m('issue.label', 'DELETE', '/repos/o/r/issues/3/labels/work:active', REPO), (True, None))
        for path in ('/repos/o/r/issues/3/labels', '/repos/o/r/issues/3/labels/bug',
                     '/repos/x/y/issues/3/labels/agent:x'):
            with self.subTest(path=path):
                self.assertFalse(m('issue.label', 'DELETE', path, REPO)[0])
        self.assertEqual(m('issue.branch', 'POST', '/graphql?x=1', REPO), (False, 'path_op_mismatch'))
        self.assertEqual(m('issue.claim', 'POST', '/repos/o/r/issues/3/labels', REPO), (False, 'path_op_mismatch'))
        self.assertEqual(m('issue.close', 'PATCH', '/repos/o/r/issues/3', REPO), (True, None))
        self.assertEqual(m('issue.close', 'PATCH', '/repos/o/r/issues/3/comments', REPO), (False, 'path_op_mismatch'))
        self.assertEqual(reprise_gh._close_issue_refusal('issue.close', '/repos/o/r/issues/3',
                                                         {'state': 'closed', 'title': 'x'}), 'close_body')
        self.assertEqual(reprise_gh._close_issue_refusal('issue.close', '/repos/o/r/issues/3',
                                                         {'state': 'open'}), 'close_body')
        self.assertEqual(reprise_gh._close_issue_refusal('issue.close', '/repos/o/r/issues/3',
                                                         {'state': 'closed', 'state_reason': 'dup'}), 'close_reason')


class OpPathRequestTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.policy = os.path.join(self.dir, 'gh-policy.json')
        self.audit = os.path.join(self.dir, 'gh-audit.jsonl')
        policy = reprise_gh.default_policy()
        # Fusion autorisee directement : on teste la liaison chemin, pas la regle de revue.
        policy['rules'] = [dict(r, decision='allow') if r['op'] == 'pull.merge' else r
                           for r in policy['rules']]
        reprise_gh.save_policy(reprise_gh.validate_policy(policy), self.policy)

    def request(self, op, method, path, repo=REPO):
        return reprise_gh.request('autoclaw', method, path, BODIES.get(op, {'body': 'x'}), op=op, repo=repo,
                                  auth='ok',
                                  token_id='0123456789abcdef', policy_path=self.policy,
                                  audit_path=self.audit, token_provider=lambda: 'SECRET')

    def lines(self):
        with open(self.audit, encoding='utf-8') as handle:
            return [json.loads(x) for x in handle if x.strip()]

    def test_conforme_passe_autre_operation_refusee_et_auditee(self):
        for op, (good, bad) in CASES.items():
            with self.subTest(op=op):
                with mock.patch.object(reprise_gh.urllib.request, 'urlopen',
                                       return_value=_Response()) as fake:
                    self.assertEqual(self.request(op, *good)[0], 201)
                    self.assertEqual(fake.call_count, 1)
                    with self.assertRaisesRegex(reprise_gh.GhError, 'path_op_mismatch'):
                        self.request(op, *bad)
                    self.assertEqual(fake.call_count, 1)
                last = self.lines()[-1]
                self.assertEqual((last['op'], last['status'], last['decision'], last['reason']),
                                 (op, 'refused', 'deny', 'path_op_mismatch'))
                self.assertEqual(last['path'], bad[1])
        self.assertNotIn('SECRET', json.dumps(self.lines()))

    def test_depot_different_inconnue_et_ci_sweep_refuses_sans_reseau(self):
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen') as fake:
            with self.assertRaisesRegex(reprise_gh.GhError, 'path_repo_mismatch'):
                self.request('issue.comment', 'POST', '/repos/x/y/issues/3/comments')
            with self.assertRaisesRegex(reprise_gh.GhError, 'path_op_mismatch'):
                self.request('ci.sweep', 'POST', '/repos/o/r/issues')
            with self.assertRaises(reprise_gh.GhError):
                self.request('repo.delete', 'DELETE', '/repos/o/r')
        fake.assert_not_called()
        self.assertEqual([x['reason'] for x in self.lines()],
                         ['path_repo_mismatch', 'path_op_mismatch', 'unknown_op'])

    def test_lecture_et_api_raw_inchanges(self):
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', return_value=_Response()):
            status, _ = reprise_gh.request('autoclaw', 'GET', '/repos/o/r/pulls/3', op='read',
                                           policy_path=self.policy, audit_path=self.audit,
                                           token_provider=lambda: 'SECRET')
        self.assertEqual(status, 201)
        self.assertEqual(reprise_gh.op_path_matches('api.raw', 'DELETE', '/anything'), (True, None))


if __name__ == '__main__':
    unittest.main()
