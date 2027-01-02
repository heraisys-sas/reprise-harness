"""#322 : `reprise setup check`, lecture seule, avec de faux harness en répertoires temporaires.

Aucun harness réel lancé, aucune écriture hors du répertoire temporaire ; chaque
chemin observé est remplacé dans le contexte.
"""
import json
import os
from pathlib import Path
import plistlib
import socket
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
from support_tmp import short_tmp  # noqa: E402
import setup_check

SOURCE = Path(__file__).parents[1]


def tree(root):
    return sorted(str(p.relative_to(root)) for p in Path(root).rglob('*'))


class SetupCheckTests(unittest.TestCase):
    def setUp(self):
        # Chemin court : un socket AF_UNIX est limité à 104 octets sur macOS.
        self.root = Path(tempfile.mkdtemp(prefix='rsc', dir=short_tmp())).resolve()
        self.addCleanup(lambda: subprocess.run(['rm', '-rf', str(self.root)], check=False))
        self.home = self.root / 'h'
        self.home.mkdir()
        self.state = self.home / 'Library/Application Support/Reprise/state'
        self.ctx = {'root': SOURCE, 'home': self.home, 'state': self.state,
                    'dsh_home': self.home / '.dsh', 'dsh_program': str(self.root / 'none/dsh'),
                    'dsh_profile': 'reprise-dsh', 'autoclaw_program': str(self.root / 'none/AutoClaw2.app'),
                    'autoclaw_home': self.home / '.reprise/autoclaw-zcode',
                    'codex_program': None, 'codex_socket': self.root / 'none/codex.sock',
                    'claude_program': None, 'claude_app': self.root / 'none/Claude.app',
                    'quick_socket': self.root / 'q.sock',
                    'chatgpt_profiles': self.root / 'none/profiles',
                    'chatgpt_binary': self.root / 'none/ChatGPT',
                    'metaai_app': self.root / 'none/Meta AI.app', 'metaai_copy': self.root / 'none/ReMetaAI.app',
                    'metaai_plist': self.root / 'none/metaaid.plist', 'metaai_connection': self.root / 'none/metaai.json',
                    'fm_configured': lambda: False,
                    'run_dir': self.home / '.reprise/run', 'legacy': setup_check.runtime_paths.legacy_paths(self.home),
                    'reclaude_app': self.root / 'none/ReClaude.app'}

    def rows(self):
        return {(row['id'], row['role']): row for row in setup_check.check(self.ctx)['items']}

    def executable(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#!/bin/sh\nexit 99\n')  # jamais lancé : le contrôle est un stat
        path.chmod(0o755)
        return str(path)

    def dsh_client(self, patch_text='- id: ui-chat\n', **extra):
        folder = self.home / '.dsh/profiles/desktop'
        (folder / '.reprise').mkdir(parents=True)
        (folder / 'cordis.patch.yml').write_text(patch_text)
        (folder / '.reprise/managed.json').write_text(json.dumps(
            {'format': 1, 'status': 'installed', 'project': str(self.root), 'state': str(self.state), **extra}))

    def test_nothing_installed_is_absent_not_error_and_writes_nothing(self):
        before = tree(self.root)
        result = setup_check.check(self.ctx)
        self.assertEqual(tree(self.root), before)
        self.assertFalse(result['inference_executed'])
        states = {(row['id'], row['role']): row['state'] for row in result['items']}
        self.assertEqual(states.pop(('reprise-state', 'base')), 'todo')
        # #325 : le moteur de politique (ombre) fait partie de Reprise, il est toujours chargeable.
        self.assertEqual(states.pop(('policy-shadow', 'base')), 'ok')
        self.assertEqual(set(states.values()), {'absent'})
        for row in result['items']:
            self.assertEqual(set(row), {'id', 'role', 'state', 'reason', 'next_action'})
            self.assertIn(row['role'], ('route', 'client', 'base'))

    def test_325_policy_shadow_status_line_opens_no_database(self):
        import policy_shadow
        self.state.mkdir(parents=True)
        (self.state / policy_shadow.JOURNAL_NAME).write_text('{}\n')
        before = tree(self.root)
        with patch.dict(os.environ, {policy_shadow.ENV_SWITCH: '1'}), \
                patch('sqlite3.connect', side_effect=AssertionError('aucune base ne doit être ouverte')):
            row = self.rows()[('policy-shadow', 'base')]
        self.assertEqual(row['state'], 'ok')
        self.assertIn('moteur de politique (ombre)', row['reason'].lower())
        self.assertIn('3 octets', row['reason'])
        self.assertEqual(row['next_action'], 'reprise policy shadow-report')
        with patch.dict(os.environ, {policy_shadow.ENV_SWITCH: '0'}):
            self.assertEqual(self.rows()[('policy-shadow', 'base')]['state'], 'absent')
        with patch('policy_engine.load_policy', side_effect=ValueError('policy cassée')):
            row = self.rows()[('policy-shadow', 'base')]
        self.assertEqual(row['state'], 'blocked')
        self.assertEqual(tree(self.root), before)

    def test_323_legacy_locations_are_reported_with_commands(self):
        legacy = self.ctx['legacy']['quick_apply']
        legacy.parent.mkdir(parents=True)
        legacy.write_text('')  # orphelin : connect() refusé
        connection = self.root / 'none/metaai.json'
        connection.parent.mkdir(parents=True, exist_ok=True)
        connection.write_text(json.dumps({'ui_socket': '~/.reprise/metaai-reprise-trigger.sock'}))
        self.dsh_client(desktop_socket=str(legacy))
        items = setup_check.check(self.ctx)['items']
        orphan = [r for r in items if r['id'] == 'legacy-socket']
        self.assertEqual([r['next_action'] for r in orphan], ['rm %s' % legacy])
        meta = [r for r in items if r['id'] == 'metaai-connection']
        self.assertEqual(meta[0]['state'], 'todo')
        client = [r for r in items if r['id'] == 'dsh:desktop'][0]
        self.assertEqual(client['state'], 'todo')
        self.assertIn('harness-integration-plan', client['next_action'])

    def test_324_legacy_memory_connector_is_drift_with_plan(self):
        project = '67e17924-f8a5-4144-a239-71625f618c4d'
        self.dsh_client(memory={'access': 'write', 'project_id': project})
        claude_app = self.root / 'none/Claude.app'
        claude_app.mkdir(parents=True)
        managed = setup_check.claude_integration.paths(self.home)[2] / 'managed.json'
        managed.parent.mkdir(parents=True)
        managed.write_text(json.dumps({'format': 1, 'status': 'installed', 'project': str(self.root),
                                       'memory': {'access': 'read', 'project_id': project}}))
        before = tree(self.root)
        rows = self.rows()
        self.assertEqual(tree(self.root), before)
        dsh, claude = rows[('dsh:desktop', 'client')], rows[('claude-desktop', 'client')]
        for row, command in ((dsh, 'harness-integration-plan'), (claude, 'claude-integration-plan')):
            self.assertEqual(row['state'], 'todo')
            self.assertIn('#324', row['reason'])
            self.assertIn(command, row['next_action'])

    def test_323_open_run_dir_is_blocked_not_fixed(self):
        run = self.ctx['run_dir']
        run.mkdir(parents=True)
        os.chmod(run, 0o755)
        rows = [r for r in setup_check.check(self.ctx)['items'] if r['id'] == 'run-dir']
        self.assertEqual(rows[0]['state'], 'blocked')
        self.assertEqual(os.stat(run).st_mode & 0o777, 0o755)

    def test_dsh_route_steps_profile_then_llm_pi_ai_then_client_plan(self):
        self.ctx['dsh_program'] = self.executable(self.root / 'app/dsh')
        row = self.rows()[('dsh', 'route')]
        self.assertEqual(row['state'], 'blocked')  # #380 : desktop sans llm-pi-ai, rien à copier
        self.assertIn('Fichier absent', row['reason'])
        self.assertIsNone(row['next_action'])
        desktop = self.home / '.dsh/profiles/desktop'
        desktop.mkdir(parents=True)
        block = ('- id: llm-pi-ai\n  config:\n    providers:\n      morph:\n'
                 '        baseURL: https://api.morphllm.com/v1\n        apiKeyEnv: MORPH_API_KEY\n'
                 '        models:\n          - id: morph-dsv41flash-1017\n')
        (desktop / 'cordis.patch.yml').write_text('- id: llm-deepseek\n' + block + '- id: ui-chat\n')
        row = self.rows()[('dsh', 'route')]
        self.assertEqual(row['state'], 'todo')
        self.assertIn('reprise dsh-profile-plan > plan.json && reprise dsh-profile-apply < plan.json',
                      row['next_action'])
        profile = self.home / '.dsh/profiles/reprise-dsh'
        profile.mkdir(parents=True)
        (profile / 'package.json').write_text(json.dumps(
            {'dsh': {'profile': {'bundles': ['@deepseek-ai/dsh-headless']}}}))
        (profile / 'cordis.patch.yml').write_text('- id: agent-default-model\n')
        row = self.rows()[('dsh', 'route')]
        self.assertEqual(row['state'], 'todo')
        self.assertIn('llm-pi-ai', row['reason'])
        self.assertIn('dsh-profile-plan', row['next_action'])
        (profile / 'cordis.patch.yml').write_text(block.replace('morph-dsv41flash-1017', 'other'))
        row = self.rows()[('dsh', 'route')]  # #380 : dérive du bloc, plus une simple présence
        self.assertEqual(row['state'], 'todo')
        self.assertIn('différent', row['reason'])
        self.assertIn('dsh-profile-plan', row['next_action'])
        (profile / 'cordis.patch.yml').write_text('- id: agent-default-model\n' + block)
        rows = self.rows()
        self.assertEqual(rows[('dsh', 'route')]['state'], 'todo')
        self.assertIn('harness-integration-plan', rows[('dsh', 'route')]['next_action'])
        self.assertNotIn(('dsh:reprise-dsh', 'client'), rows)  # profil de route, jamais client
        self.dsh_client(patch_text=(desktop / 'cordis.patch.yml').read_text(), dsh_program=self.ctx['dsh_program'])
        before = tree(self.root)
        rows = self.rows()
        self.assertEqual(tree(self.root), before)
        self.assertEqual(rows[('dsh', 'route')]['state'], 'ok')
        self.assertEqual(rows[('dsh:desktop', 'client')]['state'], 'ok')
        self.assertIn('harness-integration-verify', rows[('dsh:desktop', 'client')]['next_action'])

    def test_dsh_client_without_managed_integration_and_pending_operation(self):
        self.ctx['dsh_program'] = self.executable(self.root / 'app/dsh')
        folder = self.home / '.dsh/profiles/desktop'
        folder.mkdir(parents=True)
        (folder / 'cordis.patch.yml').write_text('- id: ui-chat\n')
        row = self.rows()[('dsh:desktop', 'client')]
        self.assertEqual(row['state'], 'todo')
        self.assertIn('--profile desktop', row['next_action'])
        (folder / '.reprise').mkdir()
        (folder / '.reprise/operation.json').write_text(json.dumps({'status': 'pending', 'plan': {}}))
        self.assertEqual(self.rows()[('dsh:desktop', 'client')]['state'], 'blocked')

    def test_claude_worker_token_presence_only(self):
        self.ctx['claude_program'] = self.executable(self.root / 'bin/claude')
        rows = self.rows()
        self.assertEqual(rows[('claude-code', 'route')]['state'], 'todo')
        self.assertIn('--claude-code-workspace-write', rows[('claude-code-worker', 'route')]['next_action'])
        self.dsh_client(claude_program=self.ctx['claude_program'], claude_workspace_write=True)
        rows = self.rows()
        self.assertEqual(rows[('claude-code', 'route')]['state'], 'ok')
        worker = rows[('claude-code-worker', 'route')]
        token = self.state.parent / 'gh-tokens/claude-code-worker.token'
        self.assertEqual(worker['state'], 'todo')
        self.assertIn('gh actors issue --actor claude-code-worker --harness claude-code-worker --out %s' % token,
                      worker['next_action'])
        token.parent.mkdir(parents=True)
        token.write_text('rgh_secret')
        token.chmod(0)  # illisible : la présence suffit, le contenu n'est jamais lu
        self.addCleanup(token.chmod, 0o600)
        self.assertEqual(self.rows()[('claude-code-worker', 'route')]['state'], 'ok')

    def test_claude_worker_granted_by_antigravity_alone(self):
        self.ctx['claude_program'] = self.executable(self.root / 'bin/claude')
        managed = self.home / 'Library/Application Support/Reprise/antigravity-integration'
        managed.mkdir(parents=True)
        manifest = {'format': 2, 'status': 'installed', 'scope': 'global', 'claude_program': '/opt/claude',
                    'claude_workspace_write': True}
        (managed / 'managed.json').write_text(json.dumps(manifest))
        row = self.rows()[('claude-code-worker', 'route')]
        token = self.home / 'Library/Application Support/Reprise/gh-tokens/claude-code-worker.token'
        self.assertEqual(row['state'], 'todo')
        self.assertIn('--out %s' % token, row['next_action'])
        token.parent.mkdir(parents=True)
        token.write_text('rgh_secret')
        self.assertEqual(self.rows()[('claude-code-worker', 'route')]['state'], 'ok')
        (managed / 'managed.json').write_text(json.dumps(dict(manifest, claude_workspace_write=False)))
        self.assertIn('non accordée', self.rows()[('claude-code-worker', 'route')]['reason'])

    def test_quick_apply_socket_live_versus_orphan(self):
        self.ctx['claude_app'] = self.root / 'Claude.app'
        self.ctx['claude_app'].mkdir()
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(self.ctx['quick_socket']))
        server.listen(1)
        try:
            self.assertEqual(self.rows()[('claude-desktop', 'route')]['state'], 'ok')
        finally:
            server.close()
        self.assertTrue(self.ctx['quick_socket'].exists())  # fichier orphelin conservé
        row = self.rows()[('claude-desktop', 'route')]
        self.assertEqual(row['state'], 'todo')
        self.assertIn('Ouvrir Reprise', row['next_action'])   # #564 : plus de lancement détaché
        self.assertEqual(self.rows()[('claude-desktop', 'client')]['state'], 'todo')

    @staticmethod
    def _build_minimal_asar(chunk_name, content_bytes):
        tree_obj = {
            'files': {
                '.vite': {
                    'files': {
                        'build': {
                            'files': {
                                chunk_name: {'size': len(content_bytes), 'offset': '0'}
                            }
                        }
                    }
                }
            }
        }
        json_bytes = json.dumps(tree_obj, separators=(',', ':')).encode('utf-8')
        padded = json_bytes + b'\0' * ((-len(json_bytes)) % 4)
        inner_size = 4 + len(padded)
        header_size = 4 + inner_size
        prefix = struct.pack('<IIII', 4, header_size, inner_size, len(json_bytes))
        return prefix + padded + content_bytes

    def test_329_base_run_sockets_asar_stale_and_clean_with_dict_or_tuple_entry(self):
        app = self.root / 'ReClaude.app'
        asar = app / 'Contents/Resources/app.asar'
        asar.parent.mkdir(parents=True)
        self.ctx['reclaude_app'] = app
        chunk_name = 'index.chunk-test.js'
        chunk_rel = '.vite/build/' + chunk_name
        anchors = ('function QTi(){}; requestQuickWindowDismissWithPayload '
                   'dispatchOnQuickEntrySubmit stampSubmission activateQuickEntryWindow ')
        orig_chunk_entry = setup_check.desktop_patch._chunk_entry

        with patch.object(setup_check.desktop_patch, 'CHUNK', chunk_rel, create=True):
            stale_payload = (anchors + setup_check.desktop_patch.LEGACY_MARKERS[0]).encode('utf-8')
            asar.write_bytes(self._build_minimal_asar(chunk_name, stale_payload))
            rows = setup_check._base_run_sockets(self.ctx)
            self.assertEqual([r['id'] for r in rows], ['reclaude-patch'])
            self.assertEqual(rows[0]['state'], 'todo')
            with patch.object(setup_check.desktop_patch, '_chunk_entry',
                              side_effect=lambda t: (chunk_rel, orig_chunk_entry(t))):
                rows = setup_check._base_run_sockets(self.ctx)
            self.assertEqual([r['id'] for r in rows], ['reclaude-patch'])
            self.assertEqual(rows[0]['state'], 'todo')

            clean_payload = (anchors + setup_check.desktop_patch.MARKER).encode('utf-8')
            asar.write_bytes(self._build_minimal_asar(chunk_name, clean_payload))
            self.assertEqual(setup_check._base_run_sockets(self.ctx), [])
            with patch.object(setup_check.desktop_patch, '_chunk_entry',
                              side_effect=lambda t: (chunk_rel, orig_chunk_entry(t))):
                self.assertEqual(setup_check._base_run_sockets(self.ctx), [])

    def test_removed_claude_manifests_are_todo_not_ok(self):
        self.ctx['claude_program'] = self.executable(self.root / 'bin/claude')
        self.ctx['claude_app'] = self.root / 'Claude.app'
        self.ctx['claude_app'].mkdir()
        base = self.home / 'Library/Application Support/Reprise'
        for name, key in (('claude-code-integration', 'workspace'), ('claude-integration', 'project')):
            (base / name).mkdir(parents=True)
            (base / name / 'managed.json').write_text(json.dumps({'format': 1, 'status': 'removed', key: str(self.root)}))
        rows = self.rows()
        self.assertEqual(rows[('claude-code', 'client')]['state'], 'todo')
        self.assertEqual(rows[('claude-desktop', 'client')]['state'], 'todo')
        for name in ('claude-code-integration', 'claude-integration'):
            (base / name / 'managed.json').write_text(json.dumps(
                {'format': 1, 'status': 'installed', 'workspace': str(self.root), 'project': str(self.root)}))
        rows = self.rows()
        self.assertEqual(rows[('claude-code', 'client')]['state'], 'ok')
        self.assertEqual(rows[('claude-desktop', 'client')]['state'], 'ok')

    def test_atypical_dsh_manifest_is_blocked_without_hiding_other_rows(self):
        self.ctx['dsh_program'] = self.executable(self.root / 'app/dsh')
        folder = self.home / '.dsh/profiles/desktop'
        (folder / '.reprise').mkdir(parents=True)
        (folder / 'cordis.patch.yml').write_text('- id: ui-chat\n')
        (folder / '.reprise/managed.json').write_text(json.dumps({'format': 2}))
        rows = self.rows()
        self.assertEqual(rows[('dsh:desktop', 'client')]['state'], 'blocked')
        self.assertEqual(rows[('codex', 'client')]['state'], 'absent')

    def test_autoclaw_unpinned_version_is_blocked(self):
        app = self.root / 'AutoClaw2.app'
        for relative in ('Contents/Resources/app/vendor/node/bin/node',):
            self.executable(app / relative)
        zcode = app / 'Contents/Resources/app/vendor/zcode/zcode.cjs'
        zcode.parent.mkdir(parents=True)
        zcode.write_text('// pas le zcode épinglé\n')
        (zcode.parent / 'provider').mkdir()
        (zcode.parent / 'provider/zcode-builtin.json').write_text('{}')
        (app / 'Contents/Info.plist').write_bytes(plistlib.dumps({'CFBundleShortVersionString': '2.5.3'}))
        self.ctx['autoclaw_program'] = str(app)
        row = self.rows()[('autoclaw', 'route')]
        # Décision opérateur 20/12 : version AutoClaw2 non épinglée n'est plus bloquante
        # (la vérification porte sur l'état de connexion zcode, ici absent -> todo).
        self.assertEqual(row['state'], 'todo')
        self.assertIn('Connexion zcode absente', row['reason'])

    def test_542_legacy_antigravity_install_is_blocked_not_configured(self):
        managed = self.home / 'Library/Application Support/Reprise/antigravity-integration'
        managed.mkdir(parents=True)
        manifest = {'format': 1, 'status': 'installed', 'scope': 'project'}
        (managed / 'managed.json').write_text(json.dumps(manifest))
        row = self.rows()[('antigravity', 'client')]
        self.assertEqual(row['state'], 'blocked')
        self.assertIn('#542', row['reason'])
        (managed / 'managed.json').write_text(json.dumps(dict(manifest, format=2, scope='global')))
        self.assertEqual(self.rows()[('antigravity', 'client')]['state'], 'ok')

    def test_failing_probe_becomes_blocked_row(self):
        with patch.object(setup_check.chatgpt_desktop_pipe, 'inspect', side_effect=ValueError('Profil symbolique')):
            rows = setup_check.check(self.ctx)['items']
        self.assertIn({'id': 'chatgpt', 'role': 'route', 'state': 'blocked',
                       'reason': 'Contrôle impossible : Profil symbolique', 'next_action': None}, rows)
        self.assertIn('codex', [row['id'] for row in rows if row['role'] == 'route'])  # les autres sondes continuent

    def test_text_and_json_outputs(self):
        with patch.object(setup_check, 'context', return_value=self.ctx), patch('builtins.print') as shown:
            self.assertEqual(setup_check.main(SOURCE, ['check', '--json']), 0)
            data = json.loads(shown.call_args[0][0])
            self.assertEqual(data['status'], 'checked')
            self.assertEqual(sum(data['summary'].values()), len(data['items']))
            setup_check.main(SOURCE, ['check'])
            text = shown.call_args[0][0]
        self.assertIn('[todo   ] base   reprise-state', text)
        self.assertIn('docs/runbooks/FIRST-DEPLOYMENT.md', text)

    def test_dsh_vm_route_maps_status_readonly(self):
        """#861 : sonde lecture seule ; états disabled/incomplete/ready mappés sans mission ni build."""
        import dsh_vm
        calls = []
        fake = {'status': 'disabled', 'route': {'provider': 'near-ai', 'model': 'deepseek-ai/DeepSeek-V4.1-Flash-1214-abliterated'},
                'billing': 'paid', 'repos': [], 'image': 'i', 'missing': ['Route désactivée.']}
        def recorded(state, config_path, cause=''):
            calls.append((state, config_path))
            return dict(fake)
        with patch.object(dsh_vm, 'status', recorded), \
                patch.object(dsh_vm, 'resolve_paths', lambda route=None, root=None, config_root=None: (self.root / 'state-vm', self.root / 'vm.json')):
            row = self.rows()[('dsh-vm', 'route')]
        self.assertEqual(row['state'], 'absent')
        self.assertIn('near-ai', row['reason'])
        self.assertIn('paid', row['reason'])
        self.assertIn('hors routage automatique', row['reason'])
        self.assertEqual(calls, [(self.root / 'state-vm', self.root / 'vm.json')])  # lecture seule, pas de mission
        fake.update(status='incomplete', missing=['Image absente.'])
        with patch.object(dsh_vm, 'status', recorded), \
                patch.object(dsh_vm, 'resolve_paths', lambda route=None, root=None, config_root=None: (self.root / 'state-vm', self.root / 'vm.json')):
            row = self.rows()[('dsh-vm', 'route')]
        self.assertEqual(row['state'], 'todo')
        self.assertIn('Image absente', row['reason'])
        fake.update(status='ready', missing=[])
        with patch.object(dsh_vm, 'status', recorded), \
                patch.object(dsh_vm, 'resolve_paths', lambda route=None, root=None, config_root=None: (self.root / 'state-vm', self.root / 'vm.json')):
            row = self.rows()[('dsh-vm', 'route')]
        self.assertEqual(row['state'], 'ok')
        self.assertIn('Route micro-VM prête', row['reason'])

    def test_dispatcher_runs_before_state_and_database(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith(('PYTHON', 'DSH_'))}
        env.update(HOME=str(self.home), REPRISE_STATE=str(self.state))
        before = tree(self.root)
        done = subprocess.run([sys.executable, '-B', str(SOURCE / 'reprise'), 'setup', 'check', '--json'],
                              capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)['state'], str(self.state))
        self.assertEqual(tree(self.root), before)
        self.assertIn('setup_check.py', __import__('package_helpers').ASSETS)


if __name__ == '__main__':
    unittest.main()
