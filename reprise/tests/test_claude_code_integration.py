"""#295 : entrée MCP Claude Code gérée via un faux binaire claude et un HOME temporaire.

Aucun appel au vrai CLI claude ; le faux binaire tient son propre magasin.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import claude_code_integration as integration
import harness_integration
import package_helpers
import state_install

FAKE_CLAUDE = textwrap.dedent(r'''
    # -*- coding: utf-8 -*-
    import json, os, sys
    from pathlib import Path
    store_path = Path(os.environ['FAKE_CLAUDE_STORE'])
    with open(os.environ['FAKE_CLAUDE_LOG'], 'a') as log:
        log.write(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd(), 'home': os.environ.get('HOME')}) + '\n')
    store = json.loads(store_path.read_text()) if store_path.exists() else {}
    cwd = os.path.realpath(os.getcwd())
    local = store.setdefault(cwd, {})
    args = sys.argv[1:]
    def save():
        store_path.write_text(json.dumps(store))
    if args[:2] == ['mcp', 'get']:
        if len(args) != 3:
            print("error: unknown option '" + args[3] + "'", file=sys.stderr); sys.exit(1)
        name = args[2]
        entry, scope = local.get(name), 'local'
        if entry is None and name in store.get('__user__', {}):
            entry, scope = store['__user__'][name], 'user'
        if entry is None:
            print('No MCP server named "%s". Run `claude mcp add` to add one.' % name, file=sys.stderr); sys.exit(1)
        ok = os.access(entry['command'], os.X_OK) and os.environ.get('FAKE_CLAUDE_FORCE_FAILED') != '1'
        labels = {'local': 'Local config (private to you in this project)',
                  'user': 'User config (available in all your projects)'}
        lines = [name + ':', '  Scope: ' + labels[scope],
                 '  Status: ' + ('✔ Connected' if ok else '✗ Failed to connect'),
                 '  Type: stdio', '  Command: ' + entry['command'], '  Args: ' + ' '.join(entry.get('args', []))]
        if entry.get('env'):
            lines.append('  Environment:')
            lines += ['    %s=%s' % kv for kv in entry['env'].items()]
        lines += ['', 'To remove this server, run: claude mcp remove "%s" -s %s' % (name, scope)]
        print('\n'.join(lines)); sys.exit(0)
    if args[:2] == ['mcp', 'add-json']:
        name, value = args[2], json.loads(args[3])
        if args[4:] != ['-s', 'local']:
            sys.exit(2)
        if os.environ.get('FAKE_CLAUDE_FAIL_ADD') == '1':
            print('simulated failure', file=sys.stderr); sys.exit(1)
        if name in local:
            print('MCP server ' + name + ' already exists in local config', file=sys.stderr); sys.exit(1)
        local[name] = value; save(); print('Added stdio MCP server ' + name + ' to local config'); sys.exit(0)
    if args[:2] == ['mcp', 'remove']:
        name = args[2]
        if args[3:] != ['-s', 'local'] or name not in local:
            print('No local-scoped MCP server found with name: ' + name, file=sys.stderr); sys.exit(1)
        del local[name]; save(); print('Removed MCP server ' + name + ' from local config'); sys.exit(0)
    sys.exit(3)
''').lstrip()


def make_fake_claude(folder):
    program = Path(folder) / 'bin/claude'
    program.parent.mkdir(parents=True, exist_ok=True)
    program.write_text('#!' + sys.executable + ' -I\n' + FAKE_CLAUDE)
    program.chmod(0o700)
    return program


TOOLS = sorted(set(integration.REQUIRED_TOOLS) | {'get_task', 'approval_list'})


class ClaudeCodeIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.addCleanup(harness_integration._restore_directory_writes, self.base)
        self.root = self.bundle(self.base / 'Reprise.app', '#!/bin/sh\nexit 99\n')
        self.home = self.base / 'home'
        self.state = self.home / 'Library/Application Support/Reprise/state'
        state_install.initialize(self.state)
        self.workspace = self.base / 'workspace'
        self.workspace.mkdir()
        self.program = make_fake_claude(self.base / 'tools')
        self.store = self.base / 'fake-store.json'
        self.log = self.base / 'fake-log.jsonl'
        env = patch.dict(os.environ, {'REPRISE_STATE': str(self.state), 'FAKE_CLAUDE_STORE': str(self.store),
                                      'FAKE_CLAUDE_LOG': str(self.log)})
        env.start()
        self.addCleanup(env.stop)
        probe = patch.object(integration, 'probe_tools', return_value=TOOLS)
        self.probe = probe.start()
        self.addCleanup(probe.stop)
        _, self.managed = integration.paths(self.home)

    @staticmethod
    def bundle(app, python):
        root = package_helpers.package(SOURCE, app)
        runtime = root.parent / 'runtime'
        (runtime / 'bin').mkdir(parents=True)
        (runtime / 'bin/python3').write_text(python)
        (runtime / 'bin/python3').chmod(0o700)
        (runtime / 'runtime-manifest.json').write_text(json.dumps({'files': harness_integration.tree_files(runtime)}))
        payload = json.loads((root / 'payload-manifest.json').read_text())
        payload['runtime'] = {'fixture': True}
        (root / 'payload-manifest.json').write_text(json.dumps(payload))
        return root

    def plan(self, **kwargs):
        kwargs.setdefault('program', str(self.program))
        return integration.plan(self.root, self.home, self.workspace, **kwargs)

    def install(self, **kwargs):
        return integration.apply(self.root, self.plan(**kwargs))

    def entries(self):
        store = json.loads(self.store.read_text()) if self.store.exists() else {}
        return store.get(os.path.realpath(self.workspace), {})

    def put(self, entry, scope='local'):
        store = json.loads(self.store.read_text()) if self.store.exists() else {}
        key = '__user__' if scope == 'user' else os.path.realpath(self.workspace)
        store.setdefault(key, {})[integration.CONNECTOR_NAME] = entry
        self.store.write_text(json.dumps(store))

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line)['argv'] for line in self.log.read_text().splitlines()]

    def verify(self):
        return integration.verify(self.root, self.home, self.workspace, str(self.program))

    def manifest(self):
        return json.loads((self.managed / 'managed.json').read_text())

    def test_module_never_names_the_claude_code_user_file(self):
        text = (SOURCE / 'claude_code_integration.py').read_text()
        self.assertNotIn('claude.json', text)
        self.assertNotIn('.claude/', text)

    def test_plan_is_read_only_and_uses_get_without_scope_option(self):
        before = harness_integration.tree_files(self.home)
        preview = self.plan()
        self.assertEqual(harness_integration.tree_files(self.home), before)
        self.assertFalse(self.store.exists())
        self.assertEqual(self.calls(), [['mcp', 'get', 'reprise-harness']])
        self.assertEqual(preview['operations'], ['add-json'])
        self.assertTrue(preview['changed'])
        self.assertFalse(preview['release_present'])

    def test_fresh_install_targets_release_with_expected_arguments_and_is_idempotent(self):
        result = self.install()
        self.assertTrue(result['changed'])
        self.assertEqual(result['health'], 'connected')
        entry = self.entries()['reprise-harness']
        self.assertIn('/integration-releases/', entry['command'])
        self.assertTrue(entry['args'][3].endswith('/Contents/Resources/helpers/expert_mcp.py'))
        args = entry['args']
        self.assertEqual(args[args.index('--project-root') + 1], str(self.workspace))
        self.assertIn('--socket', args)
        self.assertIn('--desktop-socket', args)
        for retired in ('--state', '--chatgpt-state', '--chatgpt-dispatch', '--no-chatgpt-dispatch', '--tools'):
            self.assertNotIn(retired, args)
        self.assertNotIn('--metaai-config', args)
        self.assertIn(['mcp', 'add-json', 'reprise-harness', json.dumps(entry, separators=(',', ':')), '-s', 'local'],
                      self.calls())
        manifest = self.manifest()
        self.assertEqual((manifest['status'], manifest['origin'], manifest['scope']), ('installed', 'reprise-managed', 'local'))
        self.assertIn('updated_at', manifest)
        again = self.plan()
        self.assertFalse(again['changed'])
        self.assertEqual(integration.apply(self.root, again)['changed'], False)
        verified = self.verify()
        self.assertTrue(verified['ok'], verified)
        self.assertIn('wait_result', verified['tools'])

    def test_metaai_config_added_only_when_connection_file_exists(self):
        metaai = self.home / 'Library/Application Support/Reprise/connections/metaai.json'
        metaai.parent.mkdir(parents=True)
        metaai.write_text('{}')
        self.install()
        args = self.entries()['reprise-harness']['args']
        self.assertEqual(args[args.index('--metaai-config') + 1], str(metaai))

    def test_purged_release_is_detected_by_verify_and_repaired_by_apply(self):
        self.install()
        release = Path(self.manifest()['release'])
        harness_integration._restore_directory_writes(release)
        shutil.rmtree(release)
        diagnosis = self.verify()
        self.assertFalse(diagnosis['ok'])
        self.assertIn('command_missing', diagnosis['findings'])
        self.assertIn('not_connected', diagnosis['findings'])
        repair = diagnosis['repair_plan']
        self.assertTrue(repair['changed'])
        self.assertFalse(repair['release_present'])
        result = integration.apply(self.root, repair)
        self.assertEqual(result['health'], 'connected')
        self.assertTrue(self.verify()['ok'])

    def test_unmanaged_dead_entry_requires_explicit_adoption(self):
        dead = {'type': 'stdio', 'command': str(self.base / 'builds/59efa3a7/integration-releases/x/Contents/Resources/runtime/bin/python3'),
                'args': ['-E', '-s', '-B', 'expert_mcp.py'], 'env': {'TOKEN': 'fixture-secret'}}
        self.put(dead)
        diagnosis = self.verify()
        self.assertFalse(diagnosis['ok'])
        self.assertIn('command_missing', diagnosis['findings'])
        self.assertIn('unmanaged', diagnosis['findings'])
        self.assertIn('--adopt-existing', diagnosis['next_step'])
        self.assertIsNone(diagnosis['repair_plan'])
        self.assertEqual(diagnosis['requires_consent'], 'adopt_existing')
        self.assertNotIn('fixture-secret', json.dumps(diagnosis))
        with self.assertRaisesRegex(ValueError, 'adopt-existing'):
            self.plan()
        preview = self.plan(adopt_existing=True)
        self.assertEqual(preview['operations'], ['remove', 'add-json'])
        result = integration.apply(self.root, preview)
        self.assertEqual(result['health'], 'connected')
        self.assertIn('fixture-secret', (Path(result['backup']) / 'mcp-get.txt').read_text())
        self.assertEqual((Path(result['backup']) / 'mcp-get.txt').stat().st_mode & 0o777, 0o600)
        self.assertIn('adopted', self.manifest())
        self.assertTrue(self.verify()['ok'])
        self.assertFalse(self.plan()['changed'])

    def test_user_modified_entry_is_never_overwritten_nor_removed(self):
        self.install()
        entry = dict(self.entries()['reprise-harness'])
        entry['args'] = entry['args'] + ['--tools', 'reprise_backends']
        self.put(entry)
        self.assertIn('modified', self.verify()['findings'])
        with self.assertRaisesRegex(ValueError, 'adopt-existing'):
            self.plan()
        with self.assertRaisesRegex(ValueError, 'préservée'):
            self.plan(action='remove')
        self.assertEqual(self.entries()['reprise-harness'], entry)

    def test_remove_managed_entry_via_cli(self):
        self.install()
        preview = self.plan(action='remove')
        self.assertEqual(preview['operations'], ['remove'])
        integration.apply(self.root, preview)
        self.assertNotIn('reprise-harness', self.entries())
        self.assertEqual(self.manifest()['status'], 'removed')
        self.assertIn(['mcp', 'remove', 'reprise-harness', '-s', 'local'], self.calls())

    def test_stale_or_tampered_plan_refused(self):
        preview = self.plan()
        tampered = dict(preview, project_root='/tmp')
        with self.assertRaisesRegex(ValueError, 'Plan modifié'):
            integration.apply(self.root, tampered)
        self.put({'type': 'stdio', 'command': str(self.program), 'args': []})
        with self.assertRaisesRegex(ValueError, 'adopt-existing'):
            integration.apply(self.root, preview)
        adopt = self.plan(adopt_existing=True)
        self.put({'type': 'stdio', 'command': str(self.program), 'args': ['changed']})
        with self.assertRaisesRegex(ValueError, 'refaire le plan'):
            integration.apply(self.root, adopt)
        self.assertEqual(self.entries()['reprise-harness']['args'], ['changed'])
        self.assertEqual([c for c in self.calls() if c[1] != 'get'], [])

    def test_entry_in_other_scope_is_not_shadowed(self):
        self.put({'type': 'stdio', 'command': str(self.program), 'args': []}, scope='user')
        with self.assertRaisesRegex(ValueError, 'autre scope'):
            self.plan(adopt_existing=True)

    def test_failed_replacement_keeps_applying_manifest_then_retry_succeeds(self):
        self.install()
        previous = self.entries()['reprise-harness']
        other = self.base / 'other-root'
        other.mkdir()
        preview = self.plan(project_root=str(other))
        self.assertEqual(preview['operations'], ['remove', 'add-json'])
        with patch.dict(os.environ, {'FAKE_CLAUDE_FAIL_ADD': '1'}):
            with self.assertRaises(ValueError):
                integration.apply(self.root, preview)
        # The restore add-json fails too under this outage: entry absent, applying manifest kept.
        self.assertNotIn('reprise-harness', self.entries())
        self.assertEqual(self.manifest()['status'], 'applying')
        self.assertIn('absent', self.verify()['findings'])
        integration.apply(self.root, self.plan(project_root=str(other)))
        self.assertNotEqual(self.entries()['reprise-harness'], previous)
        self.assertEqual(self.manifest()['status'], 'installed')

    def test_failed_add_restores_previous_entry_when_restore_succeeds(self):
        self.install()
        previous = self.entries()['reprise-harness']
        old_manifest = (self.managed / 'managed.json').read_text()
        other = self.base / 'other-root'
        other.mkdir()
        preview = self.plan(project_root=str(other))
        real = integration._cli
        state = {'adds': 0}
        def flaky(program, home, workspace, *args):
            if args[0] == 'add-json':
                state['adds'] += 1
                if state['adds'] == 1:
                    return subprocess.CompletedProcess(args, 1, '', 'boom')
            return real(program, home, workspace, *args)
        with patch.object(integration, '_cli', side_effect=flaky):
            with self.assertRaises(ValueError):
                integration.apply(self.root, preview)
        self.assertEqual(self.entries()['reprise-harness'], previous)
        self.assertEqual((self.managed / 'managed.json').read_text(), old_manifest)

    def test_non_standard_state_refused(self):
        with patch.dict(os.environ, {'REPRISE_STATE': str(self.base / 'elsewhere')}):
            with self.assertRaisesRegex(ValueError, 'non standard'):
                self.plan()

    def test_program_must_be_absolute_existing_executable(self):
        with self.assertRaisesRegex(ValueError, 'absolu'):
            self.plan(program='claude')
        with self.assertRaisesRegex(ValueError, 'introuvable'):
            self.plan(program=str(self.base / 'missing/claude'))
        plain = self.base / 'plain-claude'
        plain.write_text('')
        plain.chmod(0o600)
        with self.assertRaisesRegex(ValueError, 'exécutable'):
            self.plan(program=str(plain))
        with patch.dict(os.environ, {'PATH': str(self.program.parent)}):
            self.assertEqual(integration.plan(self.root, self.home, self.workspace)['program'], str(self.program))
        with patch.dict(os.environ, {'PATH': str(self.base / 'empty')}):
            with self.assertRaisesRegex(ValueError, 'PATH'):
                integration.plan(self.root, self.home, self.workspace)

    def test_freshness_flags_dirty_tree_and_unpublished_head_without_fixing(self):
        repo = self.base / 'repo'
        repo.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        env.update(GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@e', GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@e')
        for command in (['init', '-q'], ['commit', '-q', '--allow-empty', '-m', 'x']):
            subprocess.run(['git', '-C', str(repo), *command], check=True, env=env, capture_output=True)
        (repo / 'dirty').write_text('x')
        observed = integration.freshness(repo)
        self.assertEqual((observed['clean'], observed['on_origin']), (False, False))
        self.assertEqual(len(observed['warnings']), 2)
        self.assertTrue((repo / 'dirty').exists())
        self.assertFalse(integration.freshness(self.workspace)['checked'])

    def test_apply_reports_not_ok_when_get_does_not_confirm_connected(self):
        with patch.dict(os.environ, {'FAKE_CLAUDE_FORCE_FAILED': '1'}):
            result = self.install()
        self.assertEqual((result['health'], result['ok']), ('failed', False))
        self.assertIn('PAS Connected', result['message'])
        self.assertEqual(self.manifest()['status'], 'installed')
        self.assertTrue(self.verify()['ok'])

    def test_entry_spawned_like_claude_code_lists_all_tools_without_state(self):
        # Real release launch: shim python, temporary HOME, no REPRISE_STATE, absent sockets.
        root = self.bundle(self.base / 'Real.app', '#!/bin/sh\nexec %s "$@"\n' % sys.executable)
        integration.apply(root, integration.plan(root, self.home, self.workspace, program=str(self.program)))
        entry = self.entries()['reprise-harness']
        self.assertNotIn('--state', entry['args'])
        env = {k: v for k, v in os.environ.items() if not k.startswith(('PYTHON', 'DYLD_')) and k != 'REPRISE_STATE'}
        env['HOME'] = str(self.home)
        requests = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},
                    {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                    {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {}}]
        response = subprocess.run([entry['command'], *entry['args']], cwd=str(self.workspace), env=env,
                                  input=''.join(json.dumps(r) + '\n' for r in requests),
                                  capture_output=True, text=True, timeout=60)
        messages = [json.loads(line) for line in response.stdout.splitlines() if line.strip()]
        names = {tool['name'] for m in messages if m.get('id') == 2 for tool in m['result']['tools']}
        self.assertTrue(set(integration.REQUIRED_TOOLS) <= names, (names, response.stderr[-2000:]))
        self.probe.stop()
        try:
            probed = integration.probe_tools(Path(self.manifest()['release']), self.workspace, self.home)
        finally:
            self.probe.start()
        self.assertIn('wait_result', probed)

    def test_reprise_cli_dispatches_claude_code_family(self):
        # #332 : copier le point d'entrée CLI dans un dossier isolé sans Reprise.app ni builds/
        # afin que claude_code_integration.main(root, ...) ne dépende pas d'artefacts locaux de SOURCE.
        cli_root = self.base / 'cli-checkout'
        cli_root.mkdir()
        cli = cli_root / 'reprise'
        shutil.copy2(SOURCE / 'reprise', cli)
        env = {**os.environ, 'PYTHONPATH': str(SOURCE)}
        response = subprocess.run([sys.executable, str(cli), 'claude-code-integration-verify',
                                   '--home', str(self.home), '--workspace', str(self.workspace),
                                   '--claude-program', str(self.program)],
                                  capture_output=True, text=True, timeout=60, env=env)
        result = json.loads(response.stdout.strip().splitlines()[-1])
        self.assertEqual(response.returncode, 1)
        self.assertEqual((result['status'], result['ok']), ('verified', False))
        self.assertIn('absent', result['findings'])
        self.assertIsNone(result['repair_plan'])
        self.assertEqual(self.calls(), [['mcp', 'get', 'reprise-harness']])

    def test_reprise_cli_verify_with_bundled_root_builds_repair_plan(self):
        # #332 : quand le CLI tourne depuis un bundle complet (self.root), repair_plan est construit
        # (2 appels observe()), de manière hermétique sans dépendre de SOURCE/Reprise.app ni SOURCE/builds/.
        response = subprocess.run([sys.executable, str(self.root / 'reprise'), 'claude-code-integration-verify',
                                   '--home', str(self.home), '--workspace', str(self.workspace),
                                   '--claude-program', str(self.program)],
                                  capture_output=True, text=True, timeout=60)
        result = json.loads(response.stdout.strip().splitlines()[-1])
        self.assertEqual(response.returncode, 1)
        self.assertEqual((result['status'], result['ok']), ('verified', False))
        self.assertIn('absent', result['findings'])
        self.assertIsNotNone(result['repair_plan'])
        self.assertEqual(self.calls(), [['mcp', 'get', 'reprise-harness'], ['mcp', 'get', 'reprise-harness']])

    def test_cli_refuses_with_sanitized_message(self):
        from io import StringIO
        out = StringIO()
        with patch('sys.stdout', out):
            code = integration.main(self.root, ['claude-code-integration-plan', '--home', str(self.home),
                                                '--workspace', str(self.workspace), '--claude-program', 'claude'])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue())['status'], 'refused')


class BridgeRouteProgramsTests(unittest.TestCase):
    """#376 : le pont Claude Code reçoit --dsh-program / --autoclaw-program."""

    def test_desired_entry_without_programs_has_no_route_options(self):
        entry = integration.desired_entry(Path('/r'), Path('/Users/x'), Path('/p'))
        self.assertNotIn('--dsh-program', entry['args'])
        self.assertNotIn('--autoclaw-program', entry['args'])
        self.assertEqual(entry['args'][entry['args'].index('--caller-backend') + 1], 'claude-code')
        without_caller = integration.desired_entry(Path('/r'), Path('/Users/x'), Path('/p'), caller_backend=None)
        self.assertNotIn('--caller-backend', without_caller['args'])

    def test_desired_entry_passes_route_programs(self):
        entry = integration.desired_entry(Path('/r'), Path('/Users/x'), Path('/p'),
                                          dsh_program='/A/dsh', autoclaw_program='/Applications/AutoClaw2.app')
        args = entry['args']
        self.assertEqual(args[args.index('--dsh-program') + 1], '/A/dsh')
        self.assertEqual(args[args.index('--autoclaw-program') + 1], '/Applications/AutoClaw2.app')

    def test_installed_route_programs_detects_executables(self):
        with tempfile.TemporaryDirectory() as directory:
            dsh = Path(directory) / 'dsh'
            dsh.write_text('#!/bin/sh\n')
            dsh.chmod(0o755)
            with patch.object(integration.harness_integration, 'DSH_PROGRAM', dsh), \
                 patch.object(integration.harness_integration, '_installed_autoclaw',
                              return_value='/Applications/AutoClaw2.app'):
                self.assertEqual(integration.installed_route_programs(),
                                 (str(dsh), '/Applications/AutoClaw2.app'))

    def test_desired_entry_passes_antigravity_app_only_when_given(self):
        # #511 : route antigravity-app exposée au pont quand l'app est installée.
        without = integration.desired_entry(Path('/r'), Path('/Users/x'), Path('/p'))['args']
        self.assertNotIn('--antigravity-app', without)
        args = integration.desired_entry(Path('/r'), Path('/Users/x'), Path('/p'),
                                         antigravity_app='/Applications/Antigravity.app')['args']
        self.assertEqual(args[args.index('--antigravity-app') + 1], '/Applications/Antigravity.app')
        self.assertNotIn('--agy-program', args)  # absent tant qu'aucun agy n'est fourni

    def test_desired_entry_passes_agy_program_only_when_given(self):
        # #561 (décision opérateur 16/12) : route antigravity-cli branchée quand agy est installé.
        without = integration.desired_entry(Path('/r'), Path('/Users/x'), Path('/p'))['args']
        self.assertNotIn('--agy-program', without)
        args = integration.desired_entry(Path('/r'), Path('/Users/x'), Path('/p'),
                                         agy_program='/Users/x/.local/bin/agy')['args']
        self.assertEqual(args[args.index('--agy-program') + 1], '/Users/x/.local/bin/agy')

    def test_installed_agy_program_uses_home_local_bin(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            self.assertIsNone(integration.installed_agy_program(home))
            agy = home / '.local/bin/agy'
            agy.parent.mkdir(parents=True)
            agy.write_text('#!/bin/sh\n')
            agy.chmod(0o755)
            self.assertEqual(integration.installed_agy_program(home), str(agy))

    def test_installed_antigravity_app_detects_bundle(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(integration, 'ANTIGRAVITY_APP', Path(directory)):
                self.assertEqual(integration.installed_antigravity_app(), directory)
            with patch.object(integration, 'ANTIGRAVITY_APP', Path(directory) / 'absent.app'):
                self.assertIsNone(integration.installed_antigravity_app())

    def test_installed_route_programs_ignores_missing(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(integration.harness_integration, 'DSH_PROGRAM', Path(directory) / 'absent'), \
             patch.object(integration.harness_integration, '_installed_autoclaw', return_value=None):
            self.assertEqual(integration.installed_route_programs(), (None, None))


if __name__ == '__main__':
    unittest.main()
