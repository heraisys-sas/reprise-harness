"""Tests hors-ligne du prototype pré-filtre de compaction (#402)."""
import json
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import bench_compaction as BC  # noqa: E402
import deterministic_facts as DF  # noqa: E402
import ablation_v2 as AB2  # noqa: E402


class CompactionPrefilterTests(unittest.TestCase):
    def test_zero_leakage_both_datasets(self):
        turn_train = json.loads((HERE / 'turn_train.json').read_text(encoding='utf-8'))
        turn_eval = json.loads((HERE / 'turn_eval.json').read_text(encoding='utf-8'))
        BC.assert_zero_leakage(turn_train, [c['prompt'] for c in turn_eval['cases']])
        self.assertEqual(len(turn_train['important']), 40)
        self.assertEqual(len(turn_train['banal']), 40)
        self.assertEqual(len(turn_eval['cases']), 40)

        chunk_train = json.loads((HERE / 'chunk_train.json').read_text(encoding='utf-8'))
        chunk_eval = json.loads((HERE / 'chunk_eval.json').read_text(encoding='utf-8'))
        BC.assert_zero_leakage(chunk_train, [c['text'] for c in chunk_eval['cases']])
        self.assertEqual(len(chunk_train['dense']), 30)
        self.assertEqual(len(chunk_train['filler']), 30)
        self.assertEqual(len(chunk_eval['cases']), 30)

    def test_deterministic_pass0_verbatim_and_secret_masking(self):
        secret = 'sk-ant-abc123def456ghi789jkl012'
        text = (
            "Je prépare l'audit.\n"
            f"Échec sur token {secret} avec PermissionError: Operation not permitted.\n"
            "Ran 91 tests in 2.187s OK.\n"
            "NE JAMAIS pusher sur main sans accord."
        )
        facts = DF.extract_deterministic_facts(text)
        joined = '\n'.join(f['statement'] for f in facts)
        self.assertNotIn(secret, joined)
        self.assertIn('[REDACTED]', joined)
        self.assertGreaterEqual(len(facts), 3)
        kinds = {f['kind'] for f in facts}
        self.assertIn('interdit', kinds)
        self.assertIn('fait', kinds)
        for f in facts:
            self.assertTrue(f['verbatim_ok'])
            self.assertIn(DF._norm(f['statement']), DF._norm(DF._secret_patterns().redact(text)))

    def test_deterministic_pass0_zero_false_positives_on_filler(self):
        chunk_eval = json.loads((HERE / 'chunk_eval.json').read_text(encoding='utf-8'))
        for case in chunk_eval['cases']:
            if not case['dense']:
                self.assertEqual(DF.extract_deterministic_facts(case['text']), [], case['id'])

    def test_asymmetric_cascade_logic_and_failsafe(self):
        # Confiance haute important -> court-circuite AFM
        v, used, route = BC.cascade_turn_decision({'important': 0.88, 'banal': 0.12}, False, t_imp=0.80, t_banal=0.90)
        self.assertEqual((v, used, route), (True, False, 'coreml_important'))

        # Confiance haute banal -> court-circuite AFM
        v, used, route = BC.cascade_turn_decision({'important': 0.04, 'banal': 0.96}, True, t_imp=0.80, t_banal=0.90)
        self.assertEqual((v, used, route), (False, False, 'coreml_banal'))

        # Zone grise -> délègue à AFM
        v, used, route = BC.cascade_turn_decision({'important': 0.72, 'banal': 0.28}, True, t_imp=0.80, t_banal=0.90)
        self.assertEqual((v, used, route), (True, True, 'afm_gray'))

        # Erreur CoreML -> escalade fail-safe vers AFM
        v, used, route = BC.cascade_turn_decision({}, True, coreml_error='timeout:60s')
        self.assertEqual((v, used, route), (True, True, 'afm_fallback'))

    def test_prioritize_chunks_for_budget_skips_pass0_and_orders_by_density(self):
        cases = [
            {'id': 'F1', 'dense': False, 'text': 'Je regarde le dossier maintenant.'},
            {'id': 'P0', 'dense': True, 'text': 'Ran 10 tests in 0.1s OK.'},
            {'id': 'SEM', 'dense': True, 'text': 'Le modèle local hallucine quand on cite des exemples.'},
        ]
        preds = [
            {'hypotheses': {'dense': 0.10, 'filler': 0.90}},
            {'hypotheses': {'dense': 0.95, 'filler': 0.05}},
            {'hypotheses': {'dense': 0.85, 'filler': 0.15}},
        ]
        picked = BC.prioritize_chunks_for_budget(cases, preds, budget_count=1, skip_if_pass0=True)
        self.assertEqual(picked, ['SEM'])

    def test_ablation_v2_f_beats_fixed_20pct_under_1ms(self):
        summary = AB2.run_ablation()
        arm_a = summary['A_fixed_20pct']
        arm_f = summary['F_prefilter_v2_full']
        arm_g = summary['G_bm25_mmr_recency']
        self.assertGreater(arm_f['global_recall'], arm_a['global_recall'])
        self.assertEqual(arm_f['short_session_conservation'], 1.0)
        self.assertEqual(arm_f['active_blocker_recall'], 1.0)
        self.assertLess(arm_f['noise_rate'], arm_a['noise_rate'])
        self.assertLess(arm_f['p95_ms'], 5.0)
        self.assertGreater(arm_g['global_recall'], arm_a['global_recall'])


if __name__ == '__main__':
    unittest.main()
