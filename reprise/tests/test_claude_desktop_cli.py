import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import claude_desktop
import claude_desktop_cli


class FakeClient:
    def __init__(self, *args, **kw):
        self.calls = []
        self.closed = False
        FakeClient.last = self

    def call(self, method, params):
        self.calls.append(method)
        return {}

    def send(self, message):
        self.calls.append(message['method'])

    def close(self):
        self.closed = True


class CliTests(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp(prefix='claude-desktop-cli-'))

    def run_cli(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = claude_desktop_cli.main(list(argv))
        return code, json.loads(out.getvalue())

    def test_status_discovers_candidates_and_exits_zero(self):
        code, result = self.run_cli('status', '--state', str(self.state))
        self.assertEqual(code, 0)
        self.assertEqual(result['mode'], 'auto')
        self.assertIn('candidates', result)
        self.assertTrue(any(c['path'] == str(claude_desktop.DEFAULT_SOCKET) for c in result['candidates']))
        self.assertTrue((self.state / 'connection.sqlite').exists())

    def test_probe_success_without_model_call(self):
        with patch('claude_desktop_rpc.Client', FakeClient), patch.object(claude_desktop_cli.engines, 'executable', return_value='/usr/bin/supervisor'):
            code, result = self.run_cli('probe', '--socket', '/private/tmp/private.sock')
        self.assertEqual(code, 0)
        self.assertTrue(result['connected'])
        self.assertFalse(result['model_called'])
        self.assertEqual(FakeClient.last.calls, ['initialize', 'initialized'])
        self.assertTrue(FakeClient.last.closed)

    def test_probe_failure_is_structured_and_exit_one(self):
        with patch('claude_desktop_rpc.Client', side_effect=ValueError('bad protocol')), patch.object(claude_desktop_cli.engines, 'executable', return_value='/usr/bin/supervisor'):
            code, result = self.run_cli('probe', '--socket', '/private/tmp/private.sock')
        self.assertEqual(code, 1)
        self.assertFalse(result['connected'])
        self.assertIn('reason', result)

    def test_configure_saves_verified_socket_then_restores_auto(self):
        with patch('claude_desktop_rpc.Client', FakeClient), patch.object(claude_desktop_cli.engines, 'executable', return_value='/usr/bin/supervisor'):
            code, result = self.run_cli('configure', '--state', str(self.state), '--socket', '/private/tmp/chosen.sock')
        self.assertEqual(code, 0)
        self.assertTrue(result['saved'])
        code, status = self.run_cli('status', '--state', str(self.state))
        self.assertEqual(status['configured_socket'], '/private/tmp/chosen.sock')
        code, result = self.run_cli('configure', '--state', str(self.state))
        self.assertEqual(code, 0)
        self.assertTrue(result['saved'])
        code, status = self.run_cli('status', '--state', str(self.state))
        self.assertEqual(status['mode'], 'auto')
        self.assertIsNone(status['configured_socket'])

    def test_configure_rejected_socket_keeps_previous_config(self):
        with patch('claude_desktop_rpc.Client', FakeClient), patch.object(claude_desktop_cli.engines, 'executable', return_value='/usr/bin/supervisor'):
            self.run_cli('configure', '--state', str(self.state), '--socket', '/private/tmp/old.sock')
        with patch('claude_desktop_rpc.Client', side_effect=ValueError('refused')), patch.object(claude_desktop_cli.engines, 'executable', return_value='/usr/bin/supervisor'):
            code, result = self.run_cli('configure', '--state', str(self.state), '--socket', '/private/tmp/new.sock')
        self.assertEqual(code, 1)
        self.assertFalse(result['saved'])
        code, status = self.run_cli('status', '--state', str(self.state))
        self.assertEqual(status['configured_socket'], '/private/tmp/old.sock')

    def test_unavailable_is_structured_not_a_traceback(self):
        with patch.object(claude_desktop_cli.engines, 'executable', return_value=None):
            code, result = self.run_cli('probe', '--socket', '/private/tmp/private.sock')
        self.assertEqual(code, 1)
        self.assertFalse(result['connected'])
        self.assertIn('reason', result)

    def test_value_error_envelope_is_status_failed(self):
        with patch('claude_desktop.probe', side_effect=ValueError('bad input')):
            code, result = self.run_cli('probe', '--socket', '/private/tmp/private.sock')
        self.assertEqual(code, 1)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('bad input', result['reason'])

    def test_reprise_desktop_apply_status_uses_three_arg_client(self):
        import importlib.machinery
        import importlib.util

        # reprise calcule STATE à l'import : poser la variable avant le chargement.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {'REPRISE_STATE': str(Path(tmp.name) / 'state')})
        env.start()
        self.addCleanup(env.stop)

        loader = importlib.machinery.SourceFileLoader(
            'reprise_cli_mod', str(Path(__file__).parents[1] / 'reprise'))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        reprise_cli = importlib.util.module_from_spec(spec)
        loader.exec_module(reprise_cli)

        calls = []

        class RecordingClient(FakeClient):
            def __init__(self, *args, **kw):
                calls.append((args, kw))
                super().__init__(*args, **kw)

            def call(self, method, params):
                self.calls.append(method)
                return {'running': False}

        out = io.StringIO()
        with patch('claude_desktop_rpc.Client', RecordingClient), \
                patch.object(sys, 'argv', ['reprise', 'desktop-apply', '--status']), \
                redirect_stdout(out):
            with self.assertRaises(SystemExit) as caught:
                reprise_cli.main()
        self.assertEqual(caught.exception.code, 0)
        self.assertEqual(len(calls), 1)
        args, kw = calls[0]
        self.assertEqual(args[0], 'claude-desktop')
        self.assertIsInstance(args[1], dict)
        self.assertIn('socket', args[1])
        self.assertEqual(kw.get('timeout'), 3)
        self.assertTrue(FakeClient.last.closed)

    @unittest.skipUnless(sys.platform == 'darwin', 'installation LaunchAgent macOS seulement')
    def test_reprise_service_install_rejects_symlink_and_writes_0600_plist(self):
        import importlib.machinery
        import importlib.util

        loader = importlib.machinery.SourceFileLoader(
            'reprise_cli_service', str(Path(__file__).parents[1] / 'reprise'))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        reprise_cli = importlib.util.module_from_spec(spec)
        loader.exec_module(reprise_cli)
        # #487 : un moteur disponible est simulé ; sans lui (runner CI), install s'arrête avant le contrôle du plist.
        self.enterContext(patch.object(reprise_cli.engines, 'capabilities', return_value=[{'available': True}]))

        home = self.state / 'home'
        agents_dir = home / 'Library/LaunchAgents'
        agents_dir.mkdir(parents=True)
        plist = agents_dir / (reprise_cli.LABEL + '.plist')
        target = self.state / 'victim'
        target.write_text('keep')
        plist.symlink_to(target)
        env = {'HOME': str(home), 'REPRISE_STATE': str(self.state / 'state')}
        from contextlib import redirect_stderr
        with patch.dict('os.environ', env), \
                patch.object(sys, 'argv', ['reprise', 'install']), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                reprise_cli.main()
        self.assertEqual(target.read_text(), 'keep')

        plist.unlink()
        ok_proc = unittest.mock.Mock(returncode=0, stderr='')
        with patch.dict('os.environ', env), \
                patch.object(sys, 'argv', ['reprise', 'install']), \
                patch.object(reprise_cli.subprocess, 'run', return_value=ok_proc), \
                redirect_stdout(io.StringIO()):
            reprise_cli.main()
        self.assertEqual(plist.stat().st_mode & 0o777, 0o600)


if __name__ == '__main__':
    unittest.main()
