"""Tests ciblés : filesystem_guards (atomicité, mode 0600, dossier 0700, lien)."""
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import filesystem_guards as guards


class FilesystemGuardsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()

    def test_atomic_write_is_0600_and_replaces(self):
        target = self.base / 'out.txt'
        target.write_bytes(b'ancien')
        guards.atomic_write_0600(target, b'nouveau')
        self.assertEqual(target.read_bytes(), b'nouveau')
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        leftovers = [p.name for p in self.base.iterdir() if p.name.startswith('.out.txt.')]
        self.assertEqual(leftovers, [])

    def test_atomic_write_failure_leaves_original_and_no_temp(self):
        target = self.base / 'out.txt'
        target.write_bytes(b'ancien')
        with self.assertRaises(TypeError):
            guards.atomic_write_0600(target, 'pas des bytes')
        self.assertEqual(target.read_bytes(), b'ancien')
        self.assertEqual([p.name for p in self.base.iterdir()], ['out.txt'])

    def test_ensure_dir_0700_creates_and_refuses_symlink(self):
        path = self.base / 'run'
        self.assertEqual(guards.ensure_dir_0700(path), path)
        self.assertEqual(path.stat().st_mode & 0o777, 0o700)
        link = self.base / 'lien'
        link.symlink_to(path, target_is_directory=True)
        with self.assertRaises(guards.FilesystemGuardError):
            guards.ensure_dir_0700(link)

    def test_refuse_symlink_chain(self):
        real = self.base / 'real'
        real.mkdir()
        link = self.base / 'lien'
        link.symlink_to(real, target_is_directory=True)
        with self.assertRaises(guards.FilesystemGuardError):
            guards.refuse_symlink_chain(link / 'f.txt', self.base)
        self.assertIsNone(guards.refuse_symlink_chain(real / 'f.txt', self.base))


if __name__ == '__main__':
    unittest.main()
