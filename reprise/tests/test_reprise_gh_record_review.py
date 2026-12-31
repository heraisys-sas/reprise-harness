"""Tests for recording verified delegated reviews in gh_reviews (#804)."""
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import reprise_gh
import reprise_gh_pulls as pulls

HEAD = 'a' * 40
OTHER_HEAD = 'b' * 40


def _canonical_sha(result):
    raw = json.dumps(result, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


class RecordDelegatedReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.gh_store = pulls.ReviewStore(self.state / 'gh-state.sqlite')
        self.addCleanup(self.gh_store.close)
        self.gh_store.record_pull('o/r', 42, 'antigravity', 'antigravity', 'tok-1')
        self.db = sqlite3.connect(self.state / 'expert.sqlite')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE delegation_requests ('
                        'scope TEXT, request_key TEXT, state TEXT, result TEXT, result_sha256 TEXT)')
        self.db.commit()
        self.who = {'actor': reprise_gh.OPERATOR, 'harness': 'operator', 'auth': 'tty', 'token_id': None}

    def _seed_receipt(self, key, result, state='recorded', scope='/proj', digest=None):
        sha = _canonical_sha(result) if digest is None else digest
        self.db.execute('INSERT INTO delegation_requests VALUES (?,?,?,?,?)',
                        (scope, key, state, json.dumps(result, ensure_ascii=False), sha))
        self.db.commit()
        return sha

    def _fake_request(self, actor, method, path, payload=None, **kwargs):
        if method == 'GET':
            return 200, {'state': 'open', 'merged': False,
                         'head': {'sha': HEAD}, 'base': {'repo': {'full_name': 'o/r'}}}
        self.comments.append(payload['body'])
        return 201, {'html_url': 'https://github.com/o/r/pull/42#issuecomment-1'}

    def _call(self, key, **extra):
        self.comments = []
        with patch.object(pulls, '_request', side_effect=self._fake_request):
            return pulls.record_delegated_review(
                self.who, self.gh_store, 'o/r', 42, key, state_dir=self.state, **extra)

    def test_records_verified_review_and_replays_idempotently(self):
        result = {
            'status': 'finished',
            'backend': 'claude-code',
            'review_source': {'head': HEAD},
            'response': 'Verdict : APPROVE\nCommit : %s\nAucun constat actionnable.' % HEAD[:12],
        }
        sha = self._seed_receipt('k-ok', result)
        out = self._call('k-ok', requester_harness='antigravity')
        self.assertEqual((out['status'], out['already_recorded'], out['verdict'], out['harness'], out['result_sha256']),
                         (201, False, 'approve', 'claude-code', sha))
        self.assertEqual(len(self.comments), 1)
        self.assertIn('reprise-verified-delegate claude-code approve ' + HEAD, self.comments[0])
        self.assertEqual(self.gh_store.reviews('o/r', 42, HEAD),
                         [{'actor': 'reprise-verified-delegate', 'harness': 'claude-code', 'verdict': 'approve'}])
        # Idempotent replay on same PR + head_sha posts no duplicate comment.
        replay = self._call('k-ok')
        self.assertIs(replay['already_recorded'], True)
        self.assertEqual(self.comments, [])
        # Replay on another PR is rejected.
        with self.assertRaises(reprise_gh.GhError), patch.object(pulls, '_request', side_effect=self._fake_request):
            pulls.record_delegated_review(self.who, self.gh_store, 'o/r', 99, 'k-ok', state_dir=self.state)

    def test_rejects_non_operator_same_harness_bad_sha_and_ambiguous_verdict(self):
        good = {'status': 'finished', 'backend': 'claude-code', 'review_source': {'head': HEAD},
                'response': 'Verdict : APPROVE\nAucun constat actionnable.'}
        self._seed_receipt('k-good', good)
        # Agent actor refused.
        with self.assertRaises(reprise_gh.GhError):
            pulls.record_delegated_review(
                {'actor': 'agy', 'harness': 'antigravity', 'auth': 'token', 'token_id': 't'},
                self.gh_store, 'o/r', 42, 'k-good', state_dir=self.state)
        # Same harness as requester refused.
        with self.assertRaises(reprise_gh.GhError):
            self._call('k-good', requester_harness='claude-code')
        # Same harness as PR author refused.
        self._seed_receipt('k-author', dict(good, backend='antigravity'))
        with self.assertRaises(reprise_gh.GhError):
            self._call('k-author')
        # Tampered SHA-256 refused.
        self._seed_receipt('k-sha', good, digest='0' * 64)
        with self.assertRaises(reprise_gh.GhError):
            self._call('k-sha')
        # Wrong head_sha refused.
        self._seed_receipt('k-old', dict(good, review_source={'head': OTHER_HEAD}))
        with self.assertRaises(reprise_gh.GhError):
            self._call('k-old')
        # Missing commit binding refused.
        self._seed_receipt('k-nocommit', {'status': 'finished', 'backend': 'claude-code',
                                          'response': 'Verdict : APPROVE\nAucun constat.'})
        with self.assertRaises(reprise_gh.GhError):
            self._call('k-nocommit')
        # Ambiguous / contradictory verdict refused.
        self._seed_receipt('k-badv', dict(good, response='Verdict : APPROVE\n- BLOQUANT: bug'))
        with self.assertRaises(reprise_gh.GhError):
            self._call('k-badv')
        # Non-recorded state refused.
        self._seed_receipt('k-run', good, state='indeterminate')
        with self.assertRaises(reprise_gh.GhError):
            self._call('k-run')
        self.assertEqual(self.gh_store.reviews('o/r', 42, HEAD), [])

    def test_cmd_record_review_presence_passes_full_sha256(self):
        import argparse
        import operator_presence
        seen = {}
        expected = hashlib.sha256(b'o/r#42:k-ok').hexdigest()

        def fake_confirm(sha256, reason):
            seen['sha256'] = sha256
            seen['reason'] = reason
            self.assertRegex(sha256, r'^[0-9a-f]{64}$')
            return True

        args = argparse.Namespace(
            repo='o/r', number=42, request_key='k-ok', state=str(self.state),
            requester_harness='antigravity', project_root=None, presence=True,
            auth='no_tty', registry=None, actor=reprise_gh.OPERATOR, token_id=None, harness_id='operator',
        )
        with patch.object(operator_presence, 'confirm', side_effect=fake_confirm), \
                patch.object(reprise_gh, '_pulls_call', return_value={'status': 201}) as calls, \
                patch.object(reprise_gh, '_emit_json'):
            self.assertEqual(reprise_gh._cmd_record_review(args), 0)
        self.assertEqual(seen['sha256'], expected)
        self.assertEqual(args.auth, 'presence')
        self.assertEqual(calls.call_count, 1)


if __name__ == '__main__':
    unittest.main()
