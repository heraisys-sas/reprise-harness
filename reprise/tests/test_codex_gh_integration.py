"""#270 lot 4b : entrée Codex gérée reprise-gh (faux app-server, état gh temporaire).

L'état gh (S) est le dossier temporaire substitué à DEFAULT_STATE_DIR ; les
releases sont S/integration-releases. Aucune config réelle, aucun réseau.
"""
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import codex_config_update as update
import gh_integration
import managed_update
import reprise_gh_actors
from test_codex_config_update import Client

SECRET = re.compile(r'rgh_[0-9a-f]{16}_')


class CodexGhTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        os.chmod(self.root, 0o700)
        import harness_integration
        self.addCleanup(harness_integration._restore_directory_writes, self.root)
        self.base = self.root / 'integration-releases'
        self.old = self.base / ('a' * 64)
        self.target = self.base / ('b' * 64)
        for path in (self.old, self.target):
            (path / 'Contents/Resources/helpers').mkdir(parents=True)
            (path / 'Contents/Resources/runtime/bin').mkdir(parents=True)
            binary = path / 'Contents/Resources/runtime/bin/python3.13'
            binary.write_text('#!/bin/sh\nexit 0\n')
            binary.chmod(0o700)
            (binary.parent / 'python3').symlink_to('python3.13')
        self.config = self.root / 'config.toml'
        args = ['-E', '-s', '-B', str(self.old / 'Contents/Resources/helpers/expert_mcp.py'),
                '--project-root', '/tmp/project', '--state', '/tmp/state']
        self.config.write_text('[mcp_servers.reprise-harness]\ncommand = %s\nargs = %s\n'
                               % (json.dumps(str(self.old / 'Contents/Resources/runtime/bin/python3')), json.dumps(args)))
        self.client = Client(self.config)
        for patcher in (patch.object(update, '_release', side_effect=lambda path, base: Path(path)),
                        patch.object(reprise_gh_actors, 'DEFAULT_STATE_DIR', str(self.root))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.operations = self.root / 'maintenance/codex-config'
        self.manifest = self.root / 'codex-integration/managed.json'

    def plan(self, access=None, names=('reprise-gh',), target=None, **kw):
        return update.plan(self.client, self.config, self.base, target or self.target, list(names), gh_access=access, **kw)

    def run_plan(self, access=None, **kw):
        value = self.plan(access, **kw)
        return value, update.apply(self.client, value, self.operations)

    def servers(self):
        return tomllib.loads(self.config.read_text())['mcp_servers']

    def token(self):
        return gh_integration.token_path(self.root, 'codex')

    def assert_no_secret(self, *blobs):
        for folder in (self.operations, self.manifest.parent):
            for path in folder.rglob('*'):
                if path.is_file():
                    blobs += (path.read_text(errors='replace'),)
        for blob in blobs:
            self.assertIsNone(SECRET.search(blob if isinstance(blob, str) else json.dumps(blob)))

    def test_read_install_is_private_idempotent_and_without_token_file(self):
        value, result = self.run_plan('read')
        self.assertIsNone(value['before']['reprise-gh'])
        entry = self.servers()['reprise-gh']
        self.assertEqual(entry, gh_integration.entry(self.target, self.root, {'access': 'read'}, 'codex'))
        self.assertNotIn('--token-file', entry['args'])
        self.assertNotIn('--allow-write', entry['args'])
        self.assertIn('reprise-harness', self.servers())
        self.assertEqual(stat.S_IMODE(self.manifest.stat().st_mode), 0o600)
        manifest = json.loads(self.manifest.read_text())
        self.assertEqual(manifest['entries']['reprise-gh'],
                         {'access': 'read', 'actor': 'codex', 'harness': 'codex', 'token_id': None})
        self.assertEqual(manifest['release_identity'], self.target.name)
        self.assertEqual(managed_update.codex_operation_read(self.root / 'state', value['id'])[1], 'recorded')
        self.assertTrue(update.verify(self.client, value)['ok'])
        again = self.plan()  # option omise = choix conservé
        self.assertFalse(again['changed'])
        self.assertEqual(update.apply(self.client, again, self.operations)['status'], 'unchanged')
        status = update.gh_status(self.servers(), self.base)
        self.assertEqual((status['gh_access'], status['managed'], status['token_id']), ('read', True, None))

    def test_write_issues_after_receipt_and_never_leaks_secret(self):
        value, result = self.run_plan('write')
        self.assertEqual(value['gh_token']['action'], 'issue')
        folder = Path(result['operation'])
        token_id = json.loads((folder / 'gh-token.json').read_text())['token_id']
        self.assertEqual(result['gh_token_id'], token_id)
        self.assertEqual(json.loads(self.manifest.read_text())['entries']['reprise-gh']['token_id'], token_id)
        self.assertEqual(stat.S_IMODE(self.token().stat().st_mode), 0o600)
        entry = self.servers()['reprise-gh']
        self.assertEqual(entry['args'][-3:], ['--token-file', str(self.token()), '--allow-write'])
        verified = update.verify(self.client, value)
        self.assertTrue(verified['ok'], verified)
        self.assertEqual((verified['gh']['auth'], verified['gh']['token_id']), ('ok', token_id))
        self.assertEqual(managed_update.codex_operation_read(self.root / 'state', value['id'])[1], 'recorded')
        again = self.plan()
        self.assertEqual(again['gh_token']['action'], 'reuse')
        self.assertFalse(again['changed'])
        self.assert_no_secret(value, result, again, verified, self.config.read_text())
        self.assertNotIn(self.token().read_text().strip(), json.dumps([value, result, again, verified]))

    def test_release_update_repoints_managed_entry(self):
        self.run_plan('read', target=self.old)
        value, _ = self.run_plan(names=('reprise-harness', 'reprise-gh'))
        self.assertIn(str(self.target), self.servers()['reprise-gh']['command'])
        self.assertIn(str(self.target), self.servers()['reprise-harness']['command'])
        self.assertEqual(json.loads(self.manifest.read_text())['release_identity'], self.target.name)

    def test_write_to_read_revokes_before_native_write_then_discards_file(self):
        self.run_plan('write')
        events = []
        original_call, original_revoke = self.client.call, gh_integration.revoke
        def call(method, params):
            if method == 'config/batchWrite':
                events.append('batchWrite')
                self.assertTrue(self.token().exists())  # suppression du fichier après écriture
            return original_call(method, params)
        def revoke(gh_dir, actor):
            events.append('revoke')
            return original_revoke(gh_dir, actor)
        self.client.call = call
        with patch.object(gh_integration, 'revoke', side_effect=revoke):
            value, _ = self.run_plan('read')
        self.assertEqual(value['gh_token']['action'], 'revoke')
        self.assertEqual(events, ['revoke', 'batchWrite'])
        self.assertFalse(self.token().exists())
        self.assertNotIn('--token-file', self.servers()['reprise-gh']['args'])
        self.assertEqual(gh_integration.observe(self.root, 'codex')['active'], [])
        self.assertTrue(update.verify(self.client, value)['ok'])

    def test_off_revokes_and_deletes_table(self):
        self.run_plan('write')
        value, _ = self.run_plan('off')
        self.assertIsNone(value['after']['reprise-gh'])
        self.assertNotIn('reprise-gh', self.servers())
        self.assertFalse(self.token().exists())
        self.assertEqual(json.loads(self.manifest.read_text())['entries']['reprise-gh']['access'], 'off')
        self.assertTrue(update.verify(self.client, value)['ok'])
        self.assertFalse(self.plan()['changed'])

    def test_operator_revoke_falls_back_to_read_without_reissue(self):
        self.run_plan('write')
        gh_integration.revoke(self.root, 'codex')
        value = self.plan()
        self.assertEqual((value['gh']['access'], value['gh']['reason']), ('read', 'token_revoked'))
        self.assertEqual(value['gh_token']['action'], 'revoke')
        with patch.object(gh_integration, 'issue', side_effect=AssertionError('réémission')):
            update.apply(self.client, value, self.operations)

    def test_unmanaged_entry_requires_adoption_and_foreign_is_refused(self):
        existing = gh_integration.entry(self.old, self.root, {'access': 'read'}, 'codex')
        text = self.config.read_text() + '\n[mcp_servers.reprise-gh]\ncommand = %s\nargs = %s\n' % (
            json.dumps(existing['command']), json.dumps(existing['args']))
        self.config.write_text(text)
        with self.assertRaisesRegex(ValueError, 'adopt-existing'):
            self.plan('read')
        value = self.plan('read', adopt_existing=True)
        self.assertTrue(value['gh']['adopted'])
        update.apply(self.client, value, self.operations)
        self.assertIn(str(self.target), self.servers()['reprise-gh']['command'])
        # Acteur différent : entrée étrangère, refusée même avec consentement.
        changed = self.config.read_text().replace('"--actor", "codex"', '"--actor", "other"')
        self.assertNotEqual(changed, self.config.read_text())
        self.config.write_text(changed)
        with self.assertRaisesRegex(ValueError, 'étrangère'):
            self.plan('read', adopt_existing=True)

    def test_gh_options_require_explicit_entry_selection(self):
        with self.assertRaisesRegex(ValueError, 'reprise-gh'):
            self.plan('read', names=('reprise-harness',))
        with self.assertRaisesRegex(ValueError, 'gh-access'):
            self.plan(None)

    def test_manifest_cas_refuses_concurrent_change(self):
        value = self.plan('read')
        self.manifest.parent.mkdir(mode=0o700)
        self.manifest.write_text(json.dumps({'format': 1, 'status': 'installed', 'entries': {}}))
        with self.assertRaisesRegex(ValueError, 'Manifeste Codex modifié'):
            update.apply(self.client, value, self.operations)
        self.assertFalse(any(method == 'config/batchWrite' for method, _ in self.client.calls))

    def test_interrupted_issue_is_indeterminate_and_never_reissued(self):
        value = self.plan('write')
        with patch.object(gh_integration, 'issue', side_effect=OSError('crash')):
            with self.assertRaises(OSError):
                update.apply(self.client, value, self.operations)
        folder = self.operations / value['id']
        self.assertTrue((folder / 'receipt.json').is_file())
        self.assertTrue((folder / 'gh-token-intent.json').is_file())
        self.assertEqual(managed_update.codex_operation_read(self.root / 'state', value['id'])[1], 'indeterminate')
        from contextlib import contextmanager
        @contextmanager
        def client(_home):
            yield self.client
        home = self.root / 'home'
        (home / '.codex').mkdir(parents=True)
        with patch.object(managed_update, 'codex_client', side_effect=client), \
             patch.object(managed_update, 'codex_scope'), \
             patch.object(gh_integration, 'issue', side_effect=AssertionError('réémission')):
            with self.assertRaisesRegex(ValueError, 'réconciliation'):
                managed_update.codex_apply(value, self.root, home, self.root / 'state')
        self.assertFalse(self.token().exists())

    def test_codex_actor_starts_with_expected_catalog(self):
        import harness_integration
        import package_helpers
        import shlex
        app = self.root / 'Reprise.app'
        helpers = package_helpers.package(Path(__file__).resolve().parents[1], app)
        runtime = helpers.parent / 'runtime'
        (runtime / 'bin').mkdir(parents=True)
        python = runtime / 'bin/python3'
        python.write_text('#!/bin/sh\nexec ' + shlex.quote(sys.executable) + ' "$@"\n')
        python.chmod(0o700)
        with patch.dict(os.environ, {'PYTHONDONTWRITEBYTECODE': '1'}):
            read = gh_integration.entry(app, self.root, {'access': 'read'}, 'codex')
            probe = gh_integration.probe(read, {'access': 'read'}, self.root, 'codex')
            self.assertEqual((probe['actor'], probe['harness'], probe['tools']), ('codex', 'codex', ['reprise_gh_read']))
            token_id = gh_integration.issue(self.root, 'codex')
            write = gh_integration.entry(app, self.root, {'access': 'write'}, 'codex')
            probe = gh_integration.probe(write, {'access': 'write'}, self.root, 'codex')
        self.assertEqual((probe['auth'], probe['token_id'], probe['effective_access']), ('ok', token_id, 'write'))
        self.assertEqual(probe['tools'], sorted(gh_integration.WRITE_TOOLS))
        self.assertIsNone(SECRET.search(json.dumps(probe)))

    def test_real_native_server_installs_and_removes_managed_gh_entry(self):
        program = Path('/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex')
        if not program.is_file():
            self.skipTest('Codex CLI absente')
        self.client = update.NativeClient(program, self.root)  # CODEX_HOME temporaire uniquement
        self.addCleanup(self.client.close)
        names = ('reprise-harness', 'reprise-gh')
        value, result = self.run_plan('read', names=names)
        self.assertEqual(result['status'], 'written')
        self.assertTrue(update.verify(self.client, value)['ok'])
        self.assertIn(str(self.target), self.servers()['reprise-harness']['command'])
        self.assertEqual(self.servers()['reprise-gh'], value['after']['reprise-gh'])
        value, result = self.run_plan('off', names=names)
        self.assertEqual(result['status'], 'written')
        self.assertNotIn('reprise-gh', self.servers())
        self.assertIn('reprise-harness', self.servers())
        self.assertTrue(update.verify(self.client, value)['ok'])

    def test_managed_update_carries_managed_gh_entry_forward(self):
        self.run_plan('read', target=self.old)
        captured = {}
        def fake_codex_plan(root, home, state, names, ident=None, **kw):
            captured.update(names=names, **kw)
            return {}
        with patch.object(managed_update, 'bundle', return_value={'release_identity': 'x'}), \
             patch.object(managed_update.integration_kit, 'bundle_info', return_value=(None, None, 'x')), \
             patch.object(managed_update, 'codex_plan', side_effect=fake_codex_plan), \
             patch.object(managed_update, 'logs', return_value=[]):
            managed_update.plan(self.root / 'a.app', self.root / 'b.app', self.root, self.root / 'state',
                                components=('codex',), codex_entries=('reprise-harness',))
        self.assertEqual(captured, {'names': ['reprise-harness', 'reprise-gh']})
        value, _ = self.run_plan(names=('reprise-harness', 'reprise-gh'))
        verified = update.verify(self.client, value)
        self.assertTrue(verified['ok'])
        self.assertEqual(json.loads(self.manifest.read_text())['release_identity'], self.target.name)
        self.assertIn(str(self.target), self.servers()['reprise-gh']['command'])

    def test_inspect_survives_invalid_gh_manifest(self):
        self.manifest.parent.mkdir(mode=0o700)
        self.manifest.write_text('[]')
        status = managed_update.codex_gh_status({}, self.root / 'state')
        self.assertIn('error', status)

    def test_cli_plan_exposes_no_secret(self):
        self.run_plan('write')
        from contextlib import contextmanager
        @contextmanager
        def client(_home):
            yield self.client
        home = self.root / 'home'
        (home / '.codex').mkdir(parents=True)
        (home / '.codex/config.toml').write_text(self.config.read_text())
        output = io.StringIO()
        with patch.object(Path, 'home', return_value=home), \
             patch('app_paths.state_directory', return_value=self.root / 'state'), \
             patch.object(sys, 'stdout', output):
            code = managed_update.codex_cli(self.root, ['codex-integration-inspect'])
        self.assertEqual(code, 0)
        result = json.loads(output.getvalue())
        self.assertEqual((result['gh']['gh_access'], result['gh']['managed']), ('write', True))
        self.assertTrue(result['gh']['token_id'])
        self.assert_no_secret(output.getvalue())


if __name__ == '__main__':
    unittest.main()
