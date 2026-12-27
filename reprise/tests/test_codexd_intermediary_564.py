"""#564 lot 4 : codexd via l'intermédiaire `reprise service-run codexd` (garde-fou d'orphelin)."""
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import codex_daemon  # noqa: E402
import managed_services  # noqa: E402
from support_sandbox import IN_SANDBOX, process_table  # noqa: E402

FAKE_CODEX = """#!/bin/sh
echo $$ > "$FAKE_PID_FILE"
printf '%s\\n' "$@" > "$FAKE_ARGS_FILE"
env > "$FAKE_ENV_FILE"
exec sleep 60
"""

# Intermédiaire lancé comme Reprise le ferait (managed_services.main), binaire codex factice.
INTERMEDIARY = """
import os, sys
sys.path.insert(0, %(root)r)
import codex_daemon, managed_services
codex_daemon.CANDIDATES = (%(fake)r,)
codex_daemon.default_socket = lambda: %(sock)r
sys.exit(managed_services.main(['codexd']))
"""

# « Reprise » factice : père de l'intermédiaire, lui passe son pid comme le fait ChildService.
FAKE_REPRISE = """
import os, subprocess, sys, time
env = dict(os.environ, REPRISE_PARENT_PID=str(os.getpid()))
child = subprocess.Popen([sys.executable, '-B', '-c', %(code)r], env=env)
open(%(pidfile)r, 'w').write(str(child.pid))
time.sleep(60)
"""


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # Un zombie non récolté compte comme mort.
    if IN_SANDBOX:  # `ps` y est interdit
        row = process_table().get(pid)
        return row is not None and not row[2]
    state = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith('Z')


def wait_for(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


class CodexdUnitTest(unittest.TestCase):
    def test_service_is_registered_with_its_guard_exit(self):
        self.assertIn('codexd', managed_services.SERVICES)
        self.assertIs(managed_services.RUNNERS['codexd'], managed_services._codexd)
        self.assertIs(managed_services.GUARD_EXITS['codexd'], managed_services._codexd_guard_exit)

    def test_guard_installed_with_codexd_exit(self):
        install = mock.Mock()
        with mock.patch.dict(managed_services.RUNNERS, {'codexd': mock.Mock(return_value=0)}):
            managed_services.main(['codexd'], environ={'REPRISE_PARENT_PID': '4242'}, install=install)
        self.assertIs(install.call_args.kwargs['on_exit'], managed_services._codexd_guard_exit)

    def test_missing_binary_is_unavailable_without_launch(self):
        popen = mock.Mock()
        code = codex_daemon.serve_supervised(candidates=('/nonexistent/codex',), popen=popen,
                                             install_signal=mock.Mock(), setpgid=mock.Mock())
        self.assertEqual(code, codex_daemon.UNAVAILABLE_EXIT)
        self.assertEqual(code, managed_services.UNAVAILABLE_EXIT)
        popen.assert_not_called()

    def test_argv_and_api_variables_stripped(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / 'codex'
            fake.write_text('#!/bin/sh\n')
            fake.chmod(0o755)
            child = mock.Mock()
            child.wait.return_value = 0
            child.poll.return_value = 0
            popen = mock.Mock(return_value=child)
            code = codex_daemon.serve_supervised(
                candidates=(str(fake),), popen=popen, install_signal=mock.Mock(), setpgid=mock.Mock(),
                environ={'OPENAI_API_KEY': 'k', 'OPENAI_BASE_URL': 'u', 'REPRISE_PARENT_PID': '1', 'KEEP': 'yes'})
        self.assertEqual(code, 0)
        argv = popen.call_args.args[0]
        self.assertEqual(argv[:3], [str(fake), 'app-server', '--listen'])
        self.assertTrue(argv[3].startswith('unix://') and argv[3].endswith('codex-app-server.sock'))
        env = popen.call_args.kwargs['env']
        self.assertNotIn('OPENAI_API_KEY', env)
        self.assertNotIn('OPENAI_BASE_URL', env)
        self.assertNotIn('REPRISE_PARENT_PID', env)
        self.assertEqual(env['KEEP'], 'yes')
        self.assertNotIn('start_new_session', popen.call_args.kwargs)

    def test_reserved_exit_codes_become_ordinary_failures(self):
        for reserved in (73, 78):
            child = mock.Mock()
            child.wait.return_value = reserved
            child.poll.return_value = reserved
            with tempfile.TemporaryDirectory() as tmp:
                fake = Path(tmp) / 'codex'
                fake.write_text('#!/bin/sh\n')
                fake.chmod(0o755)
                code = codex_daemon.serve_supervised(candidates=(str(fake),), popen=mock.Mock(return_value=child),
                                                     install_signal=mock.Mock(), setpgid=mock.Mock(), environ={})
            self.assertEqual(code, 1)

    def test_codex_exit_code_is_returned(self):
        child = mock.Mock()
        child.wait.return_value = 3
        child.poll.return_value = 3
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / 'codex'
            fake.write_text('#!/bin/sh\n')
            fake.chmod(0o755)
            code = codex_daemon.serve_supervised(candidates=(str(fake),), popen=mock.Mock(return_value=child),
                                                 install_signal=mock.Mock(), setpgid=mock.Mock(), environ={})
        self.assertEqual(code, 3)


@unittest.skipUnless(sys.platform == 'darwin', 'kqueue / process groups (macOS)')
class CodexdProcessTest(unittest.TestCase):
    """Processus réels : un faux binaire codex (sh + sleep) sous l'intermédiaire."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.fake = base / 'codex'
        self.fake.write_text(FAKE_CODEX)
        self.fake.chmod(0o755)
        self.files = {key: base / key for key in ('pid', 'args', 'env', 'intermediary')}
        self.env = dict(os.environ, FAKE_PID_FILE=str(self.files['pid']), FAKE_ARGS_FILE=str(self.files['args']),
                        FAKE_ENV_FILE=str(self.files['env']), OPENAI_API_KEY='secret')
        self.code = INTERMEDIARY % {'root': str(ROOT), 'fake': str(self.fake), 'sock': str(base / 's.sock')}
        self.pids = []
        self.procs = []
        self.addCleanup(self._reap)

    def _reap(self):
        for pid in self.pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        for proc in self.procs:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass

    def _codex_pid(self):
        self.assertTrue(wait_for(lambda: self.files['pid'].exists() and self.files['pid'].read_text().strip()))
        pid = int(self.files['pid'].read_text())
        self.pids.append(pid)
        return pid

    def _start_intermediary(self):
        # Sans REPRISE_PARENT_PID, managed_services refuse : on simule le père avec notre pid.
        env = dict(self.env, REPRISE_PARENT_PID=str(os.getpid()))
        proc = subprocess.Popen([sys.executable, '-B', '-c', self.code], env=env)
        self.pids.append(proc.pid)
        self.procs.append(proc)
        return proc, self._codex_pid()

    def test_sigterm_stops_codex_and_exits_zero(self):
        proc, codex = self._start_intermediary()
        self.assertTrue(alive(codex))
        self.assertNotIn('OPENAI_API_KEY=', self.files['env'].read_text())
        self.assertNotIn('REPRISE_PARENT_PID=', self.files['env'].read_text())
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(timeout=10), 0)
        self.assertTrue(wait_for(lambda: not alive(codex)))

    def test_codex_death_ends_intermediary(self):
        proc, codex = self._start_intermediary()
        os.kill(codex, signal.SIGKILL)
        self.assertNotEqual(proc.wait(timeout=10), 0)

    def test_group_kill_takes_codex_with_intermediary(self):
        # Dernier recours de ChildService.stop() (killGroup) : kill(-pid, SIGKILL).
        proc, codex = self._start_intermediary()
        self.assertTrue(wait_for(lambda: os.getpgid(proc.pid) == proc.pid))
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)
        self.assertTrue(wait_for(lambda: not alive(codex)))

    def test_reprise_crash_stops_codex(self):
        reprise = subprocess.Popen([sys.executable, '-B', '-c', FAKE_REPRISE % {
            'code': self.code, 'pidfile': str(self.files['intermediary'])}], env=self.env)
        self.pids.append(reprise.pid)
        self.procs.append(reprise)
        codex = self._codex_pid()
        self.assertTrue(wait_for(lambda: self.files['intermediary'].exists() and self.files['intermediary'].read_text()))
        intermediary = int(self.files['intermediary'].read_text())
        self.pids.append(intermediary)
        os.kill(reprise.pid, signal.SIGKILL)   # crash de Reprise : aucun nettoyage côté père
        reprise.wait(timeout=10)
        self.assertTrue(wait_for(lambda: not alive(codex)), 'codex orphelin après la mort de Reprise')
        self.assertTrue(wait_for(lambda: not alive(intermediary)))


if __name__ == '__main__':
    unittest.main()
