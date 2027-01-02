"""#292 registre unique des backends + #288 point 1 (refus avec backends éligibles).

Cohérence : toutes les tables historiques sont DÉRIVÉES du registre ; le
manifeste livré est un sous-ensemble du registre ; chaque entrée déclare tous
les champs. Migration de facturation versionnée, idempotente, non destructive.
eligible_backends est pure (aucun _call, aucune écriture). Aucune substitution
payante après quota_blocked. write_capable n'accorde aucune écriture.
"""
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import apple_expert
import backend_registry as registry
import expert_mcp
import expert_router
import external_rankings
import routing_events
from expert_mcp import BACKEND_MODELS, Bridge, load_experts_manifest

# Littéraux d'origine (avant #292), pour prouver que la dérivation est exacte.
LEGACY_HANDLED = {'codex', 'remote-ssh', 'autoclaw-app', 'ironclaw', 'claude-code', 'claude-desktop',
                  'foundation-models', 'chatgpt', 'metaai',
                  'dsh'}  # #320 : route Reprise → DSH (élue en auto via sa route automatique, #310)
LEGACY_HANDLED |= {'autoclaw'}  # #321 : route Reprise → AutoClaw v2 (élue en auto via sa route automatique, #310)
LEGACY_HANDLED |= {'antigravity-app', 'antigravity-cli'}  # #341 lot 4 : OAuth app et CLI Google AI Studio non privé
# #315 : claude-code déclaré capable d'écrire (worker agentique, grant explicite).
# antigravity-cli : écrit dans le dossier du projet (décision opérateur 28/12).
LEGACY_WRITES = {'codex', 'chatgpt', 'claude-desktop', 'metaai', 'claude-code', 'dsh', 'antigravity-cli'}


class Derivations(unittest.TestCase):
    def test_every_entry_declares_every_field_without_default(self):
        for name, item in registry.BACKENDS.items():
            self.assertEqual(tuple(sorted(item)), tuple(sorted(registry.FIELDS)), name)
            for field in registry.FIELDS:
                if field != 'session':
                    self.assertIsNotNone(item[field], (name, field))
            if item['handler']:
                self.assertIn(item['session'], expert_mcp.EXPERTS_SESSION_MODES, name)
            else:
                self.assertIsNone(item['session'], name)

    def test_tables_derived_from_registry(self):
        self.assertEqual(set(expert_mcp.EXPERTS_HANDLED_BACKENDS), LEGACY_HANDLED)
        self.assertEqual(expert_mcp.EXPERTS_HANDLED_BACKENDS, registry.HANDLER_BACKENDS)
        self.assertEqual(set(expert_mcp.WORKSPACE_WRITE_BACKENDS), LEGACY_WRITES)
        self.assertIs(expert_mcp.WORKSPACE_WRITE_BACKENDS, registry.WRITE_CAPABLE_BACKENDS)
        self.assertEqual(set(expert_router.NEVER_AUTO_BACKENDS), {'ironclaw', 'antigravity-cli', 'remote-ssh', 'autoclaw-app'})  # #310, #341, #770, #779
        self.assertIs(expert_router.NEVER_AUTO_BACKENDS, registry.NEVER_AUTO_BACKENDS)
        self.assertEqual(set(expert_router.ASYNC_RESULT_BACKENDS), {'claude-desktop', 'metaai', 'autoclaw-app'})
        self.assertEqual(routing_events.LOCAL_BILLING, registry.DECLARED_BILLING)
        self.assertEqual(registry.LOCAL_BILLING, {name: item['billing'] for name, item
                                                  in registry.BACKENDS.items()
                                                  if item['billing'] != 'unknown'})

    def test_operator_billing_decisions(self):
        expected = {'chatgpt': 'free', 'metaai': 'free', 'claude-desktop': 'included',
                    'ironclaw': 'paid', 'codex': 'unknown', 'claude-code': 'unknown',
                    'foundation-models': 'free', 'dsh': 'unknown',
                    'antigravity-app': 'unknown', 'antigravity-cli': 'free'}
        expected['autoclaw'] = 'unknown'  # #321 : admise seulement nommée
        for name, billing in expected.items():
            self.assertEqual(registry.billing(name), billing, name)
        # Un prix absent ne vaut jamais zéro : claude-desktop n'a plus de prix API.
        self.assertEqual(external_rankings.CHANNEL_MODEL_MAP['claude-desktop'], ())

    def test_shipped_manifest_is_subset_of_registry(self):
        manifest = load_experts_manifest()
        self.assertLessEqual(set(manifest), set(registry.BACKENDS))
        for name, entry in manifest.items():
            self.assertTrue(registry.handler(name), name)
            self.assertEqual(entry['session'], registry.entry(name)['session'], name)

    def test_manifest_with_backend_unknown_to_registry_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'experts-manifest.json'
            path.write_text(json.dumps({'schema_version': 1, 'backends': {
                'codex': {'session': 'stdio_thread'},
                'openclaw-v1': {'session': 'push_only'}}}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'unknown to backend_registry'):
                load_experts_manifest(path)

    def test_write_capable_grants_no_write(self):
        for name in registry.BACKENDS:
            snapshot = registry.capability_entry(name)
            self.assertIs(snapshot['workspace_write_authorized'], False, name)
            self.assertIs(registry.entry(name)['workspace_write_default'], False, name)
        # Capacité déclarée sans mode implementation : aucun grant possible.
        for name in ('chatgpt', 'claude-desktop', 'metaai'):
            self.assertTrue(registry.entry(name)['write_capable'])
            with self.assertRaises(ValueError):
                registry.capability_entry(name, workspace_write_authorized=True)


class BillingMigration(unittest.TestCase):
    def legacy_db(self):
        # Base « ancienne » : schéma courant mais lignes seedées par l'ancien
        # registre (ironclaw free, pas de claude-desktop ni metaai) plus une
        # déclaration opérateur à préserver.
        db = sqlite3.connect(':memory:')
        routing_events.setup(db)
        for channel in ('foundation-models', 'ironclaw', 'chatgpt', 'asi1', 'asi1-mini'):
            routing_events.declare(db, channel, 'free')
        routing_events.declare(db, 'codex', 'included')
        self.addCleanup(db.close)
        return db

    def rows(self, db):
        return dict(db.execute('SELECT channel, billing_class FROM route_admissibility'))

    def test_migration_reaches_existing_database(self):
        db = self.legacy_db()
        routing_events.seed_local(db)
        rows = self.rows(db)
        self.assertEqual(rows['ironclaw'], 'paid')
        self.assertEqual(rows['claude-desktop'], 'included')
        self.assertEqual(rows['metaai'], 'free')
        self.assertEqual(rows['codex'], 'included')  # observation conservée
        marker = db.execute("SELECT value FROM routing_meta WHERE key='registry_billing_migration_v1'").fetchone()
        self.assertEqual(json.loads(marker[0]), {'inserted': 0, 'kept': 0, 'updated': 1})
        self.assertFalse(routing_events.admissible(db, 'ironclaw', True)[0])

    def test_migration_is_idempotent_and_never_replayed(self):
        db = self.legacy_db()
        routing_events.seed_local(db)
        # Déclaration opérateur postérieure : jamais écrasée par un rejeu.
        routing_events.declare(db, 'ironclaw', 'free')
        self.assertEqual(routing_events.migrate_declared_billing(db), {})
        routing_events.seed_local(db)
        self.assertEqual(self.rows(db)['ironclaw'], 'free')

    def test_migration_keeps_non_seeded_value(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        routing_events.setup(db)
        routing_events.declare(db, 'ironclaw', 'unknown')
        applied = routing_events.migrate_declared_billing(db)
        self.assertEqual(applied, {1: {'inserted': 0, 'kept': 1, 'updated': 0}})
        self.assertEqual(self.rows(db)['ironclaw'], 'unknown')

    def test_fresh_database_seeds_registry_values(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        routing_events.setup(db)
        routing_events.seed_local(db)
        self.assertEqual(self.rows(db), dict(registry.DECLARED_BILLING))


def seed_catalog(bridge):
    bridge._codex_catalog_cache = {
        'models': [{'model': model, 'displayName': model,
                    'supportedReasoningEfforts': ['low', 'medium', 'high']}
                   for model in BACKEND_MODELS['codex']],
        'source': 'live', 'updated_at': '2026-11-20T15:00:00+00:00', 'error': None}
    bridge._codex_catalog_time = time.monotonic()


def seed_price(db, channel, model, price):
    for source in ('artificial-analysis', 'openrouter'):
        external_rankings.ingest(db, source, [{'model': model, 'metric': 'price_per_mtok',
                                               'value': price}], url='')
    db.execute('INSERT OR IGNORE INTO external_model_map VALUES (?,?)', (model, channel))
    db.commit()


MANIFEST = {'schema_version': 1, 'default_chain': ['codex', 'foundation-models'], 'backends': {
    'codex': {'session': 'stdio_thread', 'capacity': 2, 'resumable': True},
    'claude-code': {'session': 'stdio_thread', 'capacity': 2, 'resumable': True},
    'claude-desktop': {'session': 'durable_taskstore'},
    'chatgpt': {'session': 'window_continuation', 'resumable': True},
    'foundation-models': {'session': 'push_only'},
    'ironclaw': {'session': 'push_only'},
    'metaai': {'session': 'durable_taskstore'}}}


class EligibleBackends(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'project'
        self.root.mkdir()
        self.state = Path(self.temp.name) / 'state'
        self.manifest = Path(self.temp.name) / 'experts-manifest.json'
        self.manifest.write_text(json.dumps(MANIFEST), encoding='utf-8')

    def bridge(self, fallback):
        with patch.object(expert_mcp, 'EXPERTS_MANIFEST_PATH', self.manifest):
            bridge = Bridge(self.root, {}, self.state, automatic_fallback_enabled=fallback)
        bridge.program = 'codex'
        seed_catalog(bridge)
        self.addCleanup(bridge.close)
        return bridge

    def delegate(self, bridge, **extra):
        args = {'question': 'Q', 'kind': 'expertise', 'request_key': 'probe-288'}
        args.update(extra)
        return bridge.call('reprise_delegate', args)

    def test_no_backend_quota_blocked_lists_eligible_with_flag_off(self):
        # #288.1 / #827 : codex admissible (included) → choisi par la chaîne,
        # quota_blocked ; drapeau off : aucun dispatch, refus d'origine + eligible_backends.
        bridge = self.bridge(False)
        routing_events.declare(bridge.db, 'codex', 'included')
        with patch.object(expert_mcp, 'review',
                          return_value={'status': 'quota_blocked', 'reason': 'quota exhausted'}), \
             patch.object(apple_expert, 'configured', return_value=True), \
             patch.object(apple_expert, 'review') as served:
            result = self.delegate(bridge)
        served.assert_not_called()
        self.assertEqual(result['status'], 'quota_blocked')
        self.assertNotIn('served_route', result)
        listed = {row['backend']: row for row in result['eligible_backends']}
        self.assertNotIn('codex', listed)  # cible défaillante exclue
        self.assertEqual(listed['foundation-models'],
                         {'backend': 'foundation-models', 'billing': 'free',
                          'explicit_ok': True, 'auto_excluded_reason': None,
                          'safety': 'standard'})

    def test_explicit_target_no_longer_requires_external_price(self):
        bridge = self.bridge(False)
        bridge.claude_program = 'claude'
        with patch.object(apple_expert, 'configured', return_value=False):
            listed = expert_router.eligible_backends(bridge, 'foundation-models', explicit=True)
        reasons = {row['backend']: row['auto_excluded_reason'] for row in listed}
        self.assertEqual(reasons['claude-code'], 'billing_unknown')
        routing_events.declare(bridge.db, 'codex', 'included')
        listed = expert_router.eligible_backends(bridge, 'foundation-models', explicit=True)
        # #310 : une route included est servie sans prix corroboré.
        self.assertIsNone({row['backend']: row['auto_excluded_reason'] for row in listed}['codex'])

    def test_eligible_backends_is_pure(self):
        bridge = self.bridge(True)
        bridge.claude_program = 'claude'
        bridge.desktop_values = {'socket': 'x'}
        before = bridge.db.total_changes
        with patch.object(Bridge, '_call', side_effect=AssertionError('dispatch')) as call, \
             patch.object(apple_expert, 'review', side_effect=AssertionError('dispatch')), \
             patch.object(apple_expert, 'configured', return_value=True):
            listed = expert_router.eligible_backends(bridge, 'codex', explicit=False)
        call.assert_not_called()
        self.assertEqual(bridge.db.total_changes, before)
        self.assertEqual({row['backend'] for row in listed},
                         {'claude-code', 'claude-desktop', 'foundation-models'})
        self.assertEqual({row['backend']: row['auto_excluded_reason'] for row in listed}['claude-desktop'],
                         'async_channel')

    def test_no_paid_substitution_after_quota_blocked(self):
        # codex quota_blocked ; seuls candidats configurés : claude-code et
        # ironclaw déclarés PAYANTS (prix corroborés les plus bas) — jamais servis.
        bridge = self.bridge(True)
        bridge.claude_program = 'claude'
        bridge.claude_subscription_only = True
        routing_events.declare(bridge.db, 'codex', 'included')
        routing_events.declare(bridge.db, 'claude-code', 'paid')
        seed_price(bridge.db, 'claude-code', 'claude-opus-5', 0.01)
        seed_price(bridge.db, 'ironclaw', 'ironclaw-model', 0.01)
        with patch.object(expert_mcp, 'review',
                          return_value={'status': 'quota_blocked', 'reason': 'quota exhausted'}), \
             patch.object(expert_mcp.claude_expert, 'review') as claude, \
             patch.object(expert_mcp.ironclaw, 'review') as iron, \
             patch.object(apple_expert, 'configured', return_value=False):
            explicit = self.delegate(bridge, backend='codex', request_key='probe-paid-1')
            chained = self.delegate(bridge, request_key='probe-paid-2')
        claude.assert_not_called()
        iron.assert_not_called()
        self.assertEqual(explicit['status'], 'quota_blocked')
        # #827 : après le refus de codex, chain_candidates() saute codex (refus-recent)
        # et claude-code (paid) : refus explicite no_admissible_route, jamais de repli payant.
        self.assertEqual(chained['status'], 'no_admissible_route')
        for result in (explicit, chained):
            self.assertNotIn('served_route', result)
            reasons = {row['backend']: row['auto_excluded_reason'] for row in result['eligible_backends']}
            self.assertEqual(reasons['claude-code'], 'veto:paid')
        self.assertEqual([e for e in routing_events.recent(bridge.db)
                          if e['type'] == 'routing_substituted'], [])

    def test_ironclaw_abliterated_never_substituted_and_always_flagged(self):
        # Opérateur 29/11 : ironclaw payant, LLM abliteré, auto_route False.
        entry = registry.entry('ironclaw')
        self.assertEqual((entry['billing'], entry['auto_route'], entry['safety']),
                         ('paid', False, 'abliterated'))
        self.assertTrue(all(item['safety'] == 'standard'
                            for name, item in registry.BACKENDS.items() if name != 'ironclaw'))
        bridge = self.bridge(True)
        routing_events.declare(bridge.db, 'codex', 'included')
        # Même déclaré free et le moins cher, et même forcé « configuré »,
        # ironclaw n'est jamais élu (ni ciblé, ni via la chaîne).
        routing_events.declare(bridge.db, 'ironclaw', 'free')
        seed_price(bridge.db, 'ironclaw', 'ironclaw-model', 0.001)
        forced = lambda b: ['codex', 'ironclaw', 'foundation-models']
        with patch.object(expert_router, '_configured_backends', side_effect=forced):
            # #310 : codex (included) est servi sans prix ; ironclaw jamais.
            self.assertEqual(expert_router.substitute_for_target(bridge, 'foundation-models'), 'codex')
            self.assertIsNone(expert_router.chain_candidates(bridge, ['ironclaw'], exclude='codex'))
            listed = expert_router.eligible_backends(bridge, 'codex', explicit=False)
        iron = next(row for row in listed if row['backend'] == 'ironclaw')
        self.assertTrue(iron['explicit_ok'])
        self.assertEqual(iron['safety'], 'abliterated')
        self.assertEqual(iron['auto_excluded_reason'], 'veto:never_auto')
        # Toute ligne explicit_ok d'ironclaw porte la mention, sans exception.
        for row in listed:
            if row['backend'] == 'ironclaw' and row['explicit_ok']:
                self.assertEqual(row['safety'], 'abliterated')
        backends = {row['id']: row for row in bridge.call('reprise_backends', {})['backends']}
        self.assertEqual(backends['ironclaw']['safety'], 'abliterated')
        self.assertIs(backends['ironclaw']['auto_route'], False)
        experts = {row['id']: row for row in bridge.call('reprise_experts_list', {})['backends']}
        self.assertEqual(experts['ironclaw']['safety'], 'abliterated')
        self.assertEqual(experts['codex']['safety'], 'standard')

    def test_manifest_gate_refusal_has_no_eligible_list(self):
        document = json.loads(json.dumps(MANIFEST))
        document['backends']['metaai']['enabled'] = False
        self.manifest.write_text(json.dumps(document), encoding='utf-8')
        bridge = self.bridge(True)
        result = self.delegate(bridge, backend='metaai')
        self.assertIn('désactivé', result['reason'])
        self.assertNotIn('eligible_backends', result)



class RouteBilling(unittest.TestCase):
    """#310 (opérateur 30/11) : facturation PAR ROUTE, source unique."""

    def test_declared_route_classes(self):
        cases = [
            (('dsh', 'morph', 'morph-dsv41flash-1017'), 'unknown'),  # exclu (opérateur 24/12, #706)
            (('dsh', 'morph', 'morph-glm53-744b'), 'unknown'),
            (('dsh', 'xiaomi-token-plan-ams', 'mimo-v2.6-pro'), 'included'),
            (('dsh', 'xiaomi', 'mimo-v2.6-pro'), 'unknown'),  # MiMo API : non déclarée
            (('dsh', 'deepseek-official', 'deepseek-v4-pro'), 'paid'),
            (('dsh', 'asi-cloud', 'asi1'), 'free'),  # opérateur 30/11 : ASI1 gratuit sur CUDOS
            (('dsh', 'asi-cloud', 'asi1-mini'), 'free'),
            (('dsh', 'asi-cloud', 'openai/gpt-oss-20b'), 'unknown'),
            (('dsh', 'asi-cloud', 'deepseek/deepseek-v4-flash-0731'), 'unknown'),
            (('dsh', 'asi-cloud', 'ASI1'), 'unknown'),  # correspondance exacte
            (('dsh', 'Morph', 'morph-dsv41flash-1017'), 'unknown'),  # correspondance exacte
            (('autoclaw', 'account:zai-individual-coding-plan', 'GLM-5.3'), 'included'),
            (('autoclaw', 'account:zai-team-coding-plan', 'GLM-5.3'), 'unknown'),
            (('autoclaw', 'morph', 'morph-dsv41flash-1017'), 'unknown'),
            (('codex', 'morph', 'x'), 'unknown'),
        ]
        for key, expected in cases:
            self.assertEqual(registry.route_billing(*key), expected, key)

    def test_auto_routes_and_eligibility(self):
        self.assertEqual(registry.auto_route('dsh'), {'provider': 'asi-cloud', 'model': 'asi1'})
        self.assertEqual(registry.auto_route('autoclaw'),
                         {'provider': 'account:zai-individual-coding-plan', 'model': 'GLM-5.3'})
        self.assertIsNone(registry.auto_route('ironclaw'))
        for name in registry.ROUTED_BACKENDS:
            self.assertTrue(registry.auto_declared(name), name)
            self.assertNotIn('effort', registry.AUTO_ROUTES[name])  # jamais d'effort en auto
        import dsh_expert
        self.assertEqual(dsh_expert.DSH_ROUTES[('morph', 'morph-dsv41flash-1017')]['efforts'], ())  # #81
        self.assertFalse(registry.auto_declared('ironclaw'))
        with patch.dict(registry.AUTO_ROUTES, {'dsh': {'provider': 'deepseek-official', 'model': 'x'}}):
            self.assertIsNone(registry.auto_route('dsh'))
            self.assertFalse(registry.auto_declared('dsh'))
        # Morph exclu (#706) : absent des routes annoncées, refusé comme route automatique.
        self.assertNotIn('morph', [row['provider'] for row in registry.route_billing_table('dsh')])
        with patch.dict(registry.AUTO_ROUTES, {'dsh': {'provider': 'morph', 'model': 'morph-dsv41flash-1017'}}):
            self.assertIsNone(registry.auto_route('dsh'))
        with patch.dict(registry.AUTO_ROUTES, {}, clear=True):
            self.assertFalse(registry.auto_declared('autoclaw'))

    def test_admissibility_reads_route_class_without_seeded_row(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        routing_events.setup(db)
        routing_events.seed_local(db)
        self.assertIsNone(db.execute("SELECT 1 FROM route_admissibility WHERE channel IN ('dsh','autoclaw')").fetchone())
        self.assertEqual(routing_events.admissible(db, 'dsh', True), (True, 'free'))
        self.assertEqual(routing_events.admissible(db, 'dsh', True, {'provider': 'deepseek-official', 'model': 'x'}),
                         (False, 'paid'))
        self.assertEqual(routing_events.admissible(db, 'dsh', False, {'provider': 'deepseek-official', 'model': 'x'}),
                         (True, 'paid'))
        self.assertEqual(routing_events.admissible(db, 'autoclaw', False, {'provider': 'zz', 'model': 'x'}),
                         (True, 'unknown'))
        # Une déclaration n'est pas une observation : pas de quota-perime après 24 h.
        later = time.time() + 3 * routing_events.DEFAULT_VETO_TTL_S
        with patch('time.time', return_value=later):
            self.assertEqual(routing_events.vetos(db, 'dsh'), [])
        routing_events.record_refusal(db, 'dsh', 'quota_blocked')
        self.assertEqual(routing_events.vetos(db, 'dsh'), ['refus-recent'])
        with patch.dict(registry.AUTO_ROUTES, {'dsh': {'provider': 'deepseek-official', 'model': 'x'}}):
            self.assertIn('paid', routing_events.vetos(db, 'dsh'))


if __name__ == '__main__':
    unittest.main()
