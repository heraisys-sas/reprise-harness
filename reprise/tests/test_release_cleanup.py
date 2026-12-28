"""Anciennes releases d'intégration : dossiers et processus factices, rien hors du dossier temporaire."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import integration_kit
import release_cleanup as cleanup
from support_sandbox import requires_ps

OLD, OTHER, NEW = 'a' * 64, 'b' * 64, 'c' * 64
HOUR = 3600
DSH = '/Applications/DeepSeek Harness.app/Contents/MacOS/DeepSeek Harness'


class ReleaseCleanupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.addCleanup(integration_kit._restore_directory_writes, self.home)
        environment = patch.dict(os.environ)
        environment.start();self.addCleanup(environment.stop)
        os.environ.pop('DSH_HOME', None)
        self.support = self.home / 'Library/Application Support/Reprise'
        self.state = self.support / 'state'
        self.state.mkdir(parents=True)
        self.base = self.support / 'integration-releases'
        self.running = [(5, '/sbin/launchd')]
        self.now = 1_000_000
        for name in (OLD, OTHER, NEW):
            self.release(name)

    def release(self, name):
        helpers = self.base / name / 'Contents/Resources/helpers'
        helpers.mkdir(parents=True)
        (helpers / 'expert_mcp.py').write_text('')
        for folder in (helpers, helpers.parent, helpers.parent.parent, self.base / name):
            folder.chmod(0o500)
        time.sleep(0.02)  # dates de publication distinctes

    def write(self, relative, text):
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def run_at(self, hours, **kwargs):
        return cleanup.run(self.state, self.home, now=self.now + hours * HOUR,
                           list_processes=lambda: self.running, **kwargs)

    def names(self):
        return sorted(p.name for p in self.base.iterdir())

    def test_only_the_latest_release_remains(self):
        self.assertEqual(self.run_at(0)['removed'], [])  # d'abord constater, puis supprimer
        self.assertEqual(self.names(), [OLD, OTHER, NEW])
        self.assertEqual(self.run_at(1)['removed'], [OLD, OTHER])
        self.assertEqual(self.names(), [NEW])
        record = json.loads((self.support / 'maintenance/release-cleanup/state.json').read_text())
        self.assertEqual([row['release'] for row in record['removed']], [OLD, OTHER])
        self.assertEqual(self.run_at(9)['removed'], [])

    def test_configured_release_survives_even_when_yaml_folds_its_path(self):
        config = self.write('.dsh/profiles/desktop/cordis.patch.yml',
                            'args:\n  - "/x/integration-releases/%s\\\n      %s/Contents"\n' % (OLD[:40], OLD[40:]))
        self.run_at(0)
        result = self.run_at(5)
        self.assertEqual(self.names(), [OLD, NEW])
        self.assertIn({'release': OLD, 'reason': 'citée par ' + str(config)}, result['kept'])
        config.write_text('[]\n')
        self.run_at(6)
        self.assertEqual(self.names(), [OLD, NEW])  # le délai part de la fin de la citation
        self.run_at(7)
        self.assertEqual(self.names(), [NEW])

    def test_every_managed_client_configuration_is_read(self):
        for relative in ('.codex/config.toml', '.claude.json', 'Library/LaunchAgents/local.agent-reprise.plist',
                         'Library/Application Support/Claude/claude_desktop_config.json',
                         '.gemini/config/plugins/reprise-harness/hooks/hooks.json',
                         'Library/Application Support/Reprise/codex-integration/managed.json'):
            with self.subTest(relative):
                text = json.dumps({'mcpServers': {'r': {'command': '/x/%s/bin/python3' % OLD}}})
                path = self.write(relative, text)
                self.assertIn(OLD, cleanup.referenced(self.home, self.support))
                path.unlink()

    def test_history_and_closed_records_do_not_keep_a_release(self):
        self.write('.claude.json', json.dumps({'projects': {'/p': {'history': ['ls ' + OLD], 'mcpServers': {'x': OTHER}}}}))
        self.write('Library/Application Support/Reprise/claude-integration/managed.json',
                   json.dumps({'status': 'removed', 'release': '/x/' + OLD}))
        self.assertEqual(set(cleanup.referenced(self.home, self.support)), {OTHER})

    def test_running_release_is_kept_until_its_process_ends(self):
        self.running = [(9 * HOUR, '/x/%s/Contents/Resources/runtime/bin/python3 -B expert_mcp.py' % OLD)]
        self.run_at(0)
        self.assertEqual(self.run_at(2)['removed'], [OTHER])
        self.running = [(5, '/sbin/launchd')]
        self.assertEqual(self.run_at(3)['removed'], [OLD])

    def test_application_left_open_keeps_the_releases_until_restarted(self):
        self.running = [(HOUR, DSH)]
        self.run_at(0)
        self.running = [(49 * HOUR, DSH)]
        self.assertEqual(self.run_at(48)['removed'], [])
        self.running = [(60, DSH)]  # rouverte : elle a lu la nouvelle configuration
        self.assertEqual(self.run_at(49)['removed'], [OLD, OTHER])

    def test_client_detection(self):
        for command in (DSH, '/Applications/Claude.app/Contents/MacOS/Claude', 'claude --resume x',
                        '/Users/x/.local/bin/claude', 'node /opt/homebrew/bin/codex app-server', '/Users/x/.local/bin/agy'):
            self.assertTrue(cleanup.CLIENT.search(command), command)
        for command in ('/usr/bin/python3 x.py --project-root /Users/x/workspaces/claude', '/bin/zsh -l',
                        '/Applications/Reprise.app/Contents/MacOS/Reprise'):
            self.assertFalse(cleanup.CLIENT.search(command), command)

    def test_uncertainty_removes_nothing(self):
        self.run_at(0)
        def unavailable():
            raise ValueError('Liste des processus indisponible.')
        self.assertEqual(cleanup.run(self.state, self.home, now=self.now + 9 * HOUR, list_processes=unavailable)['status'], 'kept')
        with patch.object(cleanup, 'referenced', side_effect=PermissionError('config')):
            self.assertEqual(self.run_at(9)['status'], 'kept')
        self.assertEqual(self.names(), [OLD, OTHER, NEW])

    def test_update_in_progress_and_interval_defer_the_pass(self):
        import harness_integration
        with harness_integration.locked(self.support / 'maintenance/updates'):
            self.assertEqual(self.run_at(0)['status'], 'busy')
        self.assertEqual(self.run_at(0, every=HOUR)['status'], 'done')
        self.assertEqual(self.run_at(0.5, every=HOUR)['status'], 'waiting')
        self.assertEqual(self.run_at(1, every=HOUR)['removed'], [OLD, OTHER])

    def test_batch_continues_on_the_next_tick(self):
        self.run_at(0)
        with patch.object(cleanup, 'BATCH', 1):
            self.assertEqual(self.run_at(1, every=HOUR)['remaining'], 1)
            self.assertEqual(self.run_at(1.02, every=HOUR)['removed'], [OTHER])

    def test_preview_writes_nothing(self):
        self.run_at(0)
        before = integration_kit.tree_files(self.home)
        self.assertEqual(self.run_at(2, apply=False)['removable'], [OLD, OTHER])
        self.assertEqual(integration_kit.tree_files(self.home), before)

    def test_unknown_entries_and_links_are_never_touched(self):
        outside = self.home / 'outside'
        outside.mkdir()
        (self.base / ('d' * 64)).symlink_to(outside)
        (self.base / 'notes').mkdir()
        (self.base / (cleanup.REMOVING + 'e' * 64)).mkdir()  # suppression interrompue : reprise
        self.run_at(0);self.run_at(2)
        self.assertEqual(self.names(), [NEW, 'd' * 64, 'notes'])
        self.assertTrue(outside.is_dir())

    def test_missing_folder_is_not_created(self):
        state = self.home / 'autre/state'
        self.assertEqual(cleanup.run(state, self.home), {'status': 'absent'})
        self.assertFalse(state.parent.exists())

    def test_process_list_parsing(self):
        output = '   00:05 /sbin/launchd\n 1-02:03:04 %s\n' % DSH
        done = types.SimpleNamespace(returncode=0, stdout=output)
        self.assertEqual(cleanup.processes(lambda *a, **k: done), [(5, '/sbin/launchd'), (93784, DSH)])
        with self.assertRaises(ValueError):
            cleanup.processes(lambda *a, **k: types.SimpleNamespace(returncode=1, stdout=''))

    @requires_ps
    def test_real_process_list_is_read(self):
        self.assertTrue(cleanup.processes())


if __name__ == '__main__':
    unittest.main()
