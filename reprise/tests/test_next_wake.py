"""next-wake.json (#575) : lecture seule des échéances planifiées, écriture atomique 0600."""
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agy_continuation  # noqa: E402
import claude_code_continuation  # noqa: E402
import next_wake  # noqa: E402
import scheduler  # noqa: E402

NOW = 1_797_000_000.0


class NextWakeTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.state = Path(self.dir.name) / 'state'
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        scheduler.setup(self.db)
        self.db.execute('CREATE TABLE tasks (id TEXT PRIMARY KEY, session TEXT, cwd TEXT, prompt TEXT, due REAL, '
                        'status TEXT, attempts INTEGER DEFAULT 0)')
        agy_continuation.setup(self.db)
        claude_code_continuation.setup(self.db)

    def task(self, session, due, status='ready'):
        self.db.execute('INSERT INTO tasks VALUES (?,?,?,?,?,?,0)', (session, session, '/x', 'p', due, status))

    def agy(self, conversation, due, status='scheduled'):
        self.db.execute('INSERT INTO agy_continuations VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL)',
                        ('a' + conversation, conversation, 'quota', 1.0, '/x', due, status, 1.0, 1.0))

    def claude(self, session, due, status='scheduled'):
        self.db.execute('INSERT INTO claude_code_continuations VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL)',
                        ('c' + session, session, 1.0, 2.0, '/x', due, status, 1.0, 1.0))

    def flag(self, key, value):
        with self.db:
            scheduler.put(self.db, key, value)

    def test_nothing_scheduled_writes_an_explicit_null(self):
        data = next_wake.write(self.db, self.state, now=NOW)
        on_disk = json.loads((self.state / 'next-wake.json').read_text())
        self.assertEqual(data, on_disk)
        self.assertEqual({'schema_version': 1, 'generated_at': NOW, 'next_due': None, 'next_due_iso': None,
                          'source': None, 'candidates': []}, on_disk)

    def test_earliest_due_across_enabled_adapters(self):
        self.flag('claude_code_resume_enabled', True)
        self.task('codex-1', NOW + 900)
        self.task('codex-2', NOW + 50, 'waiting_quota')
        self.agy('agy-1', NOW + 300)
        self.claude('claude-1', NOW + 100)
        data = next_wake.write(self.db, self.state, now=NOW)
        self.assertEqual(NOW + 50, data['next_due'])
        self.assertEqual('codex', data['source'])
        self.assertEqual(['codex', 'claude-code', 'antigravity', 'codex'], [c['source'] for c in data['candidates']])
        self.assertEqual('2026-12-11T14:40:50Z', data['next_due_iso'])

    def test_claude_code_is_opt_in_and_only_scheduled_events_count(self):
        self.claude('claude-1', NOW + 10)
        self.assertEqual([], next_wake.document(self.db, NOW)['candidates'])
        self.flag('claude_code_resume_enabled', True)
        self.claude('claude-2', NOW + 5, 'done')
        self.assertEqual(['claude-1'], [c['id'] for c in next_wake.document(self.db, NOW)['candidates']])
        self.assertEqual('claude-code', next_wake.document(self.db, NOW)['source'])

    def test_disabled_scheduler_hides_every_adapter(self):
        self.flag('auto_enabled', False)
        self.flag('claude_code_resume_enabled', True)
        self.task('codex-1', NOW + 1)
        self.agy('agy-1', NOW + 2)
        self.claude('claude-1', NOW + 3)
        self.assertIsNone(next_wake.document(self.db, NOW)['next_due'])

    def test_agy_switch_is_respected_and_autoclaw_is_never_listed(self):
        self.flag('agy_resume_enabled', False)
        self.agy('agy-1', NOW + 2)
        data = next_wake.document(self.db, NOW)
        self.assertEqual([], data['candidates'])
        self.assertNotIn('autoclaw', json.dumps(data).lower())

    def test_missing_adapter_tables_are_tolerated(self):
        bare = sqlite3.connect(':memory:')
        self.addCleanup(bare.close)
        scheduler.setup(bare)
        self.assertIsNone(next_wake.document(bare, NOW)['next_due'])

    def test_invalid_due_values_are_ignored(self):
        self.task('bad', None)
        self.task('nan', float('nan'))
        self.task('ok', NOW + 1)
        self.assertEqual(['ok'], [c['id'] for c in next_wake.document(self.db, NOW)['candidates']])

    def test_file_is_private_atomic_and_never_follows_a_symlink(self):
        self.state.mkdir()
        victim = Path(self.dir.name) / 'victime'
        victim.write_text('intact')
        (self.state / 'next-wake.json').symlink_to(victim)
        stale = self.state / ('.next-wake.json.%d.tmp' % os.getpid())
        stale.symlink_to(victim)
        next_wake.write(self.db, self.state, now=NOW)
        target = self.state / 'next-wake.json'
        self.assertFalse(target.is_symlink())
        self.assertEqual('intact', victim.read_text())
        self.assertEqual(0o600, stat.S_IMODE(target.stat().st_mode))
        self.assertEqual(['next-wake.json'], sorted(p.name for p in self.state.iterdir()))

    def test_rewrites_replace_the_previous_document(self):
        next_wake.write(self.db, self.state, now=NOW)
        self.task('codex-1', NOW + 10)
        next_wake.write(self.db, self.state, now=NOW + 1)
        data = json.loads((self.state / 'next-wake.json').read_text())
        self.assertEqual(NOW + 10, data['next_due'])
        self.assertEqual(NOW + 1, data['generated_at'])


if __name__ == '__main__':
    unittest.main()
