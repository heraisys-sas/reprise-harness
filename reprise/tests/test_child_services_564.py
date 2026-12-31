"""#564 : services enfants de Reprise.app — garde-fou d'orphelin, service-run, socket mort.

Aucun test ne lance le vrai claude-desktopd ni le vrai checkpoint : les runners sont
remplacés ; le garde-fou kqueue est éprouvé sur un vrai processus `sleep` jetable.
"""
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from support_tmp import short_tmp  # noqa: E402
import claude_desktop_quick  # noqa: E402
import managed_services  # noqa: E402
import parent_guard  # noqa: E402


class ParentGuardTests(unittest.TestCase):
    def test_no_variable_arms_nothing(self):
        exits = []
        self.assertIsNone(parent_guard.install({}, on_exit=lambda: exits.append(1)))
        self.assertIsNone(parent_guard.install({parent_guard.ENV: 'abc'}, on_exit=lambda: exits.append(1)))
        self.assertIsNone(parent_guard.install({parent_guard.ENV: '1'}, on_exit=lambda: exits.append(1)))
        self.assertEqual(exits, [])

    @unittest.skipUnless(hasattr(select, 'kqueue'), 'kqueue : macOS/BSD seulement')
    def test_kernel_notifies_parent_exit(self):
        parent = subprocess.Popen(['/bin/sleep', '30'])
        self.addCleanup(lambda: parent.poll() is None and parent.kill())
        fired = threading.Event()
        pid = parent_guard.install({parent_guard.ENV: str(parent.pid)}, on_exit=fired.set,
                                   getppid=lambda: parent.pid)
        self.assertEqual(pid, parent.pid)
        self.assertFalse(fired.wait(0.2))          # père vivant : rien
        parent.kill()                               # crash simulé du père
        parent.wait()
        self.assertTrue(fired.wait(3))              # NOTE_EXIT reçu sans sondage

    @unittest.skipUnless(hasattr(select, 'kqueue'), 'kqueue : macOS/BSD seulement')
    def test_parent_already_gone_exits_at_once(self):
        parent = subprocess.Popen(['/bin/sleep', '30'])
        self.addCleanup(lambda: parent.poll() is None and parent.kill())
        exits = []
        # ppid différent du pid déclaré (ex. 1 après la mort du père) : sortie immédiate.
        parent_guard.install({parent_guard.ENV: str(parent.pid)}, on_exit=lambda: exits.append(1),
                             getppid=lambda: 1)
        self.assertEqual(exits, [1])


class ServiceRunTests(unittest.TestCase):
    def test_refuses_without_reprise_parent(self):
        with mock.patch.dict(managed_services.RUNNERS, {'quick-apply': mock.Mock()}) as runners, \
             mock.patch('sys.stderr'):
            self.assertEqual(managed_services.main(['quick-apply'], environ={}), 2)
            runners['quick-apply'].assert_not_called()

    def test_unknown_service_is_usage_error(self):
        with mock.patch('sys.stderr'):
            self.assertEqual(managed_services.main(['autre'], environ={parent_guard.ENV: '123'}), 2)
            self.assertEqual(managed_services.main([], environ={parent_guard.ENV: '123'}), 2)

    def test_arms_guard_then_serves_in_process(self):
        order = []
        runner = mock.Mock(side_effect=lambda: order.append('serve') or 0)
        install = mock.Mock(side_effect=lambda env: order.append('guard'))
        with mock.patch.dict(managed_services.RUNNERS, {'checkpoint-completions': runner}):
            code = managed_services.main(['checkpoint-completions'],
                                         environ={parent_guard.ENV: '4242'}, install=install)
        self.assertEqual(code, 0)
        self.assertEqual(order, ['guard', 'serve'])

    def test_quick_apply_runner_reclaims_and_never_detaches(self):
        with mock.patch('desktop_mode.prepare_supervised') as prepare, \
             mock.patch('desktop_mode.daemon_argv', return_value=['--socket', '/x.sock', '--state', '/s']), \
             mock.patch.object(claude_desktop_quick, 'main', return_value=None) as serve, \
             mock.patch('subprocess.Popen') as popen:
            managed_services._quick_apply()
            serve.assert_called_once()
            self.assertEqual(serve.call_args.args[0], ['--socket', '/x.sock', '--state', '/s', '--reclaim-stale-socket'])
            prepare.assert_not_called()            # jeton écrit seulement une fois le verrou tenu
            serve.call_args.kwargs['on_owned']()
            prepare.assert_called_once_with('/s')
        popen.assert_not_called()

    def test_token_written_only_after_lock_is_owned(self):
        import fcntl
        with tempfile.TemporaryDirectory(prefix='r564-', dir=short_tmp()) as tmp:
            path = Path(tmp) / 'q.sock'
            owned = []
            with open(str(path) + '.lock', 'a') as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)     # daemon vivant d'avant
                with mock.patch.object(claude_desktop_quick.runtime_paths, 'prepare_socket'), \
                     mock.patch.object(claude_desktop_quick, '_serve_owned') as serve_owned:
                    with self.assertRaises(SystemExit):
                        claude_desktop_quick.serve(path, mock.Mock(), on_owned=lambda: owned.append(1))
                    serve_owned.assert_not_called()
            self.assertEqual(owned, [])                               # son jeton n'est pas écrasé

    def test_lock_held_exit_code_only_under_reprise(self):
        import fcntl
        with tempfile.TemporaryDirectory(prefix='r564-', dir=short_tmp()) as tmp:
            path = Path(tmp) / 'q.sock'
            with open(str(path) + '.lock', 'a') as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with mock.patch.object(claude_desktop_quick.runtime_paths, 'prepare_socket'), \
                     mock.patch('sys.stderr'):
                    with self.assertRaises(SystemExit) as supervised:
                        claude_desktop_quick.serve(path, mock.Mock(), reclaim_stale=True)
                    with self.assertRaises(SystemExit) as manual:
                        claude_desktop_quick.serve(path, mock.Mock())
            self.assertEqual(supervised.exception.code, claude_desktop_quick.LOCK_HELD_EXIT)
            self.assertIsInstance(manual.exception.code, str)        # message historique
        swift = (ROOT / 'swift' / 'ChildService.swift').read_text()
        self.assertIn('static let lockHeldExit: Int32 = %d' % claude_desktop_quick.LOCK_HELD_EXIT, swift)

    def test_cli_dispatches_service_run_before_state(self):
        text = (ROOT / 'reprise').read_text()
        self.assertLess(text.index("sys.argv[1] == 'service-run'"), text.index('argparse.ArgumentParser('))


class ReclaimStaleSocketTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='r564-', dir=short_tmp())
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / 'q.sock'

    def test_dead_socket_is_removed(self):
        dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        dead.bind(str(self.path))
        dead.close()                                # fichier socket laissé sans écouteur
        self.assertTrue(claude_desktop_quick._reclaim_stale_socket(self.path))
        self.assertFalse(self.path.exists())

    def test_live_socket_is_kept(self):
        live = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        live.bind(str(self.path))
        live.listen(1)
        self.addCleanup(live.close)
        self.assertFalse(claude_desktop_quick._reclaim_stale_socket(self.path))
        self.assertTrue(self.path.exists())

    def test_regular_file_and_absent_path_are_kept(self):
        self.assertFalse(claude_desktop_quick._reclaim_stale_socket(self.path))
        self.path.write_text('pas un socket')
        self.assertFalse(claude_desktop_quick._reclaim_stale_socket(self.path))
        self.assertEqual(self.path.read_text(), 'pas un socket')

    def test_reclaim_only_on_request(self):
        dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        dead.bind(str(self.path))
        dead.close()
        with mock.patch.object(claude_desktop_quick.runtime_paths, 'prepare_socket'), \
             mock.patch.object(claude_desktop_quick, '_serve_owned', return_value=None) as owned:
            claude_desktop_quick.serve(self.path, mock.Mock())
            self.assertTrue(self.path.exists())     # comportement historique sans le drapeau
            claude_desktop_quick.serve(self.path, mock.Mock(), reclaim_stale=True, on_owned=None)
            self.assertFalse(self.path.exists())
        self.assertEqual(owned.call_count, 2)


class NoDetachedLaunchTests(unittest.TestCase):
    def test_services_modules_no_longer_spawn_detached(self):
        for name in ('desktop_mode.py', 'service_supervisor.py', 'managed_services.py'):
            text = (ROOT / name).read_text()
            self.assertNotIn('Popen(', text, name)
            self.assertNotIn('start_new_session=', text, name)

    def test_swift_children_get_parent_pid(self):
        swift = (ROOT / 'swift' / 'ChildService.swift').read_text()
        self.assertIn('environment["REPRISE_PARENT_PID"] = String(getpid())', swift)
        native = (ROOT / 'swift' / 'Native.swift').read_text()
        self.assertNotIn('"quick-apply-daemon-startup"', native)
        self.assertNotIn('"desktop-server-start"', native)


class MetaaidSupervisedTests(unittest.TestCase):
    def test_metaaid_registered_and_delegates_supervised(self):
        self.assertIn('metaaid', managed_services.SERVICES)
        self.assertIn('metaaid', managed_services.RUNNERS)
        with mock.patch('metaaid.main', return_value=0) as entry:
            self.assertEqual(managed_services._metaaid(), 0)
            entry.assert_called_once_with(supervised=True)

    def test_legacy_launchagent_returns_lock_held_exit(self):
        import metaaid
        with mock.patch('sys.stderr'), mock.patch.object(metaaid, 'acquire_lock') as lock, \
             mock.patch.object(metaaid, 'load_config') as load_cfg:
            code = metaaid.main(supervised=True, legacy_check=lambda: True)
        self.assertEqual(code, managed_services.LOCK_HELD_EXIT)
        lock.assert_not_called()
        load_cfg.assert_not_called()

    def test_existing_lock_returns_lock_held_exit_and_zero_when_unsupervised(self):
        import fcntl
        import metaaid
        with tempfile.TemporaryDirectory(prefix='r564-m-', dir=short_tmp()) as tmp:
            lock_path = Path(tmp) / 'metaaid.lock'
            with lock_path.open('a') as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with mock.patch('sys.stderr'), mock.patch.object(metaaid, 'load_config') as load_cfg:
                    code_sup = metaaid.main(supervised=True, lock_path=lock_path, legacy_check=lambda: False)
                    code_unsup = metaaid.main(supervised=False, lock_path=lock_path)
            self.assertEqual(code_sup, managed_services.LOCK_HELD_EXIT)
            self.assertEqual(code_unsup, 0)
            load_cfg.assert_not_called()

    def test_legacy_launchagent_check_is_fail_closed(self):
        import metaaid
        import plistlib
        with tempfile.TemporaryDirectory(prefix='r564-p-', dir=short_tmp()) as tmp:
            cond_plist = Path(tmp) / 'cond.plist'
            always_plist = Path(tmp) / 'always.plist'
            cond_plist.write_bytes(plistlib.dumps({'KeepAlive': {'SuccessfulExit': False}}))
            always_plist.write_bytes(plistlib.dumps({'KeepAlive': True}))
            with mock.patch('sys.platform', 'darwin'):
                def running(_cmd, **_kw):
                    return mock.Mock(returncode=0, stdout='\tstate = running\n\tpid = 123\n', stderr='')
                def waiting_clean(_cmd, **_kw):
                    return mock.Mock(returncode=0, stdout='\tstate = not running\n\tlast exit code = 0\n', stderr='')
                def waiting_crash(_cmd, **_kw):
                    return mock.Mock(returncode=0, stdout='\tstate = waiting\n\tlast exit code = 1\n', stderr='')
                def broken(_cmd, **_kw):
                    raise OSError('launchctl indisponible')
                def missing(_cmd, **_kw):
                    return mock.Mock(returncode=113, stdout='', stderr='Could not find service "app.reprise.metaaid"')
                self.assertTrue(metaaid.legacy_launchagent_running(runner=running, plist_path=cond_plist))
                self.assertFalse(metaaid.legacy_launchagent_running(runner=waiting_clean, plist_path=cond_plist))
                self.assertTrue(metaaid.legacy_launchagent_running(runner=waiting_clean, plist_path=always_plist))
                self.assertTrue(metaaid.legacy_launchagent_running(runner=waiting_crash, plist_path=cond_plist))
                self.assertTrue(metaaid.legacy_launchagent_running(runner=broken, plist_path=cond_plist))
                self.assertFalse(metaaid.legacy_launchagent_running(runner=missing, plist_path=cond_plist))

    def test_watcher_crash_exits_nonzero_for_restart(self):
        import metaaid
        with tempfile.TemporaryDirectory(prefix='r564-m-', dir=short_tmp()) as tmp:
            lock_path = Path(tmp) / 'metaaid.lock'
            bridge_root = Path(tmp) / 'bridge'
            cfg = {'enabled': True, 'bridge_root': str(bridge_root), 'poll_s': 0.05,
                   'taskstore': None, 'ui_bridge': False, 'purge_interval_s': 0}
            with mock.patch.object(metaaid, 'load_config', return_value=cfg), \
                 mock.patch.object(metaaid, 'log'), \
                 mock.patch('metaai_bridge_watch.watch_loop', side_effect=RuntimeError('boom')):
                code = metaaid.main(supervised=True, lock_path=lock_path, legacy_check=lambda: False)
            self.assertEqual(code, 1)

    def test_stop_event_exits_cleanly_and_releases_lock(self):
        import metaaid
        with tempfile.TemporaryDirectory(prefix='r564-m-', dir=short_tmp()) as tmp:
            lock_path = Path(tmp) / 'metaaid.lock'
            bridge_root = Path(tmp) / 'bridge'
            stop = threading.Event()
            stop.set()
            cfg = {'enabled': True, 'bridge_root': str(bridge_root), 'poll_s': 2.0,
                   'taskstore': None, 'ui_bridge': False, 'purge_interval_s': 0}
            with mock.patch.object(metaaid, 'load_config', return_value=cfg), \
                 mock.patch.object(metaaid, 'log'), \
                 mock.patch('metaai_bridge_watch.watch_loop'):
                code = metaaid.main(supervised=True, stop_event=stop,
                                    lock_path=lock_path, legacy_check=lambda: False)
            self.assertEqual(code, 0)
            handle = metaaid.acquire_lock(lock_path)
            self.assertIsNotNone(handle)
            handle.close()


if __name__ == '__main__':
    unittest.main()
