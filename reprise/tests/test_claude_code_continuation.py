"""Relance claude --resume (#575) : base SQLite temporaire, faux claude, faux présence ; aucun claude réel."""
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import claude_code_continuation as cc  # noqa: E402
import scheduler  # noqa: E402

SESSION = '3ba9f970-0000-4000-8000-0000000000aa'
NOW = 1_797_000_000.0
AT = NOW - 4000
RETRY = NOW - 400            # due = RETRY + 300 = NOW - 100


class ClaudeCodeContinuationTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        root = Path(self.dir.name)
        self.cwd = root / 'projet'
        self.cwd.mkdir()
        self.home = root / 'home'
        self.home.mkdir()
        self.state = root / 'state'
        self.projects = root / 'projects'
        self.set_transcript(AT)
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        scheduler.setup(self.db)
        self.enable()
        self.calls = []
        self.attached = False
        self.result = ('done', None)
        self.login = {'logged_in': True}
        self.billing = None

    def enable(self, value=True):
        with self.db:
            scheduler.put(self.db, 'claude_code_resume_enabled', value)

    def set_transcript(self, mtime, session=SESSION):
        folder = self.projects / '-tmp-projet'
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (session + '.jsonl')
        path.write_text('{}\n')
        os.utime(path, (mtime, mtime))

    def row(self, **extra):
        return {'id': SESSION, 'provider': 'Claude Code', 'state': 'rate_limited', 'retry_source': 'provider',
                'interrupted_at': AT, 'retry_at': RETRY, 'cwd': str(self.cwd), **extra}

    def runner(self, argv, env, cwd, log):
        self.calls.append((argv, env, cwd, log))
        return self.result

    def tick(self, now, *rows, error=None, allow_launch=True):
        return cc.tick(self.db, self.state, now=now, scan={'sessions': list(rows), 'error': error},
                       allow_launch=allow_launch, attached=lambda sid, cwd: self.attached, runner=self.runner,
                       program='/fake/claude', auth=lambda *a, **k: self.login, billing=lambda: self.billing,
                       projects=self.projects, home=self.home)

    def events(self):
        return cc.status(self.db)

    def test_opt_in_is_off_by_default(self):
        with sqlite3.connect(':memory:') as fresh:
            scheduler.setup(fresh)
            self.assertFalse(cc.enabled(fresh))
        self.enable(False)
        self.assertEqual({'enabled': False}, self.tick(NOW, self.row()))
        self.assertEqual([], self.calls)

    def test_relaunch_after_grace_with_fixed_safe_command(self):
        self.tick(NOW - 200, self.row())
        self.assertEqual([], self.calls)
        self.assertEqual(RETRY + 300, self.events()[0]['due'])
        self.tick(NOW, self.row())
        argv, env, cwd, _ = self.calls[0]
        self.assertEqual(['/fake/claude', '--resume', SESSION, '--permission-mode', 'dontAsk',
                          '--output-format', 'json', '-p', cc.PROMPT], argv)
        self.assertNotIn('--dangerously-skip-permissions', argv)
        self.assertEqual(str(self.cwd), cwd)
        self.assertEqual('done', self.events()[0]['status'])
        self.tick(NOW + 60, self.row())
        self.assertEqual(1, len(self.calls))   # même événement : jamais rejoué

    def test_environment_is_a_strict_allowlist(self):
        os.environ['ANTHROPIC_API_KEY'] = 'sk-test'
        os.environ['CLAUDE_CODE_USE_BEDROCK'] = '1'
        os.environ['CLAUDE_CODE_MAX_TURNS'] = '1'
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in
                                 ('ANTHROPIC_API_KEY', 'CLAUDE_CODE_USE_BEDROCK', 'CLAUDE_CODE_MAX_TURNS')])
        env = cc.continuation_environment()
        self.assertTrue(set(env) <= set(cc.ENV_KEEP))
        self.assertFalse([k for k in env if k.startswith(('ANTHROPIC_', 'CLAUDE_CODE_'))])

    def test_only_provider_deadlines_with_valid_identity_and_folder(self):
        bad = [self.row(retry_source='local_backoff'), self.row(state='quota_confirmed'),
               self.row(retry_at=None), self.row(retry_at=True), self.row(id=SESSION.upper()),
               self.row(id='-' + SESSION[1:]), self.row(id='pas-un-uuid'), self.row(provider='Codex'),
               self.row(cwd=''), self.row(cwd='relatif'), self.row(cwd=str(self.cwd / 'absent')),
               self.row(cwd=str(self.home)), self.row(cwd='/'), self.row(retry_at=AT - 1)]
        for row in bad:
            self.assertFalse(cc.eligible(row, NOW, self.home), row)
        self.assertTrue(cc.eligible(self.row(), NOW, self.home))
        self.tick(NOW, *bad)
        self.assertEqual([], self.events())

    def test_session_open_or_unknown_defers_without_consuming(self):
        for holder, reason in ((True, 'ouverte'), (None, 'indéterminée')):
            self.attached = holder
            self.tick(NOW, self.row())
            event = self.events()[0]
            self.assertEqual('scheduled', event['status'])
            self.assertIn(reason, event['reason'])
            self.db.execute('UPDATE claude_code_continuations SET due=?', (NOW - 1,))
        self.assertEqual([], self.calls)
        self.attached = False
        self.tick(NOW, self.row())
        self.assertEqual(1, len(self.calls))

    def test_transcript_modified_after_interruption_defers(self):
        self.set_transcript(AT + 600)
        self.tick(NOW, self.row())
        self.assertEqual([], self.calls)
        self.assertIn('transcript', self.events()[0]['reason'])
        self.assertEqual('scheduled', self.events()[0]['status'])

    def test_missing_transcript_defers(self):
        (self.projects / '-tmp-projet' / (SESSION + '.jsonl')).unlink()
        self.tick(NOW, self.row())
        self.assertEqual([], self.calls)
        self.assertEqual('scheduled', self.events()[0]['status'])

    def test_billing_and_auth_gates_defer_without_launch(self):
        self.billing = 'billing_unverified : extra usage actif'
        self.tick(NOW, self.row())
        self.assertIn('billing_unverified', self.events()[0]['reason'])
        self.billing = None
        self.db.execute('UPDATE claude_code_continuations SET due=?', (NOW - 1,))
        self.login = {'logged_in': False, 'reason': 'native_subscription_required'}
        self.tick(NOW, self.row())
        self.assertIn('claude.ai', self.events()[0]['reason'])
        self.assertEqual([], self.calls)
        self.assertEqual('scheduled', self.events()[0]['status'])

    def test_overage_is_refused_only_when_explicitly_active(self):
        self.assertTrue(cc.overage_active({'cachedUsageUtilization': {'utilization': {'extra_usage': {'is_enabled': True}}}}))
        self.assertFalse(cc.overage_active({'cachedUsageUtilization': {'utilization': {'extra_usage': {'is_enabled': False}}}}))
        self.assertFalse(cc.overage_active({}))
        path = Path(self.dir.name) / 'claude.json'
        path.write_text(json.dumps({'cachedUsageUtilization': {'utilization': {'extra_usage': {'is_enabled': True}}}}))
        self.assertIn('billing_unverified', cc.billing_check(path))
        self.assertIsNone(cc.billing_check(Path(self.dir.name) / 'absent.json'))

    def test_two_launches_per_session_per_day(self):
        cc.setup(self.db)
        for index in range(2):
            self.db.execute("INSERT INTO claude_code_continuations VALUES (?,?,?,?,?,?,?,?,?,?,NULL)",
                            ('k%d' % index, SESSION, 1.0, 2.0, str(self.cwd), 3.0, 'done', 1.0, 1.0, NOW - 3600))
        self.tick(NOW, self.row())
        event = next(e for e in self.events() if e['event_key'] not in ('k0', 'k1'))
        self.assertEqual('expired', event['status'])
        self.assertEqual([], self.calls)

    def test_unreadable_scan_never_supersedes_but_clean_scan_does(self):
        self.tick(NOW - 200, self.row())
        self.tick(NOW - 190, error='Sessions illisibles')
        self.assertEqual('scheduled', self.events()[0]['status'])
        self.tick(NOW - 180)
        self.assertEqual('superseded', self.events()[0]['status'])
        self.tick(NOW, self.row())
        self.assertEqual([], self.calls)

    def test_new_interruption_gets_a_new_event_key(self):
        self.assertNotEqual(cc.event_key(self.row()), cc.event_key(self.row(retry_at=RETRY + 1)))
        self.assertNotEqual(cc.event_key(self.row()), cc.event_key(self.row(interrupted_at=AT + 1)))

    def test_old_events_expire_from_due(self):
        late = RETRY + 300 + cc.MAX_AGE + 1
        self.tick(late, self.row())
        self.assertEqual([], self.calls)
        self.tick(NOW - 200, self.row(retry_at=RETRY))
        self.db.execute("UPDATE claude_code_continuations SET status='scheduled', due=?", (NOW - 100,))
        cc.run_due(self.db, self.state, NOW + cc.MAX_AGE + 1, {'sessions': []}, allow_launch=False)
        self.assertEqual('expired', self.events()[0]['status'])

    def test_interrupted_tick_is_uncertain_and_never_replayed(self):
        self.tick(NOW - 200, self.row())
        self.db.execute("UPDATE claude_code_continuations SET status='running', started_at=?", (NOW,))
        self.tick(NOW + 10, self.row())
        self.assertEqual('uncertain', self.events()[0]['status'])
        self.assertEqual([], self.calls)

    def test_budget_flag_reconciles_but_does_not_launch(self):
        summary = self.tick(NOW, self.row(), allow_launch=False)
        self.assertEqual([], self.calls)
        self.assertEqual(1, len(summary['created']))
        self.assertEqual('scheduled', self.events()[0]['status'])
        self.assertFalse(cc.launched(summary))
        self.tick(NOW + 1, self.row())
        self.assertEqual(1, len(self.calls))

    def test_one_launch_per_tick(self):
        other = '3ba9f970-0000-4000-8000-0000000000bb'
        self.set_transcript(AT, other)
        summary = self.tick(NOW, self.row(), self.row(id=other))
        self.assertEqual(1, len(self.calls))
        self.assertTrue(cc.launched(summary))

    def test_failed_result_is_final_and_not_rescheduled(self):
        self.result = ('failed', 'refus quota à la relance ; aucune replanification immédiate')
        self.tick(NOW, self.row())
        self.assertEqual('failed', self.events()[0]['status'])
        self.tick(NOW + 700, self.row())
        self.assertEqual(1, len(self.calls))

    def run_fake(self, body, code=0):
        program = Path(self.dir.name) / 'fake-claude'
        program.write_text("#!/bin/sh\ncat <<'EOF'\n%s\nEOF\nexit %d\n" % (body, code))
        program.chmod(0o700)
        log = self.state / 'claude-code-continuations' / 'k.json'
        result = cc.execute([str(program)], {'PATH': os.environ['PATH']}, self.dir.name, log, timeout=20)
        return result, log

    def test_execute_keeps_metadata_only_in_a_private_log(self):
        body = json.dumps({'type': 'result', 'is_error': False, 'subtype': 'success', 'result': 'SECRET-CORPS'})
        (status, reason), log = self.run_fake(body)
        self.assertEqual(('done', None), (status, reason))
        text = log.read_text()
        self.assertNotIn('SECRET', text)
        meta = json.loads(text)
        self.assertEqual({'pid', 'returncode', 'duration_s', 'is_error', 'subtype'}, set(meta))
        self.assertEqual(0, meta['returncode'])
        self.assertEqual(0o600, stat.S_IMODE(log.stat().st_mode))

    def test_execute_classifies_quota_refusal_as_failed(self):
        body = json.dumps({'type': 'result', 'is_error': True, 'subtype': 'success',
                           'result': 'Claude usage limit reached', 'api_error_status': 429})
        (status, reason), log = self.run_fake(body, code=1)
        self.assertEqual('failed', status)
        self.assertIn('refus quota', reason)
        self.assertNotIn('usage limit', log.read_text())

    def test_execute_timeout_is_uncertain(self):
        program = Path(self.dir.name) / 'slow-claude'
        program.write_text('#!/bin/sh\nsleep 30\n')
        program.chmod(0o700)
        status, reason = cc.execute([str(program)], {'PATH': os.environ['PATH']}, self.dir.name,
                                    self.state / 'claude-code-continuations' / 't.json', timeout=1)
        self.assertEqual('uncertain', status)


if __name__ == '__main__':
    unittest.main()
