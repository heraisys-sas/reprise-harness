"""Tests for autoreview hunk context enrichment and stream-json parsing (#830 Lot B)."""
import base64
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import claude_expert
import reprise_gh
import reprise_gh_autoreview as auto

HEAD = 'c' * 40


class AutoreviewContextAndStreamTests(unittest.TestCase):
    def setUp(self):
        self.who = {'actor': 'agy', 'harness': 'antigravity', 'auth': 'token', 'token_id': 't1'}

    def test_fetch_pr_slices_attaches_redacted_hunk_context(self):
        source = '\n'.join(['def validate(q): return bool(q)'] + [f'line_{i} = {i}' for i in range(2, 10)])
        b64 = base64.b64encode(source.encode('utf-8')).decode('ascii')
        patch_text = '@@ -5,1 +5,1 @@\n-line_5 = 5\n+line_5 = 99'

        def fake_gh(actor, method, path, op=None, **kwargs):
            if '/files?' in path:
                return 200, [{'filename': 'reprise/sample.py', 'status': 'modified',
                              'patch': patch_text, 'blob_url': 'https://x/%s/reprise/sample.py' % HEAD}]
            if '/contents/' in path:
                return 200, {'encoding': 'base64', 'content': b64}
            return 200, {'head': {'sha': HEAD}}

        with patch.object(reprise_gh, 'request', side_effect=fake_gh):
            slices = auto.fetch_pr_slices(self.who, 'o/r', 12, HEAD)
        self.assertEqual(len(slices), 1)
        self.assertIn('--- contexte (%s) ---' % HEAD[:12], slices[0])
        self.assertIn('1: def validate(q): return bool(q)', slices[0])

    def test_invoke_claude_slice_reconstructs_stream_json_and_fails_on_truncation(self):
        def make_run(lines):
            def fake_run(cmd, root, env, prompt, timeout):
                self.assertIn('--verbose', cmd)
                self.assertEqual(cmd[cmd.index('--output-format') + 1], 'stream-json')
                sid = cmd[cmd.index('--session-id') + 1]
                out = '\n'.join(json.dumps(dict(x, session_id=sid) if x.get('type') == 'result' else x) for x in lines)
                return 0, out, ''
            return fake_run

        ok_lines = [
            {'type': 'assistant', 'message': {'id': 'm1', 'stop_reason': 'max_tokens',
                                              'content': [{'type': 'text', 'text': 'Verdict : APPROVE\n'}]}},
            {'type': 'assistant', 'message': {'id': 'm2', 'stop_reason': 'end_turn',
                                              'content': [{'type': 'text', 'text': 'Aucun constat actionnable.'}]}},
            {'type': 'result', 'subtype': 'success', 'is_error': False, 'num_turns': 2,
             'result': 'Aucun constat actionnable.', 'modelUsage': {'claude-sonnet-5-6': {}}},
        ]
        with patch.object(claude_expert, 'preflight', return_value=None), \
             patch.object(claude_expert, 'run', side_effect=make_run(ok_lines)):
            text = auto.invoke_claude_slice('/claude', 'o/r', 12, HEAD, 1, 1, 'diff')
        self.assertEqual(text, 'Verdict : APPROVE\nAucun constat actionnable.')

        cut_lines = [
            {'type': 'assistant', 'message': {'id': 'm1', 'stop_reason': 'max_tokens',
                                              'content': [{'type': 'text', 'text': 'partial'}]}},
            {'type': 'result', 'subtype': 'success', 'is_error': False,
             'result': 'partial', 'modelUsage': {'claude-sonnet-5-6': {}}},
        ]
        with patch.object(claude_expert, 'preflight', return_value=None), \
             patch.object(claude_expert, 'run', side_effect=make_run(cut_lines)):
            with self.assertRaises(auto.AutoReviewUnavailable) as ctx:
                auto.invoke_claude_slice('/claude', 'o/r', 12, HEAD, 1, 1, 'diff')
        self.assertEqual(ctx.exception.code, 'truncated')


if __name__ == '__main__':
    unittest.main()
