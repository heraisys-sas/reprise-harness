"""File lue par l'app AutoClaw (#779) : vrai serveur MCP en stdio, sans app ni réseau."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HELPERS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HELPERS))
import autoclaw_app
from expert_mcp import Bridge
import expert_router


class AutoclawApp(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.root, self.state = self.home / 'projet', self.home / 'etat'
        for path in (self.root, self.state):
            path.mkdir(mode=0o700)
        patcher = patch.object(autoclaw_app, 'FOLDER', self.home / 'Library/Application Support/Reprise/autoclaw-app')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.bridge = Bridge(self.root, {}, self.state)
        self.addCleanup(self.bridge.close)

    def app(self, *calls):
        """Un passage de l'app : lance l'entrée MCP affichée par setup, rend le contenu de chaque appel."""
        entry = autoclaw_app.server_entry()
        lines = [{'jsonrpc': '2.0', 'id': 0, 'method': 'initialize', 'params': {}},
                 {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                 *[{'jsonrpc': '2.0', 'id': n, 'method': 'tools/call', 'params': {'name': name, 'arguments': args}}
                   for n, (name, args) in enumerate(calls, 1)]]
        done = subprocess.run([entry['command'], *entry['args']], input='\n'.join(map(json.dumps, lines)) + '\n',
                              env={'HOME': str(self.home), 'PATH': os.environ['PATH']}, text=True,
                              capture_output=True, timeout=30)
        answers = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual([item['id'] for item in answers], list(range(len(calls) + 1)), done.stderr)
        rows = []
        for item in answers[1:]:
            text = item['result']['content'][0]['text']
            rows.append(text if item['result']['isError'] else json.loads(text))
        return rows

    def ask(self, key, **more):
        return self.bridge.call('reprise_delegate', {'question': 'Combien font 2 et 2 ?', 'kind': 'chat',
                                                     'backend': 'autoclaw-app', 'request_key': key} | more)

    def test_request_waits_for_the_app_then_is_answered(self):
        self.assertEqual(self.app(('reprise_next_request', {})), [{'status': 'empty', 'remaining': 0}])
        (self.root / 'a.txt').write_text('contenu joint')
        asked = self.ask('k1', paths=['a.txt'])
        self.assertEqual((asked['status'], asked['admission_only'], asked['response']), ('admitted', True, None))
        waiting = self.bridge.call('wait_result', {'request_key': 'k1', 'wait_seconds': 1})
        self.assertEqual((waiting['status'], waiting['task_status']), ('timeout', 'pending'))
        self.ask('k2')

        first, = self.app(('reprise_next_request', {}))
        self.assertEqual((first['request_id'], first['remaining']), (asked['task_id'], 1))
        self.assertIn('Combien font 2 et 2 ?', first['question'])
        self.assertIn('contenu joint', first['question'])
        waiting = self.bridge.call('wait_result', {'request_key': 'k1', 'wait_seconds': 1})
        self.assertEqual(waiting['task_status'], 'dispatched')

        answer = {'request_id': first['request_id'], 'answer': 'Quatre'}
        sent, again, other, second = self.app(
            ('reprise_submit_answer', answer), ('reprise_submit_answer', answer),
            ('reprise_submit_answer', answer | {'answer': 'Cinq'}), ('reprise_next_request', {}))
        self.assertEqual((sent['status'], again['status']), ('recorded', 'recorded'))
        self.assertIn('déjà une autre réponse', other)
        self.assertNotEqual(second['request_id'], first['request_id'])  # une demande prise n'est jamais redonnée

        done = self.bridge.call('wait_result', {'request_key': 'k1', 'wait_seconds': 1})
        self.assertEqual((done['status'], done['backend'], done['result']['reponse']), ('finished', 'autoclaw-app', 'Quatre'))
        full = self.bridge.call('reprise_requests', {'request_key': 'k1', 'view': 'full'})
        self.assertEqual((full['response'], full['source']), ('Quatre', 'autoclaw_app_tasks'))
        self.assertEqual({key: autoclaw_app.status()[key] for key in ('status', 'waiting', 'taken_without_answer', 'answered')},
                         {'status': 'ready', 'waiting': 0, 'taken_without_answer': 1, 'answered': 1})

    def test_nothing_is_queued_before_the_first_visit(self):
        refused = self.ask('k1')
        self.assertEqual(refused['status'], 'engine_unavailable')
        self.assertIn('autoclaw-app setup', refused['reason'])
        self.assertFalse((autoclaw_app.FOLDER / 'tasks.sqlite').exists())
        self.assertEqual(autoclaw_app.status()['status'], 'absent')

    def test_wrong_calls_are_explained_and_change_nothing(self):
        self.app(('reprise_next_request', {}))
        task_id = self.ask('k1')['task_id']
        rows = self.app(('reprise_submit_answer', {'request_id': task_id, 'answer': 'trop tôt'}),
                        ('reprise_submit_answer', {'request_id': 'inconnu', 'answer': 'x'}),
                        ('reprise_submit_answer', {'request_id': task_id}), ('autre', {}))
        self.assertEqual([type(row) for row in rows], [str] * 4)
        self.assertEqual(autoclaw_app.status()['waiting'], 1)

    def test_only_a_named_call_uses_the_app(self):
        self.app(('reprise_next_request', {}))
        self.assertIn('autoclaw-app', expert_router.NEVER_AUTO_BACKENDS)
        self.assertNotIn('autoclaw-app', expert_router._configured_backends(self.bridge))
        row = next(row for row in self.bridge.call('reprise_backends', {})['backends'] if row['id'] == 'autoclaw-app')
        self.assertTrue(row['configured'] and row['last_visit'])
        with self.assertRaises(ValueError):
            self.bridge.call('reprise_followup', {'question': 'Suite', 'thread_id': 'x', 'backend': 'autoclaw-app',
                                                  'request_key': 'k9'})

    def test_setup_gives_what_the_app_needs(self):
        text = autoclaw_app.setup()
        for expected in (sys.executable, 'autoclaw_app.py mcp', 'reprise_next_request', 'crédit'):
            self.assertIn(expected, text)


if __name__ == '__main__':
    unittest.main()
