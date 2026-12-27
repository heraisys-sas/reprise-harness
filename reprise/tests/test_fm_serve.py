"""fm serve (#600) : client Chat Completions sur socket Unix, santé, lancement par .command.

Un faux fm serve (http.server sur socket Unix dans /tmp, sun_path court) ; aucun test n'ouvre
Terminal.app, n'appelle osascript ni le vrai fm.
"""
import http.server
import json
import os
from pathlib import Path
import socket
import socketserver
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support_tmp import short_tmp  # noqa: E402
import fm_serve  # noqa: E402
import service_supervisor  # noqa: E402

REFUSAL = 'Private Cloud Compute is not available in this context. Please use the Terminal app.'


class FakeServe(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path, pcc=True, status=200, content='OK', delay=0.0):
        self.pcc, self.status, self.content, self.requests, self.delay = pcc, status, content, [], delay
        super().__init__(str(path), Handler)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def address_string(self):
        return 'unix'

    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        pcc = {'name': 'pcc', 'available': True, 'quota': {'approaching_limit': False, 'limit_reached': False}} \
            if self.server.pcc else {'name': 'pcc', 'available': False, 'reason': REFUSAL}
        self._send(200, {'status': 'fm serve is running', 'models': [{'name': 'system', 'available': True}, pcc]})

    def do_POST(self):
        length = int(self.headers.get('Content-Length', 0))
        self.server.requests.append(json.loads(self.rfile.read(length)))
        time.sleep(self.server.delay)
        if self.server.status != 200:
            self._send(self.server.status, {'error': {'message': "Model 'pcc' is unavailable: " + REFUSAL,
                                                      'code': str(self.server.status), 'type': 'service_unavailable'}})
            return
        self._send(200, {'object': 'chat.completion', 'model': 'pcc',
                         'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': self.server.content},
                                      'finish_reason': 'stop'}]})


class FmServeTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='fms', dir=short_tmp())
        os.chmod(self.dir, 0o700)
        self.sock = Path(self.dir) / 'fm.sock'
        self.servers = []

    def tearDown(self):
        for server in self.servers:
            server.shutdown()
            server.server_close()
        for p in Path(self.dir).iterdir():
            p.unlink()
        os.rmdir(self.dir)

    def serve(self, **kw):
        server = FakeServe(self.sock, **kw)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.servers.append(server)
        return server

    def orphan(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(str(self.sock))
        s.close()   # fichier socket sans écouteur : connect() refusé

    def test_health_states(self):
        self.assertEqual('absent', fm_serve.health(self.sock)['state'])
        self.orphan()
        self.assertEqual('stopped', fm_serve.health(self.sock)['state'])
        self.sock.unlink()
        self.serve()
        state = fm_serve.health(self.sock)
        self.assertTrue(state['ok'])
        self.assertEqual('running', state['state'])
        self.assertEqual({'approaching_limit': False, 'limit_reached': False}, state['quota'])

    def test_timeout_sets_pcc_aside_until_a_completion_succeeds(self):
        # fm serve peut rester bloqué après un délai dépassé alors que /health répond (20/12, #600).
        server = self.serve(delay=1.0)
        with self.assertRaises(fm_serve.Timeout):
            fm_serve.complete(None, 'x', path=self.sock, timeout=0.2)
        state = fm_serve.health(self.sock)
        self.assertEqual('wedged', state['state'])
        self.assertFalse(state['ok'])
        self.assertFalse(fm_serve._wedged(self.sock, now=time.time() + fm_serve.WEDGE_HOLD + 1))
        with mock.patch.object(fm_serve, 'health', wraps=fm_serve.health), \
                mock.patch.object(fm_serve.subprocess, 'run') as run:
            run.return_value = mock.Mock(returncode=0, stdout='direct', stderr='')
            self.assertEqual('direct', fm_serve.respond(None, 'x', model='pcc', path=self.sock))
        server.delay = 0.0
        self.assertEqual('OK', fm_serve.complete(None, 'x', path=self.sock, timeout=5))
        self.assertEqual('running', fm_serve.health(self.sock)['state'])

    def test_start_does_not_relaunch_a_wedged_server(self):
        self.serve()
        fm_serve._mark_wedged(self.sock)
        run = mock.Mock()
        self.assertEqual({'started': False, 'state': 'wedged', 'socket': str(self.sock)},
                         fm_serve.start(self.sock, command=Path(self.dir) / 'x.command', run=run))
        run.assert_not_called()

    def test_server_outside_terminal_is_pcc_unavailable(self):
        self.serve(pcc=False)
        state = fm_serve.health(self.sock)
        self.assertFalse(state['ok'])
        self.assertEqual('pcc_unavailable', state['state'])
        self.assertIn('Terminal', state['pcc_reason'])

    def test_complete_sends_chat_completion_with_schema(self):
        server = self.serve(content='{"interdit": true}')
        schema = Path(self.dir) / 's.json'
        schema.write_text(json.dumps({'title': 'TurnClass', 'type': 'object'}))
        try:
            out = fm_serve.complete('Classe.', 'Ne fais jamais ça.', schema_path=schema, path=self.sock)
        finally:
            schema.unlink()
        self.assertEqual('{"interdit": true}', out)
        request = server.requests[0]
        self.assertEqual('pcc', request['model'])
        self.assertIs(False, request['stream'])
        self.assertEqual(0, request['temperature'])
        self.assertEqual([{'role': 'system', 'content': 'Classe.'}, {'role': 'user', 'content': 'Ne fais jamais ça.'}],
                         request['messages'])
        self.assertEqual({'type': 'json_schema', 'json_schema': {'name': 'TurnClass', 'strict': True,
                                                                 'schema': {'title': 'TurnClass', 'type': 'object'}}},
                         request['response_format'])

    def test_http_error_is_action_failed_with_message(self):
        self.serve(status=503)
        with self.assertRaises(fm_serve.ActionFailed) as caught:
            fm_serve.complete(None, 'x', path=self.sock)
        self.assertEqual(503, caught.exception.response['exit'])
        self.assertIn('Terminal', caught.exception.stderr)

    def test_oversized_request_refused_before_sending(self):
        server = self.serve()
        with self.assertRaises(fm_serve.Refused):
            fm_serve.complete(None, 'x' * (fm_serve.MAX_BYTES + 1), path=self.sock)
        self.assertEqual([], server.requests)

    def test_unreachable_server_is_unavailable(self):
        with self.assertRaises(fm_serve.Unavailable):
            fm_serve.complete(None, 'x', path=self.sock)

    def test_respond_routes_pcc_to_server_and_system_to_direct_fm(self):
        server = self.serve(content='pong')
        self.assertEqual('pong', fm_serve.respond('i', 't', model='pcc', path=self.sock))
        self.assertEqual(1, len(server.requests))
        done = mock.Mock(returncode=0, stdout='local', stderr='')
        with mock.patch.object(fm_serve.subprocess, 'run', return_value=done) as run:
            self.assertEqual('local', fm_serve.respond('i', 't', model='system', path=self.sock))
        self.assertEqual([fm_serve.FM, 'respond', '--model=system', '--greedy', '--no-stream', '--instructions=i'],
                         run.call_args.args[0])
        self.assertEqual(1, len(server.requests))

    def test_respond_pcc_without_server_falls_back_to_direct_fm(self):
        done = mock.Mock(returncode=1, stdout='', stderr='')
        with mock.patch.object(fm_serve.subprocess, 'run', return_value=done) as run:
            with self.assertRaises(fm_serve.ActionFailed):
                fm_serve.respond(None, 't', model='pcc', path=self.sock)
        self.assertIsNone(run.call_args.kwargs['stderr'])   # stderr laissé au terminal pour PCC direct

    def test_command_keeps_stderr_on_the_terminal(self):
        body = fm_serve.command_body(self.sock, Path(self.dir) / 'fm-serve.log')
        exec_line = [l for l in body.splitlines() if l.startswith('exec ')][0]
        self.assertIn('/usr/bin/fm serve --socket', exec_line)
        self.assertNotIn('2>', exec_line)
        self.assertIn('>>', exec_line)
        self.assertIn(fm_serve.WINDOW_TITLE, body)

    def test_start_opens_command_in_background_and_hides(self):
        command = Path(self.dir) / 'fm-serve.command'
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            if argv[0] == '/usr/bin/open':
                self.serve()          # la fenêtre Terminal démarre le serveur
            return mock.Mock(returncode=0, stderr='')

        self.orphan()                 # socket orphelin : retiré avant le lancement
        with mock.patch.object(fm_serve.runtime_paths, 'ensure_run_dir'):
            result = fm_serve.start(self.sock, command=command, run=run, sleep=lambda s: None)
        self.assertTrue(result['started'])
        self.assertEqual('running', result['state'])
        self.assertEqual('invisible', result['hidden'])
        self.assertEqual(['/usr/bin/open', '-g', '-a', 'Terminal', str(command)], calls[0])
        self.assertEqual('/usr/bin/osascript', calls[1][0])
        self.assertIn('set visible of', calls[1][2])
        self.assertEqual(0o700, command.stat().st_mode & 0o777)
        again = fm_serve.start(self.sock, command=command, run=run, sleep=lambda s: None)
        self.assertFalse(again['started'])
        self.assertEqual(2, len(calls))

    def test_start_refuses_a_regular_file_at_the_socket_path(self):
        self.sock.write_text('pas un socket')
        with mock.patch.object(fm_serve.runtime_paths, 'ensure_run_dir'):
            with self.assertRaises(fm_serve.Unavailable):
                fm_serve.start(self.sock, command=Path(self.dir) / 'c.command', run=mock.Mock(), sleep=lambda s: None)

    def test_hide_failure_is_reported_not_raised(self):
        run = mock.Mock(return_value=mock.Mock(returncode=1, stderr='Not authorized to send Apple events to Terminal.'))
        self.assertEqual({'hidden': False, 'reason': 'Not authorized to send Apple events to Terminal.'},
                         fm_serve.hide(run))
        self.assertEqual({'shown': False, 'reason': 'Not authorized to send Apple events to Terminal.'},
                         fm_serve.show(run))

    def test_hide_falls_back_to_minimize(self):
        run = mock.Mock(side_effect=[mock.Mock(returncode=1, stderr='visible refusé'), mock.Mock(returncode=0, stderr='')])
        self.assertEqual({'hidden': 'minimized', 'reason': 'visible refusé'}, fm_serve.hide(run))
        self.assertIn('set miniaturized of', run.call_args_list[1].args[0][2])

    def test_supervisor_records_the_hide_result(self):
        detail = {'started': True, 'state': 'running', 'hidden': False, 'reason': 'Not authorized'}
        with mock.patch.object(fm_serve, 'start', return_value=detail):
            report = service_supervisor.supervise(services=[{'name': 'fm-serve', 'health': lambda: {'ok': False, 'state': 'absent'},
                                                              'start': service_supervisor.fm_serve_start}])
        entry = report['services']['fm-serve']
        self.assertEqual('running', entry['state'])
        self.assertEqual('Not authorized', entry['start_detail']['reason'])

    def test_supervisor_does_not_double_a_server_without_pcc(self):
        with mock.patch.object(fm_serve, 'start', return_value={'started': False, 'state': 'pcc_unavailable'}):
            result = service_supervisor.fm_serve_start()
        self.assertFalse(result['ok'])
        self.assertIn('pcc_unavailable', result['reason'])
        with mock.patch.object(fm_serve, 'start', return_value={'started': True, 'state': 'running'}):
            self.assertTrue(service_supervisor.fm_serve_start()['ok'])


if __name__ == '__main__':
    unittest.main()
