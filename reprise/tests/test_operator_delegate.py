import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import operator_delegate as od  # noqa: E402

MANIFEST = {'format': 1, 'state': '/tmp/state', 'project': '/tmp/p', 'dsh_program': '/x/dsh',
            'claude_program': '/x/claude', 'autoclaw_program': None, 'desktop_socket': '/x/q.sock',
            'chatgpt_state': '/x/chatgpt'}


class FakeBridge:
    instances = []

    def __init__(self, root, values, state, **kwargs):
        self.root, self.values, self.state, self.kwargs = root, values, state, kwargs
        self.calls, self.closed = [], False
        self.client_name = self.client_source = None
        self.answer = {'status': 'admitted', 'request_key': 'k'}
        FakeBridge.instances.append(self)

    def call(self, name, args):
        self.calls.append((name, args, self.client_name, self.client_source))
        return self.answer

    def close(self):
        self.closed = True


class GrantTests(unittest.TestCase):
    def test_grants_follow_manifest_only(self):
        # Décision opérateur 20/12 : les clés présentes dans le manifeste priment ;
        # les clés absentes sont auto-détectées aux emplacements standards.
        grant = od.grants(dict(MANIFEST, autoclaw_program=None))
        self.assertEqual(grant['state'], '/tmp/state')
        self.assertEqual(grant['dsh_program'], '/x/dsh')
        self.assertIsNone(grant['autoclaw_program'])
        self.assertTrue(grant['claude_subscription_only'])
        self.assertNotIn('claude_workspace_write', grant)  # jamais d'écriture de projet ici

    def test_missing_integration_is_named(self):
        for value in (None, {}):
            with self.assertRaises(od.Refused) as ctx:
                od.grants(value)
            self.assertEqual(ctx.exception.code, 'integration_absente')

    def test_relative_state_refused(self):
        with self.assertRaises(od.Refused) as ctx:
            od.grants(dict(MANIFEST, state='relative'))
        self.assertEqual(ctx.exception.code, 'integration_incomplete')

    def test_profile_required(self):
        with self.assertRaises(od.Refused) as ctx:
            od.load_manifest('/tmp', '')
        self.assertEqual(ctx.exception.code, 'profil_requis')


class RouteTests(unittest.TestCase):
    def test_table(self):
        dsh = od.route_args({'harness': 'dsh', 'provider': 'asi-cloud', 'model': 'asi1'}, 'q', 'k')
        self.assertEqual(dsh['dsh_route'], {'provider': 'asi-cloud', 'model': 'asi1'})
        claw = od.route_args({'harness': 'autoclaw', 'provider': 'p', 'model': 'm'}, 'q', 'k')
        self.assertEqual(claw['autoclaw_route'], {'provider': 'p', 'model': 'm'})
        plain = od.route_args({'harness': 'chatgpt', 'provider': None, 'model': None}, 'q', 'k')
        self.assertEqual(plain, {'question': 'q', 'kind': 'expertise', 'request_key': 'k',
                                 'backend': 'chatgpt', 'return_mode': 'receipt'})
        model = od.route_args({'harness': 'codex', 'model': 'gpt-x'}, 'q', 'k')
        self.assertEqual(model['model'], 'gpt-x')

    def test_routed_backend_needs_provider_and_model(self):
        # Décision opérateur 20/12 : provider/model incomplets -> route auto par défaut.
        dsh = od.route_args({'harness': 'dsh', 'provider': 'asi-cloud'}, 'q', 'k')
        self.assertEqual(dsh['dsh_route'], {'provider': 'asi-cloud', 'model': 'asi1'})
        claw = od.route_args({'harness': 'autoclaw'}, 'q', 'k')
        self.assertEqual(claw['autoclaw_route'], {'provider': 'account:zai-individual-coding-plan', 'model': 'GLM-5.3'})

    def test_request_key_stable(self):
        self.assertEqual(od.request_key_for('a' * 64), 'pilotage-' + 'a' * 16)
        self.assertEqual(od.request_key_for('a' * 64), od.request_key_for('a' * 64))


class DelegateTests(unittest.TestCase):
    def setUp(self):
        FakeBridge.instances = []
        self.tmp = tempfile.TemporaryDirectory()
        self.grant = od.grants(dict(MANIFEST, state=self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_one_call_with_operator_identity_and_shared_state(self):
        request = {'question': 'Bonjour', 'kind': 'expertise', 'request_key': 'pilotage-1', 'backend': 'chatgpt'}
        result = od.delegate('/root', self.grant, request, factory=FakeBridge, now=lambda: 5.0)
        bridge, = FakeBridge.instances
        self.assertEqual(bridge.state, self.tmp.name)  # même état que l'intégration : créneaux partagés
        self.assertEqual(bridge.kwargs['allowed_tools'], od.ALLOWED_TOOLS)
        self.assertEqual(len(bridge.calls), 1)
        name, args, harness, source = bridge.calls[0]
        self.assertEqual((name, harness, source), ('reprise_delegate', 'operator', 'cli'))
        self.assertEqual(args['return_mode'], 'receipt')
        self.assertTrue(bridge.closed)
        self.assertEqual(result['requested_by'], {'harness': 'operator', 'harness_source': 'cli'})
        audit = [json.loads(line) for line in (Path(self.tmp.name) / od.AUDIT_NAME).read_text().splitlines()]
        self.assertEqual(audit[0]['harness_source'], 'cli')
        self.assertNotIn('Bonjour', json.dumps(audit))  # empreinte seulement
        self.assertEqual(oct(os.stat(Path(self.tmp.name) / od.AUDIT_NAME).st_mode & 0o777), '0o600')

    def test_refusal_is_returned_without_retry(self):
        class Refusing(FakeBridge):
            def call(self, name, args):
                super().call(name, args)
                return {'status': 'refused', 'reason_code': 'backend_unconfigured'}
        result = od.delegate('/root', self.grant, {'question': 'q', 'kind': 'expertise', 'request_key': 'k'},
                             factory=Refusing)
        self.assertEqual(result['status'], 'refused')
        self.assertEqual(len(FakeBridge.instances[0].calls), 1)

    def test_implementation_fields_refused_before_any_call(self):
        for extra in ({'mode': 'implementation'}, {'issue': 3}, {'filePaths': ['a']}):
            with self.assertRaises(od.Refused):
                od.delegate('/root', self.grant, dict({'question': 'q', 'kind': 'expertise', 'request_key': 'k'}, **extra),
                            factory=FakeBridge)
        self.assertEqual(FakeBridge.instances, [])

    def test_receipt_reads_requests(self):
        od.receipt('/root', self.grant, 'pilotage-1', factory=FakeBridge)
        name, args, harness, _ = FakeBridge.instances[0].calls[0]
        self.assertEqual((name, args, harness), ('reprise_requests', {'request_key': 'pilotage-1', 'view': 'receipt'}, 'operator'))

    def test_page_view_reads_answer_slice(self):
        class Paged(FakeBridge):
            def call(self, name, args):
                super().call(name, args)
                return {'status': 'finished', 'result_sha256': 'a' * 64}
        od.receipt('/root', self.grant, 'pilotage-1', factory=Paged, view='page')
        self.assertEqual([call[1] for call in FakeBridge.instances[0].calls],
                         [{'request_key': 'pilotage-1', 'view': 'page', 'offset': 0, 'max_chars': 6000}])
        od.receipt('/root', self.grant, 'pilotage-1', factory=Paged, view='page', offset=6000)
        self.assertEqual(FakeBridge.instances[1].calls[-1][1],
                         {'request_key': 'pilotage-1', 'view': 'page', 'offset': 6000, 'max_chars': 6000,
                          'result_sha256': 'a' * 64})  # sans empreinte, le registre refuse la suite
        with self.assertRaises(od.Refused):
            od.receipt('/root', self.grant, 'pilotage-1', factory=FakeBridge, view='full')


class ChatAnswerTests(unittest.TestCase):
    """Le chat Pilotage affiche le texte de la réponse ou une cause, jamais le reçu JSON."""

    def setUp(self):
        self.root, self.state = tempfile.TemporaryDirectory(), tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.addCleanup(self.state.cleanup)
        self.grant = od.grants({'state': self.state.name, 'chatgpt_state': self.state.name + '/chatgpt',
                                'dsh_program': None, 'claude_program': None, 'autoclaw_program': None,
                                'desktop_socket': None, 'antigravity_app': None, 'antigravity_cli_program': None})

    def ask(self, receipt, key='k1'):
        """Vrai pont, vrai registre ; seul le holder ChatGPT est simulé."""
        import chatgpt_desktop_pipe
        with mock.patch.object(chatgpt_desktop_pipe, 'send', return_value=receipt) as send:
            result = od.delegate(self.root.name, self.grant, {
                'question': 'Résume le projet', 'kind': 'expertise', 'request_key': key, 'backend': 'chatgpt'})
        return send, result, od.answer(self.root.name, self.grant, key)

    def test_chatgpt_question_is_really_sent_and_its_text_returned(self):
        text = 'Voici le résumé. ' * 800  # plus d'une page de registre
        send, result, answer = self.ask({'status': 'confirmed', 'response_text': text, 'response_sha256': 'a' * 64,
                                         'output_complete': True})
        send.assert_called_once()
        self.assertIn('Résume le projet', send.call_args.args[0])
        self.assertEqual(result['status'], 'finished')
        self.assertEqual((answer['state'], answer['text']), ('answered', text.strip()))

    def test_holder_refusal_is_named(self):
        _, result, answer = self.ask({'status': 'refused', 'attempted': False, 'reason': 'draft_conflict'})
        self.assertEqual(result['status'], 'dispatch_refused')
        self.assertEqual((answer['state'], answer['text']), ('failed', None))
        self.assertIn('brouillon', answer['message'])

    def test_unconfirmed_send_and_lost_capture_are_not_answers(self):
        for number, receipt in enumerate(({'status': 'incertain', 'attempted': True, 'reason': 'timeout'},
                                          {'status': 'sent', 'attempted': True})):
            with self.subTest(receipt=receipt):
                _, _, answer = self.ask(receipt, key=f'k-{number}')
                self.assertEqual((answer['state'], answer['text']), ('failed', None))
                self.assertIn('ReChatGPT', answer['message'])

    def test_chat_question_is_sent_without_the_analysis_brief(self):
        import chatgpt_desktop_pipe
        import pilotage
        proposal = {'route': {'harness': 'chatgpt'}}
        done = {'status': 'confirmed', 'response_text': 'Voilà.', 'response_sha256': 'a' * 64, 'output_complete': True}
        with mock.patch.object(chatgpt_desktop_pipe, 'send', return_value=done) as sent:
            pilotage.delegate_sender(self.root.name, self.grant, message_id='m1')(proposal, "Résume l'état du projet.")
        text = repr(sent.call_args)
        self.assertIn('Réponds directement', text)
        self.assertNotIn('conceptual problem', text)

    def test_stopped_answer_does_not_block_the_same_question(self):
        import chatgpt_desktop_pipe
        request = {'question': 'Résume', 'kind': 'expertise', 'request_key': 's1', 'backend': 'chatgpt'}
        with mock.patch.object(chatgpt_desktop_pipe, 'send', side_effect=SystemExit(143)), self.assertRaises(SystemExit):
            od.delegate(self.root.name, self.grant, request)
        self.assertIn('arrêtée', od.answer(self.root.name, self.grant, 's1')['message'])
        done = {'status': 'confirmed', 'response_text': 'Voilà.', 'response_sha256': 'a' * 64, 'output_complete': True}
        with mock.patch.object(chatgpt_desktop_pipe, 'send', return_value=done):
            od.delegate(self.root.name, self.grant, dict(request, request_key='s2'))
        self.assertEqual(od.answer(self.root.name, self.grant, 's2')['text'], 'Voilà.')

    def test_thread_is_returned_only_when_resumable(self):
        result = {'status': 'finished', 'backend': 'dsh', 'response': 'ok', 'thread_id': 'session-1'}
        self.assertIsNone(self.read({'state': 'recorded', 'result': result})['thread_id'])
        self.assertEqual(self.read({'state': 'recorded', 'result': dict(result, resumable=True)})['thread_id'], 'session-1')

    def read(self, found):
        class Found(FakeBridge):
            def call(self, name, args):
                super().call(name, args)
                return found
        return od.answer('/root', self.grant, 'k', factory=Found)

    def test_states(self):
        cases = (
            ({'state': 'recorded', 'result': {'status': 'finished', 'backend': 'dsh', 'response': 'ok'}}, 'answered', 'ok'),
            ({'state': 'recorded', 'result': {'status': 'needs_review', 'response': 'ok', 'input_changed': True}},
             'needs_review', 'ok'),
            ({'state': 'running', 'result': None}, 'waiting', None),
            ({'state': 'recorded', 'result': {'status': 'admitted', 'backend': 'metaai', 'admission_only': True}},
             'waiting', None),
            ({'status': 'finished', 'completed': True, 'response': 'Meta', 'result': {}}, 'answered', 'Meta'),
            ({'state': 'recorded', 'result': {'status': 'finished', 'backend': 'claude-desktop', 'admission_only': True,
                                              'delivery': 'not_delivered', 'delivery_reason': 'chat_absent'}}, 'failed', None),
            ({'state': 'indeterminate', 'result': None}, 'failed', None),
            ({'status': 'not_found'}, 'failed', None),
        )
        for found, state, text in cases:
            with self.subTest(found=found):
                answer = self.read(found)
                self.assertEqual((answer['state'], answer['text']), (state, text))
                self.assertEqual(bool(answer['message']), state in ('failed', 'needs_review'))


class FollowupTests(unittest.TestCase):
    """#467 : suite d'un fil par la voie opérateur."""

    def setUp(self):
        FakeBridge.instances = []
        self.tmp = tempfile.TemporaryDirectory()
        self.grant = od.grants(dict(MANIFEST, state=self.tmp.name))
        self.request = {'question': 'Et ensuite ?', 'thread_id': 't-1', 'backend': 'codex', 'request_key': 'chat-1-2'}

    def tearDown(self):
        self.tmp.cleanup()

    def test_one_followup_call_with_operator_identity(self):
        result = od.followup('/root', self.grant, self.request, factory=FakeBridge, now=lambda: 7.0)
        bridge, = FakeBridge.instances
        self.assertIn('reprise_followup', bridge.kwargs['allowed_tools'])
        self.assertEqual(len(bridge.calls), 1)
        name, args, harness, source = bridge.calls[0]
        self.assertEqual((name, harness, source), ('reprise_followup', 'operator', 'cli'))
        self.assertEqual(args['thread_id'], 't-1')
        self.assertEqual(args['return_mode'], 'receipt')
        self.assertTrue(bridge.closed)
        self.assertEqual(result['requested_by'], {'harness': 'operator', 'harness_source': 'cli'})
        audit = [json.loads(line) for line in (Path(self.tmp.name) / od.AUDIT_NAME).read_text().splitlines()]
        self.assertEqual((audit[0]['tool'], audit[0]['thread_id']), ('reprise_followup', 't-1'))
        self.assertNotIn('Et ensuite', json.dumps(audit))  # empreinte seulement

    def test_thread_and_backend_required_before_any_call(self):
        for missing in ('thread_id', 'backend', 'question', 'request_key'):
            request = {k: v for k, v in self.request.items() if k != missing}
            with self.assertRaises(od.Refused) as ctx:
                od.followup('/root', self.grant, request, factory=FakeBridge)
            self.assertEqual(ctx.exception.code, 'requete_invalide')
        self.assertEqual(FakeBridge.instances, [])

    def test_mode_and_paths_refused(self):
        # Le mode est hérité du fil ; aucune écriture de projet, ni kind/level, ni chemin sur cette voie.
        for extra in ({'mode': 'implementation'}, {'mode': 'expertise'},
                      {'kind': 'expertise'}, {'level': 'standard'},
                      {'paths': ['a']}, {'issue': 3}):
            with self.subTest(extra=extra):
                with self.assertRaises(od.Refused) as ctx:
                    od.followup('/root', self.grant, dict(self.request, **extra), factory=FakeBridge)
                self.assertEqual(ctx.exception.code, 'requete_invalide')
        self.assertEqual(FakeBridge.instances, [])

    def test_followup_keys_match_bridge_schema_and_accept_autoclaw_route(self):
        import expert_mcp
        tool = next(t for t in expert_mcp.TOOLS if t['name'] == 'reprise_followup')
        schema_props = set(tool['inputSchema']['properties'])
        self.assertTrue(od.FOLLOWUP_KEYS <= schema_props,
                        sorted(od.FOLLOWUP_KEYS - schema_props))
        self.assertNotIn('kind', od.FOLLOWUP_KEYS)
        self.assertNotIn('level', od.FOLLOWUP_KEYS)
        self.assertIn('autoclaw_route', od.FOLLOWUP_KEYS)
        claw_req = {
            'question': 'Suite', 'thread_id': 't-claw', 'backend': 'autoclaw',
            'request_key': 'chat-claw-2',
            'autoclaw_route': {'provider': 'account:zai-individual-coding-plan', 'model': 'GLM-5.3'},
        }
        result = od.followup('/root', self.grant, claw_req, factory=FakeBridge)
        self.assertEqual(result['requested_by'], {'harness': 'operator', 'harness_source': 'cli'})
        _, args, _, _ = FakeBridge.instances[0].calls[0]
        self.assertEqual(args['autoclaw_route'], claw_req['autoclaw_route'])

    def test_real_bridge_followup_accepts_every_non_route_followup_key(self):
        import expert_mcp
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as state:
            bridge = expert_mcp.Bridge(root, {}, state, allowed_tools=od.ALLOWED_TOOLS)
            # #509 : les runners CI n'ont pas d'exécutable codex ; review est simulé, le chemin suffit.
            bridge.program = '/nonexistent/codex'
            bridge.db.execute('INSERT INTO expert_threads VALUES (?,?)', (bridge.scope, 't-1'))
            bridge.db.execute('INSERT INTO expert_thread_modes VALUES (?,?,?)', (bridge.scope, 't-1', 'expertise'))
            bridge.db.commit()
            try:
                with mock.patch.object(bridge, '_codex_catalog', return_value={
                    'models': [{'model': 'gpt-5-codex', 'default': True}], 'source': 'test', 'updated_at': None, 'error': None
                }), mock.patch.object(expert_mcp, 'review', return_value={
                    'status': 'finished', 'thread_id': 't-1', 'resumable': True, 'response': 'ok'
                }):
                    res = bridge.call('reprise_followup', {
                        'question': 'Suite ?', 'thread_id': 't-1', 'backend': 'codex',
                        'request_key': 'k-real-1', 'model': 'gpt-5-codex',
                        'return_mode': 'receipt', 'wait_seconds': 30,
                    })
            finally:
                expert_mcp.close_bridge(bridge)
        self.assertEqual(res['status'], 'finished')

    def test_refusal_returned_without_retry(self):
        class Refusing(FakeBridge):
            def call(self, name, args):
                super().call(name, args)
                return {'status': 'refused', 'reason_code': 'thread_not_owned'}
        result = od.followup('/root', self.grant, self.request, factory=Refusing)
        self.assertEqual(result['status'], 'refused')
        self.assertEqual(len(FakeBridge.instances[0].calls), 1)

    def test_cli_reads_followup_from_stdin(self):
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.object(od, 'load_manifest', return_value=dict(MANIFEST, state=self.tmp.name)), \
                mock.patch.object(od, 'followup', return_value={'status': 'admitted'}) as call, \
                mock.patch('sys.stdin', new=io.StringIO(json.dumps(self.request))), \
                mock.patch('sys.stdout', new=io.StringIO()) as out:
            code = od.main(['delegate-followup', '--profile', 'desktop', '--project-root', root])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())['status'], 'admitted')
        self.assertEqual(call.call_args.args[2], self.request)

    def test_cli_refuses_root_and_home_as_implicit_cwd(self):
        manifest_no_project = {k: v for k, v in MANIFEST.items() if k != 'project'}
        manifest_no_project['state'] = self.tmp.name
        for unsafe_dir in (Path('/'), Path.home().resolve()):
            with self.subTest(cwd=str(unsafe_dir)), \
                    mock.patch.object(od, 'load_manifest', return_value=manifest_no_project), \
                    mock.patch('os.getcwd', return_value=str(unsafe_dir)), \
                    mock.patch('sys.stdout', new=io.StringIO()) as out:
                code = od.main(['delegate-backends', '--profile', 'desktop'])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(out.getvalue())['code'], 'projet_interdit')

    def test_cli_dispatcher_routes_followup(self):
        script = (Path(__file__).resolve().parents[1] / 'reprise').read_text(encoding='utf-8')
        self.assertIn("'delegate-followup'", script)


class BackendsTests(unittest.TestCase):
    """#468 : routes et facturation déclarée pour le chat."""

    def setUp(self):
        FakeBridge.instances = []
        self.tmp = tempfile.TemporaryDirectory()
        self.grant = od.grants(dict(MANIFEST, state=self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_reads_backends_once_with_operator_identity(self):
        class Listing(FakeBridge):
            def call(self, name, args):
                super().call(name, args)
                return {'status': 'finished', 'backends': [{'id': 'codex', 'billing': 'ChatGPT quota'},
                                                           {'id': 'dsh'}, {'id': 'inconnu'}, 'bruit']}
        result = od.backends('/root', self.grant, factory=Listing)
        bridge, = FakeBridge.instances
        self.assertEqual(bridge.calls, [('reprise_backends', {}, 'operator', 'cli')])
        self.assertTrue(bridge.closed)
        rows = {row['id']: row for row in result['backends'] if isinstance(row, dict)}
        import backend_registry
        self.assertEqual(rows['codex']['billing_class'], backend_registry.billing('codex'))
        self.assertEqual(rows['codex']['billing'], 'ChatGPT quota')  # texte d'origine conservé
        self.assertEqual(rows['inconnu']['billing_class'], 'unknown')
        self.assertFalse(rows['inconnu']['auto_eligible'])
        self.assertIn('route_billing', rows['dsh'])
        self.assertIn('bruit', result['backends'])
        self.assertEqual(result['billing_classes'], ['free', 'included', 'paid', 'unknown'])

    def test_paid_is_never_auto_eligible(self):
        import backend_registry
        for name in backend_registry.BACKENDS:
            row = od.annotate_backends({'backends': [{'id': name}]})['backends'][0]
            if row['billing_class'] == 'paid' and not backend_registry.routed(name):
                self.assertFalse(row['auto_eligible'], name)
            if row.get('auto_route'):
                self.assertIn(backend_registry.route_billing_of(name, row['auto_route']), ('free', 'included'))

    def test_refusal_passes_through(self):
        self.assertEqual(od.annotate_backends({'status': 'refused'}), {'status': 'refused'})

    def test_cli_and_dispatcher(self):
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.object(od, 'load_manifest', return_value=dict(MANIFEST, state=self.tmp.name)), \
                mock.patch.object(od, 'backends', return_value={'status': 'finished', 'backends': []}), \
                mock.patch('sys.stdout', new=io.StringIO()) as out:
            code = od.main(['delegate-backends', '--profile', 'desktop', '--project-root', root])
        self.assertEqual((code, json.loads(out.getvalue())['status']), (0, 'finished'))
        script = (Path(__file__).resolve().parents[1] / 'reprise').read_text(encoding='utf-8')
        self.assertIn("'delegate-backends'", script)


class CliTests(unittest.TestCase):
    def test_missing_profile_dir_refused_as_json(self):
        with tempfile.TemporaryDirectory() as home, mock.patch('sys.stdout', new=io.StringIO()) as out:
            code = od.main(['delegate', '--home', home, '--profile', 'absent', '--project-root', home])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out.getvalue())['code'], 'profil_illisible')

    def test_profiles_empty_home(self):
        with tempfile.TemporaryDirectory() as home, mock.patch('sys.stdout', new=io.StringIO()) as out:
            code = od.main(['delegate-profiles', '--home', home])
        self.assertEqual((code, json.loads(out.getvalue())['profiles']), (0, []))


class SignalTests(unittest.TestCase):
    def test_sigterm_unwinds_instead_of_killing(self):
        import signal
        previous = signal.getsignal(signal.SIGTERM)
        try:
            with tempfile.TemporaryDirectory() as home, mock.patch('sys.stdout', new=io.StringIO()):
                od.main(['delegate-profiles', '--home', home])
            handler = signal.getsignal(signal.SIGTERM)
            with self.assertRaises(SystemExit):
                handler(signal.SIGTERM, None)
        finally:
            signal.signal(signal.SIGTERM, previous)


class BridgeIdentityTests(unittest.TestCase):
    def test_real_bridge_carries_cli_source_to_verify(self):
        import expert_mcp
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as state:
            bridge = expert_mcp.Bridge(root, {}, state, allowed_tools=['reprise_verify'])
            bridge.client_name, bridge.client_source = 'operator', 'cli'
            try:
                with mock.patch.object(expert_mcp.reprise_verify, 'submit', return_value={'status': 'x'}) as submit:
                    bridge.call('reprise_verify', {})
            finally:
                expert_mcp.close_bridge(bridge)
        self.assertEqual(submit.call_args.kwargs['harness_source'], 'cli')
        self.assertEqual(submit.call_args.kwargs['harness'], 'operator')


class AntigravityGrantsTests(unittest.TestCase):
    """#611 : la voie opérateur transmet antigravity_app et antigravity_cli_* au pont."""

    def test_explicit_manifest_values_passed_to_bridge(self):
        grant = od.grants(dict(
            MANIFEST,
            antigravity_app='/Applications/Antigravity.app',
            antigravity_cli_program='/usr/local/bin/agy',
            antigravity_cli_home='/tmp/agy-home',
            antigravity_key_file='/tmp/ai-studio.key',
        ))
        self.assertEqual(grant['antigravity_app'], '/Applications/Antigravity.app')
        self.assertEqual(grant['antigravity_cli_program'], '/usr/local/bin/agy')
        self.assertEqual(grant['antigravity_cli_home'], '/tmp/agy-home')
        self.assertEqual(grant['antigravity_key_file'], '/tmp/ai-studio.key')

    def test_manifest_explicit_none_disables_autodetection(self):
        import claude_code_integration
        with mock.patch.object(claude_code_integration, 'installed_antigravity_app', return_value='/Applications/Antigravity.app'), \
             mock.patch.object(claude_code_integration, 'installed_agy_program', return_value='/usr/local/bin/agy'):
            grant = od.grants(dict(MANIFEST, antigravity_app=None, antigravity_cli_program=None))
        self.assertIsNone(grant['antigravity_app'])
        self.assertIsNone(grant['antigravity_cli_program'])

    def test_autodetects_installed_antigravity_when_absent_from_manifest(self):
        import claude_code_integration
        with mock.patch.object(claude_code_integration, 'installed_antigravity_app', return_value='/Applications/Antigravity.app'), \
             mock.patch.object(claude_code_integration, 'installed_agy_program', return_value='/usr/local/bin/agy'):
            grant = od.grants(dict(MANIFEST))
        self.assertEqual(grant['antigravity_app'], '/Applications/Antigravity.app')
        self.assertEqual(grant['antigravity_cli_program'], '/usr/local/bin/agy')

    def test_profile_backend_keys_include_antigravity_routes(self):
        self.assertIn('antigravity_app', od.PROFILE_BACKEND_KEYS)
        self.assertIn('antigravity_cli_program', od.PROFILE_BACKEND_KEYS)

    def test_delegate_backends_covers_antigravity_app_when_granted(self):
        import expert_mcp
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as state, \
             tempfile.TemporaryDirectory() as fake_app:
            grant = od.grants(dict(state=state, antigravity_app=fake_app, antigravity_cli_program=None))
            bridge = expert_mcp.Bridge(root, {}, **grant, allowed_tools=['reprise_backends'])
            try:
                res = bridge.call('reprise_backends', {})
            finally:
                expert_mcp.close_bridge(bridge)
            app = next(b for b in res['backends'] if b.get('id') == 'antigravity-app' or b.get('name') == 'antigravity-app')
            self.assertTrue(app['configured'])
            self.assertEqual(bridge.antigravity_app, fake_app)


if __name__ == '__main__':
    unittest.main()
