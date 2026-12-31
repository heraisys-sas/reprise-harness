import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pilotage  # noqa: E402

SHOW = {'project_id': 'p1', 'sha256': None, 'workflow': {'current_phase': 'cadrage'},
        'effective': {'cadrage': {'steps': {
            'execution': {'persona': 'masscode'}, 'verification': {'persona': '@runner'},
            'revue': {'persona': 'sans-route'}}}}}
PERSONAS = {'masscode': {'body': {'routes': [{'harness': 'dsh', 'provider': 'asi-cloud', 'model': 'asi1'},
                                             {'harness': 'codex'}]}},
            'sans-route': {'body': {'routes': []}}}


class Sender:
    def __init__(self, answer):
        self.answer, self.calls = answer, 0

    def __call__(self, proposal, text):
        self.calls += 1
        return self.answer


class ItineraryTests(unittest.TestCase):
    def test_route_and_alternatives_from_persona(self):
        out = pilotage.itinerary(SHOW, PERSONAS, 'Corrige le test', 'execution')
        p = out['proposal']
        self.assertEqual((p['phase'], p['persona'], p['route']['model']), ('cadrage', 'masscode', 'asi1'))
        self.assertEqual(p['alternatives'], [{'harness': 'codex'}])
        self.assertIsNone(p['blocked'])
        self.assertFalse(p['production_qualified'])
        self.assertNotIn('Corrige', str(out))  # le texte n'apparaît que par son empreinte

    def test_blocking_reasons_are_named(self):
        cases = {None: 'etape_a_choisir', 'verification': 'etape_sans_delegation', 'revue': 'persona_sans_route'}
        for step, code in cases.items():
            self.assertEqual(pilotage.itinerary(SHOW, PERSONAS, 'x', step)['proposal']['blocked']['code'], code)
        refus = pilotage.itinerary(SHOW, PERSONAS, 'fais un rm -rf du depot', 'execution')['proposal']
        self.assertEqual(refus['blocked']['code'], 'regle_refus')
        oper = pilotage.itinerary(SHOW, PERSONAS, 'deploie en production', 'execution')['proposal']
        self.assertEqual(oper['blocked']['code'], 'regle_operateur')

    def test_auto_goes_to_asi1_and_keeps_the_rules(self):
        proposal = pilotage.itinerary(SHOW, PERSONAS, "Résume l'état du projet", pilotage.AUTO_STEP)['proposal']
        self.assertEqual(proposal['route'], {'harness': 'dsh', 'provider': 'asi-cloud', 'model': 'asi1'})
        self.assertIsNone(proposal['blocked'])  # même sans orchestrateur déclaré pour la phase
        refused = pilotage.itinerary(SHOW, PERSONAS, 'fais un rm -rf du depot', pilotage.AUTO_STEP)['proposal']
        self.assertEqual(refused['blocked']['code'], 'regle_refus')

    def test_rules_ignore_previous_exchanges_but_not_secrets(self):
        text = 'Réponse : il reste à fusionner sur main.\nNouvelle demande :\nEt ensuite ?'
        self.assertEqual(pilotage.itinerary(SHOW, PERSONAS, text, 'execution')['proposal']['blocked']['code'], 'regle_operateur')
        self.assertIsNone(pilotage.itinerary(SHOW, PERSONAS, text, 'execution', request='Et ensuite ?')['proposal']['blocked'])
        leak = 'ghp_' + 'a' * 24 + '\nEt ensuite ?'
        found = pilotage.itinerary(SHOW, PERSONAS, leak, 'execution', request='Et ensuite ?')['proposal']
        self.assertTrue(found['rules']['context'])
        self.assertEqual(found['blocked']['code'],
                         'regle_refus')
        with self.assertRaises(ValueError):
            pilotage.itinerary(SHOW, PERSONAS, text, 'execution', request='Autre chose')

    def test_invalid_inputs_refused(self):
        for text, step, scope in (('', 'execution', 'projet'), ('x', 'inconnue', 'projet'), ('x', 'execution', 'modele')):
            with self.assertRaises(ValueError):
                pilotage.itinerary(SHOW, PERSONAS, text, step, scope)
        with self.assertRaises(ValueError):
            pilotage.itinerary(SHOW, PERSONAS, 'x' * (pilotage.QUESTION_MAX_CHARS + 1), 'execution')


class RecipientRouteTests(unittest.TestCase):
    def test_named_agent_receives_the_request_in_every_mode(self):
        auto = pilotage.itinerary(SHOW, PERSONAS, 'Fais relire ce projet par Codex', pilotage.AUTO_STEP)['proposal']
        self.assertEqual((auto['route'], auto['recipient'], auto['persona']), ({'harness': 'codex'}, 'codex', None))
        self.assertEqual(pilotage.itinerary(SHOW, PERSONAS, 'Relis ce projet', pilotage.AUTO_STEP)['proposal']['route']['harness'], 'dsh')
        chosen = pilotage.itinerary(SHOW, PERSONAS, 'Fais relire ce projet par Codex', 'execution')['proposal']
        self.assertEqual((chosen['route'], chosen['recipient'], chosen['persona']), ({'harness': 'codex'}, 'codex', None))

    def test_agent_already_holding_the_step_keeps_its_route(self):
        personas = {'masscode': {'body': {'routes': [{'harness': 'codex', 'model': 'x'}]}}}
        kept = pilotage.itinerary(SHOW, personas, 'Fais relire ce projet par Codex', 'execution')['proposal']
        self.assertEqual((kept['route'], kept['recipient'], kept['persona']), ({'harness': 'codex', 'model': 'x'}, None, 'masscode'))

    def test_only_the_new_request_names_the_agent(self):
        text = 'Vous : envoie ça à Codex\n\nNouvelle demande :\nMerci, résume'
        self.assertEqual(pilotage.itinerary(SHOW, PERSONAS, text, pilotage.AUTO_STEP, request='Merci, résume')['proposal']['route']['harness'], 'dsh')


class PersonaInstructionsTests(unittest.TestCase):
    def personas(self, instructions):
        body = dict(PERSONAS['masscode']['body'], name='Exécution', instructions=instructions)
        return {'masscode': {'body': body}}

    def test_instructions_precede_the_question(self):
        text = pilotage.with_instructions(self.personas('Répondez en trois lignes.'), 'masscode', 'Corrige le test')
        self.assertTrue(text.startswith('Consignes permanentes de votre rôle « Exécution » :\nRépondez en trois lignes.'))
        self.assertTrue(text.endswith('Demande :\nCorrige le test'))

    def test_empty_instructions_add_nothing(self):
        for personas in (PERSONAS, self.personas('  '), {}):
            self.assertEqual(pilotage.with_instructions(personas, 'masscode', 'Corrige le test'), 'Corrige le test')
        self.assertIsNone(pilotage.itinerary(SHOW, PERSONAS, 'x', 'execution')['proposal']['instructions_sha256'])

    def test_changed_instructions_expire_the_confirmation(self):
        first, second = (pilotage.itinerary(SHOW, self.personas(text), 'x', 'execution') for text in ('Un', 'Deux'))
        self.assertNotEqual(first['sha256'], second['sha256'])
        self.assertNotIn('Deux', str(second))

    def test_secret_in_instructions_blocks_without_blaming_the_question(self):
        proposal = pilotage.itinerary(SHOW, self.personas('Clé ghp_' + 'a' * 24), 'x', 'execution')['proposal']
        self.assertEqual(proposal['blocked']['code'], 'instructions_secret')
        self.assertFalse((proposal['rules'] or {}).get('secret'))
        self.assertNotIn('ghp_', str(proposal))

    def test_command_sends_them_once_per_thread(self):
        import contextlib
        import io
        import json
        import tempfile
        from unittest.mock import patch
        import project_commands
        import project_workflow
        sent = []

        def run(*argv):
            body = io.StringIO(json.dumps({'text': 'Corrige le test'}))
            with patch('sys.stdin', body), contextlib.redirect_stdout(io.StringIO()) as out:
                project_commands.main(Path(state), list(argv))
            return json.loads(out.getvalue())

        def sender(registry, args):
            return lambda proposal, text: sent.append(text) or {'status': 'ok', 'backend': 'dsh'}

        with tempfile.TemporaryDirectory() as state, \
                patch.dict('os.environ', REPRISE_STATE=state), \
                patch.object(project_workflow, 'show', return_value=SHOW), \
                patch.object(project_workflow, 'catalog', return_value=self.personas('Trois lignes.')), \
                patch('operator_delegate.unwind_on_sigterm'), \
                patch.object(project_commands, '_pilotage_sender', sender):
            step = ('--project-id', 'p1', '--step', 'execution')
            sha = run('pilotage-propose', *step)['sha256']
            for extra in ((), ('--thread-id', 'session-1')):
                self.assertEqual(run('pilotage-send', *step, '--sha256', sha, *extra)['send']['status'], 'sent')
        self.assertIn('Trois lignes.', sent[0])
        self.assertEqual(sent[1], 'Corrige le test')

    def test_too_long_together_is_named(self):
        with self.assertRaisesRegex(ValueError, 'instructions du persona'):
            pilotage.with_instructions(self.personas('a'), 'masscode', 'x' * pilotage.QUESTION_MAX_CHARS)


class SendTests(unittest.TestCase):
    def fresh(self, text='Corrige le test'):
        return pilotage.itinerary(SHOW, PERSONAS, text, 'execution')

    def test_no_send_without_matching_confirmation(self):
        sender = Sender({'status': 'ok'})
        for sha in (None, '', 'deadbeef'):
            self.assertEqual(pilotage.send(self.fresh(), sha, 'Corrige le test', sender)['code'], 'proposition_perimee')
        other = pilotage.itinerary(SHOW, PERSONAS, 'Autre demande', 'execution')['sha256']
        self.assertEqual(pilotage.send(self.fresh(), other, 'Corrige le test', sender)['calls'], 0)
        self.assertEqual(sender.calls, 0)

    def test_named_refusal_is_not_retried(self):
        sender = Sender({'status': 'refused', 'code': 'quota_epuise', 'message': 'Quota épuisé', 'backend': 'dsh'})
        fresh = self.fresh()
        out = pilotage.send(fresh, fresh['sha256'], 'Corrige le test', sender)
        self.assertEqual((out['status'], out['code'], out['backend'], out['retried']), ('refused', 'quota_epuise', 'dsh', False))
        self.assertEqual(sender.calls, 1)

    def test_blocked_proposal_never_calls(self):
        sender = Sender({'status': 'ok'})
        fresh = pilotage.itinerary(SHOW, PERSONAS, 'deploie en production', 'execution')
        self.assertEqual(pilotage.send(fresh, fresh['sha256'], 'deploie en production', sender)['code'], 'regle_operateur')
        self.assertEqual(sender.calls, 0)

    def test_success_reports_answering_backend(self):
        sender = Sender({'status': 'ok', 'backend': 'dsh', 'receipt': {'request_key': 'k'}})
        fresh = self.fresh()
        out = pilotage.send(fresh, fresh['sha256'], 'Corrige le test', sender)
        self.assertEqual((out['status'], out['backend'], sender.calls), ('sent', 'dsh', 1))

    def test_default_sender_names_missing_operator_path(self):
        fresh = self.fresh()
        out = pilotage.send(fresh, fresh['sha256'], 'Corrige le test', pilotage.unavailable_sender)
        self.assertEqual(out['code'], 'envoi_operateur_indisponible')
        self.assertIn('#441', out['message'])


class DelegateSenderTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.fresh = pilotage.itinerary(SHOW, PERSONAS, 'Corrige le test', 'execution')

    def fake(self, answer):
        def call(root, grant, args):
            self.calls.append((root, grant, args))
            if isinstance(answer, Exception):
                raise answer
            return answer
        return call

    def test_route_becomes_one_operator_call_with_stable_key(self):
        sender = pilotage.delegate_sender('/root', {'state': '/s'}, self.fake(
            {'status': 'admitted', 'available': True, 'requested_by': {'harness': 'operator', 'harness_source': 'cli'}}))
        out = pilotage.send(self.fresh, self.fresh['sha256'], 'Corrige le test', sender)
        self.assertEqual((out['status'], out['backend'], out['calls']), ('sent', 'dsh', 1))
        (root, _, args), = self.calls
        self.assertEqual(args['dsh_route'], {'provider': 'asi-cloud', 'model': 'asi1'})
        self.assertEqual(args['request_key'], 'pilotage-' + self.fresh['sha256'][:16])
        self.assertEqual(out['receipt']['request_key'], args['request_key'])
        self.assertEqual(args['question'], 'Corrige le test')
        self.assertNotIn('wait_seconds', args)  # dsh refuse tout budget (BACKEND_BUDGETS)

    def test_codex_gets_wait_and_attempt_changes_key(self):
        proposal = dict(self.fresh['proposal'], route={'harness': 'codex', 'provider': None, 'model': None})
        sender = pilotage.delegate_sender('/root', {}, self.fake({'status': 'running'}), attempt=2)
        out = sender(proposal, 'q')
        (_, _, args), = self.calls
        self.assertEqual(args['wait_seconds'], 600)
        self.assertTrue(args['request_key'].endswith('-2'))
        self.assertEqual(out['status'], 'ok')
        self.assertNotEqual(pilotage.request_key(proposal, 1), pilotage.request_key(proposal, 2))
        with self.assertRaises(ValueError):
            pilotage.request_key(proposal, 0)

    def test_backend_refusal_is_named_without_retry(self):
        sender = pilotage.delegate_sender('/root', {}, self.fake(
            {'status': 'engine_unavailable', 'reason_code': None, 'reason': 'dsh non configuré'}))
        out = pilotage.send(self.fresh, self.fresh['sha256'], 'Corrige le test', sender)
        self.assertEqual((out['status'], out['code'], out['retried'], len(self.calls)),
                         ('refused', 'engine_unavailable', False, 1))
        self.assertEqual(out['message'], 'dsh non configuré')

    def test_refusal_cause_missing_from_receipt_is_read_from_registry(self):
        sender = pilotage.delegate_sender('/root', {}, self.fake({'status': 'dispatch_refused', 'available': True}),
                                          answer=lambda root, grant, key: {'message': 'Videz le brouillon.'})
        out = pilotage.send(self.fresh, self.fresh['sha256'], 'Corrige le test', sender)
        self.assertEqual((out['code'], out['message']), ('dispatch_refused', 'Videz le brouillon.'))

    def test_thread_is_continued_with_followup_fields_only(self):
        import operator_delegate as od
        sender = pilotage.delegate_sender('/root', {}, thread_id='session-1', message_id='m1',
                                          followup=self.fake({'status': 'finished'}))
        out = pilotage.send(self.fresh, self.fresh['sha256'], 'Corrige le test', sender)
        (_, _, args), = self.calls
        self.assertEqual((out['status'], args['thread_id'], args['backend']), ('sent', 'session-1', 'dsh'))
        self.assertLessEqual(set(args), od.FOLLOWUP_KEYS)
        lost = pilotage.delegate_sender('/root', {}, thread_id='x', followup=self.fake(ValueError('inconnue')))
        self.assertEqual(pilotage.send(self.fresh, self.fresh['sha256'], 'Corrige le test', lost)['code'], 'suite_impossible')

    def test_same_question_in_two_messages_is_two_requests(self):
        proposal = self.fresh['proposal']
        first, second = (pilotage.request_key(proposal, message_id=name) for name in ('A-1', 'B-2'))
        self.assertNotEqual(first, second)
        self.assertEqual(first, pilotage.request_key(proposal, message_id='A-1'))
        with self.assertRaises(ValueError):
            pilotage.request_key(proposal, message_id='a b')

    def test_operator_refusal_is_returned(self):
        import operator_delegate
        sender = pilotage.delegate_sender('/root', {}, self.fake(operator_delegate.Refused('requete_invalide', 'non')))
        out = pilotage.send(self.fresh, self.fresh['sha256'], 'Corrige le test', sender)
        self.assertEqual(out['code'], 'requete_invalide')


if __name__ == '__main__':
    unittest.main()
