import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import orchestrator_memory
import coordinator_jobs
SPEC = importlib.util.spec_from_file_location('release_build_review', Path(__file__).parents[1] / 'release_build.py')
b = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(b)


class ReleaseBuildTests(unittest.TestCase):
    def test_inputs_cover_every_packaged_asset_issue_325(self):
        # Un ASSET absent des entrées du build isolé fait échouer package_helpers (policy/routing.dl, 01/12).
        import package_helpers
        root = Path(__file__).parents[1]
        files = b.inputs(root)
        missing = [a for a in package_helpers.ASSETS if (root / a).exists() and a not in files]
        self.assertEqual(missing, [])

    def test_inputs_include_swift_sources_required_by_native_install(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            swift = root / 'swift'
            swift.mkdir()
            (swift / 'Native.swift').write_text('swift source')
            (swift / 'ignored.txt').write_text('not a compiler input')
            self.assertIn('swift/Native.swift', b.inputs(root))
            self.assertNotIn('swift/ignored.txt', b.inputs(root))

    def test_inputs_include_swift_subfolders_without_following_links_issue_314(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'swift/Composer').mkdir(parents=True)
            (root / 'swift/Composer/ComposerCore.swift').write_text('swift source')
            outside = root / 'outside'
            outside.mkdir()
            (outside / 'Leak.swift').write_text('not ours')
            (root / 'swift/Linked').symlink_to(outside, target_is_directory=True)
            files = b.inputs(root)
            self.assertIn('swift/Composer/ComposerCore.swift', files)
            self.assertFalse(any('Leak' in name for name in files))

    def test_every_swift_file_compiled_by_native_install_is_a_build_input(self):
        import re
        root = Path(SPEC.origin).parent
        script = (root / 'native-install').read_text()
        named = set(re.findall(r'"\$ROOT/(swift/[^"]+\.swift)"', script))
        named |= {'swift/' + n for n in re.search(r'^SWIFT_SOURCES="([^"]+)"$', script, re.M)[1].split()}
        self.assertIn('swift/Composer/ComposerPanel.swift', named)
        self.assertLessEqual(named, set(b.inputs(root)))

    def test_docs_inputs_resolve_from_repository_sibling(self):
        with tempfile.TemporaryDirectory() as td:
            repository = Path(td)
            source = repository / 'reprise'
            source.mkdir()
            doc = repository / 'docs/contracts/example.md'
            doc.parent.mkdir(parents=True)
            doc.write_text('contract')
            self.assertEqual(b.input_path(source, 'docs/contracts/example.md'), doc)
            helper = source / 'release_build.py'
            helper.write_text('source')
            self.assertEqual(b.input_path(source, 'release_build.py'), helper)

    def test_inputs_only_include_root_sources_and_vendored_yaml(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'Native.swift').write_text('source')
            for name in ('vendor/yaml', 'state', 'tests', 'Reprise.app/Contents'):
                (root / name).mkdir(parents=True)
            for name in b.YAML_FILES:
                (root / 'vendor/yaml' / name).write_text(name)
            (root / 'vendor/yaml/.env').write_text('private')
            (root / 'vendor/yaml/token.pem').write_text('private')
            (root / 'vendor/yaml/__pycache__').mkdir()
            (root / 'vendor/yaml/__pycache__/cache.py').write_text('cache')
            (root / 'state/token.json').write_text('private')
            (root / 'tests/test_example.py').write_text('test')
            (root / 'Reprise.app/Contents/private.txt').write_text('private')
            (root / 'link.py').symlink_to(root / 'Native.swift')
            (root / 'vendor/yaml/link.py').symlink_to(root / 'Native.swift')
            inputs = b.inputs(root)
            self.assertEqual(set(inputs), {'Native.swift'} | {f'vendor/yaml/{name}' for name in b.YAML_FILES})
            (root / 'state/token.json').write_text('changed')
            (root / 'tests/test_example.py').write_text('changed')
            (root / 'Reprise.app/Contents/private.txt').write_text('changed')
            self.assertEqual(inputs, b.inputs(root))
            (root / 'vendor/yaml/__init__.py').write_text('changed')
            self.assertNotEqual(b.identity(inputs), b.identity(b.inputs(root)))

    def test_incomplete_or_symlinked_yaml_file_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            yaml = root / 'vendor/yaml'
            yaml.mkdir(parents=True)
            for name in b.YAML_FILES:
                (yaml / name).write_text(name)
            (yaml / 'LICENSE').unlink()
            with self.assertRaisesRegex(ValueError, 'LICENSE'):
                b.inputs(root)
            (yaml / 'LICENSE').symlink_to(yaml / '__init__.py')
            with self.assertRaisesRegex(ValueError, 'LICENSE'):
                b.inputs(root)

    def test_symlinked_vendor_is_not_traversed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'external/yaml').mkdir(parents=True)
            (root / 'external/yaml/file.py').write_text('not vendored')
            (root / 'vendor').symlink_to(root / 'external', target_is_directory=True)
            self.assertEqual(b.inputs(root), {})

    def fixture(self, root):
        (root / 'Native.swift').write_text('source')
        (root / 'state').mkdir()
        (root / 'state/tasks.sqlite').write_text('private state')
        app = root / 'builds/current/Reprise.app'
        (app / 'Contents/Resources').mkdir(parents=True)
        (app / 'Contents/runtime').write_text('payload')
        evidence = {'format': 1, 'inputs': b.inputs(root), 'bundle': b.bundle_files(app)}
        (app / 'Contents/Resources/build-evidence.json').write_text(json.dumps(evidence))
        return app

    def test_sources_change_refuses_stale_build_but_state_does_not(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td);app = self.fixture(root)
            b.check(app, root)
            (root / 'state/tasks.sqlite').write_text('new state')
            b.check(app, root)
            (root / 'Native.swift').write_text('changed source')
            with self.assertRaisesRegex(ValueError, 'périmé'):
                b.check(app, root)

    def test_tampered_bundle_and_escaping_symlink_refused(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td);app = self.fixture(root)
            (app / 'Contents/runtime').write_text('altered')
            with self.assertRaisesRegex(ValueError, 'modifié'):
                b.check(app, root)
            (app / 'escape').symlink_to('/etc/passwd')
            with self.assertRaisesRegex(ValueError, 'Lien sortant'):
                b.check(app, root)

    def launched(self, lsappinfo_stdout):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td);app = self.fixture(root)
            with patch.dict(os.environ, {'AGENT_RESUME_STATE': '/wrong/clone/state'}), patch.object(b.subprocess, 'run') as run:
                run.return_value.stdout = lsappinfo_stdout
                b.launch(app, root)
            path = str(app.resolve())
            self.assertEqual(run.call_args_list[0].args[0], ['/usr/bin/lsappinfo', 'find', 'bundlepath=' + path])
            self.assertNotIn('AGENT_RESUME_STATE', run.call_args.kwargs['env'])
            return run.call_args.args[0], path

    def test_open_starts_new_bundle_when_this_path_is_not_running(self):
        # Rien ne tourne, ou un autre build du même bundle id : nouvelle instance (#19).
        argv, path = self.launched('')
        self.assertEqual(argv, ['/usr/bin/open', '-n', '-a', path])

    def test_open_activates_instance_already_running_at_same_path(self):
        argv, path = self.launched('ASN:0x0-0x2e02e-"Reprise":\n')
        self.assertEqual(argv, ['/usr/bin/open', '-a', path])

    def test_invalid_build_never_launches(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);app=self.fixture(root)
            (root/'Native.swift').write_text('changed')
            with patch.object(b.subprocess,'run') as run, self.assertRaises(ValueError):
                b.launch(app,root)
            run.assert_not_called()


class RelaunchScriptTests(unittest.TestCase):
    def test_default_relaunch_does_not_touch_daemons_or_development_mode(self):
        import subprocess
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            python = folder / 'python3'
            python.write_text('#!/bin/sh\nprintf "%s\\n" "$*" > "$CALLS"\n')
            python.chmod(0o700)
            log = folder / 'calls'
            env = dict(os.environ, PATH=str(folder) + ':/usr/bin:/bin', CALLS=str(log))
            result = subprocess.run(['/bin/sh', str(Path(__file__).parents[1] / 'restart-chain'), '--no-build'], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('release_build.py open', log.read_text())
            self.assertNotIn('daemon', log.read_text())
            self.assertNotIn('--args', log.read_text())

    def test_launch_scripts_activate_same_path_before_new_instance(self):
        folder = Path(__file__).parents[1]
        for name in ('restart-chain', 'native-install'):
            text = (folder / name).read_text()
            self.assertLess(text.index('lsappinfo find bundlepath='), text.index('open -n -a'), name)


class DiffInventoriesTests(unittest.TestCase):
    def test_stable(self):
        before = {'a': {'sha256': 'x'}, 'b/c': {'sha256': 'y'}}
        self.assertEqual(b._diff_inventories(before, dict(before)), [])

    def test_added_pyc(self):
        before = {'a': {'sha256': 'x'}}
        after = {'a': {'sha256': 'x'}, 'm/__pycache__/m.pyc': {'sha256': 'z'}}
        self.assertEqual(b._diff_inventories(before, after), ['m/__pycache__/m.pyc'])

    def test_modified(self):
        self.assertEqual(b._diff_inventories({'a': {'sha256': 'x'}}, {'a': {'sha256': 'changed'}}), ['a'])

    def test_removed(self):
        self.assertEqual(b._diff_inventories({'a': {'sha256': 'x'}, 'c': {'sha256': 'y'}}, {'a': {'sha256': 'x'}}), ['c'])


class MemoryProbeFlagsTests(unittest.TestCase):
    def test_orchestrator_memory_probe_is_isolated_no_bytecode(self):
        source = Path(orchestrator_memory.__file__).read_text()
        self.assertIn("[sys.executable, '-I', '-B', '-c', _REGISTRY_PROBE]", source)

    def test_coordinator_jobs_probe_is_isolated_no_bytecode(self):
        source = Path(coordinator_jobs.__file__).read_text()
        self.assertIn("[sys.executable, '-I', '-B', '-c', orchestrator_memory._REGISTRY_PROBE]", source)


class VerifyNoDriftTests(unittest.TestCase):
    def drift_fixture(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        app = Path(temporary.name).resolve() / 'Reprise.app'
        (app / 'Contents/Resources/runtime/bin').mkdir(parents=True)
        python = app / 'Contents/Resources/runtime/bin/python3'
        python.write_text('#!/bin/sh\necho \'{"status": "ok"}\'\n')
        python.chmod(python.stat().st_mode | stat.S_IXUSR)
        return app

    def test_accepts_stable_bundle(self):
        # metadata() exige un runtime réel épinglé : fixture avec metadata simulée,
        # le test couvre la comparaison d'inventaire avant/après probe.
        with patch.object(b.package_runtime, 'metadata', lambda app: {'fixture': True}):
            b.verify_no_drift(self.drift_fixture())

    def test_refuses_file_created_during_probe(self):
        app = self.drift_fixture()
        python = app / 'Contents/Resources/runtime/bin/python3'
        python.write_text('#!/bin/sh\necho x > "$0.pyc"\necho \'{"status": "ok"}\'\n')
        with patch.object(b.package_runtime, 'metadata', lambda app: {'fixture': True}):
            with self.assertRaisesRegex(ValueError, 'Dérive du bundle'):
                b.verify_no_drift(app)

    def test_probe_uses_bare_interpreter_without_protective_env(self):
        source = Path(b.__file__).read_text()
        self.assertIn("'-I', '-B', '-c', _DRIFT_PROBE", source)
        self.assertIn('assert sys.dont_write_bytecode', b._DRIFT_PROBE)
        probe_source = source.split('def _drift_probe')[1].split('def verify_no_drift')[0]
        self.assertNotIn('PYTHONDONTWRITEBYTECODE', probe_source)

    def test_inputs_include_packaged_docs_and_ignore_unlisted_docs(self):
        import package_helpers
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            source = repo / 'reprise'
            source.mkdir()
            packaged = repo / package_helpers.DOCS[0]
            packaged.parent.mkdir(parents=True)
            packaged.write_text('packaged doc')
            unlisted = repo / 'docs/design/untracked-doc.md'
            unlisted.parent.mkdir(parents=True)
            unlisted.write_text('design note v1')
            first = b.inputs(source)
            self.assertIn(package_helpers.DOCS[0], first)
            self.assertNotIn('docs/design/untracked-doc.md', first)
            unlisted.write_text('design note v2')
            self.assertEqual(b.identity(first), b.identity(b.inputs(source)))

    def test_verify_no_drift_returns_inventory_without_runtime_rehash(self):
        lock = json.loads(b.package_runtime.LOCK.read_text())
        machine = next(iter(lock['targets']))
        target = lock['targets'][machine]
        app = self.drift_fixture()
        runtime = app / 'Contents/Resources/runtime'
        py = runtime / 'bin/python3'
        manifest = {
            'format': 1,
            'provider': 'astral-sh/python-build-standalone',
            'release': lock['release'],
            'target': target['triple'],
            'archive_sha256': target['sha256'],
            'source_url': target['url'],
            'observed': {'version': lock['python_version'], 'machine': machine},
            'files': {'bin/python3': b.sha(py)},
        }
        (runtime / 'runtime-manifest.json').write_text(json.dumps(manifest))
        with patch.object(b.package_runtime.platform, 'machine', return_value=machine), \
             patch.object(b.package_runtime, 'inventory', side_effect=AssertionError('runtime inventory unexpected')):
            after = b.verify_no_drift(app)
        self.assertEqual(after['Contents/Resources/runtime/bin/python3']['sha256'], b.sha(py))

    def test_native_install_shell_syntax_is_valid(self):
        import subprocess
        result = subprocess.run(['/bin/sh', '-n', str(Path(__file__).parents[1] / 'native-install')],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
