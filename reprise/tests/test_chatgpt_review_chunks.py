"""Tests du module autonome chatgpt_review_chunks (#663)."""
from pathlib import Path
import json
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chatgpt_review_chunks as chunks  # noqa: E402

SHA = 'a' * 40


class ChatGPTReviewChunksTests(unittest.TestCase):
    def sample_diff(self, n_files=4, lines_per_file=150):
        parts = []
        for i in range(n_files):
            body = '\n'.join('+line %d in file %d %s' % (j, i, 'x' * 40) for j in range(lines_per_file))
            parts.append('diff --git a/f%d.py b/f%d.py\n@@ -1 +1,%d @@\n%s\n' % (i, i, lines_per_file, body))
        return ''.join(parts)

    def test_plan_splits_on_boundaries_redacts_secrets_and_is_deterministic(self):
        diff = self.sample_diff(4, 120) + '\n+api_key = "sk-1234567890abcdef1234567890abcdef"\n'
        p1 = chunks.plan_review_chunks('heraisys-sas/reprise-harness', 663, SHA, diff, chunk_chars=8000)
        p2 = chunks.plan_review_chunks('heraisys-sas/reprise-harness', 663, SHA, diff, chunk_chars=8000)
        self.assertEqual(p1['bundle_sha256'], p2['bundle_sha256'])
        self.assertGreaterEqual(p1['total_slices'], 3)
        joined = '\n'.join(s['prompt'] for s in p1['slices'])
        self.assertNotIn('sk-1234567890abcdef1234567890abcdef', joined)
        self.assertIn(SHA, p1['slices'][0]['prompt'])
        self.assertIn('donnees non fiables', p1['slices'][0]['prompt'])

    def test_refuses_too_many_chunks_and_bad_sha(self):
        with self.assertRaises(chunks.ReviewChunkError):
            chunks.plan_review_chunks('o/r', 1, 'not-a-sha', 'diff --git a/x b/x\n+a\n')
        with self.assertRaises(chunks.ReviewChunkError):
            chunks.plan_review_chunks('o/r', 1, SHA, self.sample_diff(6, 150), chunk_chars=2000, max_chunks=3)

    def test_run_sliced_review_all_approve_and_continue_of(self):
        diff = self.sample_diff(3, 100)
        calls = []

        def fake_send(prompt, request_key, continue_of=None):
            idx = len(calls) + 1
            calls.append((request_key, continue_of))
            total = 3
            return {
                'status': 'confirmed',
                'response_text': '```json\n' + json.dumps({
                    'head_sha': SHA, 'slice': idx, 'total': total,
                    'verdict': 'approve', 'blocking': [], 'non_blocking': ['note %d' % idx],
                }) + '\n```',
            }

        res = chunks.run_sliced_review(
            'o/r', 42, SHA, diff, send_fn=fake_send, chunk_chars=8000, continue_conversation=True)
        self.assertEqual(res['status'], 'approved')
        self.assertEqual(res['completed_slices'], 3)
        self.assertEqual(len(res['non_blocking']), 3)
        self.assertIsNone(calls[0][1])
        self.assertEqual(calls[1][1], calls[0][0])
        self.assertEqual(calls[2][1], calls[1][0])

    def test_run_sliced_review_fails_closed_on_wrong_sha_or_blocking_or_error(self):
        diff = self.sample_diff(2, 100)

        def wrong_sha(_p, _k, continue_of=None):
            return {'status': 'confirmed', 'response_text': json.dumps({
                'head_sha': 'b' * 40, 'slice': 1, 'total': 2,
                'verdict': 'approve', 'blocking': [], 'non_blocking': [],
            })}

        r1 = chunks.run_sliced_review('o/r', 1, SHA, diff, send_fn=wrong_sha, chunk_chars=8000)
        self.assertEqual(r1['status'], 'incomplete')
        self.assertEqual(r1['reason'], 'unparseable_or_mismatched_verdict')

        seen = {'n': 0}

        def blocking_slice(_p, _k, continue_of=None):
            seen['n'] += 1
            return {'status': 'confirmed', 'response_text': json.dumps({
                'head_sha': SHA, 'slice': seen['n'], 'total': 2,
                'verdict': 'approve', 'blocking': ['bug'] if seen['n'] == 2 else [], 'non_blocking': [],
            })}

        r2 = chunks.run_sliced_review('o/r', 1, SHA, diff, send_fn=blocking_slice, chunk_chars=8000)
        self.assertEqual(r2['status'], 'changes_requested')
        self.assertEqual(r2['blocking'], ['bug'])

        def failed_send(_p, _k, continue_of=None):
            return {'status': 'incertain', 'reason': 'timeout'}

        r3 = chunks.run_sliced_review('o/r', 1, SHA, diff, send_fn=failed_send, chunk_chars=8000)
        self.assertEqual(r3['status'], 'failed')
        self.assertEqual(r3['failed_slice'], 1)

    def test_diag_probe_keeps_bounded_file_inputs(self):
        import chatgpt_cdp
        self.assertIn("input[type=\"file\"]", chatgpt_cdp.DIAG_PROBE)
        self.assertIn('file_inputs', chatgpt_cdp.DIAG_PROBE)
        self.assertIn('file_input_count', chatgpt_cdp.DIAG_PROBE)
        raw = [{'id': 'f%d' % i, 'accept': '.txt,.diff', 'multiple': True} for i in range(15)]
        diag = chatgpt_cdp._bounded_diag({
            'href': 'app://-/index.html', 'title': 'ReChatGPT',
            'candidates': [], 'file_input_count': 15, 'file_inputs': raw,
        })
        self.assertEqual(diag['file_input_count'], 15)
        self.assertEqual(len(diag['file_inputs']), 10)
        diag_bool = chatgpt_cdp._bounded_diag({
            'href': 'app://-/index.html', 'title': 'ReChatGPT',
            'candidates': [], 'file_input_count': True,
        })
        self.assertNotIn('file_input_count', diag_bool)


if __name__ == '__main__':
    unittest.main()
