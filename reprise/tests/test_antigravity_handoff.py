"""#341 Lot 3 : lecteur Antigravity dans handoff_readers, reprise_handoff_checkpoint et hooks.json."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import antigravity_integration as integration
import handoff_checkpoint as hc
import handoff_readers as readers
import handoff_service as service
import harness_integration
import package_helpers
import state_install

SECRET = 'AIzaSyD-secret-key-0123456789abcdef'


def _write_transcript(brain_dir, sid, entries, *, cwd=None, use_subdir=True):
    session_dir = brain_dir / sid
    log = (session_dir / '.system_generated/logs/transcript.jsonl'
           if use_subdir else session_dir / 'transcript.jsonl')
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text('\n'.join(json.dumps(e) for e in entries) + '\n', encoding='utf-8')
    if cwd is not None:
        (session_dir / 'session.json').write_text(json.dumps({'id': sid, 'cwd': str(cwd)}), encoding='utf-8')
    return log


class AntigravityHandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.addCleanup(harness_integration._restore_directory_writes, self.base)
        self.brain = self.base / 'brain'
        self.brain.mkdir()
        self.project = self.base / 'proj'
        (self.project / '.git').mkdir(parents=True)
        self.other = self.base / 'other'
        (self.other / '.git').mkdir(parents=True)
        self.state = self.base / 'state'

    def test_reader_normalizes_antigravity_transcript_and_filters_tools(self):
        previous = hc.build([{'seq': 1, 'role': 'operator', 'text': 'Interdit : jamais sur main.'}],
                            source='antigravity:ag-1')
        entries = [
            {
                'step_index': 0,
                'source': 'USER_EXPLICIT',
                'type': 'USER_INPUT',
                'created_at': '2026-12-03T00:10:00Z',
                'content': (
                    '<CONTEXT_SUMMARY>\n' + previous + '\nRESUME INTERNE NATIF NE PAS INJECTER\n</CONTEXT_SUMMARY>\n'
                    '<USER_REQUEST>\nCorrige #341 avec jeton ' + SECRET + '.\n</USER_REQUEST>'
                ),
            },
            {
                'step_index': 1,
                'source': 'USER_EXPLICIT',
                'type': 'USER_INPUT',
                'created_at': '2026-12-03T00:11:00Z',
                'content': '<USER_REQUEST>\nAjoute les tests sur agy/341-integration-antigravity.\n</USER_REQUEST>\n<user_information>\nActive Workspaces:\n- ' + str(self.project) + '\n</user_information>',
            },
            {
                'step_index': 2,
                'source': 'MODEL',
                'type': 'PLANNER_RESPONSE',
                'created_at': '2026-12-03T00:12:00Z',
                'content': 'Délégation lancée.',
                'thinking': 'Raisonnement privé à ne pas extraire.',
                'tool_calls': [
                    {'name': 'reprise_delegate', 'args': {'request_key': 'rk-ag-1', 'backend': 'chatgpt'}},
                    {'name': 'run_command', 'args': {'CommandLine': 'cat .env'}},
                ],
            },
            {
                'step_index': 3,
                'source': 'MODEL',
                'type': 'GENERIC',
                'content': 'SORTIE BASH CONFIDENTIELLE',
            },
        ]
        _write_transcript(self.brain, 'ag-1', entries, cwd=self.project)
        session = readers.read_session('antigravity', 'ag-1', sessions_dir=self.brain)
        roles = [ev['role'] for ev in session['events']]
        self.assertIn('operator', roles)
        self.assertIn('assistant', roles)
        self.assertIn('receipt', roles)
        self.assertEqual(session['stats']['reinjected_checkpoints'], 1)
        self.assertEqual(session['stats']['excluded_tool'], 1)
        dumped = json.dumps(session['events'])
        self.assertNotIn('SORTIE BASH CONFIDENTIELLE', dumped)
        self.assertNotIn('Raisonnement privé', dumped)

        out = service.call(self.state, self.project, {'harness': 'antigravity', 'session_id': 'ag-1'},
                           sessions_dir=self.brain)
        self.assertEqual(out['status'], 'finished', out)
        self.assertFalse(out['inference_executed'])
        self.assertNotIn(SECRET, out['checkpoint'])
        self.assertNotIn('RESUME INTERNE NATIF', out['checkpoint'])
        self.assertIn('jamais sur main', out['checkpoint'])
        self.assertEqual(out['counts']['excluded_tool'], 1)
        self.assertTrue(out['native_summary']['retrievable'])
        self.assertFalse(out['native_summary']['injected'])

    def test_antigravity_reader_enforces_same_project_scope_and_cursor(self):
        _write_transcript(self.brain, 'ag-old', [{
            'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT',
            'created_at': '2026-12-03T00:01:00Z',
            'content': '<USER_REQUEST>\nAncienne session.\n</USER_REQUEST>',
        }], cwd=self.project)
        _write_transcript(self.brain, 'ag-new', [{
            'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT',
            'created_at': '2026-12-03T00:05:00Z',
            'content': '<USER_REQUEST>\nSession courante.\n</USER_REQUEST>',
        }], cwd=self.project)
        _write_transcript(self.brain, 'ag-other', [{
            'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT',
            'created_at': '2026-12-03T00:10:00Z',
            'content': '<USER_REQUEST>\nAutre dépôt secret.\n</USER_REQUEST>',
        }], cwd=self.other)

        refused = service.call(self.state, self.project, {'harness': 'antigravity', 'session_id': 'ag-other'},
                               sessions_dir=self.brain)
        self.assertEqual(refused['status'], 'refused')
        self.assertEqual(refused['reason'], 'out_of_scope')

        prev = service.call(self.state, self.project,
                            {'harness': 'antigravity', 'before_session_id': 'ag-new'},
                            sessions_dir=self.brain)
        self.assertEqual(prev['status'], 'finished', prev)
        self.assertEqual(prev['session_id'], 'ag-old')

    def test_reads_conversation_summaries_sqlite_read_only(self):
        support = self.base / 'ag-cli'
        brain = support / 'brain'
        brain.mkdir(parents=True)
        conn = sqlite3.connect(support / 'conversation_summaries.db')
        conn.execute('CREATE TABLE conversation_summaries (conversation_id text PRIMARY KEY, workspace_uris text, parent_conversation_id text, last_user_input_time text, last_modified_time text)')
        conn.execute('INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)',
                     ('ag-db', json.dumps(['file://' + str(self.project)]), '', '2026-12-03T00:00:00Z', '2026-12-03T00:02:00Z'))
        conn.commit()
        conn.close()
        _write_transcript(brain, 'ag-db', [{
            'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT',
            'content': '<USER_REQUEST>\nTest SQLite ro.\n</USER_REQUEST>',
        }])
        out = service.call(self.state, self.project, {'harness': 'antigravity'}, sessions_dir=brain)
        self.assertEqual(out['status'], 'finished', out)
        self.assertEqual(out['session_id'], 'ag-db')

    def test_plugin_ships_hooks_json_and_reprise_hook_executes(self):
        app = self.base / 'Reprise.app'
        root = package_helpers.package(SOURCE, app)
        runtime = root.parent / 'runtime'
        (runtime / 'bin').mkdir(parents=True)
        (runtime / 'bin/python3').write_text('#!/bin/sh\nexit 0\n')
        (runtime / 'bin/python3').chmod(0o700)
        (runtime / 'runtime-manifest.json').write_text(json.dumps({'files': harness_integration.tree_files(runtime)}))
        payload = json.loads((root / 'payload-manifest.json').read_text())
        payload['runtime'] = {'fixture': True}
        (root / 'payload-manifest.json').write_text(json.dumps(payload))
        native = root.parent.parent / 'MacOS'
        native.mkdir(exist_ok=True)
        (native / 'Reprise').write_text('#!/bin/sh\nexit 0\n')
        (native / 'Reprise').chmod(0o700)
        home = self.base / 'home'
        home.mkdir()
        state = home / 'Library/Application Support/Reprise/state'
        state_install.initialize(state)
        with patch.dict(os.environ, {'AGENT_RESUME_STATE': str(state)}), \
             patch.object(integration, 'probe_tools', return_value=list(integration.REQUIRED_TOOLS)):
            integration.apply(root, integration.plan(root, home, self.project))

        plugin_dir = home / 'Library/Application Support/Reprise/antigravity-integration/plugins/reprise-harness'
        hooks = json.loads((plugin_dir / 'hooks.json').read_text())
        self.assertIn('reprise-handoff', hooks)
        self.assertIn('SessionStart', hooks['reprise-handoff'])
        self.assertIn('PreInvocation', hooks['reprise-handoff'])
        self.assertIn('Stop', hooks['reprise-handoff'])
        hook_py = plugin_dir / 'hooks/reprise_hook.py'
        self.assertTrue(hook_py.is_file())

        proc = subprocess.run([sys.executable, str(hook_py), 'session-start'],
                              input=json.dumps({'cwd': str(self.project)}),
                              capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        res = json.loads(proc.stdout)
        self.assertIn('reprise_handoff_checkpoint', json.dumps(res))

        _write_transcript(self.brain, 'ag-hook', [{
            'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT',
            'content': '<USER_REQUEST>\nReprendre le hook Lot 3.\n</USER_REQUEST>',
        }], cwd=self.project)
        env = dict(os.environ, AGENT_RESUME_STATE=str(state),
                   ANTIGRAVITY_BRAIN_DIR=str(self.brain),
                   REPRISE_ANTIGRAVITY_INJECT_CHECKPOINT='1')
        proc_pre = subprocess.run([sys.executable, str(hook_py), 'pre-invocation'],
                                  input=json.dumps({'cwd': str(self.project), 'conversationId': 'ag-hook'}),
                                  capture_output=True, text=True, env=env, timeout=10)
        self.assertEqual(proc_pre.returncode, 0, proc_pre.stderr)
        res_pre = json.loads(proc_pre.stdout)
        injected = res_pre['injectSteps'][0]['systemMessage']['systemMessage']
        self.assertIn('<reprise-checkpoint', injected)
        self.assertIn('Reprendre le hook Lot 3', injected)

        proc_stop = subprocess.run([sys.executable, str(hook_py), 'stop'],
                                   input='{}', capture_output=True, text=True, timeout=10)
        self.assertEqual(proc_stop.returncode, 0)
        self.assertEqual(json.loads(proc_stop.stdout), {})


if __name__ == '__main__':
    unittest.main()
