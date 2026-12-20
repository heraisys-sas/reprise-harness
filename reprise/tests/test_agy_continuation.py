"""Relance agy -r (#598 lot 2) : base SQLite temporaire, faux agy, faux verrou ; aucun agy réel."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agy_continuation as ac  # noqa: E402
import agy_session  # noqa: E402
import detect  # noqa: E402
import scheduler  # noqa: E402

CONV = '3ba9f970-0000-4000-8000-000000000001'
NOW = 1_797_000_000.0


class AgyContinuationTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.cwd = Path(self.dir.name) / 'projet'
        self.cwd.mkdir()
        self.state = Path(self.dir.name) / 'state'
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        scheduler.setup(self.db)
        self.calls = []
        self.attached = False
        self.result = ('done', None)
        for name, value in (('read_key', lambda: 'cle-secrete'), ('_agy_program', lambda: '/fake/agy'),
                            ('resolve', lambda root, cwd: (None, Path('/fake/settings.json'), {}))):
            patcher = mock.patch.object(agy_session, name, side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def row(self, at, step=20, **extra):
        return {'id': CONV, 'provider': 'Antigravity', 'source': 'antigravity-cli', 'cwd': str(self.cwd),
                'state': 'rate_limited', 'retry_source': 'local_backoff', 'interrupted_at': at,
                'interrupted_step': step, 'retry_at': at + 600, **extra}

    def runner(self, argv, env, cwd, log):
        self.calls.append((argv, env, cwd, log))
        return self.result

    def tick(self, now, *rows, error=None):
        return ac.tick(self.db, '/root', self.state, now=now, scan={'sessions': list(rows), 'error': error},
                       attached=lambda base, conv: self.attached, runner=self.runner)

    def events(self):
        return ac.status(self.db)

    def test_503_is_relaunched_on_the_same_conversation_after_ten_minutes(self):
        row = self.row(NOW - 60)
        self.tick(NOW, row)
        self.assertEqual([], self.calls)
        self.assertEqual('scheduled', self.events()[0]['status'])
        self.assertEqual(NOW - 60 + 600, self.events()[0]['due'])
        summary = self.tick(NOW + 600, row)
        self.assertEqual('done', summary['processed'][0]['status'])
        argv, env, cwd, log = self.calls[0]
        self.assertEqual(['/fake/agy', '--settings', '/fake/settings.json', '-r', CONV, '-p'], argv[:6])
        self.assertEqual(['--output-format', 'stream-json'], argv[-2:])
        self.assertIn('503', argv[6])
        self.assertEqual('cle-secrete', env['GEMINI_API_KEY'])
        self.assertNotIn('cle-secrete', ' '.join(argv))
        self.assertEqual(str(self.cwd), cwd)
        self.assertEqual('done', self.events()[0]['status'])
        self.tick(NOW + 1200, row)
        self.assertEqual(1, len(self.calls))   # au plus une relance par événement

    def test_attached_client_defers_without_consuming(self):
        row = self.row(NOW - 700)
        self.attached = True
        summary = self.tick(NOW, row)
        self.assertEqual('deferred', summary['processed'][0]['status'])
        self.assertEqual([], self.calls)
        event = self.events()[0]
        self.assertEqual(('scheduled', NOW + ac.RECHECK), (event['status'], event['due']))
        self.attached = None   # présence indéterminée : même refus
        self.tick(NOW + ac.RECHECK, row)
        self.assertEqual([], self.calls)
        self.attached = False
        self.tick(NOW + 2 * ac.RECHECK, row)
        self.assertEqual(1, len(self.calls))

    def test_new_stops_follow_the_backoff_then_the_daily_budget(self):
        at = NOW
        for count, delay in enumerate(ac.DELAYS):
            row = self.row(at, step=20 + count)
            self.result = ('failed', 'agy a terminé avec le code 1')
            self.tick(at + 1, row)
            self.assertEqual(at + delay, max(e['due'] for e in self.events() if e['status'] == 'scheduled'))
            self.tick(at + delay, row)
            self.assertEqual(count + 1, len(self.calls))
            at += delay + 60
        self.tick(at + 1, self.row(at, step=99))
        self.assertEqual('skipped', self.events()[0]['status'])
        self.tick(at + 7200, self.row(at, step=99))
        self.assertEqual(len(ac.DELAYS), len(self.calls))

    def test_missing_key_waits_with_a_visible_reason(self):
        agy_session.read_key.side_effect = lambda: None
        row = self.row(NOW - 700)
        summary = self.tick(NOW, row)
        self.assertEqual('deferred', summary['processed'][0]['status'])
        self.assertIn('clé', self.events()[0]['reason'])
        self.assertEqual([], self.calls)

    def test_manual_resume_supersedes_but_an_unreadable_scan_does_not(self):
        self.tick(NOW, self.row(NOW - 60))
        self.tick(NOW + 30, error='1 conversation(s) Antigravity illisible(s).')
        self.assertEqual('scheduled', self.events()[0]['status'])
        self.tick(NOW + 60)
        self.assertEqual('superseded', self.events()[0]['status'])
        self.assertEqual([], self.calls)

    def test_only_recent_cli_interruptions_with_a_folder(self):
        self.tick(NOW, self.row(NOW - ac.MAX_AGE - 1))
        self.tick(NOW, self.row(NOW - 60, source='antigravity-app'))
        self.tick(NOW, self.row(NOW - 60, cwd='/nonexistent/folder'))
        self.tick(NOW, self.row(NOW - 60, state='unfinished'))
        self.assertEqual([], self.events())

    def test_quota_waits_for_the_provider_deadline(self):
        row = self.row(NOW - 60, state='quota_confirmed', retry_source='provider', retry_at=NOW + 3 * 3600)
        self.tick(NOW, row)
        self.assertEqual(NOW + 3 * 3600 + ac.QUOTA_MARGIN, self.events()[0]['due'])
        self.tick(NOW + 3 * 3600 + ac.QUOTA_MARGIN, row)
        self.assertIn('limite', self.calls[0][0][6])

    def test_timeout_and_interrupted_tick_are_uncertain_and_never_replayed(self):
        row = self.row(NOW - 700)
        self.result = ('uncertain', 'délai dépassé')
        self.tick(NOW, row)
        self.assertEqual('uncertain', self.events()[0]['status'])
        with self.db:
            self.db.execute("UPDATE agy_continuations SET status='running'")
        self.tick(NOW + 60, row)
        self.assertEqual('uncertain', self.events()[0]['status'])
        self.assertEqual(1, len(self.calls))

    def test_disabled_automation_does_nothing(self):
        with self.db:
            scheduler.put(self.db, 'agy_resume_enabled', False)
        self.assertEqual({'enabled': False}, self.tick(NOW, self.row(NOW - 700)))
        with self.db:
            scheduler.put(self.db, 'agy_resume_enabled', True)
            scheduler.put(self.db, 'auto_enabled', False)
        self.assertEqual({'enabled': False}, self.tick(NOW, self.row(NOW - 700)))
        self.assertEqual([], self.calls)

    def test_codex_reconcile_never_touches_agy_events(self):
        self.db.execute('CREATE TABLE tasks (id TEXT, session TEXT, cwd TEXT, prompt TEXT, due REAL, status TEXT, attempts INTEGER)')
        self.tick(NOW, self.row(NOW - 60))
        before = self.events()
        scheduler.reconcile(self.db, {'sessions': []}, now=NOW)
        self.assertEqual(before, self.events())

    def test_execute_stops_the_process_group_on_timeout(self):
        log = self.state / 'x.log'
        status, reason = ac.execute(['/bin/sleep', '5'], dict(os.environ), str(self.cwd), log, timeout=0.3)
        self.assertEqual('uncertain', status)
        self.assertEqual(0o600, log.stat().st_mode & 0o777)
        self.assertEqual(('done', None), ac.execute(['/usr/bin/true'], dict(os.environ), str(self.cwd), log))
        self.assertEqual('failed', ac.execute(['/usr/bin/false'], dict(os.environ), str(self.cwd), log)[0])


if __name__ == '__main__':
    unittest.main()
