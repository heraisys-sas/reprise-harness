import struct
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import detect


def varint(value):
    out = bytearray()
    while True:
        byte = value & 0x7f
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def step_payload(timestamp, text=None):
    """step_payload synthétique : field 1 (varint epoch) + texte d'erreur inclus."""
    blob = b'\x08' + varint(int(timestamp))
    if text:
        blob += b'\x12' + varint(len(text)) + text
    return blob


INDIVIDUAL = (b'transport error (ResourceExhausted, HTTP 429): Individual quota reached. '
              b'Please upgrade your subscription to increase your limits. Resets in 1h7m11s.: '
              b'RESOURCE_EXHAUSTED (code 429)')
FIVE_HOUR = (b'transport error (ResourceExhausted, HTTP 429): 5-hour third-party usage limit reached. '
             b'Switch to Gemini models or wait for your limit to reset. Resets in 4h46m40s.')


class AgyQuotaTest(unittest.TestCase):
    def test_individual_quota_with_deadline(self):
        now = 1_765_000_000
        state, retry_at, label = detect.agy_quota(step_payload(now, INDIVIDUAL), now=now)
        self.assertEqual('quota_confirmed', state)
        self.assertAlmostEqual(now + 1 * 3600 + 7 * 60 + 11, retry_at, delta=2)
        self.assertIn('Quota Antigravity', label)

    def test_five_hour_window_distinct_label(self):
        now = 1_765_000_000
        state, retry_at, label = detect.agy_quota(step_payload(now, FIVE_HOUR), now=now)
        self.assertEqual('quota_confirmed', state)
        self.assertAlmostEqual(now + 4 * 3600 + 46 * 60 + 40, retry_at, delta=2)
        self.assertIn('5 h tierce', label)
        self.assertIn('Gemini', label)

    def test_missing_deadline_is_candidate_never_confirmed(self):
        state, retry_at, label = detect.agy_quota(step_payload(1_765_000_000, b'Individual quota reached.'))
        self.assertEqual('quota_candidate', state)
        self.assertIsNone(retry_at)

    def test_healthy_conversation_has_no_quota(self):
        self.assertIsNone(detect.agy_quota(step_payload(1_765_000_000, b'run_command exit 0')))
        self.assertIsNone(detect.agy_quota(None))

    def test_step_timestamp_extraction(self):
        stamp = 1_765_000_123
        self.assertEqual(stamp, detect._agy_step_timestamp(step_payload(stamp, b'x' * 4096)))
        self.assertIsNone(detect._agy_step_timestamp(b'\x08\x05\x12\x03abc'))

    def test_session_classification_quota_and_idle(self):
        now = time.time()
        summary = dict(conversation_id='abc', title='Code Review', status='CASCADE_RUN_STATUS_IDLE',
                       workspace_uris='["file:///Users/x/proj"]', agent_name='', parent_conversation_id='')
        entry, active = detect.agy_session(summary, step_payload(now - 30, INDIVIDUAL), now=now)
        self.assertEqual('quota_confirmed', entry['state'])
        self.assertEqual('/Users/x/proj', entry['cwd'])
        self.assertEqual('provider', entry['retry_source'])
        self.assertFalse(active)
        entry, active = detect.agy_session(summary, step_payload(now - 10, b'ok'), now=now)
        self.assertEqual('active', entry['state'])
        self.assertTrue(active)
        entry, active = detect.agy_session(summary, step_payload(now - 7200, b'ok'), now=now)
        self.assertIsNone(entry)

    def test_subagent_title_falls_back_to_agent_name(self):
        now = time.time()
        summary = dict(conversation_id='abc', title='', status='CASCADE_RUN_STATUS_IDLE',
                       workspace_uris='[]', agent_name='research', parent_conversation_id='parent1')
        entry, _ = detect.agy_session(summary, step_payload(now - 30, FIVE_HOUR), now=now)
        self.assertIn('research', entry['title'])
        self.assertEqual('parent1', entry['parent'])


class ScanAntigravityTest(unittest.TestCase):
    def _write_store(self, root, rows):
        import sqlite3
        (root / '.gemini' / 'antigravity').mkdir(parents=True)
        base = root / '.gemini' / 'antigravity'
        db = sqlite3.connect(base / 'conversation_summaries.db')
        db.execute('CREATE TABLE conversation_summaries (conversation_id TEXT, title TEXT, status TEXT,'
                   ' workspace_uris TEXT, agent_name TEXT, parent_conversation_id TEXT)')
        db.executemany('INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?)', rows)
        db.commit()
        db.close()
        return base

    def _write_conversation(self, base, cid, payloads):
        import sqlite3
        path = base / 'conversations'
        path.mkdir(exist_ok=True)
        db = sqlite3.connect(path / f'{cid}.db')
        db.execute('CREATE TABLE steps (idx INTEGER, step_payload BLOB)')
        db.executemany('INSERT INTO steps VALUES (?,?)', list(enumerate(payloads)))
        db.commit()
        db.close()

    def test_quota_refusal_detected_and_healthy_ignored(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = time.time()
            base = self._write_store(root, [
                ('conv1', 'Review', 'CASCADE_RUN_STATUS_IDLE', '["file:///p"]', '', ''),
                ('conv2', 'Healthy', 'CASCADE_RUN_STATUS_IDLE', '["file:///q"]', '', ''),
                ('conv3', 'Orphan', 'CASCADE_RUN_STATUS_IDLE', '[]', '', ''),
            ])
            self._write_conversation(base, 'conv1', [step_payload(now - 3600, b'work'), step_payload(now - 60, INDIVIDUAL)])
            self._write_conversation(base, 'conv2', [step_payload(now - 60, b'ok')])
            result = detect.scan_antigravity(home=base, now=now)
            self.assertIsNone(result['error'])
            states = {s['id']: s['state'] for s in result['sessions']}
            self.assertIn('conv1', states)
            self.assertEqual('quota_confirmed', states['conv1'])
            self.assertEqual([], [s for s in result['sessions'] if s['id'] == 'conv3'])
            conv1 = next(s for s in result['sessions'] if s['id'] == 'conv1')
            self.assertGreater(conv1['retry_at'], now)
            self.assertEqual('provider', conv1['retry_source'])

    def test_missing_store_is_silent(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            result = detect.scan_antigravity(home=Path(tmp) / 'nowhere')
            self.assertEqual([], result['sessions'])
            self.assertIsNone(result['error'])

    def test_unreadable_conversation_reported(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            now = time.time()
            base = self._write_store(Path(tmp), [('conv1', 'T', 'CASCADE_RUN_STATUS_IDLE', '[]', '', '')])
            (base / 'conversations').mkdir()
            (base / 'conversations' / 'conv1.db').write_bytes(b'not a database')
            result = detect.scan_antigravity(home=base, now=now)
            self.assertEqual([], result['sessions'])
            self.assertIn('illisible', result['error'])


if __name__ == '__main__':
    unittest.main()
