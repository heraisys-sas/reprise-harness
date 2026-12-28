"""Tests ciblés : native_build_cache.prune_cache (invalide, éviction, CLI, désactivé)."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import native_build_cache as cache
import native_contract

FIXTURES = Path(__file__).parent / 'fixtures/app_intents'


class PruneTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / 'src'
        (self.root / 'swift').mkdir(parents=True)
        for name in ('Native.swift', 'Embedding.swift', 'FoundationExplain.swift', 'Vault.swift', 'Presence.swift', 'RelayKey.swift'):
            (self.root / 'swift' / name).write_text(f'// {name}\n', encoding='utf-8')
        for script in ('app_intents_build.py', 'native_contract.py', 'native_build_cache.py', 'native-install'):
            (self.root / script).write_text(f'# {script}\n', encoding='utf-8')
        self.plist = self.base / 'Info.plist'
        self.plist.write_text('<plist/>', encoding='utf-8')
        self.cache_dir = self.base / 'native-cache'

    def _app(self, folder):
        app = self.base / folder
        macos = app / 'Contents/MacOS'
        macos.mkdir(parents=True)
        for name in native_contract.BINARIES:
            (macos / name).write_bytes(f'binary-{name}'.encode())
            (macos / name).chmod(0o755)
        meta = app / 'Contents/Resources/Metadata.appintents'
        meta.mkdir(parents=True)
        shutil.copy(FIXTURES / 'root.ssu.yaml', meta / 'root.ssu.yaml')
        shutil.copy(FIXTURES / 'extract.actionsdata', meta / 'extract.actionsdata')
        return app

    def _key(self, seed):
        (self.root / 'swift/Native.swift').write_text(f'// {seed}\n', encoding='utf-8')
        with patch.object(cache.subprocess, 'check_output', return_value='Apple Swift version 6.2\n'):
            return cache.compute_key(self.root, self.plist, 'arm64-apple-macosx26.0', '26.0',
                                     [self.root / 'swift/Native.swift'])

    def _store_two(self):
        keys = []
        for seed, folder in (('a', 'A.app'), ('b', 'B.app')):
            key = self._key(seed)
            self.assertTrue(cache.store(key, self._app(folder), cache_dir=self.cache_dir))
            keys.append(key)
            time.sleep(0.02)
        return keys

    def test_prune_evicts_oldest_and_keeps_newest_restorable(self):
        old, new = self._store_two()
        out = cache.prune_cache(cache_dir=self.cache_dir, max_entries=1, max_bytes=10 ** 9)
        self.assertEqual(out['evicted'], [old])
        self.assertEqual(out['kept'], [new])
        self.assertFalse((self.cache_dir / old).exists())
        self.assertTrue(cache.restore(new, self.base / 'R.app', cache_dir=self.cache_dir))

    def test_prune_removes_corrupted_and_stage_leftovers(self):
        old, new = self._store_two()
        (self.cache_dir / old / 'MacOS/Vault').write_bytes(b'corrupted')
        (self.cache_dir / '.stage-orphelin').mkdir()
        (self.cache_dir / '.stage-orphelin' / 'x').write_text('x')
        out = cache.prune_cache(cache_dir=self.cache_dir, max_entries=10, max_bytes=10 ** 9)
        self.assertEqual(out['invalid_removed'], [old])
        self.assertIn('.stage-orphelin', out['removed'])
        self.assertEqual(out['kept'], [new])

    def test_prune_symlink_entry_unlinked_not_followed(self):
        _old, new = self._store_two()
        outside = self.base / 'outside'
        outside.mkdir()
        (outside / 'keep').write_text('keep')
        link = self.cache_dir / 'lien'
        link.symlink_to(outside, target_is_directory=True)
        out = cache.prune_cache(cache_dir=self.cache_dir, max_entries=10, max_bytes=10 ** 9)
        self.assertIn('lien', out['invalid_removed'])
        self.assertFalse(link.exists() or link.is_symlink())
        self.assertTrue((outside / 'keep').exists())

    def test_prune_disabled_and_cli(self):
        with patch.dict(os.environ, {'REPRISE_NATIVE_CACHE': 'off'}):
            self.assertEqual(cache.prune_cache(cache_dir=False)['reason'], 'disabled')
        old, _new = self._store_two()
        self.assertEqual(cache.main(['prune', '--cache-dir', str(self.cache_dir), '--max-entries', '1']), 0)
        self.assertFalse((self.cache_dir / old).exists())


if __name__ == '__main__':
    unittest.main()
