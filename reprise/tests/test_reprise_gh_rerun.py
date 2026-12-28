# -*- coding: utf-8 -*-
"""#764 : ci.rerun_failed bornee (PR ouverte, head courant, une seule relance) ; sans reseau."""

import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
import reprise_gh
import reprise_gh_mcp
import reprise_gh_pulls

SHA = 'a' * 40
RUN_PATH = '/repos/o/r/actions/runs/11'
POST_PATH = RUN_PATH + '/rerun-failed-jobs'


class _Response(object):
    def __init__(self, payload, status=200):
        self._raw = json.dumps(payload).encode('utf-8')
        self.status = status

    def read(self, size=-1):
        return self._raw if size < 0 else self._raw[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _GitHub(object):
    def __init__(self):
        self.run = {'id': 11, 'head_sha': SHA, 'status': 'completed', 'conclusion': 'failure',
                    'pull_requests': [{'number': 5}]}
        self.pull = {'state': 'open', 'merged': False,
                     'head': {'sha': SHA, 'ref': 'work/7', 'repo': {'full_name': 'o/r'}},
                     'base': {'ref': 'dev', 'repo': {'full_name': 'o/r'}}}
        self.jobs = [{'conclusion': 'success'}, {'conclusion': 'failure'}]
        self.post_error = None
        self.posts = []

    def __call__(self, req, timeout):
        path = req.full_url.split('api.github.com', 1)[1]
        if req.get_method() == 'POST':
            self.posts.append((path, req.data))
            if self.post_error is not None:
                raise self.post_error
            return _Response({}, 201)
        if path == RUN_PATH:
            return _Response(self.run)
        if path.startswith(RUN_PATH + '/jobs?'):
            return _Response({'jobs': self.jobs})
        if path == '/repos/o/r/pulls/5':
            return _Response(self.pull)
        raise AssertionError(path)


def _http_error(code):
    return urllib.error.HTTPError('https://api.github.com' + POST_PATH, code, 'x', {}, None)


class RerunTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = os.path.realpath(temp.name)
        self.policy = os.path.join(self.dir, 'gh-policy.json')
        self.audit = os.path.join(self.dir, 'gh-audit.jsonl')
        self.state = os.path.join(self.dir, 'gh-state.sqlite')
        reprise_gh.save_policy(reprise_gh.default_policy(), self.policy)
        self.github = _GitHub()
        patcher = mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.github)
        patcher.start()
        self.addCleanup(patcher.stop)

    def rerun(self, actor='autoclaw', auth='ok', **extra):
        store = reprise_gh_pulls.ReviewStore(self.state)
        try:
            return reprise_gh_pulls.rerun_failed(
                reprise_gh_pulls.identity(actor, actor, auth, 'tid'), store, 'o/r', 11,
                policy_path=self.policy, audit_path=self.audit, token_provider=lambda: 'SECRET', **extra)
        finally:
            store.close()

    def lines(self):
        with open(self.audit, encoding='utf-8') as handle:
            return [json.loads(x) for x in handle if x.strip()]

    def refused(self, reason, **kwargs):
        before = len(self.github.posts)
        with self.assertRaisesRegex(reprise_gh.GhError, reason):
            self.rerun(**kwargs)
        self.assertEqual(len(self.github.posts), before)
        self.assertEqual((self.lines()[-1]['reason'], self.lines()[-1]['status']), (reason, 'refused'))

    def test_nominal_sans_corps_audite(self):
        self.assertEqual(self.rerun(), {'status': 201, 'run_id': 11, 'head_sha': SHA, 'number': 5})
        self.assertEqual(self.github.posts, [(POST_PATH, None)])
        line = self.lines()[-1]
        self.assertEqual({k: line[k] for k in ('actor', 'token_id', 'op', 'run_id', 'head_sha',
                                               'decision', 'status')},
                         {'actor': 'autoclaw', 'token_id': 'tid', 'op': 'ci.rerun_failed', 'run_id': 11,
                          'head_sha': SHA, 'decision': 'allow', 'status': 201})
        self.assertNotIn('SECRET', json.dumps(self.lines()))

    def test_plafond_persiste_entre_acteurs(self):
        self.rerun()
        self.refused('rerun_limit')
        self.refused('rerun_limit', actor='dsh-desktop')

    def test_etats_du_run(self):
        for reason, change in (('run_green', {'conclusion': 'success'}),
                               ('run_active', {'status': 'queued', 'conclusion': None}),
                               ('run_active', {'status': 'in_progress', 'conclusion': None}),
                               ('run_without_pr', {'pull_requests': []})):
            with self.subTest(change=change):
                original = dict(self.github.run)
                self.github.run.update(change)
                self.refused(reason)
                self.github.run = original
        self.github.jobs = [{'conclusion': 'success'}, {'conclusion': 'skipped'}]
        self.refused('no_failed_job')

    def test_etats_de_la_pr(self):
        for reason, change in (('pr_not_open', {'state': 'closed'}),
                               ('stale_head_sha', {'head': {'sha': 'b' * 40}}),
                               ('base_not_allowed', {'base': {'ref': 'main'}})):
            with self.subTest(reason=reason):
                original = dict(self.github.pull)
                self.github.pull.update(change)
                self.refused(reason)
                self.github.pull = original
        self.refused('pr_not_taken_issue', head_ref='work/8')

    def test_politique_veto_et_jeton(self):
        self.refused('auth_revoked', auth='revoked')
        policy = reprise_gh.default_policy()
        policy['deny_actors'] = ['autoclaw']
        reprise_gh.save_policy(policy, self.policy)
        self.refused('deny_actor')
        policy['deny_actors'] = []
        policy['rules'].append({'id': 'r', 'op': 'ci.rerun_failed', 'decision': 'review_required'})
        reprise_gh.save_policy(policy, self.policy)
        self.refused('review_required')

    def test_resultat_incertain_reste_compte(self):
        for index, error in enumerate((urllib.error.URLError('coupure'), _http_error(502))):
            with self.subTest(error=error):
                self.state = os.path.join(self.dir, 'state-%d.sqlite' % index)
                self.github.post_error = error
                with self.assertRaisesRegex(reprise_gh.GhError, 'incertain'):
                    self.rerun()
                self.github.post_error = None
                self.refused('rerun_limit')

    def test_refus_github_ne_consomme_pas(self):
        self.github.post_error = _http_error(403)
        with self.assertRaisesRegex(reprise_gh.GhError, 'HTTP 403'):
            self.rerun()
        self.github.post_error = None
        self.assertEqual(self.rerun()['status'], 201)

    def test_chemins_et_corps_refuses_par_le_coeur(self):
        for path, body, reason in ((RUN_PATH + '/rerun', None, 'path_op_mismatch'),
                                   ('/repos/o/r/actions/workflows/1/dispatches', None, 'path_op_mismatch'),
                                   (POST_PATH, {'inputs': {}}, 'rerun_body')):
            with self.subTest(path=path):
                with self.assertRaises(reprise_gh.GhError):
                    reprise_gh.request('autoclaw', 'POST', path, body, op='ci.rerun_failed', repo='o/r',
                                       auth='ok', policy_path=self.policy, audit_path=self.audit,
                                       token_provider=lambda: 'SECRET')
                self.assertEqual(self.lines()[-1]['reason'], reason)
        self.assertEqual(self.github.posts, [])

    def server(self, actor):
        patcher = mock.patch('reprise_gh_actors.verify', return_value=('ok', actor, 'tid', actor))
        patcher.start()
        self.addCleanup(patcher.stop)
        return reprise_gh_mcp.GhServer(actor, allow_write=True, policy_path=self.policy, audit_path=self.audit,
                                       token_provider=lambda: 'SECRET', token='rgh_x', repo='o/r',
                                       workspace=self.dir, reviews_path=self.state,
                                       work_path=os.path.join(self.dir, 'work.sqlite'))

    def test_outil_mcp(self):
        server = self.server('autoclaw')
        tool = next(t for t in server.tools() if t['name'] == 'reprise_gh_rerun_failed')
        self.assertEqual(sorted(tool['inputSchema']['properties']), ['repo', 'run_id'])
        self.assertFalse(tool['inputSchema']['additionalProperties'])
        for bad in ({'repo': 'o/r', 'run_id': True}, {'repo': 'o/r', 'run_id': 11, 'inputs': {}}):
            self.assertTrue(server.call('reprise_gh_rerun_failed', bad)['isError'])
        self.assertEqual(self.github.posts, [])
        self.assertFalse(server.call('reprise_gh_rerun_failed', {'repo': 'o/r', 'run_id': 11})['isError'])
        self.assertEqual(len(self.github.posts), 1)

    def test_acteur_confine_a_son_depot_et_sa_pr(self):
        server = self.server('claude-code-worker')
        call = lambda repo: server.call('reprise_gh_rerun_failed', {'repo': repo, 'run_id': 11})
        with mock.patch('reprise_issue_save.active_issue', return_value={'number': 7, 'branch': 'work/8'}):
            self.assertTrue(call('o/x')['isError'])
            self.assertTrue(call('o/r')['isError'])
        self.assertEqual(self.github.posts, [])
        with mock.patch('reprise_issue_save.active_issue', return_value={'number': 7, 'branch': 'work/7'}):
            self.assertFalse(call('o/r')['isError'])
        self.assertEqual(len(self.github.posts), 1)


if __name__ == '__main__':
    unittest.main()
