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
        env = patch.dict(os.environ, {'AGENT_RESUME_STATE': str(self.state)})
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
        self.assertFalse(observed['entry_present'])
        self.assertFalse(observed['plugin_present'])
        self.assertEqual(observed['client_loaded'], 'unknown')
        self.assertFalse((self.home / '.gemini').exists())
        self.assertFalse(self.where['managed'].exists())

    def test_global_plan_apply_verify_and_idempotence(self):
        preview = self._plan()
        self.assertTrue(preview['changed'])
        self.assertEqual(preview['operations'], ['write_plugin', 'write_entry'])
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
        plugins_doc = json.loads(self.where['config'].read_text())
        self.assertEqual(plugins_doc['entries'], [integration._entry_spec(self.where['plugin_root'])])

    def test_project_scope_install_and_remove(self):
        res = self._install(scope='project', workspace=self.workspace, project_root=None)
        self.assertTrue(res['changed'])
        cfg = self.workspace / '.agents/plugins.json'
        self.assertTrue(cfg.is_file())
        verified = integration.verify(self.root, self.home, scope='project', workspace=self.workspace)
        self.assertTrue(verified['ok'], verified)
        self.assertEqual(verified['project_root'], str(self.workspace))

        rem_plan = self._plan(scope='project', workspace=self.workspace, project_root=None, action='remove')
        self.assertEqual(rem_plan['operations'], ['remove_entry', 'remove_plugin'])
        rem_res = integration.apply(self.root, rem_plan)
        self.assertTrue(rem_res['changed'])
        self.assertFalse(self.where['plugin_dir'].exists())
        self.assertEqual(json.loads(cfg.read_text()), {})

    def test_preserves_existing_plugins_json_entries_and_inherits(self):
        cfg = self.where['config']
        cfg.parent.mkdir(parents=True, exist_ok=True)
        existing = {
            'inherits': [{'path': '~/shared/plugins.json'}],
            'entries': [{'path': '~/custom-plugins', 'exclude': ['beta-.*']}],
        }
        cfg.write_text(json.dumps(existing))
        self._install()
        after = json.loads(cfg.read_text())
        self.assertEqual(after['inherits'], existing['inherits'])
        self.assertEqual(after['entries'][0], existing['entries'][0])
        self.assertEqual(after['entries'][1], integration._entry_spec(self.where['plugin_root']))

        rem = integration.apply(self.root, self._plan(action='remove'))
        self.assertTrue(rem['changed'])
        after_remove = json.loads(cfg.read_text())
        self.assertEqual(after_remove, existing)
        self.assertIn('backup', rem)
        self.assertTrue((Path(rem['backup']) / 'plugins.json').is_file())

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
        cfg = self.where['config']
        cfg.parent.mkdir(parents=True, exist_ok=True)
        outside = self.base / 'outside.json'
        outside.write_text('{}')
        cfg.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, 'symbolique'):
            self._plan()
        cfg.unlink()

        preview = self._plan()
        tampered = dict(preview, scope='project')
        with self.assertRaisesRegex(ValueError, 'modifié'):
            integration.apply(self.root, tampered)

    def test_verify_provides_repair_plan_when_entry_or_release_lost(self):
        self._install()
        self.where['config'].unlink()
        drifted = integration.verify(self.root, self.home)
        self.assertFalse(drifted['ok'])
        self.assertIn('entry_absent', drifted['findings'])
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


if __name__ == '__main__':
    unittest.main()
