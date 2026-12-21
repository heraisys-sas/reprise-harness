"""#270 lot 4c : entrée Claude Code reprise-gh (faux binaire claude, HOME et état gh temporaires)."""
import json
import os
from pathlib import Path
import re
import shlex
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import claude_code_integration as integration
import gh_integration
import harness_integration
import managed_update
import reprise_gh_actors
import state_install
import test_claude_code_integration as base_tests
from test_claude_code_integration import TOOLS, make_fake_claude

SECRET = re.compile(r'rgh_[0-9a-f]{16}_')


class ClaudeCodeGhTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.addCleanup(harness_integration._restore_directory_writes, self.base)
        # Runtime délégué à l'interpréteur de test : la sonde gh lance vraiment reprise_gh_mcp.
        self.root = base_tests.ClaudeCodeIntegrationTests.bundle(
            self.base / 'Reprise.app', '#!/bin/sh\nexec ' + shlex.quote(sys.executable) + ' "$@"\n')
        self.home = self.base / 'home'
        self.state = self.home / 'Library/Application Support/Reprise/state'
        state_install.initialize(self.state)
        self.gh = self.state.parent
        os.chmod(self.gh, 0o700)
        self.workspace = self.base / 'workspace'
        self.workspace.mkdir()
        self.program = make_fake_claude(self.base / 'tools')
        self.store = self.base / 'fake-store.json'
        self.log = self.base / 'fake-log.jsonl'
        for patcher in (patch.dict(os.environ, {'REPRISE_STATE': str(self.state), 'FAKE_CLAUDE_STORE': str(self.store),
                                                 'FAKE_CLAUDE_LOG': str(self.log), 'PYTHONDONTWRITEBYTECODE': '1'}),
                        patch.object(integration, 'probe_tools', return_value=TOOLS),
                        patch.object(reprise_gh_actors, 'DEFAULT_STATE_DIR', str(self.gh))):
            patcher.start()
            self.addCleanup(patcher.stop)
        _, self.managed = integration.paths(self.home)

    def plan(self, **kwargs):
        kwargs.setdefault('program', str(self.program))
        return integration.plan(self.root, self.home, self.workspace, **kwargs)

    def install(self, **kwargs):
        value = self.plan(**kwargs)
        return value, integration.apply(self.root, value)

    def entries(self):
        store = json.loads(self.store.read_text()) if self.store.exists() else {}
        return store.get(os.path.realpath(self.workspace), {})

    def calls(self):
        return [json.loads(line)['argv'] for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def manifest(self):
        return json.loads((self.managed / 'managed.json').read_text())

    def token(self):
        return gh_integration.token_path(self.gh, 'claude-code')

    def verify(self):
        return integration.verify(self.root, self.home, self.workspace, str(self.program))

    def test_read_entry_through_cli_only_and_idempotent(self):
        value, result = self.install(gh_access='read')
        self.assertEqual(value['gh_operations'], ['add-json'])
        entry = self.entries()['reprise-gh']
        self.assertEqual(entry['args'][entry['args'].index('--actor') + 1], 'claude-code')
        self.assertNotIn('--token-file', entry['args'])
        self.assertIn(['mcp', 'add-json', 'reprise-gh', json.dumps(entry, separators=(',', ':')), '-s', 'local'], self.calls())
        self.assertTrue(all(call[:2] != ['mcp', 'get'] or len(call) == 3 for call in self.calls()))
        self.assertEqual((self.manifest()['gh'], self.manifest()['gh_token_id']), ({'access': 'read'}, None))
        again = self.plan()  # option omise = choix conservé
        self.assertFalse(again['changed'])
        self.assertEqual(again['gh']['access'], 'read')
        verified = self.verify()
        self.assertTrue(verified['ok'], verified)
        self.assertEqual(verified['gh']['probe']['tools'], ['reprise_gh_read'])

    def test_default_is_off_and_no_gh_entry(self):
        _, result = self.install()
        self.assertNotIn('reprise-gh', self.entries())
        self.assertNotIn('gh', self.manifest())
        self.assertEqual(self.calls()[0], ['mcp', 'get', 'reprise-harness'])
        self.assertNotIn(['mcp', 'get', 'reprise-gh'], self.calls())

    def test_write_issues_after_publication_without_secret(self):
        value, result = self.install(gh_access='write')
        self.assertEqual(value['gh_token']['action'], 'issue')
        token_id = self.manifest()['gh_token_id']
        self.assertTrue(token_id)
        self.assertEqual(oct(self.token().stat().st_mode & 0o777), '0o600')
        verified = self.verify()
        self.assertTrue(verified['ok'], verified)
        self.assertEqual((verified['gh']['probe']['auth'], verified['gh']['probe']['token_id']), ('ok', token_id))
        again = self.plan()
        self.assertEqual(again['gh_token']['action'], 'reuse')
        self.assertFalse(again['changed'])
        secret = self.token().read_text().strip()
        blobs = [json.dumps([value, result, again, verified]), self.store.read_text(), self.log.read_text()]
        for path in self.managed.rglob('*'):
            if path.is_file():
                blobs.append(path.read_text(errors='replace'))
        for blob in blobs:
            self.assertIsNone(SECRET.search(blob))
            self.assertNotIn(secret, blob)

    def test_write_to_read_revokes_before_cli_remove(self):
        self.install(gh_access='write')
        start = len(self.calls())
        events = []
        original = gh_integration.revoke
        def revoke(gh_dir, actor):
            events.append(('revoke', len(self.calls())))
            return original(gh_dir, actor)
        with patch.object(gh_integration, 'revoke', side_effect=revoke):
            value, _ = self.install(gh_access='read')
        self.assertEqual(value['gh_operations'], ['remove', 'add-json'])
        position = events[0][1]
        removal = ['mcp', 'remove', 'reprise-gh', '-s', 'local']
        self.assertNotIn(removal, self.calls()[start:position])
        self.assertIn(removal, self.calls()[position:])  # retrait après révocation
        self.assertFalse(self.token().exists())
        self.assertNotIn('--token-file', self.entries()['reprise-gh']['args'])
        self.assertEqual(gh_integration.observe(self.gh, 'claude-code')['active'], [])
        self.assertTrue(self.verify()['ok'])

    def test_operator_revoke_falls_back_to_read(self):
        self.install(gh_access='write')
        gh_integration.revoke(self.gh, 'claude-code')
        value = self.plan()
        self.assertEqual((value['gh']['access'], value['gh']['reason']), ('read', 'token_revoked'))
        with patch.object(gh_integration, 'issue', side_effect=AssertionError('réémission')):
            integration.apply(self.root, value)
        self.assertNotIn('--allow-write', self.entries()['reprise-gh']['args'])

    def test_remove_revokes_and_removes_both_entries(self):
        self.install(gh_access='write')
        value, _ = self.install(action='remove')
        self.assertEqual(value['gh_operations'], ['remove'])
        self.assertEqual(self.entries(), {})
        self.assertFalse(self.token().exists())
        self.assertEqual(self.manifest()['gh'], {'access': 'off'})

    def test_unmanaged_gh_entry_requires_adoption(self):
        store = {os.path.realpath(self.workspace): {'reprise-gh': {'type': 'stdio', 'command': '/bin/echo', 'args': ['x']}}}
        self.store.write_text(json.dumps(store))
        with self.assertRaisesRegex(ValueError, 'adopt-existing'):
            self.plan(gh_access='read')
        value, _ = self.install(gh_access='read', adopt_existing=True)
        self.assertEqual(value['gh_operations'], ['remove', 'add-json'])
        self.assertNotEqual(self.entries()['reprise-gh']['command'], '/bin/echo')


class ManagedUpdateGhPropagationTests(unittest.TestCase):
    def test_gh_access_requires_an_applicable_component(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            with self.assertRaisesRegex(ValueError, 'gh-access'):
                managed_update.plan(base / 'a.app', base / 'b.app', base, base / 'state', components=('app',), gh_access='read')
            with self.assertRaisesRegex(ValueError, 'gh-access'):
                managed_update.plan(base / 'a.app', base / 'b.app', base, base / 'state', components=('codex',),
                                    codex_entries=('reprise-harness',), gh_access='read')

    def test_claude_code_component_receives_gh_access(self):
        captured = {}
        def fake_plan(*args, **kwargs):
            captured.update(kwargs)
            return {'operations': []}
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            with patch.object(managed_update, 'bundle', return_value={'release_identity': 'x'}), \
                 patch.object(managed_update.integration_kit, 'bundle_info', return_value=(None, None, 'x')), \
                 patch.object(managed_update.claude_code, 'metadata', return_value={
                     'status': 'installed', 'workspace': '/w', 'project_root': '/w', 'program': '/p'}), \
                 patch.object(managed_update.claude_code, 'plan', side_effect=fake_plan), \
                 patch.object(managed_update, 'logs', return_value=[]):
                value = managed_update.plan(base / 'a.app', base / 'b.app', base, base / 'state',
                                            components=('claude-code',), gh_access='write')
        self.assertEqual(captured['gh_access'], 'write')
        self.assertEqual(value['gh_access'], 'write')


if __name__ == '__main__':
    unittest.main()
