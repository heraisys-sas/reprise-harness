"""#646 : détachement receipt dsh/autoclaw/claude-code et option verify de reprise_delegate.

Runners réels, faux CLI : aucune inférence, aucun réseau."""
import ast
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import dsh_jobs
import expert_mcp
import reprise_verify
from test_autoclaw_expert import ROUTE, FakeAutoClaw

# Faux CLI claude : drapeaux, login natif, un résultat ; comportement piloté par des fichiers voisins.
FAKE_CLAUDE = '''
import json, os, sys, time
here = os.path.dirname(os.path.abspath(__file__))
def flag(name):
    return os.path.exists(os.path.join(here, name))
argv = sys.argv[1:]
if '--help' in argv:
    print('--safe-mode --restricted --strict-mcp-config --permission-prompts --tools '
          '--disable-slash-commands --no-chrome --session-id --effort --verbose')
elif 'status' in argv:
    print(json.dumps({'loggedIn': not flag('logged-out'), 'authMethod': 'claude.ai', 'apiProvider': 'firstParty'}))
else:
    sys.stdin.read()
    with open(os.path.join(here, 'calls'), 'a') as sink:
        sink.write(json.dumps({'argv': argv, 'chain': os.environ.get('REPRISE_CALL_CHAIN'),
                               'api_key': 'ANTHROPIC_API_KEY' in os.environ}) + chr(10))
    if flag('hang'):
        time.sleep(10)
    session = argv[argv.index('--resume' if '--resume' in argv else '--session-id') + 1]
    print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'session_id': session,
                      'result': 'Revue Claude.', 'modelUsage': {'claude-sonnet-test': {}}}))
'''


class Uniform(FakeAutoClaw):
    def setUp(self):
        super().setUp()
        self.state.chmod(0o700)
        self.bin = Path(self.temp.name) / 'bin'
        self.bin.mkdir()
        self.claude = self.bin / 'claude'
        self.claude.write_text('#!' + sys.executable + FAKE_CLAUDE, encoding='utf-8')
        self.claude.chmod(0o755)
        self.bridges = []
        self.bridge = self.make_bridge()

    def make_bridge(self, **extra):
        options = dict({'claude_program': str(self.claude), 'autoclaw_program': str(self.app),
                        'autoclaw_home': str(self.home), 'automatic_fallback_enabled': False}, **extra)
        bridge = expert_mcp.Bridge(self.root, {}, self.state, **options)
        self.bridges.append(bridge)
        return bridge

    def tearDown(self):
        # Avant la suppression du répertoire temporaire par la classe mère.
        for bridge in self.bridges:
            for pid, status in bridge.db.execute('SELECT pid,status FROM dsh_jobs').fetchall():
                if status == 'running' and pid:
                    try:
                        os.killpg(pid, signal.SIGTERM)
                    except (ProcessLookupError, PermissionError):
                        pass
            bridge.close()
        super().tearDown()

    def delegate(self, key, backend='claude-code', mode='receipt', **extra):
        args = {'question': 'Question ' + backend, 'kind': 'expertise', 'request_key': key, 'backend': backend,
                'return_mode': mode, 'wait_seconds': 30}
        if backend == 'autoclaw':
            args['autoclaw_route'] = ROUTE
        args.update(extra)
        return self.bridge.call('reprise_delegate', args)

    def wait(self, key, seconds=30):
        return self.bridge.call('wait_result', {'request_key': key, 'wait_seconds': seconds})

    def active_turns(self):
        return self.bridge.db.execute('SELECT COUNT(*) FROM expert_active_turns').fetchone()[0]

    def test_claude_and_autoclaw_detach_then_publish_and_followup(self):
        for backend, answer, table in (('claude-code', 'Revue Claude.', 'claude_expert_routes'),
                                       ('autoclaw', 'Réponse AutoClaw.', 'autoclaw_expert_routes')):
            with self.subTest(backend=backend):
                admitted = self.delegate('a-' + backend, backend)
                self.assertEqual((admitted['status'], admitted['dispatch'], admitted['backend']),
                                 ('admitted', dsh_jobs.DISPATCH, backend), admitted)
                done = self.wait('a-' + backend)
                self.assertEqual((done['status'], done['response'], done['backend']),
                                 ('finished', answer, backend), done)
                self.assertNotIn('verify', done)
                self.assertEqual(self.active_turns(), 0)
                self.assertEqual(self.bridge.db.execute('SELECT COUNT(*) FROM %s' % table).fetchone()[0], 1)
                follow = self.bridge.call('reprise_followup', {
                    'question': 'Suite', 'thread_id': done['thread_id'], 'backend': backend,
                    'request_key': 'f-' + backend, 'return_mode': 'receipt'})
                self.assertEqual(follow['status'], 'admitted', follow)
                self.assertEqual(self.wait('f-' + backend)['status'], 'finished')
        self.assertIn('"api_key": false', (self.bin / 'calls').read_text().splitlines()[0])  # G1

    def test_awaited_and_detached_turns_are_the_same_turn(self):
        """#275 : le pont et le runner exécutent le même tour par dsh_jobs.run_turn."""
        for backend in ('claude-code', 'autoclaw'):
            with self.subTest(backend=backend), patch.object(dsh_jobs, 'spawn', return_value=1) as spawn, \
                    patch.object(dsh_jobs, 'run_turn', return_value={'status': 'finished', 'response': 'ok'}) as run:
                self.delegate('s-' + backend, backend)
                self.delegate('t-' + backend, backend, mode='full', question='Autre')
                detached, awaited = spawn.call_args.args[2], dict(run.call_args.args[1])
                awaited['call_chain'] = list(awaited['call_chain'])
                awaited['question'] = detached['question']
                self.assertEqual({key: detached[key] for key in awaited}, awaited)

    def test_runner_keeps_call_chain_and_no_api_key_or_prompt_on_argv(self):
        spawned = []
        real = dsh_jobs.subprocess.Popen

        def spy(command, *args, **options):
            if Path(command[-1]).parent.name == dsh_jobs.JOB_DIR:  # Popen sert aussi à git et au préflight
                spawned.append((command, options['env']))
            return real(command, *args, **options)

        with patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'sk-test'}), \
                patch.object(dsh_jobs.subprocess, 'Popen', side_effect=spy):
            self.delegate('i-1')
        self.wait('i-1')
        command, env = spawned[0]
        self.assertEqual(env['REPRISE_CALL_CHAIN'], 'claude-code')  # #661
        self.assertNotIn('ANTHROPIC_API_KEY', env)
        self.assertNotIn('Question', ' '.join(command))

    def test_preflight_refusal_admits_no_runner(self):
        (self.bin / 'logged-out').touch()
        with patch.object(dsh_jobs, 'spawn') as spawn, patch('apple_expert.configured', return_value=False):
            refused = self.delegate('b-1')
        spawn.assert_not_called()
        self.assertEqual(refused['status'], 'blocked_auth', refused)
        (self.home / '.zcode' / 'v2' / 'credentials.json').unlink()
        with patch.object(dsh_jobs, 'spawn') as spawn, patch('apple_expert.configured', return_value=False):
            refused = self.delegate('b-2', 'autoclaw')
        spawn.assert_not_called()
        self.assertEqual(refused['status'], 'engine_unavailable', refused)
        self.assertEqual(self.active_turns(), 0)

    def test_operator_cli_path_stays_synchronous(self):
        self.bridge.client_source = 'cli'
        with patch.object(dsh_jobs, 'spawn') as spawn:
            receipt = self.delegate('c-1')
        spawn.assert_not_called()
        self.assertEqual(receipt['status'], 'finished', receipt)

    def test_claude_worker_verify_targets_the_issue_worktree(self):
        bridge = self.make_bridge(claude_workspace_write=True)
        with patch('claude_worker.delegate', return_value={'status': 'finished', 'response': 'ok'}), \
                patch.object(reprise_verify, 'submit',
                             return_value={'status': 'admitted', 'request_key': 'rv-1'}) as submit:
            result = bridge.call('reprise_delegate', {
                'question': 'Q', 'kind': 'batch', 'backend': 'claude-code', 'mode': 'implementation',
                'issue': 7, 'request_key': 'w-2', 'verify': 'full'})
        self.assertEqual(submit.call_args.args[2], {'level': 'full', 'issue': 7})
        self.assertEqual(result['verify_request_key'], 'rv-1')

    def test_lost_runner_is_indeterminate_under_its_own_backend(self):
        (self.bin / 'hang').touch()
        pid = self.delegate('d-1')['runner_pid']
        self.assertEqual(self.active_turns(), 1)
        for _ in range(200):
            if (self.bin / 'calls').exists():
                break
            time.sleep(0.05)
        os.killpg(pid, signal.SIGKILL)  # le faux claude, dans son propre groupe, meurt à son échéance
        lost = self.wait('d-1', 20)
        self.assertEqual((lost['status'], lost['state'], lost['backend']),
                         ('indeterminate', 'indeterminate', 'claude-code'), lost)
        self.assertEqual(self.active_turns(), 0)
        self.assertEqual(len((self.bin / 'calls').read_text().splitlines()), 1)  # G3 : aucune relance

    def test_verify_refusal_keeps_the_result_sync_and_detached(self):
        sync = self.delegate('e-1', mode='full', verify='targeted')  # projet non déclaré au registre
        self.assertEqual((sync['status'], sync['response'], sync['verify']['status']),
                         ('finished', 'Revue Claude.', 'unavailable'), sync)
        self.assertTrue(sync['verify']['reason'])
        self.delegate('e-2', question='Autre', verify='full')
        done = self.wait('e-2')
        self.assertEqual((done['status'], done['response'], done['verify']['status']),
                         ('finished', 'Revue Claude.', 'unavailable'), done)

    def test_verify_key_is_attached_and_outside_the_request_identity(self):
        cached = {'status': 'finished', 'request_key': 'rv-2', 'verdict': {'status': 'passed', 'level': 'full'}}
        with patch.object(reprise_verify, 'submit', return_value=cached) as submit:
            first = self.delegate('g-1', mode='full', verify='full')
            replay = self.delegate('g-1', mode='full', verify='targeted')
        self.assertEqual(submit.call_count, 1)
        self.assertEqual(submit.call_args.args[2], {'level': 'full'})
        self.assertEqual((first['verify']['verdict']['status'], replay['verify_request_key']), ('passed', 'rv-2'))
        self.assertEqual(len((self.bin / 'calls').read_text().splitlines()), 1)

    def test_verify_respects_the_tool_grant_and_validates_input(self):
        bridge = self.make_bridge(allowed_tools=['reprise_delegate'])
        with patch.object(reprise_verify, 'submit') as submit:
            result = bridge.call('reprise_delegate', {'question': 'Q', 'kind': 'expertise', 'request_key': 'h-1',
                                                      'backend': 'claude-code', 'verify': 'targeted'})
        submit.assert_not_called()
        self.assertEqual(result['verify']['status'], 'unavailable', result)
        with self.assertRaisesRegex(ValueError, 'verify'):
            self.delegate('h-2', verify='rm -rf')

    def test_claude_execution_budget_stays_refused(self):
        with patch.object(dsh_jobs, 'spawn') as spawn, self.assertRaises(expert_mcp.BudgetNotSupported):
            self.delegate('j-1', execution_seconds=10)
        spawn.assert_not_called()

    def test_job_lost_before_admission_keeps_its_backend_and_frees_the_slot(self):
        dead = subprocess.Popen([sys.executable, '-c', ''])
        dead.wait()
        db = self.bridge.db
        for key, stored, expected in (('l-1', 'autoclaw', 'autoclaw'), ('l-2', None, 'dsh')):
            with self.subTest(expected=expected):
                self.assertIsNone(self.bridge.requests.begin(key, {'question': key}))
                with db:
                    db.execute('INSERT INTO dsh_jobs(scope,request_key,status,pid,deadline_at,backend)'
                               " VALUES (?,?,'running',?,?,?)",
                               (str(self.bridge.root), key, dead.pid, time.time() + 60, stored))
                    db.execute('INSERT INTO expert_active_turns(backend,slot,request_key) VALUES (?,?,?)',
                               (expected, '0', key))
                dsh_jobs.settle(self.bridge.db_path, str(self.bridge.root), key)
                result = self.bridge.requests.lookup({'request_key': key})['result']
                self.assertEqual((result['status'], result['backend']), ('indeterminate', expected))
                self.assertEqual(self.active_turns(), 0)

    def test_runner_attaches_the_verify_key_to_ledger_and_wait_result(self):
        with patch.object(dsh_jobs, 'spawn', return_value=0):  # le runner est joué ici, en processus
            self.delegate('m-1')
        root = str(self.bridge.root)
        payload = self.bin / 'payload.json'
        payload.write_text(json.dumps({
            'root': root, 'request_key': 'm-1', 'backend': 'claude-code', 'db_path': str(self.bridge.db_path),
            'state': str(self.state), 'verify': 'targeted', 'verify_allowed': True, 'parent_pid': 0}))
        with self.bridge.db:
            self.bridge.db.execute('INSERT INTO dsh_jobs(scope,request_key,status,deadline_at,backend)'
                                   " VALUES (?,'m-1','running',?,'claude-code')", (root, time.time() + 60))
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        with patch.object(dsh_jobs, '_execute', return_value={'status': 'finished', 'response': 'ok'}), \
                patch.object(reprise_verify, 'submit',
                             return_value={'status': 'admitted', 'request_key': 'rv-3'}):
            dsh_jobs.main([str(payload)])
        self.assertFalse(payload.exists())
        ledger = self.bridge.call('reprise_requests', {'request_key': 'm-1'})['result']
        done = self.wait('m-1', 5)
        self.assertEqual((ledger['verify_request_key'], done['verify_request_key'], done['response']),
                         ('rv-3', 'rv-3', 'ok'), done)

    def test_legacy_job_table_gains_the_backend_column(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute(dsh_jobs.SCHEMA.replace('backend TEXT, ', ''))
        db.execute("INSERT INTO dsh_jobs(scope,request_key,status) VALUES ('s','k','done')")
        dsh_jobs.setup(db)
        dsh_jobs.setup(db)
        self.assertIsNone(dsh_jobs.job(db, 's', 'k')['backend'])


class Python39(unittest.TestCase):
    def test_touched_modules_parse_as_python_3_9(self):
        root = Path(__file__).parents[1]
        for name in ('dsh_jobs.py', 'expert_mcp.py', 'expert_readonly.py', 'expert_schemas.py'):
            ast.parse((root / name).read_text(encoding='utf-8'), feature_version=(3, 9))


if __name__ == '__main__':
    unittest.main()
