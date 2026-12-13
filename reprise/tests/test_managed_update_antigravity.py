"""#341 Lot 2 : composant managed_update 'antigravity', surface_status et setup_check."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import antigravity_integration as antigravity
import harness_integration as integration
import managed_update as update
import package_helpers
import release_build
import setup_check

TOOLS = sorted(set(antigravity.REQUIRED_TOOLS) | {'get_task', 'approval_list'})


class ManagedUpdateAntigravityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.addCleanup(integration._restore_directory_writes, self.base)
        self.home = self.base / 'home'
        self.home.mkdir()
        self.state = self.home / 'Library/Application Support/Reprise/state'
        self.state.mkdir(parents=True)
        self.source = self.fixture(self.base / 'source/Reprise.app', 'new')
        self.target = self.fixture(self.home / 'Applications/Reprise.app', 'old')
        self.workspace = self.base / 'workspace'
        self.workspace.mkdir()
        _real_scheduler_inspect = update.scheduler.inspect
        _fake_launchctl = lambda args: subprocess.CompletedProcess(['launchctl'], 1, '', '')
        for target, kwargs in ((update, {'target': 'app_running', 'return_value': False}),
                               (update.antigravity, {'target': 'probe_tools', 'return_value': TOOLS}),
                               (update.scheduler, {'target': 'launch', 'side_effect': _fake_launchctl}),
                               (update.scheduler, {'target': 'inspect', 'side_effect': lambda root, home=None: _real_scheduler_inspect(root, home, runner=_fake_launchctl)})):
            patcher = patch.object(target, kwargs.pop('target'), **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def fixture(self, app, marker):
        helpers = package_helpers.package(SOURCE, app)
        runtime = helpers.parent / 'runtime'
        (runtime / 'bin').mkdir(parents=True)
        python = runtime / 'bin/python3'
        python.write_text('#!/bin/sh\nexit 99\n')
        python.chmod(0o700)
        (runtime / 'fixture-marker').write_text(marker)
        (runtime / 'runtime-manifest.json').write_text(json.dumps({'files': integration.tree_files(runtime)}))
        payload = json.loads((helpers / 'payload-manifest.json').read_text())
        payload['runtime'] = {'fixture': True}
        (helpers / 'payload-manifest.json').write_text(json.dumps(payload))
        (app / 'Contents/marker').write_text(marker)
        proof = {'format': 1, 'git_commit': 'fixture', 'bundle': release_build.bundle_files(app)}
        (app / 'Contents/Resources/build-evidence.json').write_text(json.dumps(proof))
        return app

    def plan(self, **kwargs):
        return update.plan(self.source, self.target, self.home, self.state, **kwargs)

    def test_bundled_module_is_packaged(self):
        self.assertTrue((self.source / 'Contents/Resources/helpers/antigravity_integration.py').is_file())
        self.assertTrue((self.source / 'Contents/Resources/helpers/ANTIGRAVITY-INTEGRATION.md').is_file())

    def test_antigravity_component_requires_existing_managed_entry(self):
        with self.assertRaisesRegex(ValueError, 'Antigravity gérée'):
            self.plan(components=('antigravity',))

    def test_update_repoints_managed_entry_to_new_release_and_verifies(self):
        old_helpers = self.target / 'Contents/Resources/helpers'
        with update.settings(self.state):
            first = antigravity.plan(old_helpers, self.home, self.workspace, scope='global')
            antigravity.apply(old_helpers, first)
        managed_before = antigravity.metadata(antigravity.paths(self.home)['managed'])
        value = self.plan(components=('app', 'antigravity'))
        self.assertEqual(value['nested']['antigravity']['scope'], 'global')
        receipt = update.operation(value) / 'receipt.json'
        update.apply(value)
        update.apply(value)  # idempotent resume
        managed_after = antigravity.metadata(antigravity.paths(self.home)['managed'])
        self.assertNotEqual(managed_before['release_identity'], managed_after['release_identity'])
        self.assertEqual(managed_after['release_identity'], value['bundle']['release_identity'])
        result = update.verify(receipt)
        self.assertTrue(result['ok'], result)
        self.assertTrue(result['results']['antigravity']['ok'])
        inspected = update.inspect(self.target, self.home, self.state)
        self.assertEqual(inspected['antigravity']['status'], 'installed')
        self.assertEqual(inspected['antigravity']['scope'], 'global')
        update.cleanup(receipt)

    def test_surface_status_distinguishes_app_agy_and_ai_studio_key_without_secret_leak(self):
        app_dir = self.base / 'Antigravity.app'
        (app_dir / 'Contents').mkdir(parents=True)
        agy_bin = self.home / '.local/bin/agy'
        agy_bin.parent.mkdir(parents=True)
        agy_bin.write_text('#!/bin/sh\nexit 0\n')
        agy_bin.chmod(0o755)
        secret = 'AIzaSy-secret-never-shown'
        status = antigravity.surface_status(self.home, app_path=app_dir, env={'GEMINI_API_KEY': secret})
        self.assertTrue(status['app_present'])
        self.assertTrue(status['agy_present'])
        self.assertTrue(status['ai_studio_key_configured'])
        self.assertEqual(status['ai_studio_billing'], 'free')
        self.assertEqual(status['ai_studio_privacy'], 'non_private')
        self.assertEqual(status['ai_studio_label'], 'Gratuit · Non privé')
        self.assertNotIn(secret, json.dumps(status))

    def test_setup_check_antigravity_transitions_absent_todo_ok(self):
        ctx = setup_check.context(SOURCE, self.state, self.home)
        app_dir = self.base / 'Antigravity.app'
        ctx['antigravity_app'] = app_dir
        ctx['agy_program'] = None

        rows = {(r['id'], r['role']): r for r in setup_check.check(ctx)['items']}
        self.assertEqual(rows[('antigravity', 'client')]['state'], 'absent')

        (app_dir / 'Contents').mkdir(parents=True)
        rows = {(r['id'], r['role']): r for r in setup_check.check(ctx)['items']}
        self.assertEqual(rows[('antigravity', 'client')]['state'], 'todo')

        with update.settings(self.state):
            old_helpers = self.target / 'Contents/Resources/helpers'
            antigravity.apply(old_helpers, antigravity.plan(old_helpers, self.home, self.workspace, scope='global'))
        rows = {(r['id'], r['role']): r for r in setup_check.check(ctx)['items']}
        self.assertEqual(rows[('antigravity', 'client')]['state'], 'ok')


if __name__ == '__main__':
    unittest.main()
