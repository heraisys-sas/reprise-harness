"""Tests du lot ① du routeur de délégation : vetos, task_class, non-fusion.

Convention : reprise.tests.test_external_rankings (DatabaseTestCase avec
memory_db : sqlite :memory: + routing_events.setup). Aucune donnée payante
n'est jamais éligible ; aucun test ne brancher expert_mcp (lot ① : aucun
branchement automatique).
"""
import sqlite3
import sys
import time
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import external_rankings
import routing_events


class DatabaseTestCase(unittest.TestCase):
    """Base des tests SQLite : toute connexion créée est fermée en fin de test."""

    def memory_db(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        routing_events.setup(db)  # crée journal + cache + route_refusals
        return db


def seed_channel(db, channel, model, metric, value, sources=('artificial-analysis', 'openrouter')):
    """Insère le mapping canal→modèle puis ingère la métrique depuis sources.
    Mapping idempotent (OR IGNORE) : un même modèle peut être ensemencé
    avec plusieurs métriques dans un même test."""
    db.execute("INSERT OR IGNORE INTO external_model_map VALUES (?,?)", (model, channel))
    for source in sources:
        external_rankings.ingest(db, source,
                                 [{'model': model, 'metric': metric, 'value': value}])


class QualityIndexTests(DatabaseTestCase):
    """Exigence 1 : quality_index accepté d'une source unique ; divergence
    qualité jetant quality_index seul, sans tuer le prix."""

    def test_quality_single_source_is_used(self):
        db = self.memory_db()
        seed_channel(db, 'codex', 'gpt-6', 'quality_index', 71.0,
                     sources=('artificial-analysis',))
        m = external_rankings.route_metrics(db, 'codex')
        self.assertEqual(m['quality_index'], 71.0)
        self.assertFalse(m['conflict'])

    def test_quality_divergence_drops_quality_only_price_survives(self):
        db = self.memory_db()
        seed_channel(db, 'codex', 'gpt-6', 'price_per_mtok', 2.0)
        external_rankings.ingest(db, 'artificial-analysis',
                                 [{'model': 'gpt-6', 'metric': 'quality_index', 'value': 60.0}])
        external_rankings.ingest(db, 'openrouter',
                                 [{'model': 'gpt-6', 'metric': 'quality_index', 'value': 95.0}])
        m = external_rankings.route_metrics(db, 'codex')
        self.assertTrue(m['conflict'])
        self.assertIsNone(m['quality_index'])
        self.assertEqual(m['price_per_mtok'], 2.0)
        self.assertEqual(m['origin'], 'external-cache')

    def test_price_divergence_still_drops_everything(self):
        db = self.memory_db()
        seed_channel(db, 'codex', 'gpt-6', 'quality_index', 71.0,
                     sources=('artificial-analysis',))
        external_rankings.ingest(db, 'artificial-analysis',
                                 [{'model': 'gpt-6', 'metric': 'price_per_mtok', 'value': 1.0}])
        external_rankings.ingest(db, 'openrouter',
                                 [{'model': 'gpt-6', 'metric': 'price_per_mtok', 'value': 9.0}])
        m = external_rankings.route_metrics(db, 'codex')
        self.assertTrue(m['conflict'])
        self.assertIsNone(m['price_per_mtok'])
        # Abandon historique global : la qualité (pourtant saine) est perdue
        # avec le prix — comportement inchangé hors quality_index.
        self.assertIsNone(m['quality_index'])

    def test_no_averaging_on_divergent_price(self):
        db = self.memory_db()
        db.execute("INSERT INTO external_model_map VALUES ('gpt-6','codex')")
        external_rankings.ingest(db, 'artificial-analysis',
                                 [{'model': 'gpt-6', 'metric': 'price_per_mtok', 'value': 1.0}])
        external_rankings.ingest(db, 'openrouter',
                                 [{'model': 'gpt-6', 'metric': 'price_per_mtok', 'value': 3.0}])
        m = external_rankings.route_metrics(db, 'codex')
        self.assertTrue(m['conflict'])
        self.assertIsNone(m['price_per_mtok'])  # jamais (1+3)/2 = 2.0


class VetosTests(DatabaseTestCase):
    """Exigence 2 : vetos(db, channel, ttl_s=None) — paid/unknown en auto,
    quota-perime via ttl, registre route_refusals + refus-recent."""

    def test_vetos_paid(self):
        db = self.memory_db()
        routing_events.declare(db, 'claude-api', 'paid')
        self.assertEqual(routing_events.vetos(db, 'claude-api'), ['paid'])

    def test_vetos_unknown_fail_closed(self):
        db = self.memory_db()
        # Canal jamais déclaré : défaut fail-closed.
        self.assertEqual(routing_events.vetos(db, 'never-declared'), ['unknown'])

    def test_vetos_free_and_included_fresh_no_veto(self):
        db = self.memory_db()
        routing_events.declare(db, 'local-free', 'free')
        routing_events.declare(db, 'sub', 'included')
        self.assertEqual(routing_events.vetos(db, 'local-free'), [])
        self.assertEqual(routing_events.vetos(db, 'sub'), [])

    def test_vetos_quota_perime_after_ttl(self):
        db = self.memory_db()
        routing_events.declare(db, 'sub', 'included')
        db.execute('UPDATE route_admissibility SET updated_at=? WHERE channel=?',
                   (time.time() - 86401.0, 'sub'))
        db.commit()
        self.assertEqual(routing_events.vetos(db, 'sub'), ['quota-perime'])

    def test_vetos_quota_perime_respects_explicit_ttl(self):
        db = self.memory_db()
        routing_events.declare(db, 'sub', 'included')
        db.execute('UPDATE route_admissibility SET updated_at=? WHERE channel=?',
                   (time.time() - 90.0, 'sub'))
        db.commit()
        # ttl_s=60 : périmé (90 > 60). ttl_s=120 : encore frais (90 < 120).
        self.assertEqual(routing_events.vetos(db, 'sub', ttl_s=60.0), ['quota-perime'])
        self.assertEqual(routing_events.vetos(db, 'sub', ttl_s=120.0), [])

    def test_vetos_quota_perime_never_for_free_routes(self):
        db = self.memory_db()
        routing_events.declare(db, 'free', 'free')
        db.execute('UPDATE route_admissibility SET updated_at=0 WHERE channel=?', ('free',))
        db.commit()
        # free n'a pas de quota : jamais quota-perime, même updated_at=0.
        self.assertEqual(routing_events.vetos(db, 'free'), [])

    def test_vetos_refus_recent(self):
        db = self.memory_db()
        routing_events.declare(db, 'codex', 'included')
        routing_events.record_refusal(db, 'codex', 'quota_blocked')
        self.assertEqual(routing_events.vetos(db, 'codex'), ['refus-recent'])

    def test_vetos_refus_old_ignored(self):
        db = self.memory_db()
        routing_events.declare(db, 'codex', 'included')
        routing_events.record_refusal(db, 'codex', 'quota_blocked')
        db.execute('UPDATE route_refusals SET ts=?', (time.time() - 3601.0,))
        db.commit()
        self.assertEqual(routing_events.vetos(db, 'codex'), [])

    def test_record_refusal_requires_nonempty_reason(self):
        db = self.memory_db()
        for bad in ('', '   ', None, 42):
            with self.assertRaises(ValueError):
                routing_events.record_refusal(db, 'codex', bad)
        routing_events.record_refusal(db, 'codex', '  quota  ')
        self.assertEqual(db.execute('SELECT reason FROM route_refusals').fetchone()[0],
                         'quota')  # trim appliqué

    def test_vetos_never_widens_admissibility(self):
        """Un veto n'est jamais un passe-droit : paid/unknown vetos sont un
        sous-ensemble strict des routes refusées par admissible(auto)."""
        db = self.memory_db()
        for channel, billing in (('sub', 'included'), ('free', 'free'),
                                 ('pay', 'paid')):
            routing_events.declare(db, channel, billing)
        # 'ghost' n'est jamais déclaré : billing lu = unknown (fail-closed).
        # paid → veto paid ; included/free → pas de veto billing. Cohérent
        # avec admissible(automatic=True).
        self.assertEqual(routing_events.vetos(db, 'sub'), [])
        self.assertEqual(routing_events.vetos(db, 'free'), [])
        self.assertEqual(routing_events.vetos(db, 'pay'), ['paid'])
        self.assertEqual(routing_events.vetos(db, 'ghost'), ['unknown'])


class TaskClassTests(DatabaseTestCase):
    """Exigence 3 : route_choice(..., task_class=None|rapide|exigeant|interactif)."""

    def _two_channels(self, db):
        routing_events.declare(db, 'codex', 'included')
        routing_events.declare(db, 'fm', 'free')
        seed_channel(db, 'codex', 'gpt-6', 'price_per_mtok', 2.0)
        seed_channel(db, 'fm', 'gpt-fm', 'price_per_mtok', 5.0)

    def test_task_class_none_keeps_historical_behavior(self):
        db = self.memory_db()
        self._two_channels(db)
        self.assertEqual(external_rankings.route_choice(
            db, ['codex', 'fm'], automatic=True), 'codex')  # le moins cher

    def test_task_class_none_strict_no_quality_requirement(self):
        db = self.memory_db()
        self._two_channels(db)
        # Aucune donnée qualité nulle part : task_class=None choisit quand
        # même le moins cher (pas d'exigence implicite de qualité).
        self.assertEqual(external_rankings.route_choice(
            db, ['codex', 'fm'], automatic=True, task_class=None), 'codex')

    def test_task_class_invalid_raises(self):
        db = self.memory_db()
        with self.assertRaises(ValueError):
            external_rankings.route_choice(db, ['codex'], task_class='urgente')

    def _plans(self, db):
        routing_events.declare(db, 'codex', 'included')
        routing_events.declare(db, 'chatgpt', 'free')
        seed_channel(db, 'codex', 'gpt-6', 'price_per_mtok', 2.0)
        seed_channel(db, 'chatgpt', 'gpt-chat', 'price_per_mtok', 5.0)

    def _quality(self, db, **values):
        for channel, value in values.items():
            seed_channel(db, channel, {'codex': 'gpt-6', 'chatgpt': 'gpt-chat'}.get(channel, 'best-model'),
                         'quality_index', value, sources=('artificial-analysis',))

    def _exigeant(self, db, channels=('codex', 'chatgpt')):
        choice = external_rankings.route_choice(db, list(channels), automatic=True, task_class='exigeant')
        return choice, choice and external_rankings.quality_warning(db, external_rankings.route_metrics(db, choice))

    def test_exigeant_takes_the_cheapest_route_close_to_the_best_model(self):
        db = self.memory_db()
        self._plans(db)
        self._quality(db, codex=56.0, chatgpt=64.0, autre=65.0)      # 56 >= 85 % de 65
        self.assertEqual(self._exigeant(db), ('codex', None))

    def test_exigeant_prefers_sufficient_quality_over_price(self):
        db = self.memory_db()
        self._plans(db)
        self._quality(db, codex=40.0, chatgpt=64.0, autre=65.0)
        self.assertEqual(self._exigeant(db), ('chatgpt', None))

    def test_exigeant_below_the_level_serves_the_best_quality_with_a_warning(self):
        db = self.memory_db()
        self._plans(db)
        self._quality(db, codex=30.0, chatgpt=40.0, autre=65.0)
        self.assertEqual(self._exigeant(db), ('chatgpt', 'qualité 40, en dessous du niveau conseillé (55)'))

    def test_exigeant_without_measure_serves_the_first_route_with_a_warning(self):
        db = self.memory_db()
        self._plans(db)
        self.assertEqual(self._exigeant(db), ('codex', 'qualité non mesurée pour cette route'))
        self._quality(db, autre=65.0)
        self.assertEqual(self._exigeant(db), ('codex', 'qualité non mesurée pour cette route'))

    def test_exigeant_never_serves_a_paid_unknown_light_or_refused_route(self):
        db = self.memory_db()
        self._plans(db)
        routing_events.declare(db, 'pay', 'paid')
        routing_events.declare(db, 'foundation-models', 'free')
        self._quality(db, pay=65.0)
        self.assertEqual(self._exigeant(db, ('pay', 'ghost', 'ironclaw', 'foundation-models')), (None, None))
        routing_events.record_refusal(db, 'codex', 'quota_blocked')
        self.assertEqual(self._exigeant(db)[0], 'chatgpt')

    def test_exigeant_ignores_a_source_on_another_scale(self):
        db = self.memory_db()
        self._plans(db)
        self._quality(db, codex=60.0)
        external_rankings.ingest(db, 'lmarena', [{'model': 'elo-model', 'metric': 'quality_index', 'value': 1400.0}])
        self.assertEqual(self._exigeant(db), ('codex', None))

    def test_interactif_requires_latency_and_ttft_under_thresholds(self):
        db = self.memory_db()
        self._two_channels(db)
        seed_channel(db, 'codex', 'gpt-6', 'latency_ms', 1200.0)
        seed_channel(db, 'codex', 'gpt-6', 'ttft_ms', 900.0)
        self.assertEqual(external_rankings.route_choice(
            db, ['codex', 'fm'], automatic=True, task_class='interactif'), 'codex')

    def test_interactif_rejects_latency_above_threshold(self):
        db = self.memory_db()
        self._two_channels(db)
        seed_channel(db, 'codex', 'gpt-6', 'latency_ms', 3001.0)
        seed_channel(db, 'codex', 'gpt-6', 'ttft_ms', 900.0)
        self.assertIsNone(external_rankings.route_choice(
            db, ['codex', 'fm'], automatic=True, task_class='interactif'))

    def test_interactif_rejects_ttft_above_threshold(self):
        db = self.memory_db()
        self._two_channels(db)
        seed_channel(db, 'codex', 'gpt-6', 'latency_ms', 1200.0)
        seed_channel(db, 'codex', 'gpt-6', 'ttft_ms', 1501.0)
        self.assertIsNone(external_rankings.route_choice(
            db, ['codex', 'fm'], automatic=True, task_class='interactif'))

    def test_interactif_rejects_missing_metrics(self):
        db = self.memory_db()
        self._two_channels(db)
        seed_channel(db, 'codex', 'gpt-6', 'latency_ms', 1200.0)
        # ttft_ms manquant : rejeté (pas d'extrapolation, pas de repli).
        self.assertIsNone(external_rankings.route_choice(
            db, ['codex', 'fm'], automatic=True, task_class='interactif'))

    def test_rapide_prefers_local_free_when_corroborated(self):
        db = self.memory_db()
        self._two_channels(db)
        # fm est 'free', plus cher (5.0) que codex (2.0) : rapide → fm.
        self.assertEqual(external_rankings.route_choice(
            db, ['codex', 'fm'], automatic=True, task_class='rapide'), 'fm')

    def test_rapide_falls_back_to_cheapest_without_local_free(self):
        db = self.memory_db()
        routing_events.declare(db, 'codex', 'included')
        routing_events.declare(db, 'other', 'included')
        seed_channel(db, 'codex', 'gpt-6', 'price_per_mtok', 2.0)
        seed_channel(db, 'other', 'gpt-other', 'price_per_mtok', 1.0)
        self.assertEqual(external_rankings.route_choice(
            db, ['codex', 'other'], automatic=True, task_class='rapide'), 'other')

    def test_rapide_never_prefers_paid_or_ironclaw(self):
        db = self.memory_db()
        routing_events.declare(db, 'codex', 'included')
        routing_events.declare(db, 'ironclaw', 'free')
        routing_events.declare(db, 'pay', 'paid')
        seed_channel(db, 'codex', 'gpt-6', 'price_per_mtok', 2.0)
        seed_channel(db, 'ironclaw', 'gpt-ic', 'price_per_mtok', 0.0)
        seed_channel(db, 'pay', 'gpt-pay', 'price_per_mtok', 0.01)
        # ironclaw exclu contractuellement (NEVER_AUTO) ; pay inadmissible
        # en auto : rapide élit codex.
        self.assertEqual(external_rankings.route_choice(
            db, ['codex', 'ironclaw', 'pay'], automatic=True,
            task_class='rapide'), 'codex')


class NonMergeTests(DatabaseTestCase):
    """Exigence 4 : non-fusion claude-desktop vs claude-code."""

    def test_claude_desktop_and_claude_code_stay_separate(self):
        db = self.memory_db()
        routing_events.declare(db, 'claude-desktop', 'included')
        routing_events.declare(db, 'claude-code', 'included')
        # Modèles externes distincts par canal, prix distincts (hors graines de
        # setup : claude-opus-5 est rattaché d'office à claude-code, #436).
        seed_channel(db, 'claude-desktop', 'opus-desktop-test', 'price_per_mtok', 1.0)
        seed_channel(db, 'claude-code', 'claude-opus-5-code', 'price_per_mtok', 3.0)
        m_desktop = external_rankings.route_metrics(db, 'claude-desktop')
        m_code = external_rankings.route_metrics(db, 'claude-code')
        self.assertEqual(m_desktop['price_per_mtok'], 1.0)
        self.assertEqual(m_code['price_per_mtok'], 3.0)
        # Élections indépendantes : chaque canal garde son propre prix.
        self.assertEqual(external_rankings.route_choice(
            db, ['claude-desktop'], automatic=True), 'claude-desktop')
        self.assertEqual(external_rankings.route_choice(
            db, ['claude-code'], automatic=True), 'claude-code')
        # Choix global : le prix distinct prouve qu'aucune fusion n'a eu lieu.
        self.assertEqual(external_rankings.route_choice(
            db, ['claude-desktop', 'claude-code'], automatic=True),
            'claude-desktop')


class SyntheseV3Tests(DatabaseTestCase):
    """Synthèse v3 : choix arbitrés des deux propositions.
    - cooldown 1800 s (proposition Meta AI, refus transitoire) ;
    - seuils interactif 2000/1000 ms (répartition Meta AI) ;
    - vetos consommés dans route_choice pour une classe explicite (défense
      AutoCoder, étendue) ; ironclaw exclu en auto pour tout chemin ;
    - pass-through task_class dans expert_router.substitute_for_target."""

    def test_refus_recent_cooldown_1800(self):
        db = self.memory_db()
        routing_events.declare(db, 'codex', 'included')
        routing_events.record_refusal(db, 'codex', 'quota_blocked')
        self.assertEqual(routing_events.vetos(db, 'codex'), ['refus-recent'])
        self.assertEqual(routing_events.REFUSAL_COOLDOWN_S, 1800)

    def test_vetos_filtrés_dans_route_choice_par_classe(self):
        db = self.memory_db()
        routing_events.declare(db, 'codex', 'included')
        seed_channel(db, 'codex', 'gpt-6', 'price_per_mtok', 2.0)
        # Sans refus : codex élu. Avec un refus récent : veto → None,
        # jamais re-substitué automatiquement.
        self.assertEqual(external_rankings.route_choice(
            db, ['codex'], automatic=True, task_class='rapide'), 'codex')
        routing_events.record_refusal(db, 'codex', 'quota_blocked')
        self.assertIsNone(external_rankings.route_choice(
            db, ['codex'], automatic=True, task_class='rapide'))
        # Chemin historique (task_class=None) inchangé : pas de vetos.
        self.assertEqual(external_rankings.route_choice(
            db, ['codex'], automatic=True), 'codex')

    def test_rapide_priorise_local_free_sans_prix(self):
        # Synthèse Meta AI : foundation-models n'a aucune cote externe — la
        # priorité rapide doit l'élire sans prix corroboré, puis retomber
        # sur le moins cher si le local est vetôé.
        db = self.memory_db()
        routing_events.declare(db, 'fm', 'free')
        routing_events.declare(db, 'codex', 'included')
        seed_channel(db, 'codex', 'gpt-6', 'price_per_mtok', 2.0)
        self.assertEqual(external_rankings.route_choice(
            db, ['codex', 'fm'], automatic=True, task_class='rapide'), 'fm')
        routing_events.record_refusal(db, 'fm', 'engine_unavailable')
        self.assertEqual(external_rankings.route_choice(
            db, ['codex', 'fm'], automatic=True, task_class='rapide'), 'codex')

    def test_substitute_for_target_passe_task_class(self):
        import expert_router
        db = self.memory_db()
        routing_events.declare(db, 'codex', 'included')
        seed_channel(db, 'codex', 'gpt-6', 'price_per_mtok', 2.0)
        bridge = types.SimpleNamespace(
            db=db, program='codex', claude_program=None, desktop_tasks=None,
            chatgpt_configured=False, chatgpt_tasks=None, metaai_values=None,
            metaai_tasks=None, experts={})
        # Sans classe : codex élu (moins cher). Classe interactive : délai non
        # mesuré → None (le pass-through est effectif).
        self.assertEqual(expert_router.substitute_for_target(
            bridge, 'claude-desktop', task_class=None), 'codex')
        self.assertIsNone(expert_router.substitute_for_target(
            bridge, 'claude-desktop', task_class='interactif'))


class RoutesGratuitesTests(DatabaseTestCase):
    """Déclarations opérateur (25/11/2026) : chatgpt reste ouvert et gratuit
    même quand la jauge codex est épuisée (limites propres au free tier à
    affiner plus tard) ; asi1/asi1-mini (route CUDOS) toujours gratuites."""

    def test_canal_gratuit_admissible_sans_veto(self):
        db = self.memory_db()
        routing_events.seed_local(db)
        for canal in ('chatgpt', 'asi1', 'asi1-mini', 'foundation-models'):
            allowed, billing = routing_events.admissible(db, canal, True)
            self.assertTrue(allowed, canal)
            self.assertEqual(billing, 'free', canal)
            self.assertEqual(routing_events.vetos(db, canal), [])

    def test_rapide_auto_bascule_sur_chatgpt_si_jauge_epuisee(self):
        # Jauge codex épuisée : included sans observation récente → veto
        # quota-perime → la classe rapide retombe sur chatgpt (gratuit, sans
        # prix corroboré requis) ; foundation-models garde la priorité tant
        # qu'il précède chatgpt dans l'ordre des canaux fourni (ordre du
        # manifeste). Chemin task_class=None : depuis #310, chatgpt (free) y est
        # servi sans prix corroboré.
        db = self.memory_db()
        routing_events.seed_local(db)
        routing_events.declare(db, 'codex', 'included')
        db.execute(
            "UPDATE route_admissibility SET updated_at=? WHERE channel='codex'",
            (time.time() - routing_events.DEFAULT_VETO_TTL_S - 60,))
        self.assertEqual(external_rankings.route_choice(
            db, ['codex', 'foundation-models', 'chatgpt'],
            automatic=True, task_class='rapide'), 'foundation-models')
        self.assertEqual(external_rankings.route_choice(
            db, ['codex', 'chatgpt'], automatic=True, task_class='rapide'),
            'chatgpt')
        self.assertEqual(external_rankings.route_choice(
            db, ['chatgpt'], automatic=True), 'chatgpt')


if __name__ == '__main__':
    unittest.main()
