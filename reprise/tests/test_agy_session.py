"""#552 : agy sur clé Google AI Studio, réglages de session par projet sous ~/.reprise/settings/agy."""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agy_session
import antigravity_expert
import antigravity_integration
import runtime_paths

SECRET = 'AQ.test-secret-value-0123456789'


class AgySessionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.support = self.home / 'Library/Application Support/Reprise'
        env = mock.patch.dict(os.environ, {'REPRISE_SUPPORT': str(self.support)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('GEMINI_API_KEY', None)
        self.project_root = self.home / 'proj'
        (self.project_root / 'sub').mkdir(parents=True)
        self.worktree = self.home / 'proj/wt'
        self.worktree.mkdir()
        self.projects = [
            {'id': 'p-1', 'name': 'Projet', 'root_path': str(self.project_root),
             'source_repository': str(self.project_root), 'workspaces': {'agy': str(self.worktree)}},
        ]

    def test_key_is_saved_0600_and_never_returned(self):
        result = agy_session.save_key(SECRET)
        self.assertNotIn(SECRET, json.dumps(result))
        path = Path(result['path'])
        self.assertEqual(path, self.support / 'credentials/gemini-api-key.key')
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(agy_session.read_key(), SECRET)
        self.assertEqual(agy_session.key_status()['source'], 'file')
        path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, '0600'):
            agy_session.read_key()
        with self.assertRaises(ValueError):
            agy_session.save_key('deux mots')

    def test_status_flags_environment_key_for_migration(self):
        with mock.patch.dict(os.environ, {'GEMINI_API_KEY': SECRET}):
            status = agy_session.key_status()
        self.assertEqual(status['source'], 'environment')
        self.assertNotIn(SECRET, json.dumps(status))

    def test_route_prefers_managed_file_over_environment(self):
        agy_session.save_key(SECRET)
        with mock.patch.dict(os.environ, {'GEMINI_API_KEY': 'from-zshrc'}):
            self.assertEqual(antigravity_expert.read_ai_studio_key(), SECRET)
        # Environnement explicite (tests, appels contrôlés) : inchangé.
        self.assertEqual(antigravity_expert.read_ai_studio_key(env={'GEMINI_API_KEY': 'x'}), 'x')
        self.assertTrue(antigravity_integration.surface_status(self.home)['ai_studio_key_configured'])

    def test_settings_live_under_reprise_settings_agy(self):
        self.assertEqual(agy_session.settings_dir(self.home), self.home / '.reprise/settings/agy')
        self.assertEqual(runtime_paths.harness_settings_dir('codex', self.home), self.home / '.reprise/settings/codex')
        with self.assertRaises(ValueError):
            runtime_paths.harness_settings_dir('../x', self.home)

    def test_project_settings_whitelist_and_provider(self):
        project = agy_session.project_for(self.worktree / 'x', self.projects)
        self.assertEqual(project['id'], 'p-1')
        self.assertIsNone(agy_session.project_for(self.home / 'ailleurs', self.projects))
        path, doc = agy_session.session_settings(project, self.home)
        self.assertEqual(path, self.home / '.reprise/settings/agy/p-1.json')
        self.assertEqual(doc, {'model': agy_session.DEFAULT_MODEL, 'modelProvider': 'gemini'})
        path.write_text(json.dumps({'model': 'Gemini 3.8 Flash (Low)', 'modelProvider': 'oauth',
                                    'trustedWorkspaces': [str(self.project_root)], 'apiKey': SECRET}))
        _, doc = agy_session.session_settings(project, self.home)
        self.assertEqual(doc, {'model': 'Gemini 3.8 Flash (Low)', 'modelProvider': 'gemini'})
        text = path.read_text()
        self.assertNotIn(str(self.home), text)
        self.assertNotIn(SECRET, text)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        default_path, _ = agy_session.session_settings(None, self.home)
        self.assertEqual(default_path.name, '_default.json')

    def test_run_injects_key_and_settings_without_touching_global_settings(self):
        with mock.patch.object(agy_session, '_projects', return_value=self.projects), \
             mock.patch.object(agy_session, '_agy_program', return_value='/opt/agy'), \
             mock.patch.object(agy_session, 'settings_dir', return_value=self.home / '.reprise/settings/agy'):
            with self.assertRaisesRegex(ValueError, 'absente'):
                agy_session.run(self.home, self.project_root / 'sub')
            agy_session.save_key(SECRET)
            with mock.patch.object(os, 'execve') as execve:
                agy_session.run(self.home, self.project_root / 'sub', extra=['-p', 'ok'])
        program, argv, env = execve.call_args.args
        self.assertEqual(program, '/opt/agy')
        self.assertEqual(argv, ['/opt/agy', '--settings', str(self.home / '.reprise/settings/agy/p-1.json'), '-p', 'ok'])
        self.assertEqual(env['GEMINI_API_KEY'], SECRET)
        self.assertNotIn('AUTH_MODE_GEMINI_API_KEY', env)
        self.assertFalse((self.home / '.gemini').exists())

    def test_launcher_writes_private_command_outside_repo(self):
        with mock.patch.object(agy_session, '_projects', return_value=self.projects):
            result = agy_session.launcher(self.home, self.project_root, home=self.home)
        script = Path(result['path'])
        self.assertEqual(script.parent, self.home / '.reprise/settings/agy/launch')
        self.assertEqual(stat.S_IMODE(script.stat().st_mode), 0o700)
        body = script.read_text()
        self.assertIn('cd ', body)
        self.assertIn(' agy', body)
        self.assertNotIn(SECRET, body)
        self.assertEqual(result['project_id'], 'p-1')


if __name__ == '__main__':
    unittest.main()
