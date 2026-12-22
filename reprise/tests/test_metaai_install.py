"""Tests d'installation de metaaid (#333) : copie des modules et plist vers service_dir."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_loader(
    'metaai_install',
    importlib.machinery.SourceFileLoader('metaai_install', str(ROOT / 'metaai-install.py')),
)
metaai_install = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(metaai_install)


class MetaaiInstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / 'home'
        self.home.mkdir()
        self.service_dir = self.home / 'Library/Application Support/Reprise/metaaid'
        self.config_path = self.home / 'Library/Application Support/Reprise/connections/metaai.json'
        self.log_dir = self.home / 'Library/Logs/reprise'
        patchers = (
            patch.dict(os.environ, {'HOME': str(self.home)}),
            patch.object(metaai_install, 'DEFAULT_SERVICE_DIR', self.service_dir),
            patch.object(metaai_install, 'DEFAULT_CONFIG', self.config_path),
            patch.object(metaai_install, 'LOG_DIR', self.log_dir),
        )
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_install_deploys_modules_and_points_plist_to_service_dir(self):
        result = metaai_install.install(
            service_dir=self.service_dir,
            config_path=self.config_path,
            force=False,
        )
        self.assertTrue(result['changed'])
        self.assertEqual(result['deployed']['copied'], list(metaai_install.MODULES))
        for name in metaai_install.MODULES:
            deployed = self.service_dir / name
            self.assertTrue(deployed.is_file(), name)
            self.assertEqual(deployed.read_bytes(), (ROOT / name).read_bytes())

        plist_path = Path(result['plist'])
        self.assertEqual(plist_path, self.home / 'Library/LaunchAgents' / metaai_install.PLIST_NAME)
        plist_data = plistlib.loads(plist_path.read_bytes())
        self.assertEqual(plist_data['Label'], metaai_install.LABEL)
        self.assertEqual(plist_data['ProgramArguments'], [sys.executable, str(self.service_dir / 'metaaid.py')])
        self.assertEqual(plist_data['ProgramArguments'][1], str(self.service_dir / 'metaaid.py'))
        self.assertNotEqual(plist_data['ProgramArguments'][1], str(ROOT / 'metaaid.py'))
        self.assertEqual(plist_data['StandardOutPath'], str(self.log_dir / 'metaaid.log'))
        self.assertTrue(self.config_path.is_file())

    def test_install_refuses_without_force_and_preserves_config_with_force(self):
        metaai_install.install(service_dir=self.service_dir, config_path=self.config_path, force=False)
        custom = {'bridge_root': '~/custom-bridge', 'taskstore': '~/custom.sqlite'}
        self.config_path.write_text(json.dumps(custom), encoding='utf-8')

        with self.assertRaises(FileExistsError):
            metaai_install.install(service_dir=self.service_dir, config_path=self.config_path, force=False)

        # Même si service_dir est vide, un plist existant reste refusé sans --force.
        for name in metaai_install.MODULES:
            (self.service_dir / name).unlink()
        with self.assertRaises(FileExistsError):
            metaai_install.install(service_dir=self.service_dir, config_path=self.config_path, force=False)

        forced = metaai_install.install(service_dir=self.service_dir, config_path=self.config_path, force=True)
        self.assertFalse(forced['connection']['changed'])
        self.assertEqual(json.loads(self.config_path.read_text(encoding='utf-8')), custom)

    def test_plist_settings_refuses_daemon_outside_service_dir_or_outside_home(self):
        # Daemon pointant vers un checkout/worktree hors service_dir
        with self.assertRaises(ValueError):
            metaai_install.plist_settings(
                daemon=ROOT / 'metaaid.py',
                service_dir=self.service_dir,
                log_dir=self.log_dir,
            )

        # Daemon hors $HOME et hors service_dir
        with self.assertRaises(ValueError):
            metaai_install.plist_settings(
                daemon=Path('/tmp/metaaid.py'),
                service_dir=self.service_dir,
                log_dir=self.log_dir,
            )

        # service_dir hors $HOME (même si daemon == service_dir / 'metaaid.py')
        outside_service = Path('/tmp/outside-reprise-metaaid')
        with self.assertRaises(ValueError):
            metaai_install.plist_settings(
                daemon=outside_service / 'metaaid.py',
                service_dir=outside_service,
                log_dir=self.log_dir,
            )

        # log_dir hors $HOME
        with self.assertRaises(ValueError):
            metaai_install.plist_settings(
                daemon=self.service_dir / 'metaaid.py',
                service_dir=self.service_dir,
                log_dir=Path('/tmp/outside-reprise-logs'),
            )

    def test_modules_ship_every_local_import(self):
        import ast
        reprise_dir = metaai_install.SOURCE
        local = {path.stem for path in reprise_dir.glob('*.py')}
        seen, stack = set(), [Path(name).stem for name in metaai_install.MODULES]
        while stack:
            mod = stack.pop()
            if mod in seen:
                continue
            seen.add(mod)
            tree = ast.parse((reprise_dir / (mod + '.py')).read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    stack += [a.name.split('.')[0] for a in node.names if a.name.split('.')[0] in local]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    name = node.module.split('.')[0]
                    if name in local:
                        stack.append(name)
        missing = sorted(mod + '.py' for mod in seen - {Path(name).stem for name in metaai_install.MODULES})
        self.assertEqual(missing, [], f'modules locaux manquants dans metaai-install.MODULES : {missing}')


if __name__ == '__main__':
    unittest.main()
