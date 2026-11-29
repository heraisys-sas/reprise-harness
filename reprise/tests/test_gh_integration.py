"""Sélection et entrée reprise-gh (#270 lot 4a), sans registre ni client."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gh_integration as gh


class SelectionTests(unittest.TestCase):
    def test_omission_preserves_installed_choice_and_removal_never_reenables(self):
        installed = {'status': 'installed', 'gh': {'access': 'write'}}
        self.assertEqual(gh.selected(installed), {'access': 'write'})
        self.assertEqual(gh.selected(installed, 'read'), {'access': 'read'})
        self.assertEqual(gh.selected(installed, 'write', action='remove'), {'access': 'off'})
        removed = {'status': 'removed', 'gh': {'access': 'write'}}
        self.assertEqual(gh.selected(removed), {'access': 'off'})
        self.assertEqual(gh.selected(None), {'access': 'off'})
        self.assertEqual(gh.selected(removed, 'write'), {'access': 'write'})
        self.assertFalse(gh.managed(None, None))
        self.assertTrue(gh.managed(None, 'off'))
        self.assertTrue(gh.managed({'gh': {'access': 'off'}}, None))

    def test_invalid_selection_and_reserved_metaai(self):
        with self.assertRaises(ValueError):
            gh.selected(None, 'admin')
        with self.assertRaises(ValueError):
            gh.selected({'status': 'installed', 'gh': {'access': 'write', 'token': 'x'}})
        with self.assertRaises(ValueError):
            gh.selected(None, 'write', actor=gh.METAAI_ACTOR)
        self.assertEqual(gh.selected(None, 'read', actor=gh.METAAI_ACTOR), {'access': 'read'})
        with self.assertRaises(ValueError):
            gh.entry('/r', '/s', {'access': 'write'}, gh.METAAI_ACTOR)

    def test_actor_labels_and_common_dsh_harness(self):
        self.assertEqual(gh.dsh_actor('desktop'), 'dsh-desktop')
        self.assertEqual(gh.harness_of('dsh-desktop'), 'dsh')
        self.assertEqual(gh.harness_of('dsh-other'), 'dsh')
        self.assertEqual(gh.harness_of('claude-desktop'), 'claude-desktop')
        gh.dsh_actor('p' * 60)
        with self.assertRaises(ValueError):
            gh.dsh_actor('p' * 61)

    def test_exact_entries(self):
        self.assertIsNone(gh.entry('/rel', '/S', {'access': 'off'}, 'dsh-desktop'))
        base = ['-E', '-s', '-B', '/rel/Contents/Resources/helpers/reprise_gh_mcp.py', '--actor', 'dsh-desktop',
                '--registry', '/S/gh-actors.sqlite', '--policy', '/S/gh-policy.json', '--audit', '/S/gh-audit.jsonl']
        self.assertEqual(gh.entry('/rel', '/S', {'access': 'read'}, 'dsh-desktop'),
                         {'command': '/rel/Contents/Resources/runtime/bin/python3', 'args': base})
        self.assertEqual(gh.entry('/rel', '/S', {'access': 'write'}, 'dsh-desktop'),
                         {'command': '/rel/Contents/Resources/runtime/bin/python3',
                          'args': base + ['--token-file', '/S/gh-tokens/dsh-desktop.token', '--allow-write']})


if __name__ == '__main__':
    unittest.main()
