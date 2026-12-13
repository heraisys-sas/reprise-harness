"""Tests ciblés : découpe policy_shadow / policy_shadow_journal (ré-export, journal borné)."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import policy_shadow
import policy_shadow_journal as journal


class JournalSplitTests(unittest.TestCase):
    def test_reexport_identity_and_names(self):
        self.assertIs(policy_shadow.append, journal.append)
        self.assertIs(policy_shadow.read_journal, journal.read_journal)
        self.assertIs(policy_shadow.journal_path, journal.journal_path)
        self.assertEqual(policy_shadow.JOURNAL_NAME, journal.JOURNAL_NAME)
        self.assertEqual(policy_shadow.MAX_JOURNAL_BYTES, journal.MAX_JOURNAL_BYTES)

    def test_journal_bounded_and_mode_0600_via_reexport(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            for i in range(50):
                policy_shadow.append(state, {'ts': i, 'agree': True, 'pad': 'x' * 200}, max_bytes=4096)
            path = policy_shadow.journal_path(state)
            self.assertLessEqual(path.stat().st_size, 4096)
            self.assertTrue(path.with_name(path.name + '.1').exists())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual([e['ts'] for e in policy_shadow.read_journal(state)][-1], 49)


if __name__ == '__main__':
    unittest.main()
