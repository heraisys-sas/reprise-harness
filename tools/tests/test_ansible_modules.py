"""Regression tests for deploy/ansible custom Python modules (#788)."""
import importlib.util
import inspect
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'reprise'))


def _load_ansible_module(rel_path, name):
    path = ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    basic = types.SimpleNamespace(AnsibleModule=None)
    stubs = {
        'ansible': types.ModuleType('ansible'),
        'ansible.module_utils': types.ModuleType('ansible.module_utils'),
        'ansible.module_utils.basic': basic,
    }
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(mod)
    return mod


class AnsibleModulesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.integration_mod = _load_ansible_module(
            'deploy/ansible/roles/reprise_integrations/library/reprise_integration.py',
            'reprise_integration_ansible',
        )
        cls.verify_mod = _load_ansible_module(
            'deploy/ansible/roles/reprise_verify/library/reprise_verify.py',
            'reprise_verify_ansible',
        )
        cls.bundle_mod = _load_ansible_module(
            'deploy/ansible/library/reprise_bundle.py',
            'reprise_bundle_ansible',
        )

    def test_real_integration_verify_signatures_match_ansible_modules(self):
        import antigravity_integration
        import claude_code_integration
        import claude_integration
        import harness_integration

        self.assertIn('project', inspect.signature(claude_integration.verify).parameters)
        self.assertIn('project', inspect.signature(harness_integration.verify).parameters)
        cc_params = inspect.signature(claude_code_integration.verify).parameters
        self.assertIn('workspace', cc_params)
        self.assertNotIn('project_root', cc_params)
        self.assertIn('project_root', inspect.signature(antigravity_integration.verify).parameters)

    def test_reprise_integration_claude_code_unpacks_tuple_and_respects_check_mode(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            managed = home / 'managed'
            fake_cc = types.SimpleNamespace(
                paths=lambda h: (Path(h), managed),
                metadata=lambda m: {'workspace': '/ws', 'project_root': '/proj'},
                plan=lambda helpers, h, ws, project_root=None, action='install': (
                    calls.append(('plan', ws, project_root)) or {'workspace': ws, 'changed': True}
                ),
                apply=lambda helpers, p: calls.append(('apply', p['workspace'])) or {'status': 'completed'},
                verify=lambda helpers, h, workspace=None: (
                    calls.append(('verify', workspace)) or {'status': 'verified', 'findings': ['not_connected']}
                ),
            )
            with patch.dict(sys.modules, {'claude_code_integration': fake_cc}), \
                 patch('pathlib.Path.home', return_value=home):
                planned = self.integration_mod.run('/helpers', 'claude-code', '/fallback', '', 'desktop', check_mode=True)
                self.assertEqual(planned['apply'], 'planned')
                self.assertEqual(planned['verify'], 'skipped')
                self.assertEqual([c[0] for c in calls], ['plan'])

                calls.clear()
                applied = self.integration_mod.run('/helpers', 'claude-code', '/fallback', '', 'desktop', check_mode=False)
                self.assertEqual(applied['verify'], 'verified')
                self.assertEqual(applied['findings'], ['not_connected'])
                self.assertEqual(calls, [('plan', '/ws', '/proj'), ('apply', '/ws'), ('verify', '/ws')])

    def test_reprise_verify_uses_workspace_for_claude_code_and_flags_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            ok = {'status': 'verified', 'findings': []}
            fake_claude = types.SimpleNamespace(verify=lambda helpers, h, project=None: ok)
            fake_harness = types.SimpleNamespace(verify=lambda dsh, profile, root=None, project=None: ok)
            fake_cc = types.SimpleNamespace(
                paths=lambda h: (Path(h), Path(h) / 'cc'),
                metadata=lambda m: {'workspace': '/cc-ws'},
                verify=lambda helpers, h, workspace=None: (
                    {'status': 'verified', 'findings': ['modified']} if workspace == '/cc-ws' else {'status': 'wrong'}
                ),
            )
            fake_agy = types.SimpleNamespace(
                paths=lambda h: {'managed': Path(h) / 'agy'},
                metadata=lambda m: {'project_root': '/agy-proj'},
                verify=lambda helpers, h, project_root=None: ok,
            )
            with patch.dict(sys.modules, {
                'claude_integration': fake_claude,
                'harness_integration': fake_harness,
                'claude_code_integration': fake_cc,
                'antigravity_integration': fake_agy,
            }):
                statuses, findings, bad = self.verify_mod.probe('/helpers', home, '/proj', '/hproj', 'desktop')
            self.assertEqual(statuses['claude-code'], 'verified')
            self.assertEqual(findings, {'claude-code': ['modified']})
            self.assertEqual(bad, ['claude-code'])

    def test_reprise_bundle_selects_newest_or_exact_release_sha(self):
        with tempfile.TemporaryDirectory() as tmp:
            builds = Path(tmp)
            old_app = builds / 'aaaa111' / 'Reprise.app'
            new_app = builds / 'bbbb222' / 'Reprise.app'
            for app in (old_app, new_app):
                (app / 'Contents').mkdir(parents=True)
            os.utime(old_app, (100, 100))
            os.utime(new_app, (200, 200))
            self.assertEqual(self.bundle_mod.find_bundle(str(builds)), str(new_app))
            self.assertEqual(self.bundle_mod.find_bundle(str(builds), release_sha='aaaa111'), str(old_app))
            self.assertIsNone(self.bundle_mod.find_bundle(str(builds), release_sha='cccc333'))
            with self.assertRaises(ValueError):
                self.bundle_mod.find_bundle(str(builds), release_sha='../escape')

    def test_group_vars_integrations_default_includes_claude_code(self):
        text = (ROOT / 'deploy/ansible/inventory/group_vars/all.yml').read_text(encoding='utf-8')
        for item in ('claude', 'harness', 'claude-code', 'antigravity'):
            self.assertIn(f'  - {item}', text)


if __name__ == '__main__':
    unittest.main()
