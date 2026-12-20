"""#295 : composant managed_update 'claude-code' (faux binaire claude, HOME temporaire)."""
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
import managed_update as update
import package_helpers
import harness_integration as integration
import release_build
from test_claude_code_integration import TOOLS, make_fake_claude


class ManagedUpdateClaudeCodeTests(unittest.TestCase):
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
        self.program = make_fake_claude(self.base / 'tools')
        self.store = self.base / 'fake-store.json'
        env = patch.dict(os.environ, {'FAKE_CLAUDE_STORE': str(self.store), 'FAKE_CLAUDE_LOG': str(self.base / 'log')})
        env.start();self.addCleanup(env.stop)
        _real_scheduler_inspect = update.scheduler.inspect
        _fake_launchctl = lambda args: subprocess.CompletedProcess(['launchctl'], 1, '', '')
        for target, kwargs in ((update, {'target': 'app_running', 'return_value': False}),
                               (update.claude_code, {'target': 'probe_tools', 'return_value': TOOLS}),
                               (update.scheduler, {'target': 'launch', 'side_effect': _fake_launchctl}),
                               (update.scheduler, {'target': 'inspect', 'side_effect': lambda root, home=None: _real_scheduler_inspect(root, home, runner=_fake_launchctl)})):
            patcher = patch.object(target, kwargs.pop('target'), **kwargs)
            patcher.start();self.addCleanup(patcher.stop)

    def fixture(self, app, marker):
        helpers = package_helpers.package(SOURCE, app)
        runtime = helpers.parent / 'runtime'
        (runtime / 'bin').mkdir(parents=True)
        python = runtime / 'bin/python3'
        python.write_text('#!/bin/sh\nexit 99\n');python.chmod(0o700)
        (runtime / 'fixture-marker').write_text(marker)  # distinct release identities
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
        self.assertTrue((self.source / 'Contents/Resources/helpers/claude_code_integration.py').is_file())

    def test_claude_code_component_requires_existing_managed_entry(self):
        with self.assertRaisesRegex(ValueError, 'Claude Code gérée'):
            self.plan(components=('claude-code',))

    def test_update_repoints_managed_entry_to_new_release_and_verifies(self):
        old_helpers = self.target / 'Contents/Resources/helpers'
        with update.settings(self.state):
            first = update.claude_code.plan(old_helpers, self.home, self.workspace, program=str(self.program))
            update.claude_code.apply(old_helpers, first)
        key = os.path.realpath(self.workspace)
        before = json.loads(self.store.read_text())[key]['reprise-harness']
        value = self.plan(components=('app', 'claude-code'))
        self.assertEqual(value['nested']['claude-code']['operations'], ['remove', 'add-json'])
        receipt = update.operation(value) / 'receipt.json'
        update.apply(value)
        update.apply(value)  # resume/repeat is idempotent
        after = json.loads(self.store.read_text())[key]['reprise-harness']
        self.assertNotEqual(before['command'], after['command'])
        self.assertIn(value['bundle']['release_identity'], after['command'])
        result = update.verify(receipt)
        self.assertTrue(result['ok'], result)
        self.assertTrue(result['results']['claude-code']['ok'])
        self.assertEqual(update.inspect(self.target, self.home, self.state)['claude_code']['status'], 'installed')
        update.cleanup(receipt)


if __name__ == '__main__':
    unittest.main()
