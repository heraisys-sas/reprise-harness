"""#324 : reconnaissance seule des connecteurs reprise-memory hérités."""
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import memory_integration
from memory_integration import active, legacy, legacy_entry, retirement

PROJECT = '67e17924-f8a5-4144-a239-71625f618c4d'
SCOPE = '8c1143de-b8f4-4fd5-b1a4-88edafc159e5'


class LegacyTests(unittest.TestCase):
    def test_no_new_selection_api(self):
        for name in ('selected', 'validate_binding', 'entry', 'probe'):
            self.assertFalse(hasattr(memory_integration, name), name)

    def test_legacy_selection_only_for_installed_manifest(self):
        self.assertEqual(legacy(None), {'access': 'off', 'project_id': None, 'scope_id': None})
        old = {'status': 'installed', 'memory': {'access': 'write', 'project_id': PROJECT}}
        self.assertEqual(legacy(old), {'access': 'write', 'project_id': PROJECT, 'scope_id': None})
        self.assertTrue(active(old))
        self.assertFalse(active(dict(old, status='removed')))
        with self.assertRaises(ValueError):
            legacy({'status': 'installed', 'memory': {'access': 'admin', 'project_id': PROJECT}})

    def test_retirement_describes_removal_without_data_loss(self):
        self.assertIsNone(retirement(None))
        old = {'status': 'installed', 'memory': {'access': 'read', 'project_id': PROJECT}}
        described = retirement(old)
        self.assertEqual(described['connector'], 'reprise-memory')
        self.assertEqual(described['previous_access'], 'read')
        self.assertEqual(described['action'], 'remove')
        self.assertIn('memory-inspect', described['data'])
        self.assertEqual(retirement(None, present=True)['previous_access'], 'unknown')

    def test_legacy_entry_matches_previous_writer(self):
        memory = {'access': 'write', 'project_id': PROJECT, 'scope_id': SCOPE}
        args = legacy_entry('/release', '/state', memory, 'reader')['args']
        self.assertTrue(args[3].endswith('helpers/reprise_memory_mcp.py'))
        self.assertEqual(args[args.index('--scope-id') + 1], SCOPE)
        self.assertIn('--allow-write', args)
        self.assertNotIn('--allow-write', legacy_entry('/release', '/state', dict(memory, access='read'), 'reader')['args'])
        self.assertIsNone(legacy_entry('/release', '/state', dict(memory, access='off'), 'reader'))
