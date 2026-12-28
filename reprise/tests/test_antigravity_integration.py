"""#341 Lot 1 : tests isolés de l’intégration gérée Antigravity ↔ Reprise."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import antigravity_integration as integration
import harness_integration
import package_helpers
import reprise_gh_actors
import state_install

TOOLS = sorted(set(integration.REQUIRED_TOOLS) | {'get_task', 'approval_list'})


class _FakeDaemon(ThreadingHTTPServer):
    allow_reuse_address = True


def _start_fake_daemon(states_payload, expected_csrf='csrf-test-token'):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            pass

        def do_POST(self):
            length = int(self.headers.get('Content-Length') or '0')
            if length:
                self.rfile.read(length)
            if self.headers.get('x-antigravity-csrf-token') != expected_csrf:
                self.send_response(403)
                self.end_headers()
                return
            if self.path == '/exa.language_server_pb.LanguageServerService/GetMcpServerStates':
                body = json.dumps(states_payload).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

    server = _FakeDaemon(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


class AntigravityIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.addCleanup(harness_integration._restore_directory_writes, self.base)
        self.root = self.bundle(self.base / 'Reprise.app', '#!/bin/sh\nexit 99\n')
        self.home = self.base / 'home'
        self.home.mkdir(mode=0o700)
        self.support = self.home / 'Library/Application Support/Reprise'
        self.state = self.support / 'state'
        state_install.initialize(self.state)
        self.support.chmod(0o700)
        self.project = self.base / 'project'
        self.project.mkdir()
        self.workspace = self.base / 'workspace'
        self.workspace.mkdir()
        env = patch.dict(os.environ, {'REPRISE_STATE': str(self.state)})
        env.start()
        self.addCleanup(env.stop)
        gh_default = patch.object(reprise_gh_actors, 'DEFAULT_STATE_DIR', str(self.support))
        gh_default.start()
        self.addCleanup(gh_default.stop)
        probe = patch.object(integration, 'probe_tools', return_value=TOOLS)
        self.probe = probe.start()
        self.addCleanup(probe.stop)
        self.where = integration.paths(self.home)

    @staticmethod
    def bundle(app, python_script):
        root = package_helpers.package(SOURCE, app)
        runtime = root.parent / 'runtime'
        (runtime / 'bin').mkdir(parents=True)
        (runtime / 'bin/python3').write_text(python_script)
        (runtime / 'bin/python3').chmod(0o700)
        (runtime / 'runtime-manifest.json').write_text(json.dumps({'files': harness_integration.tree_files(runtime)}))
        payload = json.loads((root / 'payload-manifest.json').read_text())
        payload['runtime'] = {'fixture': True}
        (root / 'payload-manifest.json').write_text(json.dumps(payload))
        native = root.parent.parent / 'MacOS'
        native.mkdir(exist_ok=True)
        (root.parent / 'native-manifest.json').write_text(json.dumps({'binaries': {}}))
        return root

    def _plan(self, **kwargs):
        defaults = dict(root=self.root, home=self.home, project_root=self.project,
                        scope='global', workspace=None, action='install',
                        adopt_existing=False, gh_access=None)
        defaults.update(kwargs)
        return integration.plan(**defaults)

    def _install(self, **kwargs):
        return integration.apply(self.root, self._plan(**kwargs))

    def test_inspect_on_clean_home_has_no_side_effects(self):
        observed = integration.inspect(self.root, self.home)
        self.assertEqual(observed['status'], 'inspected')
        self.assertFalse(observed['managed_manifest'])
        self.assertFalse(observed['plugin_present'])
        self.assertIsNone(observed['legacy'])
        self.assertFalse(observed['migration_required'])
        self.assertEqual(observed['client_loaded'], 'unknown')
        self.assertFalse((self.home / '.gemini').exists())
        self.assertFalse(self.where['managed'].exists())

    def test_global_plan_apply_verify_and_idempotence(self):
        preview = self._plan()
        self.assertTrue(preview['changed'])
        self.assertEqual(preview['operations'], ['write_plugin'])
        self.assertIsNone(preview['legacy'])
        result = integration.apply(self.root, preview)
        self.assertEqual(result['status'], 'completed')
        self.assertTrue(result['changed'])
        self.assertTrue(result['ok'])

        second = self._plan()
        self.assertFalse(second['changed'])
        self.assertEqual(second['operations'], [])
        noop = integration.apply(self.root, second)
        self.assertEqual(noop, {'status': 'completed', 'changed': False, 'client_loaded': 'unknown'})

        verified = integration.verify(self.root, self.home)
        self.assertTrue(verified['ok'], verified)
        self.assertEqual(verified['findings'], [])
        self.assertEqual(verified['tools'], TOOLS)

        plugin_dir = self.where['plugin_dir']
        self.assertTrue((plugin_dir / 'plugin.json').is_file())
        self.assertTrue((plugin_dir / 'rules/AGENTS.md').is_file())
        self.assertTrue((plugin_dir / 'skills/reprise-delegation/SKILL.md').is_file())
        mcp = json.loads((plugin_dir / 'mcp_config.json').read_text())
        entry = mcp['mcpServers']['reprise-harness']
        self.assertIn('integration-releases', entry['command'])
        self.assertNotIn(str(SOURCE), entry['command'])
        self.assertNotIn(str(SOURCE), ' '.join(entry['args']))
        # #542 : découverte native par agy, sans entrée plugins.json.
        self.assertEqual(plugin_dir, self.home / '.gemini/config/plugins/reprise-harness')
        self.assertFalse((self.home / '.gemini/config/plugins.json').exists())
        self.assertEqual(integration.metadata(self.where['managed'])['format'], 2)
        self.assertEqual(list(self.where['managed'].glob('.staging-*')), [])

    def _legacy_install(self, scope='project'):
        """Ancienne installation #341 (manifeste format 1) : copie gérée + entrée plugins.json."""
        copy = self.where['legacy_plugin_dir']
        copy.mkdir(parents=True, mode=0o700)
        (copy / 'plugin.json').write_text('{"name": "reprise-harness"}\n')
        entry = {'path': str(copy.parent), 'include_only': ['reprise-harness']}
        cfg = (self.workspace / '.agents/plugins.json' if scope == 'project'
               else self.home / '.gemini/config/plugins.json')
        cfg.parent.mkdir(parents=True, exist_ok=True)
        foreign = {'inherits': [{'path': '~/shared/plugins.json'}],
                   'entries': [{'path': '~/custom-plugins', 'exclude': ['beta-.*']}]}
        cfg.write_text(json.dumps(dict(foreign, entries=foreign['entries'] + [entry])))
        manifest = {'format': 1, 'status': 'installed', 'origin': 'reprise-managed', 'scope': scope,
                    'workspace': str(self.workspace) if scope == 'project' else None,
                    'project_root': str(self.project), 'config_path': str(cfg), 'plugin_dir': str(copy),
                    'entry': entry, 'files': integration._plugin_files_state(copy),
                    'release': str(self.base / 'old-release'), 'release_identity': 'old'}
        (self.where['managed'] / 'managed.json').write_text(json.dumps(manifest))
        return cfg, foreign

    def test_project_scope_is_refused_with_migration_hint(self):
        with self.assertRaisesRegex(ValueError, '#542'):
            self._plan(scope='project', workspace=self.workspace)

    def test_migrates_legacy_project_install_and_preserves_foreign_entries(self):
        cfg, foreign = self._legacy_install('project')
        inspected = integration.inspect(self.root, self.home)
        self.assertTrue(inspected['migration_required'])
        self.assertTrue(inspected['legacy']['entry_present'])
        verified = integration.verify(self.root, self.home)
        self.assertFalse(verified['ok'])
        for finding in ('plugin_absent', 'legacy_install', 'legacy_entry', 'legacy_copy'):
            self.assertIn(finding, verified['findings'])
        repair = verified['repair_plan']
        self.assertEqual(repair['operations'], ['write_plugin', 'remove_legacy_entry', 'remove_legacy_copy'])
        self.assertEqual(repair['project_root'], str(self.project))

        result = integration.apply(self.root, repair)
        self.assertTrue(result['ok'])
        self.assertEqual(json.loads(cfg.read_text()), foreign)
        self.assertFalse(self.where['legacy_plugin_dir'].exists())
        self.assertTrue((self.where['plugin_dir'] / 'mcp_config.json').is_file())
        self.assertFalse((self.home / '.gemini/config/plugins.json').exists())
        self.assertTrue((Path(result['backup']) / 'plugins.json').is_file())
        self.assertTrue((Path(result['backup']) / 'legacy/reprise-harness/plugin.json').is_file())
        manifest = integration.metadata(self.where['managed'])
        self.assertEqual(manifest['format'], 2)
        self.assertNotIn('legacy_pending', manifest)
        self.assertTrue(integration.verify(self.root, self.home)['ok'])
        self.assertFalse(self._plan()['changed'])

    def test_migrates_legacy_global_entry(self):
        cfg, foreign = self._legacy_install('global')
        integration.apply(self.root, self._plan())
        self.assertEqual(json.loads(cfg.read_text()), foreign)
        self.assertTrue(integration.verify(self.root, self.home)['ok'])

    def test_modified_legacy_entry_requires_consent(self):
        cfg, _ = self._legacy_install('project')
        doc = json.loads(cfg.read_text())
        doc['entries'][-1]['include_only'] = ['reprise-harness', 'other']
        cfg.write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError, '--adopt-existing'):
            self._plan()
        self.assertEqual(integration.verify(self.root, self.home).get('requires_consent'), 'adopt_existing')
        integration.apply(self.root, self._plan(adopt_existing=True))
        self.assertEqual(len(json.loads(cfg.read_text())['entries']), 1)

    def test_failed_migration_restores_legacy_state(self):
        cfg, _ = self._legacy_install('project')
        before_cfg = cfg.read_bytes()
        before_manifest = (self.where['managed'] / 'managed.json').read_bytes()
        preview = self._plan()
        with patch.object(integration, '_remove_legacy_entry', side_effect=OSError('disque')):
            with self.assertRaises(OSError):
                integration.apply(self.root, preview)
        self.assertEqual(cfg.read_bytes(), before_cfg)
        self.assertEqual((self.where['managed'] / 'managed.json').read_bytes(), before_manifest)
        self.assertFalse(self.where['plugin_dir'].exists())
        self.assertTrue((self.where['legacy_plugin_dir'] / 'plugin.json').is_file())

    def test_remove_also_clears_legacy_install(self):
        cfg, foreign = self._legacy_install('project')
        removal = self._plan(action='remove', project_root=None)
        self.assertEqual(removal['operations'], ['remove_legacy_entry', 'remove_legacy_copy'])
        integration.apply(self.root, removal)
        self.assertEqual(json.loads(cfg.read_text()), foreign)
        self.assertEqual(integration.metadata(self.where['managed'])['status'], 'removed')

    def test_agy_plugin_probe_reads_plugin_list_with_target_home(self):
        agy = self.base / 'agy'
        agy.write_text('#!/bin/sh\n[ "$HOME" = "%s" ] || exit 3\n'
                       'echo "chrome-devtools-plugin (enabled)"\necho "reprise-harness (enabled) · 2 MCP servers"\n'
                       % self.home)
        agy.chmod(0o755)
        self.assertEqual(integration.probe_agy_plugin(self.home, str(agy)), 'listed')
        agy.write_text('#!/bin/sh\necho "reprise-harness (disabled)"\n')
        self.assertEqual(integration.probe_agy_plugin(self.home, str(agy)), 'disabled')
        agy.write_text('#!/bin/sh\necho "gemini-api (enabled)"\n')
        self.assertEqual(integration.probe_agy_plugin(self.home, str(agy)), 'unlisted')
        agy.write_text('#!/bin/sh\nexit 2\n')
        self.assertEqual(integration.probe_agy_plugin(self.home, str(agy)), 'unknown')
        self.assertEqual(integration.probe_agy_plugin(self.home, None), 'unknown')

        self._install()
        with patch.object(integration, 'probe_agy_plugin', return_value='unlisted'):
            verified = integration.verify(self.root, self.home)
        self.assertFalse(verified['ok'])
        self.assertIn('agy_unlisted', verified['findings'])

    def test_refuses_unmanaged_or_modified_without_adopt_existing(self):
        self.where['plugin_dir'].mkdir(parents=True)
        (self.where['plugin_dir'] / 'plugin.json').write_text('{"name":"custom"}\n')
        with self.assertRaisesRegex(ValueError, '--adopt-existing'):
            self._plan()

        verified_unmanaged = integration.verify(self.root, self.home, project_root=self.project)
        self.assertFalse(verified_unmanaged['ok'])
        self.assertIn('unmanaged', verified_unmanaged['findings'])
        self.assertEqual(verified_unmanaged.get('requires_consent'), 'adopt_existing')
        self.assertIsNone(verified_unmanaged['repair_plan'])

        self._install(adopt_existing=True)
        self.assertTrue(integration.verify(self.root, self.home)['ok'])

        (self.where['plugin_dir'] / 'plugin.json').write_text('{"name":"edited"}\n')
        drifted = integration.verify(self.root, self.home)
        self.assertFalse(drifted['ok'])
        self.assertIn('files_modified', drifted['findings'])
        self.assertEqual(drifted.get('requires_consent'), 'adopt_existing')
        with self.assertRaisesRegex(ValueError, 'modifiés'):
            self._plan(action='remove')

    def test_refuses_symlinks_and_tampered_plan(self):
        plugins = self.home / '.gemini/config/plugins'
        plugins.parent.mkdir(parents=True)
        outside = self.base / 'outside'
        outside.mkdir()
        plugins.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, 'symbolique'):
            self._plan()
        plugins.unlink()

        preview = self._plan()
        tampered = dict(preview, project_root=str(self.workspace))
        with self.assertRaisesRegex(ValueError, 'modifié'):
            integration.apply(self.root, tampered)

    def test_verify_provides_repair_plan_when_plugin_lost(self):
        self._install()
        import shutil
        shutil.rmtree(self.where['plugin_dir'])
        drifted = integration.verify(self.root, self.home)
        self.assertFalse(drifted['ok'])
        self.assertIn('plugin_absent', drifted['findings'])
        self.assertIsNotNone(drifted['repair_plan'])
        integration.apply(self.root, drifted['repair_plan'])
        self.assertTrue(integration.verify(self.root, self.home)['ok'])

    def test_gh_lifecycle_and_no_secret_leak(self):
        real_root = self.bundle(self.base / 'GhReal.app', '#!/bin/sh\nexec %s "$@"\n' % shlex.quote(sys.executable))
        read_plan = integration.plan(real_root, self.home, self.project, gh_access='read')
        self.assertEqual(read_plan['gh']['access'], 'read')
        integration.apply(real_root, read_plan)
        mcp = json.loads((self.where['plugin_dir'] / 'mcp_config.json').read_text())
        self.assertIn('reprise-gh', mcp['mcpServers'])
        self.assertNotIn('--allow-write', mcp['mcpServers']['reprise-gh']['args'])

        write_plan = integration.plan(real_root, self.home, self.project, gh_access='write')
        self.assertEqual(write_plan['gh_token']['action'], 'issue')
        self.assertNotIn('rgh_', json.dumps(write_plan))
        integration.apply(real_root, write_plan)
        token_file = self.support / 'gh-tokens/antigravity.token'
        self.assertTrue(token_file.is_file())
        secret = token_file.read_text().strip()
        self.assertTrue(secret.startswith('rgh_'))
        self.assertNotIn(secret, (self.where['managed'] / 'managed.json').read_text())

        verified = integration.verify(real_root, self.home)
        self.assertTrue(verified['ok'], verified)
        self.assertEqual(verified['gh']['gh_access'], 'write')
        self.assertEqual(verified['gh']['probe']['actor'], 'antigravity')

        rem = integration.apply(real_root, integration.plan(real_root, self.home, action='remove'))
        self.assertTrue(rem['changed'])
        self.assertFalse(token_file.exists())

    def test_daemon_probe_reports_loaded_not_loaded_and_unknown(self):
        self._install()
        daemon_dir = self.home / '.gemini/antigravity/daemon'
        daemon_dir.mkdir(parents=True)

        srv_loaded, port_loaded = _start_fake_daemon({'states': [{'name': 'reprise-harness', 'status': 'connected'}]})
        self.addCleanup(srv_loaded.server_close)
        self.addCleanup(srv_loaded.shutdown)
        hub = daemon_dir / ('hub_%d.json' % port_loaded)
        hub.write_text(json.dumps({'pid': os.getpid(), 'httpPort': port_loaded, 'csrfToken': 'csrf-test-token'}))
        self.assertEqual(integration.verify(self.root, self.home)['client_loaded'], 'loaded')

        srv_empty, port_empty = _start_fake_daemon({})
        self.addCleanup(srv_empty.server_close)
        self.addCleanup(srv_empty.shutdown)
        hub.unlink()
        hub2 = daemon_dir / ('hub_%d.json' % port_empty)
        hub2.write_text(json.dumps({'pid': os.getpid(), 'httpPort': port_empty, 'csrfToken': 'csrf-test-token'}))
        self.assertEqual(integration.verify(self.root, self.home)['client_loaded'], 'not_loaded')

        srv_empty.shutdown()
        self.assertEqual(integration.verify(self.root, self.home)['client_loaded'], 'unknown')

    def test_real_staged_bundle_probe_lists_required_tools_and_cli_dispatch(self):
        real_root = self.bundle(self.base / 'Real.app', '#!/bin/sh\nexec %s "$@"\n' % shlex.quote(sys.executable))
        plan_res = integration.plan(real_root, self.home, self.project)
        integration.apply(real_root, plan_res)
        self.probe.stop()
        try:
            probed = integration.probe_tools(Path(integration.metadata(self.where['managed'])['release']),
                                             self.project, self.home)
        finally:
            self.probe.start()
        self.assertTrue(set(integration.REQUIRED_TOOLS) <= set(probed), probed)

        cli = subprocess.run(
            [sys.executable, str(SOURCE / 'reprise'), 'antigravity-integration-inspect', '--home', str(self.home)],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(cli.returncode, 0, cli.stderr)
        inspected = json.loads(cli.stdout.strip().splitlines()[-1])
        self.assertTrue(inspected['managed'])
        self.assertEqual(inspected['scope'], 'global')

        out = StringIO()
        with patch('sys.stdout', out):
            code = integration.main(real_root, ['antigravity-integration-plan', '--home', str(self.home),
                                                '--scope', 'project'])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue())['status'], 'refused')

    def test_dsh_and_autoclaw_programs_in_mcp_config_and_cli_issue_342(self):
        dsh_bin = self.base / 'bin/dsh'
        dsh_bin.parent.mkdir(parents=True)
        dsh_bin.write_text('#!/bin/sh\nexit 0\n')
        dsh_bin.chmod(0o755)

        autoclaw_app = self.base / 'AutoClaw2.app'
        node = autoclaw_app / 'Contents/Resources/app/vendor/node/bin/node'
        zcode = autoclaw_app / 'Contents/Resources/app/vendor/zcode/zcode.cjs'
        for path in (node, zcode):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('')
        node.chmod(0o755)

        # Auto-detection aligned with harness_integration when absent/present
        with patch.object(harness_integration, 'DSH_PROGRAM', self.base / 'absent-dsh'), \
             patch.object(harness_integration, 'AUTOCLAW_APP', self.base / 'absent.app'):
            entry_none = integration.desired_mcp_entry(Path('/r'), self.home, self.project)
            self.assertNotIn('--dsh-program', entry_none['args'])
            self.assertNotIn('--autoclaw-program', entry_none['args'])
            plan_none = self._plan()
            self.assertNotIn('dsh_program', plan_none)
            self.assertNotIn('autoclaw_program', plan_none)

        with patch.object(harness_integration, 'DSH_PROGRAM', dsh_bin), \
             patch.object(harness_integration, 'AUTOCLAW_APP', autoclaw_app):
            res = self._install()
            self.assertTrue(res['changed'])
            mcp = json.loads((self.where['plugin_dir'] / 'mcp_config.json').read_text())
            args = mcp['mcpServers']['reprise-harness']['args']
            self.assertIn('--dsh-program', args)
            self.assertEqual(args[args.index('--dsh-program') + 1], str(dsh_bin))
            self.assertIn('--autoclaw-program', args)
            self.assertEqual(args[args.index('--autoclaw-program') + 1], str(autoclaw_app))
            manifest = integration.metadata(self.where['managed'])
            self.assertEqual(manifest['dsh_program'], str(dsh_bin))
            self.assertEqual(manifest['autoclaw_program'], str(autoclaw_app))
            inspected = integration.inspect(self.root, self.home)
            self.assertEqual(inspected['dsh_program'], str(dsh_bin))
            self.assertEqual(inspected['autoclaw_program'], str(autoclaw_app))
            self.assertTrue(integration.verify(self.root, self.home)['ok'])

        # Explicit CLI flags --dsh-program / --autoclaw-program override auto-detection
        custom_dsh = self.base / 'custom-dsh'
        custom_dsh.write_text('#!/bin/sh\nexit 0\n')
        custom_dsh.chmod(0o755)
        custom_autoclaw = self.base / 'CustomAutoClaw.app'
        custom_autoclaw.mkdir()
        out = StringIO()
        with patch.object(harness_integration, 'DSH_PROGRAM', self.base / 'absent-dsh'), \
             patch.object(harness_integration, 'AUTOCLAW_APP', self.base / 'absent.app'), \
             patch('sys.stdout', out):
            code = integration.main(self.root, [
                'antigravity-integration-plan', '--home', str(self.home),
                '--project-root', str(self.project),
                '--dsh-program', str(custom_dsh),
                '--autoclaw-program', str(custom_autoclaw),
            ])
        self.assertEqual(code, 0, out.getvalue())
        planned = json.loads(out.getvalue())['plan']
        self.assertEqual(planned['dsh_program'], str(custom_dsh))
        self.assertEqual(planned['autoclaw_program'], str(custom_autoclaw))
        integration.apply(self.root, planned)
        mcp = json.loads((self.where['plugin_dir'] / 'mcp_config.json').read_text())
        args = mcp['mcpServers']['reprise-harness']['args']
        self.assertEqual(args[args.index('--dsh-program') + 1], str(custom_dsh))
        self.assertEqual(args[args.index('--autoclaw-program') + 1], str(custom_autoclaw))

        with self.assertRaisesRegex(ValueError, 'dsh'):
            self._plan(dsh_program='relative/dsh')
        with self.assertRaisesRegex(ValueError, 'AutoClaw2'):
            self._plan(autoclaw_program=str(self.base / 'missing.app'))

        custom_claude = self.base / 'custom-claude'
        custom_claude.write_text('#!/bin/sh\nexit 0\n')
        custom_claude.chmod(0o755)
        planned_claude = self._plan(claude_program=str(custom_claude))
        self.assertEqual(planned_claude['claude_program'], str(custom_claude))
        integration.apply(self.root, planned_claude)
        mcp = json.loads((self.where['plugin_dir'] / 'mcp_config.json').read_text())
        args = mcp['mcpServers']['reprise-harness']['args']
        self.assertIn('--claude-program', args)
        self.assertEqual(args[args.index('--claude-program') + 1], str(custom_claude))
        with self.assertRaises(ValueError):
            self._plan(claude_program='relative/claude')

    def test_claude_program_autodetect_and_carry_issue_640(self):
        self.assertIn('claude_program', integration.CARRIED)
        claude_bin = self.base / 'bin/claude'
        claude_bin.parent.mkdir(parents=True, exist_ok=True)
        claude_bin.write_text('#!/bin/sh\nexit 0\n')
        claude_bin.chmod(0o755)
        with patch.object(integration.claude_code_integration, 'resolve_program',
                          side_effect=ValueError('absent')):
            plan_none = self._plan()
            self.assertNotIn('claude_program', plan_none)
        with patch.object(integration.claude_code_integration, 'resolve_program',
                          return_value=str(claude_bin)) as resolve:
            res = self._install()
            self.assertTrue(res['changed'])
            resolve.assert_any_call(None, self.home)
            mcp = json.loads((self.where['plugin_dir'] / 'mcp_config.json').read_text())
            args = mcp['mcpServers']['reprise-harness']['args']
            self.assertIn('--claude-program', args)
            self.assertEqual(args[args.index('--claude-program') + 1], str(claude_bin))
            manifest = integration.metadata(self.where['managed'])
            self.assertEqual(manifest['claude_program'], str(claude_bin))
            inspected = integration.inspect(self.root, self.home)
            self.assertEqual(inspected['claude_program'], str(claude_bin))
            self.assertTrue(integration.verify(self.root, self.home)['ok'])
        self.assertEqual(integration._carried(manifest)['claude_program'], str(claude_bin))

    def test_claude_write_granted_with_the_route_and_refusal_is_kept(self):
        def args():
            mcp = json.loads((self.where['plugin_dir'] / 'mcp_config.json').read_text())
            return mcp['mcpServers']['reprise-harness']['args']
        resolve = patch.object(integration.claude_code_integration, 'resolve_program')
        with resolve as program:
            program.return_value = '/opt/claude'
            self.assertIs(self._plan()['claude_workspace_write'], True)
            self._install()
            granted = args()
            self.assertIn('--claude-code-workspace-write', granted)
            token = granted[granted.index('--claude-worker-token-file') + 1]
            self.assertEqual(token, str(self.support / 'gh-tokens/claude-code-worker.token'))
            inspected = integration.inspect(self.root, self.home)
            self.assertIs(inspected['claude_workspace_write'], True)
            self.assertIs(inspected['claude_worker_token_present'], False)
            self.assertFalse(self._plan()['changed'])

            self.assertTrue(self._install(claude_workspace_write=False)['changed'])
            self.assertNotIn('--claude-code-workspace-write', args())
            self.assertIn('--claude-program', args())
            self.assertFalse(self._plan()['changed'])  # choix conservé par les plans suivants
            self.assertTrue(integration.verify(self.root, self.home)['ok'])
            self.assertIs(self._plan(claude_workspace_write=True)['claude_workspace_write'], True)

            program.side_effect = ValueError('absent')  # route perdue : le refus reste mémorisé
            self._install()
            self.assertNotIn('--claude-program', args())
            with self.assertRaisesRegex(ValueError, 'claude'):
                self._plan(claude_workspace_write=True)
            program.side_effect = None
            self.assertIs(self._plan()['claude_workspace_write'], False)

    def test_claude_write_cli_flags(self):
        for flag, expected in ((None, True), ('--claude-code-workspace-write', True),
                               ('--no-claude-code-workspace-write', False)):
            with self.subTest(flag=flag), patch.object(integration.claude_code_integration, 'resolve_program',
                                                       return_value='/opt/claude'), \
                    patch('sys.stdout', new_callable=StringIO) as out:
                code = integration.main(self.root, ['antigravity-integration-plan', '--home', str(self.home),
                                                    '--project-root', str(self.project), *([flag] if flag else [])])
                self.assertEqual(code, 0, out.getvalue())
                self.assertIs(json.loads(out.getvalue())['plan']['claude_workspace_write'], expected)

    def test_plans_match_allows_only_release_present_false_to_true_issue_580(self):
        from integration_kit import plans_match
        base = {'release_identity': 'id1', 'release_present': False, 'changed': True,
                'fingerprint': 'f1', 'operations': ['write']}
        staged = dict(base, release_present=True, fingerprint='f2')
        self.assertTrue(plans_match(staged, base))
        self.assertFalse(plans_match(base, staged))
        no_ops = dict(base, release_present=True, changed=False, operations=[], fingerprint='f3')
        self.assertFalse(plans_match(no_ops, base))
        base_no_ops = dict(base, operations=[])
        self.assertTrue(plans_match(no_ops, base_no_ops))
        drifted = dict(staged, release_identity='id2')
        self.assertFalse(plans_match(drifted, base))


if __name__ == '__main__':
    unittest.main()
