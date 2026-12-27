import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import desktop_mode as dm
from support_tmp import short_tmp  # noqa: E402


class StatusTests(unittest.TestCase):
    def test_status_reports_app_and_server(self):
        s = dm.status()
        # Application liée : ReClaude.app (copie patchée #130) sinon Claude.app.
        self.assertIn(s['app'], ('ReClaude.app', 'Claude.app'))
        self.assertIn('app_running', s)
        self.assertIn('server_running', s)
        self.assertIn('socket', s)

    def test_app_version_read_from_plist(self):
        # On this machine Claude is installed; version may or may not be present.
        self.assertIn('app_version', dm.status())


class LaunchTests(unittest.TestCase):
    def test_launch_when_already_running_does_not_reopen(self):
        with patch.object(dm, 'app_state', return_value='running'):
            result = dm.launch()
        self.assertTrue(result['ok'])
        self.assertFalse(result['launched'])

    def test_launch_when_not_running_opens_app(self):
        with patch.object(dm, 'app_state', return_value='absent'), patch('subprocess.run') as run:
            run.return_value.returncode = 0
            result = dm.launch()
        self.assertTrue(result['ok'])
        self.assertTrue(result['launched'])

    def test_launch_with_unknown_process_state_does_not_open_app(self):
        with patch.object(dm, 'app_state', return_value='unknown'), patch('subprocess.run') as run:
            result = dm.launch()
        self.assertFalse(result['ok'])
        self.assertEqual(result['status'], 'unknown')
        run.assert_not_called()

if __name__ == '__main__':
    unittest.main()


class QuickApplyDaemonTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.state = tempfile.mkdtemp()

    def test_start_and_startup_refuse_detached_launch(self):
        # #564 : claude-desktopd est un enfant de Reprise.app ; ce module ne lance plus rien.
        with patch('subprocess.Popen') as popen, \
             patch.object(dm, 'socket_state', return_value='stopped'), \
             patch.object(dm, 'app_state', return_value='absent'):
            for result in (dm.start(state=self.state), dm.daemon_start(state=self.state)):
                self.assertFalse(result['ok'])
                self.assertFalse(result['started'])
                self.assertEqual(result['status'], 'managed_by_reprise')
                self.assertIn('#564', result['reason'])
            startup = dm.daemon_startup(self.state)
        self.assertEqual(startup['status'], 'managed_by_reprise')
        self.assertFalse(startup['daemon_ready'])
        popen.assert_not_called()

    def test_daemon_argv_reads_managed_connector_project(self):
        with patch('claude_integration.inspect', return_value={'managed': True, 'project': self.state}):
            argv = dm.daemon_argv(socket=Path(self.state) / 'quick.sock', state=self.state)
        self.assertEqual(argv[argv.index('--project-root') + 1], self.state)
        self.assertEqual(argv[argv.index('--socket') + 1], str(Path(self.state) / 'quick.sock'))
        with patch('claude_integration.inspect', return_value={'managed': False}):
            self.assertNotIn('--project-root', dm.daemon_argv(state=self.state))

    def test_cli_stop_refused_for_reprise_child(self):
        # #564 : un arrêt CLI du daemon enfant serait aussitôt annulé par la relance de Reprise.
        import os
        state = Path(self.state)
        with patch.dict(os.environ, {'REPRISE_PARENT_PID': str(os.getpid())}):
            dm.prepare_supervised(state)
        self.assertEqual(dm.supervising_reprise(state), os.getpid())
        with patch.object(dm, 'socket_state', return_value='running'):
            result = dm.daemon_stop(str(state))
        self.assertEqual(result['status'], 'managed_by_reprise')
        self.assertFalse(result['stopped'])
        # Père disparu (pid inexistant) : marqueur caduc, l'arrêt authentifié reste possible.
        (state / dm.SUPERVISED_MARKER).write_text('99999999')
        self.assertIsNone(dm.supervising_reprise(state))
        # Lancement hors Reprise : le marqueur est retiré.
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('REPRISE_PARENT_PID', None)
            dm.prepare_supervised(state)
        self.assertFalse((state / dm.SUPERVISED_MARKER).exists())

    def test_prepare_supervised_writes_private_shutdown_token(self):
        state = Path(self.state) / 'sub'
        token = dm.prepare_supervised(state)
        self.assertEqual(oct(state.stat().st_mode & 0o777), '0o700')
        self.assertEqual(oct(token.stat().st_mode & 0o777), '0o600')
        value = token.read_text()
        self.assertEqual(len(value), 64)
        self.assertTrue(all(c in '0123456789abcdef' for c in value))
        self.assertNotEqual(dm.prepare_supervised(state).read_text(), value)   # renouvelé à chaque lancement

    def test_daemon_status_shape(self):
        s = dm.daemon_status(self.state)
        self.assertEqual(s['daemon'], 'reprise-quick-apply')
        self.assertIn('running', s)
        self.assertIn('listening', s)
        self.assertIn('app_running', s)

    def test_daemon_stop_without_daemon_is_noop(self):
        with patch.object(dm, 'socket_state', return_value='stopped'):
            result = dm.daemon_stop(self.state)
        self.assertTrue(result['ok'])
        self.assertFalse(result['stopped'])

class QuickApplyShutdownTests(unittest.TestCase):
    """Socket-local protocol tests; never open or stop the user's daemon."""

    def setUp(self):
        import tempfile
        self._temp = tempfile.TemporaryDirectory(prefix='reprise-qa-', dir=short_tmp())
        self.addCleanup(self._temp.cleanup)
        self.state = Path(self._temp.name)
        self.socket_path = self.state / 'quick.sock'
        self.token = 'ab' * 32
        (self.state / 'quick-apply-shutdown.token').write_text(self.token)
        setting = patch.object(dm, 'DEFAULT_SOCKET', self.socket_path)
        setting.start()
        self.addCleanup(setting.stop)

    def _serve_once(self, reply):
        import json
        import os
        import socket
        import threading

        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(self.socket_path))
        os.chmod(self.socket_path, 0o600)  # engines.socket_path enforces owner-only sockets
        listener.listen(2)
        messages, errors = [], []

        def worker():
            try:
                conn, _ = listener.accept()
                with conn:
                    conn.settimeout(3)
                    conn.sendall(b'{"hello":true}\n')
                    raw = bytearray()
                    while b'\n' not in raw:
                        chunk = conn.recv(4096)
                        if not chunk:
                            raise ValueError('Client disconnected before shutdown')
                        raw.extend(chunk)
                    message = json.loads(raw.split(b'\n', 1)[0])
                    messages.append(message)
                    if reply is not None:
                        conn.sendall((json.dumps({'jsonrpc': '2.0', 'id': message['id'],
                                                  'result': reply}) + '\n').encode())
            except Exception as error:
                errors.append(error)
            finally:
                listener.close()

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        self.addCleanup(lambda: (listener.close(), thread.join(timeout=3)))
        return messages, errors, thread

    def test_authenticated_shutdown_waits_for_socket_closure(self):
        messages, errors, thread = self._serve_once({'ok': True})
        result = dm.daemon_stop(self.state)
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(result['status'], 'stopped')
        self.assertTrue(result['stopped'])
        self.assertTrue(result['ok'])
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]['method'], 'shutdown')
        self.assertEqual(messages[0]['params'], {'token': self.token})
        self.assertNotIn(self.token, str(result))

    def test_socket_state_and_server_running_respect_patched_default_socket(self):
        import os
        import socket
        import threading

        self.assertEqual(dm.socket_state(), 'stopped')
        self.assertFalse(dm.server_running())
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(self.socket_path))
        os.chmod(self.socket_path, 0o600)
        listener.listen(4)

        def accept_loop():
            while True:
                try:
                    conn, _ = listener.accept()
                    conn.close()
                except OSError:
                    break

        thread = threading.Thread(target=accept_loop, daemon=True)
        thread.start()
        self.addCleanup(lambda: (listener.close(), thread.join(timeout=2)))
        self.assertEqual(dm.socket_state(), 'running')
        self.assertTrue(dm.server_running())

    def test_shutdown_rejected_by_daemon_never_reports_stopped(self):
        messages, errors, thread = self._serve_once({'ok': False, 'status': 'unauthenticated'})
        result = dm.daemon_stop(self.state)
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(messages), 1)
        self.assertEqual(result['status'], 'unauthenticated')
        self.assertFalse(result['stopped'])
        self.assertNotIn(self.token, str(result))

    def test_shutdown_lost_reply_is_indeterminate_and_not_retried(self):
        messages, errors, thread = self._serve_once(None)
        result = dm.daemon_stop(self.state)
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(messages), 1)
        self.assertEqual(result['status'], 'indeterminate')
        self.assertFalse(result['ok'])
        self.assertFalse(result['stopped'])
        self.assertNotIn(self.token, str(result))

    def test_orphan_socket_does_not_claim_shutdown(self):
        import os
        import socket

        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(self.socket_path))
        os.chmod(self.socket_path, 0o600)
        listener.close()
        result = dm.daemon_stop(self.state)
        self.assertEqual(result['status'], 'unavailable')
        self.assertFalse(result['stopped'])
        self.assertFalse(result['ok'])

    def test_invalid_local_token_does_not_contact_daemon(self):
        (self.state / 'quick-apply-shutdown.token').write_text('invalid-token')
        with patch('claude_desktop_rpc.Client') as client:
            result = dm.daemon_stop(self.state)
        self.assertEqual(result['status'], 'unauthenticated')
        self.assertFalse(result['stopped'])
        client.assert_not_called()

    def test_shutdown_ack_without_socket_closure_is_indeterminate(self):
        with patch('claude_desktop_rpc.Client') as client, \
             patch.object(dm, 'socket_state', return_value='running'), \
             patch('time.monotonic', side_effect=[0.0, 10.0]):
            client.return_value.call.return_value = {'ok': True}
            result = dm.daemon_stop(self.state)
        client.assert_called_once_with(
            'claude-desktop', {'socket': str(self.socket_path)}, timeout=3)
        self.assertEqual(result['status'], 'indeterminate')
        self.assertFalse(result['stopped'])
        self.assertFalse(result['ok'])

    def test_status_queries_real_private_socket_with_correct_client_signature(self):
        messages, errors, thread = self._serve_once({'running': False, 'targets': {}})
        with patch.object(dm, 'socket_state', return_value='running'), \
             patch.object(dm, 'app_running', return_value=False), \
             patch.object(dm, 'app_version', return_value=None):
            result = dm.daemon_status(self.state)
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]['method'], 'cdp/status')
        self.assertEqual(result['cdp'], {'running': False, 'targets': {}})

    def test_reprise_cli_shutdown_on_isolated_home(self):
        import json
        import os
        import subprocess

        home = self.state / 'home'
        home.mkdir()
        socket_dir = home / '.reprise/run'  # runtime_paths.RUN_DIR_REL (#323)
        socket_dir.mkdir(mode=0o700, parents=True)
        state = self.state / 'cli-state'
        (state / 'quick-state').mkdir(parents=True)
        (state / 'quick-state' / 'quick-apply-shutdown.token').write_text(self.token)
        self.socket_path = socket_dir / 'quick-entry.sock'
        messages, errors, thread = self._serve_once({'ok': True})
        env = os.environ.copy()
        env.update({'HOME': str(home), 'REPRISE_STATE': str(state),
                    'PYTHONDONTWRITEBYTECODE': '1'})
        result = subprocess.run(
            [sys.executable, '-B', str(Path(__file__).parents[1] / 'reprise'),
             'quick-apply-daemon-stop'],
            capture_output=True, text=True, timeout=15, env=env)
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'stopped')
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]['method'], 'shutdown')

    def test_connections_stop_wrapper_uses_authenticated_path(self):
        result = {'ok': True, 'stopped': True, 'status': 'stopped'}
        with patch.object(dm, 'daemon_stop', return_value=result) as stop:
            self.assertEqual(dm.stop(), result)
        stop.assert_called_once_with()

class AppStateTests(unittest.TestCase):
    """#457 : app_state() ne confond jamais chrome-native-host ou les helpers avec l'app."""

    def setUp(self):
        import plistlib
        import tempfile

        self._temp = tempfile.TemporaryDirectory(prefix='reprise-appstate-')
        self.addCleanup(self._temp.cleanup)
        self.bundle = Path(self._temp.name) / 'ReClaude.app'
        (self.bundle / 'Contents' / 'MacOS').mkdir(parents=True)
        with (self.bundle / 'Contents' / 'Info.plist').open('wb') as handle:
            plistlib.dump({'CFBundleExecutable': 'Claude'}, handle)
        setting = patch.object(dm, 'APP', self.bundle)
        setting.start()
        self.addCleanup(setting.stop)

    def test_chrome_native_host_and_helpers_report_absent_and_probe_targets_main_exe(self):
        native_host = str(self.bundle / 'Contents/Helpers/chrome-native-host --profile')
        helper = str(self.bundle / 'Contents/Frameworks/Claude Helper.app/Contents/MacOS/Claude Helper')
        mock_proc = unittest.mock.Mock(returncode=0, stdout=f'101 {native_host}\n102 {helper}\n')
        with patch('subprocess.run', return_value=mock_proc) as run:
            self.assertEqual(dm.app_state(), 'absent')
        argv = run.call_args.args[0]
        self.assertEqual(argv[:2], ['/usr/bin/pgrep', '-fl'])
        self.assertIn('Contents/MacOS/Claude', argv[2])

    def test_main_executable_running_exact_and_with_args(self):
        exe = str(self.bundle / 'Contents/MacOS/Claude')
        for stdout in (f'201 {exe}\n', f'202 {exe} --flag\n'):
            with self.subTest(stdout=stdout), \
                    patch('subprocess.run', return_value=unittest.mock.Mock(returncode=0, stdout=stdout)):
                self.assertEqual(dm.app_state(), 'running')

    def test_pgrep_returncode_and_oserror_map_to_absent_or_unknown(self):
        with patch('subprocess.run', return_value=unittest.mock.Mock(returncode=1, stdout='')):
            self.assertEqual(dm.app_state(), 'absent')
        with patch('subprocess.run', return_value=unittest.mock.Mock(returncode=2, stdout='')):
            self.assertEqual(dm.app_state(), 'unknown')
        with patch('subprocess.run', side_effect=OSError('pgrep missing')):
            self.assertEqual(dm.app_state(), 'unknown')

    def test_missing_or_invalid_plist_falls_back_to_macos_dir_and_rejects_helpers(self):
        (self.bundle / 'Contents' / 'Info.plist').unlink()
        native_host = str(self.bundle / 'Contents/Helpers/chrome-native-host')
        with patch('subprocess.run', return_value=unittest.mock.Mock(returncode=0, stdout=f'301 {native_host}\n')) as run:
            self.assertEqual(dm.app_state(), 'absent')
        self.assertTrue(run.call_args.args[0][2].endswith('Contents/MacOS/'))
        main_bin = str(self.bundle / 'Contents/MacOS/AnyBinary')
        with patch('subprocess.run', return_value=unittest.mock.Mock(returncode=0, stdout=f'302 {main_bin}\n')):
            self.assertEqual(dm.app_state(), 'running')
