"""#564 lot 4 : verrou de cycle tick.lock et arrêt propre du tick."""
import importlib.machinery
import importlib.util
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import scheduler  # noqa: E402


def load_cli():
    loader = importlib.machinery.SourceFileLoader('reprise_cli_tick_564', str(ROOT / 'reprise'))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class TickLockTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)

    def test_second_tick_is_refused_until_first_releases(self):
        first = scheduler.acquire_tick_lock(self.state)
        self.assertIsNotNone(first)
        self.assertTrue(scheduler.tick_active(self.state))
        self.assertIsNone(scheduler.acquire_tick_lock(self.state))
        first.close()
        self.assertFalse(scheduler.tick_active(self.state))
        again = scheduler.acquire_tick_lock(self.state)
        self.assertIsNotNone(again)
        again.close()

    def test_symlink_refused(self):
        (self.state / 'ailleurs').write_text('')
        (self.state / scheduler.TICK_LOCK).symlink_to(self.state / 'ailleurs')
        with self.assertRaises(ValueError):
            scheduler.acquire_tick_lock(self.state)

    def test_tick_active_does_not_create_file(self):
        self.assertFalse(scheduler.tick_active(self.state))
        self.assertFalse((self.state / scheduler.TICK_LOCK).exists())

    def test_cli_tick_exits_busy_while_lock_held(self):
        held = scheduler.acquire_tick_lock(self.state)
        self.addCleanup(held.close)
        env = dict(os.environ, REPRISE_STATE=str(self.state), PYTHONDONTWRITEBYTECODE='1')
        env.pop('REPRISE_PARENT_PID', None)
        done = subprocess.run([sys.executable, '-B', str(ROOT / 'reprise'), 'tick'], env=env,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('"busy"', done.stdout)


class TickStopTest(unittest.TestCase):
    def test_sigterm_raises_system_exit_and_guard_sends_sigterm(self):
        cli = load_cli()
        previous = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, previous)
        install = mock.Mock()
        cli.install_tick_stop(install_guard=install)
        handler = signal.getsignal(signal.SIGTERM)
        with self.assertRaises(SystemExit) as raised:
            handler(signal.SIGTERM, None)
        self.assertEqual(raised.exception.code, 128 + signal.SIGTERM)
        self.assertEqual(signal.getsignal(signal.SIGTERM), signal.SIG_IGN)
        on_exit = install.call_args.kwargs['on_exit']
        with mock.patch.object(cli.os, 'kill') as kill:
            on_exit()
        kill.assert_called_once_with(os.getpid(), signal.SIGTERM)

    @unittest.skipUnless(sys.platform == 'darwin', 'groupes de processus (macOS)')
    def test_sigterm_kills_launched_process_group(self):
        # Même schéma que run_status.execute : start_new_session=True + finally terminate().
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = Path(tmp) / 'pid'
            code = textwrap.dedent(f'''
                import importlib.machinery, importlib.util, subprocess, sys, time
                sys.path.insert(0, {str(ROOT)!r})
                loader = importlib.machinery.SourceFileLoader('cli', {str(ROOT / 'reprise')!r})
                spec = importlib.util.spec_from_loader(loader.name, loader)
                cli = importlib.util.module_from_spec(spec); loader.exec_module(cli)
                from runtime import terminate
                cli.install_tick_stop(install_guard=lambda **kw: None)
                child = subprocess.Popen(['/bin/sleep', '60'], start_new_session=True)
                open({str(pidfile)!r}, 'w').write(str(child.pid))
                try:
                    time.sleep(60)
                finally:
                    terminate(child)
            ''')
            proc = subprocess.Popen([sys.executable, '-B', '-c', code])
            deadline = time.monotonic() + 30
            while not (pidfile.exists() and pidfile.read_text()) and time.monotonic() < deadline:
                time.sleep(0.05)
            child = int(pidfile.read_text())
            proc.send_signal(signal.SIGTERM)
            self.assertEqual(proc.wait(timeout=15), 128 + signal.SIGTERM)
            deadline = time.monotonic() + 5
            gone = False
            while time.monotonic() < deadline:
                try:
                    os.kill(child, 0)
                except ProcessLookupError:
                    gone = True
                    break
                time.sleep(0.05)
            if not gone:
                os.kill(child, signal.SIGKILL)
            self.assertTrue(gone, 'processus lancé par le tick encore vivant après SIGTERM')


if __name__ == '__main__':
    unittest.main()
