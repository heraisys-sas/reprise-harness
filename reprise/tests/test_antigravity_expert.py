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
    unknown = set(doc) - {"model", "modelProvider", "toolPermission", "permissions"}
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
# Forme relevée sur agy 1.5.22 et 1.6.3.
print(json.dumps({"event": "init", "conversation_id": sid, "init": {"model": sys.argv[sys.argv.index("--model") + 1]}}))
print(json.dumps({"event": "result", "result": {"conversation_id": sid, "status": "SUCCESS", "num_turns": 1,
      "response": "Reponse AI Studio (" + sid + ")\\n", "usage": {"total_tokens": 42}}}))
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
        # #540 : route par défaut Gemini 4 Helium, effort medium (décision opérateur 20/12).
        self.assertEqual(backends['antigravity-cli']['models'], ['Gemini 4 Hydrogen (Medium)'])
        self.assertEqual(backends['antigravity-cli']['default_route'], {'model': 'Gemini 4 Hydrogen (Medium)', 'effort': 'medium'})
        self.assertEqual(backends['antigravity-app']['privacy'], 'standard')

        # Décision opérateur 20/12 : un appel explicite vaut consentement pour la route
        # gratuite non privée (auto_route reste False dans backend_registry).
        with patch.dict(os.environ, {'ANTIGRAVITY_CSRF_TOKEN': 'oauth-leak-must-strip', 'GEMINI_API_KEY': ''}):
            direct = bridge.call('reprise_delegate', {
                'request_key': 'ag-cli-no-optin',
                'kind': 'expertise',
                'backend': 'antigravity-cli',
                'question': 'Analyse architecture',
            })
            self.assertEqual(direct['status'], 'finished')
            self.assertEqual(direct['privacy'], 'non_private')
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
        # Le modèle passe toujours par --model : agy remplace en silence celui de --settings.
        self.assertEqual({s1['modelProvider'], s2['modelProvider']}, {'gemini'})
        self.assertEqual(argv1[argv1.index('--model') + 1], 'Gemini 4 Hydrogen (Medium)')
        self.assertNotIn('--effort', argv1)
        self.assertEqual((default['requested_model'], default['requested_effort']), ('Gemini 4 Hydrogen (Medium)', 'medium'))
        # Choix explicite : prioritaire. Un libellé porte son effort, agy refuse --effort en plus.
        self.assertEqual(argv2[argv2.index('--model') + 1], 'Gemini 4 Neon (High)')
        self.assertNotIn('--effort', argv2)

    def test_cli_writes_and_runs_only_inside_the_project(self):
        argv = ag_expert.cli_command('/bin/agy', 'q', '/h', '/h/s.json')
        self.assertEqual(argv[argv.index('--mode') + 1], 'accept-edits')
        self.assertIn('--sandbox', argv)
        self.assertNotIn('--dangerously-skip-permissions', argv)
        self.assertEqual(ag_expert.cli_settings('/p/projet'), {
            'modelProvider': 'gemini', 'toolPermission': 'proceed-in-sandbox',
            'permissions': {'allow': ['write_file(/p/projet)']}})
        self.assertTrue(expert_mcp.workspace_writes('antigravity-cli'))

    def _turns(self, *results):
        """review_cli avec des tours simulés ; rend (résultat, argv de chaque tour)."""
        calls, queue = [], list(results)

        def fake_run(argv, cwd, env, timeout):
            calls.append(argv)
            line = json.dumps({'event': 'result', 'result': {'conversation_id': 'c1', 'status': 'SUCCESS'} | queue.pop(0)})
            return 0, line, ''
        with patch.object(ag_expert, 'preflight_cli', return_value=(None, {'cli_home': str(self.cli_home)})), \
                patch.object(ag_expert, 'read_ai_studio_key', return_value='k'), \
                patch.object(ag_expert, '_run_bounded', side_effect=fake_run):
            return ag_expert.review_cli('/bin/agy', self.project, 'question initiale'), calls

    def test_cli_refused_action_is_retried_once_in_the_same_conversation(self):
        # Forme relevée sur agy 1.6.3 et 1.6.4 : refus = SUCCESS, réponse vide ou début de texte.
        refused = {'response': '', 'denied_actions': [{'action': 'unsandboxed', 'display_name': 'Bash'}]}
        for first in (refused, refused | {'response': 'Je regarde le diff.'}):
            with self.subTest(first=first['response']):
                result, calls = self._turns(first, {'response': 'Réponse complète'})
                self.assertEqual((result['status'], result['response']), ('finished', 'Réponse complète'))
                self.assertEqual(result['denied_actions'], ['unsandboxed'])
                self.assertEqual(len(calls), 2)
                self.assertEqual(calls[1][calls[1].index('--resume') + 1], 'c1')
                self.assertNotIn('question initiale', calls[1][-1])

    def test_cli_second_refusal_is_named_not_called_an_invalid_output(self):
        refused = {'response': '', 'denied_actions': [{'action': 'write_file', 'display_name': 'Edit'}]}
        result, calls = self._turns(refused, refused)
        self.assertEqual((result['status'], len(calls)), ('failed', 2))
        self.assertIn('action refusée (write_file)', result['reason'])

    def test_cli_model_forms(self):
        url = 'gemini-api://gemini-helium'
        for given, expected in {
            (None, None): ('Gemini 4 Hydrogen (Medium)', None),
            (None, 'high'): ('Gemini 4 Hydrogen (High)', None),
            ('Gemini 4 Helium (Medium)', None): (url, 'medium'),
            ('Gemini 4 Helium (Medium)', 'low'): (url, 'low'),
            ('gemini-helium', None): (url, 'medium'),
            ('gemini-helium-high', None): (url, 'high'),
            ('Gemini 4 Neon (High)', 'xhigh'): ('Gemini 4 Neon (XHigh)', None),
            ('gemini-4-neon', 'high'): ('gemini-4-neon', 'high'),
            ('gemini-4-hydrogen-medium', None): ('gemini-4-hydrogen-medium', None),
        }.items():
            with self.subTest(given=given):
                self.assertEqual(ag_expert.cli_model(*given), expected)

    def test_cli_result_event_of_real_agy(self):
        def outcome(code, stderr='', **result):
            line = json.dumps({'event': 'result', 'result': {'conversation_id': 'c1'} | result})
            return ag_expert.parse_cli_outcome(code, line, stderr)
        done = outcome(0, status='SUCCESS', response='Le code 429 (RESOURCE_EXHAUSTED) est géré.\n')
        self.assertEqual((done['status'], done['thread_id']), ('finished', 'c1'))
        self.assertEqual(done['response'], 'Le code 429 (RESOURCE_EXHAUSTED) est géré.')
        refused = outcome(1, status='ERROR', response='', error='invalid model selection (--model "x")')
        self.assertEqual(refused['status'], 'failed')
        self.assertIn('invalid model selection', refused['reason'])
        quota = outcome(3, status='ERROR', response='', error='Error 429, Status: RESOURCE_EXHAUSTED')
        self.assertEqual(quota['status'], 'quota_blocked')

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



FAKE_AGENTAPI = '''#!/usr/bin/env python3
import json, os, sys
log = os.environ.get("TMPDIR", "/tmp") + "/agentapi-argv.json"
if not os.environ.get("ANTIGRAVITY_LS_ADDRESS") or not os.environ.get("ANTIGRAVITY_CSRF_TOKEN"):
    print(json.dumps({"error": "ANTIGRAVITY_LS_ADDRESS is not set"})); sys.exit(1)
if os.environ.get("GEMINI_API_KEY"):
    sys.exit(3)
open(log, "w").write(json.dumps({"argv": sys.argv[1:], "addr": os.environ["ANTIGRAVITY_LS_ADDRESS"]}))
if sys.argv[1] == "new-conversation":
    print(json.dumps({"response": {"newConversation": {"prompt": sys.argv[-1], "conversationId": "conv-1"}}}))
else:
    print(json.dumps({"response": {}}))
'''


def _step(kind, **payload):
    return {'type': kind, 'status': 'CORTEX_STEP_STATUS_DONE', **payload}


class CliDeadlineTests(unittest.TestCase):
    """#767 : agy réessaie en silence ; la cause n'est que dans son journal."""
    ERROR = {'type': 'ERROR_MESSAGE', 'error': 'API error (attempt 1): Error 503'}

    def outcome(self, steps, conversation='abc-123'):
        with tempfile.TemporaryDirectory() as tmp:
            home, program = Path(tmp) / 'home', Path(tmp) / 'agy'
            logs = home / '.gemini/antigravity-cli/brain/abc-123/.system_generated/logs'
            logs.mkdir(parents=True)
            (logs / 'transcript.jsonl').write_text(''.join(json.dumps(step) + '\n' for step in steps))
            event = json.dumps({'event': 'init', 'conversation_id': conversation, 'init': {}})
            program.write_text("#!/bin/sh\necho '%s'\nexec sleep 30\n" % event)
            program.chmod(0o700)
            with patch.object(ag_expert, 'preflight_cli', return_value=(None, {'cli_home': str(home)})), \
                    patch.object(ag_expert, 'read_ai_studio_key', return_value='k'):
                return ag_expert.review_cli(str(program), tmp, 'q', timeout=1)

    def test_saturated_servers_are_named(self):
        result = self.outcome([{'type': 'USER_INPUT'}, self.ERROR | {'error_code': 503}])
        self.assertEqual((result['status'], result['provider_error_code']), ('engine_unavailable', 503))

    def test_quota_is_named(self):
        self.assertEqual(self.outcome([{'type': 'USER_INPUT'}, self.ERROR | {'error_code': 429}])['status'],
                         'quota_blocked')

    def test_no_error_or_an_older_one_is_not_called_saturation(self):
        for steps in ([{'type': 'USER_INPUT'}], [self.ERROR | {'error_code': 503}, {'type': 'USER_INPUT'}]):
            self.assertEqual(self.outcome(steps)['status'], 'failed')
        self.assertEqual(self.outcome([self.ERROR | {'error_code': 503}], conversation='../abc-123')['status'], 'failed')


class ReviewAppAgentapiTests(unittest.TestCase):
    """#530 : contrat agentapi d'Antigravity 2.40 (hub local, new-conversation, étapes, quota 429)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.home = self.base / 'home'
        bindir = self.home / '.gemini/antigravity/bin'
        bindir.mkdir(parents=True)
        self.agentapi = bindir / 'agentapi'
        self.agentapi.write_text(FAKE_AGENTAPI, encoding='utf-8')
        self.agentapi.chmod(0o755)
        self.app = self.base / 'Antigravity.app'
        (self.app / 'Contents').mkdir(parents=True)
        self.project = self.base / 'proj'
        self.project.mkdir()
        self.endpoint = {'address': '127.0.0.1:61842', 'csrf': 'csrf-test'}
        self.env = patch.dict(os.environ, {'TMPDIR': str(self.base)}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        for target, value in (('preflight_app', (None, {'daemon_alive': True})),
                              ('ls_endpoint', self.endpoint)):
            p = patch.object(ag_expert, target, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def _fake_ls(self, rounds):
        """rounds : liste de (runState, steps) rendue appel après appel."""
        calls = []
        state = {'i': 0}

        def call(endpoint, path, body):
            calls.append((path, body))
            run_state, steps = rounds[min(state['i'], len(rounds) - 1)]
            if path.endswith('GetConversation'):
                return {'id': 'conv-1', 'state': {'runState': run_state}}
            state['i'] += 1
            return {'steps': steps}
        return call, calls

    def _argv(self):
        return json.loads((self.base / 'agentapi-argv.json').read_text(encoding='utf-8'))

    def test_new_conversation_reads_planner_response_after_idle(self):
        prompt = 'Réponds : alpha'
        user = _step('CORTEX_STEP_TYPE_USER_INPUT', userInput={'userResponse': prompt})
        answer = _step('CORTEX_STEP_TYPE_PLANNER_RESPONSE', plannerResponse={'response': 'alpha'})
        call, calls = self._fake_ls([('RUN_STATE_RUNNING', [user]), ('RUN_STATE_IDLE', [user, answer])])
        result = ag_expert.review_app(str(self.app), self.project, prompt, home=self.home,
                                      call=call, sleep=lambda s: None)
        self.assertEqual(result['status'], 'finished', result)
        self.assertEqual(result['response'], 'alpha')
        self.assertEqual(result['thread_id'], 'conv-1')
        self.assertFalse(result['resumable'])          # suivi non vérifié en réel (#530)
        argv = self._argv()
        self.assertEqual(argv['argv'], ['new-conversation', prompt])
        self.assertEqual(argv['addr'], '127.0.0.1:61842')
        self.assertTrue(all(body in ({'conversationId': 'conv-1'}, {'cascadeId': 'conv-1'}) for _, body in calls))

    def test_quota_error_step_maps_to_quota_blocked_with_reset(self):
        prompt = 'question'
        user = _step('CORTEX_STEP_TYPE_USER_INPUT', userInput={'items': [{'text': prompt}]})
        error = _step('CORTEX_STEP_TYPE_ERROR_MESSAGE', errorMessage={'error': {
            'shortError': 'RESOURCE_EXHAUSTED (code 429): Individual quota reached. Resets in 67h7m12s.'}})
        call, _ = self._fake_ls([('RUN_STATE_IDLE', [user, error])])
        result = ag_expert.review_app(str(self.app), self.project, prompt, home=self.home,
                                      call=call, sleep=lambda s: None)
        self.assertEqual(result['status'], 'quota_blocked', result)
        self.assertEqual(result['retry_after_seconds'], 67 * 3600 + 7 * 60 + 12)
        self.assertIn('aucune substitution', result['reason'])

    def test_idle_before_turn_starts_keeps_waiting(self):
        prompt = 'q'
        user = _step('CORTEX_STEP_TYPE_USER_INPUT', userInput={'userResponse': prompt})
        answer = _step('CORTEX_STEP_TYPE_PLANNER_RESPONSE', plannerResponse={'modifiedResponse': 'ok'})
        call, _ = self._fake_ls([('RUN_STATE_IDLE', []), ('RUN_STATE_IDLE', [user]), ('RUN_STATE_IDLE', [user, answer])])
        result = ag_expert.review_app(str(self.app), self.project, prompt, home=self.home,
                                      call=call, sleep=lambda s: None)
        self.assertEqual((result['status'], result['response']), ('finished', 'ok'))

    def test_deadline_returns_failed_without_response(self):
        call, _ = self._fake_ls([('RUN_STATE_RUNNING', [])])
        with patch.object(ag_expert, 'AGENTAPI_POLL_S', 10):
            result = ag_expert.review_app(str(self.app), self.project, 'q', home=self.home, timeout=5,
                                          call=call, sleep=lambda s: None)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['thread_id'], 'conv-1')

    def test_followup_uses_send_message_as_user(self):
        prompt = 'suite'
        user = _step('CORTEX_STEP_TYPE_USER_INPUT', userInput={'userResponse': prompt})
        answer = _step('CORTEX_STEP_TYPE_PLANNER_RESPONSE', plannerResponse={'response': 'r2'})
        call, _ = self._fake_ls([('RUN_STATE_IDLE', [user, answer])])
        result = ag_expert.review_app(str(self.app), self.project, prompt, home=self.home,
                                      thread_id='conv-9', call=call, sleep=lambda s: None)
        self.assertEqual(self._argv()['argv'], ['send-message', '--as-user', 'conv-9', prompt])
        self.assertEqual(result['thread_id'], 'conv-9')

    def test_missing_endpoint_or_refused_send_is_engine_unavailable(self):
        with patch.object(ag_expert, 'ls_endpoint', return_value=None):
            result = ag_expert.review_app(str(self.app), self.project, 'q', home=self.home)
        self.assertEqual(result['status'], 'engine_unavailable')
        self.assertIn('Language Server', result['reason'])
        with patch.object(ag_expert, 'ls_endpoint', return_value={'address': '', 'csrf': ''}):
            result = ag_expert.review_app(str(self.app), self.project, 'q', home=self.home)
        self.assertEqual(result['status'], 'engine_unavailable')
        self.assertIn('ANTIGRAVITY_LS_ADDRESS', result['error'])

    def test_ls_endpoint_reads_reachable_hub(self):
        import socket
        server = socket.socket()
        server.bind(('127.0.0.1', 0))
        server.listen(1)
        self.addCleanup(server.close)
        port = server.getsockname()[1]
        daemon = self.base / 'h2/.gemini/antigravity/daemon'
        daemon.mkdir(parents=True)
        (daemon / 'hub_1.json').write_text(json.dumps({'httpPort': port, 'csrfToken': 'tok'}), encoding='utf-8')
        (daemon / 'hub_0.json').write_text(json.dumps({'httpPort': 'x'}), encoding='utf-8')
        patch.stopall()
        self.assertEqual(ag_expert.ls_endpoint(self.base / 'h2'), {'address': '127.0.0.1:%d' % port, 'csrf': 'tok'})
        self.assertIsNone(ag_expert.ls_endpoint(self.base / 'absent'))

if __name__ == '__main__':
    unittest.main()
