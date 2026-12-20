"""#547 : garde des sauts du job Linux parallèle, lue dans la sortie unittest -v."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ci_test  # noqa: E402

OUTPUT = """test_a (test_mac.MacTests.test_a) ... skipped 'macOS seulement'
test_b (test_linux.LinuxTests.test_b) ... ok
test_c (test_other.OtherTests.test_c) ... skipped 'binaire absent'
test_d (test_other.OtherTests.test_d) (case=1) ... skipped 'binaire absent'
"""


class StraySkipTests(unittest.TestCase):
    def test_skips_outside_macos_selection_are_reported_once(self):
        self.assertEqual(ci_test.stray_skips(OUTPUT, {'test_mac'}), ['test_other: binaire absent'])

    def test_no_stray_when_every_skip_is_selected(self):
        self.assertEqual(ci_test.stray_skips(OUTPUT, {'test_mac', 'test_other'}), [])


if __name__ == '__main__':
    unittest.main()
