# -*- coding: utf-8 -*-
"""Tests #633 : revue croisee automatique sollicitee par Reprise sur pull.merge."""

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
import backend_registry
import reprise_gh
import reprise_gh_autoreview as ar
import reprise_gh_pulls

GH_TOKEN = 'ghp_FAUX_JETON_AUTOREVIEW'
SHA_1 = '1' * 40
SHA_2 = '2' * 40
SHA_3 = '3' * 40
SHA_4 = '4' * 40
MERGED = '9' * 40


class _Response(object):
    def __init__(self, payload, status=200):
        self.status = status
        self._raw = json.dumps(payload).encode('utf-8')

    def read(self, size=-1):
        return self._raw if size < 0 else self._raw[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeGH(object):
    def __init__(self):
        self.head = SHA_1
        self.base = 'dev'
        self.ci_state = 'success'
        self.files = [{'filename': 'reprise/foo.py', 'status': 'modified', 'patch': '@@ -1 +1 @@\n-a\n+b'}]
        self.comments = []
        self.merged = False

    def __call__(self, req, timeout):
        parts = urllib.parse.urlsplit(req.full_url)
        method, path = req.get_method(), parts.path
        body = json.loads(req.data) if req.data else None
        if method == 'GET' and path == '/repos/o/r/pulls/5':
            return _Response({'number': 5, 'state': 'open', 'merged': self.merged,
                              'head': {'sha': self.head},
                              'base': {'ref': self.base, 'repo': {'full_name': 'o/r'}}})
        if method == 'GET' and path == '/repos/o/r/pulls/5/files':
            return _Response(self.files)
        if method == 'GET' and path.startswith('/repos/o/r/contents/'):
            return _Response({'message': 'Not Found'}, 404)
        if method == 'GET' and path.endswith('/status'):
            return _Response({'state': self.ci_state, 'statuses': [{'context': 'ci', 'state': self.ci_state}]})
        if method == 'GET' and path.endswith('/check-runs'):
            return _Response({'total_count': 0, 'check_runs': []})
        if method == 'POST' and path == '/repos/o/r/issues/5/comments':
            self.comments.append(body['body'])
            return _Response({'html_url': 'https://github.com/o/r/pull/5#c1'}, 201)
        if method == 'PUT' and path == '/repos/o/r/pulls/5/merge':
            self.merged = True
            return _Response({'sha': MERGED, 'merged': True})
        raise AssertionError('Unexpected call: %s %s' % (method, path))


class AutoReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.policy = str(self.base / 'gh-policy.json')
        self.audit = str(self.base / 'gh-audit.jsonl')
        self.reviews = str(self.base / 'gh-reviews.sqlite')
        reprise_gh.save_policy(reprise_gh.default_policy(), self.policy)
        self.store = reprise_gh_pulls.ReviewStore(self.reviews)
        self.addCleanup(self.store.close)
        self.gh = _FakeGH()
        self.who = reprise_gh_pulls.identity('agy-bot', 'antigravity', 'ok', '0123456789abcdef')
        self.store.record_pull('o/r', 5, 'agy-bot', 'antigravity', '0123456789abcdef')

    def _merge(self, **extra):
        kwargs = dict(
            policy_path=self.policy, audit_path=self.audit,
            token_provider=lambda: GH_TOKEN,
        )
        kwargs.update(extra)
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.gh):
            return reprise_gh_pulls.merge(self.who, self.store, 'o/r', 5, **kwargs)

    def test_auto_review_approve_records_and_merges(self):
        called = []

        def fake_reviewer(repo, number, head_sha, slices):
            called.append((repo, number, head_sha, len(slices)))
            return 'claude-code', ['1. Verdict : `APPROVE`\n2. Aucun constat actionnable.']

        result = self._merge(reviewer=fake_reviewer)
        self.assertTrue(result['merged'])
        self.assertEqual(result['auto_reviewed_by'], 'claude-code')
        self.assertEqual(len(result['auto_review_sha256']), 64)
        self.assertEqual(len(called), 1)
        self.assertTrue(self.gh.merged)
        reviews = self.store.reviews('o/r', 5, SHA_1)
        self.assertEqual(reviews, [{'actor': 'reprise-auto-review', 'harness': 'claude-code', 'verdict': 'approve'}])
        self.assertIn('reprise-review: reprise-auto-review claude-code approve ' + SHA_1, self.gh.comments[0])

    def test_request_changes_blocks_and_is_idempotent_per_sha(self):
        calls = []

        def fake_reviewer(repo, number, head_sha, slices):
            calls.append(head_sha)
            return 'claude-code', ['Verdict : REQUEST_CHANGES\n- MAJEUR foo.py:1 bug reel']

        with self.assertRaisesRegex(reprise_gh.GhError, 'bug reel'):
            self._merge(reviewer=fake_reviewer)
        self.assertFalse(self.gh.merged)
        self.assertEqual(len(calls), 1)
        # Re-appel sur le meme head_sha : aucune seconde revue declenchee.
        with self.assertRaisesRegex(reprise_gh.GhError, 'request_changes'):
            self._merge(reviewer=fake_reviewer)
        self.assertEqual(len(calls), 1)

    def test_anti_loop_caps_auto_review_after_three_cycles(self):
        def rc_reviewer(repo, number, head_sha, slices):
            return 'claude-code', ['Verdict : REQUEST_CHANGES\n- MAJEUR bug']

        self.gh.head = SHA_1
        with self.assertRaises(reprise_gh.GhError):
            self._merge(reviewer=rc_reviewer)
        self.gh.head = SHA_2
        with self.assertRaises(reprise_gh.GhError):
            self._merge(reviewer=rc_reviewer)
        self.gh.head = SHA_3
        with self.assertRaises(reprise_gh.GhError):
            self._merge(reviewer=rc_reviewer)
        self.assertEqual(self.store.auto_review_cycles('o/r', 5), 3)
        called = []
        self.gh.head = SHA_4
        with self.assertRaisesRegex(reprise_gh.GhError, 'plafonnee'):
            self._merge(reviewer=lambda *a: (called.append(1) or ('claude-code', ['Verdict : APPROVE'])))
        self.assertEqual(called, [])

    def test_never_runs_on_main_or_red_ci(self):
        called = []

        def fake_reviewer(*a):
            called.append(1)
            return 'claude-code', ['Verdict : APPROVE']

        self.gh.base = 'main'
        with self.assertRaisesRegex(reprise_gh.GhError, 'base_not_allowed'):
            self._merge(reviewer=fake_reviewer)
        self.assertEqual(called, [])

        self.gh.base = 'dev'
        self.gh.ci_state = 'failure'
        with self.assertRaisesRegex(reprise_gh.GhError, 'ci_not_green|failure'):
            self._merge(reviewer=fake_reviewer)
        self.assertEqual(called, [])

    def test_parse_verdict_fail_closed_and_json_support(self):
        self.assertEqual(ar.parse_verdict('{"verdict": "approve", "summary": "OK"}'), ('approve', 'OK'))
        verdict, summary = ar.parse_verdict('```json\n{"verdict": "request_changes", "findings": ["x:1"]}\n```')
        self.assertEqual(verdict, 'request_changes')
        self.assertIn('x:1', summary)
        self.assertEqual(ar.parse_verdict('Je pense que ca semble bon sans verdict explicite.'), (None, 'unparseable'))
        self.assertEqual(ar.parse_verdict('**Verdict :** `APPROVE`\n\n- `MINEUR` x:1')[0], 'approve')
        self.assertEqual(ar.parse_verdict('**Verdict:** APPROVE')[0], 'approve')
        self.assertEqual(ar.parse_verdict('**Verdict:** REQUEST_CHANGES')[0], 'request_changes')
        self.assertEqual(ar.parse_verdict('1. **Verdict :** `REQUEST_CHANGES`')[0], 'request_changes')
        self.assertEqual(ar.parse_verdict('**1. Verdict : `APPROVE`**\n\n**2. Constats actionnables**')[0], 'approve')
        self.assertEqual(ar.parse_verdict('**Verdict\u00a0:** `APPROVE`\r\n')[0], 'approve')
        for rejected in (
            '**Verdict :** `APPROVE_MAYBE`',
            'Verdict: APPROVE ou REQUEST_CHANGES',
            '**Verdict :** APPROVE uniquement après correction',
            '**Verdict:** APPROVE impossible en l’état',
            '**Verdict :**\n\nAPPROVE impossible',
            'Verdict:\nAPPROVE',
        ):
            with self.subTest(rejected=rejected):
                self.assertEqual(ar.parse_verdict(rejected), (None, 'unparseable'))
        self.assertEqual(ar.parse_verdict('Verdict: APPROVE\nVerdict: REQUEST_CHANGES'), (None, 'ambiguous'))
        for mixed in (
            'Verdict: APPROVE\nVerdict: REQUEST_CHANGES (voir x:1)',
            'Verdict: APPROVE\nVerdict: REQUEST_CHANGES — motif',
            'Verdict: APPROVE\n**Verdict :**\nREQUEST_CHANGES',
            'Verdict: APPROVE\n## Verdict: REQUEST_CHANGES',
            '```json\n{"verdict": "approve"}\n```\nVerdict: REQUEST_CHANGES — motif',
        ):
            with self.subTest(mixed=mixed):
                self.assertEqual(ar.parse_verdict(mixed), (None, 'ambiguous'))
        self.assertIsNone(ar._VERDICT_LINE_RE.search('Verdict:' + ' ' * 20000 + 'x'))

    def test_unparseable_output_never_approves(self):
        with self.assertRaisesRegex(reprise_gh.GhError, 'review_required'):
            self._merge(reviewer=lambda *a: ('claude-code', ['texte ambigu sans verdict']))
        self.assertFalse(self.gh.merged)
        self.assertEqual(self.store.reviews('o/r', 5, SHA_1), [])

    def test_select_reviewer_excludes_author_and_non_isolated_backends(self):
        with mock.patch('claude_expert.default_program', return_value='/bin/claude'), \
                mock.patch('claude_expert.auth_status', return_value={
                    'logged_in': True, 'auth_method': 'claude.ai', 'api_provider': 'firstParty'}):
            pick = ar.select_reviewer({'antigravity'})
            self.assertEqual(pick['harness'], 'claude-code')
            self.assertIsNone(ar.select_reviewer({'claude-code', 'antigravity'}))
        with mock.patch('claude_expert.default_program', return_value='/bin/claude'), \
                mock.patch('claude_expert.auth_status', return_value={
                    'logged_in': True, 'auth_method': 'apiKey', 'api_provider': 'firstParty'}):
            self.assertIsNone(ar.select_reviewer({'antigravity'}))
        with mock.patch.dict(backend_registry.AUTO_ROUTES, {'dsh': {'provider': 'deepseek-official', 'model': 'x'}}):
            self.assertFalse(ar._billing_allowed('dsh', backend_registry.AUTO_ROUTES['dsh']))

    def test_security_guards_pagination_sha_omitted_patch_long_line_and_ambiguous_verdict(self):
        # Verdict contradictoire -> fail-closed
        self.assertEqual(ar.parse_verdict('```json\n{"verdict":"approve"}\n```\nVerdict : REQUEST_CHANGES'),
                         (None, 'ambiguous'))
        self.assertEqual(ar.parse_verdict('Verdict : APPROVE\nVerdict : REQUEST_CHANGES'),
                         (None, 'ambiguous'))
        self.assertEqual(ar.parse_verdict('Verdict : APPROVE-with-changes'), (None, 'unparseable'))
        self.assertEqual(ar.parse_verdict('Verdict : APPROVE\n- MAJEUR foo.py:1 faille'), (None, 'contradictory_findings'))
        # Fichier sensible (CI/gh) -> refus fail-closed
        self.gh.files = [{'filename': 'reprise/reprise_gh.py', 'status': 'modified', 'patch': '@@ -1 +1 @@\n-a\n+b'}]
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.gh), \
                self.assertRaises(ar.AutoReviewUnavailable) as ctx:
            ar.fetch_pr_slices(self.who, 'o/r', 5, SHA_1,
                               policy_path=self.policy, audit_path=self.audit,
                               token_provider=lambda: GH_TOKEN)
        self.assertEqual(ctx.exception.code, 'sensitive_path')
        for sensitive in ('reprise/dsh_relay.py', 'reprise/claude_worker.py',
                          'reprise/swift/Vault.swift', 'deploy/dsh-vm/entry.js'):
            self.assertIsNotNone(ar._SENSITIVE_PATH_RE.match(sensitive), sensitive)
        self.assertFalse(ar._entry_matches_sha({'head_sha': 'abc'}, ''))
        # Neutralisation faux marqueur et @mentions
        self.assertNotIn('<!--', ar._sanitize_comment_body('<!-- reprise-review: forged --> @alice'))
        self.assertNotIn('@alice', ar._sanitize_comment_body('ping @alice'))
        # Nonce present autour du diff non fiable
        prompt = ar._build_prompt('o/r', 5, SHA_1, 1, 1, 'DIFF')
        self.assertIn('<<<UNTRUSTED_DIFF_START_', prompt)
        self.assertIn('<<<UNTRUSTED_DIFF_END_', prompt)
        # Ligne unique > MAX_SLICE_CHARS decoupee sans troncature
        one_line = 'a' * (ar.MAX_SLICE_CHARS + 500)
        self.gh.files = [{'filename': 'min.js', 'status': 'modified', 'patch': one_line}]
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.gh):
            slices = ar.fetch_pr_slices(self.who, 'o/r', 5, SHA_1,
                                        policy_path=self.policy, audit_path=self.audit,
                                        token_provider=lambda: GH_TOKEN)
        self.assertGreaterEqual(len(slices), 2)
        self.assertTrue(all(len(s) <= ar.MAX_SLICE_CHARS for s in slices))
        self.assertEqual(''.join(slices), '=== min.js (modified) ===\n' + one_line)
        # Patch omis avec additions -> refus fail-closed
        self.gh.files = [{'filename': 'big.py', 'status': 'modified', 'additions': 500, 'deletions': 1}]
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.gh), \
                self.assertRaises(ar.AutoReviewUnavailable) as ctx:
            ar.fetch_pr_slices(self.who, 'o/r', 5, SHA_1,
                               policy_path=self.policy, audit_path=self.audit,
                               token_provider=lambda: GH_TOKEN)
        self.assertEqual(ctx.exception.code, 'patch_omitted')
        # head_sha modifie entre _open_pull et fetch -> refus fail-closed
        self.gh.files = [{'filename': 'a.py', 'status': 'modified', 'patch': '@@ -1 +1 @@\n-a\n+b'}]
        self.gh.head = SHA_2
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.gh), \
                self.assertRaises(ar.AutoReviewUnavailable) as ctx:
            ar.fetch_pr_slices(self.who, 'o/r', 5, SHA_1,
                               policy_path=self.policy, audit_path=self.audit,
                               token_provider=lambda: GH_TOKEN)
        self.assertEqual(ctx.exception.code, 'head_sha_changed')
        self.gh.head = SHA_1
        # blob_url hors de head_sha -> refus fail-closed
        self.gh.files = [{'filename': 'a.py', 'status': 'modified', 'patch': '@@ -1 +1 @@\n-a\n+b',
                          'blob_url': 'https://github.com/o/r/blob/%s/a.py' % SHA_2}]
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.gh), \
                self.assertRaises(ar.AutoReviewUnavailable) as ctx:
            ar.fetch_pr_slices(self.who, 'o/r', 5, SHA_1,
                               policy_path=self.policy, audit_path=self.audit,
                               token_provider=lambda: GH_TOKEN)
        self.assertEqual(ctx.exception.code, 'head_sha_changed')
        # Pagination > 300 fichiers -> refus fail-closed
        self.gh.files = [{'filename': 'f%d.py' % i, 'status': 'modified', 'patch': '@@ -1 +1 @@\n+x'}
                         for i in range(100)]
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.gh), \
                self.assertRaises(ar.AutoReviewUnavailable) as ctx:
            ar.fetch_pr_slices(self.who, 'o/r', 5, SHA_1,
                               policy_path=self.policy, audit_path=self.audit,
                               token_provider=lambda: GH_TOKEN)
        self.assertEqual(ctx.exception.code, 'too_many_files')
        # Masquage secret sur la sortie du relecteur postee en commentaire
        self.gh.files = [{'filename': 'a.py', 'status': 'modified', 'patch': '@@ -1 +1 @@\n-a\n+b'}]
        leaked = 'sk-ant-' + 'A1b2C3d4' * 4
        res = self._merge(reviewer=lambda *a: ('claude-code', ['Verdict : APPROVE\nNote ' + leaked]))
        self.assertNotIn(leaked, res['body'] if 'body' in res else '')
        self.assertNotIn(leaked, self.gh.comments[0])

    def test_fetch_pr_slices_splits_and_refuses_too_many_slices(self):
        big_patch = '@@ -1 +1 @@\n' + ('+ligne\n' * 6000)
        self.gh.files = [{'filename': 'a.py', 'status': 'modified', 'patch': big_patch}]
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.gh):
            slices = ar.fetch_pr_slices(self.who, 'o/r', 5, SHA_1,
                                        policy_path=self.policy, audit_path=self.audit,
                                        token_provider=lambda: GH_TOKEN)
        self.assertGreater(len(slices), 1)
        self.assertTrue(all(len(s) <= ar.MAX_SLICE_CHARS for s in slices))

        huge_patch = 'x' * (ar.MAX_SLICE_CHARS * (ar.MAX_SLICES + 1))
        self.gh.files = [{'filename': 'huge.py', 'status': 'modified', 'patch': '\n'.join(
            huge_patch[i:i + 1000] for i in range(0, len(huge_patch), 1000))}]
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.gh), \
                self.assertRaises(ar.AutoReviewUnavailable) as ctx:
            ar.fetch_pr_slices(self.who, 'o/r', 5, SHA_1,
                               policy_path=self.policy, audit_path=self.audit,
                               token_provider=lambda: GH_TOKEN)
        self.assertEqual(ctx.exception.code, 'diff_too_large')

    def test_mcp_with_token_provider_triggers_default_reviewer(self):
        selected = {'harness': 'claude-code', 'program': '/bin/echo', 'route': None}
        with mock.patch.object(ar, 'select_reviewer', return_value=selected) as pick, \
             mock.patch.object(ar, '_default_invoke', return_value=('claude-code', ['Verdict : APPROVE\nRAS.'])) as inv:
            res = self._merge(reviewer=None, auto_review=True)
        self.assertTrue(res['merged'])
        self.assertEqual(res['auto_reviewed_by'], 'claude-code')
        pick.assert_called_once()
        inv.assert_called_once()

    def test_refusal_reports_auto_review_skip_reason(self):
        with mock.patch.object(ar, 'select_reviewer', return_value=None):
            with self.assertRaises(reprise_gh.GhError) as ctx:
                self._merge(reviewer=None, auto_review=True)
        self.assertIn('Revue automatique ignoree (no_reviewer_available)', str(ctx.exception))

    def test_parse_failure_reports_exact_reason_and_redacted_diag(self):
        import os, stat
        leaked = 'sk-' + 'Z' * 30
        with self.assertRaises(reprise_gh.GhError) as ctx:
            self._merge(reviewer=lambda *a: ('claude-code', ['Verdict : APPROVE\n- BLOQUANT : oops ' + leaked]))
        self.assertIn('contradictory_findings (tranche 1/1)', str(ctx.exception))
        diag = os.path.join(os.path.dirname(self.audit), 'gh-autoreview-diag.jsonl')
        self.assertTrue(os.path.isfile(diag))
        self.assertEqual(stat.S_IMODE(os.stat(diag).st_mode), 0o600)
        body = open(diag, encoding='utf-8').read()
        self.assertNotIn(leaked, body)
        self.assertIn('contradictory_findings', body)


if __name__ == '__main__':
    unittest.main()
