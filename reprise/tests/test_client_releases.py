"""#865 : inspection lecture seule des releases actives des clients MCP."""
import ast
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import client_releases as cr
import package_helpers

LATEST = 'a' * 64
OLD = 'b' * 64
SECRET = 'ghp_' + 'A1b2C3d4' * 5


class ClientReleasesTests(unittest.TestCase):
    def _make_support(self, td, *hashes):
        support = Path(td)
        base = support / 'integration-releases'
        for idx, h in enumerate(hashes):
            if idx:
                time.sleep(0.02)
            d = base / h
            d.mkdir(parents=True)
        state = support / 'state'
        state.mkdir()
        return support, state

    def test_groups_clients_detects_stale_mixed_and_strips_raw_commands(self):
        with tempfile.TemporaryDirectory() as td:
            support, state = self._make_support(td, OLD, LATEST)
            apps_dir = support / 'Applications'
            apps_dir.mkdir()
            bundle_ids = {
                'DeepSeek Harness.app': 'com.deepseek.dsh',
                'ReClaude.app': 'com.anthropic.claudefordesktop.reprise',
                'Antigravity.app': 'com.google.antigravity',
                'ReChatGPT.app': 'com.reprise.rechatgpt',
            }
            for app_name in bundle_ids:
                (apps_dir / app_name).mkdir()
            fake_rows = [
                (100, 1, 500, f'{apps_dir}/DeepSeek Harness.app/Contents/MacOS/DeepSeek Harness'),
                (101, 100, 400, f'/x/integration-releases/{LATEST}/Contents/Resources/helpers/reprise_gh_mcp.py --actor dsh-desktop --token {SECRET}'),
                (102, 100, 400, f'/x/integration-releases/{LATEST}/Contents/Resources/helpers/expert_mcp.py'),
                (200, 1, 800, f'{apps_dir}/ReClaude.app/Contents/MacOS/Claude'),
                (201, 200, 700, f'{apps_dir}/ReClaude.app/Contents/Helpers/disclaimer --pgroup -- /x/integration-releases/{OLD}/Contents/Resources/helpers/claude_mcp.py'),
                (202, 201, 700, f'/x/integration-releases/{OLD}/Contents/Resources/helpers/claude_mcp.py'),
                (300, 1, 900, f'{apps_dir}/Antigravity.app/Contents/MacOS/Antigravity'),
                (301, 300, 800, f'{apps_dir}/Antigravity.app/Contents/Resources/bin/language_server'),
                (302, 301, 500, f'/x/integration-releases/{LATEST}/Contents/Resources/helpers/reprise_gh_mcp.py --actor antigravity'),
                (303, 301, 300, f'/x/integration-releases/{OLD}/Contents/Resources/helpers/expert_mcp.py --dsh-program /Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh'),
                (400, 1, 200, '/Users/u/Library/Application Support/Claude/claude-code-fixed/a/claude.app/Contents/MacOS/claude'),
                (401, 400, 150, f'/x/integration-releases/{LATEST}/Contents/Resources/helpers/expert_mcp.py --caller-backend claude-code'),
                (500, 1, 600, f'{apps_dir}/ReChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'),
                (501, 500, 500, f'/x/integration-releases/{LATEST}/Contents/Resources/helpers/claude_mcp.py'),
                (600, 1, 100, '/Applications/Reprise.app/Contents/Resources/helpers/reprise service-run codexd'),
                (700, 1, 9999, '/Library/Frameworks/Python/Python /Users/u/Library/Application Support/Reprise/metaaid/metaaid.py'),
            ]
            report = cr.inspect(
                SOURCE, state=state, proc_runner=lambda: fake_rows,
                allowed_roots=(apps_dir.resolve(),),
                bundle_reader=lambda path: bundle_ids.get(Path(path).name),
            )
            self.assertEqual(report['status'], 'ok')
            self.assertEqual(report['latest_release'], LATEST)
            self.assertEqual(report['releases_on_disk'], 2)
            self.assertEqual(report['stale_count'], 2)  # claude-desktop (stale) + antigravity (mixed)
            self.assertEqual(report['unknown_count'], 0)
            self.assertEqual(report['side_effects'], 'none')
            self.assertNotIn(SECRET, json.dumps(report))
            self.assertNotIn('--token', json.dumps(report))

            by_id = {item['id']: item for item in report['clients']}
            self.assertEqual(by_id['dsh']['status'], 'up_to_date')
            self.assertEqual(by_id['dsh']['process_count'], 2)
            self.assertEqual(by_id['dsh']['app_path'], str((apps_dir / 'DeepSeek Harness.app').resolve()))
            self.assertEqual(by_id['dsh']['bundle_id'], 'com.deepseek.dsh')
            self.assertTrue(by_id['dsh']['reloadable'])

            self.assertEqual(by_id['claude-desktop']['status'], 'stale')
            self.assertEqual(by_id['claude-desktop']['process_count'], 1)  # wrapper disclaimer exclu
            self.assertEqual(by_id['claude-desktop']['app_path'], str((apps_dir / 'ReClaude.app').resolve()))

            self.assertEqual(by_id['antigravity']['status'], 'mixed')
            self.assertEqual(by_id['antigravity']['releases_short'], [LATEST[:8], OLD[:8]])

            self.assertEqual(by_id['claude-code']['status'], 'up_to_date')
            self.assertFalse(by_id['claude-code']['reloadable'])
            self.assertIsNone(by_id['claude-code']['app_path'])

            self.assertEqual(by_id['codex']['status'], 'up_to_date')
            self.assertEqual(by_id['codex']['app_path'], str((apps_dir / 'ReChatGPT.app').resolve()))

            self.assertEqual(report['child_services'], [{'name': 'codexd', 'pid': 600, 'age_s': 100}])
            self.assertEqual(report['metaaid'], {'pid': 700, 'age_s': 9999, 'status': 'external'})

    def test_refuses_fake_tmp_symlink_or_wrong_bundle_id(self):
        with tempfile.TemporaryDirectory() as td:
            support, state = self._make_support(td, OLD)
            apps_dir = support / 'Applications'
            tmp_dir = support / 'tmp'
            apps_dir.mkdir()
            tmp_dir.mkdir()
            fake = tmp_dir / 'Claude.app'
            fake.mkdir()
            real = apps_dir / 'RealTarget.app'
            real.mkdir()
            sym = apps_dir / 'Claude.app'
            sym.symlink_to(real, target_is_directory=True)
            wrong = apps_dir / 'Antigravity.app'
            wrong.mkdir()

            rows = [
                (10, 1, 50, f'{fake}/Contents/MacOS/Claude'),
                (11, 10, 40, f'/x/integration-releases/{OLD}/Contents/Resources/helpers/claude_mcp.py'),
                (20, 1, 50, f'{sym}/Contents/MacOS/Claude'),
                (21, 20, 40, f'/x/integration-releases/{OLD}/Contents/Resources/helpers/claude_mcp.py'),
                (30, 1, 50, f'{wrong}/Contents/MacOS/Antigravity'),
                (31, 30, 40, f'/x/integration-releases/{OLD}/Contents/Resources/helpers/expert_mcp.py'),
            ]
            report = cr.inspect(
                SOURCE, state=state, proc_runner=lambda: rows,
                allowed_roots=(apps_dir.resolve(),),
                bundle_reader=lambda path: 'com.evil.impostor',
            )
            for client in report['clients']:
                self.assertFalse(client['reloadable'])
                self.assertIsNone(client['app_path'])
                self.assertIsNone(client['bundle_id'])

    def test_no_releases_dir_returns_unknown_status(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / 'state'
            state.mkdir()
            rows = [(10, 1, 50, f'/x/integration-releases/{OLD}/Contents/Resources/helpers/expert_mcp.py')]
            report = cr.inspect(SOURCE, state=state, proc_runner=lambda: rows)
            self.assertIsNone(report['latest_release'])
            self.assertEqual(report['clients'][0]['id'], 'unknown')
            self.assertEqual(report['clients'][0]['status'], 'unknown')
            self.assertEqual(report['stale_count'], 0)
            self.assertEqual(report['unknown_count'], 1)

    def test_python39_syntax_and_packaging(self):
        for name in ('client_releases.py', 'tests/test_client_releases.py'):
            ast.parse((SOURCE / name).read_text(encoding='utf-8'), feature_version=(3, 9))
        self.assertIn('client_releases.py', package_helpers.ASSETS)


if __name__ == '__main__':
    unittest.main()
