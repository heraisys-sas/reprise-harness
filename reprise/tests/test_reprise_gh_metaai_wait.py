"""Tests for Meta AI review bounded wait, MCP push and durable notification (#832)."""
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import delegation_notifications
import metaai_bridge_watch as watch
import reprise_gh
import reprise_gh_mcp
import reprise_gh_metaai as metaai
import reprise_gh_pulls as pulls

HEAD = 'a' * 40


class MetaAiWaitNotifyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.store = pulls.ReviewStore(self.state / 'gh-state.sqlite')
        self.addCleanup(self.store.close)
        self.who = {'actor': 'agy', 'harness': 'antigravity', 'auth': 'token', 'token_id': 't1'}

    def test_request_review_wait_returns_immediately_and_notifies(self):
        calls = {'collect': 0}
        events = []

        def fake_collect(*args, **kwargs):
            calls['collect'] += 1
            if calls['collect'] == 1:
                return None
            if calls['collect'] == 2:
                return {'status': 'waiting', 'task_id': 't-1', 'sent_at': 1.0}
            return {'status': 'recorded', 'task_id': 't-1', 'verdict': 'approve'}

        with patch.object(reprise_gh, 'load_policy', return_value={}), \
             patch.object(reprise_gh, 'decide', return_value=('allow', 'ok', 'r1')), \
             patch.object(pulls, '_open_pull', return_value=(HEAD, {'base': {'repo': {'full_name': 'o/r'}}})), \
             patch.object(metaai, 'collect', side_effect=fake_collect), \
             patch.object(metaai, '_send', return_value={'status': 'sent', 'task_id': 't-1', 'bundle_sha256': 'x'}):
            out = metaai.request_review(
                self.who, self.store, 'o/r', 7, wait_seconds=5, poll_interval=0.05,
                on_notify=events.append)
        self.assertEqual(out['status'], 'recorded')
        self.assertEqual(out['verdict'], 'approve')
        self.assertIn('waited_seconds', out)
        self.assertEqual(calls['collect'], 3)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['event'], 'review_terminal')
        self.assertEqual(events[0]['task_id'], 't-1')

    def test_request_review_rejects_bad_wait_seconds(self):
        for bad in (-1, 601, True, '10', float('nan')):
            with self.subTest(bad=bad), self.assertRaises(reprise_gh.GhError):
                metaai.request_review(self.who, self.store, 'o/r', 7, wait_seconds=bad)

    def test_mcp_serve_emits_review_notification_frame(self):
        server = type('Dummy', (), {})()
        out = io.BytesIO()
        req = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}) + '\n'

        def fake_dispatch(srv, msg):
            srv._review_notifier({'event': 'review_terminal', 'status': 'recorded', 'verdict': 'approve'})
            return {'ok': True}

        with patch.object(reprise_gh_mcp, 'dispatch', side_effect=fake_dispatch):
            reprise_gh_mcp.serve(server, io.BytesIO(req.encode('utf-8')), out)
        frames = [json.loads(line) for line in out.getvalue().decode('utf-8').splitlines()]
        self.assertEqual(len(frames), 2)
        self.assertEqual(frames[0]['method'], 'notifications/message')
        self.assertEqual(frames[0]['params']['logger'], 'reprise.review')
        self.assertEqual(frames[1]['id'], 1)
        self.assertIsNone(server._review_notifier)

    def test_metaai_bridge_watch_emits_durable_pull_review_notification(self):
        expert_db = self.state / 'expert.sqlite'
        conn = sqlite3.connect(expert_db)
        delegation_notifications.install(conn)
        conn.commit()
        conn.close()

        class FakeStore:
            def get(self, tid):
                return {'id': tid, 'type': 'pull_review'}

        with patch.object(watch, '_TASKSTORE', FakeStore()):
            watch._emit_notification('t-pull-1', 'reponse: ok', state_dir=self.state)
        conn = sqlite3.connect(expert_db)
        rows = conn.execute(
            'SELECT event_id, scope, request_key, kind, result_sha256 FROM notification_events'
        ).fetchall()
        conn.close()
        self.assertEqual(rows, [(
            'metaai-pull-review:t-pull-1',
            'metaai',
            't-pull-1',
            'turn_terminal',
            hashlib.sha256(b'reponse: ok').hexdigest(),
        )])


if __name__ == '__main__':
    unittest.main()
