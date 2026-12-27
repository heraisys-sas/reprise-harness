"""#711 : processus restés après un tour d'agent, avec de vrais processus."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_worker
import dsh_expert
import leftovers
from support_sandbox import IN_SANDBOX, process_table

CANARY = 'canari-711-secret'
# Faux agent : un enfant par drapeau (True = sa propre session), puis `life` secondes de travail.
AGENT = '''import json, subprocess, sys, time
flags, life, path = json.loads(sys.argv[1])
null = subprocess.DEVNULL
pids = [subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', %r], start_new_session=flag,
                         stdin=null, stdout=null, stderr=null).pid for flag in flags]
open(path, 'w').write(json.dumps(pids))
print('{"type": "x"}', flush=True)
time.sleep(life)
''' % CANARY
# Un intermédiaire lance l'enfant détaché puis meurt pendant le tour.
MIDDLE = '''import subprocess, sys, time
null = subprocess.DEVNULL
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True,
                         stdin=null, stdout=null, stderr=null)
open(sys.argv[1], 'w').write('[%d]' % child.pid)
time.sleep(.6)
'''


def alive(pid):
    try:
        return leftovers.table()[pid][2] is False
    except KeyError:
        return False


class LeftoversTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / 'pids.json'
        self.addCleanup(self.reap)
        faster = patch.object(leftovers, 'INTERVAL', .1)  # les faux tours durent moins d'une seconde
        faster.start()
        self.addCleanup(faster.stop)
        self.ps_table = leftovers.table
        if IN_SANDBOX:  # `ps` y est interdit : mêmes vrais processus, lus par libproc
            native = patch.object(leftovers, 'table', process_table)
            native.start()
            self.addCleanup(native.stop)

    def reap(self):
        for pid in json.loads(self.path.read_text()) if self.path.exists() else ():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def turn(self, launcher, flags, life=.3, command=None, timeout=20):
        command = command or [sys.executable, '-c', AGENT, json.dumps([flags, life, str(self.path)])]
        receipt = {}
        env = dict(os.environ, SECRET=CANARY)
        if launcher == 'dsh':
            answer = dsh_expert.run(command, self.root, env, 'q', timeout, receipt=receipt)[0]
        else:
            answer = claude_worker.stream(command, self.root, env, 'q', time.monotonic() + timeout,
                                          lambda event: True, receipt=receipt)
        return answer, receipt

    def test_ordinary_child_is_killed_and_detached_child_is_counted(self):
        for launcher in ('dsh', 'worker'):
            with self.subTest(launcher=launcher):
                code, receipt = self.turn(launcher, [False, True])
                ordinary, detached = json.loads(self.path.read_text())
                self.assertEqual((code, receipt['processes_left']), (0, 1))
                self.assertEqual([item['pid'] for item in receipt['processes_left_ids']], [detached])
                self.assertFalse(alive(ordinary))
                self.assertTrue(alive(detached))  # compté, jamais arrêté
                self.assertNotIn(CANARY, json.dumps(receipt))
                self.assertNotIn(str(self.root), json.dumps(receipt))
                self.reap()

    def test_nothing_left_is_zero_without_waiting(self):
        for launcher in ('dsh', 'worker'):
            with self.subTest(launcher=launcher), patch.object(leftovers, 'time') as clock:
                self.assertEqual(self.turn(launcher, [False])[1], {'processes_left': 0})
                clock.sleep.assert_not_called()

    def test_child_stays_attributed_after_its_parent_died(self):
        command = [sys.executable, '-c', 'import subprocess, sys, time\nsubprocess.run([sys.executable, "-c", %r, %r])\n'
                   'time.sleep(.3)' % (MIDDLE, str(self.path))]
        self.assertEqual(self.turn('dsh', None, command=command)[1]['processes_left'], 1)

    def cut(self, command, timeout=1.5):
        receipt = {}
        with self.assertRaises(dsh_expert.TurnTimeout):
            dsh_expert.run(command, self.root, dict(os.environ), 'q', timeout, receipt=receipt)
        return receipt

    def test_deadline_stops_the_running_command_and_its_children(self):
        # Comme DSH : la commande a son propre groupe, et un enfant.
        shell = 'import subprocess, sys; subprocess.run([sys.executable, "-c", "import time; time.sleep(60)"])'
        code = ('import json, subprocess, sys, time\n'
                'p = subprocess.Popen([sys.executable, "-c", %r], start_new_session=True)\n'
                'open(%r, "w").write(json.dumps([p.pid]))\ntime.sleep(30)' % (shell, str(self.path)))
        receipt = self.cut([sys.executable, '-c', code])
        self.assertEqual(receipt, {'processes_left': 0, 'processes_stopped': 2})
        self.assertFalse(alive(json.loads(self.path.read_text())[0]))

    def test_deadline_spares_what_already_left_the_agent(self):
        # Le parent est mort : programme en arrière-plan, peut-être voulu. Compté, pas arrêté.
        code = ('import subprocess, sys, time\nsubprocess.run([sys.executable, "-c", %r, %r])\ntime.sleep(30)'
                % (MIDDLE, str(self.path)))
        receipt = self.cut([sys.executable, '-c', code], timeout=2.5)
        self.assertEqual(receipt['processes_left'], 1)
        self.assertNotIn('processes_stopped', receipt)
        self.assertTrue(alive(json.loads(self.path.read_text())[0]))

    def test_worker_deadline_stops_nothing_more(self):
        receipt = {}
        command = [sys.executable, '-c', AGENT, json.dumps([[True], 30, str(self.path)])]
        with self.assertRaises(TimeoutError):
            claude_worker.stream(command, self.root, dict(os.environ), 'q', time.monotonic() + 1.5,
                                 lambda event: True, receipt=receipt)
        self.assertEqual(receipt['processes_left'], 1)
        self.assertTrue(alive(json.loads(self.path.read_text())[0]))

    def test_doubt_stops_nothing(self):
        before = {10: (1, 'A', False), 11: (10, 'A', False)}
        cases = {'numéro réutilisé': {'return_value': {11: (1, 'B', False)}}, 'relevé en échec': {'side_effect': OSError}}
        for name, after in cases.items():
            with self.subTest(name), patch.object(leftovers.os, 'kill') as kill:
                with patch.object(leftovers, 'table', return_value=before):
                    watch = leftovers.Watch(10)
                    watch.stop()
                with patch.object(leftovers, 'table', **after):
                    self.assertEqual(watch.stop_current(), 0)
                kill.assert_not_called()

    def test_failed_or_unreadable_ps_is_unknown_and_keeps_the_answer(self):
        broken = {'erreur': {'side_effect': OSError('x')},
                  'délai': {'side_effect': subprocess.TimeoutExpired('ps', 1)},
                  'illisible': {'return_value': subprocess.CompletedProcess([], 0, stdout='12 abc\n')},
                  'vide': {'return_value': subprocess.CompletedProcess([], 0, stdout='')}}
        for name, answer in broken.items():
            with self.subTest(name), patch.object(leftovers, 'table', self.ps_table), \
                    patch.object(leftovers.subprocess, 'run', **answer):
                self.assertEqual(self.turn('dsh', []), (0, {'processes_left': None}))

    def test_one_failed_sample_is_not_reported_as_zero(self):
        real, calls = leftovers.table, []

        def flaky():
            calls.append(1)
            if len(calls) == 2:
                raise ValueError
            return real()
        with patch.object(leftovers, 'table', flaky):
            self.assertEqual(self.turn('dsh', [])[1], {'processes_left': None})

    def test_reused_pid_and_zombie_are_not_counted(self):
        rows = {10: (1, 'A', False), 11: (10, 'A', False), 12: (10, 'A', False), 13: (10, 'A', False)}
        later = {11: (1, 'B', False), 12: (1, 'A', True), 13: (1, 'A', False)}
        with patch.object(leftovers, 'SETTLE', 0), patch.object(leftovers, 'table', return_value=rows) as table:
            watch = leftovers.Watch(10)
            watch.stop()
            table.return_value = later
            self.assertEqual([item['pid'] for item in watch.result()['processes_left_ids']], [13])

    def test_without_receipt_nothing_is_measured(self):
        with patch.object(leftovers, 'Watch', side_effect=AssertionError):
            self.assertEqual(dsh_expert.run([sys.executable, '-c', ''], self.root, dict(os.environ), 'q', 20)[0], 0)


if __name__ == '__main__':
    unittest.main()
