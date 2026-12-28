# -*- coding: utf-8 -*-
"""Tests de l'operation typee issue.claim du service gh (#299 L2) : politique,
audit sans secret, liste blanche GraphQL, idempotence labels et branche liee."""

import io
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

REPO = 'o/r'
TOKEN = 'ghp_SECRET_TOKEN_299'
NODE = 'I_kwDOissue299'
SHA = 'a' * 40


class _Resp(object):
    def __init__(self, payload, status=200):
        self._raw = b'' if payload is None else json.dumps(payload).encode('utf-8')
        self.status = status

    def read(self, size=-1):
        return self._raw if size < 0 else self._raw[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeGitHub(object):
    """Transport HTTP simule : etat minimal d'une issue (labels, branches liees)."""

    def __init__(self, labels=(), linked=(), refs=('dev',), comments=()):
        self.labels = list(labels)
        self.linked = list(linked)
        self.refs = list(refs)
        self.comments = list(comments)
        self.fail_comment = 0
        self.calls = []

    def __call__(self, req, timeout=None):
        method, url = req.get_method(), req.full_url
        path = url.split('api.github.com', 1)[1]
        body = json.loads(req.data.decode('utf-8')) if req.data else None
        self.calls.append((method, path, body))
        if method == 'GET' and path == '/repos/o/r/issues/299':
            return _Resp({'node_id': NODE, 'labels': [{'name': x} for x in self.labels]})
        if method == 'POST' and path == '/repos/o/r/issues/299/labels':
            for name in body['labels']:
                if name not in self.labels:
                    self.labels.append(name)
            return _Resp([{'name': x} for x in self.labels])
        if method == 'DELETE' and path.startswith('/repos/o/r/issues/299/labels/'):
            name = path.rsplit('/', 1)[1]
            if name not in self.labels:
                raise urllib.error.HTTPError(url, 404, 'Not Found', {}, io.BytesIO(b'{"message":"Label does not exist"}'))
            self.labels.remove(name)
            return _Resp([{'name': x} for x in self.labels])
        if method == 'GET' and path.startswith('/repos/o/r/git/ref/heads/'):
            name = path[len('/repos/o/r/git/ref/heads/'):]
            if name not in self.refs + self.linked:
                raise urllib.error.HTTPError(url, 404, 'Not Found', {}, io.BytesIO(b'{"message":"Not Found"}'))
            return _Resp({'ref': 'refs/heads/' + name, 'object': {'sha': SHA}})
        if method == 'GET' and path == '/repos/o/r/issues/299/comments?per_page=100':
            return _Resp([{'body': x} for x in self.comments])
        if method == 'POST' and path == '/graphql':
            if body['query'] == reprise_gh.GRAPHQL_LINKED_BRANCHES:
                return _Resp({'data': {'node': {'linkedBranches': {'nodes': [
                    {'id': 'LB%d' % i, 'ref': {'name': n}} for i, n in enumerate(self.linked)]}}}})
            if body['query'] == reprise_gh.GRAPHQL_CREATE_LINKED_BRANCH:
                name = body['variables']['name']
                if name in self.linked:
                    return _Resp({'errors': [{'message': 'Name already exists on this repository'}]})
                self.linked.append(name)
                return _Resp({'data': {'createLinkedBranch': {'linkedBranch': {'id': 'LBnew', 'ref': {'name': name}}}}})
        if method == 'POST' and path == '/repos/o/r/issues/299/comments':
            if self.fail_comment:
                self.fail_comment -= 1
                raise urllib.error.HTTPError(url, 502, 'Bad Gateway', {}, io.BytesIO(b'{}'))
            self.comments.append(body['body'])
            return _Resp({'html_url': 'https://github.com/o/r/issues/299#c1'}, 201)
        raise AssertionError('appel inattendu %s %s' % (method, path))

    def writes(self):
        return [c for c in self.calls if c[0] != 'GET' and not (
            c[1] == '/graphql' and c[2]['query'] == reprise_gh.GRAPHQL_LINKED_BRANCHES)]


class ClaimBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.policy = os.path.join(self.dir, 'gh-policy.json')
        self.audit = os.path.join(self.dir, 'gh-audit.jsonl')
        reprise_gh.save_policy(reprise_gh.default_policy(), self.policy)

    def kw(self, auth='ok'):
        return {'policy_path': self.policy, 'audit_path': self.audit, 'auth': auth,
                'token_id': 'tid-1', 'token_provider': lambda: TOKEN}

    def lines(self):
        if not os.path.exists(self.audit):
            return []
        with open(self.audit, encoding='utf-8') as handle:
            return [json.loads(x) for x in handle.read().splitlines() if x.strip()]

    def raw_audit(self):
        with open(self.audit, encoding='utf-8') as handle:
            return handle.read()

    def run_with(self, fake, func, *args, **extra):
        kwargs = self.kw(extra.pop('auth', 'ok'))
        kwargs.update(extra)
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', fake):
            return func(*args, **kwargs)


class ClaimPolicyTest(ClaimBase):
    def test_operations_declarees_et_couvertes_par_issue_etoile(self):
        policy = reprise_gh.load_policy(self.policy)
        for op in ('issue.claim', 'issue.label', 'issue.branch'):
            self.assertIn(op, reprise_gh.OPERATIONS)
            self.assertEqual(reprise_gh.decide(policy, 'claude', op, REPO, 'ok'),
                             ('allow', 'rule', 'default-issue'))
            self.assertEqual(reprise_gh.decide(policy, 'claude', op, REPO, 'missing')[:2],
                             ('deny', 'auth_missing'))

    def test_claim_complet_ok(self):
        fake = FakeGitHub(labels=['work:available', 'bug'])
        result = self.run_with(fake, reprise_gh.claim_issue, 'claude', REPO, 299, 'claude', 'claude/299-l2')
        self.assertEqual(result['status'], 'claimed')
        self.assertEqual(result['labels']['added'], ['agent:claude', 'work:active'])
        self.assertEqual(result['removed'], {'work:available': 'removed'})
        self.assertEqual(result['branch'], {'branch': 'claude/299-l2', 'status': 'created', 'oid': SHA})
        self.assertEqual(sorted(fake.labels), ['agent:claude', 'bug', 'work:active'])
        create = [c for c in fake.calls if c[1] == '/graphql'
                  and c[2]['query'] == reprise_gh.GRAPHQL_CREATE_LINKED_BRANCH][0]
        self.assertEqual(create[2]['variables'], {'issueId': NODE, 'oid': SHA, 'name': 'claude/299-l2'})
        posted = [c for c in fake.calls if c[1].endswith('/comments')][0][2]['body']
        self.assertTrue(posted.startswith('<!-- agent-claim: claude '))
        self.assertIn('branch=claude/299-l2 -->', posted)
        ops = {x['op'] for x in self.lines()}
        self.assertTrue({'read', 'issue.label', 'issue.branch', 'issue.comment', 'issue.claim'} <= ops)
        self.assertEqual(self.lines()[-1]['method'], 'CLAIM')

    def test_jeton_absent_refuse_sans_reseau(self):
        fake = FakeGitHub()
        for auth in ('missing', 'invalid', 'revoked', None):
            with self.assertRaises(reprise_gh.GhError):
                self.run_with(fake, reprise_gh.claim_issue, 'claude', REPO, 299, 'claude', 'claude/299-l2',
                              auth=auth)
        self.assertEqual(fake.calls, [])
        refused = self.lines()
        self.assertEqual(len(refused), 4)
        self.assertTrue(all(x['status'] == 'refused' and x['decision'] == 'deny'
                            and x['op'] == 'issue.claim' for x in refused))

    def test_label_hors_prefixe_refuse_et_audite(self):
        fake = FakeGitHub()
        for label in ('bug', 'agentclaude', 'priority:high', 'agent:', 'work:a b', 'agent:x/../y'):
            with self.assertRaises(reprise_gh.GhError):
                self.run_with(fake, reprise_gh.add_labels, 'claude', REPO, 299, ['agent:claude', label])
        with self.assertRaises(reprise_gh.GhError):
            self.run_with(fake, reprise_gh.remove_label, 'claude', REPO, 299, 'bug')
        self.assertEqual(fake.calls, [])
        self.assertTrue(all(x['reason'] == 'label_prefix' for x in self.lines()))

    def test_request_direct_issue_label_hors_prefixe_refuse(self):
        fake = FakeGitHub()
        cases = [('POST', '/repos/o/r/issues/299/labels', {'labels': ['bug']}),
                 ('DELETE', '/repos/o/r/issues/299/labels/bug', None),
                 ('POST', '/repos/o/r/labels', {'name': 'agent:x'}),
                 ('POST', '/repos/o/r/issues/299/labels', {'labels': ['agent:x'], 'extra': 1})]
        for method, path, body in cases:
            with self.assertRaises(reprise_gh.GhError):
                self.run_with(fake, reprise_gh.request, 'claude', method, path, body, op='issue.label')
        self.assertEqual(fake.calls, [])
        self.assertEqual([x['reason'] for x in self.lines()],
                         ['label_prefix', 'label_prefix', 'label_path', 'label_body'])

    def test_autre_reservation_refusee_sauf_takeover(self):
        fake = FakeGitHub(labels=['agent:codex', 'work:active'])
        with self.assertRaises(reprise_gh.GhError):
            self.run_with(fake, reprise_gh.claim_issue, 'claude', REPO, 299, 'claude', 'claude/299-l2')
        self.assertEqual(fake.writes(), [])
        self.assertEqual(self.lines()[-1]['reason'], 'claimed_by_other')
        result = self.run_with(fake, reprise_gh.claim_issue, 'claude', REPO, 299, 'claude', 'claude/299-l2',
                               takeover=True)
        self.assertEqual(result['removed'], {'agent:codex': 'removed'})
        self.assertEqual(sorted(fake.labels), ['agent:claude', 'work:active'])


class ClaimAuditTest(ClaimBase):
    def test_audit_sans_secret_ni_corps(self):
        fake = FakeGitHub()
        self.run_with(fake, reprise_gh.claim_issue, 'claude', REPO, 299, 'claude', 'claude/299-l2',
                      body_text='corps-prive-299')
        raw = self.raw_audit()
        self.assertNotIn(TOKEN, raw)
        self.assertNotIn('corps-prive-299', raw)
        self.assertNotIn('createLinkedBranch', raw)
        self.assertNotIn(NODE, raw)
        for line in self.lines():
            self.assertEqual(line['actor'], 'claude')
            self.assertEqual(line['token_id'], 'tid-1')
            self.assertIn('decision', line)


class GraphqlAllowlistTest(ClaimBase):
    def refused(self, op, body, actor='claude', auth='ok', method='POST', path='/graphql'):
        fake = FakeGitHub()
        with self.assertRaises(reprise_gh.GhError):
            self.run_with(fake, reprise_gh.request, actor, method, path, body, op=op, auth=auth)
        self.assertEqual(fake.calls, [])
        return self.lines()[-1]['reason']

    def test_autre_mutation_refusee_sous_issue_branch(self):
        for query in ('mutation { mergePullRequest(input: {pullRequestId: "x"}) { clientMutationId } }',
                      'mutation { createRef(input: {repositoryId: "x", name: "refs/heads/y", oid: "z"}) { ref { id } } }',
                      reprise_gh.GRAPHQL_CREATE_LINKED_BRANCH + ' mutation { deleteRef }',
                      ' ' + reprise_gh.GRAPHQL_CREATE_LINKED_BRANCH):
            self.assertEqual(self.refused('issue.branch', {'query': query}), 'graphql_not_allowlisted')

    def test_corps_hors_forme_refuse(self):
        doc = reprise_gh.GRAPHQL_CREATE_LINKED_BRANCH
        self.assertEqual(self.refused('issue.branch', {'query': doc, 'operationName': 'x'}),
                         'graphql_not_allowlisted')
        self.assertEqual(self.refused('issue.branch', {'query': doc, 'variables': 'x'}),
                         'graphql_not_allowlisted')
        self.assertEqual(self.refused('issue.branch', {'query': doc}, path='/graphql?x=1'),
                         'graphql_not_allowlisted')

    def test_document_liste_blanche_refuse_hors_issue_branch(self):
        doc = reprise_gh.GRAPHQL_CREATE_LINKED_BRANCH
        self.assertEqual(self.refused('issue.comment', {'query': doc}), 'graphql_not_allowlisted')
        self.assertEqual(self.refused('issue.claim', {'query': doc}), 'graphql_not_allowlisted')
        self.assertEqual(self.refused('read', None, method='GET'), 'graphql_not_allowlisted')
        # api.raw reste refuse sur /graphql meme avec le texte de la liste blanche.
        self.assertEqual(self.refused('api.raw', {'query': doc}, actor='operator', auth='tty'),
                         'merge_via_api_raw')

    def test_liste_blanche_acceptee(self):
        fake = FakeGitHub(linked=['claude/299-l2'])
        self.assertEqual(self.run_with(fake, reprise_gh.linked_branches, 'claude', REPO, NODE), ['claude/299-l2'])

    def test_erreur_graphql_levee_et_auditee(self):
        fake = FakeGitHub()
        fake.linked = []

        def broken(req, timeout=None):
            return _Resp({'errors': [{'message': 'Something went wrong'}]})

        with self.assertRaises(reprise_gh.GhError):
            self.run_with(broken, reprise_gh.linked_branches, 'claude', REPO, NODE)
        self.assertEqual(self.lines()[-1]['reason'], 'graphql_error')


class ClaimIdempotenceTest(ClaimBase):
    def test_label_deja_present_sans_ecriture(self):
        fake = FakeGitHub(labels=['agent:claude'])
        result = self.run_with(fake, reprise_gh.add_labels, 'claude', REPO, 299, ['agent:claude', 'work:active'])
        self.assertEqual(result, {'added': ['work:active'], 'already': ['agent:claude']})
        result = self.run_with(fake, reprise_gh.add_labels, 'claude', REPO, 299, ['agent:claude', 'work:active'])
        self.assertEqual(result, {'added': [], 'already': ['agent:claude', 'work:active']})
        self.assertEqual(len([c for c in fake.calls if c[0] == 'POST']), 1)

    def test_retrait_label_absent_already(self):
        fake = FakeGitHub()
        self.assertEqual(self.run_with(fake, reprise_gh.remove_label, 'claude', REPO, 299, 'work:available'),
                         'already')

    def test_branche_liee_existante_already(self):
        fake = FakeGitHub(linked=['claude/299-l2'])
        result = self.run_with(fake, reprise_gh.link_branch, 'claude', REPO, 299, 'claude/299-l2')
        self.assertEqual(result, {'branch': 'claude/299-l2', 'status': 'already'})
        self.assertFalse(any(c[1] == '/graphql' and c[2]['query'] == reprise_gh.GRAPHQL_CREATE_LINKED_BRANCH
                             for c in fake.calls))

    def test_branche_homonyme_non_liee_signalee_sans_ecriture(self):
        fake = FakeGitHub(refs=['dev', 'claude/299-l2'])
        result = self.run_with(fake, reprise_gh.link_branch, 'claude', REPO, 299, 'claude/299-l2')
        self.assertEqual(result, {'branch': 'claude/299-l2', 'status': 'exists_unlinked'})
        self.assertEqual(fake.writes(), [])

    def test_mutation_en_conflit_erreur_explicite(self):
        fake = FakeGitHub()
        original = fake.__call__

        def conflict(req, timeout=None):
            body = json.loads(req.data.decode('utf-8')) if req.data else None
            if body and body.get('query') == reprise_gh.GRAPHQL_CREATE_LINKED_BRANCH:
                return _Resp({'errors': [{'message': 'Name already exists on this repository'}]})
            return original(req, timeout)

        with self.assertRaises(reprise_gh.GhError) as ctx:
            self.run_with(conflict, reprise_gh.link_branch, 'claude', REPO, 299, 'claude/299-l2')
        self.assertIn('already exists', str(ctx.exception))

    def test_claim_rejoue_already_sans_commentaire_double(self):
        fake = FakeGitHub()
        self.run_with(fake, reprise_gh.claim_issue, 'claude', REPO, 299, 'claude', 'claude/299-l2')
        before = len(fake.writes())
        result = self.run_with(fake, reprise_gh.claim_issue, 'claude', REPO, 299, 'claude', 'claude/299-l2')
        self.assertEqual(result['status'], 'already')
        self.assertEqual(result['branch']['status'], 'already')
        self.assertEqual(result['comment'], 'already')
        self.assertEqual(len(fake.writes()), before)
        self.assertEqual(self.lines()[-1]['claim'], 'already')

    def test_nom_de_branche_invalide_refuse(self):
        fake = FakeGitHub()
        for name in ('../x', '-x', 'a..b', 'a b', 'x/'):
            with self.assertRaises(reprise_gh.GhError):
                self.run_with(fake, reprise_gh.link_branch, 'claude', REPO, 299, name)
        self.assertEqual(fake.calls, [])


class ClaimAtomicityTest(ClaimBase):
    def test_branche_invalide_aucune_ecriture(self):
        fake = FakeGitHub(labels=['work:available'])
        for name in ('../x', 'a b'):
            with self.assertRaises(reprise_gh.GhError):
                self.run_with(fake, reprise_gh.claim_issue, 'claude', REPO, 299, 'claude', name)
        self.assertEqual(fake.writes(), [])
        self.assertEqual(fake.labels, ['work:available'])

    def test_base_illisible_aucune_ecriture(self):
        fake = FakeGitHub(labels=['work:available'], refs=[])
        with self.assertRaises(reprise_gh.GhError):
            self.run_with(fake, reprise_gh.claim_issue, 'claude', REPO, 299, 'claude', 'claude/299-l2')
        self.assertEqual(fake.writes(), [])
        self.assertEqual(fake.labels, ['work:available'])

    def test_commentaire_en_echec_puis_reprise_un_seul_marqueur(self):
        fake = FakeGitHub()
        fake.fail_comment = 1
        with self.assertRaises(reprise_gh.GhError):
            self.run_with(fake, reprise_gh.claim_issue, 'claude', REPO, 299, 'claude', 'claude/299-l2',
                          body_text='texte libre')
        self.assertEqual(fake.comments, [])
        result = self.run_with(fake, reprise_gh.claim_issue, 'claude', REPO, 299, 'claude', 'claude/299-l2',
                               body_text='texte libre')
        self.assertEqual(result['status'], 'claimed')
        self.assertEqual(result['branch']['status'], 'already')
        self.assertEqual(len(fake.comments), 1)
        self.assertTrue(fake.comments[0].startswith('<!-- agent-claim: claude '))
        self.assertTrue(fake.comments[0].endswith('\ntexte libre'))
        again = self.run_with(fake, reprise_gh.claim_issue, 'claude', REPO, 299, 'claude', 'claude/299-l2')
        self.assertEqual(again['status'], 'already')
        self.assertEqual(len(fake.comments), 1)

    def test_branche_existante_non_liee_nommee_dans_le_commentaire(self):
        fake = FakeGitHub(refs=['dev', 'claude/299-l2'])
        result = self.run_with(fake, reprise_gh.claim_issue, 'claude', REPO, 299, 'claude', 'claude/299-l2')
        self.assertEqual(result['branch']['status'], 'exists_unlinked')
        self.assertIn('branche existante non liée', fake.comments[0])
        self.assertFalse(any(c[1] == '/graphql' and c[2]['query'] == reprise_gh.GRAPHQL_CREATE_LINKED_BRANCH
                             for c in fake.calls))

    def test_chemin_encode_ou_relatif_refuse_en_ecriture(self):
        fake = FakeGitHub()
        bad = {'query': 'mutation { mergePullRequest(input: {pullRequestId: "x"}) { clientMutationId } }'}
        for path in ('/%67raphql', '/x/../graphql', '/repos/o/r/./graphql'):
            with self.assertRaises(reprise_gh.GhError):
                self.run_with(fake, reprise_gh.request, 'claude', 'POST', path, bad, op='issue.comment')
        self.assertEqual(fake.calls, [])
        self.assertEqual({x['reason'] for x in self.lines()}, {'encoded_path'})


if __name__ == '__main__':
    unittest.main()
