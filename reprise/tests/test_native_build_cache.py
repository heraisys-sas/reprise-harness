"""Portable unit tests for native_build_cache (key determinism, restore/store, tampering)."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import native_build_cache as cache
import native_contract

FIXTURES = Path(__file__).parent / 'fixtures/app_intents'


class NativeBuildCacheTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / 'src'
        (self.root / 'swift').mkdir(parents=True)
        for name in ('Native.swift', 'Embedding.swift', 'FoundationExplain.swift', 'Vault.swift', 'Presence.swift'):
            (self.root / 'swift' / name).write_text(f'// {name}\n', encoding='utf-8')
        for script in ('app_intents_build.py', 'native_contract.py', 'native_build_cache.py', 'native-install'):
            (self.root / script).write_text(f'# {script}\n', encoding='utf-8')
        self.plist = self.base / 'Info.plist'
        self.plist.write_text('<plist/>', encoding='utf-8')

    def _app_fixture(self, folder_name='Built.app'):
        app = self.base / folder_name
        macos = app / 'Contents/MacOS'
        macos.mkdir(parents=True)
        for name in native_contract.BINARIES:
            binary = macos / name
            binary.write_bytes(f'binary-{name}'.encode('utf-8'))
            binary.chmod(0o755)
        metadata = app / 'Contents/Resources/Metadata.appintents'
        metadata.mkdir(parents=True)
        shutil.copy(FIXTURES / 'root.ssu.yaml', metadata / 'root.ssu.yaml')
        shutil.copy(FIXTURES / 'extract.actionsdata', metadata / 'extract.actionsdata')
        return app

    def test_compute_key_changes_when_native_install_changes(self):
        sources = [self.root / 'swift/Native.swift']
        with patch.object(cache.subprocess, 'check_output', return_value='Apple Swift version 6.2\n'):
            baseline = cache.compute_key(self.root, self.plist, 'arm64-apple-macosx26.0', '26.0', sources)
            (self.root / 'native-install').write_text('# native-install changed\n', encoding='utf-8')
            changed = cache.compute_key(self.root, self.plist, 'arm64-apple-macosx26.0', '26.0', sources)
        self.assertNotEqual(baseline, changed)

    def test_compute_key_is_deterministic_and_sensitive_to_inputs(self):
        sources = [self.root / 'swift/Native.swift']
        with patch.object(cache.subprocess, 'check_output', return_value='Apple Swift version 6.2\n'):
            baseline = cache.compute_key(self.root, self.plist, 'arm64-apple-macosx26.0', '26.0', sources)
            self.assertEqual(
                baseline,
                cache.compute_key(self.root, self.plist, 'arm64-apple-macosx26.0', '26.0', sources),
            )
            self.assertNotEqual(
                baseline,
                cache.compute_key(self.root, self.plist, 'arm64-apple-macosx26.0', '26.1', sources),
            )
            with patch.dict(os.environ, {'REPRISE_SIGNING_IDENTITY': 'Developer ID'}):
                self.assertNotEqual(
                    baseline,
                    cache.compute_key(self.root, self.plist, 'arm64-apple-macosx26.0', '26.0', sources),
                )
            (self.root / 'swift/Vault.swift').write_text('// changed\n', encoding='utf-8')
            self.assertNotEqual(
                baseline,
                cache.compute_key(self.root, self.plist, 'arm64-apple-macosx26.0', '26.0', sources),
            )

    def test_store_restore_and_reject_corruption_or_disabled_cache(self):
        sources = [self.root / 'swift/Native.swift']
        with patch.object(cache.subprocess, 'check_output', return_value='Apple Swift version 6.2\n'):
            key = cache.compute_key(self.root, self.plist, 'arm64-apple-macosx26.0', '26.0', sources)
        built = self._app_fixture('Built.app')
        cache_dir = self.base / 'native-cache'

        self.assertTrue(cache.store(key, built, cache_dir=cache_dir))

        restored = self.base / 'Restored.app'
        self.assertTrue(cache.restore(key, restored, cache_dir=cache_dir))
        for name in native_contract.BINARIES:
            target = restored / 'Contents/MacOS' / name
            self.assertEqual(target.read_bytes(), (built / 'Contents/MacOS' / name).read_bytes())
            self.assertTrue(os.access(target, os.X_OK))
        self.assertEqual(native_contract.check_app_intents(restored)['training_phrases'], 8)

        # Tampering with a cached binary rejects restore cleanly.
        vault = cache_dir / key / 'MacOS/Vault'
        vault.write_bytes(b'corrupted')
        self.assertFalse(cache.restore(key, self.base / 'Rejected.app', cache_dir=cache_dir))

        with patch.dict(os.environ, {'REPRISE_NATIVE_CACHE': 'off'}):
            self.assertFalse(cache.store(key, built))
            self.assertFalse(cache.restore(key, self.base / 'Disabled.app'))


if __name__ == '__main__':
    unittest.main()
