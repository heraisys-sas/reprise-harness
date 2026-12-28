"""#436 : classements externes réellement alimentés et exploités."""
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import external_rankings as er
import openrouter_adapter
import persona_routing
import rankings_commands
import routing_events
import scheduler


class Base(unittest.TestCase):
    def db(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        routing_events.setup(db)
        return db


class CanonicalMatchingTests(Base):
    def test_canonical_model_bridges_aa_and_openrouter_ids(self):
        self.assertEqual(er.canonical_model('openai_gpt-6.2-sol'), 'gpt-6-2-sol')
        self.assertEqual(er.canonical_model('gpt-6-2-sol'), 'gpt-6-2-sol')
        self.assertEqual(er.canonical_model('anthropic_claude-opus-5'), er.canonical_model('claude-opus-5'))
        self.assertNotEqual(er.canonical_model('openai_gpt-6.2-sol_batch'), er.canonical_model('gpt-6-2-sol'))

    def test_two_sources_on_the_same_model_now_corroborate(self):
        db = self.db()
        er.ingest(db, 'artificial-analysis', [{'model': 'gpt-6-2-sol', 'metric': 'price_per_mtok', 'value': 4.0}])
        er.ingest(db, 'openrouter', [{'model': 'openai_gpt-6.2-sol', 'metric': 'price_per_mtok', 'value': 4.2}])
        metrics = er.route_metrics(db, 'codex')
        self.assertEqual(metrics['price_per_mtok'], 4.0)
        self.assertFalse(metrics['conflict'])

    def test_divergence_across_id_forms_is_now_detected(self):
        db = self.db()
        er.ingest(db, 'artificial-analysis', [{'model': 'gpt-6-2-sol', 'metric': 'price_per_mtok', 'value': 1.0}])
        er.ingest(db, 'openrouter', [{'model': 'openai_gpt-6.2-sol', 'metric': 'price_per_mtok', 'value': 9.0}])
        metrics = er.route_metrics(db, 'codex')
        self.assertTrue(metrics['conflict'])
        self.assertIsNone(metrics['price_per_mtok'])

    def test_openrouter_price_is_blended_like_artificial_analysis(self):
        records = openrouter_adapter.transform({'data': [
            {'id': 'openai/gpt-6.2-sol', 'pricing': {'prompt': '0.000002', 'completion': '0.00001'}}]})
        self.assertAlmostEqual(records[0]['value'], (3 * 2 + 10) / 4)

    def test_prompt_only_price_is_kept_when_completion_is_absent(self):
        records = openrouter_adapter.transform({'data': [{'id': 'x/y', 'pricing': {'prompt': '0.000002'}}]})
        self.assertAlmostEqual(records[0]['value'], 2.0)


class RouteModelTests(Base):
    def test_route_model_gets_its_own_measures(self):
        db = self.db()
        er.ingest(db, 'openrouter', [{'model': 'z-ai_glm-5.4', 'metric': 'quality_index', 'value': 61.0}])
        self.assertEqual(er.route_metrics(db, 'autoclaw', 'GLM-5.4')['quality_index'], 61.0)
        self.assertIsNone(er.route_metrics(db, 'autoclaw', 'GLM-5.3')['quality_index'])
        self.assertIsNone(er.route_metrics(db, 'autoclaw')['quality_index'])

    def test_route_specific_mapping(self):
        db = self.db()
        er.ingest(db, 'openrouter', [{'model': 'z-ai_glm-5.4', 'metric': 'price_per_mtok', 'value': 2.0}])
        er.map_set(db, er.route_key('autoclaw', 'GLM-5.3'), 'z-ai_glm-5.4')
        self.assertEqual(er.route_metrics(db, 'autoclaw', 'GLM-5.3')['price_per_mtok'], 2.0)

    def test_persona_rows_use_the_route_model(self):
        db = self.db()
        er.ingest(db, 'openrouter', [{'model': 'z-ai_glm-5.4', 'metric': 'quality_index', 'value': 61.0}])
        result = persona_routing.persona_routes(db, {'routes': [
            {'harness': 'autoclaw', 'provider': 'p', 'model': 'GLM-5.4'}]})
        self.assertEqual(result['routes'][0]['metrics']['quality_index'], 61.0)

    def test_route_choice_accepts_channel_model_pairs(self):
        db = self.db()
        routing_events.declare(db, 'autoclaw', 'included')
        er.ingest(db, 'openrouter', [{'model': 'z-ai_glm-5.4', 'metric': 'price_per_mtok', 'value': 2.0},
                                     {'model': 'z-ai_glm-5.4', 'metric': 'quality_index', 'value': 80.0}])
        self.assertEqual(er.route_choice(db, [('autoclaw', 'GLM-5.4')], automatic=True, task_class='exigeant'),
                         'autoclaw')
        self.assertIsNone(er.quality_warning(db, er.route_metrics(db, 'autoclaw', 'GLM-5.4')))
        self.assertIsNotNone(er.quality_warning(db, er.route_metrics(db, 'autoclaw', 'GLM-5.3')))


class MapEditingTests(Base):
    def test_map_set_refuses_a_model_never_reported(self):
        with self.assertRaises(ValueError):
            er.map_set(self.db(), 'codex', 'gpt-invente')

    def test_map_set_and_unset_round_trip(self):
        db = self.db()
        er.ingest(db, 'openrouter', [{'model': 'openai_gpt-6.3-astra', 'metric': 'price_per_mtok', 'value': 16.0}])
        er.map_set(db, 'codex', 'openai_gpt-6.3-astra')
        self.assertIn({'target': 'codex', 'external_model': 'openai_gpt-6.3-astra', 'measured': True}, er.map_rows(db))
        er.map_unset(db, 'codex', 'openai_gpt-6.3-astra')
        with self.assertRaises(ValueError):
            er.map_unset(db, 'codex', 'openai_gpt-6.3-astra')

    def test_search_groups_sources_under_one_key(self):
        db = self.db()
        er.ingest(db, 'artificial-analysis', [{'model': 'gpt-6-2-sol', 'metric': 'quality_index', 'value': 70.0}])
        er.ingest(db, 'openrouter', [{'model': 'openai_gpt-6.2-sol', 'metric': 'quality_index', 'value': 71.0}])
        rows = er.search_models(db, 'gpt-6.2')
        self.assertEqual([r['key'] for r in rows], ['gpt-6-2-sol'])
        self.assertEqual(set(rows[0]['metrics']['quality_index']), {'artificial-analysis', 'openrouter'})

    def test_status_reports_counts_errors_and_due_date(self):
        db = self.db()
        report = er.status(db)
        self.assertGreater(report['model_map'], 0)  # graines posées par setup
        self.assertEqual(report['sources']['openrouter']['records'], 0)
        self.assertTrue(report['sources']['openrouter']['stale'])


class TickTargetTests(Base):
    def test_tick_writes_the_cache_into_the_rankings_database(self):
        with tempfile.TemporaryDirectory() as folder:
            tasks = sqlite3.connect(Path(folder) / 'tasks.sqlite')
            self.addCleanup(tasks.close)
            scheduler.setup(tasks)
            records = [{'model': 'openai_gpt-6.2-sol', 'metric': 'price_per_mtok', 'value': 4.0}]
            with mock.patch('openrouter_adapter.fetch', return_value=[]), \
                 mock.patch('openrouter_adapter.transform', return_value=records), \
                 mock.patch('artificial_analysis_adapter.fetch', side_effect=ValueError('clé absente')):
                report = scheduler.refresh_external(tasks, rankings=Path(folder) / 'expert.sqlite')
            self.assertEqual(report['openrouter']['status'], 'ok')
            self.assertEqual(report['artificial-analysis']['reason'], 'ValueError')
            expert = sqlite3.connect(Path(folder) / 'expert.sqlite')
            self.addCleanup(expert.close)
            self.assertEqual(expert.execute('SELECT COUNT(*) FROM external_rankings').fetchone()[0], 1)
            self.assertEqual(er.route_metrics(expert, 'codex')['price_per_mtok'], 4.0)
            self.assertIsNone(tasks.execute("SELECT name FROM sqlite_master WHERE name='external_rankings'").fetchone())
            self.assertEqual(scheduler.get(tasks, 'external_rankings_last')['openrouter']['status'], 'ok')

    def test_tick_points_at_expert_sqlite(self):
        self.assertIn("scheduler.refresh_external(db, rankings=STATE / 'expert.sqlite')",
                      (ROOT / 'reprise').read_text(encoding='utf-8'))


class CommandTests(unittest.TestCase):
    def test_cli_status_and_refused_map_set(self):
        with tempfile.TemporaryDirectory() as folder:
            env_patch = mock.patch('rankings_commands.state_directory', return_value=Path(folder))
            with env_patch, mock.patch('sys.stdout') as out:
                self.assertEqual(rankings_commands.main(ROOT, ['rankings-status']), 0)
                payload = json.loads(''.join(call.args[0] for call in out.write.call_args_list))
                self.assertEqual(payload['status'], 'ok')
            with env_patch, mock.patch('sys.stdout') as out:
                self.assertEqual(rankings_commands.main(ROOT, ['rankings-map-set', '--target', 'codex',
                                                              '--model', 'jamais-vu']), 1)
                payload = json.loads(''.join(call.args[0] for call in out.write.call_args_list))
                self.assertEqual(payload['status'], 'refused')


if __name__ == '__main__':
    unittest.main()
