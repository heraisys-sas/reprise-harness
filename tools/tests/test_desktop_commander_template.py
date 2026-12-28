"""Modèle public du connecteur Desktop Commander en micro-VM : isolation et absence de donnée locale."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / 'docs/templates/reprise-desktop-commander-container.json'

MODULE = ROOT / 'deploy/ansible/roles/reprise_desktop_commander/library/reprise_desktop_commander.py'
spec = importlib.util.spec_from_file_location('reprise_desktop_commander', MODULE)
step = importlib.util.module_from_spec(spec)
# La CI n'installe pas Ansible pour ces tests : seul le nom importé est remplacé.
BASIC = types.SimpleNamespace(AnsibleModule=None)
with patch.dict(sys.modules, {'ansible': types.ModuleType('ansible'), 'ansible.module_utils': types.ModuleType('ansible.module_utils'),
                              'ansible.module_utils.basic': BASIC}):
    spec.loader.exec_module(step)


class DesktopCommanderTemplateTests(unittest.TestCase):
    def test_template_is_isolated_pinned_and_generic(self):
        text = TEMPLATE.read_text(encoding='utf-8')
        servers = json.loads(text)['mcpServers']
        self.assertEqual(list(servers), ['reprise-desktop-commander-container'])
        args = servers['reprise-desktop-commander-container']['args']
        self.assertEqual(args[args.index('--network') + 1], 'none')
        self.assertEqual(args[args.index('--cap-drop') + 1], 'ALL')
        self.assertEqual([args[i + 1] for i, arg in enumerate(args) if arg == '--mount'],
                         ['type=bind,source=/CHEMIN/DU/WORKSPACE,target=/workspace'])
        self.assertRegex(args[-1], r'@sha256:[0-9a-f]{64}$')
        self.assertNotIn('/Users/', text)


class DesktopCommanderDeployTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.work = self.home / 'work'; self.work.mkdir()
        self.config = self.home / 'Library/Application Support/Claude/claude_desktop_config.json'
        self.config.parent.mkdir(parents=True)
        self.write({'other': {'command': 'keep'}})
        self.calls = []
        present = patch.object(step, 'CONTAINER', sys.executable); present.start(); self.addCleanup(present.stop)

    def write(self, servers):
        self.config.write_text(json.dumps({'theme': 'dark', 'mcpServers': servers}))

    def install(self, probe=lambda entry: {'name': 'desktop-commander'}, **kw):
        return step.install(str(ROOT), home=self.home, prepare=self.calls.append, probe=probe,
                            **dict({'workspace': str(self.work)}, **kw))

    def test_install_backs_up_keeps_the_rest_and_is_idempotent(self):
        before = self.config.read_bytes()
        done = self.install()
        value = json.loads(self.config.read_text())
        self.assertEqual((done['status'], done['changed'], value['theme']), ('installed', True, 'dark'))
        self.assertEqual(value['mcpServers'], {'other': {'command': 'keep'}, step.NAME: step.render(ROOT, str(self.work))})
        self.assertEqual(Path(done['backup']).read_bytes(), before)
        self.assertRegex(self.calls[0], '@sha256:')
        self.assertEqual((self.install()['status'], len(self.calls)), ('present', 1))

    def test_failed_probe_or_check_mode_changes_nothing(self):
        before = self.config.read_bytes()
        def broken(entry):
            raise ValueError('muet')
        with self.assertRaises(ValueError):
            self.install(probe=broken)
        self.assertEqual(self.install(check=True)['status'], 'planned')
        self.assertEqual(self.config.read_bytes(), before)

    def test_existing_connectors_are_kept(self):
        same = step.render(ROOT, str(self.work))
        self.write({'desktop-commander-isole': same})
        self.assertEqual(self.install()['status'], 'kept')
        self.write({step.NAME: {'command': 'custom'}})
        self.assertEqual(self.install()['status'], 'kept')
        self.assertEqual(self.install(replace=True)['status'], 'installed')

    def test_missing_prerequisites_skip_and_gh_workspace_is_the_default(self):
        self.assertEqual(self.install(workspace='')['status'], 'skipped')
        managed = self.home / 'Library/Application Support/Reprise/claude-integration/managed.json'
        managed.parent.mkdir(parents=True)
        managed.write_text(json.dumps({'format': 1, 'gh_workspace': str(self.work)}))
        self.assertEqual(self.install(workspace='')['workspace'], str(self.work))
        with patch.object(step, 'CONTAINER', '/absent/container'):
            self.assertEqual(self.install()['status'], 'skipped')


class AnsibleModuleTests(unittest.TestCase):
    def test_modules_use_the_shebang_ansible_replaces(self):
        # ansible-core 2.21 cherche un programme nommé « /usr/bin/env python3 » et échoue.
        modules = sorted((ROOT / 'deploy/ansible').glob('**/library/*.py'))
        self.assertTrue(modules)
        for module in modules:
            self.assertEqual(module.read_text(encoding='utf-8').split('\n', 1)[0], '#!/usr/bin/python', module.name)


if __name__ == '__main__':
    unittest.main()
