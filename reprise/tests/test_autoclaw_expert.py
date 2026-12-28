"""#321 : route Reprise → AutoClaw v2 (zcode headless), avec un faux « node ».

Aucun AutoClaw réel, aucune inférence, aucun réseau : l'application est une
arborescence temporaire dont le node est tests/fixtures/fake_zcode_node.py.
"""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import autoclaw_expert
import expert_mcp
from expert_mcp import Bridge, ThreadNotOwned

FAKE = Path(__file__).parent / 'fixtures' / 'fake_zcode_node.py'
ROUTE = {'provider': 'account:zai-individual-coding-plan', 'model': 'GLM-5.3'}
BUILTIN = {'schemaVersion': 1, 'revision': 1, 'config': {
    'providerConfigRules': {'templateRules': [], 'providerRules': []},
    'modelConfigRules': {'builtinProviderModelRules': [
        {'providerId': 'account:zai-individual-coding-plan', 'modelId': 'GLM-5.3', 'config': {'enabled': True}},
        {'providerId': 'account:zai-individual-coding-plan', 'modelId': 'GLM-OFF', 'config': {'enabled': False}},
        {'providerId': 'account:zai-individual-coding-plan', 'modelId': 'GLM-5.3-Flash', 'config': {'enabled': True}},
        {'providerId': 'account:zai-start-plan', 'modelId': 'zai_auto', 'config': {'enabled': True}}]}}}


class FakeAutoClaw(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.app = base / 'AutoClaw2.app'
        node = self.app / autoclaw_expert.NODE
        node.parent.mkdir(parents=True)
        node.write_text('#!' + sys.executable + '\n' + FAKE.read_text(encoding='utf-8'), encoding='utf-8')
        node.chmod(0o755)
        zcode = self.app / autoclaw_expert.ZCODE
        zcode.parent.mkdir(parents=True)
        zcode.write_text('// faux zcode\n', encoding='utf-8')
        builtin = self.app / autoclaw_expert.BUILTIN
        builtin.parent.mkdir(parents=True)
        builtin.write_text(json.dumps(BUILTIN), encoding='utf-8')
        with open(self.app / 'Contents' / 'Info.plist', 'wb') as sink:
            plistlib.dump({'CFBundleShortVersionString': autoclaw_expert.PINNED_APP_VERSION}, sink)
        self.pin = patch.object(autoclaw_expert, 'PINNED_ZCODE_SHA256', hashlib.sha256(zcode.read_bytes()).hexdigest())
        self.pin.start()
        self.addCleanup(self.pin.stop)
        self.home = base / 'autoclaw-home'
        credentials = autoclaw_expert.credentials_path(self.home)
        credentials.parent.mkdir(parents=True)
        credentials.write_text('{}', encoding='utf-8')  # présence seulement : jamais lu
        self.root = base / 'project'
        self.root.mkdir()
        (self.root / 'notes.txt').write_text('contexte', encoding='utf-8')
        self.state = base / 'state'
        self.state.mkdir(mode=0o700)
        self.state.chmod(0o700)
        self.behave()

    def behave(self, **values):
        (self.app / 'behavior.json').write_text(json.dumps(values), encoding='utf-8')

    def calls(self):
        path = self.app / 'calls.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def review(self, question='Analyse le projet.', **kwargs):
        options = {'route': ROUTE, 'home': str(self.home), 'state': self.state} | kwargs
        return autoclaw_expert.review(str(self.app), self.root, question, **options)


class Review(FakeAutoClaw):
    def test_success_receipt(self):
        result = self.review()
        self.assertEqual(result['status'], 'finished', result)
        self.assertTrue(result['thread_id'].startswith('sess_'))
        self.assertEqual(result['response'], 'Réponse AutoClaw.')
        self.assertEqual(result['usage'], {'inputTokens': 10, 'outputTokens': 5})
        self.assertEqual(result['route'], ROUTE)
        self.assertEqual(result['billing'], 'included')  # #310 : Z.ai Coding Plan individuel
        self.assertIs(result['effective_model_verified'], False)
        self.assertIs(result['automatic_fallback'], False)
        self.assertRegex(result['config_digest'], '^[0-9a-f]{64}$')
        self.assertIs(result['config_rewritten'], False)
        self.assertEqual(result['engine_version']['app'], autoclaw_expert.PINNED_APP_VERSION)
        argv = self.calls()[0]['argv']
        self.assertEqual(argv[0], str(self.app / autoclaw_expert.ZCODE))
        for token in ('--mode', 'plan', '--output-format', 'stream-json', '--workflow-mode', 'disabled'):
            self.assertIn(token, argv)
        self.assertEqual(argv[argv.index('--cwd') + 1], str(self.root.resolve()))
        disallowed = next(arg for arg in argv if arg.startswith('--disallowed-tools='))
        for tool in ('Write', 'Edit', 'Bash', 'CreateWorkflow', 'AmendWorkflow', 'ExitPlanMode', 'AskUserQuestion'):
            self.assertIn(tool, disallowed.split('=', 1)[1].split(','))
        self.assertFalse(any(arg.startswith('--resume') for arg in argv))

    def test_exit_zero_with_empty_response_is_not_success(self):
        self.behave(response='   ')
        self.assertEqual(self.review()['status'], 'needs_review')

    def test_type_other_than_result_is_not_success(self):
        for mode in ('wrong_type', 'json_summary', 'two_results'):
            with self.subTest(mode=mode):
                self.behave(mode=mode)
                self.assertNotEqual(self.review()['status'], 'finished')

    def test_projection_status(self):
        self.behave(status='error')
        self.assertEqual(self.review()['status'], 'failed')
        self.behave(status='running')
        self.assertEqual(self.review()['status'], 'needs_review')
        self.behave(status='completed')
        self.assertEqual(self.review()['status'], 'finished')

    def test_exit_codes(self):
        self.behave(mode='exit1', error='429 rate limit reached')
        self.assertEqual(self.review()['status'], 'quota_blocked')
        self.behave(mode='exit1', error='boom')
        self.assertEqual(self.review()['status'], 'failed')
        self.behave(mode='signal')
        result = self.review()
        self.assertEqual(result['status'], 'failed')
        self.assertIn('SIGTERM', result['reason'])

    def test_timeout_kills_process_group(self):
        self.behave(mode='timeout')
        started = time.monotonic()
        result = self.review(timeout=2)
        self.assertEqual(result['status'], 'timed_out')
        self.assertLess(time.monotonic() - started, 10)
        pid = int((self.app / 'child.pid').read_text())
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(.1)
        else:
            self.fail('descendant survived the process-group kill')

    def test_resume_passes_same_session(self):
        first = self.review()
        second = self.review(question='Et ensuite ?', thread_id=first['thread_id'])
        self.assertEqual(second['status'], 'finished')
        self.assertEqual(second['thread_id'], first['thread_id'])
        self.assertIn('--resume=' + first['thread_id'], self.calls()[-1]['argv'])

    def test_resume_identity_mismatch(self):
        self.behave(force_session='sess_other')
        result = self.review(thread_id='sess_requested')
        self.assertEqual(result['status'], 'needs_review')

    def test_invalid_resume_identity_refused(self):
        with self.assertRaises(ValueError):
            self.review(thread_id='../etc')

    def test_routes_auto_or_absent_refused(self):
        for route in ({'provider': 'account:zai-start-plan', 'model': 'zai_auto'},
                      {'provider': 'zai', 'model': 'auto'}, {'model': 'GLM-5.3'},
                      {'provider': 'p', 'model': 'm', 'effort': 'high'}):
            with self.subTest(route=route), self.assertRaises(ValueError):
                self.review(route=route)
        for route in ({'provider': 'account:zai-individual-coding-plan', 'model': 'GLM-OFF'},
                      {'provider': 'account:other', 'model': 'GLM-5.3'}):
            with self.subTest(route=route):
                self.assertEqual(self.review(route=route)['status'], 'route_refused')
        self.assertEqual(self.calls(), [])

    def test_child_environment_is_allowlisted(self):
        hostile = {'ZCODE_TELEMETRY_DEVICE_MID': 'x', 'OTEL_EXPORTER_OTLP_ENDPOINT': 'http://x',
                   'OPENAI_API_KEY': 'k', 'ZCODE_HOME': '/tmp/x', 'ZCODE_CREDENTIAL_SECRET': 's',
                   'ZCODE_BUILTIN_PROVIDER_BUNDLED_CONFIG_FILE': '/tmp/b'}
        with patch.dict(os.environ, hostile):
            self.assertEqual(self.review()['status'], 'finished')
        env = self.calls()[0]['env']
        for key in hostile:
            self.assertNotIn(key, env)
        self.assertFalse([key for key in env if key.startswith(('OTEL_', 'ZCODE_TELEMETRY'))])
        self.assertEqual(env['HOME'], str(self.home))
        self.assertEqual(env['ZCODE_DATA_BASE_DIR'], str(self.home))
        self.assertEqual(env['ZCODE_STORAGE_DIR'], str(self.home / '.zcode'))
        for key in ('ZCODE_BUILTIN_PROVIDER_CONFIG_FILE', 'ZCODE_PERSONAL_PROVIDER_CONFIG_FILE'):
            self.assertTrue(env[key].startswith(str(self.state / autoclaw_expert.CONFIG_DIR)), key)

    def test_generated_config_private_and_canonical(self):
        captured = {}
        original = autoclaw_expert.run

        def spy(argv, cwd, env, timeout):
            personal = Path(env['ZCODE_PERSONAL_PROVIDER_CONFIG_FILE'])
            captured['personal'] = json.loads(personal.read_text())
            captured['modes'] = [stat.S_IMODE(Path(env[key]).stat().st_mode) for key in
                                 ('ZCODE_BUILTIN_PROVIDER_CONFIG_FILE', 'ZCODE_PERSONAL_PROVIDER_CONFIG_FILE')]
            return original(argv, cwd, env, timeout)
        with patch.object(autoclaw_expert, 'run', spy):
            result = self.review()
        self.assertEqual(captured['modes'], [0o600, 0o600])
        self.assertEqual(list(captured['personal']['config']),
                         ['providerConfigRules', 'modelConfigRules', 'defaultModelSelection'])
        self.assertEqual(captured['personal']['config']['defaultModelSelection'],
                         {'providerId': ROUTE['provider'], 'modelId': ROUTE['model']})
        builtin = list((self.state / autoclaw_expert.CONFIG_DIR).glob('builtin-*.json'))
        self.assertEqual(len(builtin), 1)
        self.assertEqual(hashlib.sha256(builtin[0].read_bytes()).hexdigest(), result['builtin_sha256'])
        self.assertEqual(list((self.state / autoclaw_expert.CONFIG_DIR).glob('personal-*.json')), [])

    def test_config_rewrite_is_reported(self):
        self.behave(mode='touch_config')
        result = self.review()
        self.assertIs(result['config_rewritten'], True)
        self.assertNotEqual(result['personal_sha256_after'], result['personal_sha256'])

    def test_no_write_outside_reprise_state(self):
        def snapshot(folder):
            return sorted(str(path.relative_to(folder)) for path in Path(folder).rglob('*'))
        before_root, before_home = snapshot(self.root), snapshot(self.home)
        self.assertEqual(self.review()['status'], 'finished')
        self.assertEqual(snapshot(self.root), before_root)
        self.assertEqual(snapshot(self.home), before_home)
        written = snapshot(self.state)
        self.assertTrue(written and all(name.startswith(autoclaw_expert.CONFIG_DIR) for name in written), written)

    def test_missing_credentials_gives_operator_command(self):
        autoclaw_expert.credentials_path(self.home).unlink()
        result = self.review()
        self.assertEqual(result['status'], 'engine_unavailable')
        self.assertIn('login zai', result['operator_action'])
        self.assertIn('ZCODE_DATA_BASE_DIR=' + str(self.home), result['operator_action'])
        self.assertIn('HOME=' + str(self.home), result['operator_action'])
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.state / autoclaw_expert.CONFIG_DIR).exists())

    def test_unpinned_version_refused(self):
        # Décision opérateur 20/12 : version non épinglée = avertissement dans le reçu (pas un refus).
        (self.app / autoclaw_expert.ZCODE).write_text('// autre version\n', encoding='utf-8')
        result = self.review()
        self.assertEqual(result['status'], 'finished')
        self.assertEqual(result['engine_version']['zcode'], 'unknown')
        self.assertIs(result['engine_version_pinned'], False)
        self.assertIn('non épinglée', result['warning'])

    def test_dotenv_on_project_path_refused(self):
        (self.root / '.env').write_text('SECRET=1\n', encoding='utf-8')
        result = self.review()
        self.assertEqual(result['status'], 'engine_unavailable')
        self.assertIn('.env', result['reason'])
        self.assertEqual(self.calls(), [])

    def test_project_zcode_config_refused(self):
        for relative in ('zcode.json', '.zcode/config.json'):
            with self.subTest(relative=relative):
                path = self.root / relative
                path.parent.mkdir(exist_ok=True)
                path.write_text('{}', encoding='utf-8')
                result = self.review()
                self.assertEqual(result['status'], 'engine_unavailable')
                self.assertIn('MCP', result['reason'])
                path.unlink()
        # Découverte jusqu'à la racine git : une config du dépôt parent compte.
        (self.root / '.git').mkdir()
        nested = self.root / 'sub'
        nested.mkdir()
        (self.root / 'zcode.json').write_text('{}', encoding='utf-8')
        self.assertEqual(autoclaw_expert.project_configs(nested), [(self.root / 'zcode.json').resolve()])
        self.assertEqual(self.calls(), [])

    def test_agent_profiles_refused_project_and_home(self):
        # #493 : un profil d'agent zcode peut lancer un sous-agent en yolo.
        for folder in (self.root / '.zcode' / 'agents', self.home / '.zcode' / 'agents'):
            with self.subTest(folder=str(folder)):
                folder.mkdir(parents=True)
                result = self.review()
                self.assertEqual(result['status'], 'engine_unavailable')
                self.assertIn("Profils d'agents", result['reason'])
                folder.rmdir()
        self.assertEqual(self.calls(), [])

    def test_agent_profiles_symlink_counts_as_present(self):
        (self.root / '.zcode').mkdir()
        (self.root / '.zcode' / 'agents').symlink_to(self.root / 'absent')
        self.assertEqual(autoclaw_expert.agent_profiles(self.root, self.home),
                         [self.root.resolve() / '.zcode' / 'agents'])

    def test_session_and_subagent_tools_are_withdrawn(self):
        # #493 : outils de contrôle de session (fuite entre délégations) et
        # sous-agents, nouveaux dans le bundle 2.7.1.
        for tool in ('ListSessions', 'ReadSession', 'WaitSessions', 'CreateSession', 'ForkSession',
                     'SendToSession', 'InterruptSession', 'RenameSession', 'TaskStop',
                     'DeferredToolCall', 'SuggestPluginInstall', 'Agent', 'Task'):
            self.assertIn(tool, autoclaw_expert.DISALLOWED_TOOLS)

    def test_pin_targets_271_bundle(self):
        self.assertEqual(autoclaw_expert.PINNED_APP_VERSION, '2.7.1')
        self.assertEqual(self.pin.temp_original,
                         '80081453c862847d51197f20418823c8585212644f7ca5feeeefe323bb770769')

    @unittest.skipUnless(os.access('/usr/bin/openssl', os.X_OK), 'openssl absent')
    def test_login_command_creates_a_private_secret_once(self):
        # #767 : sans Trousseau ni ce fichier, AutoClaw2 refuse la connexion.
        home = Path(self.temp.name) / "home d'essai"
        command = autoclaw_expert.secret_command(home)
        self.assertIn(command, autoclaw_expert.operator_command(home=home))
        secret = home / '.zcode' / 'v2' / 'credential-secret'
        subprocess.run(['/bin/sh', '-c', command], check=True)
        first = secret.read_text()
        self.assertEqual(secret.stat().st_mode & 0o777, 0o600)
        self.assertGreaterEqual(len(first.strip()), 32)
        subprocess.run(['/bin/sh', '-c', command], check=True)
        self.assertEqual(secret.read_text(), first)

    def test_auth_failure_carries_operator_command(self):
        self.behave(mode='exit1', error='Not logged in: run zcode login')
        result = self.review()
        self.assertEqual(result['status'], 'failed')
        self.assertIn('login zai', result['operator_action'])

    def test_prompt_never_slash_command_nor_option(self):
        for question in ('/logout', '--help', '-p x'):
            with self.subTest(question=question):
                self.assertEqual(self.review(question=question)['status'], 'finished')
                prompt = next(arg for arg in self.calls()[-1]['argv'] if arg.startswith('--prompt='))
                text = prompt.split('=', 1)[1]
                self.assertTrue(text.startswith(autoclaw_expert.PROMPT_HEADER))
                self.assertIn(question, text)
                self.assertNotIn(question, [arg for arg in self.calls()[-1]['argv']])

    def test_explicit_paths_are_appended(self):
        self.review(paths_=['notes.txt'])
        prompt = next(arg for arg in self.calls()[-1]['argv'] if arg.startswith('--prompt='))
        self.assertIn('contexte', prompt)


class BridgeRoute(FakeAutoClaw):
    def setUp(self):
        super().setUp()
        self.bridge = Bridge(str(self.root), {}, self.state, autoclaw_program=str(self.app), autoclaw_home=str(self.home))
        self.addCleanup(self.bridge.db.close)

    def call(self, name, args):
        return self.bridge.call(name, {'request_key': str(uuid.uuid4()), **args})

    def test_route_required_and_scoped(self):
        # Décision opérateur 20/12 : si autoclaw_route est omis, la route auto (GLM-5.3) est utilisée.
        defaulted = self.call('reprise_delegate', {'kind': 'expertise', 'backend': 'autoclaw', 'question': 'q'})
        self.assertEqual(defaulted['status'], 'finished')
        self.assertEqual(defaulted['route'], ROUTE)
        with self.assertRaisesRegex(ValueError, 'only valid with backend autoclaw'):
            self.call('reprise_delegate', {'kind': 'expertise', 'backend': 'codex', 'question': 'q', 'autoclaw_route': ROUTE})
        with self.assertRaisesRegex(ValueError, 'absent from the AutoClaw builtin'):
            self.call('reprise_delegate', {'kind': 'expertise', 'backend': 'autoclaw', 'question': 'q',
                                           'autoclaw_route': {'provider': 'account:x', 'model': 'GLM-5.3'}})
        self.assertEqual(len(self.calls()), 1)

    def test_delegate_then_followup_same_session(self):
        first = self.call('reprise_delegate', {'kind': 'expertise', 'backend': 'autoclaw', 'question': 'q',
                                               'autoclaw_route': ROUTE})
        self.assertEqual(first['status'], 'finished', first)
        self.assertEqual(first['backend'], 'autoclaw')
        row = self.bridge.db.execute('SELECT program,home,cwd,provider,model FROM autoclaw_expert_routes WHERE id=?',
                                     (first['thread_id'],)).fetchone()
        self.assertEqual(row, (str(self.app), str(self.home), str(self.root.resolve()), ROUTE['provider'], ROUTE['model']))
        second = self.call('reprise_followup', {'backend': 'autoclaw', 'thread_id': first['thread_id'], 'question': '/logout'})
        self.assertEqual(second['status'], 'finished', second)
        self.assertEqual(second['thread_id'], first['thread_id'])
        argv = self.calls()[-1]['argv']
        self.assertIn('--resume=' + first['thread_id'], argv)
        self.assertTrue(next(arg for arg in argv if arg.startswith('--prompt=')).startswith(
            '--prompt=' + autoclaw_expert.PROMPT_HEADER))
        with self.assertRaisesRegex(ValueError, 'differs from the session route'):
            self.call('reprise_followup', {'backend': 'autoclaw', 'thread_id': first['thread_id'], 'question': 'q',
                                           'autoclaw_route': {'provider': 'account:zai-individual-coding-plan',
                                                              'model': 'GLM-5.3-Flash'}})
        with self.assertRaises(ThreadNotOwned):
            self.call('reprise_followup', {'backend': 'autoclaw', 'thread_id': 'sess_unknown', 'question': 'q'})

    def test_backends_listing_and_unconfigured(self):
        rows = {row['id']: row for row in self.bridge.call('reprise_backends', {})['backends']}
        self.assertTrue(rows['autoclaw']['configured'])
        self.assertIs(rows['autoclaw']['auto_route'], True)  # #310 : élu route par route
        self.assertEqual(rows['autoclaw']['automatic_route'], ROUTE)
        self.assertEqual(rows['autoclaw']['writes'], False)
        listed = {row['id']: row for row in self.bridge.call('reprise_experts_list', {})['backends']}
        self.assertTrue(listed['autoclaw']['measured_available'])
        bare = Bridge(str(self.root), {}, Path(self.temp.name) / 'state-bare')
        self.addCleanup(bare.db.close)
        rows = {row['id']: row for row in bare.call('reprise_backends', {})['backends']}
        self.assertFalse(rows['autoclaw']['configured'])
        self.assertIn('--autoclaw-program', rows['autoclaw']['reason'])
        with patch('apple_expert.configured', return_value=False):  # aucun candidat de repli
            result = bare.call('reprise_delegate', {'request_key': str(uuid.uuid4()), 'kind': 'expertise',
                                                    'backend': 'autoclaw', 'question': 'q', 'autoclaw_route': ROUTE})
        self.assertEqual(result['status'], 'engine_unavailable')

    def test_failure_without_candidate_not_substituted(self):
        self.behave(mode='exit1', error='boom')
        bridge = Bridge(str(self.root), {}, Path(self.temp.name) / 'state-fallback', autoclaw_program=str(self.app),
                        autoclaw_home=str(self.home), automatic_fallback_enabled=True)
        self.addCleanup(bridge.db.close)
        result = bridge.call('reprise_delegate', {'request_key': str(uuid.uuid4()), 'kind': 'expertise',
                                                  'backend': 'autoclaw', 'question': 'q', 'autoclaw_route': ROUTE})
        self.assertEqual(result['backend'], 'autoclaw')
        self.assertEqual(result['status'], 'failed')
        self.assertNotIn('served_backend', result)

    def test_budgets_wait_admitted_execution_bounds_turn(self):
        seen = []
        original = autoclaw_expert.review
        def spy(*args, **kwargs):
            seen.append(kwargs['timeout'])
            return original(*args, **kwargs)
        base = {'kind': 'expertise', 'backend': 'autoclaw', 'question': 'q', 'autoclaw_route': ROUTE}
        with patch.object(autoclaw_expert, 'review', spy):
            self.assertEqual(self.call('reprise_delegate', base | {'wait_seconds': 30})['status'], 'finished')
            self.call('reprise_delegate', base | {'execution_seconds': 45, 'wait_seconds': 60})
            self.call('reprise_delegate', base | {'execution_seconds': 5000, 'wait_seconds': 6000})
        self.assertEqual(seen, [autoclaw_expert.DEFAULT_TIMEOUT, 45, autoclaw_expert.MAX_TIMEOUT])
        with self.assertRaises(expert_mcp.BudgetNotSupported):
            self.call('reprise_delegate', base | {'inactivity_seconds': 10})

    def test_router_elects_only_the_included_auto_route(self):
        # #310 (30/11) : autoclaw élu via sa route automatique included
        # (Z.ai Coding Plan individuel / GLM-5.3), présente dans le builtin.
        import backend_registry
        import expert_router
        rows = {row['backend']: row for row in expert_router.eligible_backends(self.bridge, 'codex')}
        self.assertEqual((rows['autoclaw']['billing'], rows['autoclaw']['auto_route']), ('included', ROUTE))
        # #310 : route included servie sans prix externe corroboré, en cible
        # explicite comme par la chaîne par défaut.
        self.assertIsNone(rows['autoclaw']['auto_excluded_reason'], rows['autoclaw'])
        with patch('apple_expert.configured', return_value=False):  # foundation-models précède autoclaw
            self.assertEqual(expert_router.substitute_for_target(self.bridge, 'codex'), 'autoclaw')
        self.assertEqual(expert_router.chain_candidates(self.bridge, ['autoclaw', 'codex']), 'autoclaw')
        # Route automatique non déclarée (unknown) ou absente du builtin : jamais élue.
        for route, reason in (({'provider': 'account:zai-team-coding-plan', 'model': 'GLM-5.3'}, 'billing_unknown'),):
            with patch.dict(backend_registry.AUTO_ROUTES, {'autoclaw': route}):
                self.assertIsNone(expert_router.chain_candidates(self.bridge, ['autoclaw']))
                row = next(r for r in expert_router.eligible_backends(self.bridge, 'codex') if r['backend'] == 'autoclaw')
                self.assertEqual(row['auto_excluded_reason'], reason)
        with patch.dict(backend_registry.AUTO_ROUTES, {'autoclaw': {'provider': 'account:zai-individual-coding-plan',
                                                                     'model': 'GLM-OFF'}}):
            self.assertIsNone(expert_router.chain_candidates(self.bridge, ['autoclaw']))
            row = next(r for r in expert_router.eligible_backends(self.bridge, 'codex') if r['backend'] == 'autoclaw')
            self.assertEqual(row['auto_excluded_reason'], 'auto_route_unavailable')

    def test_named_route_billing_in_receipt(self):
        result = self.call('reprise_delegate', {'kind': 'expertise', 'backend': 'autoclaw', 'question': 'q',
                                                'autoclaw_route': ROUTE})
        self.assertEqual((result['billing'], result['billing_class']), ('included', 'included'))
        result = self.call('reprise_delegate', {'kind': 'expertise', 'backend': 'autoclaw', 'question': 'q',
                                                'autoclaw_route': {'provider': 'account:zai-individual-coding-plan',
                                                                   'model': 'GLM-5.3-Flash'}})
        self.assertEqual(result['billing'], 'included')

    def test_tool_schema_exposes_backend_and_route(self):
        tools = {tool['name']: tool for tool in self.bridge.dispatch({'method': 'tools/list'})['tools']}
        for name in ('reprise_delegate', 'reprise_followup'):
            properties = tools[name]['inputSchema']['properties']
            self.assertIn('autoclaw', properties['backend']['enum'])
            self.assertEqual(properties['autoclaw_route'], expert_mcp.AUTOCLAW_ROUTE_SCHEMA)


class HardeningTests(FakeAutoClaw):
    def test_preflight_type_guards_and_sandbox_oserror_fail_closed(self):
        refused, ver = autoclaw_expert.preflight(None, 123, self.root)
        self.assertEqual(refused['status'], 'engine_unavailable')
        self.assertIsNone(ver)

        refused2, ver2 = autoclaw_expert.preflight(str(self.app), 123, self.root)
        self.assertEqual(refused2['status'], 'engine_unavailable')
        self.assertIsNotNone(ver2)

        with patch.object(Path, 'is_file', side_effect=PermissionError('sandbox')):
            res = self.review()
        self.assertEqual(res['status'], 'engine_unavailable')

        with patch.object(autoclaw_expert, 'find_dotenv', side_effect=PermissionError('parent denied')):
            res_env = self.review()
        self.assertEqual(res_env['status'], 'engine_unavailable')

        with patch.object(autoclaw_expert, 'project_configs', side_effect=PermissionError('parent denied')):
            res_cfg = self.review()
        self.assertEqual(res_cfg['status'], 'engine_unavailable')

    def test_write_config_error_handled_in_review_and_descriptor_closed(self):
        closed = []
        real_close = os.close

        def spy_close(fd):
            closed.append(fd)
            return real_close(fd)

        with patch('autoclaw_expert.os.fchmod', side_effect=OSError('chmod failed')), \
             patch('autoclaw_expert.os.close', side_effect=spy_close):
            with self.assertRaises(OSError):
                autoclaw_expert._write_private(self.state / autoclaw_expert.CONFIG_DIR, 'x.json', b'{}')
        self.assertEqual(len(closed), 1)

        with patch('autoclaw_expert.write_config', side_effect=PermissionError('ro state')):
            res = self.review()
        self.assertEqual(res['status'], 'engine_unavailable')
        self.assertIn('PermissionError', res['reason'])

    def test_outcome_projection_error_preserves_stderr_tail(self):
        self.behave(mode='exit0_error_with_stderr')
        line = json.dumps({
            'type': 'result',
            'sessionId': 'sess_err',
            'turnId': 't1',
            'projection': {'status': 'error', 'turnCount': 1, 'totalTokenCount': 10},
            'response': '',
        })
        res = autoclaw_expert.outcome(0, line + '\n', 'zcode stderr detail', None)
        self.assertEqual(res['status'], 'failed')
        self.assertEqual(res['error'], 'zcode stderr detail')


if __name__ == '__main__':
    unittest.main()
