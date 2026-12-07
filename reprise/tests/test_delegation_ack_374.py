"""#374 : messages d'acquittance nommant l'état réel et l'action permise."""
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import delegation_store


class AcknowledgeMessages374(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.store = delegation_store.Store(self.db, 'scope')

    def test_non_boolean_acknowledge_names_received_type(self):
        with self.assertRaisesRegex(ValueError, r'JSON boolean \(true/false\), received str'):
            delegation_store.validate_lookup({'request_key': 'k', 'acknowledge': 'true'})

    def test_indeterminate_receipt_names_state_and_reconcile(self):
        self.store.begin('k374', {'question': 'q'})
        self.assertEqual(self.store.lookup({'request_key': 'k374'})['state'], 'indeterminate')
        with self.assertRaisesRegex(ValueError, r'^cannot_acknowledge: state=indeterminate, permitted=reconcile$'):
            self.store.lookup({'request_key': 'k374', 'acknowledge': True})


if __name__ == '__main__':
    unittest.main()
