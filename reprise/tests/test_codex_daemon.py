import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support_tmp import short_tmp  # noqa: E402
import codex_daemon
import engines
import runtime_paths


class DefaultSocketTests(unittest.TestCase):
    def test_socket_lives_in_reprise_run(self):
        self.assertEqual(engines.SOCKET, runtime_paths.RUN_DIR / 'codex-app-server.sock')
        self.assertEqual(codex_daemon.default_socket(), engines.SOCKET)

    def test_default_socket_detection(self):
        self.assertTrue(codex_daemon.is_default_socket({}))
        self.assertTrue(codex_daemon.is_default_socket({'socket': str(engines.SOCKET)}))
        self.assertFalse(codex_daemon.is_default_socket({'socket': '/tmp/other.sock'}))

    def test_health_by_connect(self):
        with tempfile.TemporaryDirectory(dir=short_tmp()) as folder:
            path = Path(folder) / 's.sock'
            self.assertEqual(codex_daemon.health(path), 'stopped')
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(str(path)); server.listen(1)
            try:
                self.assertEqual(codex_daemon.health(path), 'running')
            finally:
                server.close()
            self.assertEqual(codex_daemon.health(path), 'stopped')   # orphelin = arrêté


class RequestStartTests(unittest.TestCase):
    def test_running_socket_opens_nothing(self):
        opener = mock.Mock()
        result = codex_daemon.request_start(opener=opener, probe=lambda: 'running')
        self.assertEqual(result, {'ok': True, 'state': 'running', 'opened': False})
        opener.assert_not_called()

    def test_opens_reprise_and_waits_for_socket(self):
        states = iter(['stopped', 'stopped', 'running'])
        opener = mock.Mock(return_value=subprocess.CompletedProcess([], 0))
        result = codex_daemon.request_start(opener=opener, probe=lambda: next(states), sleep=lambda _: None)
        self.assertTrue(result['opened'])
        self.assertEqual(opener.call_args[0][0], ['/usr/bin/open', '-g', '-b', codex_daemon.BUNDLE_ID])

    def test_timeout_is_engine_unavailable(self):
        ticks = iter(range(0, 1000, 20))
        opener = mock.Mock(return_value=subprocess.CompletedProcess([], 0))
        with self.assertRaises(engines.Unavailable) as caught:
            codex_daemon.request_start(opener=opener, probe=lambda: 'stopped', sleep=lambda _: None,
                                       clock=lambda: next(ticks))
        self.assertEqual(caught.exception.state, 'engine_unavailable')

    def test_missing_app_is_engine_unavailable(self):
        opener = mock.Mock(return_value=subprocess.CompletedProcess([], 1))
        with self.assertRaises(engines.Unavailable):
            codex_daemon.request_start(opener=opener, probe=lambda: 'stopped')


class EnsureForTests(unittest.TestCase):
    def test_custom_socket_never_opens_reprise(self):
        with mock.patch.object(codex_daemon, 'request_start') as start:
            with self.assertRaises(engines.Unavailable):
                codex_daemon.ensure_for({'socket': '/tmp/reprise-absent-545.sock'})
        start.assert_not_called()

    def test_default_socket_absent_requests_start(self):
        with mock.patch.object(codex_daemon, 'request_start', return_value={'ok': True}) as start, \
             mock.patch.object(engines, 'socket_path',
                               side_effect=engines.Unavailable('engine_unavailable', 'absent')):
            self.assertEqual(codex_daemon.ensure_for({}), {'ok': True})
        start.assert_called_once()

    def test_live_socket_opens_nothing(self):
        with mock.patch.object(codex_daemon, 'request_start') as start, \
             mock.patch.object(engines, 'socket_path', return_value=Path('/tmp/x')):
            self.assertTrue(codex_daemon.ensure_for({})['ok'])
        start.assert_not_called()


class ClientOptInTests(unittest.TestCase):
    def test_reading_client_never_opens_reprise(self):
        import codex_rpc
        with mock.patch.object(codex_daemon, 'ensure_for') as ensure:
            with self.assertRaises(engines.Unavailable):
                codex_rpc.Client('/bin/false', {'socket': '/tmp/reprise-absent-545.sock'})
        ensure.assert_not_called()

    def test_solicitation_client_ensures_first(self):
        import codex_rpc
        with mock.patch.object(codex_daemon, 'ensure_for',
                               side_effect=engines.Unavailable('engine_unavailable', 'x')) as ensure:
            with self.assertRaises(engines.Unavailable):
                codex_rpc.Client('/bin/false', {}, start_daemon=True)
        ensure.assert_called_once_with({})


if __name__ == '__main__':
    unittest.main()
