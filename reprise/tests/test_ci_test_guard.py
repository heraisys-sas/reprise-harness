"""#547 : garde des sauts du job Linux parallèle, lue dans la sortie unittest -v."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ci_test  # noqa: E402
import reprise_verify  # noqa: E402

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


class SummaryTests(unittest.TestCase):
    FAILED = '\n'.join(['=' * 70, 'FAIL: test_x (test_a.A.test_x)', '-' * 70, 'Traceback', 'AssertionError: 1 != 2', '',
                        '-' * 70, 'Ran 3 tests in 0.1s', '', 'FAILED (failures=1, skipped=1)'])
    PASSED = '\n'.join(['-' * 70, 'Ran 5 tests in 0.2s', '', 'OK'])

    def test_reprise_verify_reads_all_shards_as_one_run(self):
        text = ci_test.unittest_summary([(0, 1, self.FAILED), (1, 0, self.PASSED), (2, 1, 'plantage')], 1, details=True)
        parsed = reprise_verify.parse_unittest(text + '\nÉchec des shards [0, 2]')
        self.assertEqual(parsed['counts'], {'tests': 8, 'failures': 1, 'errors': 1, 'skipped': 1})
        self.assertEqual([f['test'] for f in parsed['failures']], ['test_a.A.test_x', 'lot-2'])
        self.assertIn('AssertionError: 1 != 2', parsed['failures'][0]['lines'])

    def test_console_names_failures_without_traces(self):
        text = ci_test.unittest_summary([(0, 1, self.FAILED)], 1)
        self.assertIn('test_a.A.test_x', text)
        self.assertNotIn('AssertionError', text)
        self.assertIn('\nOK', ci_test.unittest_summary([(0, 0, self.PASSED)], 1))


if __name__ == '__main__':
    unittest.main()
