"""#417 : caractéristiques des routes d'un persona et routage automatique."""
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import external_rankings
import persona_routing as pr
import routing_events


def route(harness, provider=None, model=None):
    return {'harness': harness, 'provider': provider, 'model': model}


class PersonaRoutingTests(unittest.TestCase):
    def db(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        routing_events.setup(db)
        return db

    def test_channel_maps_asi1_and_harness(self):
        self.assertEqual(pr.channel(route('dsh', 'asi-cloud', 'asi1')), 'asi1')
        self.assertEqual(pr.channel(route('dsh', 'other', 'x')), 'dsh')
        self.assertEqual(pr.channel(route('codex')), 'codex')

    def test_missing_metric_is_unmeasured_never_zero(self):
        result = pr.persona_routes(self.db(), {'routes': [route('codex')]})
        self.assertEqual(set(result['routes'][0]['metrics'].values()), {pr.UNMEASURED})
        self.assertFalse(result['routes'][0]['conflict'])

    def test_no_database_declares_nothing_measured(self):
        result = pr.persona_routes(None, {'routes': [route('codex')], 'task_class': 'exigeant'})
        self.assertFalse(result['measured'])
        self.assertEqual(result['automatic']['note'], 'non évalué : mesures indisponibles')

    def test_conflict_is_propagated(self):
        db = self.db()
        external_rankings.populate_model_map(db)
        external_rankings.ingest(db, 'openrouter', [{'model': 'gpt-6-1-sol', 'metric': 'price_per_mtok', 'value': 1.0}])
        external_rankings.ingest(db, 'artificial-analysis', [{'model': 'gpt-6-1-sol', 'metric': 'price_per_mtok', 'value': 9.0}])
        metrics = external_rankings.route_metrics(db, 'codex')
        result = pr.persona_routes(db, {'routes': [route('codex')]})
        self.assertEqual(result['routes'][0]['conflict'], bool(metrics['conflict']))

    def test_automatic_choice_never_elects_paid_route(self):
        db = self.db()
        external_rankings.populate_model_map(db)
        for source in ('openrouter', 'artificial-analysis'):
            external_rankings.ingest(db, source, [{'model': 'claude-opus-5', 'metric': 'price_per_mtok', 'value': 0.1},
                                                  {'model': 'claude-opus-5', 'metric': 'quality_index', 'value': 95}])
        routing_events.declare(db, 'claude-code', 'paid')
        routing_events.declare(db, 'asi1', 'free')
        result = pr.persona_routes(db, {'routes': [route('claude-code'), route('dsh', 'asi-cloud', 'asi1')],
                                        'task_class': 'exigeant'})
        self.assertEqual(result['automatic']['choice'], 'asi1')
        self.assertEqual(result['automatic']['warning'], 'qualité non mesurée pour cette route')
        self.assertTrue(result['automatic']['evaluated'])


class BillingTests(PersonaRoutingTests):
    def test_rows_carry_billing_and_vetos(self):
        db = self.db()
        routing_events.declare(db, 'codex', 'included')
        result = pr.persona_routes(db, {'routes': [route('codex'), route('chatgpt'),
                                                   route('autoclaw', 'account:zai-individual-coding-plan', 'GLM-5.3')]})
        billing = [row['billing'] for row in result['routes']]
        self.assertEqual(billing[0], 'included')
        self.assertEqual(billing[1], 'unknown')
        self.assertIn(billing[2], ('free', 'included', 'paid', 'unknown'))
        self.assertIn('unknown', result['routes'][1]['vetos'])

    def test_without_database_billing_is_unknown_except_declared_routes(self):
        result = pr.persona_routes(None, {'routes': [route('codex')]})
        self.assertEqual(result['routes'][0]['billing'], 'unknown')
        self.assertEqual(result['routes'][0]['vetos'], [])


if __name__ == '__main__':
    unittest.main()
