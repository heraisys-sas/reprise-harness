"""#581 : espace disque et nature APFS des copies (clone-inspect)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

import app_clones


class DiskFootprintTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Path(self.tmp.name) / 'X.app'
        (self.app / 'Contents').mkdir(parents=True)
        for name in ('a', 'b'):
            (self.app / 'Contents' / name).write_bytes(b'x' * 8192)
        os.symlink('a', self.app / 'Contents' / 'lien')

    def tearDown(self):
        self.tmp.cleanup()

    def allocated(self):
        return sum(os.lstat(self.app / 'Contents' / n).st_blocks * 512 for n in ('a', 'b'))

    def test_clone_counts_only_private_bytes(self):
        footprint = app_clones.disk_footprint(self.app, probe=lambda path: (0, True))
        self.assertEqual(footprint['apfs'], 'clone')
        self.assertEqual(footprint['files'], 2)  # le lien symbolique est ignoré
        self.assertEqual(footprint['private_bytes'], 0)
        self.assertEqual(footprint['shared_bytes'], self.allocated())

    def test_full_copy_and_resigned_clone(self):
        copy = app_clones.disk_footprint(self.app, probe=lambda path: (10**9, False))
        self.assertEqual(copy['apfs'], 'copy')
        self.assertEqual(copy['private_bytes'], self.allocated())  # borné à l'alloué
        partial = app_clones.disk_footprint(self.app, probe=lambda path: (0, path.endswith('a')))
        self.assertEqual(partial['apfs'], 'clone')  # fichiers réécrits par la signature

    def test_unmeasurable_volume_is_unknown_and_counts_everything(self):
        footprint = app_clones.disk_footprint(self.app, probe=lambda path: None)
        self.assertEqual(footprint['apfs'], 'unknown')
        self.assertEqual(footprint['private_bytes'], self.allocated())

    def test_missing_app_has_no_footprint(self):
        self.assertIsNone(app_clones.disk_footprint(Path(self.tmp.name) / 'absente.app'))

    def test_with_disk_adds_present_clones_and_extra_copies(self):
        specs = {'re': {'target': self.app}, 'gone': {'target': Path(self.tmp.name) / 'no.app'}}
        state = {'re': {'present': True}, 'gone': {'present': False}}
        out = app_clones.with_disk(state, specs=specs, extra={'meta': self.app})
        self.assertIn('disk', out['re'])
        self.assertNotIn('disk', out['gone'])
        self.assertEqual(out['meta']['disk']['files'], 2)

    @unittest.skipUnless(sys.platform == 'darwin', 'getattrlist : macOS')
    def test_real_probe_reads_private_size_of_a_plain_file(self):
        probe = app_clones._private_size_probe()
        self.assertIsNotNone(probe)
        measured = probe(str(self.app / 'Contents' / 'a'))
        if measured is not None:  # volume non APFS : attribut absent
            self.assertGreaterEqual(measured[0], 0)


if __name__ == '__main__':
    unittest.main()
