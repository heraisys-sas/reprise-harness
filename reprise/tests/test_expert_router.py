"""Routeur de substitution automatique (expert_router + attempt_substitution).

Contrat opérateur : déclencheurs = quota_blocked, billing_unverified,
engine_unavailable ; les trois portes manifeste (#258 lot 2) restent des refus
définitifs jamais substitués ; jamais ironclaw, jamais backend désactivé,
jamais facturation payante/unknown ; aucune cible → refus d'origine INCHANGÉ ;
flag OFF par défaut ; preflight ne substitue jamais.
"""
import json
import sys
import tempfile
import time
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import apple_expert
import expert_mcp
import external_rankings
import routing_events
from expert_mcp import BACKEND_MODELS, Bridge, load_default_chain


def seed_catalog(bridge):
    bridge._codex_catalog_cache = {
        'models': [{'model': model, 'displayName': model,
                    'supportedReasoningEfforts': ['low', 'medium', 'high']}
                   for model in BACKEND_MODELS['codex']],
        'source': 'live', 'updated_at': '2026-11-20T15:00:00+00:00', 'error': None}
    bridge._codex_catalog_time = time.monotonic()


CODEX = {'session': 'stdio_thread'}
FULL_MANIFEST = {
    'schema_version': 1, 'backends': {
        'codex': {**CODEX, 'capacity': 2, 'resumable': True},
        'claude-code': {'session': 'stdio_thread', 'capacity': 2, 'resumable': True},
        'claude-desktop': {'session': 'durable_taskstore'},
        'chatgpt': {'session': 'window_continuation', 'resumable': True},
        'foundation-models': {'session': 'push_only'},
        'ironclaw': {'session': 'push_only'},
        'metaai': {'session': 'durable_taskstore', 'enabled': False},
    }}


def seed_ranking(db, channel, model, price):
    """Prix corroboré : même modèle vu par 2 sources (seuil route_metrics)."""
    for source in ('artificial-analysis', 'openrouter'):
        accepted, _ = external_rankings.ingest(
            db, source, [{'model': model, 'metric': 'price_per_mtok', 'value': price}], url='')
        assert accepted == 1, (source, model)


class ExpertRouterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'project'
        self.root.mkdir()
        (self.root / 'rollout.jsonl').touch()
        self.state = Path(self.temp.name) / 'state'
        self.manifest = Path(self.temp.name) / 'experts-manifest.json'

    @contextmanager
    def patched_path(self):
        with patch.object(expert_mcp, 'EXPERTS_MANIFEST_PATH', self.manifest):
            yield

    def write_manifest(self, document):
        self.manifest.write_text(json.dumps(document), encoding='utf-8')

    def bridge(self, document=None, **kwargs):
        """Bridge prêt pour substitution : flag opt-in via automatic_fallback_enabled
        (True par défaut) ; automatic_fallback_enabled=None = sentinel → kwarg
        omis, le flag est dérivé du manifeste (load_fallback_flag)."""
        if document is not None:
            self.write_manifest(document)
        if 'automatic_fallback_enabled' in kwargs and kwargs['automatic_fallback_enabled'] is None:
            kwargs.pop('automatic_fallback_enabled')
        else:
            kwargs.setdefault('automatic_fallback_enabled', True)
        with self.patched_path():
            bridge = Bridge(self.root, {}, self.state, **kwargs)
        bridge.program = 'codex'
        seed_catalog(bridge)
        self.addCleanup(bridge.close)
        return bridge

    def occupy(self, bridge, backend, slot, key='occupied'):
        now = time.time()
        bridge.db.execute('INSERT INTO expert_active_turns VALUES (?,?,?,?,?,?)',
                          (backend, slot, None, key, now, now))
        bridge.db.commit()

    def delegate(self, bridge, **extra):
        args = {'question': 'Q', 'kind': 'expertise', 'request_key': 'probe-router'}
        args.update(extra)
        return bridge.call('reprise_delegate', args)

    def codex_admissible(self, bridge):
        routing_events.declare(bridge.db, 'codex', 'included')

    # — Flag OFF par défaut (et validation bool stricte) —

    def test_flag_off_by_default_never_substitutes(self):
        bridge = self.bridge(FULL_MANIFEST, automatic_fallback_enabled=False)
        self.codex_admissible(bridge)
        with patch.object(apple_expert, 'configured', return_value=False):
            result = self.delegate(bridge, backend='foundation-models')
        self.assertEqual(result['status'], 'engine_unavailable')
        self.assertIs(result.get('automatic_fallback'), False)
        self.assertNotIn('requested_route', result)
        self.assertNotIn('served_route', result)
        self.assertEqual([e for e in routing_events.recent(bridge.db)
                          if e['type'] == 'routing_substituted'], [])

    def test_non_bool_flag_rejected(self):
        with self.assertRaises(ValueError, msg='Explicit automatic-fallback grant required'):
            self.bridge(FULL_MANIFEST, automatic_fallback_enabled='yes')

    def test_backends_report_reflects_flag(self):
        off = self.bridge(FULL_MANIFEST, automatic_fallback_enabled=False)
        on = self.bridge(FULL_MANIFEST, automatic_fallback_enabled=True)
        self.assertIs(off.call('reprise_backends', {})['automatic_fallback_enabled'], False)
        self.assertIs(on.call('reprise_backends', {})['automatic_fallback_enabled'], True)

    # — Dérivation manifeste du flag (sentinel : kwarg omis) —

    def test_flag_derived_from_manifest_when_kwarg_omitted(self):
        derived_on = self.bridge({**FULL_MANIFEST, 'automatic_fallback': True},
                                 automatic_fallback_enabled=None)
        self.assertIs(derived_on.automatic_fallback_enabled, True)
        self.assertIs(derived_on.call('reprise_backends', {})['automatic_fallback_enabled'], True)
        derived_off = self.bridge({**FULL_MANIFEST, 'automatic_fallback': False},
                                  automatic_fallback_enabled=None)
        self.assertIs(derived_off.automatic_fallback_enabled, False)

    def test_flag_defaults_to_false_when_manifest_field_absent(self):
        bridge = self.bridge(FULL_MANIFEST, automatic_fallback_enabled=None)
        self.assertIs(bridge.automatic_fallback_enabled, False)

    def test_explicit_kwarg_overrides_manifest_flag(self):
        bridge = self.bridge({**FULL_MANIFEST, 'automatic_fallback': True},
                             automatic_fallback_enabled=False)
        self.assertIs(bridge.automatic_fallback_enabled, False)

    def test_derived_flag_enables_substitution_end_to_end(self):
        # Même parcours que test_explicit_failure_substitutes… mais SANS kwarg :
        # le True dérivé du manifeste arme la substitution (garde 957).
        bridge = self.bridge({**FULL_MANIFEST, 'automatic_fallback': True},
                             automatic_fallback_enabled=None)
        self.codex_admissible(bridge)
        bridge.claude_program = None
        seed_ranking(bridge.db, 'codex', 'openai_gpt-6.1-sol-pro', 2.0)
        external_rankings.populate_model_map(bridge.db)
        with patch.object(apple_expert, 'configured', return_value=True), \
             patch.object(apple_expert, 'review',
                          return_value={'status': 'engine_unavailable',
                                        'reason': 'fm unavailable for test'}), \
             patch.object(expert_mcp, 'review',
                          return_value={'status': 'finished', 'response': 'ok',
                                        'thread_id': 't1', 'resumable': True}):
            result = self.delegate(bridge, backend='foundation-models')
        self.assertEqual(result['status'], 'finished')
        self.assertIs(result['automatic_fallback'], True)
        self.assertEqual(result['requested_route'], 'foundation-models')
        self.assertEqual(result['served_route'], 'codex')

    def test_reload_rederives_flag_only_when_not_explicit(self):
        derived = self.bridge({**FULL_MANIFEST, 'automatic_fallback': True},
                              automatic_fallback_enabled=None)
        self.assertIs(derived.automatic_fallback_enabled, True)
        self.write_manifest({**FULL_MANIFEST, 'automatic_fallback': False})
        with self.patched_path():
            derived.reload_experts_manifest()
        self.assertIs(derived.automatic_fallback_enabled, False)
        # Kwarg explicite : la re-dérivation est sautée, même si le manifeste
        # demande True entre-temps.
        explicit = self.bridge({**FULL_MANIFEST, 'automatic_fallback': False},
                               automatic_fallback_enabled=False)
        self.write_manifest({**FULL_MANIFEST, 'automatic_fallback': True})
        with self.patched_path():
            explicit.reload_experts_manifest()
        self.assertIs(explicit.automatic_fallback_enabled, False)

    # — Déclencheurs et portes manifeste définitives —

    def test_trigger_statuses(self):
        import expert_router
        for status in ('quota_blocked', 'billing_unverified', 'engine_unavailable'):
            self.assertTrue(expert_router.is_trigger({'status': status}))
        for status in ('busy', 'admissibility_refused', 'return_channel_unavailable', 'finished'):
            self.assertFalse(expert_router.is_trigger({'status': status}))

    def test_manifest_gate_never_substituted_despite_engine_unavailable(self):
        bridge = self.bridge(FULL_MANIFEST)
        self.codex_admissible(bridge)
        result = self.delegate(bridge, backend='metaai')
        self.assertEqual(result, {'status': 'engine_unavailable', 'backend': 'metaai',
                                  'reason_code': 'manifest_disabled',
                                  'reason': 'Backend metaai désactivé dans experts-manifest.json (#258 lot 2).',
                                  'automatic_fallback': False, 'request_key': 'probe-router'})
        self.assertEqual([e for e in routing_events.recent(bridge.db)
                          if e['type'] == 'routing_substituted'], [])

    def test_unknown_backend_gate_is_trigger_exception(self):
        # Porte inconnu-du-manifeste : structuralement inatteignable via
        # reprise_delegate (validation en amont) — couverte au niveau
        # expert_router.is_trigger sur le dict synthétisé (#258 lot 2).
        import expert_router
        self.assertFalse(expert_router.is_trigger(
            {'status': 'engine_unavailable',
             'reason_code': 'manifest_unknown',
             'reason': 'Backend mystery inconnu du manifeste experts (#258 lot 2).'}))
        self.assertTrue(expert_router.is_trigger(
            {'status': 'engine_unavailable', 'reason': 'Anything else failed.'}))

    def test_declared_without_handler_gate_is_trigger_exception(self):
        # Porte déclaré-sans-handler (#258 lot 2) : même exception contractuelle,
        # même raison structurelle — refus définitif, jamais substitué.
        import expert_router
        self.assertFalse(expert_router.is_trigger(
            {'status': 'engine_unavailable',
             'reason_code': 'manifest_no_handler',
             'reason': 'Backend mystery2 sans handler de dispatch (#258 lot 2).'}))
        self.assertFalse(expert_router.is_trigger(
            {'status': 'engine_unavailable',
             'reason_code': 'manifest_disabled',
             'reason': 'Backend metaai désactivé dans experts-manifest.json (#258 lot 2).'}))

    def test_manifest_gate_reason_code_independent_of_message(self):
        import expert_router
        for code in expert_router.MANIFEST_GATE_REASON_CODES:
            self.assertFalse(expert_router.is_trigger(
                {'status': 'engine_unavailable', 'reason_code': code,
                 'reason': 'completely arbitrary message'}))
        # Une sous-chaîne française seule ne porte plus la garantie contractuelle.
        self.assertTrue(expert_router.is_trigger(
            {'status': 'engine_unavailable',
             'reason': 'Backend metaai désactivé dans experts-manifest.json (#258 lot 2).'}))

    def test_expert_router_does_not_import_expert_mcp(self):
        import ast
        source = (Path(__file__).parents[1] / 'expert_router.py').read_text(encoding='utf-8')
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self.assertNotIn('expert_mcp', [alias.name for alias in node.names])
            elif isinstance(node, ast.ImportFrom):
                self.assertNotEqual(node.module, 'expert_mcp')

    # — Branchement record_refusal (lot 3 #258) : observation, jamais re-routage —

    def test_observed_refusal_recorded_without_optin(self):
        # Flag OFF : le refus est OBSERVÉ (route_refusals) même sans opt-in —
        # l'observation est un fait, pas un choix de routage ; le refus
        # d'origine reste inchangé (aucune annotation de substitution).
        bridge = self.bridge(FULL_MANIFEST, automatic_fallback_enabled=False)
        self.codex_admissible(bridge)
        with patch.object(apple_expert, 'configured', return_value=False):
            result = self.delegate(bridge, backend='foundation-models')
        self.assertEqual(result['status'], 'engine_unavailable')
        self.assertNotIn('requested_route', result)
        self.assertNotIn('served_route', result)
        self.assertEqual(bridge.db.execute(
            'SELECT channel, reason FROM route_refusals').fetchone(),
            ('foundation-models', 'engine_unavailable'))

    def test_observed_refusal_manifest_gate_never_recorded(self):
        # Les trois portes manifeste restent définitives : le marqueur lot 2
        # fait échouer is_trigger → AUCUN refus journalisé (refus structurel,
        # pas une indisponibilité transitoire).
        bridge = self.bridge(FULL_MANIFEST)
        self.codex_admissible(bridge)
        result = self.delegate(bridge, backend='metaai')
        self.assertEqual(result['status'], 'engine_unavailable')
        self.assertIsNone(bridge.db.execute(
            'SELECT 1 FROM route_refusals').fetchone())

    def test_final_payload_unchanged_by_observation(self):
        # Porte socket chatgpt (refus déclencheur, backend résolu de la
        # requête) : journalisée, mais l'enveloppe finale reste identique au
        # contrat — l'observation n'ajoute aucune clé au résultat.
        # #292 : la porte porte désormais backend et automatic_fallback ;
        # #288 : eligible_backends vient du refus déclencheur, pas de
        # l'observation (qui n'ajoute toujours aucune clé).
        bridge = self.bridge(FULL_MANIFEST)
        # Aucun candidat : foundation-models (free, servi sans prix depuis #310) neutralisé.
        with patch.object(apple_expert, 'configured', return_value=False):
            result = self.delegate(bridge, backend='chatgpt', request_key='probe-chatgpt')
        self.assertEqual({k: v for k, v in result.items() if k != 'eligible_backends'},
                         {'status': 'engine_unavailable', 'backend': 'chatgpt',
                          'reason': '--chatgpt-state non configuré',
                          'automatic_fallback': False,
                          'request_key': 'probe-chatgpt'})
        self.assertIsInstance(result['eligible_backends'], list)
        self.assertEqual(bridge.db.execute(
            'SELECT channel, reason FROM route_refusals').fetchone(),
            ('chatgpt', 'engine_unavailable'))

    def test_default_chain_skips_vetoed_backend(self):
        # chain_candidates applique le même filtre vetos() que route_choice :
        # un backend avec un refus observé récent est sauté au profit du
        # suivant ; sans refus, il reste premier éligible.
        import expert_router
        bridge = self.bridge(FULL_MANIFEST)
        self.codex_admissible(bridge)
        routing_events.declare(bridge.db, 'foundation-models', 'free')
        with patch.object(apple_expert, 'configured', return_value=True):
            self.assertEqual(expert_router.chain_candidates(
                bridge, ['foundation-models', 'codex']), 'foundation-models')
            routing_events.record_refusal(bridge.db, 'foundation-models', 'engine_unavailable')
            self.assertEqual(expert_router.chain_candidates(
                bridge, ['foundation-models', 'codex']), 'codex')

    def test_recorded_refusal_expires_after_cooldown(self):
        # Cooldown = durée (1800 s), pas une préférence d'ordre définitive :
        # après expiration, la route redevient éligible dans la chaîne.
        import expert_router
        bridge = self.bridge(FULL_MANIFEST)
        self.codex_admissible(bridge)
        routing_events.record_refusal(bridge.db, 'codex', 'quota_blocked')
        self.assertIsNone(expert_router.chain_candidates(bridge, ['codex']))
        bridge.db.execute(
            'UPDATE route_refusals SET ts=?',
            (time.time() - routing_events.REFUSAL_COOLDOWN_S - 1.0,))
        bridge.db.commit()
        self.assertEqual(expert_router.chain_candidates(bridge, ['codex']), 'codex')

    # — Substitution explicite : ordre depuis external_rankings —

    def test_explicit_failure_substitutes_to_cheapest_ranked_candidate(self):
        bridge = self.bridge(FULL_MANIFEST)
        self.codex_admissible(bridge)
        bridge.claude_program = None
        seed_ranking(bridge.db, 'codex', 'openai_gpt-6.1-sol-pro', 2.0)
        external_rankings.populate_model_map(bridge.db)
        with patch.object(apple_expert, 'configured', return_value=True), \
             patch.object(apple_expert, 'review',
                          return_value={'status': 'engine_unavailable',
                                        'reason': 'fm unavailable for test'}), \
             patch.object(expert_mcp, 'review',
                          return_value={'status': 'finished', 'response': 'ok',
                                        'thread_id': 't1', 'resumable': True}):
            result = self.delegate(bridge, backend='foundation-models')
        self.assertEqual(result['status'], 'finished')
        self.assertIs(result['automatic_fallback'], True)
        self.assertEqual(result['requested_route'], 'foundation-models')
        self.assertEqual(result['served_route'], 'codex')
        self.assertEqual(result['backend'], 'codex')

    def test_ranking_order_prefers_cheapest_corroborated_price(self):
        bridge = self.bridge(FULL_MANIFEST)
        routing_events.declare(bridge.db, 'claude-code', 'included')
        self.codex_admissible(bridge)
        bridge.claude_program = 'claude'
        # Porte de facturation (1581-1582) : le dispatch claude-code servi
        # n'aboutit que si l'opérateur a confirmé l'usage gratuit.
        bridge.claude_subscription_only = True
        seed_ranking(bridge.db, 'codex', 'openai_gpt-6.1-sol-pro', 5.0)
        seed_ranking(bridge.db, 'claude-code', 'claude-opus-5', 1.0)
        external_rankings.populate_model_map(bridge.db)
        with patch.object(apple_expert, 'configured', return_value=True), \
             patch.object(apple_expert, 'review',
                          return_value={'status': 'engine_unavailable',
                                        'reason': 'fm unavailable for test'}), \
             patch.object(expert_mcp.claude_expert, 'review',
                          return_value={'status': 'finished', 'response': 'ok'}):
            result = self.delegate(bridge, backend='foundation-models',
                                   request_key='probe-ranking')
        self.assertEqual(result['served_route'], 'claude-code')
        events = [e for e in routing_events.recent(bridge.db) if e['type'] == 'routing_substituted']
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(json.loads(event['requested_route']), {'backend': 'foundation-models'})
        self.assertEqual(json.loads(event['served_route']), {'backend': 'claude-code'})
        self.assertEqual(event['request_key'], 'probe-ranking')
        self.assertEqual(event['admissibility'], 'granted')
        self.assertEqual(event['channel'], 'claude-code')
        self.assertIn('automatic fallback', event['reason'])

    def test_explicit_target_substitution_skips_vetoed_route_issue_298(self):
        """Cible explicite : un candidat avec refus récent n'est pas élu, même le moins cher."""
        import expert_router
        bridge = self.bridge(FULL_MANIFEST)
        routing_events.declare(bridge.db, 'claude-code', 'included')
        self.codex_admissible(bridge)
        bridge.claude_program = 'claude'
        seed_ranking(bridge.db, 'codex', 'openai_gpt-6.1-sol-pro', 5.0)
        seed_ranking(bridge.db, 'claude-code', 'claude-opus-5', 1.0)
        external_rankings.populate_model_map(bridge.db)
        self.assertEqual(expert_router.substitute_for_target(bridge, 'foundation-models'), 'claude-code')
        routing_events.record_refusal(bridge.db, 'claude-code', 'quota_blocked')
        self.assertEqual(expert_router.substitute_for_target(bridge, 'foundation-models'), 'codex')
        routing_events.record_refusal(bridge.db, 'codex', 'quota_blocked')
        self.assertIsNone(expert_router.substitute_for_target(bridge, 'foundation-models'))

    def test_async_desktop_never_substituted_but_listed_issue_288(self):
        # #292/#288 : claude-desktop (included, configuré, même avec un prix
        # corroboré injecté) est un canal asynchrone : jamais dispatché
        # automatiquement, signalé dans eligible_backends (async_channel).
        bridge = self.bridge(FULL_MANIFEST)
        routing_events.declare(bridge.db, 'claude-desktop', 'included')
        bridge.desktop_values = {'socket': 'test'}
        seed_ranking(bridge.db, 'claude-desktop', 'claude-opus-5', 1.0)
        bridge.db.execute("INSERT OR IGNORE INTO external_model_map VALUES ('claude-opus-5','claude-desktop')")
        with patch.object(apple_expert, 'configured', return_value=True), \
             patch.object(apple_expert, 'review',
                          return_value={'status': 'engine_unavailable',
                                        'reason': 'fm unavailable for test'}), \
             patch.object(expert_mcp.claude_desktop, 'review') as desktop:
            result = self.delegate(bridge, backend='foundation-models')
        desktop.assert_not_called()
        self.assertEqual(result['status'], 'engine_unavailable')
        self.assertNotIn('served_route', result)
        listed = {row['backend']: row for row in result['eligible_backends']}
        self.assertEqual(listed['claude-desktop'],
                         {'backend': 'claude-desktop', 'billing': 'included',
                          'explicit_ok': True, 'auto_excluded_reason': 'async_channel',
                          'safety': 'standard'})
        self.assertEqual([e for e in routing_events.recent(bridge.db)
                          if e['type'] == 'routing_substituted'], [])

    def test_substitution_drops_foreign_model_instead_of_catalog_error(self):
        bridge = self.bridge(FULL_MANIFEST)
        bridge.claude_program = 'claude'
        # Refus billing_unverified simulé sur la cible explicite claude-code
        # (sans invoquer le binaire claude réel) ; codex admissible et seul
        # mesurable doit être servi.
        self.codex_admissible(bridge)
        seed_ranking(bridge.db, 'codex', 'openai_gpt-6.1-sol-pro', 2.0)
        external_rankings.populate_model_map(bridge.db)
        with patch.object(expert_mcp.claude_expert, 'review',
                          return_value={'status': 'billing_unverified',
                                        'reason': 'billing_unverified for test'}), \
             patch.object(expert_mcp, 'review',
                          return_value={'status': 'finished', 'response': 'ok',
                                        'thread_id': 't1', 'resumable': True}):
            result = self.delegate(bridge, backend='claude-code', model='opus')
        # Le modèle 'opus' est valide pour la cible défaillante claude-code
        # mais étranger au catalogue codex : retiré sans condition, sinon
        # _codex_admit_model lève ValueError sur l'élu codex et la
        # substitution meurt en incertain.
        self.assertEqual(result['status'], 'finished')
        self.assertIs(result['automatic_fallback'], True)
        self.assertEqual(result['requested_route'], 'claude-code')
        self.assertEqual(result['served_route'], 'codex')
        self.assertEqual(result['backend'], 'codex')

    def test_served_dispatch_exception_returns_original_refusal(self):
        bridge = self.bridge(FULL_MANIFEST)
        self.codex_admissible(bridge)
        seed_ranking(bridge.db, 'codex', 'openai_gpt-6.1-sol-pro', 2.0)
        external_rankings.populate_model_map(bridge.db)
        with patch.object(apple_expert, 'configured', return_value=True), \
             patch.object(apple_expert, 'review',
                          return_value={'status': 'engine_unavailable',
                                        'reason': 'fm unavailable for test'}), \
             patch.object(expert_mcp, 'review', side_effect=RuntimeError('boom')):
            result = self.delegate(bridge, backend='foundation-models')
        # Une exception du backend servi : le refus d'origine est retourné
        # inchangé (request_key mis à part, posé par finish) — aucune clé de
        # substitution, aucun événement routing_substituted.
        self.assertEqual(result['status'], 'engine_unavailable')
        self.assertEqual(result['reason'], 'fm unavailable for test')
        self.assertEqual(result['request_key'], 'probe-router')
        self.assertNotIn('automatic_fallback', result)
        self.assertNotIn('requested_route', result)
        self.assertNotIn('served_route', result)
        self.assertEqual([e for e in routing_events.recent(bridge.db)
                          if e['type'] == 'routing_substituted'], [])

    def test_paid_or_unknown_billing_never_substituted(self):
        bridge = self.bridge(FULL_MANIFEST)
        bridge.claude_program = 'claude'
        bridge.claude_subscription_only = True
        # claude-code : aucune déclaration → unknown ; ironclaw : déclaré
        # 'paid' au registre (#292) et contractuellement NEVER_AUTO. Aucun
        # candidat mesurable.
        with patch.object(apple_expert, 'configured', return_value=False):
            result = self.delegate(bridge, backend='foundation-models')
        self.assertEqual(result['status'], 'engine_unavailable')
        self.assertIs(result['automatic_fallback'], False)
        self.assertIsNone(result.get('served_route'))
        self.assertNotIn('requested_route', result)
        self.assertEqual([e for e in routing_events.recent(bridge.db)
                          if e['type'] == 'routing_substituted'], [])

    def test_ironclaw_never_served_despite_local_free_billing(self):
        import expert_router
        bridge = self.bridge(FULL_MANIFEST)
        # ironclaw est déclaré 'paid' (#292) et reste exclu : NEVER_AUTO_BACKENDS
        # (registre, auto_route) + aucune branche de configuration.
        self.assertNotIn('ironclaw', expert_router._configured_backends(bridge))
        candidates = expert_router._exclude(
            bridge, 'codex', expert_router._configured_backends(bridge))
        self.assertNotIn('ironclaw', candidates)
        self.assertNotEqual(expert_router.substitute_for_target(bridge, 'ironclaw'), 'ironclaw')

    # — default_chain du manifeste —

    def test_default_chain_missing_field_is_legacy_empty(self):
        self.write_manifest(FULL_MANIFEST)
        self.assertEqual(load_default_chain(self.manifest), [])
        bridge = self.bridge(FULL_MANIFEST)
        self.assertEqual(bridge.default_chain, [])

    def test_default_chain_resolved_at_time_t(self):
        document = json.loads(json.dumps(FULL_MANIFEST))
        document['default_chain'] = ['codex', 'foundation-models']
        bridge = self.bridge(document)
        self.assertEqual(bridge.default_chain, ['codex', 'foundation-models'])
        # Sémantique retenue (décision b) : la chaîne par défaut est résolue
        # POST-déclencheur, pas d'office — la délégation sans cible expresse
        # tente d'abord codex ; son échec déclenche la substitution vers
        # l'entrée suivante, évaluée à l'instant T.
        self.codex_admissible(bridge)
        with patch.object(expert_mcp, 'review',
                          return_value={'status': 'quota_blocked',
                                        'reason': 'quota exhausted'}), \
             patch.object(apple_expert, 'configured', return_value=True), \
             patch.object(apple_expert, 'review',
                          return_value={'status': 'finished', 'response': 'ok'}):
            result = self.delegate(bridge, request_key='probe-chain')
        self.assertEqual(result['status'], 'finished')
        self.assertIs(result['automatic_fallback'], True)
        self.assertEqual(result['requested_route'], 'codex')
        self.assertEqual(result['served_route'], 'foundation-models')
        events = [e for e in routing_events.recent(bridge.db)
                  if e['type'] == 'routing_substituted']
        self.assertEqual(len(events), 1)

    def test_substitution_drops_budgets_not_admitted_by_served_issue_298(self):
        """wait_seconds (envoyé par défaut par les clients MCP) ne doit pas tuer la substitution."""
        document = json.loads(json.dumps(FULL_MANIFEST))
        document['default_chain'] = ['codex', 'foundation-models']
        bridge = self.bridge(document)
        self.codex_admissible(bridge)
        with patch.object(expert_mcp, 'review',
                          return_value={'status': 'quota_blocked', 'reason': 'quota exhausted'}), \
             patch.object(apple_expert, 'configured', return_value=True), \
             patch.object(apple_expert, 'review',
                          return_value={'status': 'finished', 'response': 'ok'}) as served:
            result = self.delegate(bridge, request_key='probe-budget', wait_seconds=30)
        self.assertEqual(result['status'], 'finished')
        self.assertEqual(result['served_route'], 'foundation-models')
        served.assert_called_once()

    def test_default_chain_first_entry_not_admissible_falls_to_second(self):
        import expert_router
        document = json.loads(json.dumps(FULL_MANIFEST))
        document['default_chain'] = ['codex', 'foundation-models']
        bridge = self.bridge(document)
        # Test unitaire de chain_candidates : codex non déclaré → unknown →
        # fail-closed (jamais candidat) ; foundation-models 'free' (seed_local)
        # et apple configuré → l'entrée suivante est servie.
        with patch.object(apple_expert, 'configured', return_value=True):
            self.assertEqual(
                expert_router.chain_candidates(
                    bridge, ['codex', 'foundation-models'], exclude=None),
                'foundation-models')

    def test_default_chain_no_candidate_preserves_original_refusal(self):
        # Renommé (ex-test_default_chain_second_entry_configured_is_served) :
        # avec la résolution post-déclencheur, ce cas devient « aucune entrée
        # admissible ET configurée à l'instant T » → refus d'origine inchangé.
        document = json.loads(json.dumps(FULL_MANIFEST))
        document['default_chain'] = ['codex', 'foundation-models']
        bridge = self.bridge(document)
        self.codex_admissible(bridge)
        with patch.object(expert_mcp, 'review',
                          return_value={'status': 'quota_blocked',
                                        'reason': 'quota exhausted'}), \
             patch.object(apple_expert, 'configured', return_value=False):
            result = self.delegate(bridge, request_key='probe-chain3')
        self.assertEqual(result['status'], 'quota_blocked')
        # automatic_fallback=False est posé par le handler codex lui-même ;
        # l'invariant testé est l'ABSENCE d'annotation de substitution.
        self.assertIs(result['automatic_fallback'], False)
        self.assertNotIn('served_route', result)
        self.assertNotIn('requested_route', result)
        self.assertEqual(result['request_key'], 'probe-chain3')
        self.assertEqual([e for e in routing_events.recent(bridge.db)
                          if e['type'] == 'routing_substituted'], [])

    def test_default_chain_validation_errors(self):
        self.write_manifest(FULL_MANIFEST)
        base = json.loads(json.dumps(FULL_MANIFEST))
        cases = [
            ('default_chain must be a nonempty list of backend ids',
             {**base, 'default_chain': []}),
            ('default_chain must be a nonempty list of backend ids',
             {**base, 'default_chain': 'codex'}),
            ('default_chain must not repeat a backend',
             {**base, 'default_chain': ['codex', 'codex']}),
            ('default_chain references unknown backends',
             {**base, 'default_chain': ['nowhere']}),
        ]
        for message, document in cases:
            self.write_manifest(document)
            with self.assertRaises(ValueError, msg=json.dumps(document)) as caught:
                load_default_chain(self.manifest)
            self.assertIn(message, str(caught.exception))

    # — Invariants d'exclusion —

    def test_disabled_backend_never_served_by_substitution(self):
        import expert_router
        document = json.loads(json.dumps(FULL_MANIFEST))
        bridge = self.bridge(document)
        # metaai est désactivé dans FULL_MANIFEST : jamais candidat même si
        # admissible et « configuré » artificiellement.
        routing_events.declare(bridge.db, 'metaai', 'included')
        bridge.metaai_values = {'enabled': True}
        bridge.metaai_tasks = types.SimpleNamespace(
            _conn=types.SimpleNamespace(close=lambda: None))
        candidates = expert_router._exclude(
            bridge, 'foundation-models', expert_router._configured_backends(bridge))
        self.assertNotIn('metaai', candidates)
        self.assertNotIn('ironclaw', candidates)

    def test_implementation_mode_never_substituted(self):
        bridge = self.bridge(FULL_MANIFEST)
        self.codex_admissible(bridge)
        bridge.claude_program = 'claude'
        seed_ranking(bridge.db, 'claude-code', 'claude-opus-5', 1.0)
        external_rankings.populate_model_map(bridge.db)
        args = {'question': 'Q', 'kind': 'expertise', 'mode': 'implementation',
                'backend': 'codex', 'request_key': 'probe-impl', 'paths': ['rollout.jsonl']}
        with patch.object(expert_mcp, 'review',
                          return_value={'status': 'quota_blocked',
                                        'reason': 'quota exhausted'}) as review_mock:
            result = bridge.call('reprise_delegate', args)
        review_mock.assert_called_once()
        self.assertEqual(result['status'], 'quota_blocked')
        self.assertIs(result['automatic_fallback'], False)
        self.assertEqual([e for e in routing_events.recent(bridge.db)
                          if e['type'] == 'routing_substituted'], [])

    # — Refus d'origine inchangé (byte-identique) quand aucun candidat —

    def test_chatgpt_state_gate_payload_unchanged_without_candidate(self):
        bridge = self.bridge(FULL_MANIFEST)
        # La gate socket se déclenche sur le socket par défaut (falsy) —
        # chatgpt_quick n'est jamais touché ; #292 : la gate porte backend et
        # automatic_fallback=False ; finish ajoute request_key ; #288 : la
        # liste eligible_backends accompagne le refus, sans substitution.
        # Aucun candidat : foundation-models (free, servi sans prix depuis #310) neutralisé.
        with patch.object(apple_expert, 'configured', return_value=False):
            result = self.delegate(bridge, backend='chatgpt', request_key='probe-chatgpt')
        self.assertEqual({k: v for k, v in result.items() if k != 'eligible_backends'},
                         {'status': 'engine_unavailable', 'backend': 'chatgpt',
                          'reason': '--chatgpt-state non configuré',
                          'automatic_fallback': False,
                          'request_key': 'probe-chatgpt'})
        self.assertIs(result['automatic_fallback'], False)
        self.assertNotIn('requested_route', result)
        self.assertNotIn('served_route', result)

    def test_busy_envelope_unchanged_with_router(self):
        document = json.loads(json.dumps(FULL_MANIFEST))
        document['backends']['codex'] = {**CODEX, 'capacity': 1}
        bridge = self.bridge(document)
        self.occupy(bridge, 'codex', '0')
        result = self.delegate(bridge, backend='codex', request_key='probe-busy')
        self.assertEqual(result, {'status': 'busy', 'reason_code': 'bridge_busy',
                                  'automatic_retry': False, 'dispatched': False,
                                  'reason': 'Bridge busy: one active expertise per state directory; no automatic retry.'})

    # — Preflight et modes lecture : jamais de substitution —

    def test_preflight_never_substitutes(self):
        bridge = self.bridge(FULL_MANIFEST)
        self.codex_admissible(bridge)
        with patch.object(expert_mcp, 'apple_expert') as apple:
            apple.configured.return_value = True
            result = bridge._call('reprise_delegate',
                                  {'backend': 'foundation-models', 'question': 'Q',
                                   'kind': 'expertise'}, preflight=True)
        self.assertIsNone(result)
        self.assertEqual([e for e in routing_events.recent(bridge.db)
                          if e['type'] == 'routing_substituted'], [])

    def test_substitution_releases_owner_lock_after_served_attach(self):
        bridge = self.bridge({**FULL_MANIFEST, 'automatic_fallback': True}, automatic_fallback_enabled=True)
        self.codex_admissible(bridge)
        bridge.claude_program = None
        seed_ranking(bridge.db, 'codex', 'openai_gpt-6.1-sol-pro', 2.0)
        external_rankings.populate_model_map(bridge.db)

        def fake_call(name, clean, *, preflight=False, on_turn=None, on_stream=None):
            if preflight:
                return None
            if clean.get('backend') == 'foundation-models':
                return {'status': 'engine_unavailable', 'backend': 'foundation-models', 'reason': 'down'}
            if on_turn:
                on_turn({'phase': 'active', 'thread_id': 't-sub', 'turn_id': 'u-sub'})
            return {'status': 'finished', 'backend': 'codex', 'thread_id': 't-sub', 'response': 'ok'}

        with patch.object(bridge, '_call', side_effect=fake_call):
            result = self.delegate(bridge, backend='foundation-models', request_key='sub-owner-release')
        self.assertEqual(result['status'], 'finished')
        self.assertEqual(result['served_route'], 'codex')
        owner_row = bridge.db.execute('SELECT owner FROM delegation_turns WHERE scope=? AND request_key=?',
                                      (bridge.requests.scope, 'sub-owner-release')).fetchone()
        self.assertEqual(owner_row, (None,))

    def test_attempt_substitution_respects_served_slot_and_releases(self):
        doc = json.loads(json.dumps(FULL_MANIFEST))
        doc['automatic_fallback'] = True
        doc['backends']['codex'] = {**CODEX, 'capacity': 1, 'resumable': True}
        bridge = self.bridge(doc, automatic_fallback_enabled=True)
        self.codex_admissible(bridge)
        bridge.claude_program = None
        seed_ranking(bridge.db, 'codex', 'openai_gpt-6.1-sol-pro', 2.0)
        external_rankings.populate_model_map(bridge.db)
        refusal = {'status': 'engine_unavailable', 'backend': 'foundation-models',
                   'reason': 'fm down', 'automatic_fallback': False}

        # Slot occupé : aucune invocation du backend servi, refus d'origine inchangé.
        self.occupy(bridge, 'codex', '0', key='busy-other')
        called = []

        def fake_call_busy(name, clean, *, preflight=False, on_turn=None):
            called.append(clean.get('backend'))
            return {'status': 'finished', 'backend': clean.get('backend')}

        with patch.object(bridge, '_call', side_effect=fake_call_busy):
            out_busy = bridge.attempt_substitution(
                'reprise_delegate', {'backend': 'foundation-models', 'question': 'Q',
                                     'kind': 'expertise', 'request_key': 'sub-busy'},
                'review', lambda _event: None, refusal, key='sub-busy')
        self.assertEqual(out_busy['status'], 'engine_unavailable')
        self.assertEqual(out_busy['backend'], 'foundation-models')
        self.assertEqual(out_busy['reason'], 'fm down')
        self.assertEqual(called, [])
        bridge.db.execute('DELETE FROM expert_active_turns WHERE backend=? AND slot=?', ('codex', '0'))
        bridge.db.commit()

        # Slot libre + exception pendant le dispatch : slot libéré, refus d'origine conservé.
        def fake_call_boom(name, clean, *, preflight=False, on_turn=None):
            row = bridge.db.execute(
                'SELECT slot, request_key FROM expert_active_turns WHERE backend=?', ('codex',)).fetchone()
            self.assertEqual(row, ('0', 'sub-boom'))
            raise RuntimeError('boom')

        with patch.object(bridge, '_call', side_effect=fake_call_boom):
            out_boom = bridge.attempt_substitution(
                'reprise_delegate', {'backend': 'foundation-models', 'question': 'Q',
                                     'kind': 'expertise', 'request_key': 'sub-boom'},
                'review', lambda _event: None, refusal, key='sub-boom')
        self.assertEqual(out_boom['status'], 'engine_unavailable')
        self.assertEqual(out_boom['backend'], 'foundation-models')
        self.assertEqual(out_boom['reason'], 'fm down')
        self.assertIsNone(bridge.db.execute(
            'SELECT 1 FROM expert_active_turns WHERE backend=?', ('codex',)).fetchone())

    # — #827 : routage automatique par type de tâche (décision opérateur 28/12) —

    def test_default_chains_by_kind_routes_claude_caller_properly(self):
        import metaai_taskstore
        import os
        from types import SimpleNamespace
        doc = json.loads(json.dumps(FULL_MANIFEST))
        doc['default_chain'] = ['dsh', 'autoclaw', 'codex', 'foundation-models']
        doc['default_chains_by_kind'] = {
            'batch': ['metaai', 'chatgpt', 'dsh', 'autoclaw', 'codex', 'foundation-models'],
            'review': ['metaai', 'chatgpt', 'dsh', 'autoclaw', 'codex', 'foundation-models'],
            'expertise': ['dsh', 'autoclaw', 'codex', 'foundation-models'],
            'chat': ['dsh', 'autoclaw', 'codex', 'foundation-models'],
        }
        doc['backends']['metaai'] = {'enabled': True, 'capacity': 1, 'session': 'durable_taskstore'}
        doc['backends']['chatgpt'] = {'enabled': True, 'capacity': 1, 'session': 'window_continuation'}
        doc['backends']['dsh'] = {'enabled': True, 'capacity': 1, 'session': 'stdio_thread'}
        doc['backends']['autoclaw'] = {'enabled': True, 'capacity': 1, 'session': 'stdio_thread'}
        meta_dir = self.root.parent / 'metaai-827'
        meta_dir.mkdir(mode=0o700, exist_ok=True)
        os.chmod(meta_dir, 0o700)
        bridge = self.bridge(doc, caller_backend='claude-code')
        self.codex_admissible(bridge)
        bridge.dsh_program = '/fake/dsh'
        bridge.chatgpt_configured = True
        bridge.chatgpt_tasks = SimpleNamespace(db=None, close=lambda: None)
        bridge.metaai_values = {'enabled': True, 'bridge_root': str(meta_dir)}
        bridge.metaai_tasks = metaai_taskstore.TaskStore(str(meta_dir / 'metaai.sqlite'))
        bridge.metaai_inbox = meta_dir / 'inbox'
        bridge.metaai_inbox.mkdir(exist_ok=True)
        self.addCleanup(bridge.metaai_tasks.close)
        # 1) review/batch : metaai (free, async) en #1 même si caller == claude-code et codex admissible
        rev = self.delegate(bridge, kind='review', request_key='k827-review')
        self.assertEqual(rev['backend'], 'metaai')
        # 2) metaai sous veto → chatgpt (#2)
        routing_events.record_refusal(bridge.db, 'metaai', 'engine_unavailable')
        with patch.object(expert_mcp.chatgpt_quick, 'review',
                          return_value={'status': 'finished', 'response': 'gpt'}) as gpt_call:
            bat = self.delegate(bridge, kind='batch', request_key='k827-batch')
        self.assertEqual(bat['backend'], 'chatgpt')
        gpt_call.assert_called_once()
        # 3) question > 19 000 chars → chatgpt écarté → dsh (#3)
        with patch.object(expert_mcp.dsh_expert, 'review',
                          return_value={'status': 'finished', 'response': 'dsh-big'}) as dsh_call:
            big = self.delegate(bridge, kind='review', question='x' * 19500, request_key='k827-big')
        self.assertEqual(big['backend'], 'dsh')
        dsh_call.assert_called_once()
        # 4) expertise (actions/outils) : dsh en #1 (pas codex !)
        with patch.object(expert_mcp.dsh_expert, 'review',
                          return_value={'status': 'finished', 'response': 'dsh-act'}) as dsh_act:
            act = self.delegate(bridge, kind='expertise', request_key='k827-exp')
        self.assertEqual(act['backend'], 'dsh')
        dsh_act.assert_called_once()

    def test_no_admissible_route_refuses_without_codex_fallback(self):
        doc = json.loads(json.dumps(FULL_MANIFEST))
        doc['backends']['dsh'] = {'enabled': True, 'capacity': 1, 'session': 'stdio_thread'}
        doc['default_chain'] = ['dsh', 'codex']
        bridge = self.bridge(doc, caller_backend='claude-code')
        with patch.object(expert_mcp, 'review', side_effect=AssertionError('must not hit codex')):
            res = self.delegate(bridge, kind='expertise', request_key='k827-none')
            self.assertEqual(res['status'], 'no_admissible_route')
            self.assertIs(res['dispatched'], False)
            self.assertIs(res['automatic_fallback'], False)
            receipt = bridge.call('reprise_requests', {'request_key': 'k827-none', 'view': 'receipt'})
            self.assertEqual(receipt['state'], 'recorded')
            # Une deuxième demande équivalente n'est pas bloquée en indeterminate.
            res2 = self.delegate(bridge, kind='expertise', request_key='k827-none-2')
            self.assertEqual(res2['status'], 'no_admissible_route')
            # Les arguments invalides doivent lever ValueError avant toute création de ligne.
            for bad in ({'kind': 'write'}, {'kind': 'review', 'level': 'ultra'},
                        {'kind': 'review', 'chatId': 'c1'}, {'kind': 'review', 'model': 'm1'}):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    self.delegate(bridge, request_key='k827-bad', **bad)
            self.assertIsNone(bridge.db.execute(
                'SELECT 1 FROM delegation_requests WHERE request_key=?', ('k827-bad',)).fetchone())

    def test_real_manifest_excludes_foundation_models_from_batch_and_review(self):
        manifest = json.loads((Path(__file__).parents[1] / 'experts-manifest.json').read_text())
        by_kind = manifest['default_chains_by_kind']
        for kind in ('batch', 'review'):
            self.assertEqual(by_kind[kind][:2], ['metaai', 'chatgpt'])
            self.assertNotIn('foundation-models', by_kind[kind])

    def test_reprise_quotas_populates_codex_admissibility_only_when_fresh(self):
        import quota_knowledge
        bridge = self.bridge(FULL_MANIFEST)
        account = 'a' * 64
        stale = {'identity_status': 'known', 'account_key': account, 'ordinary_usage_allowed_observed': True,
                 'freshness': 'stale', 'observation_status': 'observed', 'pools': []}
        fresh = dict(stale, freshness='recent_read')
        with patch.object(quota_knowledge, 'status', return_value=stale):
            bridge.call('reprise_quotas', {'engine': 'codex-cli', 'refresh': False})
        self.assertEqual(routing_events.billing_class(bridge.db, 'codex'), 'unknown')
        with patch.object(quota_knowledge, 'status', return_value=fresh):
            bridge.call('reprise_quotas', {'engine': 'codex-cli', 'refresh': True})
        self.assertEqual(routing_events.billing_class(bridge.db, 'codex'), 'included')

    def test_default_chains_by_kind_validation_errors(self):
        from expert_schemas import load_default_chains_by_kind
        base = json.loads(json.dumps(FULL_MANIFEST))
        cases = [
            ('unknown kind', {**base, 'default_chains_by_kind': {'bad': ['codex']}}),
            ('nonempty list', {**base, 'default_chains_by_kind': {'review': []}}),
            ('must not repeat', {**base, 'default_chains_by_kind': {'review': ['codex', 'codex']}}),
            ('unknown backends', {**base, 'default_chains_by_kind': {'review': ['nowhere']}}),
        ]
        for msg, doc in cases:
            self.write_manifest(doc)
            with self.assertRaisesRegex(ValueError, msg):
                load_default_chains_by_kind(self.manifest)


if __name__ == '__main__':
    unittest.main()
