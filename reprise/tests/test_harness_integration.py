"""Profile integration uses only temporary profiles, state and packaged helpers."""
from contextlib import closing
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import harness_integration as integration
import integration_kit
import package_helpers
import package_runtime
import state_install
from yaml_contract import yaml_hashes


class HarnessIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.addCleanup(integration._restore_directory_writes, self.base)
        self.app = self.base / 'Movable Reprise.app'
        self.root = package_helpers.package(SOURCE, self.app)
        runtime = self.root.parent / 'runtime'
        (runtime / 'bin').mkdir(parents=True)
        (runtime / 'bin/python3').write_text('#!/bin/sh\nexit 99\n')
        (runtime / 'bin/python3').chmod(0o700)
        (runtime / 'runtime-manifest.json').write_text(json.dumps({'files': integration.tree_files(runtime)}))
        payload = json.loads((self.root / 'payload-manifest.json').read_text())
        payload['runtime'] = {'fixture': True}
        (self.root / 'payload-manifest.json').write_text(json.dumps(payload))
        self.state = self.base / 'sharedstate'
        state_install.initialize(self.state)
        with closing(sqlite3.connect(self.state / 'preserve.sqlite')) as db:
            db.execute('CREATE TABLE retained(identity TEXT, result TEXT, attempt TEXT)')
            db.execute('INSERT INTO retained VALUES (?, ?, ?)',
                       ('opaque-fixture-account', 'unclaimed result', 'indeterminate'))
            db.commit()
        env = patch.dict(os.environ, {'REPRISE_STATE': str(self.state)})
        env.start()
        self.addCleanup(env.stop)
        self.home = self.base / 'harness'
        for name in ('desktop', 'other'):
            folder = self.home / 'profiles' / name
            folder.mkdir(parents=True)
            (folder / 'cordis.patch.yml').write_text('[]\n')
        self.folder = self.home / 'profiles/desktop'
        self.config = self.folder / 'cordis.patch.yml'
        self.managed = self.folder / '.reprise'
        self.project = self.base / 'project'
        self.project.mkdir()

    def plan(self, action='install'):
        return integration.plan(self.root, self.home, 'desktop', self.project, action)

    def test_new_delegate_plan_propagates_chatgpt_state_without_claiming_transport(self):
        files, _, manifest = integration.desired(
            self.root, self.home, 'desktop', self.project, 'install')
        self.assertEqual(manifest['chatgpt_state'],
                         str(integration.state_location(self.root, 'chatgpt-state').absolute()))
        self.assertIn('--chatgpt-state', files[self.config])
        self.assertIn('reprise_delegate', files[self.config])
        self.assertNotIn('--chatgpt-socket', files[self.config])

    def test_yaml_integrity_and_identity(self):
        helpers, runtime, before = integration.bundle_info(self.root)
        yaml_file = helpers / 'vendor/yaml/reader.py'
        yaml_file.write_text('altered')
        with self.assertRaisesRegex(ValueError, 'YAML'):
            integration.bundle_info(self.root)
        payload_path = helpers / 'payload-manifest.json'
        payload = json.loads(payload_path.read_text())
        payload['vendor_yaml'] = yaml_hashes(helpers, exact=True)
        payload_path.write_text(json.dumps(payload))
        self.assertNotEqual(before, integration.bundle_info(self.root)[2])
        (helpers / 'vendor/yaml/token.pem').write_text('unexpected')
        with self.assertRaisesRegex(ValueError, 'YAML'):
            integration.bundle_info(self.root)

    def test_legacy_yaml_manifest_refused_without_touching_existing_release(self):
        helpers, runtime, identity = integration.bundle_info(self.root)
        release = self.base / 'releases' / identity
        integration.stage_release(helpers, runtime, release)
        before = integration.tree_files(release)
        payload_path = helpers / 'payload-manifest.json'
        payload = json.loads(payload_path.read_text())
        del payload['vendor_yaml']
        payload_path.write_text(json.dumps(payload))
        with self.assertRaisesRegex(ValueError, 'non authentifié'):
            integration.stage_release(helpers, runtime, release)
        self.assertEqual(before, integration.tree_files(release))
        shutil.rmtree(helpers / 'vendor/yaml')
        integration.bundle_info(self.root)  # legacy payload without YAML remains valid

    def test_published_release_is_readonly_and_reusable(self):
        helpers, runtime, identity = integration.bundle_info(self.root)
        release = self.base / 'releases' / identity
        integration.stage_release(helpers, runtime, release)
        evidence = json.loads((release / 'release.json').read_text())
        self.assertEqual(evidence['format'], 2)
        self.assertEqual(evidence['immutability'], 'posix-readonly-v1')
        self.assertIn('Contents/Resources/runtime', evidence['directories'])
        for entry in [release, *release.rglob('*')]:
            if not entry.is_symlink():
                self.assertFalse(stat.S_IMODE(entry.stat().st_mode) & 0o222, str(entry))
        integration.release_check(release)
        integration.stage_release(helpers, runtime, release)
        python = release / 'Contents/Resources/runtime/bin/python3'
        previous = stat.S_IMODE(python.stat().st_mode)
        python.chmod(previous | stat.S_IWUSR)
        try:
            with self.assertRaisesRegex(ValueError, 'modifiable'):
                integration.release_check(release)
        finally:
            python.chmod(previous)
        integration.release_check(release)

    def test_format2_manifest_without_directories_is_refused(self):
        # Issue #196 : un manifeste format 2 sans clé directories échappait à
        # l'inventaire d'arborescence ; la clé est désormais exigée des deux
        # côtés (release_check et diagnose_release).
        helpers, runtime, identity = integration.bundle_info(self.root)
        release = self.base / 'releases' / identity
        integration.stage_release(helpers, runtime, release)
        integration.release_check(release)
        self.assertTrue(integration.diagnose_release(release)['directory_inventory'])
        evidence_path = release / 'release.json'
        release.chmod(0o700)
        evidence_path.chmod(0o600)
        evidence = json.loads(evidence_path.read_text())
        directories = evidence.pop('directories')
        evidence_path.write_text(json.dumps(evidence))
        with self.assertRaisesRegex(ValueError, 'manquant'):
            integration.release_check(release)
        with self.assertRaisesRegex(ValueError, 'manquant'):
            integration.diagnose_release(release)
        evidence['directories'] = directories
        evidence_path.write_text(json.dumps(evidence))
        evidence_path.chmod(0o444)
        release.chmod(0o555)
        integration.release_check(release)
        diagnosed = integration.diagnose_release(release)
        self.assertEqual(diagnosed['status'], 'clean')
        self.assertTrue(diagnosed['directory_inventory'])
        self.assertEqual(diagnosed['added_directories']['count'], 0)
        self.assertEqual(diagnosed['missing_directories']['count'], 0)

    def test_legacy_release_format_remains_readable_without_chmod(self):
        helpers, runtime, identity = integration.bundle_info(self.root)
        release = self.base / 'releases' / identity
        integration.stage_release(helpers, runtime, release)
        evidence_path = release / 'release.json'
        evidence = json.loads(evidence_path.read_text())
        evidence['format'] = 1
        del evidence['immutability']
        evidence_path.chmod(0o600)
        evidence_path.write_text(json.dumps(evidence))
        python = release / 'Contents/Resources/runtime/bin/python3'
        python.chmod(0o700)
        integration.release_check(release)
        self.assertTrue(stat.S_IMODE(python.stat().st_mode) & stat.S_IWUSR)

    def test_runtime_apfs_clone_success_fallback_and_fail_closed(self):
        import ctypes
        from types import SimpleNamespace

        source = self.base / 'large.bin'
        source.write_bytes(b'copy-on-write-fixture' * 8192)
        tiny = self.base / 'tiny.bin'
        tiny.write_bytes(b'fixture')
        staging = self.base / 'destination'
        staging.mkdir()
        calls = []

        class Clone:
            argtypes = None
            restype = None
            behavior = 'clone'

            def __call__(self, src, dst, flags):
                calls.append((src, dst, flags))
                if self.behavior == 'clone':
                    Path(os.fsdecode(dst)).write_bytes(Path(os.fsdecode(src)).read_bytes())
                    return 0
                if self.behavior == 'partial':
                    Path(os.fsdecode(dst)).write_bytes(b'incomplete')
                ctypes.set_errno(13 if self.behavior == 'denied' else 18)
                return -1

        clone = Clone()
        with patch.object(integration_kit.sys, 'platform', 'darwin'), \
             patch('ctypes.CDLL', return_value=SimpleNamespace(clonefile=clone)):
            copy = integration._runtime_copy_function(self.base, staging)
        small_out = staging / 'small'
        copy(tiny, small_out)
        self.assertEqual(small_out.read_bytes(), tiny.read_bytes())
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][2], 0)
        cloned = staging / 'cloned'
        copy(source, cloned)
        self.assertEqual(cloned.read_bytes(), source.read_bytes())
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1][2], 0)

        clone.behavior = 'unsupported'
        fallback = staging / 'fallback'
        copy(source, fallback)
        self.assertEqual(fallback.read_bytes(), source.read_bytes())
        clone.behavior = 'partial'
        with self.assertRaisesRegex(ValueError, 'incomplet'):
            copy(source, staging / 'partial')
        clone.behavior = 'denied'
        with self.assertRaises(PermissionError):
            copy(source, staging / 'denied')

    def test_staged_root_remains_writable_for_macos_rename(self):
        helpers, runtime, identity = integration.bundle_info(self.root)
        release = self.base / 'releases' / identity
        rename = Path.rename
        visited = []

        def verify_root(path, target):
            if target == release:
                visited.append(True)
                self.assertTrue(stat.S_IMODE(path.stat().st_mode) & stat.S_IWUSR)
                self.assertFalse(stat.S_IMODE((path / 'Contents/Resources/runtime').stat().st_mode) & 0o222)
            return rename(path, target)

        with patch.object(Path, 'rename', verify_root):
            integration.stage_release(helpers, runtime, release)
        self.assertEqual(visited, [True])
        self.assertFalse(stat.S_IMODE(release.stat().st_mode) & 0o222)
        integration.release_check(release)

    def test_failed_final_seal_blocks_release_reuse(self):
        helpers, runtime, identity = integration.bundle_info(self.root)
        release = self.base / 'releases' / identity
        chmod = Path.chmod

        def fail_final(path, mode):
            if path == release:
                raise OSError('synthetic final seal failure')
            return chmod(path, mode)

        with patch.object(Path, 'chmod', fail_final):
            with self.assertRaisesRegex(OSError, 'final seal failure'):
                integration.stage_release(helpers, runtime, release)
        self.assertTrue(release.exists())
        with self.assertRaisesRegex(ValueError, 'modifiable'):
            integration.release_check(release)

    def test_failed_publication_removes_sealed_staging_tree(self):
        helpers, runtime, identity = integration.bundle_info(self.root)
        release = self.base / 'releases' / identity
        original_rename = Path.rename

        def fail_publish(path, target):
            if target == release:
                raise OSError('synthetic failure after sealing')
            return original_rename(path, target)

        with patch.object(Path, 'rename', fail_publish):
            with self.assertRaisesRegex(OSError, 'after sealing'):
                integration.stage_release(helpers, runtime, release)
        self.assertFalse(release.exists())
        self.assertEqual(list(release.parent.glob('.release-*')), [])

    def test_scoped_readonly_release_diagnosis_of_unexpected_pycache(self):
        helpers, runtime, identity = integration.bundle_info(self.root)
        release = self.base / 'releases' / identity
        integration.stage_release(helpers, runtime, release)
        self.assertEqual(integration.diagnose_release(release)['status'], 'clean')

        runtime_target = release / 'Contents/Resources/runtime'
        previous_mode = stat.S_IMODE(runtime_target.stat().st_mode)
        runtime_target.chmod(previous_mode | stat.S_IWUSR)
        cache_directory = runtime_target / '__pycache__'
        cache_directory.mkdir()
        cache_directory.chmod(0o500)
        runtime_target.chmod(previous_mode)
        empty = integration.diagnose_release(release)
        self.assertEqual(empty['status'], 'drift')
        self.assertTrue(empty['directory_inventory'])
        self.assertEqual(empty['new_runtime_cache_dirs']['examples'],
                         ['Contents/Resources/runtime/__pycache__'])
        self.assertEqual(empty['new_runtime_cache']['count'], 0)
        self.assertEqual(empty['writable']['count'], 0)
        with self.assertRaisesRegex(ValueError, 'Arborescence'):
            integration.release_check(release)

        runtime_target.chmod(previous_mode | stat.S_IWUSR)
        cache_directory.chmod(0o700)
        cache = cache_directory / 'unexpected.pyc'
        cache.write_bytes(b'not executable bytecode')
        snapshot = integration.tree_files(release)
        reported = integration.diagnose_release(release)
        self.assertEqual(reported['status'], 'drift')
        self.assertEqual(reported['new_runtime_cache']['count'], 1)
        self.assertEqual(reported['new_runtime_cache_dirs']['count'], 1)
        self.assertEqual(reported['new_runtime_cache']['examples'],
                         ['Contents/Resources/runtime/__pycache__/unexpected.pyc'])
        self.assertGreaterEqual(reported['writable']['count'], 1)
        self.assertEqual(integration.tree_files(release), snapshot)

        with patch.object(integration_kit, 'tree_files', side_effect=FileNotFoundError('vanished')):
            self.assertEqual(integration.diagnose_release(release)['status'], 'unstable')

    def test_scoped_diagnosis_cli_exits_nonzero_on_drift(self):
        helpers, runtime, identity = integration.bundle_info(self.root)
        release = self.base / 'releases' / identity
        integration.stage_release(helpers, runtime, release)
        buffer = io.StringIO()
        command = ['harness-integration-release-diagnose', '--release', str(release)]
        with patch.object(integration.os, 'umask'), redirect_stdout(buffer):
            self.assertEqual(integration.main(self.root, command), 0)
        self.assertEqual(json.loads(buffer.getvalue())['status'], 'clean')

        release.chmod(0o700)  # Synthetic mode drift only.
        buffer = io.StringIO()
        with patch.object(integration.os, 'umask'), redirect_stdout(buffer):
            self.assertEqual(integration.main(self.root, command), 2)
        self.assertEqual(json.loads(buffer.getvalue())['status'], 'drift')

    def test_scoped_diagnosis_public_reprise_entrypoint_is_readonly(self):
        helpers, runtime, identity = integration.bundle_info(self.root)
        release = self.base / 'releases' / identity
        integration.stage_release(helpers, runtime, release)
        before = integration.tree_files(release)
        env = dict(os.environ, HOME=str(self.base), PYTHONDONTWRITEBYTECODE='1')
        env.pop('REPRISE_STATE', None)
        proc = subprocess.run(
            [sys.executable, '-B', str(SOURCE / 'reprise'),
             'harness-integration-release-diagnose', '--release', str(release)],
            env=env, text=True, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)['status'], 'clean')
        self.assertEqual(integration.tree_files(release), before)

    def test_yaml_symlink_is_refused(self):
        yaml_file = self.root / 'vendor/yaml/reader.py'
        yaml_file.unlink()
        yaml_file.symlink_to(self.root / 'vendor/yaml/parser.py')
        with self.assertRaisesRegex(ValueError, 'YAML'):
            integration.bundle_info(self.root)

    def test_yaml_changed_during_stage_is_not_published(self):
        helpers, runtime, identity = integration.bundle_info(self.root)
        release = self.base / 'releases' / identity
        copyfile = shutil.copyfile
        def mutate(source, target, *args, **kwargs):
            if str(source).endswith('vendor/yaml/reader.py'):
                Path(source).write_text('changed while copying')
            return copyfile(source, target, *args, **kwargs)
        with patch.object(integration_kit.shutil, 'copyfile', side_effect=mutate):
            with self.assertRaisesRegex(ValueError, 'YAML'):
                integration.stage_release(helpers, runtime, release)
        self.assertFalse(release.exists())

    def test_coherent_yaml_change_after_validation_cannot_publish_old_identity(self):
        proposed = self.plan('install')
        release = Path(proposed['release'])
        stage_release = integration.stage_release
        def mutate_before_stage(helpers, runtime, target):
            (helpers / 'vendor/yaml/reader.py').write_text('changed')
            manifest = helpers / 'payload-manifest.json'
            payload = json.loads(manifest.read_text())
            payload['vendor_yaml'] = yaml_hashes(helpers, exact=True)
            manifest.write_text(json.dumps(payload))
            return stage_release(helpers, runtime, target)
        with patch.object(integration_kit, 'stage_release', side_effect=mutate_before_stage):
            with self.assertRaisesRegex(ValueError, 'Identité'):
                integration.apply(self.root, proposed)
        self.assertFalse(release.exists())

    def test_new_empty_yaml_manifest_is_refused_but_legacy_without_yaml_is_accepted(self):
        payload_path = self.root / 'payload-manifest.json'
        payload = json.loads(payload_path.read_text())
        shutil.rmtree(self.root / 'vendor/yaml')
        payload['vendor_yaml'] = {}
        payload_path.write_text(json.dumps(payload))
        with self.assertRaisesRegex(ValueError, 'YAML'):
            integration.bundle_info(self.root)
        del payload['vendor_yaml']
        payload_path.write_text(json.dumps(payload))
        integration.bundle_info(self.root)

    def test_real_yaml_import_does_not_write_cache_or_change_identity(self):
        helpers, runtime, before = integration.bundle_info(self.root)
        env = dict(os.environ)
        env.pop('PYTHONDONTWRITEBYTECODE', None)
        env.pop('PYTHONPYCACHEPREFIX', None)
        result = subprocess.run([sys.executable, '-c', 'import harness_integration; harness_integration._yaml_module()'],
                                cwd=helpers, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        cache = helpers / 'vendor/yaml/__pycache__'
        self.assertFalse(cache.exists())
        self.assertEqual(before, integration.bundle_info(self.root)[2])
        release = self.base / 'releases' / before
        integration.stage_release(helpers, runtime, release)
        self.assertFalse((release / 'Contents/Resources/helpers/vendor/yaml/__pycache__').exists())
        integration.bundle_info(self.root)

    def test_forged_timestamp_matching_pyc_is_refused_before_import(self):
        import py_compile
        import importlib.util
        helpers, _, _ = integration.bundle_info(self.root)
        source = helpers / 'vendor/yaml/reader.py'
        original = source.read_bytes()
        stat = source.stat()
        malicious = b'raise RuntimeError("FORGED_PYC_EXECUTED")\n'
        source.write_bytes(malicious + b' ' * (len(original) - len(malicious)))
        os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        cache = Path(importlib.util.cache_from_source(str(source)))
        cache.parent.mkdir()
        py_compile.compile(str(source), cfile=str(cache), doraise=True)
        source.write_bytes(original)
        os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        env = dict(os.environ)
        env.pop('PYTHONDONTWRITEBYTECODE', None)
        result = subprocess.run([sys.executable, '-c', 'import harness_integration; harness_integration._yaml_module()'],
                                cwd=helpers, env=env, capture_output=True, text=True)
        # Decision operateur 20/12 : __pycache__ ne bloque pas et aucun .pyc forge n'est execute.
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('FORGED_PYC_EXECUTED', result.stderr)
        self.assertTrue(integration.bundle_info(self.root)[2])

    def install(self, **options):
        proposed = integration.plan(self.root, self.home, 'desktop', self.project, 'install', **options)
        integration.apply(self.root, proposed)
        return proposed

    def test_run_code_label_plugin_is_added_on_update_and_verified(self):
        with patch.object(integration, 'RUN_CODE_PLUGIN', 'absent.cjs'):
            self.install()
        self.assertNotIn('reprise-run-code-description', self.config.read_text())
        self.install()
        manifest = json.loads((self.managed / 'managed.json').read_text())
        self.assertIs(manifest['run_code_description'], True)
        base, block = integration.split_block(self.config.read_text())
        entry = next(row for row in integration.block_entries(block) if row['id'] == 'reprise-run-code-description')
        self.assertTrue(Path(entry['name']).is_file())
        # Bloc reformaté par DSH : toujours reconnu à la mise à jour suivante.
        entries = json.dumps(integration.block_entries(block), indent=1)
        self.config.write_text(base + integration.START + '\n- insert: ' + entries.replace('\n', ' ')
                               + '\n' + integration.END + '\n')
        self.install()
        self.assertEqual(self.config.read_text().count('"reprise-run-code-description"'), 1)

    def snapshot(self, root=None):
        return integration.tree_files(root or self.base)

    def test_delegation_and_workspace_write_are_always_on_issue_252(self):
        proposed = self.plan()
        self.assertNotIn('delegate', proposed)
        self.assertNotIn('codex_workspace_write', proposed)
        integration.apply(self.root, proposed)
        text = self.config.read_text()
        for switch in integration.RETIRED_SWITCHES:
            self.assertNotIn(switch, text)
        self.assertIn('reprise_delegate', text)
        manifest = json.loads((self.managed / 'managed.json').read_text())
        self.assertLessEqual(set(integration.DELEGATE), set(manifest['tools']))
        self.assertFalse(set(integration.RETIRED_MANIFEST_KEYS) & set(manifest))
        with self.assertRaises(TypeError):
            integration.plan(self.root, self.home, 'desktop', self.project, delegate=True)
        with self.assertRaises(TypeError):
            integration.plan(self.root, self.home, 'desktop', self.project, codex_workspace_write=True)

    def test_installation_before_252_is_rewritten_without_retired_options(self):
        self.install()
        manifest_path = self.managed / 'managed.json'
        text = self.config.read_text()
        old_block = text.replace('"--state"', '"--chatgpt-dispatch", "--state"').replace(
            '"--tools", "', '"--codex-workspace-write", "--tools", "', 1)
        self.assertNotEqual(old_block, text)
        self.config.write_text(old_block)
        manifest = json.loads(manifest_path.read_text())
        _, block = integration.split_block(old_block)
        manifest.update(codex_workspace_write=True, chatgpt_dispatch=True,
                        block_sha256=integration.digest(block.encode()))
        manifest_path.write_text(json.dumps(manifest))
        self.assertEqual(integration.inspect(self.home, 'desktop')['retired_options'],
                         ['chatgpt_dispatch', 'codex_workspace_write'])
        proposed = self.plan()
        self.assertTrue(proposed['changes'])
        integration.apply(self.root, proposed)
        for switch in integration.RETIRED_SWITCHES:
            self.assertNotIn(switch, self.config.read_text())
        self.assertFalse(set(integration.RETIRED_MANIFEST_KEYS) & set(json.loads(manifest_path.read_text())))
        self.assertEqual(integration.inspect(self.home, 'desktop')['retired_options'], [])

    def test_deprecated_bare_names_are_routed_with_warning(self):
        # Issue #160 : les anciens noms nus restent acceptés (avertissement stderr, comportement identique).
        absent = self.base / 'never-initialized-state-alias'
        environment = dict(os.environ, REPRISE_STATE=str(absent), PYTHONDONTWRITEBYTECODE='1')
        command = [sys.executable, str(SOURCE / 'reprise'), 'integration-inspect', '--home', str(self.home)]
        result = subprocess.run(command, capture_output=True, text=True, env=environment)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['profiles'], ['desktop', 'other'])
        self.assertIn('déprécié', result.stderr)
        self.assertIn('#160', result.stderr)
        self.assertIn('harness-integration-inspect', result.stderr)

    def test_cli_has_no_delegate_or_workspace_write_options(self):
        for option in ('--delegate', '--no-delegate', '--codex-workspace-write', '--no-codex-workspace-write'):
            with self.subTest(option=option), redirect_stdout(io.StringIO()), patch('sys.stderr', io.StringIO()):
                with self.assertRaises(SystemExit):
                    integration.main(self.root, [
                        'harness-integration-plan', '--home', str(self.home), '--profile', 'desktop',
                        '--project', str(self.project), '--action', 'install', option])

    def test_public_plan_does_not_expose_personal_configuration(self):
        self.config.write_text('- insert: [{"id":"personal","config":{"token":"fixture-secret"}}]\n')
        proposed = self.plan()
        self.assertNotIn('fixture-secret', json.dumps(proposed))
        self.install()
        self.assertIn('fixture-secret', self.config.read_text())

    def test_commented_empty_array_roundtrips_and_unknown_root_is_refused(self):
        original = '# original\n[] # keep this comment\n'
        self.config.write_text(original)
        self.install()
        integration.apply(self.root, self.plan('remove'))
        self.assertEqual(self.config.read_text(), original)
        self.config.write_text('unexpected: mapping\n')
        with self.assertRaises(ValueError):
            self.plan()
        self.assertEqual(self.config.read_text(), 'unexpected: mapping\n')

    def test_failure_after_publication_before_journal_close_resumes_without_rewrite(self):
        proposed = self.plan()
        original = integration.atomic
        def interrupt(path, text):
            if path.name == 'operation.json' and json.loads(text).get('status') == 'completed':
                raise OSError('fixture final journal failure')
            return original(path, text)
        with patch.object(integration, 'atomic', side_effect=interrupt):
            with self.assertRaises(OSError):
                integration.apply(self.root, proposed)
        before = self.snapshot(self.folder)
        self.assertEqual(integration.inspect(self.home, 'desktop')['pending_plan'], proposed)
        result = integration.apply(self.root, proposed)
        self.assertEqual(result['status'], 'completed')
        after = self.snapshot(self.folder)
        before.pop('.reprise/operation.json')
        after.pop('.reprise/operation.json')
        self.assertEqual(before, after)

    def test_inspection_and_plan_are_read_only(self):
        before = self.snapshot()
        self.assertEqual(integration.inspect(self.home)['profiles'], ['desktop', 'other'])
        proposed = self.plan()
        self.assertTrue(proposed['changes'])
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.managed.exists())

    def test_install_idempotent_and_preserves_unmanaged_configuration(self):
        custom = '# personal settings\n- remove: personal-plugin\n'
        self.config.write_text(custom)
        self.install()
        before = self.snapshot()
        result = integration.apply(self.root, self.plan())
        self.assertFalse(result['changed'])
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(self.config.read_text().startswith(custom))
        self.assertEqual(self.config.read_text().count(integration.START), 1)
        backups = list((self.managed / 'backups').glob('*/cordis.patch.yml'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), custom)

    def test_remove_selective_and_keeps_state_release_and_unmanaged_files(self):
        global_skill = self.home / 'skills/personal/SKILL.md'
        global_skill.parent.mkdir(parents=True)
        global_skill.write_text('global personal skill')
        other_before = self.snapshot(self.home / 'profiles/other')
        state_before = self.snapshot(self.state)
        proposed = self.install()
        release = Path(proposed['release'])
        release_before = self.snapshot(release)
        extra = self.managed / 'skills/reprise-delegation/personal.txt'
        extra.write_text('keep personal addition')
        self.config.write_text('# personal addition\n' + self.config.read_text())
        integration.apply(self.root, self.plan('remove'))
        self.assertNotIn(integration.START, self.config.read_text())
        self.assertIn('# personal addition', self.config.read_text())
        self.assertEqual(extra.read_text(), 'keep personal addition')
        self.assertEqual(global_skill.read_text(), 'global personal skill')
        self.assertEqual(self.snapshot(self.home / 'profiles/other'), other_before)
        self.assertEqual(self.snapshot(self.state), state_before)
        self.assertEqual(self.snapshot(release), release_before)
        self.assertFalse(integration.apply(self.root, self.plan('remove'))['changed'])

    def test_personalized_skill_refuses_update_and_remove(self):
        self.install()
        skill = self.managed / 'skills/reprise-delegation/SKILL.md'
        skill.write_text(skill.read_text() + '\npersonal change\n')
        before = self.snapshot()
        for action in ('install', 'remove'):
            with self.assertRaisesRegex(ValueError, 'personnalisé'):
                self.plan(action)
        self.assertEqual(self.snapshot(), before)

    def test_personalized_block_refuses_update(self):
        self.install()
        self.config.write_text(self.config.read_text().replace('630000', '630001'))
        with self.assertRaisesRegex(ValueError, 'personnalisé'):
            self.plan()

    def reformatted_config(self, transform=lambda payload: payload):
        text = self.config.read_text()
        match = re.search(r'^- insert: (.+)$', text, re.M)
        if match is None:
            match = re.search(r'^- insert:\n    (.+)$', text, re.M)
        payload = transform(match.group(1))
        base = text[:text.index(integration.START)]
        return base + integration.START + '\n- insert:\n    ' + payload + '\n' + integration.END + '\n'

    def test_equivalent_reformatted_block_is_reconciled(self):
        self.install()
        reformatted = self.reformatted_config()
        old_block = reformatted[reformatted.index(integration.START):]
        self.assertNotEqual(reformatted, self.config.read_text())
        outside = '# personal settings\n' + reformatted
        self.config.write_text(outside)
        proposed = self.plan()
        self.assertEqual(proposed['block_reconciled'],
                         {'from_sha256': integration.digest(old_block.encode()),
                          'to_sha256': proposed['block_reconciled']['to_sha256']})
        self.assertNotEqual(proposed['block_reconciled']['from_sha256'],
                            proposed['block_reconciled']['to_sha256'])
        integration.apply(self.root, proposed)
        manifest = json.loads((self.managed / 'managed.json').read_text())
        self.assertEqual(manifest['reconciled_from_sha256'], proposed['block_reconciled']['from_sha256'])
        self.assertEqual(self.plan()['changes'], [])
        self.assertTrue(self.config.read_text().startswith('# personal settings\n'))
        self.assertNotIn('- insert:\n', self.config.read_text())

    def test_reformatted_managed_block_allows_update(self):
        self.install(output_resume=True, output_resume_project=str(self.project))
        self.config.write_text(self.reformatted_config())
        proposed = integration.plan(self.root, self.home, 'desktop', self.project)
        self.assertTrue(proposed['block_reconciled'])
        integration.apply(self.root, proposed)
        self.assertNotIn('reprise-output-resume', self.config.read_text())

    def legacy_block(self, transform=lambda entries: entries):
        text = self.config.read_text()
        match = re.search(r'^- insert: (\[.*\])$', text, re.M)
        entries = transform(json.loads(match.group(1)))
        base = text[:text.index(integration.START)]
        return base + integration.START + '\n- insert: ' + json.dumps(entries, ensure_ascii=False) + '\n' + integration.END + '\n'

    def with_legacy_args(self, entries, extra=('--codex-workspace-write', '--chatgpt-dispatch')):
        return [{**entry, 'config': {**entry['config'],
                 'args': entry['config']['args'] + list(extra)}}
                if entry.get('id') == 'reprise-codex-expert' else entry for entry in entries]

    def test_retired_switches_are_migrated_explicitly(self):
        self.install()
        self.config.write_text(self.legacy_block(lambda entries: self.with_legacy_args(entries)))
        proposed = self.plan()
        self.assertTrue(proposed['legacy_migration'])
        self.assertEqual(proposed['removed_legacy_params'], ['--codex-workspace-write', '--chatgpt-dispatch'])
        self.assertTrue(proposed['block_reconciled'])
        integration.apply(self.root, proposed)
        text = self.config.read_text()
        self.assertNotIn('--codex-workspace-write', text)
        self.assertNotIn('--chatgpt-dispatch', text)
        self.assertNotIn('- insert:\n', text)
        manifest = json.loads((self.managed / 'managed.json').read_text())
        self.assertEqual(manifest['legacy_removed_params'], proposed['removed_legacy_params'])
        self.assertEqual(self.plan()['changes'], [])
        probe = self.bridge_probe()
        with patch.object(integration.subprocess, 'run', return_value=probe):
            self.assertEqual(integration.verify(self.home, 'desktop', self.root)['status'], 'verified')

    def test_legacy_migration_refused_with_additional_divergence(self):
        self.install()
        def transform(entries):
            entries = self.with_legacy_args(entries)
            for entry in entries:
                if entry.get('id') == 'reprise-codex-expert':
                    entry['config']['toolCallTimeoutMs'] = 630001
            return entries
        self.config.write_text(self.legacy_block(transform))
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'personnalisé'):
            self.plan()
        self.assertEqual(self.snapshot(), before)

    def test_legacy_migration_backup_is_private(self):
        self.install()
        self.config.write_text(self.legacy_block(lambda entries: self.with_legacy_args(entries)))
        result = integration.apply(self.root, self.plan())
        backup = Path(result['backup']) / 'cordis.patch.yml'
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertIn('--chatgpt-dispatch', backup.read_text())

    def test_real_block_change_is_refused_not_reconciled(self):
        self.install()
        self.config.write_text(self.reformatted_config(lambda payload: payload.replace('630000', '630001')))
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'personnalisé'):
            self.plan()
        self.assertEqual(self.snapshot(), before)

    def test_unreadable_block_is_refused_not_adopted(self):
        self.install()
        self.config.write_text(self.reformatted_config(lambda payload: payload[:len(payload) // 2]))
        before = self.snapshot()
        for action in ('install', 'remove'):
            with self.assertRaisesRegex(ValueError, 'personnalisé'):
                self.plan(action)
        self.assertEqual(self.snapshot(), before)

    def test_verify_accepts_equivalent_reformatted_block_and_refuses_real_change(self):
        probe = self.bridge_probe()
        self.config.write_text(self.reformatted_config())
        with patch.object(integration.subprocess, 'run', return_value=probe):
            result = integration.verify(self.home, 'desktop', self.root)
        self.assertEqual(result['status'], 'verified')
        self.assertIn('block_reconciled', result)
        self.config.write_text(self.reformatted_config(lambda payload: payload.replace('630000', '630001')))
        with patch.object(integration.subprocess, 'run', return_value=probe):
            with self.assertRaisesRegex(ValueError, 'absente ou modifiée'):
                integration.verify(self.home, 'desktop', self.root)

    def test_unmanaged_existing_integration_conflicts(self):
        self.config.write_text('- insert: [{"id":"reprise-codex-expert"}]\n')
        with self.assertRaisesRegex(ValueError, 'non gérée'):
            self.plan()

    def test_changed_entry_after_preview_refused(self):
        proposed = self.plan()
        self.config.write_text('# changed after preview\n[]\n')
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'modifiées'):
            integration.apply(self.root, proposed)
        self.assertEqual(self.config.read_text(), '# changed after preview\n[]\n')
        self.assertFalse((self.managed / 'operation.json').exists())
        after = self.snapshot()
        after.pop('harness/profiles/desktop/.reprise/lock', None)
        self.assertEqual(after, before)

    def test_missing_managed_file_can_be_repaired(self):
        self.install()
        skill = self.managed / 'skills/reprise-delegation/SKILL.md'
        expected = skill.read_bytes()
        skill.unlink()
        proposed = self.plan()
        self.assertEqual([c['path'] for c in proposed['changes']], [str(skill)])
        integration.apply(self.root, proposed)
        self.assertEqual(skill.read_bytes(), expected)

    def interrupt_install(self):
        proposed = self.plan()
        real_atomic = integration.atomic
        def interrupted(path, text):
            if Path(path).name == 'SKILL.md':
                raise OSError('fixture write interruption')
            return real_atomic(path, text)
        with patch.object(integration, 'atomic', side_effect=interrupted):
            with self.assertRaisesRegex(OSError, 'fixture write interruption'):
                integration.apply(self.root, proposed)
        return proposed

    def test_pending_operation_recovers_without_duplicate_block(self):
        self.config.write_text('# preserve me\n[]\n')
        proposed = self.interrupt_install()
        inspected = integration.inspect(self.home, 'desktop')
        self.assertEqual(inspected['pending_plan'], proposed)
        with self.assertRaisesRegex(ValueError, 'partielle'):
            self.plan()
        integration.apply(self.root, inspected['pending_plan'])
        self.assertIn('# preserve me', self.config.read_text())
        self.assertEqual(self.config.read_text().count(integration.START), 1)
        self.assertEqual(json.loads((self.managed / 'operation.json').read_text())['status'], 'completed')
        self.assertFalse(self.plan()['changes'])

    def test_partial_concurrent_edit_blocks_recovery_before_new_writes(self):
        proposed = self.interrupt_install()
        self.config.write_text(self.config.read_text() + '# concurrent edit\n')
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'Conflit après'):
            integration.apply(self.root, proposed)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.managed / 'skills/reprise-delegation/SKILL.md').exists())

    def test_symlink_managed_parent_refused(self):
        self.managed.mkdir()
        outside = self.base / 'outside'
        outside.mkdir()
        (self.managed / 'skills').symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'symbolique'):
            self.plan()
        self.assertEqual(list(outside.iterdir()), [])

    def test_coordinator_role_is_explicit_persisted_and_does_not_enable_tools(self):
        proposed = integration.plan(self.root, self.home, 'desktop', self.project, agent_role='coordinator')
        self.assertEqual(proposed['agent_role'], 'coordinator')
        integration.apply(self.root, proposed)
        saved = json.loads((self.managed / 'managed.json').read_text())
        self.assertEqual(saved['agent_role'], 'coordinator')
        self.assertEqual(saved['tools'], list(integration.OBSERVE + integration.DELEGATE + integration.VERIFY + integration.HANDOFF + integration.MEMORY))
        skill = (self.managed / 'skills/reprise-delegation/SKILL.md').read_text()
        self.assertIn('Active operator-selected role: coordinator', skill)
        self.assertEqual(integration.plan(self.root, self.home, 'desktop', self.project,
                                         agent_role='coordinator')['changes'], [])
        normal = integration.plan(self.root, self.home, 'desktop', self.project)
        integration.apply(self.root, normal)
        self.assertNotIn('Active operator-selected role: coordinator',
                         (self.managed / 'skills/reprise-delegation/SKILL.md').read_text())
        self.assertNotIn('agent_role', json.loads((self.managed / 'managed.json').read_text()))

    def test_output_continuation_is_explicit_scoped_and_removable(self):
        proposed = integration.plan(self.root, self.home, 'desktop', self.project,
                                    output_resume=True)
        self.assertTrue(proposed['output_resume'])
        integration.apply(self.root, proposed)
        saved = json.loads((self.managed / 'managed.json').read_text())
        self.assertTrue(saved['output_resume'])
        block = integration.split_block(self.config.read_text())[1]
        entries = json.loads(block.split('- insert: ', 1)[1].split(integration.END)[0])
        plugin = next(e for e in entries if e['id'] == 'reprise-output-resume')
        self.assertTrue(plugin['config']['enabled'])
        self.assertEqual(plugin['config']['projectRoot'], str(self.project))
        self.assertEqual(plugin['config']['maxConsecutive'], 2)
        self.assertTrue(Path(plugin['name']).is_file())
        self.assertTrue(integration.inspect(self.home, 'desktop')['output_resume'])
        self.assertEqual(integration.plan(self.root, self.home, 'desktop', self.project,
                                         output_resume=True)['changes'], [])
        integration.apply(self.root, self.plan())
        self.assertNotIn('reprise-output-resume', self.config.read_text())
        self.assertFalse(integration.inspect(self.home, 'desktop')['output_resume'])

    def test_output_continuation_project_is_independent_of_bridge(self):
        other = self.base / 'other-project'
        other.mkdir()
        proposed = integration.plan(self.root, self.home, 'desktop', self.project,
                                    output_resume=True, output_resume_project=other)
        self.assertEqual(proposed['output_resume_project'], str(other))
        integration.apply(self.root, proposed)
        saved = json.loads((self.managed / 'managed.json').read_text())
        self.assertEqual(saved['project'], str(self.project))
        self.assertEqual(saved['output_resume_project'], str(other))
        self.assertEqual(integration.inspect(self.home, 'desktop')['output_resume_project'], str(other))

    def test_unknown_role_is_rejected_before_any_profile_write(self):
        before = self.snapshot()
        with self.assertRaises(ValueError):
            integration.plan(self.root, self.home, 'desktop', self.project, agent_role='asi1')
        self.assertEqual(self.snapshot(), before)

    def test_invalid_profile_refused(self):
        for name in ('../other', '', 'desktop/child', 'name with spaces'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                integration.plan(self.root, self.home, name, self.project)

    def test_delegation_explicitly_selected_without_model_call(self):
        with patch.object(integration.subprocess, 'run', side_effect=AssertionError('no inference')):
            self.install()
        manifest = json.loads((self.managed / 'managed.json').read_text())
        self.assertEqual(manifest['tools'], list(integration.OBSERVE + integration.DELEGATE + integration.VERIFY + integration.HANDOFF + integration.MEMORY))
        self.assertNotIn('approval_respond', manifest['tools'])  # #117 T2a : exposition automatique retirée
        self.assertIn('reprise_followup', (self.managed / 'skills/reprise-delegation/SKILL.md').read_text())
        deployed = self.managed / 'skills/reprise-delegation/REPRISE-AGENTS.template.md'
        self.assertEqual(deployed.read_bytes(), (SOURCE.parent / 'docs/templates/REPRISE-AGENTS.template.md').read_bytes())
        self.assertIn(str(deployed.relative_to(self.folder)), manifest['managed_files'])

    def test_existing_unmanaged_skill_is_not_adopted(self):
        skill = self.managed / 'skills/reprise-delegation/SKILL.md'
        skill.parent.mkdir(parents=True)
        skill.write_text('personal skill under matching name')
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'préexistant non géré'):
            self.plan()
        self.assertEqual(self.snapshot(), before)

    def test_symlink_operation_journal_is_refused(self):
        self.managed.mkdir()
        outside = self.base / 'outside-journal.json'
        outside.write_text('{}')
        (self.managed / 'operation.json').symlink_to(outside)
        with self.assertRaisesRegex(ValueError, 'symbolique'):
            integration.inspect(self.home, 'desktop')
        self.assertEqual(outside.read_text(), '{}')

    def test_pending_journal_text_tampering_is_refused(self):
        proposed = self.interrupt_install()
        path = self.managed / 'operation.json'
        journal = json.loads(path.read_text())
        journal['operations'][0]['text'] += '# injected after preview\n'
        path.write_text(json.dumps(journal))
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'journal modifié'):
            integration.apply(self.root, proposed)
        self.assertEqual(self.snapshot(), before)
        response = subprocess.run([sys.executable, str(SOURCE / 'reprise'), 'harness-integration-apply'],
                                  input=json.dumps({'plan': proposed}), text=True, capture_output=True,
                                  env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'), timeout=30)
        self.assertNotEqual(response.returncode, 0)
        result = json.loads(response.stdout)
        self.assertEqual(result['pending_plan'], proposed)
        self.assertEqual(result['backup'], journal['backup'])
        self.assertEqual(self.snapshot(), before)

    def test_profiles_install_independently(self):
        self.install()
        desktop_before = self.snapshot(self.folder)
        other_plan = integration.plan(self.root, self.home, 'other', self.project)
        integration.apply(self.root, other_plan)
        self.assertEqual(self.snapshot(self.folder), desktop_before)
        other = self.home / 'profiles/other/.reprise/managed.json'
        self.assertEqual(json.loads(other.read_text())['profile'], 'other')
        integration.apply(self.root, integration.plan(self.root, self.home, 'other', self.project, 'remove'))
        self.assertEqual(self.snapshot(self.folder), desktop_before)

    def test_cli_inspect_does_not_initialize_state(self):
        absent = self.base / 'never-initialized-state'
        environment = dict(os.environ, REPRISE_STATE=str(absent), PYTHONDONTWRITEBYTECODE='1')
        command = [sys.executable, str(SOURCE / 'reprise'), 'harness-integration-inspect', '--home', str(self.home)]
        result = subprocess.run(command, capture_output=True, text=True, env=environment, check=True)
        self.assertEqual(json.loads(result.stdout)['profiles'], ['desktop', 'other'])
        self.assertFalse(absent.exists())

    def bridge_probe(self, legacy=False):
        self.install()
        tools = []
        for name in sorted(integration.OBSERVE + integration.DELEGATE + integration.VERIFY + integration.HANDOFF + integration.MEMORY):
            properties = {}
            if not legacy:
                if name == 'reprise_requests':
                    properties = {'view': {'enum': ['receipt', 'page']}}
                elif name in integration.DELEGATE:
                    properties = {'return_mode': {'enum': ['full', 'receipt']}}
            tools.append({'name': name, 'inputSchema': {'properties': properties}})
        stdout = '\n'.join(json.dumps(message) for message in [
            {'id': 1, 'result': {'serverInfo': {'version': 'fixture-version'}}},
            {'id': 2, 'result': {'tools': tools}},
        ])
        return subprocess.CompletedProcess([], 0, stdout=stdout, stderr='')

    def test_capabilities_match_actual_bridge_schemas_with_oneof_const(self):
        from expert_mcp import TOOLS
        result = integration.bridge_capabilities(TOOLS)
        self.assertEqual(result['evidence'], 'direct_probe_tools_schema')
        self.assertEqual(result['result_transport'], {
            'receipt': True, 'pagination': True, 'delegate_receipt': True,
            'followup_receipt': True,
        })

    def test_verify_reports_probed_capabilities_and_current_selected_bundle(self):
        probe = self.bridge_probe()
        before = self.snapshot(self.state)
        with patch.object(integration.subprocess, 'run', return_value=probe) as run:
            result = integration.verify(self.home, 'desktop', self.root)
        self.assertEqual(result['bridge_version'], 'fixture-version')
        self.assertEqual(result['selected_release']['status'], 'current')
        self.assertFalse(result['update_required'])
        self.assertTrue(all(result['bridge_capabilities']['result_transport'].values()))
        self.assertEqual(result['levels']['integration_loaded'], 'unknown')
        self.assertEqual(result['bridge_capabilities']['client_loaded'], 'unknown')
        self.assertEqual(result['bridge_capabilities']['delegation']['mode'], 'delegate')
        self.assertTrue(result['bridge_capabilities']['delegation']['configured'])
        self.assertTrue(result['bridge_capabilities']['delegation']['advertised'])
        self.assertEqual(result['missing_delegation_tools'], [])
        requests = [json.loads(line) for line in run.call_args.kwargs['input'].splitlines()]
        self.assertEqual([item['method'] for item in requests],
                         ['initialize', 'notifications/initialized', 'tools/list'])
        self.assertEqual(self.snapshot(self.state), before)

    def test_verify_flags_install_predating_reprise_verify_issue_327(self):
        with patch.object(integration, 'VERIFY', ()):
            probe = self.bridge_probe()  # installation antérieure à #327
        with patch.object(integration.subprocess, 'run', return_value=probe):
            result = integration.verify(self.home, 'desktop', self.root)
        self.assertTrue(result['update_required'])
        self.assertEqual(result['missing_verify_tools'], ['reprise_verify'])
        self.assertIn('Mise à jour', result['message'])
        with patch.object(integration.subprocess, 'run', return_value=self.bridge_probe()):
            current = integration.verify(self.home, 'desktop', self.root)
        self.assertEqual(current['missing_verify_tools'], [])

    def test_verify_flags_install_predating_handoff_checkpoint_issue_335(self):
        with patch.object(integration, 'HANDOFF', ()):
            probe = self.bridge_probe()  # installation antérieure au lot 2 de #335
        with patch.object(integration.subprocess, 'run', return_value=probe):
            result = integration.verify(self.home, 'desktop', self.root)
        self.assertTrue(result['update_required'])
        self.assertEqual(result['missing_handoff_tools'], ['reprise_handoff_checkpoint'])
        self.assertEqual(result['missing_verify_tools'], [])
        with patch.object(integration.subprocess, 'run', return_value=self.bridge_probe()):
            current = integration.verify(self.home, 'desktop', self.root)
        self.assertEqual(current['missing_handoff_tools'], [])

    def test_verify_detects_legacy_tools_even_with_matching_release_identity(self):
        probe = self.bridge_probe(legacy=True)
        with patch.object(integration.subprocess, 'run', return_value=probe):
            result = integration.verify(self.home, 'desktop', self.root)
        self.assertTrue(result['update_required'])
        self.assertEqual(result['selected_release']['status'], 'current')
        self.assertEqual(set(result['missing_result_capabilities']),
                         {'receipt', 'pagination', 'delegate_receipt', 'followup_receipt'})

    def test_verify_detects_different_selected_bundle_without_claiming_loaded_client(self):
        probe = self.bridge_probe()
        helpers, runtime, _ = integration.bundle_info(self.root)
        with patch.object(integration.subprocess, 'run', return_value=probe), \
                patch.object(integration_kit, 'bundle_info', return_value=(helpers, runtime, 'f' * 64)):
            result = integration.verify(self.home, 'desktop', self.root)
        self.assertTrue(result['update_required'])
        self.assertEqual(result['selected_release']['status'], 'outdated')
        self.assertEqual(result['levels']['client_tools_discovered'], 'unknown')
        self.assertTrue(result['bridge_capabilities']['result_transport']['followup_receipt'])

    def test_verify_without_selected_bundle_preserves_unknown_comparison(self):
        probe = self.bridge_probe()
        with patch.object(integration.subprocess, 'run', return_value=probe), \
                patch.object(integration_kit, 'bundle_info', side_effect=FileNotFoundError('fixture')):
            result = integration.verify(self.home, 'desktop', self.root)
        self.assertEqual(result['selected_release']['status'], 'unknown')
        self.assertEqual(result['missing_delegation_tools'], [])
        self.assertEqual(result['levels']['integration_loaded'], 'unknown')

    @unittest.skipUnless(os.environ.get('REPRISE_TEST_RUNTIME_ARCHIVE'), 'Pinned local runtime archive required')
    def test_real_relocated_runtime_bridge_discovery_without_inference(self):
        shutil.rmtree(self.root.parent / 'runtime')
        package_runtime.install(Path(os.environ['REPRISE_TEST_RUNTIME_ARCHIVE']), self.app)
        self.root = package_helpers.package(SOURCE, self.app)
        moved = self.base / 'relocated.app'
        self.app.rename(moved)
        self.root = moved / 'Contents/Resources/helpers'
        state_before = self.snapshot(self.state)
        proposed = self.install()
        release = Path(proposed['release'])
        before_probe = integration.tree_files(release)
        interpreter = release / 'Contents/Resources/runtime/bin/python3'
        # Probe direct sans -B ni PYTHONDONTWRITEBYTECODE : aucune écriture
        # tolérée dans les encodings/stdlib d'une release déjà publiée.
        probe_env = {key: value for key, value in os.environ.items()
                     if not key.startswith(('PYTHON', 'DYLD_')) and key != 'REPRISE_STATE'}
        probe_env['HOME'] = str(self.base)
        probe = subprocess.run([str(interpreter), '-I', '-c',
                                'import encodings,json,sqlite3,tomllib,pathlib,urllib.request; print("ok")'],
                               env=probe_env, capture_output=True, text=True, timeout=30, check=True)
        self.assertEqual(probe.stdout.strip(), 'ok')
        integration.release_check(release)
        self.assertEqual(integration.tree_files(release), before_probe)
        config = self.config.read_text()
        self.assertNotIn(str(SOURCE), config)
        self.assertNotIn(str(moved), config)
        self.assertNotIn(str(self.app), config)
        shutil.rmtree(moved)
        result = integration.verify(self.home, 'desktop')
        self.assertEqual(result['bridge_tools'], sorted(integration.OBSERVE + integration.DELEGATE + integration.VERIFY + integration.HANDOFF + integration.MEMORY))
        self.assertIs(result['levels']['configuration_written'], True)
        for level in ('integration_loaded', 'client_tools_discovered', 'exchange_confirmed'):
            self.assertEqual(result['levels'][level], 'unknown')
        self.assertEqual(self.snapshot(self.state), state_before)
        self.assertTrue(Path(proposed['release']).is_dir())

    def asi1_profile(self):
        return (
            '- id: llm-pi-ai\n'
            "  name: '@deepseek-ai/dsh-llm-pi-ai'\n"
            '  config:\n'
            '    providers:\n'
            '      asi-cloud:\n'
            '        api: openai-completions\n'
            '        models:\n'
            '          - id: asi1\n'
            '            contextWindow: 128000\n'
            '            maxTokens: 4096\n'
            '        compat:\n'
            '          supportsUsageInStreaming: true\n'
            '          supportsStore: false\n'
            '- insert:\n'
            '    - id: preset-asi1-orchestrator\n'
            "      name: '@deepseek-ai/dsh-agent-preset'\n"
            '      config:\n'
            '        id: asi1-orchestrator\n'
            '        plugins:\n'
            '          - id: persona\n'
            "            name: '@deepseek-ai/dsh-persona'\n"
        )

    def test_asi1_effort_is_explicit_managed_and_reversible(self):
        original = self.asi1_profile()
        self.config.write_text(original)
        proposed = integration.plan(self.root, self.home, 'desktop', self.project,
                                    output_resume=True, asi1_effort=True)
        self.assertTrue(proposed['asi1_effort'])
        integration.apply(self.root, proposed)
        text = self.config.read_text()
        self.assertEqual(text.count(integration.ASI1_START + '\n'), 2)
        self.assertEqual(text.count(integration.ASI1_PLUGIN_START + '\n'), 1)
        self.assertEqual(text.count('reasoningEfforts:'), 1)
        self.assertIn('supportsReasoningEffort: true', text)
        self.assertIn('supportsDeveloperRole: false', text)
        self.assertIn('- id: asi1-orchestrator-effort', text)
        plugin_path = self.managed / 'plugins/asi1-orchestrator-effort.cjs'
        self.assertTrue(plugin_path.is_file())
        self.assertIn(str(plugin_path), text)
        manifest = json.loads((self.managed / 'managed.json').read_text())
        self.assertTrue(manifest['asi1_effort'])
        self.assertEqual(len(manifest['asi1_effort_blocks']), 2)
        self.assertEqual(len(manifest['asi1_preset_blocks']), 1)
        self.assertTrue(integration.inspect(self.home, 'desktop')['asi1_effort'])
        self.assertEqual(integration.plan(self.root, self.home, 'desktop', self.project,
                                         output_resume=True, asi1_effort=True)['changes'], [])
        integration.apply(self.root, integration.plan(self.root, self.home, 'desktop', self.project, 'remove'))
        self.assertEqual(self.config.read_text(), original)
        self.assertFalse(plugin_path.exists())
        self.assertFalse(integration.inspect(self.home, 'desktop')['asi1_effort'])

    def test_asi1_effort_requires_the_route_and_model(self):
        with self.assertRaisesRegex(ValueError, 'Configuration ASI1 absente'):
            integration.plan(self.root, self.home, 'desktop', self.project, asi1_effort=True)

    def test_asi1_effort_requires_the_preset(self):
        self.config.write_text(self.asi1_profile().split('- insert:')[0])
        with self.assertRaisesRegex(ValueError, 'Preset asi1-orchestrator absent'):
            integration.plan(self.root, self.home, 'desktop', self.project, asi1_effort=True)

    def test_asi1_effort_does_not_adopt_preexisting_declarations(self):
        original = self.asi1_profile().replace(
            '            maxTokens: 4096\n',
            '            maxTokens: 4096\n'
            '            reasoningEfforts:\n'
            '              low: low\n'
            '              medium: medium\n'
            '              high: high\n', 1).replace(
            '          supportsStore: false\n',
            '          supportsStore: false\n'
            '          supportsReasoningEffort: true\n'
            '          supportsDeveloperRole: false\n', 1)
        self.config.write_text(original)
        integration.apply(self.root, integration.plan(self.root, self.home, 'desktop', self.project,
                                                      asi1_effort=True))
        self.assertEqual(self.config.read_text().count(integration.ASI1_START + '\n'), 0)
        integration.apply(self.root, integration.plan(self.root, self.home, 'desktop', self.project, 'remove'))
        self.assertIn('reasoningEfforts:', self.config.read_text())

    def test_asi1_effort_keeps_preexisting_preset_row(self):
        original = self.asi1_profile().replace(
            '        plugins:\n          - id: persona\n',
            '        plugins:\n'
            '          - id: asi1-orchestrator-effort\n'
            '            name: /manual/asi1.cjs\n'
            '          - id: persona\n')
        self.config.write_text(original)
        integration.apply(self.root, integration.plan(self.root, self.home, 'desktop', self.project,
                                                      asi1_effort=True))
        self.assertNotIn(integration.ASI1_PLUGIN_START, self.config.read_text())
        self.assertIn('/manual/asi1.cjs', self.config.read_text())
        plugin_path = self.managed / 'plugins/asi1-orchestrator-effort.cjs'
        self.assertTrue(plugin_path.is_file())
        integration.apply(self.root, integration.plan(self.root, self.home, 'desktop', self.project, 'remove'))
        self.assertIn('/manual/asi1.cjs', self.config.read_text())
        self.assertFalse(plugin_path.exists())

    def test_asi1_effort_block_is_not_silently_rewritten(self):
        self.config.write_text(self.asi1_profile())
        integration.apply(self.root, integration.plan(self.root, self.home, 'desktop', self.project,
                                                      asi1_effort=True))
        text = self.config.read_text().replace('low: low', 'low: high', 1)
        self.config.write_text(text)
        for action in ('install', 'remove'):
            with self.assertRaisesRegex(ValueError, 'Bloc ASI1 personnalisé'):
                integration.plan(self.root, self.home, 'desktop', self.project, action,
                                 asi1_effort=action == 'install')

    def test_desktop_socket_is_generated_when_present_and_persisted(self):
        socket = self.base / 'quick-entry.sock'
        socket.write_text('')
        with patch.object(integration, 'DESKTOP_SOCKET', socket):
            proposed = self.install()
        text = self.config.read_text()
        self.assertIn('--desktop-socket', text)
        self.assertIn(str(socket), text)
        manifest = json.loads((self.managed / 'managed.json').read_text())
        self.assertEqual(manifest['desktop_socket'], str(socket))
        self.assertTrue(integration.inspect(self.home, 'desktop')['desktop_socket'])
        with patch.object(integration.subprocess, 'run', return_value=self.bridge_probe()):
            integration.verify(self.home, 'desktop', root=self.root, project=self.project)
        integration.apply(self.root, integration.plan(self.root, self.home, 'desktop', self.project, 'remove'))
        self.assertNotIn('--desktop-socket', self.config.read_text())

    def test_autoclaw_program_is_generated_when_installed_and_persisted_issue_321(self):
        app = self.base / 'AutoClaw2.app'
        node = app / 'Contents/Resources/app/vendor/node/bin/node'
        zcode = app / 'Contents/Resources/app/vendor/zcode/zcode.cjs'
        for path in (node, zcode):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('')
        node.chmod(0o755)
        with patch.object(integration, 'AUTOCLAW_APP', app):
            self.install()
        text = self.config.read_text()
        self.assertIn('--autoclaw-program', text)
        manifest = json.loads((self.managed / 'managed.json').read_text())
        self.assertEqual(manifest['autoclaw_program'], str(app))
        self.assertEqual(integration.inspect(self.home, 'desktop')['autoclaw_program'], str(app))
        with patch.object(integration.subprocess, 'run', return_value=self.bridge_probe()):
            integration.verify(self.home, 'desktop', root=self.root, project=self.project)
        with patch.object(integration, 'AUTOCLAW_APP', self.base / 'absent.app'):
            self.assertIsNone(integration._installed_autoclaw())
        entries = integration._bridge_entries(Path('/release'), '/state', ('reprise_backends',), '/project', 'desktop',
                                              self.managed)
        self.assertNotIn('--autoclaw-program', entries[0]['config']['args'])

    def test_desktop_socket_is_absent_by_default_and_plan_tracks_the_filesystem(self):
        # Décision opérateur 20/12 : --desktop-socket pointe toujours vers le chemin standard,
        # même si le socket n'existe pas encore au moment du plan (plus de double passe).
        absent = self.base / 'absent.sock'
        with patch.object(integration, 'DESKTOP_SOCKET', absent):
            proposed = self.install()
        self.assertIn('--desktop-socket', self.config.read_text())
        self.assertIn(str(absent), self.config.read_text())
        manifest = json.loads((self.managed / 'managed.json').read_text())
        self.assertEqual(manifest['desktop_socket'], str(absent))
        self.assertEqual(integration.inspect(self.home, 'desktop')['desktop_socket'], str(absent))
        with patch.object(integration.subprocess, 'run', return_value=self.bridge_probe()):
            integration.verify(self.home, 'desktop', root=self.root, project=self.project)
        socket = self.base / 'quick-entry.sock'
        socket.write_text('')
        with patch.object(integration, 'DESKTOP_SOCKET', socket):
            with self.assertRaisesRegex(ValueError, 'Refaire le plan'):
                integration.apply(self.root, proposed)

    def test_bash_sandbox_disabled_is_explicit_persisted_and_carried_over(self):
        proposed = self.install(bash_sandbox_disabled=True)
        text = self.config.read_text()
        self.assertIn('bash-sandbox', text)
        self.assertIn('"disabled": true', text)
        self.assertIn('"timeoutMs": 90000', text)
        manifest = json.loads((self.managed / 'managed.json').read_text())
        self.assertTrue(manifest['bash_sandbox_disabled'])
        self.assertTrue(integration.inspect(self.home, 'desktop')['bash_sandbox_disabled'])
        # Re-plan sans le drapeau : l'état persisté est conservé (plan sans changement).
        self.assertEqual(integration.plan(self.root, self.home, 'desktop', self.project)['changes'], [])
        with patch.object(integration.subprocess, 'run', return_value=self.bridge_probe()):
            integration.verify(self.home, 'desktop', root=self.root, project=self.project)
        integration.apply(self.root, integration.plan(self.root, self.home, 'desktop', self.project, 'remove'))
        self.assertNotIn('bash-sandbox', self.config.read_text())

    def test_operator_reenabled_bash_sandbox_is_adopted_not_refused_594(self):
        """#594 : l'opérateur réactive bash-sandbox dans le bloc (DSH 0.3.0) ; le plan suivant reste possible."""
        self.install(bash_sandbox_disabled=True)
        self.config.write_text(self.config.read_text().replace('"disabled": true', '"disabled": false'))
        proposed = integration.plan(self.root, self.home, 'desktop', self.project)
        self.assertIn('block_reconciled', proposed)
        self.assertNotIn('bash_sandbox_disabled', proposed)
        integration.apply(self.root, proposed)
        text = self.config.read_text()
        self.assertIn('"disabled": false', text)        # entrée de l'opérateur conservée
        self.assertNotIn('"disabled": true', text)
        manifest = json.loads((self.managed / 'managed.json').read_text())
        self.assertNotIn('bash_sandbox_disabled', manifest)
        self.assertEqual(integration.plan(self.root, self.home, 'desktop', self.project)['changes'], [])
        # Un choix explicite reste prioritaire sur le réglage du profil.
        explicit = integration.plan(self.root, self.home, 'desktop', self.project, bash_sandbox_disabled=True)
        self.assertTrue(explicit['bash_sandbox_disabled'])

    def test_cli_plan_without_option_keeps_live_bash_sandbox_594(self):
        """Sans option, la CLI ne reprend pas l'ancien manifeste : le réglage réel du profil prime."""
        self.install(bash_sandbox_disabled=True)
        self.config.write_text(self.config.read_text().replace('"disabled": true', '"disabled": false'))
        command = ['harness-integration-plan', '--home', str(self.home), '--profile', 'desktop',
                   '--project', str(self.project)]
        for option, disabled in (([], False), (['--disable-bash-sandbox'], True)):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(integration.main(self.root, command + option), 0)
            self.assertEqual(json.loads(output.getvalue())['plan'].get('bash_sandbox_disabled', False), disabled)

    def test_drift_beyond_bash_sandbox_is_still_refused_594(self):
        self.install(bash_sandbox_disabled=True)
        self.config.write_text(self.config.read_text().replace('"disabled": true', '"disabled": false')
                               .replace('"maxOutputBytes": 32000', '"maxOutputBytes": 64000'))
        with self.assertRaisesRegex(ValueError, 'personnalisé ou non géré'):
            integration.plan(self.root, self.home, 'desktop', self.project)

    def test_bash_sandbox_plugin_is_not_generated_by_default(self):
        self.install()
        self.assertNotIn('bash-sandbox', self.config.read_text())
        manifest = json.loads((self.managed / 'managed.json').read_text())
        self.assertNotIn('bash_sandbox_disabled', manifest)
        self.assertFalse(integration.inspect(self.home, 'desktop')['bash_sandbox_disabled'])
        entries = integration._bridge_entries(Path('/release'), '/state', ('reprise_backends',), '/project', 'desktop', self.managed)
        self.assertEqual([entry['id'] for entry in entries],
                         ['reprise-codex-expert', 'reprise-skill-filesystem'])
        self.assertNotIn('--desktop-socket', entries[0]['config']['args'])

    def test_bridge_entries_non_regression_with_new_options(self):
        entries = integration._bridge_entries(
            Path('/release'), '/state', ('reprise_backends', 'reprise_delegate'), '/project', 'desktop',
            self.managed, output_resume=True, output_resume_project='/resume',
            desktop_socket='/tmp/quick.sock', bash_sandbox_disabled=True)
        self.assertEqual([entry['id'] for entry in entries],
                         ['reprise-codex-expert', 'reprise-skill-filesystem', 'reprise-output-resume', 'bash-sandbox'])
        args = entries[0]['config']['args']
        self.assertEqual(args[args.index('--desktop-socket') + 1], '/tmp/quick.sock')
        self.assertEqual(args[args.index('--project-root') + 1], '/project')
        self.assertEqual(args[args.index('--state') + 1], '/state')
        self.assertFalse(set(integration.RETIRED_SWITCHES) & set(args))
        disabled = entries[-1]
        self.assertTrue(disabled['disabled'])
        self.assertEqual(disabled['config'], {'timeoutMs': 90000, 'maxOutputBytes': 32000})
        with self.assertRaisesRegex(ValueError, 'Action ou capacité invalide'):
            integration.plan(self.root, self.home, 'desktop', self.project, bash_sandbox_disabled='yes')

    # Bloc tel que reformaté par Harness (YAML multi-lignes, folding `\`, style bloc),
    # copié du profil ~/.dsh avec des chemins génériques substitués.
    HARNESS_REFORMATTED_BLOCK = '''- insert:
    [
      {
          "id": "reprise-codex-expert",
          "name": "@deepseek-ai/dsh-mcp-client",
          "config":
            {
              "transport": "stdio",
              "serverName": "reprise_experts",
              "command": "<REPRISE>\\
                /integration-releases/f7d6baabc9484640c88018433ac92ed49b9884d5f122759820d4923a4beaa015/Contents/Resources/runti\\
                me/bin/python3",
              "args":
                [
                  "-E",
                  "-s",
                  "-B",
                  "<REPRISE>\\
                /integration-releases/f7d6baabc9484640c88018433ac92ed49b9884d5f122759820d4923a4beaa015/Contents/Resourc\\
                es/helpers/expert_mcp.py",
                  "--project-root",
                  "<PROJECT>",
                  "--desktop-socket",
                  "<DESKTOP>/quick-entry.sock",
                  "--state",
                  "<REPRISE>/state",
                  "--tools",
                  "reprise_backends,reprise_requests,reprise_quotas,reprise_d\\
                    elegate,reprise_followup,reprise_reconcile"
                ],
              "toolCallTimeoutMs": 330000,
              "failOnStartupError": false,
              "reconnect": { "enabled": false }
            }
        },
      {
          "id": "reprise-skill-filesystem",
          "name": "@deepseek-ai/dsh-skill-filesystem",
          "config":
            {
              "providerName": "reprise-desktop",
              "includeDefaultRoots": false,
              "customSkillDirs": [ "<PROFILE>/.reprise/skills" ],
              "watch": false
            }
        },
      {
          "id": "reprise-output-resume",
          "name": "<REPRISE>\\
                /integration-releases/f7d6baabc9484640c88018433ac92ed49b9884d5f122759820d4923a4beaa015/Contents/Resources/helpers/harne\\
                ss-output-resume.cjs",
          "config":
            {
              "enabled": true,
              "projectRoot": "<RESUME>",
              "stateDirectory": "<REPRISE>/state/harness-output-resume",
              "maxConsecutive": 2
            }
        }
    ]
- id: bash-sandbox
  name: "@deepseek-ai/dsh-bash-sandbox"
  disabled: true
  config:
    timeoutMs: 90000
    maxOutputBytes: 32000
'''

    RELEASE_NAME = 'f7d6baabc9484640c88018433ac92ed49b9884d5f122759820d4923a4beaa015'

    def _fixture_block(self):
        return self.HARNESS_REFORMATTED_BLOCK.replace('<REPRISE>', str(self.base / 'Reprise')) \
            .replace('<PROJECT>', str(self.project)).replace('<PROFILE>', str(self.folder)) \
            .replace('<DESKTOP>', str(self.base / '.reprise/run')) \
            .replace('<RESUME>', str(self.base / 'resume'))

    def _expected_fixture_entries(self):
        release = self.base / 'Reprise' / 'integration-releases' / self.RELEASE_NAME
        return integration._bridge_entries(
            release, str(self.base / 'Reprise' / 'state'),
            ('reprise_backends', 'reprise_requests', 'reprise_quotas',
             'reprise_delegate', 'reprise_followup', 'reprise_reconcile'),
            str(self.project), 'desktop', self.managed,
            output_resume=True, output_resume_project=str(self.base / 'resume'),
            desktop_socket=str(self.base / '.reprise/run' / 'quick-entry.sock'),
            bash_sandbox_disabled=True)

    def test_block_entries_parses_harness_reformatted_yaml_fixture(self):
        block = integration.START + '\n' + self._fixture_block() + integration.END + '\n'
        parsed = integration.block_entries(block)
        expected = self._expected_fixture_entries()
        self.assertEqual([entry['id'] for entry in parsed], [entry['id'] for entry in expected])
        # Égalité sémantique stricte, ordre inclus (les Paths des entries générées sont comparés en str).
        self.assertEqual(parsed, expected)

    def test_block_entries_json_inline_non_regression(self):
        entries = [{'id': 'a', 'config': {'path': '/x', 'n': 1}}]
        for payload in ('- insert: ' + json.dumps(entries) + '\n',
                        '- insert:\n    ' + json.dumps(entries) + '\n'):
            self.assertEqual(integration.block_entries(integration.START + '\n' + payload + integration.END + '\n'),
                             entries)

    def test_block_entries_refuses_invalid_or_wrongly_shaped_yaml(self):
        for body in ('- insert: [\n  {"id": "a",\n  "broken":\n',
                     'just a scalar\n', '- insert:\n  - not a mapping: [\n'):
            with self.assertRaisesRegex(ValueError, 'illisible'):
                integration.block_entries(integration.START + '\n' + body + integration.END + '\n')

    def test_verify_accepts_harness_reformatted_block_without_rewrite(self):
        probe = self.bridge_probe()
        self.install(bash_sandbox_disabled=True)
        _, original_block = integration.split_block(self.config.read_text())
        entries = integration.block_entries(original_block)
        bridge = json.dumps([entry for entry in entries if entry['id'] != 'bash-sandbox'], indent=2)
        sandbox = next(entry for entry in entries if entry['id'] == 'bash-sandbox')
        body = '- insert:\n' + '\n'.join('    ' + line for line in bridge.splitlines()) + '\n'
        body += '- id: bash-sandbox\n  name: ' + json.dumps(sandbox['name']) + '\n  disabled: true\n  config:\n'
        body += '    timeoutMs: 90000\n    maxOutputBytes: 32000\n'
        base, _ = integration.split_block(self.config.read_text())
        self.config.write_text(base + integration.START + '\n' + body + integration.END + '\n')
        with patch.object(integration.subprocess, 'run', return_value=probe):
            result = integration.verify(self.home, 'desktop', root=self.root, project=self.project)
        self.assertEqual(result['status'], 'verified')
        self.assertIn('block_reconciled', result)
        # verify() ne réécrit pas : le bloc reformatté reste en place.
        self.assertEqual(integration.split_block(self.config.read_text())[1],
                         integration.START + '\n' + body + integration.END + '\n')


    # #266 : backend claude-code opt-in (chemin + confirmation de quota déclarative).
    def fake_claude(self, folder='tools'):
        directory = self.base / folder
        directory.mkdir(exist_ok=True)
        directory.chmod(0o755)
        program = directory / 'claude'
        program.write_text('#!/bin/sh\nexit 0\n')
        program.chmod(0o755)
        return program

    def claude_args(self):
        _, block = integration.split_block(self.config.read_text())
        return integration.block_entries(block)[0]['config']['args']

    def run_main(self, *extra, project=None):
        output = io.StringIO()
        with redirect_stdout(output):
            code = integration.main(self.root, [
                'harness-integration-plan', '--home', str(self.home), '--profile', 'desktop',
                '--project', str(project or self.project), '--action', 'install', *extra])
        return code, json.loads(output.getvalue())

    def test_claude_code_is_absent_by_default(self):
        proposed = self.install()
        self.assertNotIn('claude_code', proposed)
        self.assertNotIn('--claude-program', self.config.read_text())
        self.assertNotIn('--claude-included-quota-confirmed', self.config.read_text())
        self.assertNotIn('claude_program', json.loads((self.managed / 'managed.json').read_text()))
        self.assertIsNone(integration.inspect(self.home, 'desktop')['claude_program'])

    def test_claude_code_opt_in_persisted_verified_idempotent_and_revocable(self):
        program = self.fake_claude()
        proposed = self.install(claude_program=str(program), claude_included_quota_confirmed=True)
        self.assertEqual(proposed['claude_code'], {
            'program': str(program), 'resolved': str(program.resolve()),
            'included_quota_confirmed': True, 'message': integration.CLAUDE_QUOTA_MESSAGE})
        args = self.claude_args()
        self.assertTrue(args[3].endswith('Contents/Resources/helpers/expert_mcp.py'))
        position = args.index('--claude-program')
        self.assertEqual(args[position + 1:position + 3], [str(program), '--claude-included-quota-confirmed'])
        self.assertLess(args.index('--chatgpt-state'), position)
        self.assertLess(position, args.index('--state'))
        manifest = json.loads((self.managed / 'managed.json').read_text())
        self.assertEqual(manifest['claude_program'], str(program))
        self.assertEqual(integration.inspect(self.home, 'desktop')['claude_program'], str(program))
        # bridge_probe() réinstallerait sans claude : sonde construite à part.
        with patch.object(integration.subprocess, 'run', return_value=self._claude_probe()):
            self.assertEqual(integration.verify(self.home, 'desktop', root=self.root, project=self.project)['status'], 'verified')
        # Re-plan sans option : état du manifeste conservé.
        self.assertEqual(integration.plan(self.root, self.home, 'desktop', self.project)['changes'], [])
        # Révocation explicite, rejouée par apply depuis le plan public.
        revoked = integration.plan(self.root, self.home, 'desktop', self.project, claude_program=False)
        self.assertNotIn('claude_code', revoked)
        self.assertTrue(revoked['changes'])
        integration.apply(self.root, revoked)
        self.assertNotIn('--claude-program', self.config.read_text())
        self.assertNotIn('claude_program', json.loads((self.managed / 'managed.json').read_text()))
        self.assertEqual(integration.plan(self.root, self.home, 'desktop', self.project)['changes'], [])

    def test_claude_worker_grant_generated_kept_and_revocable_issue_315(self):
        program = self.fake_claude()
        with self.assertRaises(ValueError):
            integration.plan(self.root, self.home, 'desktop', self.project, claude_workspace_write=True)
        proposed = self.install(claude_program=str(program), claude_included_quota_confirmed=True,
                                claude_workspace_write=True)
        self.assertIs(proposed['claude_code']['workspace_write'], True)
        args = self.claude_args()
        self.assertIn('--claude-code-workspace-write', args)
        self.assertTrue(args[args.index('--claude-worker-token-file') + 1].endswith('gh-tokens/claude-code-worker.token'))
        self.assertIs(json.loads((self.managed / 'managed.json').read_text())['claude_workspace_write'], True)
        self.assertIs(integration.inspect(self.home, 'desktop')['claude_workspace_write'], True)
        with patch.object(integration.subprocess, 'run', return_value=self._claude_probe()):
            self.assertEqual(integration.verify(self.home, 'desktop', root=self.root, project=self.project)['status'], 'verified')
        self.assertEqual(integration.plan(self.root, self.home, 'desktop', self.project)['changes'], [])
        integration.apply(self.root, integration.plan(self.root, self.home, 'desktop', self.project,
                                                      claude_workspace_write=False))
        self.assertNotIn('--claude-code-workspace-write', self.claude_args())
        self.assertIn('--claude-program', self.claude_args())

    def _claude_probe(self):
        tools = [{'name': name, 'inputSchema': {'properties': (
            {'view': {'enum': ['receipt', 'page']}} if name == 'reprise_requests' else
            {'return_mode': {'enum': ['full', 'receipt']}} if name in integration.DELEGATE else {})}}
            for name in sorted(integration.OBSERVE + integration.DELEGATE + integration.VERIFY + integration.HANDOFF + integration.MEMORY)]
        stdout = '\n'.join(json.dumps(message) for message in [
            {'id': 1, 'result': {'serverInfo': {'version': 'fixture-version'}}},
            {'id': 2, 'result': {'tools': tools}}])
        return subprocess.CompletedProcess([], 0, stdout=stdout, stderr='')

    def test_claude_code_survives_equivalent_reformatted_block(self):
        # Sites de reconstruction depuis le manifeste : desired (bloc divergent) et verify.
        program = self.fake_claude()
        self.install(claude_program=str(program), claude_included_quota_confirmed=True)
        self.config.write_text(self.reformatted_config())
        with patch.object(integration.subprocess, 'run', return_value=self._claude_probe()):
            result = integration.verify(self.home, 'desktop', root=self.root, project=self.project)
        self.assertEqual(result['status'], 'verified')
        self.assertIn('block_reconciled', result)
        proposed = integration.plan(self.root, self.home, 'desktop', self.project)
        self.assertTrue(proposed['block_reconciled'])
        self.assertEqual(proposed['claude_code']['program'], str(program))
        integration.apply(self.root, proposed)
        self.assertIn('--claude-included-quota-confirmed', self.claude_args())

    def test_claude_code_symlink_is_kept_as_given(self):
        program = self.fake_claude()
        links = self.base / 'links'
        links.mkdir(mode=0o755)
        links.chmod(0o755)
        (links / 'claude').symlink_to(program)
        proposed = self.install(claude_program=str(links / 'claude'), claude_included_quota_confirmed=True)
        self.assertEqual(proposed['claude_code']['program'], str(links / 'claude'))
        self.assertEqual(proposed['claude_code']['resolved'], str(program.resolve()))
        args = self.claude_args()
        self.assertEqual(args[args.index('--claude-program') + 1], str(links / 'claude'))
        self.assertEqual(json.loads((self.managed / 'managed.json').read_text())['claude_program'], str(links / 'claude'))

    def test_claude_code_invalid_choices_are_refused_without_write(self):
        program = self.fake_claude()
        plain = self.fake_claude('plain')
        plain.chmod(0o644)
        open_file = self.fake_claude('open-file')
        open_file.chmod(0o757)
        open_dir = self.fake_claude('open-dir')
        open_dir.parent.chmod(0o777)
        self.addCleanup(open_dir.parent.chmod, 0o755)
        released = self.state.parent / 'integration-releases' / 'claude'
        released.parent.mkdir(exist_ok=True)
        shutil.copy(program, released)
        released.chmod(0o755)
        in_profile = self.folder / 'claude'
        shutil.copy(program, in_profile)
        in_profile.chmod(0o755)
        before = self.snapshot(self.folder)
        cases = {'relatif': ('claude', True), 'tilde': ('~/claude', True),
                 'dossier': (str(program.parent), True), 'non exécutable': (str(plain), True),
                 'cible world-writable': (str(open_file), True), 'parent world-writable': (str(open_dir), True),
                 'saut de ligne': (str(program) + '\n--evil', True),
                 'non canonique': (str(program.parent / '..' / 'tools' / 'claude'), True),
                 'option': ('--claude', True), 'release': (str(released), True), 'profil': (str(in_profile), True),
                 'absent': (str(self.base / 'missing' / 'claude'), True),
                 'quota manquant': (str(program), False), 'quota seul': (None, True),
                 'révocation et quota': (False, True)}
        for label, (value, confirmed) in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                integration.plan(self.root, self.home, 'desktop', self.project,
                                 claude_program=value, claude_included_quota_confirmed=confirmed)
        self.assertEqual(self.snapshot(self.folder), before)
        for extra in (['--claude-program', str(program)], ['--claude-included-quota-confirmed'],
                      ['--claude-program', str(program), '--claude-included-quota-confirmed', '--no-claude-code'],
                      ['--no-claude-code', '--claude-included-quota-confirmed']):
            with self.subTest(extra=extra):
                code, result = self.run_main(*extra)
                self.assertEqual(code, 1)
                self.assertEqual(result['status'], 'refused')
                self.assertIn('Claude Code', result['message'])
        code, result = self.run_main('--claude-program', str(program), '--claude-included-quota-confirmed')
        self.assertEqual(code, 0)
        self.assertEqual(result['plan']['claude_code']['program'], str(program))
        self.assertIn('déclarative', result['message'])
        self.assertEqual(self.snapshot(self.folder), before)

    def test_claude_code_project_change_requires_explicit_choice(self):
        program = self.fake_claude()
        self.install(claude_program=str(program), claude_included_quota_confirmed=True)
        other = self.base / 'other-project'
        other.mkdir()
        with self.assertRaisesRegex(ValueError, 'claude-code'):
            integration.plan(self.root, self.home, 'desktop', other)
        code, result = self.run_main(project=other)
        self.assertEqual(code, 1)
        self.assertIn('claude_program', result['message'])
        self.assertNotIn('claude_code', integration.plan(self.root, self.home, 'desktop', other, claude_program=False))
        kept = integration.plan(self.root, self.home, 'desktop', other, claude_program=str(program),
                                claude_included_quota_confirmed=True)
        self.assertEqual(kept['claude_code']['program'], str(program))
        code, _ = self.run_main('--no-claude-code', project=other)
        self.assertEqual(code, 0)

    def test_claude_code_flags_added_by_hand_are_not_adopted(self):
        program = self.fake_claude()
        self.install()
        text = self.config.read_text()
        edited = text.replace('"--state"', json.dumps('--claude-program') + ', ' + json.dumps(str(program))
                              + ', "--claude-included-quota-confirmed", "--state"', 1)
        self.assertNotEqual(edited, text)
        self.config.write_text(edited)
        for options in ({}, {'claude_program': str(program), 'claude_included_quota_confirmed': True}):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, 'personnalisé'):
                integration.plan(self.root, self.home, 'desktop', self.project, **options)
        with patch.object(integration.subprocess, 'run', return_value=self._claude_probe()), \
                self.assertRaisesRegex(ValueError, 'modifiée'):
            integration.verify(self.home, 'desktop', root=self.root, project=self.project)
        self.assertEqual(self.config.read_text(), edited)

    def test_claude_code_bridge_args_order_non_regression(self):
        without = integration._bridge_entries(Path('/release'), '/state', ('reprise_backends',), '/project',
                                              'desktop', self.managed, chatgpt_state='/chatgpt')[0]['config']['args']
        entries = integration._bridge_entries(Path('/release'), '/state', ('reprise_backends',), '/project',
                                              'desktop', self.managed, chatgpt_state='/chatgpt',
                                              claude_program='/opt/claude/bin/claude')
        args = entries[0]['config']['args']
        self.assertEqual(args[3], '/release/Contents/Resources/helpers/expert_mcp.py')
        self.assertEqual(args, without[:without.index('--state')]
                         + ['--claude-program', '/opt/claude/bin/claude', '--claude-included-quota-confirmed']
                         + without[without.index('--state'):])
        self.assertEqual([entry['id'] for entry in entries], ['reprise-codex-expert', 'reprise-skill-filesystem'])

    def test_claude_code_flags_are_preserved_by_codex_config_update(self):
        # Seuls les drapeaux générés par #266 sont passés : --chatgpt-state n'est pas
        # dans la liste blanche de codex_config_update (écart préexistant, hors lot).
        import codex_config_update as update
        base = self.base / 'codex-releases'
        old, target = base / ('a' * 64), base / ('b' * 64)
        for path in (old, target):
            (path / 'Contents/Resources/helpers').mkdir(parents=True)
            (path / 'Contents/Resources/runtime/bin').mkdir(parents=True)
            binary = path / 'Contents/Resources/runtime/bin/python3'
            binary.write_text('#!/bin/sh\nexit 0\n')
            binary.chmod(0o700)
        generated = integration._bridge_entries(Path('/release'), '/state', ('reprise_backends',), '/project',
                                                'desktop', self.managed, claude_program='/opt/claude/bin/claude')
        args = generated[0]['config']['args']
        claude = args[args.index('--claude-program'):args.index('--state')]
        self.assertEqual(claude, ['--claude-program', '/opt/claude/bin/claude', '--claude-included-quota-confirmed'])
        entry = {'command': str(old / 'Contents/Resources/runtime/bin/python3'),
                 'args': ['-E', '-s', '-B', str(old / 'Contents/Resources/helpers/expert_mcp.py'),
                          '--project-root', '/project', *claude, '--state', '/state']}
        with patch.object(update, '_release', side_effect=lambda path, release_base: Path(path)):
            updated = update._rewrite(entry, 'expert_mcp.py', base, target)
        self.assertEqual(updated['args'][4:], entry['args'][4:])

    def test_operation_cache_memoizes_and_resets(self):
        helpers, runtime, identity = integration.bundle_info(self.root)
        release = self.base / 'releases' / identity
        calls = {'tree': 0, 'sync': 0}
        original_tree = integration.tree_files
        original_sync = integration._sync_tree

        def count_tree(path):
            calls['tree'] += 1
            return original_tree(path)

        def count_sync(path):
            calls['sync'] += 1
            return original_sync(path)

        with patch.object(integration_kit, 'tree_files', side_effect=count_tree), \
             patch.object(integration_kit, '_sync_tree', side_effect=count_sync):
            with integration.operation_cache():
                self.assertEqual(integration.bundle_info(self.root)[2], identity)
                self.assertEqual(integration.bundle_info(self.root)[2], identity)
                tree_after_bundle = calls['tree']
                self.assertEqual(tree_after_bundle, 1)
                integration.stage_release(helpers, runtime, release)
                integration.stage_release(helpers, runtime, release)
                integration.release_check(release)
                integration.release_check(release)
                # Fresh stage_release computes stage_files once and runs release_check once;
                # subsequent stage_release / release_check calls inside operation_cache are O(1).
                self.assertEqual(calls['sync'], 1)
                self.assertEqual(calls['tree'] - tree_after_bundle, 2)
            # Outside operation_cache, release_check performs full verification again.
            before_outside = calls['tree']
            integration.release_check(release)
            self.assertEqual(calls['tree'], before_outside + 1)

    def test_stage_release_hashes_staging_tree_once(self):
        helpers, runtime, identity = integration.bundle_info(self.root)
        release = self.base / 'releases' / identity
        with patch.object(integration_kit, 'bundle_info', wraps=integration_kit.bundle_info) as wrapped_bundle, \
             patch.object(integration_kit, 'tree_files', wraps=integration_kit.tree_files) as wrapped_tree:
            integration.stage_release(helpers, runtime, release)
        self.assertEqual(wrapped_bundle.call_count, 0)
        # Once for stage_files on staging, once inside final release_check(release).
        self.assertEqual(wrapped_tree.call_count, 2)


if __name__ == '__main__':
    unittest.main()
