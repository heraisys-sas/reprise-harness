"""#320 : route Reprise → DeepSeek Harness (CLI headless) avec un faux lanceur dsh.

Aucune inférence réelle, aucune écriture dans ~/.dsh : DSH_HOME pointe vers un
répertoire temporaire et le lanceur est un script qui rejoue du NDJSON.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import backend_registry
import dsh_expert
import expert_mcp
import filesystem_guards
from expert_mcp import Bridge, ThreadNotOwned

FAKE = Path(__file__).with_name('fixtures') / 'fake_dsh.py'
FLASH = {'provider': 'morph', 'model': 'morph-dsv41flash-1017'}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.bin = base / 'bin'
        self.bin.mkdir()
        self.program = self.bin / 'dsh'
        shutil.copyfile(FAKE, self.program)
        self.program.chmod(0o700)
        self.home = base / 'dsh-home'
        self.project = base / 'project'
        self.project.mkdir()
        self.other = base / 'other'
        self.other.mkdir()
        self.state = base / 'state'
        self.scenario('completed')
        self.profile('reprise-dsh', ['@deepseek-ai/dsh-base', '@deepseek-ai/dsh-headless'])
        env = patch.dict(os.environ, {'DSH_HOME': str(self.home), 'OPENAI_API_KEY': 'sk-should-not-leak',
                                      'DEEPSEEK_API_KEY': 'sk-should-not-leak'})
        env.start()
        self.addCleanup(env.stop)

    def scenario(self, kind, **extra):
        (self.bin / 'scenario.json').write_text(json.dumps({'kind': kind, **extra}))

    def profile(self, name, bundles):
        folder = self.home / 'profiles' / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'package.json').write_text(json.dumps({'dsh': {'profile': {'bundles': bundles}}}))

    def calls(self):
        path = self.bin / 'calls.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def review(self, root=None, **extra):
        options = {'route': FLASH, 'profile': 'reprise-dsh', 'state': self.state, 'timeout': 20}
        options.update(extra)
        return dsh_expert.review(str(self.program), root or self.project, 'Q?', **options)


class Overlay(unittest.TestCase):
    def test_single_launcher_path(self):
        import engines
        import harness_integration
        self.assertEqual(dsh_expert.DEFAULT_PROGRAM, engines.DSH)
        self.assertEqual(str(harness_integration.DSH_PROGRAM), engines.DSH)
        self.assertEqual(harness_integration.DSH_ROUTE_PROFILE, dsh_expert.DEFAULT_PROFILE)

    def test_reprise_integration_pins_non_recursive_guard_in_dsh_route_profile(self):
        # #661 : reprise-dsh est ouvert à tout Reprise avec --caller-backend dsh obligatoire.
        import harness_integration
        from pathlib import Path
        self.assertTrue(harness_integration.is_dsh_route_profile('reprise-dsh'))
        self.assertTrue(harness_integration.is_dsh_route_profile('Reprise-DSH'))
        self.assertFalse(harness_integration.is_dsh_route_profile('desktop'))
        entries = harness_integration._bridge_entries(
            Path('/rel'), '/state', harness_integration.OBSERVE + harness_integration.DELEGATE,
            '/proj', 'reprise-dsh', Path('/managed'))
        bridge_args = entries[0]['config']['args']
        idx = bridge_args.index('--caller-backend')
        self.assertEqual(bridge_args[idx + 1], 'dsh')
        other = harness_integration._bridge_entries(
            Path('/rel'), '/state', harness_integration.OBSERVE + harness_integration.DELEGATE,
            '/proj', 'desktop', Path('/managed'))
        self.assertNotIn('--caller-backend', other[0]['config']['args'])

    def test_overlay_form_has_route_credentials_and_ptc_only(self):
        text = dsh_expert.overlay_text('morph', 'morph-dsv41flash-1017')
        self.assertNotIn('!!js', text)
        self.assertEqual(text.splitlines()[1:], [
            '- id: agent-default-model', '  config:',
            '    provider: "morph"', '    model: "morph-dsv41flash-1017"',
            '- id: credentials', '  disabled: false',
            '- id: session-title-llm', '  disabled: true',
            '- id: web-search-deepseek', '  disabled: true',
            '- id: web-deepseek-api', '  disabled: true',
            '- id: tool-registry-native', '  disabled: true',
            '- id: tool-registry-ptc', '  disabled: false',
            '- id: ptc-runtime', '  config:', '    timeoutMs: 300000',
            '- insert:', '    - id: dsh-run-code-description',
            '      name: ' + json.dumps(str(dsh_expert.RUN_CODE_PLUGIN))])
        self.assertNotIn('ptc', dsh_expert.overlay_text('morph', 'morph-dsv41flash-1017', ptc=False))
        self.assertNotIn('authorization', text)
        self.assertNotIn('deepseek-account', text)
        self.assertIn('    reasoningEffort: "high"', dsh_expert.overlay_text('asi-cloud', 'asi1', 'high'))

    def test_deepseek_search_only_on_a_deepseek_route(self):
        for route, cut in ((('asi-cloud', 'asi1'), True), (('deepseek-official', 'deepseek-flash'), False)):
            text = dsh_expert.overlay_text(*route)
            for row in dsh_expert.DEEPSEEK_SEARCH_ROWS:
                self.assertEqual('- id: %s\n  disabled: true' % row in text, cut, (route, row))
            self.assertNotIn('tool-web', text)
            self.assertNotIn('web-fetch-http', text)

    def test_asi1_overlay_compacts_at_80_percent_before_pruning(self):
        text = dsh_expert.overlay_text('asi-cloud', 'asi1', checkpoint=True)
        self.assertIn('        thresholdRatio: 0.8\n        headroomTokens: 0\n        retainTail: true\n        retainTokens: 30000\n', text)
        self.assertIn('        summarizationProvider: "reprise-checkpoint"\n', text)
        self.assertIn('        maxTokens: 27000\n', text)
        self.assertIn('      name: ' + json.dumps(str(dsh_expert.COMPACTION_PLUGIN)), text)
        self.assertTrue(dsh_expert.COMPACTION_PLUGIN.is_file())
        self.assertNotIn('!!js', text)
        fallback = dsh_expert.overlay_text('asi-cloud', 'asi1')
        self.assertNotIn('summarizationProvider', fallback)
        self.assertIn('        thresholdRatio: 0.8\n', fallback)
        # headroomTokens 0 exige un maxTokens explicite (compaction-basic).
        self.assertIn('        maxTokens: 8192\n', fallback)
        self.assertNotIn('compaction-basic', dsh_expert.overlay_text('asi-cloud', 'asi1-mini'))
        with patch('dsh_expert.COMPACTION_PLUGIN', Path('/absent.cjs')):
            self.assertNotIn('asi1-prune-last-resort', dsh_expert.overlay_text('asi-cloud', 'asi1'))

    def test_checkpoint_ready_needs_provider_token_and_server(self):
        import socket
        import checkpoint_completions
        with tempfile.TemporaryDirectory() as home, socket.create_server(('127.0.0.1', 0)) as server:
            port = server.getsockname()[1]
            target = Path(home) / 'profiles' / 'reprise-dsh' / 'cordis.patch.yml'
            with patch.dict(os.environ, {checkpoint_completions.TOKEN_ENV: 'jeton'}):
                self.assertFalse(dsh_expert.checkpoint_ready('reprise-dsh', home, port))
                target.parent.mkdir(parents=True)
                target.write_text('- id: llm-pi-ai\n')
                self.assertFalse(dsh_expert.checkpoint_ready('reprise-dsh', home, port))
                target.write_text('    providers:\n      reprise-checkpoint:\n')
                self.assertTrue(dsh_expert.checkpoint_ready('reprise-dsh', home, port))
                server.close()
                self.assertFalse(dsh_expert.checkpoint_ready('reprise-dsh', home, port))

    def test_injection_and_missing_route_refused(self):
        for route in ({'provider': 'morph'}, {'model': 'm'}, {'provider': '!!js x', 'model': 'm'},
                      {'provider': 'morph', 'model': 'a b'}, {'provider': 'p', 'model': 'm', 'extra': 1},
                      {'provider': 'p', 'model': 'm\n- id: x'}, None):
            with self.assertRaises(ValueError, msg=route):
                dsh_expert.validate_route(route)

    def test_effort_refused_unless_declared(self):
        with self.assertRaisesRegex(ValueError, 'does not declare reasoning effort'):
            dsh_expert.validate_route(FLASH | {'effort': 'low'})
        with self.assertRaisesRegex(ValueError, 'does not declare reasoning effort'):
            dsh_expert.validate_route({'provider': 'unknown', 'model': 'route', 'effort': 'low'})
        self.assertEqual(dsh_expert.validate_route({'provider': 'asi-cloud', 'model': 'asi1', 'effort': 'high'}),
                         ('asi-cloud', 'asi1', 'high'))
        # Pas une liste blanche : une route nommée inconnue est admise sans effort.
        self.assertEqual(dsh_expert.validate_route({'provider': 'unknown', 'model': 'route'}),
                         ('unknown', 'route', None))


class Preflight(Fixture):
    def test_missing_profile_gives_operator_command_and_writes_nothing(self):
        result = self.review(profile='absent-profile')
        self.assertEqual(result['status'], 'engine_unavailable')
        self.assertIn('--profile absent-profile --from-default-profile headless', result['operator_action'])
        self.assertFalse((self.home / 'profiles' / 'absent-profile').exists())
        self.assertEqual(self.calls(), [])

    def test_missing_default_profile_points_to_dsh_profile_plan_apply(self):
        res = dsh_expert.preflight(str(self.program), 'reprise-dsh', home=self.home / 'empty')
        self.assertEqual(res['status'], 'engine_unavailable')
        self.assertEqual(res['operator_action'], dsh_expert.PROFILE_ACTION)  # #380
        self.assertFalse((self.home / 'empty').exists())

    def test_profile_without_headless_bundle_refused(self):
        self.profile('reprise-dsh', ['@deepseek-ai/dsh-base', '@deepseek-ai/dsh-web-app'])
        result = self.review()
        self.assertEqual(result['status'], 'engine_unavailable')
        self.assertIn('dsh-headless', result['reason'])
        self.assertEqual(self.calls(), [])

    def test_reserved_profiles_refused(self):
        for name in ('desktop', 'Desktop', 'headless', 'web'):
            with self.assertRaises(ValueError):
                self.review(profile=name)


class Review(Fixture):
    def test_completed_receipt(self):
        result = self.review()
        self.assertEqual(result['status'], 'finished', result)
        self.assertEqual(result['thread_id'], 'session-11111111-2222-3333-4444-555555555555')
        self.assertTrue(result['response'].startswith('ANSWER'))
        self.assertEqual(len(result['response']), 7 + 9000)  # final.text intégral
        self.assertEqual(result['usage'], {'inputTokens': 15, 'outputTokens': 5, 'reasoningTokens': 2,
                                           'steps_with_usage': 2})
        self.assertEqual((result['route'], result['billing'], result['quota_remaining']), (FLASH, 'unknown', None))
        self.assertIs(result['effective_model_verified'], False)
        overlay = next((self.state / 'dsh-overlays').glob('route-*.yml'))
        self.assertEqual(hashlib.sha256(overlay.read_bytes()).hexdigest(), result['overlay_digest'])
        self.assertEqual(stat.S_IMODE(overlay.stat().st_mode), 0o600)
        call = self.calls()[0]
        self.assertEqual(call['argv'], ['--profile', 'reprise-dsh', '--patch', str(overlay), '--json',
                                        '--permission-mode', 'workspace-write', '--approval-policy', 'never', '-'])
        self.assertTrue(call['stdin'].startswith('Q?'))
        self.assertEqual(Path(call['cwd']).resolve(), self.project.resolve())
        self.assertEqual(call['env']['DSH_PERMISSION_MODE'], 'workspace-write')
        self.assertNotIn('OPENAI_API_KEY', call['env'])
        self.assertNotIn('DEEPSEEK_API_KEY', call['env'])
        self.assertNotIn('sk-should-not-leak', overlay.read_text())

    def test_session_identity_mismatch_is_not_success(self):
        self.scenario('completed', final_session='session-other')
        result = self.review()
        self.assertEqual(result['status'], 'needs_review')
        self.assertFalse(result['resumable'])

    def test_aborted_exit_one(self):
        self.scenario('aborted')
        result = self.review()
        self.assertEqual((result['status'], result['exit_code'], result['final_reason']), ('failed', 1, 'aborted'))
        self.assertFalse(result['resumable'])

    def test_provider_limit_is_quota_blocked(self):
        self.scenario('quota')
        result = self.review()
        self.assertEqual(result['status'], 'quota_blocked')
        self.assertIn('429', result['error'])

    def test_provider_without_credit_is_named_and_not_a_failure(self):
        self.scenario('credit')
        result = self.review()
        self.assertEqual((result['status'], result['credit_exhausted']), ('quota_blocked', True))
        self.assertIn('Provider morph', result['reason'])
        self.assertIn('402', result['error'])

    def test_402_without_credit_cause_or_only_in_stderr_stays_failed(self):
        for message, stderr in (('upstream error 402', ''), ('request 14025 failed: billing', ''),
                                ('request failed', '402 no credits')):
            events = [{'type': 'session', 'sessionId': 's'},
                      {'type': 'final', 'sessionId': 's', 'reason': {'kind': 'error', 'error': {'message': message}}}]
            result = dsh_expert.outcome(1, events, 0, None, stderr)
            self.assertEqual(result['status'], 'failed', message)
            self.assertNotIn('credit_exhausted', result)

    def test_error_without_final(self):
        self.scenario('error_no_final')
        result = self.review()
        self.assertEqual(result['status'], 'failed')
        self.assertIn('permissionPresets', result['error'])
        self.assertNotIn('response', result)

    def test_timeout_kills_process_group(self):
        self.scenario('hang')
        started = time.monotonic()
        result = self.review(timeout=2)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(result['status'], 'timed_out')
        pid = int((self.bin / 'child.pid').read_text())
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(.1)
        else:
            self.fail('descendant survived the process-group kill')
        # La session et les textes déjà validés survivent à la coupure ; jamais présentés comme réponse.
        self.assertTrue(result['resumable'])
        self.assertIn('reprise_followup', result['reason'])
        self.assertEqual(result['partial_response'], 'CONSTAT PARTIEL')
        self.assertNotIn('response', result)
        self.scenario('completed')
        again = self.review(thread_id=result['thread_id'])
        self.assertEqual((again['status'], again['thread_id']), ('finished', result['thread_id']))

    def test_time_spent_in_reprise_tests_extends_the_deadline(self):
        code = 'import time; time.sleep(1.5); print("fini")'
        run = lambda extra: dsh_expert.run([sys.executable, '-c', code], '.', dict(os.environ), '', .7, extra_time=extra)
        self.assertEqual(run(lambda: 20)[1].strip(), 'fini')
        with self.assertRaises(dsh_expert.TurnTimeout):
            run(lambda: 0)

    def test_test_tool_is_given_only_when_the_project_declares_its_tests(self):
        from project_registry import ProjectRegistry
        self.assertFalse(dsh_expert.verify_declared(self.state, self.project))  # aucun registre
        subprocess.run(['git', 'init', '-q', str(self.project)], check=True)
        with ProjectRegistry(self.state) as registry:
            project = registry.create('P', self.project, self.project)
            self.assertFalse(dsh_expert.verify_declared(self.state, self.project))
            registry.set_verify(project['id'], {'full': ['{python}', '-V']})
        self.assertEqual(self.review()['status'], 'finished')
        overlay = next((self.state / 'dsh-overlays').glob('route-*.yml')).read_text()
        entry = json.loads(overlay.splitlines()[-1].removeprefix('    - '))
        args = entry['config']['args']
        self.assertEqual(set(args[args.index('--tools') + 1].split(',')), {'reprise_verify', 'wait_result'})
        self.assertEqual(args[args.index('--caller-backend') + 1], 'dsh')
        self.assertFalse(entry['config']['failOnStartupError'])

    def test_finished_turn_does_not_wait_for_a_lingering_descendant(self):
        # Muet, puis bavard : aucun des deux ne retient ni ne fait perdre une réponse complète (#701).
        for child in ('sleep 60', 'while :; do echo bruit; done'):
            with self.subTest(child=child):
                answer = 'REPONSE ' + 'x' * 200000
                self.scenario('lingering', text=answer, child=child)
                started = time.monotonic()
                result = self.review(timeout=20)
                self.assertLess(time.monotonic() - started, 10)
                self.assertEqual((result['status'], result['response']), ('finished', answer))
                pid = int((self.bin / 'child.pid').read_text())
                for _ in range(50):
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        break
                    time.sleep(.1)
                else:
                    self.fail('descendant survived the end of the turn')

    def test_unicode_line_separators_and_invalid_bytes_keep_the_answer(self):
        answer = 'a\u2028b\u2029c\u0085d'
        self.scenario('raw', text=answer)
        result = self.review()
        self.assertEqual((result['status'], result['response']), ('finished', answer))
        self.scenario('raw', text=answer, noise='ff0a')
        result = self.review()
        self.assertEqual((result['status'], result['response'], result['invalid_lines']), ('finished', answer, 1))

    def test_cut_short_keeps_only_a_coherent_session(self):
        opened = json.dumps({'type': 'session', 'sessionId': 'session-a'}) + '\n'
        self.assertEqual(dsh_expert.cut_short('', None), {'usage': None})
        self.assertEqual(dsh_expert.cut_short('', 'session-a')['thread_id'], 'session-a')
        self.assertNotIn('resumable', dsh_expert.cut_short('', 'session-a'))
        self.assertNotIn('resumable', dsh_expert.cut_short(opened, 'session-b'))
        self.assertTrue(dsh_expert.cut_short(opened + '{"type":"te', 'session-a')['resumable'])  # ligne coupée
        long = json.dumps({'type': 'text', 'text': 'x' * dsh_expert.MAX_PARTIAL_CHARS + 'FIN'})
        kept = dsh_expert.cut_short(opened + long, None)
        self.assertTrue(kept['partial_truncated'])
        self.assertTrue(kept['partial_response'].endswith('FIN'))
        self.assertEqual(len(kept['partial_response']), dsh_expert.MAX_PARTIAL_CHARS)

    def test_followup_from_another_cwd_refused_by_dsh(self):
        first = self.review()
        result = self.review(root=self.other, thread_id=first['thread_id'])
        self.assertEqual(result['status'], 'failed')
        self.assertIn('was recorded in', result['error'])
        again = self.review(thread_id=first['thread_id'])
        self.assertEqual(again['status'], 'finished')
        self.assertEqual(again['thread_id'], first['thread_id'])
        self.assertIn('--session-id', self.calls()[-1]['argv'])


class BridgeRoute(Fixture):
    def bridge(self, root=None, **extra):
        bridge = Bridge(root or self.project, {}, self.state, dsh_program=str(self.program), **extra)
        self.addCleanup(bridge.close)
        return bridge

    def delegate(self, bridge, key, **extra):
        args = {'question': 'Q?', 'kind': 'expertise', 'request_key': key, 'backend': 'dsh'}
        args.update(extra)
        return bridge.call('reprise_delegate', args)

    def test_dsh_route_required_and_model_refused(self):
        # Décision opérateur 20/12 : si dsh_route est omis, la route auto (asi-cloud/asi1) est utilisée.
        bridge = self.bridge()
        defaulted = self.delegate(bridge, 'k-1')
        self.assertEqual(defaulted['status'], 'finished')
        self.assertEqual(defaulted['route'], {'provider': 'asi-cloud', 'model': 'asi1'})
        with self.assertRaises(ValueError):
            self.delegate(bridge, 'k-2', dsh_route=FLASH, model='sonnet')
        with self.assertRaisesRegex(ValueError, 'does not declare reasoning effort'):
            self.delegate(bridge, 'k-3', dsh_route=FLASH | {'effort': 'low'})
        with self.assertRaisesRegex(ValueError, 'only valid with backend dsh'):
            bridge.call('reprise_delegate', {'question': 'Q', 'kind': 'expertise', 'request_key': 'k-4',
                                             'backend': 'codex', 'dsh_route': FLASH})
        self.assertEqual(len(self.calls()), 1)

    def test_delegate_then_followup_same_route(self):
        bridge = self.bridge()
        first = self.delegate(bridge, 'k-10', dsh_route=FLASH)
        self.assertEqual((first['status'], first['backend'], first['automatic_fallback']), ('finished', 'dsh', False))
        thread = first['thread_id']
        follow = bridge.call('reprise_followup', {'question': 'Next', 'thread_id': thread, 'backend': 'dsh',
                                                  'request_key': 'k-11'})
        self.assertEqual(follow['status'], 'finished', follow)
        argv = self.calls()[-1]['argv']
        self.assertEqual(argv[argv.index('--session-id') + 1], thread)
        self.assertEqual(argv[argv.index('--permission-mode') + 1], 'workspace-write')
        self.assertEqual(argv[argv.index('--approval-policy') + 1], 'never')
        self.assertEqual(self.calls()[-1]['argv'][3], self.calls()[0]['argv'][3])  # même overlay
        with self.assertRaisesRegex(ValueError, 'new session'):
            bridge.call('reprise_followup', {'question': 'Next', 'thread_id': thread, 'backend': 'dsh',
                                             'request_key': 'k-12',
                                             'dsh_route': {'provider': 'morph', 'model': 'morph-glm53-744b'}})
        with self.assertRaises(ThreadNotOwned):
            bridge.call('reprise_followup', {'question': 'Next', 'thread_id': 'session-unknown', 'backend': 'dsh',
                                             'request_key': 'k-13'})

    def test_followup_after_a_synchronous_cut(self):
        bridge = self.bridge()
        self.scenario('hang')
        cut = self.delegate(bridge, 'k-15', dsh_route=FLASH, execution_seconds=2)
        self.assertEqual((cut['status'], cut['resumable']), ('timed_out', True))
        self.scenario('completed')
        follow = bridge.call('reprise_followup', {'question': 'Continue', 'thread_id': cut['thread_id'],
                                                  'backend': 'dsh', 'request_key': 'k-16'})
        self.assertEqual(follow['status'], 'finished', follow)
        self.assertEqual(follow['thread_id'], cut['thread_id'])

    def test_followup_from_other_project_not_owned(self):
        first = self.delegate(self.bridge(), 'k-20', dsh_route=FLASH)
        other = Bridge(self.other, {}, Path(self.temp.name) / 'state-other', dsh_program=str(self.program))
        self.addCleanup(other.close)
        with self.assertRaises(ThreadNotOwned):
            other.call('reprise_followup', {'question': 'Next', 'thread_id': first['thread_id'],
                                            'backend': 'dsh', 'request_key': 'k-21'})

    def test_unconfigured_and_never_substituted(self):
        bare = Bridge(self.project, {}, Path(self.temp.name) / 'state-bare')
        self.addCleanup(bare.close)
        with patch('apple_expert.configured', return_value=False):  # aucun candidat de repli
            result = self.delegate(bare, 'k-30', dsh_route=FLASH)
        self.assertEqual(result['status'], 'engine_unavailable')
        bridge = self.bridge(automatic_fallback_enabled=True)
        with patch.object(expert_mcp, 'review') as codex, patch.object(expert_mcp.claude_expert, 'review') as claude, \
                patch('apple_expert.configured', return_value=False):
            result = self.delegate(bridge, 'k-31', dsh_route=FLASH)
            self.profile('reprise-dsh', ['@deepseek-ai/dsh-base'])
            refused = self.delegate(bridge, 'k-32', dsh_route=FLASH)
        codex.assert_not_called()
        claude.assert_not_called()
        self.assertEqual(result['status'], 'finished')
        self.assertEqual(refused['status'], 'engine_unavailable')
        self.assertNotIn('served_route', refused)

    def _priced_bridge(self, channel_model):
        """Pont avec codex en quota_blocked et un prix corroboré pour channel_model."""
        import external_rankings
        import routing_events
        bridge = self.bridge(automatic_fallback_enabled=True)
        bridge.program = 'codex'
        routing_events.declare(bridge.db, 'codex', 'included')
        for model, channel in channel_model:
            for source in ('artificial-analysis', 'openrouter'):
                external_rankings.ingest(bridge.db, source, [{'model': model, 'metric': 'price_per_mtok',
                                                              'value': 0.001}], url='')
            bridge.db.execute('INSERT OR IGNORE INTO external_model_map VALUES (?,?)', (model, channel))
        bridge.db.commit()
        bridge._codex_catalog_cache = {'models': [{'model': 'gpt-6.1-sol', 'displayName': 'gpt-6.1-sol',
                                                   'supportedReasoningEfforts': ['medium']}],
                                       'source': 'live', 'updated_at': '2026-11-30T00:00:00+00:00', 'error': None}
        bridge._codex_catalog_time = time.monotonic()
        return bridge

    def overlay(self, call):
        argv = call['argv']
        return Path(argv[argv.index('--patch') + 1]).read_text()

    def test_included_auto_route_elected_without_effort(self):
        # #310 (30/11) : dsh élu route par route ; la route automatique
        # (asi-cloud/asi1, free, décision opérateur 12/12) est injectée SANS effort.
        # #827 : sans backend et avec default_chain=['dsh'], l'appel va directement à dsh.
        bridge = self._priced_bridge([('dsh-model', 'dsh')])
        bridge.default_chain = ['dsh']
        bridge.default_chains_by_kind = {}
        with patch.object(expert_mcp, 'review', return_value={'status': 'quota_blocked', 'reason': 'quota'}), \
             patch('apple_expert.configured', return_value=False):
            explicit = bridge.call('reprise_delegate', {'question': 'Q', 'kind': 'expertise', 'level': 'deep',
                                                        'request_key': 'k-40', 'backend': 'codex'})
            chained = bridge.call('reprise_delegate', {'question': 'Q', 'kind': 'expertise', 'request_key': 'k-41'})
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual((explicit['requested_route'], explicit['served_route']), ('codex', 'dsh'))
        self.assertEqual(chained['backend'], 'dsh')
        self.assertNotIn('requested_route', chained)
        for result, call in zip((explicit, chained), self.calls()):
            self.assertEqual(result['status'], 'finished', result)
            if 'served_route_detail' in result:
                self.assertEqual(result['served_route_detail'],
                                 {'provider': 'asi-cloud', 'model': 'asi1', 'billing': 'free'})
            self.assertEqual((result['route'], result['billing']), (backend_registry.auto_route('dsh'), 'free'))
            text = self.overlay(call)
            self.assertIn('"asi1"', text)
        import expert_router
        row = next(r for r in expert_router.eligible_backends(bridge, 'codex') if r['backend'] == 'dsh')
        self.assertEqual((row['billing'], row['auto_excluded_reason'], row['auto_route']),
                         ('free', None, backend_registry.auto_route('dsh')))

    def test_codex_refusal_never_served_by_light_backend_without_price(self):
        # Arbitrage coordinateur 30/11 (#310) : sans prix corroboré, seule une
        # route free/included de capacité comparable est servie ; jamais
        # foundation-models (léger, local), même configuré.
        import routing_events
        bridge = self._priced_bridge([])
        routing_events.declare(bridge.db, 'foundation-models', 'free')
        bridge.db.commit()
        args = {'question': 'Q', 'kind': 'expertise', 'backend': 'codex'}
        with patch.object(expert_mcp, 'review', return_value={'status': 'quota_blocked', 'reason': 'quota'}), \
             patch('apple_expert.configured', return_value=True), \
             patch('apple_expert.review', side_effect=AssertionError('AFM jamais servi')) as afm:
            served = bridge.call('reprise_delegate', dict(args, request_key='k-l1'))
            self.assertEqual((served['requested_route'], served['served_route']), ('codex', 'dsh'))
            self.assertEqual((served['substitution_reason'], served['served_billing'], served['price_basis']),
                             ('refusal:quota_blocked', 'free', 'none'))
            # Sans route comparable (dsh non configuré) : refus d'origine et
            # liste des routes éligibles, rien n'est lancé.
            bridge.dsh_program = None
            refused = bridge.call('reprise_delegate', dict(args, request_key='k-l2'))
        afm.assert_not_called()
        self.assertEqual(refused['status'], 'quota_blocked')
        self.assertNotIn('served_route', refused)
        rows = {r['backend']: r for r in refused['eligible_backends']}
        self.assertEqual(rows['foundation-models']['auto_excluded_reason'], 'light_without_price')
        self.assertEqual(len(self.calls()), 1)  # seul le tour dsh servi

    def test_paid_or_unknown_auto_route_never_elected(self):
        bridge = self._priced_bridge([('dsh-model', 'dsh')])
        bridge.default_chain = ['dsh']
        bridge.default_chains_by_kind = {}
        for route, reason in (({'provider': 'deepseek-official', 'model': 'deepseek-v4-pro'}, 'veto:paid'),
                              ({'provider': 'xiaomi', 'model': 'mimo-v2.6-pro'}, 'billing_unknown')):
            with self.subTest(route=route), patch.dict(backend_registry.AUTO_ROUTES, {'dsh': route}), \
                    patch.object(expert_mcp, 'review', return_value={'status': 'quota_blocked', 'reason': 'quota'}), \
                    patch('apple_expert.configured', return_value=False):
                for key, extra in (('a', {'backend': 'codex'}), ('b', {})):
                    result = bridge.call('reprise_delegate', {'question': 'Q', 'kind': 'expertise',
                                                              'request_key': 'k-p-%s-%s' % (route['provider'], key),
                                                              **extra})
                    expected = 'quota_blocked' if extra else 'no_admissible_route'
                    self.assertEqual(result['status'], expected)
                    self.assertNotIn('served_route', result)
                    row = next(r for r in result['eligible_backends'] if r['backend'] == 'dsh')
                    self.assertEqual(row['auto_excluded_reason'], reason)
                    self.assertIsNone(row['auto_route'])
        self.assertEqual(self.calls(), [])

    def test_named_paid_route_admitted_with_paid_billing(self):
        # #310 : une route nommée est admise quelle que soit sa classe ; la
        # classe est dans le reçu.
        bridge = self.bridge()
        for route, billing in (({'provider': 'deepseek-official', 'model': 'deepseek-v4-pro'}, 'paid'),
                               ({'provider': 'xiaomi', 'model': 'mimo-v2.6-pro'}, 'unknown'),
                               ({'provider': 'xiaomi-token-plan-ams', 'model': 'mimo-v2.6-pro'}, 'included'),
                               ({'provider': 'morph', 'model': 'morph-glm53-744b'}, 'unknown')):
            result = self.delegate(bridge, 'k-paid-' + route['provider'], dsh_route=route)
            self.assertEqual(result['status'], 'finished', result)
            self.assertEqual((result['billing'], result['billing_class'], result['automatic_fallback']),
                             (billing, billing, False))

    def test_failed_named_route_substituted_only_by_other_backend_and_said(self):
        # La cible dsh défaillante n'est jamais remplacée par une autre route
        # dsh ; un autre backend admissible la sert, reçu explicite.
        bridge = self._priced_bridge([('codex-model', 'codex')])
        self.profile('reprise-dsh', ['@deepseek-ai/dsh-base'])  # profil refusé -> engine_unavailable
        route = {'provider': 'deepseek-official', 'model': 'deepseek-v4-pro'}
        with patch.object(expert_mcp, 'review', return_value={'status': 'finished', 'response': 'ok'}) as codex, \
             patch('apple_expert.configured', return_value=False):
            result = self.delegate(bridge, 'k-50', dsh_route=route)
        self.assertEqual(self.calls(), [])
        codex.assert_called_once()
        self.assertEqual((result['requested_route'], result['served_route']), ('dsh', 'codex'))
        self.assertEqual(result['requested_route_detail'], route | {'billing': 'paid'})
        self.assertNotIn('served_route_detail', result)

    def test_provider_without_credit_warns_and_does_not_veto_asi1(self):
        import routing_events
        self.scenario('credit')
        bridge = self._priced_bridge([('codex-model', 'codex')])
        with patch.object(expert_mcp, 'review', return_value={'status': 'finished', 'response': 'ok'}), \
             patch('apple_expert.configured', return_value=False):
            result = self.delegate(bridge, 'k-credit', dsh_route=FLASH)
        self.assertEqual((result['served_route'], result['substitution_reason']), ('codex', 'refusal:quota_blocked'))
        self.assertIn('Provider morph', result['substitution_warning'])
        self.assertNotIn('refus-recent', routing_events.vetos(bridge.db, 'dsh'))
        # Même refus sur la route automatique elle-même : le canal est bien mis en attente.
        bridge._record_observed_refusal('dsh', {'status': 'quota_blocked', 'credit_exhausted': True,
                                                'route': {'provider': 'asi-cloud', 'model': 'asi1'}})
        self.assertIn('refus-recent', routing_events.vetos(bridge.db, 'dsh'))

    def test_backends_and_experts_list(self):
        bridge = self.bridge()
        backends = {row['id']: row for row in bridge.call('reprise_backends', {})['backends']}
        self.assertTrue(backends['dsh']['configured'])
        self.assertEqual((backends['dsh']['profile'], backends['dsh']['auto_route'], backends['dsh']['writes']),
                         ('reprise-dsh', True, True))
        self.assertEqual(backends['dsh']['automatic_route'], backend_registry.auto_route('dsh'))
        self.assertIn({'provider': 'deepseek-official', 'model': None, 'billing': 'paid'},
                      backends['dsh']['route_billing'])
        experts = {row['id']: row for row in bridge.call('reprise_experts_list', {})['backends']}
        self.assertTrue(experts['dsh']['measured_available'])

    def test_invalid_program_disables_only_dsh(self):
        bridge = Bridge(self.project, {}, self.state, dsh_program='relative/dsh')
        self.addCleanup(bridge.close)
        row = next(r for r in bridge.call('reprise_backends', {})['backends'] if r['id'] == 'dsh')
        self.assertFalse(row['configured'])
        self.assertIn('absolu', row['reason'])


class ConfigurationWarnings(Fixture):
    """DSH ignore en silence une entrée inconnue : le reçu le dit, la délégation a lieu."""

    def overlay(self):
        argv = self.calls()[-1]['argv']
        return Path(argv[argv.index('--patch') + 1]).read_text()

    def test_known_entries_give_no_warning(self):
        result = self.review()
        self.assertEqual(result['status'], 'finished')
        self.assertNotIn('configuration_warnings', result)
        self.assertIn('- id: tool-registry-ptc\n  disabled: false\n', self.overlay())

    def test_renamed_profile_entry_is_reported_without_path_and_ptc_kept(self):
        self.scenario('completed', ignored=[['/Users/x/.dsh/profiles/reprise-dsh/cordis.patch.yml', 'tool-executor']])
        result = self.review()
        self.assertEqual(result['status'], 'finished')
        self.assertEqual(len(result['configuration_warnings']), 1)
        self.assertIn('« tool-executor » du profil (cordis.patch.yml)', result['configuration_warnings'][0])
        self.assertNotIn('/Users', result['configuration_warnings'][0])
        self.assertIn('tool-registry-ptc', self.overlay())

    def test_renamed_ptc_entry_falls_back_to_classic_tools(self):
        self.scenario('completed', ignored=[['overlay', 'tool-registry-ptc']])
        result = self.review()
        self.assertEqual(result['status'], 'finished')
        self.assertIn('Mode PTC non demandé', result['configuration_warnings'][-1])
        self.assertNotIn('tool-registry', self.overlay())
        self.assertEqual(result['overlay_digest'], hashlib.sha256(self.overlay().encode()).hexdigest())

    def test_failed_check_never_blocks_the_turn(self):
        self.scenario('completed', dump_code=1, ignored=[['overlay', 'tool-registry-ptc']])
        result = self.review()
        self.assertEqual(result['status'], 'finished')
        self.assertNotIn('configuration_warnings', result)


class ActivityTests(unittest.TestCase):
    """Avancement affiché par le chat Pilotage pendant le tour (#725)."""

    def test_labels_never_show_command_nor_secret(self):
        call = {'type': 'tool_call', 'tool': 'bash', 'input': {'command': 'cat .env', 'description': 'Lit la branche'}}
        self.assertEqual(dsh_expert.activity(call), 'exécute une commande : Lit la branche')
        call['input']['description'] = 'jeton ghp_' + 'a' * 24
        self.assertEqual(dsh_expert.activity(call), 'exécute une commande')
        self.assertEqual(dsh_expert.activity({'type': 'tool_call', 'tool': 'autre', 'input': 'x'}), "utilise l'outil autre")
        program = {'type': 'tool_call', 'tool': 'run_code', 'input': {'code': 'x', 'description': 'Compte les tests'}}
        self.assertEqual(dsh_expert.activity(program), 'exécute un programme : Compte les tests')
        self.assertEqual(dsh_expert.activity({'type': 'status', 'phase': 'step_start'}), 'réfléchit')
        self.assertIsNone(dsh_expert.activity({'type': 'text', 'text': 'réponse'}))

    def test_reported_during_the_turn_and_output_unchanged(self):
        code = ('import json,sys,time\n'
                'print(json.dumps({"type":"tool_call","tool":"read"})[:12],end="",flush=True); time.sleep(.3)\n'
                'print(json.dumps({"type":"tool_call","tool":"read"})[12:],flush=True); time.sleep(.6)\n'
                'print("illisible"); print("[]"); print(json.dumps({"type":"tool_call","tool":"grep"}))')
        seen = []
        def show(text):
            seen.append((text, time.monotonic()))
            raise RuntimeError('affichage en panne')
        with patch.object(dsh_expert, 'on_activity', show):
            status, output, _ = dsh_expert.run([sys.executable, '-c', code], '.', dict(os.environ), '', 20)
        self.assertEqual([text for text, _ in seen], ['lit un fichier', 'cherche dans le projet'])
        self.assertGreater(seen[1][1] - seen[0][1], .3)
        self.assertEqual((status, len(output.splitlines())), (0, 4))


class HardeningTests(Fixture):
    def test_operator_command_quotes_shell_metacharacters(self):
        cmd = dsh_expert.operator_command("/tmp/dsh'$(id)", 'my profile')
        self.assertIn("'/tmp/dsh'\"'\"'$(id)'", cmd)
        self.assertIn("'my profile'", cmd)

    def test_preflight_returns_engine_unavailable_on_oserror(self):
        with patch.object(Path, 'is_file', side_effect=PermissionError('sandbox')):
            res = dsh_expert.preflight(str(self.program), 'reprise-dsh', home=self.home)
        self.assertEqual(res['status'], 'engine_unavailable')

    def test_write_overlay_closes_descriptor_on_error_and_review_catches_oserror(self):
        closed = []
        real_close = os.close

        def spy_close(fd):
            closed.append(fd)
            return real_close(fd)

        with patch('dsh_expert.os.fchmod', side_effect=OSError('chmod failed')), \
             patch('dsh_expert.os.close', side_effect=spy_close):
            with self.assertRaises(OSError):
                dsh_expert.write_overlay(self.state, FLASH['provider'], FLASH['model'])
        self.assertEqual(len(closed), 1)

        with patch('dsh_expert.write_overlay', side_effect=PermissionError('ro state')):
            res = self.review()
        self.assertEqual(res['status'], 'engine_unavailable')
        self.assertIn('PermissionError', res['reason'])

    def test_write_overlay_refuses_symlink_in_state_chain(self):
        outside = Path(self.temp.name) / 'outside'
        outside.mkdir()
        (outside / 'x').write_text('x')
        link = Path(self.temp.name) / 'state-lien'
        link.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(filesystem_guards.FilesystemGuardError, 'Lien symbolique refusé'):
            dsh_expert.write_overlay(link, FLASH['provider'], FLASH['model'])
        self.assertTrue((outside / 'x').exists())
        self.assertFalse((link / dsh_expert.OVERLAY_DIR).exists())

    def test_outcome_rejects_invalid_session_id_and_detects_stderr_quota(self):
        bad_events = [
            {'type': 'session', 'sessionId': 'bad session id!', 'cwd': str(self.project)},
            {'type': 'final', 'sessionId': 'bad session id!', 'reason': {'kind': 'completed'}, 'text': 'ok'},
        ]
        res = dsh_expert.outcome(0, bad_events, 0, None, '')
        self.assertEqual(res['status'], 'needs_review')
        self.assertNotIn('thread_id', res)

        quota_events = [
            {'type': 'session', 'sessionId': 'sess-1', 'cwd': str(self.project)},
            {'type': 'final', 'sessionId': 'sess-1', 'reason': {'kind': 'error', 'error': {}}},
        ]
        qres = dsh_expert.outcome(1, quota_events, 0, None, 'HTTP 429 rate limit exceeded')
        self.assertEqual(qres['status'], 'quota_blocked')
        self.assertIn('429', qres['error'])

    def test_outcome_classifies_quota_blocked_after_1000_chars_and_in_stderr(self):
        long_msg = ('x' * 1050) + ' upstream rate limit exceeded'
        events = [
            {'type': 'session', 'sessionId': 'sess-1', 'cwd': str(self.project)},
            {'type': 'final', 'sessionId': 'sess-1', 'reason': {'kind': 'error', 'error': {'message': long_msg}}},
        ]
        res = dsh_expert.outcome(1, events, 0, None, '')
        self.assertEqual(res['status'], 'quota_blocked')
        self.assertEqual(len(res['error']), 1000)

        events2 = [
            {'type': 'session', 'sessionId': 'sess-1', 'cwd': str(self.project)},
            {'type': 'final', 'sessionId': 'sess-1', 'reason': {'kind': 'error', 'error': {'message': 'request failed'}}},
        ]
        res2 = dsh_expert.outcome(1, events2, 0, None, 'HTTP 429 quota exceeded')
        self.assertEqual(res2['status'], 'quota_blocked')

    def test_child_environment_wires_local_checkpoint_token_and_strips_api_keys(self):
        with tempfile.TemporaryDirectory() as run_root:
            token_file = Path(run_root) / 'checkpoint-completions.token'
            token_file.write_text('local-loopback-tok\n', encoding='utf-8')
            token_file.chmod(0o600)
            with patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'sk-ant', 'OPENAI_API_KEY': 'sk-oai',
                                         'REPRISE_CHECKPOINT_TOKEN': ''}, clear=False):
                env = dsh_expert.child_environment(checkpoint_run_root=run_root)
                self.assertEqual(env['REPRISE_CHECKPOINT_TOKEN'], 'local-loopback-tok')
                self.assertNotIn('ANTHROPIC_API_KEY', env)
                self.assertNotIn('OPENAI_API_KEY', env)
                token_file.chmod(0o644)
                env_open = dsh_expert.child_environment(checkpoint_run_root=run_root)
                self.assertNotIn('REPRISE_CHECKPOINT_TOKEN', env_open)
                link_root = Path(run_root) / 'link-root'
                link_root.mkdir()
                (link_root / 'checkpoint-completions.token').symlink_to(token_file)
                token_file.chmod(0o600)
                env_link = dsh_expert.child_environment(checkpoint_run_root=link_root)
                self.assertNotIn('REPRISE_CHECKPOINT_TOKEN', env_link)


if __name__ == '__main__':
    unittest.main()
