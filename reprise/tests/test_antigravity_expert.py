"""#341 Lot 4 : routes antigravity-app (OAuth) et antigravity-cli (AI Studio Gratuit · Non privé)."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import antigravity_expert as ag_expert
import backend_registry
import expert_mcp
import expert_router
import policy_facts
import quota_knowledge
import setup_check

FAKE_AGY = '''#!/usr/bin/env python3
import json, os, sys
if len(sys.argv) >= 2 and sys.argv[1] == "acp" and "--help" in sys.argv:
    print("Usage: agy acp [flags]\\n  --stdio  --sandbox  --process-per-session  --gemini-dir")
    sys.exit(0)
if any("QUOTA_429_TRIGGER" in arg for arg in sys.argv):
    sys.stderr.write(\'{"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": [{"retryDelay": "45s"}]}}\\n\')
    sys.exit(1)
# Comme le vrai agy (#540, essai du 15/12) : flag inconnu et clé de --settings inconnue refusés.
KNOWN = {"--mode", "--output-format", "--sandbox", "--disable-slash-commands", "--settings", "--model",
         "--effort", "--resume", "-p"}
for arg in sys.argv[1:]:
    if arg.startswith("-") and arg not in KNOWN:
        sys.stderr.write("flags provided but not defined: " + arg.lstrip("-") + "\\n")
        sys.exit(2)
if "--settings" in sys.argv:
    doc = json.load(open(sys.argv[sys.argv.index("--settings") + 1]))
    unknown = set(doc) - {"model", "modelProvider"}
    if unknown:
        sys.stderr.write("Error: --settings: unknown setting " + json.dumps(sorted(unknown)[0]) + "\\n")
        sys.exit(1)
# Le HOME isolé empêche agy de charger les plugins globaux (dont le connecteur Reprise).
if not os.environ.get("HOME", "").endswith("isolated-gemini"):
    sys.stderr.write("HOME_NOT_ISOLATED\\n")
    sys.exit(2)
if os.environ.get("ANTIGRAVITY_CSRF_TOKEN") or not os.environ.get("GEMINI_API_KEY"):
    sys.stderr.write("ENV_ISOLATION_FAILURE\\n")
    sys.exit(2)
sid = "ag-cli-thread-1"
for i, arg in enumerate(sys.argv):
    if arg == "--resume" and i + 1 < len(sys.argv):
        sid = sys.argv[i + 1]
print(json.dumps({"type": "assistant", "session_id": sid, "text": "Reponse AI Studio (" + sid + ")"}))
print(json.dumps({"type": "result", "session_id": sid, "result": "Reponse AI Studio (" + sid + ")", "usage": {"total_tokens": 42}}))
'''


class AntigravityExpertTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.project = self.base / 'proj'
        self.project.mkdir()
        self.state = self.base / 'state'
        self.home = self.base / 'home'
        self.home.mkdir()
        self.cli_home = self.base / 'isolated-gemini'
        self.key_file = self.base / 'ai-studio.key'
        self.key_file.write_text('AIzaSy-test-key-0123456789\n', encoding='utf-8')
        self.key_file.chmod(0o600)
        self.agy = self.base / 'bin/agy'
        self.agy.parent.mkdir(parents=True)
        self.agy.write_text(FAKE_AGY, encoding='utf-8')
        self.agy.chmod(0o755)
        self.app = self.base / 'Antigravity.app'
        (self.app / 'Contents').mkdir(parents=True)

    def _bridge(self, **kw):
        defaults = dict(
            allowed_tools=['reprise_backends', 'reprise_experts_list', 'reprise_delegate', 'reprise_followup'],
            antigravity_app=str(self.app),
            antigravity_cli_program=str(self.agy),
            antigravity_cli_home=str(self.cli_home),
            antigravity_key_file=str(self.key_file),
            automatic_fallback_enabled=False,
        )
        defaults.update(kw)
        bridge = expert_mcp.Bridge(self.project, {}, str(self.state), **defaults)
        self.addCleanup(bridge.db.close)
        return bridge

    def test_preflight_blocks_oauth_overlap_and_open_key_file(self):
        with patch.object(Path, 'home', return_value=self.home):
            err, _ = ag_expert.preflight_cli(str(self.agy), str(self.home / '.gemini/antigravity'),
                                              key_file=str(self.key_file), home=self.home)
        self.assertEqual(err['status'], 'engine_unavailable')
        self.assertIn('OAuth', err['reason'])

        self.key_file.chmod(0o644)
        err_perm, _ = ag_expert.preflight_cli(str(self.agy), str(self.cli_home),
                                               key_file=str(self.key_file), home=self.home)
        self.assertEqual(err_perm['status'], 'auth_required')
        self.assertIn('0600', err_perm['reason'])

    def test_cli_route_isolated_env_privacy_gate_and_followup(self):
        bridge = self._bridge()
        backends = {b['id']: b for b in bridge.call('reprise_backends', {})['backends']}
        self.assertEqual(backends['antigravity-cli']['privacy'], 'non_private')
        self.assertEqual(backends['antigravity-cli']['privacy_label'], 'Gratuit · Non privé')
        self.assertIs(backends['antigravity-cli']['auto_route'], False)
        self.assertTrue(backends['antigravity-cli']['acp_supported'])
        # #540 : route par défaut Gemini 4 Hydrogen, effort medium (décision opérateur 15/12).
        self.assertEqual(backends['antigravity-cli']['models'], ['Gemini 4 Hydrogen (Medium)'])
        self.assertEqual(backends['antigravity-cli']['default_route'], {'model': 'Gemini 4 Hydrogen (Medium)', 'effort': 'medium'})
        self.assertEqual(backends['antigravity-app']['privacy'], 'standard')

        # Without allow_non_private, antigravity-cli must fail closed and never leak key.
        refused = bridge.call('reprise_delegate', {
            'request_key': 'ag-cli-no-optin',
            'kind': 'expertise',
            'backend': 'antigravity-cli',
            'question': 'Analyse architecture',
        })
        self.assertEqual(refused['status'], 'refused')
        self.assertEqual(refused['privacy'], 'non_private')

        # With allow_non_private=True and fake OAuth env present, isolated env strips OAuth!
        with patch.dict(os.environ, {'ANTIGRAVITY_CSRF_TOKEN': 'oauth-leak-must-strip', 'GEMINI_API_KEY': ''}):
            res = bridge.call('reprise_delegate', {
                'request_key': 'ag-cli-ok-1',
                'kind': 'expertise',
                'backend': 'antigravity-cli',
                'allow_non_private': True,
                'question': 'Analyse architecture',
            })
        self.assertEqual(res['status'], 'finished', res)
        self.assertEqual(res['privacy'], 'non_private')
        self.assertEqual(res['billing'], 'free')
        self.assertEqual(res['thread_id'], 'ag-cli-thread-1')
        self.assertEqual((res['requested_model'], res['requested_effort']), ('Gemini 4 Hydrogen (Medium)', 'medium'))
        self.assertNotIn('AIzaSy', json.dumps(res))

        # Followup preserves owned thread and rejects cross-backend switch to antigravity-app.
        follow = bridge.call('reprise_followup', {
            'request_key': 'ag-cli-follow-1',
            'backend': 'antigravity-cli',
            'thread_id': 'ag-cli-thread-1',
            'question': 'Suite',
        })
        self.assertEqual(follow['status'], 'finished', follow)

        with self.assertRaises(expert_mcp.ThreadNotOwned):
            bridge.call('reprise_followup', {
                'request_key': 'ag-app-hijack-1',
                'backend': 'antigravity-app',
                'thread_id': 'ag-cli-thread-1',
                'question': 'Hijack',
            })

    def test_cli_defaults_to_hydrogen_medium_and_explicit_choice_wins(self):
        captured = []

        def fake_run(argv, cwd, env, timeout):
            settings = json.loads(Path(argv[argv.index('--settings') + 1]).read_text())
            captured.append((argv, settings))
            return 0, b'', b''
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(ag_expert, 'preflight_cli', return_value=(None, {'cli_home': tmp})), \
                patch.object(ag_expert, 'read_ai_studio_key', return_value='k'), \
                patch.object(ag_expert, '_run_bounded', side_effect=fake_run):
            default = ag_expert.review_cli('/bin/agy', tmp, 'q')
            ag_expert.review_cli('/bin/agy', tmp, 'q', model='Gemini 4 Neon (High)', effort='high')
        (argv1, s1), (argv2, s2) = captured
        # Défaut : libellé agy dans --settings (comme settings.json), aucun --model deviné.
        self.assertEqual(s1, {'modelProvider': 'gemini', 'model': 'Gemini 4 Hydrogen (Medium)'})
        self.assertNotIn('--model', argv1)
        self.assertEqual((default['requested_model'], default['requested_effort']), ('Gemini 4 Hydrogen (Medium)', 'medium'))
        # Choix explicite : prioritaire, transmis tel quel.
        self.assertNotIn('model', s2)
        self.assertEqual(argv2[argv2.index('--model') + 1], 'Gemini 4 Neon (High)')
        self.assertEqual(argv2[argv2.index('--effort') + 1], 'high')

    def test_cli_quota_429_does_not_substitute_to_oauth(self):
        bridge = self._bridge(allow_non_private=True)
        res = bridge.call('reprise_delegate', {
            'request_key': 'ag-cli-429',
            'kind': 'expertise',
            'backend': 'antigravity-cli',
            'question': 'Test quota QUOTA_429_TRIGGER',
        })
        self.assertEqual(res['status'], 'quota_blocked')
        self.assertFalse(res.get('automatic_fallback'))
        self.assertEqual(res.get('retry_after_seconds'), 45)
        self.assertEqual(res.get('privacy'), 'non_private')
        cli_quota = quota_knowledge.antigravity_cli_status(bridge.db, home=self.home, env={})
        self.assertIs(cli_quota['blocked'], True)
        self.assertIsNotNone(cli_quota['resets_at'])

    def test_parse_retry_after_http_headers_and_json_error(self):
        hdr_sec = ag_expert.parse_cli_outcome(1, '', 'HTTP 429 RESOURCE_EXHAUSTED\nRetry-After: 120\n')
        self.assertEqual(hdr_sec['status'], 'quota_blocked')
        self.assertEqual(hdr_sec['retry_after_seconds'], 120)

        with patch('antigravity_expert.time.time', return_value=1700000000.0):
            parsed = ag_expert._parse_retry_after('Retry-After: Tue, 14 Nov 2023 22:15:20 GMT')
        self.assertEqual(parsed, 120)

        json_err = ag_expert.parse_cli_outcome(
            0, json.dumps({'type': 'result', 'is_error': True, 'error': 'RESOURCE_EXHAUSTED {"retryDelay": "75s"}'}), ''
        )
        self.assertEqual(json_err['status'], 'quota_blocked')
        self.assertEqual(json_err['retry_after_seconds'], 75)

    def test_never_auto_elected_and_policy_facts_mark_non_private(self):
        bridge = self._bridge()
        self.assertIsNone(expert_router.chain_candidates(bridge, ['antigravity-cli']))
        facts = policy_facts.registry_facts()
        self.assertIn(('non_private', 'antigravity-cli'), facts)
        self.assertIn(('privacy', 'antigravity-cli', 'non_private'), facts)

    def test_setup_check_routes_for_app_and_cli(self):
        ctx = setup_check.context(SOURCE, self.state, self.home)
        ctx['antigravity_app'] = self.app
        ctx['agy_program'] = str(self.agy)
        with patch.dict(os.environ, {'GEMINI_API_KEY': ''}):
            rows = {(r['id'], r['role']): r for r in setup_check.check(ctx)['items']}
        self.assertEqual(rows[('antigravity-app', 'route')]['state'], 'ok')
        self.assertEqual(rows[('antigravity-cli', 'route')]['state'], 'todo')
        with patch.dict(os.environ, {'GEMINI_API_KEY': 'AIzaSy-present'}):
            rows2 = {(r['id'], r['role']): r for r in setup_check.check(ctx)['items']}
        self.assertEqual(rows2[('antigravity-cli', 'route')]['state'], 'ok')
        self.assertNotIn('AIzaSy', rows2[('antigravity-cli', 'route')]['reason'])


if __name__ == '__main__':
    unittest.main()
