"""Deterministic shard partition of the test modules: exhaustive, no duplicate."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import ci_test


class ShardPartitionTests(unittest.TestCase):
    def test_partition_exhaustive_no_duplicate(self):
        shards = ci_test.partition_modules(4)
        modules = list(ci_test.discover_module_weights())
        self.assertEqual(len(shards), 4)
        seen = [module for shard in shards for module in shard]
        self.assertEqual(sorted(seen), sorted(modules))
        self.assertEqual(len(seen), len(set(seen)))
        self.assertTrue(all(shard for shard in shards))

    def test_partition_deterministic(self):
        self.assertEqual(ci_test.partition_modules(4), ci_test.partition_modules(4))

    def test_explicit_ci_runtime_archive_is_verified_and_cached(self):
        import package_runtime
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / 'runtime.tar.gz'
            archive.write_bytes(b'synthetic archive')
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            lock = root / 'lock.json'
            lock.write_text(json.dumps({'targets': {'arm64': {'sha256': digest}}}))
            calls = []

            def fake_extract(source, destination):
                calls.append(source)
                binary = destination / 'python/bin/python3'
                binary.parent.mkdir(parents=True)
                binary.write_text('#!/bin/sh\nexit 0\n')
                binary.chmod(0o700)

            with patch.dict(os.environ, {'REPRISE_TEST_RUNTIME_ARCHIVE': str(archive)}), \
                 patch.object(ci_test, 'LOCK', lock), \
                 patch.object(ci_test, 'INTERP_CACHE', root / 'cache'), \
                 patch.object(ci_test.platform, 'machine', return_value='arm64'), \
                 patch.object(package_runtime, 'safe_extract', side_effect=fake_extract):
                first = ci_test.pinned_interpreter()
                self.assertEqual(first[0], str(root / 'cache' / f'interp-{digest[:12]}' / 'python/bin/python3'))
                self.assertEqual(first[1], {'REPRISE_TEST_RUNTIME_ARCHIVE': str(archive.resolve())})
                self.assertEqual(ci_test.pinned_interpreter(), first)
                self.assertEqual(calls, [archive.resolve()])
                archive.write_bytes(b'tampered')
                with self.assertRaises(ValueError):
                    ci_test.pinned_interpreter()

    def test_shard_uses_selected_interpreter_not_runner_python(self):
        with patch.object(ci_test, 'partition_modules', return_value=[['test_fixture']]), \
             patch.object(ci_test, 'pinned_interpreter',
                          return_value=('/pinned/python3', {'REPRISE_TEST_RUNTIME_ARCHIVE': '/fixture.tar.gz'})), \
             patch.object(ci_test.subprocess, 'run',
                          return_value=subprocess.CompletedProcess([], 0)) as run, \
             patch.object(sys, 'argv', ['ci_test.py', '--shard-index', '0', '--shard-count', '1']):
            self.assertEqual(ci_test.main(), 0)
        self.assertEqual(run.call_args.args[0][:3], ['/pinned/python3', '-B', '-m'])
        self.assertEqual(run.call_args.kwargs['env']['REPRISE_TEST_RUNTIME_ARCHIVE'], '/fixture.tar.gz')

    def test_temp_home_fits_unix_socket_limit_under_long_tmpdir(self):
        import runtime_paths
        import tempfile
        long_tmpdir = '/var/folders/1y/dm3zvkt57h13bgrxyf6308w40000gn/T/extra-nested-tmpdir'
        sandboxed = os.environ.get('REPRISE_VERIFY') == '1'  # seul le TMPDIR de Reprise y est inscriptible
        with patch.dict(os.environ, {} if sandboxed else {'TMPDIR': long_tmpdir}), \
             patch.object(tempfile, 'tempdir', None), \
             ci_test._temp_home() as home:
            if os.path.isdir('/tmp') and not sandboxed:
                self.assertTrue(home.startswith('/tmp/reprise-test-home-'))
            runtime_paths.check_socket_path(Path(home) / runtime_paths.QUICK_APPLY_SOCKET_REL)

    def test_unimportable_module_aborts_discovery(self):
        # A module failing to import yields a _FailedTest whose class module is
        # 'unittest.loader': partitioning it would silently drop the broken file
        # and later shards could report green without ever running it.
        import tempfile
        with tempfile.TemporaryDirectory() as temp:
            broken = Path(temp) / 'test_broken_import.py'
            broken.write_text('import nonexistent_module_for_shard_guard\n')
            with self.assertRaises(SystemExit) as caught:
                ci_test.discover_module_weights(tests_dir=Path(temp))
            message = str(caught.exception)
            self.assertIn('test_broken_import', message)
            self.assertIn('nonexistent_module_for_shard_guard', message)


if __name__ == '__main__':
    unittest.main()


class MacosSelectionTests(unittest.TestCase):
    """#286 : le job Linux saute ce que le job macOS par push rejoue."""

    def write(self, root, name, text):
        (root / name).write_text(text)

    def test_selection_covers_capability_and_darwin_skips(self):
        selected = ci_test.macos_modules()
        self.assertIn('test_siri_inbox_store', selected)  # support_portability
        self.assertIn('test_composer_core_swift', selected)    # saut Darwin
        self.assertNotIn('test_quota_knowledge', selected)  # aucun saut conditionnel
        self.assertLess(len(selected), len(ci_test.discover_module_weights()))

    def test_guard_refuses_skip_outside_selection(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(sys, 'path', [directory, *sys.path]):
            root = Path(directory)
            self.write(root, 'helper_skip.py', 'import unittest\ndef skip():\n    raise unittest.SkipTest("hidden")\n')
            self.write(root, 'test_hidden_skip.py', 'import unittest, helper_skip\n'
                       'class T(unittest.TestCase):\n    def test_x(self):\n        helper_skip.skip()\n')
            with open(os.devnull, 'w') as sink, patch('sys.stdout', sink), patch('sys.stderr', sink):
                self.assertEqual(ci_test.run_guarded(root, stream=sink), 1)

    def test_guard_accepts_declared_skip_including_setupclass(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(sys, 'path', [directory, *sys.path]):
            root = Path(directory)
            self.write(root, 'test_declared_skip.py', 'import unittest\n'
                       'class T(unittest.TestCase):\n    @classmethod\n    def setUpClass(cls):\n'
                       '        raise unittest.SkipTest("macOS")\n    def test_x(self):\n        pass\n')
            with open(os.devnull, 'w') as sink, patch('sys.stdout', sink), patch('sys.stderr', sink):
                self.assertEqual(ci_test.run_guarded(root, stream=sink), 0)

    def test_skipped_subtest_is_attributed_to_its_module(self):
        class Case(unittest.TestCase):
            def test_x(self):
                pass
        case = Case('test_x')
        subtest = unittest.case._SubTest(case, 'message', {'compressed': True})
        self.assertEqual(ci_test.skipped_module(subtest), __name__)


class DurationWeightedPartitionTests(unittest.TestCase):
    """#423 : répartition selon la durée mesurée par module, estimation signalée."""

    def fixture(self, root, counts):
        for name, tests in counts.items():
            body = ''.join(f'    def test_{i}(self):\n        pass\n' for i in range(tests))
            (root / f'{name}.py').write_text(f'import unittest\nclass T(unittest.TestCase):\n{body}')

    def durations(self, root, modules):
        path = root / 'durations.json'
        path.write_text(json.dumps({'version': 1, 'modules': modules}))
        return path

    def test_slow_module_gets_its_own_shard(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            names = {'test_zz423_slow': 1, 'test_zz423_a': 5, 'test_zz423_b': 5, 'test_zz423_c': 5}
            self.fixture(root, names)
            path = self.durations(root, {'test_zz423_slow': 60, 'test_zz423_a': 5,
                                         'test_zz423_b': 5, 'test_zz423_c': 5})
            by_count = ci_test.partition_modules(2, tests_dir=root, durations_path=root / 'absent.json')
            by_time = ci_test.partition_modules(2, tests_dir=root, durations_path=path)
        self.assertNotIn(['test_zz423_slow'], by_count)
        self.assertIn(['test_zz423_slow'], by_time)

    def test_missing_file_keeps_count_weighting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root, {'test_zz423_d': 3, 'test_zz423_e': 1})
            costs, estimated = ci_test.module_costs(root, root / 'absent.json')
        self.assertEqual(costs, {'test_zz423_d': 3, 'test_zz423_e': 1})
        self.assertEqual(estimated, [])

    def test_unmeasured_module_is_estimated_listed_and_still_assigned(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root, {'test_zz423_f': 2, 'test_zz423_g': 4, 'test_zz423_new': 3})
            path = self.durations(root, {'test_zz423_f': 2, 'test_zz423_g': 8, 'test_zz423_gone': 99})
            costs, estimated = ci_test.module_costs(root, path)
            shards = ci_test.partition_modules(2, tests_dir=root, durations_path=path)
        self.assertEqual(estimated, ['test_zz423_new'])
        self.assertEqual(costs['test_zz423_new'], 6.0)  # 3 tests x médiane 2 s/test
        self.assertNotIn('test_zz423_gone', costs)
        self.assertEqual(sorted(m for shard in shards for m in shard),
                         ['test_zz423_f', 'test_zz423_g', 'test_zz423_new'])

    def test_malformed_durations_abort(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for text in ('{', '{"modules": {"test_x": "lent"}}', '{"modules": {"test_x": -1}}', '[]'):
                (root / 'bad.json').write_text(text)
                with self.subTest(text=text), self.assertRaises(SystemExit):
                    ci_test.load_durations(root / 'bad.json')

    def test_record_writes_measured_durations(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'durations.json'
            with patch.object(ci_test, 'discover_module_weights', return_value={'test_a': 1, 'test_b': 2}), \
                 patch.object(ci_test.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')), \
                 open(os.devnull, 'w') as sink, patch('sys.stdout', sink):
                self.assertEqual(ci_test.record_durations(2, '/pinned/python3', {}, path=target), 0)
            modules = ci_test.load_durations(target)
        self.assertEqual(sorted(modules), ['test_a', 'test_b'])

    def test_record_refuses_to_write_after_a_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'durations.json'
            with patch.object(ci_test, 'discover_module_weights', return_value={'test_a': 1}), \
                 patch.object(ci_test.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, 'FAILED', '')), \
                 open(os.devnull, 'w') as sink, patch('sys.stdout', sink):
                self.assertEqual(ci_test.record_durations(1, '/pinned/python3', {}, path=target), 1)
            self.assertFalse(target.exists())

    def test_committed_durations_file_is_valid(self):
        self.assertTrue(ci_test.load_durations())
