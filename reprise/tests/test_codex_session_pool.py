"""Unit tests for codex_session_pool (#781)."""
import unittest
from unittest import mock

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import codex_session_pool


class _FakeProcess:
    def __init__(self, alive=True):
        self.alive = alive

    def poll(self):
        return None if self.alive else 0


class _FakeClient:
    def __init__(self, program, values, start_daemon=True):
        self.program = program
        self.values = values
        self.process = _FakeProcess(True)
        self.buffer = bytearray()
        self.notifications = []
        self.closed = False

    def close(self):
        self.closed = True


class CodexSessionPoolTests(unittest.TestCase):
    def test_reuse_clean_initialized_client_and_skip_second_handshake(self):
        now = [100.0]
        created = []

        def factory(program, values, start_daemon=True):
            client = _FakeClient(program, values, start_daemon=start_daemon)
            created.append(client)
            return client

        pool = codex_session_pool.SessionPool(max_idle_per_key=2, max_idle_seconds=60.0,
                                              max_turns=3, clock=lambda: now[0])
        k1, c1, r1 = pool.acquire('codex', {'socket': '/tmp/s.sock'}, '/tmp', factory=factory)
        self.assertFalse(r1)
        self.assertFalse(pool.is_initialized(c1))
        pool.mark_initialized(c1)
        self.assertTrue(pool.release(k1, c1, reusable=True))
        self.assertFalse(c1.closed)

        k2, c2, r2 = pool.acquire('codex', {'socket': '/tmp/s.sock'}, '/tmp', factory=factory)
        self.assertEqual(k1, k2)
        self.assertIs(c1, c2)
        self.assertTrue(r2)
        self.assertTrue(pool.is_initialized(c2))
        self.assertEqual(len(created), 1)
        stats = pool.stats()
        self.assertEqual((stats['hits'], stats['misses'], stats['active'], stats['idle']), (1, 1, 1, 0))

        # max_turns=3 : 2nd release succeeds, 3rd closes client.
        self.assertTrue(pool.release(k2, c2, reusable=True))
        _, c3, r3 = pool.acquire('codex', {'socket': '/tmp/s.sock'}, '/tmp', factory=factory)
        self.assertTrue(r3)
        self.assertFalse(pool.release(k2, c3, reusable=True))
        self.assertTrue(c3.closed)

    def test_rejects_unclean_dead_uninitialized_or_expired_clients(self):
        now = [10.0]
        pool = codex_session_pool.SessionPool(max_idle_per_key=2, max_idle_seconds=30.0,
                                              max_turns=10, clock=lambda: now[0])
        k, c, _ = pool.acquire('codex', {'socket': '/tmp/s.sock'}, '/tmp', factory=_FakeClient)
        # Uninitialized -> never pooled.
        self.assertFalse(pool.release(k, c, reusable=True))
        self.assertTrue(c.closed)

        k, c, _ = pool.acquire('codex', {'socket': '/tmp/s.sock'}, '/tmp', factory=_FakeClient)
        pool.mark_initialized(c)
        c.notifications.append({'method': 'stale'})
        self.assertFalse(pool.release(k, c, reusable=True))
        self.assertTrue(c.closed)

        k, c, _ = pool.acquire('codex', {'socket': '/tmp/s.sock'}, '/tmp', factory=_FakeClient)
        pool.mark_initialized(c)
        self.assertFalse(pool.release(k, c, reusable=False))
        self.assertTrue(c.closed)

        # Idle expiry evicts cleanly.
        k, c, _ = pool.acquire('codex', {'socket': '/tmp/s.sock'}, '/tmp', factory=_FakeClient)
        pool.mark_initialized(c)
        self.assertTrue(pool.release(k, c, reusable=True))
        now[0] += 31.0
        _, c_new, reused = pool.acquire('codex', {'socket': '/tmp/s.sock'}, '/tmp', factory=_FakeClient)
        self.assertFalse(reused)
        self.assertTrue(c.closed)
        self.assertIsNot(c, c_new)

        pool.close_all()

    def test_isolates_keys_and_evicts_oldest_over_cap(self):
        pool = codex_session_pool.SessionPool(max_idle_per_key=1, max_idle_seconds=60.0)
        k1, c1, _ = pool.acquire('codex', {'socket': '/tmp/a.sock'}, '/tmp', factory=_FakeClient)
        k2, c2, _ = pool.acquire('codex', {'socket': '/tmp/a.sock'}, '/tmp', factory=_FakeClient)
        k3, c3, _ = pool.acquire('codex', {'socket': '/tmp/b.sock'}, '/tmp', factory=_FakeClient)
        for c in (c1, c2, c3):
            pool.mark_initialized(c)
        pool.release(k1, c1, reusable=True)
        pool.release(k2, c2, reusable=True)  # evicts c1
        pool.release(k3, c3, reusable=True)
        self.assertTrue(c1.closed)
        self.assertFalse(c2.closed)
        self.assertFalse(c3.closed)
        self.assertEqual(pool.close_all(), 2)
        self.assertTrue(c2.closed and c3.closed)

    def test_codex_review_reuses_session_and_streams_deltas(self):
        import tempfile
        import codex_expert
        from support_clock import thread_reply

        with tempfile.TemporaryDirectory() as root:
            pool = codex_session_pool.SessionPool(max_idle_per_key=2, max_idle_seconds=60.0)
            self.addCleanup(pool.close_all)
            calls = []
            tid = '00000000-0000-4000-8000-000000000099'
            turn_id = 'turn-stream-1'
            base_replies = {
                'account/read': {'account': {'type': 'chatgpt'}},
                'account/rateLimits/read': {'ordinaryUsageAllowed': True,
                                            'rateLimits': {'primary': {'usedPercent': 10}}},
                'config/read': {'config': {'mcp_servers': {}}},
                'thread/start': thread_reply(root, tid),
                'thread/read': thread_reply(root, tid),
                'mcpServerStatus/list': {'data': []},
                'turn/start': {'turn': {'id': turn_id}},
            }

            class RecordingClient:
                def __init__(self, program, values, start_daemon=True):
                    self.program = program
                    self.values = values
                    self.process = _FakeProcess(True)
                    self.buffer = bytearray()
                    self.notifications = []
                    self.closed = False
                    calls.append('connect')
                    self._pending_notes = []

                def send(self, msg):
                    calls.append(msg.get('method'))

                def call(self, method, params=None):
                    calls.append(method)
                    if method == 'turn/start':
                        self._pending_notes = [
                            {'method': 'item/agentMessage/delta',
                             'params': {'threadId': tid, 'turnId': turn_id, 'delta': 'Hel'}},
                            {'method': 'item/agentMessage/delta',
                             'params': {'threadId': tid, 'turnId': turn_id, 'delta': 'lo'}},
                            {'method': 'item/completed',
                             'params': {'threadId': tid, 'turnId': turn_id,
                                        'item': {'type': 'agentMessage', 'phase': 'final_answer', 'text': 'Hello'}}},
                            {'method': 'turn/completed',
                             'params': {'threadId': tid, 'turnId': turn_id, 'turn': {'id': turn_id, 'status': 'completed'}}},
                        ]
                    return base_replies.get(method, {})

                def receive(self, timeout):
                    if self._pending_notes:
                        return self._pending_notes.pop(0)
                    raise TimeoutError()

                def close(self):
                    self.closed = True

            streamed = []
            with mock.patch('codex_expert.Client', RecordingClient):
                r1 = codex_expert.review('codex', {'socket': '/tmp/fake.sock'}, root, 'Q1',
                                         session_pool=pool,
                                         on_stream=lambda k, t: streamed.append((k, t)))
                r2 = codex_expert.review('codex', {'socket': '/tmp/fake.sock'}, root, 'Q2',
                                         session_pool=pool)
            self.assertEqual(r1['status'], 'finished')
            self.assertFalse(r1['reused_session'])
            self.assertEqual(r2['status'], 'finished')
            self.assertTrue(r2['reused_session'])
            self.assertEqual(calls.count('connect'), 1)
            self.assertEqual(calls.count('initialize'), 1)
            self.assertEqual(calls.count('account/read'), 2)  # G1: auth never cached
            self.assertEqual(calls.count('account/rateLimits/read'), 2)  # G1: quota never cached
            self.assertEqual(streamed, [('delta', 'Hel'), ('delta', 'lo')])


if __name__ == '__main__':
    unittest.main()
