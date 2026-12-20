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


FREE_TIER = (b'429 RESOURCE_EXHAUSTED: You exceeded your current quota. Quota exceeded for metric: '
             b'generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 20, model: gemini-4-hydrogen. '
             b'Generate content requests per day limit exceeded on Free Tier. Please retry in 9h9m11s.')
FREE_TIER_DELAY = (b'Generate content requests per day limit exceeded on Free Tier. '
                   b'details: RetryInfo{retryDelay: 32951s}')


class AgyQuotaTest(unittest.TestCase):
    def test_free_tier_daily_quota_uses_retry_in(self):
        now = 1_797_000_000
        state, retry_at, label = detect.agy_quota(step_payload(now - 60, FREE_TIER), now=now)
        self.assertEqual('quota_confirmed', state)
        self.assertEqual(now - 60 + 9 * 3600 + 9 * 60 + 11, retry_at)
        self.assertIn('Quota gratuit', label)
        state, retry_at, _ = detect.agy_quota(step_payload(now - 60, FREE_TIER_DELAY), now=now)
        self.assertEqual(now - 60 + 32951, retry_at)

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



# #598 : 503 « high demand » du CLI agy (motifs reconstitués, aucun texte de conversation).
UNAVAILABLE = (b'Error 503, Message: This model is currently experiencing high demand. '
               b'Spikes in demand are usually temporary. Please try again later., Status: UNAVAILABLE, Details: []')


def attempt(n):
    return b'API error (attempt %d): ' % n + UNAVAILABLE


TERMINAL = b'Agent execution terminated due to error.\nagent executor error: generating and executing: ' + UNAVAILABLE


class AgyTransientTest(unittest.TestCase):
    SUMMARY = dict(conversation_id='c1', title='T', status='CASCADE_RUN_STATUS_RUNNING',
                   workspace_uris='["file:///Users/x/agy"]', agent_name='', parent_conversation_id='')

    def steps(self, now, *items):
        """items du plus ancien au plus récent : (step_type, âge, texte) -> ordre scan (récent d'abord)."""
        rows = [(i, kind, step_payload(now - age, text)) for i, (kind, age, text) in enumerate(items)]
        return list(reversed(rows))

    def classify(self, now, attached, *items):
        steps = self.steps(now, *items)
        return detect.agy_session(self.SUMMARY, steps[0][2], now=now, transient=detect.agy_transient(steps),
                                  source='antigravity-cli', attached=attached)

    def test_terminal_503_is_rate_limited_with_local_backoff(self):
        now = 1_797_000_000
        entry, active = self.classify(now, False, (14, 400, b'go'), (17, 300, attempt(1)), (17, 200, TERMINAL))
        self.assertFalse(active)
        self.assertEqual('rate_limited', entry['state'])
        self.assertEqual('local_backoff', entry['retry_source'])
        self.assertEqual(now - 200, entry['interrupted_at'])
        self.assertEqual(now - 200 + detect.AGY_RESUME_DELAYS[0], entry['retry_at'])
        self.assertIn('relance automatique par Reprise', entry['label'])
        self.assertNotIn('nouvel essai local', entry['label'])
        self.assertEqual(2, entry['interrupted_step'])
        self.assertEqual('antigravity-cli', entry['source'])
        self.assertNotIn('Terminal', entry['label'])

    def test_attached_session_says_relaunch_from_agy(self):
        now = 1_797_000_000
        entry, _ = self.classify(now, True, (14, 400, b'go'), (17, 200, TERMINAL))
        self.assertEqual('rate_limited', entry['state'])
        self.assertTrue(entry['attached'])
        self.assertIn('relancer depuis agy', entry['label'])

    def test_recent_attempts_are_the_cli_own_backoff(self):
        now = 1_797_000_000
        entry, active = self.classify(now, True, (14, 120, b'go'), (17, 60, attempt(1)), (17, 30, attempt(2)))
        self.assertTrue(active)
        self.assertEqual('active', entry['state'])
        self.assertIn('tentative 2', entry['label'])

    def test_stale_attempts_depend_on_attached_client(self):
        now = 1_797_000_000
        old = detect.AGY_RETRY_ACTIVE + 60
        entry, _ = self.classify(now, True, (14, old + 60, b'go'), (17, old, attempt(3)))
        self.assertEqual('unfinished', entry['state'])
        entry, _ = self.classify(now, False, (14, old + 60, b'go'), (17, old, attempt(3)))
        self.assertEqual('rate_limited', entry['state'])
        self.assertIn('interrompues', entry['label'])

    def test_user_message_after_stop_means_already_resumed(self):
        now = 1_797_000_000
        steps = self.steps(now, (14, 400, b'go'), (17, 300, TERMINAL), (14, 100, b'retry'))
        self.assertIsNone(detect.agy_transient(steps))
        steps = self.steps(now, (17, 300, TERMINAL), (101, 100, b'planner response'))
        self.assertIsNone(detect.agy_transient(steps))

    def test_untyped_legacy_steps_use_text_markers(self):
        now = 1_797_000_000
        steps = self.steps(now, (None, 300, b'work'), (None, 200, TERMINAL))
        self.assertEqual('terminal', detect.agy_transient(steps)[0])
        steps = self.steps(now, (None, 300, TERMINAL), (None, 200, b'work'))
        self.assertIsNone(detect.agy_transient(steps))

    def test_quota_deadline_counts_from_refusal_step_not_scan(self):
        now = 1_797_000_000
        state, retry_at, _ = detect.agy_quota(step_payload(now - 86400, INDIVIDUAL), now=now)
        self.assertEqual('quota_confirmed', state)
        self.assertAlmostEqual(now - 86400 + 3600 + 7 * 60 + 11, retry_at, delta=2)


class ScanAntigravityCliTest(unittest.TestCase):
    def store(self, root, conversations):
        import sqlite3
        base = root / '.gemini' / 'antigravity-cli'
        (base / 'conversations').mkdir(parents=True)
        (base / 'presence').mkdir()
        db = sqlite3.connect(base / 'conversation_summaries.db')
        db.execute('CREATE TABLE conversation_summaries (conversation_id TEXT, title TEXT, status TEXT,'
                   ' workspace_uris TEXT, agent_name TEXT, parent_conversation_id TEXT, not_fully_idle INTEGER)')
        for cid, steps in conversations.items():
            db.execute('INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,1)',
                       (cid, 'T ' + cid, 'CASCADE_RUN_STATUS_RUNNING', '["file:///Users/x/agy"]', '', ''))
            conv = sqlite3.connect(base / 'conversations' / (cid + '.db'))
            conv.execute('CREATE TABLE steps (idx INTEGER, step_type INTEGER, status INTEGER, step_payload BLOB)')
            conv.executemany('INSERT INTO steps VALUES (?,?,3,?)', [(i, k, p) for i, (k, p) in enumerate(steps)])
            conv.commit()
            conv.close()
            (base / 'presence' / (cid + '.lock')).touch()
        db.commit()
        db.close()
        return base

    def test_cli_store_is_scanned_with_source_and_presence(self):
        import fcntl
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            now = time.time()
            base = self.store(Path(tmp), {
                'stopped': [(14, step_payload(now - 400, b'go')), (17, step_payload(now - 200, TERMINAL))],
                'open': [(14, step_payload(now - 400, b'go')), (17, step_payload(now - 200, TERMINAL))],
                'resumed': [(14, step_payload(now - 900, b'go')), (17, step_payload(now - 800, INDIVIDUAL)),
                            (14, step_payload(now - 100, b'retry')), (101, step_payload(now - 7000, b'ok'))],
            })
            holder = os.open(base / 'presence' / 'open.lock', os.O_RDONLY)
            try:
                fcntl.flock(holder, fcntl.LOCK_EX)
                result = detect.scan_antigravity_cli(home=base, now=now)
            finally:
                os.close(holder)
            self.assertIsNone(result['error'])
            rows = {s['id']: s for s in result['sessions']}
            self.assertEqual({'stopped', 'open'}, set(rows))
            self.assertEqual('rate_limited', rows['stopped']['state'])
            self.assertIs(False, rows['stopped']['attached'])
            self.assertIs(True, rows['open']['attached'])
            self.assertTrue(all(s['source'] == 'antigravity-cli' for s in rows.values()))
            self.assertFalse(detect.agy_attached(base, 'open'))  # verrou relâché
            self.assertFalse(detect.agy_attached(base, 'absent'))


if __name__ == '__main__':
    unittest.main()
