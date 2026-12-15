import http.server
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).parents[1]))
import antigravity_quota
import quota_knowledge


def _sample_user_status(email='secret@example.invalid', tier_id='tier-secret-123', frac=0.624, reset='2026-12-03T06:00:00Z'):
    return {
        'userStatus': {
            'email': email,
            'name': 'Secret Name',
            'userTier': {'id': tier_id, 'name': 'Google AI Pro'},
            'planStatus': {
                'availablePromptCredits': 500,
                'availableFlowCredits': 100,
                'planInfo': {'planName': 'Pro', 'teamsTier': 'TEAMS_TIER_PRO', 'monthlyPromptCredits': 50000},
            },
            'cascadeModelConfigData': {
                'clientModelConfigs': [
                    {
                        'label': 'Gemini 4 Neon (High)',
                        'modelOrAlias': {'model': 'MODEL_PLACEHOLDER_M532'},
                        'quotaInfo': {'remainingFraction': frac, 'resetTime': reset},
                    },
                    {
                        'label': 'Claude Sonnet 5.5 (High)',
                        'modelOrAlias': {'model': 'MODEL_PLACEHOLDER_M405'},
                        'quotaInfo': {'remainingFraction': 1.0, 'resetTime': '2026-12-03T07:00:00Z'},
                    },
                ],
            },
        }
    }


def _real_shape_status(claude_fracs=(1.0, 1.0)):
    """#536 : forme réelle du relevé du 14/12 — Gemini épuisé (remainingFraction omise
    en proto3), Claude partagé ; modelId et icône nomment le fournisseur."""
    gemini_icon = {'uri': 'https://www.gstatic.com/antigravity/logos/gemini-model-icon.png'}
    claude_icon = {'uri': 'https://www.gstatic.com/vertexaisearch/icons/svg/claude.svg'}
    configs = [
        {'label': 'Gemini 4 Neon (High)', 'modelId': 'gemini-4-neon-high', 'iconDetails': gemini_icon,
         'modelOrAlias': {'model': 'MODEL_PLACEHOLDER_M532'}, 'quotaInfo': {'resetTime': '2026-12-16T20:57:44Z'}},
        {'label': 'Gemini 4 Carbon (Low)', 'modelId': 'gemini-4-carbon-low', 'iconDetails': gemini_icon,
         'modelOrAlias': {'model': 'MODEL_PLACEHOLDER_M438'}, 'quotaInfo': {'resetTime': '2026-12-16T20:57:44Z'}},
        {'label': 'Orchestrator (Neon)', 'modelId': 'gemini-pro-orchestrator-neon', 'iconDetails': gemini_icon,
         'modelOrAlias': {'model': 'MODEL_PLACEHOLDER_M537'}, 'quotaInfo': {'resetTime': '2026-12-16T20:57:44Z'}},
        {'label': 'Claude Opus 5.5 (Low)', 'modelId': 'claude-opus-5-5-low', 'iconDetails': claude_icon,
         'modelOrAlias': {'model': 'MODEL_PLACEHOLDER_M400'},
         'quotaInfo': {'remainingFraction': claude_fracs[0], 'resetTime': '2026-12-15T02:45:59Z'}},
        {'label': 'Claude Sonnet 5.5 (High)', 'modelId': 'claude-sonnet-5-5-high', 'iconDetails': claude_icon,
         'modelOrAlias': {'model': 'MODEL_PLACEHOLDER_M405'},
         'quotaInfo': {'remainingFraction': claude_fracs[1], 'resetTime': '2026-12-15T02:45:59Z'}},
        {'label': 'Sans quota', 'modelId': 'gemini-x', 'modelOrAlias': {'model': 'MODEL_X'}, 'quotaInfo': {}},
    ]
    return {'userStatus': {'userTier': {'id': 'tier', 'name': 'Google AI Pro'},
                           'planStatus': {'planInfo': {'planName': 'Pro'}},
                           'cascadeModelConfigData': {'clientModelConfigs': configs}}}


class AntigravityQuotaTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.reg = quota_knowledge.Registry(self.db)

    def test_normalize_user_status_strips_email_and_hashes_tier_only(self):
        obs = antigravity_quota.normalize_user_status(_sample_user_status(), opaque=self.reg.opaque)
        self.assertIsNotNone(obs)
        self.assertEqual(obs['plan_name'], 'Pro')
        self.assertEqual(obs['teams_tier'], 'TEAMS_TIER_PRO')
        self.assertEqual(obs['available_prompt_credits'], 500)
        self.assertEqual(obs['monthly_prompt_credits'], 50000)
        self.assertEqual(len(obs['models']), 2)
        self.assertEqual(obs['models'][0]['remaining_percent'], 62.4)
        self.assertEqual(obs['models'][0]['used_percent'], 37.6)
        self.assertIsNotNone(obs['models'][0]['resets_at'])
        blob = json.dumps(obs)
        self.assertNotIn('secret@example.invalid', blob)
        self.assertNotIn('Secret Name', blob)
        self.assertNotIn('tier-secret-123', blob)
        self.assertEqual(len(obs['account_key']), 64)

    def test_fetch_user_status_local_http_and_ignores_symlinks(self):
        seen_headers = {}

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen_headers['path'] = self.path
                seen_headers['csrf'] = self.headers.get('x-antigravity-csrf-token')
                body = json.dumps(_sample_user_status()).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            daemon = home / '.gemini/antigravity/daemon'
            daemon.mkdir(parents=True)
            real = daemon / ('hub_%d.json' % server.server_address[1])
            real.write_text(json.dumps({'httpPort': server.server_address[1], 'csrfToken': 'tok-xyz'}), encoding='utf-8')
            link = daemon / 'hub_99999.json'
            link.symlink_to('/etc/passwd')

            raw, failure = antigravity_quota.fetch_user_status(home)
            self.assertIsNone(failure)
            self.assertIsNotNone(raw)
            self.assertEqual(seen_headers['path'], '/exa.language_server_pb.LanguageServerService/GetUserStatus')
            self.assertEqual(seen_headers['csrf'], 'tok-xyz')

            self.assertEqual(antigravity_quota.fetch_user_status(home / 'missing')[1], 'daemon_absent')

    def test_record_refresh_updates_timestamp_without_duplication_and_handles_staleness(self):
        obs = antigravity_quota.normalize_user_status(_sample_user_status(reset='2026-12-03T06:00:00Z'),
                                                      opaque=self.reg.opaque)
        row1 = self.reg.record_antigravity_app(obs, observed_at=1000.0)
        row2 = self.reg.record_antigravity_app(obs, observed_at=1500.0)
        self.assertEqual(row1, row2)
        count = self.db.execute('SELECT COUNT(*) FROM quota_observations').fetchone()[0]
        self.assertEqual(count, 1)

        fresh = self.reg.latest_antigravity_app(now=1550.0, max_age=600)
        self.assertEqual(fresh['freshness'], 'recent_read')
        self.assertEqual(fresh['knowledge'], 'observed')
        self.assertEqual(fresh['observed_at'], 1500.0)

        stale = self.reg.latest_antigravity_app(now=2500.0, max_age=600)
        self.assertEqual(stale['freshness'], 'stale')
        self.assertEqual(stale['knowledge'], 'unknown')

        reset_time = obs['models'][0]['resets_at']
        obs_future = antigravity_quota.normalize_user_status(_sample_user_status(reset='2026-12-03T06:00:00Z'),
                                                             opaque=self.reg.opaque)
        self.reg.record_antigravity_app(obs_future, observed_at=reset_time - 10)
        elapsed = self.reg.latest_antigravity_app(now=reset_time + 5, max_age=600)
        self.assertEqual(elapsed['freshness'], 'reset_elapsed')
        self.assertEqual(elapsed['knowledge'], 'unknown')
        by_id = {m['model_id']: m for m in elapsed['models']}
        self.assertIs(by_id['MODEL_PLACEHOLDER_M532']['reset_elapsed'], True)
        self.assertIs(by_id['MODEL_PLACEHOLDER_M405']['reset_elapsed'], False)

        skewed = self.reg.latest_antigravity_app(now=reset_time - 50, max_age=600)
        self.assertEqual(skewed['freshness'], 'clock_skew')
        self.assertEqual(skewed['knowledge'], 'unknown')

    def test_cli_pool_strictly_separated_from_oauth_app_no_percent_exposed(self):
        self.db.execute('CREATE TABLE route_refusals(channel TEXT, reason TEXT, ts REAL)')
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            overview = quota_knowledge.antigravity_overview(self.db, refresh=False, now=1000.0, home=home, env={})
            self.assertEqual(overview['app']['freshness'], 'unobserved')
            self.assertEqual(overview['app']['engine'], 'antigravity-app')
            self.assertEqual(overview['cli']['engine'], 'antigravity-cli')
            self.assertEqual(overview['cli']['provider'], 'google-ai-studio')
            self.assertEqual(overview['cli']['billing'], 'free')
            self.assertEqual(overview['cli']['privacy'], 'non_private')
            self.assertEqual(overview['cli']['privacy_label'], 'Gratuit · Non privé')
            self.assertIs(overview['cli']['percentage_exposed'], False)
            self.assertEqual(overview['cli']['knowledge'], 'not_exposed')
            self.assertIs(overview['cli']['blocked'], False)
            self.assertNotEqual(overview['app']['route_key'], overview['cli']['route_key'])

            # Refus 429 enregistré
            self.reg.record_antigravity_cli_refusal(retry_after_seconds=90, observed_at=1000.0)
            blocked = self.reg.latest_antigravity_cli(now=1030.0, home=home, env={})
            self.assertIs(blocked['blocked'], True)
            self.assertEqual(blocked['resets_at'], 1090.0)
            self.assertIs(blocked['percentage_exposed'], False)

            expired = self.reg.latest_antigravity_cli(now=1100.0, home=home, env={})
            self.assertIs(expired['blocked'], False)

            # Nouveau refus dans route_refusals prime sur un ancien cooldown expiré
            self.db.execute("INSERT INTO route_refusals(channel, reason, ts) VALUES ('antigravity-cli', 'quota_blocked', 1200.0)")
            ref_again = self.reg.latest_antigravity_cli(now=1250.0, home=home, env={})
            self.assertIs(ref_again['blocked'], True)
            self.assertEqual(ref_again['resets_at'], 1500.0)


    def test_omitted_fraction_with_reset_is_exhausted_not_dropped(self):
        obs = antigravity_quota.normalize_user_status(_real_shape_status(), opaque=self.reg.opaque)
        by_id = {m['model_id']: m for m in obs['models']}
        self.assertEqual(len(obs['models']), 5)  # quotaInfo vide : toujours ignoré
        self.assertEqual(by_id['MODEL_PLACEHOLDER_M532']['remaining_percent'], 0.0)
        self.assertIs(by_id['MODEL_PLACEHOLDER_M532']['fraction_omitted'], True)
        self.assertIs(by_id['MODEL_PLACEHOLDER_M400']['fraction_omitted'], False)
        self.assertEqual(by_id['MODEL_PLACEHOLDER_M537']['pool'], 'gemini')
        self.assertEqual(by_id['MODEL_PLACEHOLDER_M405']['pool'], 'anthropic')

    def test_one_pool_for_anthropic_and_one_for_all_gemini(self):
        obs = antigravity_quota.normalize_user_status(_real_shape_status(), opaque=self.reg.opaque)
        self.reg.record_antigravity_app(obs, observed_at=1797285000.0)
        latest = self.reg.latest_antigravity_app(now=1797285100.0, max_age=600)
        pools = {p['pool']: p for p in latest['pools']}
        self.assertEqual([p['pool'] for p in latest['pools']], ['anthropic', 'gemini'])
        self.assertEqual(pools['anthropic']['remaining_percent'], 100.0)
        self.assertEqual(pools['anthropic']['families'], ['Claude Opus 5.5', 'Claude Sonnet 5.5'])
        self.assertIs(pools['anthropic']['consistent'], True)
        self.assertEqual(pools['gemini']['remaining_percent'], 0.0)
        self.assertEqual(pools['gemini']['model_count'], 3)
        self.assertEqual(pools['gemini']['families'], ['Gemini 4 Neon', 'Gemini 4 Carbon', 'Orchestrator'])
        self.assertIs(pools['gemini']['fraction_omitted'], True)
        self.assertIs(pools['gemini']['consistent'], True)
        self.assertNotEqual(pools['gemini']['resets_at'], pools['anthropic']['resets_at'])

    def test_divergent_pool_members_flagged_and_minimum_shown(self):
        obs = antigravity_quota.normalize_user_status(_real_shape_status(claude_fracs=(0.8, 0.4)),
                                                      opaque=self.reg.opaque)
        anthropic = antigravity_quota.group_pools(obs['models'])[0]
        self.assertEqual(anthropic['pool'], 'anthropic')
        self.assertIs(anthropic['consistent'], False)
        self.assertEqual(anthropic['remaining_percent'], 40.0)

    def test_pool_from_label_for_older_observations(self):
        pools = antigravity_quota.group_pools([
            {'label': 'Claude Opus 5.5 (Low)', 'remaining_percent': 50.0, 'resets_at': 10.0},
            {'label': 'Gemini 4 Neon (High)', 'remaining_percent': 20.0, 'resets_at': 20.0},
        ])
        self.assertEqual([p['pool'] for p in pools], ['anthropic', 'gemini'])


if __name__ == '__main__':
    unittest.main()
