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
            _, state = self._make_support(td, OLD, LATEST)
            # S'assurer que LATEST a un ctime >= OLD (créé en second).
            fake_rows = [
                (100, 1, 500, '/Applications/DeepSeek Harness.app/Contents/MacOS/DeepSeek Harness'),
                (101, 100, 400, f'/x/integration-releases/{LATEST}/Contents/Resources/helpers/reprise_gh_mcp.py --actor dsh-desktop --token {SECRET}'),
                (102, 100, 400, f'/x/integration-releases/{LATEST}/Contents/Resources/helpers/expert_mcp.py'),
                (200, 1, 800, '/Users/u/Applications/ReClaude.app/Contents/MacOS/Claude'),
                (201, 200, 700, f'/Users/u/Applications/ReClaude.app/Contents/Helpers/disclaimer --pgroup -- /x/integration-releases/{OLD}/Contents/Resources/helpers/claude_mcp.py'),
                (202, 201, 700, f'/x/integration-releases/{OLD}/Contents/Resources/helpers/claude_mcp.py'),
                (300, 1, 900, '/Applications/Antigravity.app/Contents/MacOS/Antigravity'),
                (301, 300, 800, '/Applications/Antigravity.app/Contents/Resources/bin/language_server'),
                (302, 301, 500, f'/x/integration-releases/{LATEST}/Contents/Resources/helpers/reprise_gh_mcp.py --actor antigravity'),
                (303, 301, 300, f'/x/integration-releases/{OLD}/Contents/Resources/helpers/expert_mcp.py --dsh-program /Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh'),
                (400, 1, 200, '/Users/u/Library/Application Support/Claude/claude-code-fixed/a/claude.app/Contents/MacOS/claude'),
                (401, 400, 150, f'/x/integration-releases/{LATEST}/Contents/Resources/helpers/expert_mcp.py --caller-backend claude-code'),
                (500, 1, 600, '/Users/u/Applications/ReChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'),
                (501, 500, 500, f'/x/integration-releases/{LATEST}/Contents/Resources/helpers/claude_mcp.py'),
                (600, 1, 100, '/Applications/Reprise.app/Contents/Resources/helpers/reprise service-run codexd'),
                (700, 1, 9999, '/Library/Frameworks/Python/Python /Users/u/Library/Application Support/Reprise/metaaid/metaaid.py'),
            ]
            report = cr.inspect(SOURCE, state=state, proc_runner=lambda: fake_rows)
            self.assertEqual(report['status'], 'ok')
            self.assertEqual(report['latest_release'], LATEST)
            self.assertEqual(report['releases_on_disk'], 2)
            self.assertEqual(report['stale_count'], 2)  # claude-desktop (stale) + antigravity (mixed)
            self.assertEqual(report['side_effects'], 'none')
            self.assertNotIn(SECRET, json.dumps(report))
            self.assertNotIn('--token', json.dumps(report))

            by_id = {item['id']: item for item in report['clients']}
            self.assertEqual(by_id['dsh']['status'], 'up_to_date')
            self.assertEqual(by_id['dsh']['process_count'], 2)
            self.assertEqual(by_id['dsh']['app_path'], '/Applications/DeepSeek Harness.app')
            self.assertTrue(by_id['dsh']['reloadable'])

            self.assertEqual(by_id['claude-desktop']['status'], 'stale')
            self.assertEqual(by_id['claude-desktop']['process_count'], 1)  # wrapper disclaimer exclu
            self.assertEqual(by_id['claude-desktop']['app_path'], '/Users/u/Applications/ReClaude.app')

            self.assertEqual(by_id['antigravity']['status'], 'mixed')
            self.assertEqual(by_id['antigravity']['releases_short'], [LATEST[:8], OLD[:8]])

            self.assertEqual(by_id['claude-code']['status'], 'up_to_date')
            self.assertFalse(by_id['claude-code']['reloadable'])
            self.assertIsNone(by_id['claude-code']['app_path'])

            self.assertEqual(by_id['codex']['status'], 'up_to_date')
            self.assertEqual(by_id['codex']['app_path'], '/Users/u/Applications/ReChatGPT.app')

            self.assertEqual(report['child_services'], [{'name': 'codexd', 'pid': 600, 'age_s': 100}])
            self.assertEqual(report['metaaid'], {'pid': 700, 'age_s': 9999, 'status': 'external'})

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

    def test_python39_syntax_and_packaging(self):
        for name in ('client_releases.py', 'tests/test_client_releases.py'):
            ast.parse((SOURCE / name).read_text(encoding='utf-8'), feature_version=(3, 9))
        self.assertIn('client_releases.py', package_helpers.ASSETS)


if __name__ == '__main__':
    unittest.main()
