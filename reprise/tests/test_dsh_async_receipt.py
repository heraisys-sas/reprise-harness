"""#646 : reprise_delegate dsh en return_mode="receipt" (runner détaché réel, faux lanceur dsh)."""
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import dsh_jobs
import expert_mcp
from test_dsh_expert import FLASH, Fixture

SECRET_QUESTION = 'question-qui-ne-doit-pas-apparaitre-sur-argv'


class AsyncReceipt(Fixture):
    def setUp(self):
        super().setUp()
        self.scenario('completed', text='ANSWER courte')
        self.bridge = expert_mcp.Bridge(self.project, {}, self.state, dsh_program=str(self.program),
                                        automatic_fallback_enabled=False)  # aucun repli réel en test
        self.addCleanup(self.bridge.close)
        self.addCleanup(self.stop_runners)  # avant la fermeture du pont et du répertoire

    def stop_runners(self):
        for pid, status in self.bridge.db.execute('SELECT pid,status FROM dsh_jobs').fetchall():
            if status == 'running' and pid:
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass

    def delegate(self, key, question=SECRET_QUESTION, mode='receipt', **extra):
        return self.bridge.call('reprise_delegate', dict(
            {'question': question, 'kind': 'expertise', 'request_key': key, 'backend': 'dsh',
             'dsh_route': FLASH, 'return_mode': mode}, **extra))

    def wait(self, key, seconds=30):
        return self.bridge.call('wait_result', {'request_key': key, 'wait_seconds': seconds})

    def ledger(self, key):
        return self.bridge.call('reprise_requests', {'request_key': key})

    def test_immediate_admission_then_terminal_and_followup(self):
        self.scenario('completed', text='ANSWER courte', delay=5)
        spawned = []
        real = subprocess.Popen

        def spy(command, *args, **options):
            payload = Path(command[-1])
            if payload.parent.name == dsh_jobs.JOB_DIR:  # Popen sert aussi à git
                spawned.append((command, options, stat.S_IMODE(payload.stat().st_mode), payload))
            return real(command, *args, **options)

        started = time.monotonic()
        with patch.object(dsh_jobs.subprocess, 'Popen', side_effect=spy):
            admitted = self.delegate('a-1', wait_seconds=30, execution_seconds=60)
        self.assertLess(time.monotonic() - started, 3)  # le tour dure au moins 5 s
        self.assertEqual((admitted['status'], admitted['state'], admitted['response'], admitted['backend'],
                          admitted['dispatch'], admitted['automatic_fallback']),
                         ('admitted', 'running', None, 'dsh', 'async_subprocess', False))
        self.assertEqual(admitted['next_call'], {'tool': 'wait_result', 'request_key': 'a-1'})
        self.assertIsInstance(admitted['runner_pid'], int)
        command, options, mode, payload = spawned[0]
        self.assertEqual(command[:4], [sys.executable, '-E', '-s', '-B'])
        self.assertNotIn(SECRET_QUESTION, ' '.join(command))
        self.assertEqual(mode, 0o600)
        self.assertTrue(options['start_new_session'])
        self.assertFalse(options.get('shell'))
        self.assertNotIn('OPENAI_API_KEY', options['env'])
        self.assertNotIn('DEEPSEEK_API_KEY', options['env'])

        pending = self.wait('a-1', 0.3)
        self.assertEqual((pending['status'], pending['state'], pending['next_action']),
                         ('timeout', 'pending', 'wait_result'))
        done = self.wait('a-1')
        self.assertEqual((done['status'], done['state'], done['response'], done['resumable']),
                         ('finished', 'recorded', 'ANSWER courte', True), done)
        self.assertFalse(payload.exists())
        self.assertEqual(self.ledger('a-1')['state'], 'recorded')
        self.assertEqual(self.bridge.db.execute('SELECT COUNT(*) FROM expert_active_turns').fetchone()[0], 0)
        self.assertEqual(self.bridge.db.execute(
            "SELECT terminal_state FROM routing_events WHERE request_key='a-1'").fetchone()[0], 'finished')
        self.assertNotIn('sk-should-not-leak', self.bridge.db.execute(
            'SELECT result_json FROM dsh_jobs').fetchone()[0])
        # Rejeu de la même clé : reçu terminal, aucun second lancement.
        again = self.delegate('a-1', wait_seconds=30, execution_seconds=60)
        self.assertEqual(again['status'], 'finished')
        self.assertEqual(len(self.calls()), 1)

        self.scenario('completed', text='SUITE')
        follow = self.bridge.call('reprise_followup', {
            'question': 'Next', 'thread_id': done['thread_id'], 'backend': 'dsh', 'request_key': 'a-2',
            'return_mode': 'receipt'})
        self.assertEqual(follow['status'], 'admitted', follow)
        self.assertEqual(self.wait('a-2')['response'], 'SUITE')
        self.assertIn('--session-id', self.calls()[-1]['argv'])

    def test_no_second_execution_while_running(self):
        self.scenario('completed', text='ok', delay=3)
        self.delegate('b-1')
        replay = self.delegate('b-1')
        self.assertEqual((replay['status'], replay['next_call']['request_key']), ('admitted', 'b-1'))
        manifest = self.bridge.call('reprise_requests', {'request_key': 'b-1', 'view': 'receipt'})
        self.assertEqual((manifest['state'], manifest['next_action']), ('running', 'wait_result'))
        other = self.delegate('b-2')  # équivalente sous une nouvelle clé
        self.assertEqual(other['status'], 'indeterminate')  # un créneau est libre, mais jamais deux fois le même travail
        self.assertEqual([row[0] for row in self.bridge.db.execute(
            'SELECT request_key FROM expert_active_turns')], ['b-1'])
        with self.assertRaisesRegex(ValueError, 'permitted=wait_result'):
            self.bridge.call('reprise_requests', {'request_key': 'b-1', 'acknowledge': True})
        self.assertEqual(self.wait('b-1')['status'], 'finished')
        self.assertEqual(len(self.calls()), 1)

    def test_instant_runner_terminal_is_not_overwritten_by_admission(self):
        finish = self.bridge.requests.finish

        def late(key, result):
            time.sleep(1.5)  # le runner termine avant l'écriture de l'admission
            return finish(key, result)

        with patch.object(self.bridge.requests, 'finish', side_effect=late):
            self.delegate('c-1')
        self.assertEqual(self.wait('c-1')['status'], 'finished')
        self.assertEqual(self.ledger('c-1')['result']['status'], 'finished')

    def test_deadline_keeps_the_session_for_followup(self):
        self.scenario('hang')
        self.delegate('t-1', execution_seconds=2)
        cut = self.wait('t-1')
        self.assertEqual((cut['status'], cut['state'], cut['resumable'], cut['next_action']),
                         ('timed_out', 'recorded', True, 'reprise_followup'), cut)
        self.assertEqual(cut['partial_response'], 'CONSTAT PARTIEL')
        self.scenario('completed', text='SUITE')
        follow = self.bridge.call('reprise_followup', {
            'question': 'Continue', 'thread_id': cut['thread_id'], 'backend': 'dsh', 'request_key': 't-2',
            'return_mode': 'receipt'})
        self.assertEqual(follow['status'], 'admitted', follow)
        self.assertEqual(self.wait('t-2')['response'], 'SUITE')
        argv = self.calls()[-1]['argv']
        self.assertEqual(argv[argv.index('--session-id') + 1], cut['thread_id'])

    def test_killed_runner_is_indeterminate_and_frees_the_slot(self):
        self.scenario('hang')
        pid = self.delegate('d-1')['runner_pid']
        marker = self.bin / 'child.pid'
        for _ in range(200):
            if marker.exists() and marker.read_text():
                break
            time.sleep(0.05)
        group = os.getpgid(int(marker.read_text()))
        self.addCleanup(lambda: os.killpg(group, signal.SIGKILL))  # dsh survit au runner tué
        os.kill(pid, signal.SIGKILL)  # pont toujours vivant : cas du zombie
        started = time.monotonic()
        lost = self.wait('d-1', 20)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual((lost['status'], lost['state']), ('indeterminate', 'indeterminate'), lost)
        self.assertEqual(self.ledger('d-1')['state'], 'indeterminate')
        self.scenario('completed', text='ok')
        self.assertEqual(self.delegate('d-2', question='autre', mode='full')['status'], 'finished')

    def test_dead_runner_of_another_project_does_not_keep_the_slot(self):
        self.scenario('hang')
        pid = self.delegate('j-1')['runner_pid']
        marker = self.bin / 'child.pid'
        for _ in range(200):
            if marker.exists() and marker.read_text():
                break
            time.sleep(0.05)
        group = os.getpgid(int(marker.read_text()))
        self.addCleanup(lambda: os.killpg(group, signal.SIGKILL))
        os.kill(pid, signal.SIGKILL)
        for _ in range(100):  # récolte par le thread du pont
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        other = expert_mcp.Bridge(self.other, {}, self.state, dsh_program=str(self.program),
                                  automatic_fallback_enabled=False)
        self.addCleanup(other.close)
        self.scenario('completed', text='ok')
        result = other.call('reprise_delegate', {'question': 'Q', 'kind': 'expertise', 'request_key': 'j-2',
                                                 'backend': 'dsh', 'dsh_route': FLASH})
        self.assertEqual(result['status'], 'finished', result)

    def test_operator_cli_path_stays_synchronous(self):
        self.bridge.client_source = 'cli'
        with patch.object(dsh_jobs, 'spawn') as spawn:
            receipt = self.delegate('k-1')
        spawn.assert_not_called()
        self.assertEqual((receipt['status'], receipt['state']), ('finished', 'recorded'))

    def test_failure_and_changed_inputs_are_reported_by_the_runner(self):
        self.scenario('quota')
        self.delegate('e-1')
        self.assertEqual(self.wait('e-1')['status'], 'quota_blocked')
        (self.project / 'f.txt').write_text('avant')
        self.scenario('completed', text='ok', delay=2)
        self.delegate('e-2', paths=['f.txt'])
        (self.project / 'f.txt').write_text('après')
        self.assertEqual(self.wait('e-2')['status'], 'needs_review')

    def test_long_answer_is_read_by_pages(self):
        self.scenario('completed')  # plus de 9000 caractères
        self.delegate('f-1')
        done = self.wait('f-1')
        self.assertEqual((done['status'], done['truncated']), ('finished', True))
        page = self.bridge.call('reprise_requests', {'request_key': 'f-1', 'view': 'page'})
        self.assertEqual(page['result_sha256'], done['result_sha256'])

    def test_preflight_refusal_stays_immediate(self):
        self.profile('reprise-dsh', ['@deepseek-ai/dsh-base'])
        with patch.object(dsh_jobs, 'spawn') as spawn, patch('apple_expert.configured', return_value=False):
            refused = self.delegate('g-1')
        spawn.assert_not_called()
        self.assertEqual(refused['status'], 'engine_unavailable')

    def test_full_mode_stays_synchronous_with_bounded_budget(self):
        answer = {'status': 'finished', 'response': 'sync', 'resumable': False}
        with patch('dsh_expert.review', return_value=answer) as review, \
                patch.object(dsh_jobs, 'spawn') as spawn:
            for key, extra, expected in (('h-1', {}, 900), ('h-2', {'execution_seconds': 45}, 45),
                                         ('h-3', {'execution_seconds': 9999, 'wait_seconds': 5}, 900)):
                result = self.delegate(key, question=key, mode='full', **extra)
                self.assertEqual((result['status'], result['response']), ('finished', 'sync'))
                self.assertEqual(review.call_args.kwargs['timeout'], expected)
        spawn.assert_not_called()

    def test_other_budgets_stay_refused(self):
        with self.assertRaises(expert_mcp.BudgetNotSupported):
            self.delegate('i-1', execution_seconds=10, wait_seconds=20, stop_on_deadline=True)
        with self.assertRaises(expert_mcp.BudgetNotSupported):
            self.delegate('i-2', inactivity_seconds=10)
        self.assertEqual(self.calls(), [])


if __name__ == '__main__':
    unittest.main()
