"""Tests unitaires du pré-filtre de compaction v2 (#406). Fixtures SYNTHÉTIQUES uniquement."""
import json
from pathlib import Path
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
import handoff_assistant_facts as af  # noqa: E402
import handoff_prefilter as pf  # noqa: E402
import secret_patterns as sp  # noqa: E402


def ev(seq, role, text):
    return {'seq': seq, 'role': role, 'text': text}


class HandoffPrefilterIdentifiersAndReuseTest(unittest.TestCase):
    def test_identifier_normalization_and_zero_secret_leakage(self):
        secret = 'ghp_' + 'A' * 36
        sha_full = '878d6cda836d3dbfbaa093d4566d04dc9206a3ac'
        text = (
            'Voir #406 sur `Reprise/Handoff_Prefilter.py`, commit %s (PR #405.), '
            'avec request_key="req-Demo-99" et jeton %s, puis `handoffPrefilter` '
            'ou nombre ordinaire 1234567.' % (sha_full, secret)
        )
        ids = pf.extract_normalized_identifiers(text)
        keys = {k for _, k, _ in ids}
        self.assertIn('issue:#406', keys)
        self.assertIn('issue:#405', keys)
        self.assertIn('sha:878d6cd', keys)
        self.assertIn('path:reprise/handoff_prefilter.py', keys)
        self.assertIn('req:request_key=req-demo-99', keys)
        self.assertIn('symbol:handoffPrefilter', keys)
        self.assertIn('issue:#406', keys)
        # Nombre décimal pur 1234567 ignoré comme faux SHA ; secret jamais indexé.
        self.assertNotIn('sha:1234567', keys)
        self.assertNotIn(secret, json.dumps(ids))

    def test_strict_provenance_and_positive_only_reuse_labels(self):
        sha_intro = '9f3c2a1b4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a'
        events = [
            ev(1, 'operator', 'Regarde #405 dans reprise/handoff_assistant_facts.py.'),
            ev(2, 'assistant', 'Correction appliquée sur #405, commit 9f3c2a1b4d5e6f7, fonction parse_batch_ok.'),
            ev(3, 'assistant', 'Une autre phrase avec `deadbeef` jamais reprise ensuite.'),
            ev(4, 'operator', 'Tu confirmes 9f3c2a1 et #405 dans reprise/handoff_assistant_facts.py ?'),
        ]
        cands = [
            {'id': 'c2', 'seq': 2, 'text': events[1]['text']},
            {'id': 'c3', 'seq': 3, 'text': events[2]['text']},
        ]
        reuse_map, reuse_events = pf.detect_operator_reuse(events, candidates=cands)
        # Seul le SHA 9f3c2a1 (introduit par assistant à seq=2) compte comme reprise ;
        # #405 et reprise/handoff_assistant_facts.py venaient déjà de l'opérateur à seq=1 !
        self.assertEqual(reuse_map['c2']['label'], 'positive_weak')
        self.assertEqual(reuse_map['c2']['identifiers'], ['sha:9f3c2a1'])
        self.assertGreater(reuse_map['c2']['score'], 0.0)
        self.assertEqual(len(reuse_events), 1)
        self.assertEqual(reuse_events[0]['identifier'], 'sha:9f3c2a1')
        # Jamais d'étiquette négative 'drop' pour un identifiant non réutilisé.
        self.assertEqual(reuse_map['c3']['label'], 'unknown')
        self.assertEqual(reuse_map['c3']['score'], 0.0)

        # Cas symétrique : si l'assistant ne fait qu'écho à l'opérateur, aucune reprise n'est créditée.
        echo_events = [
            ev(1, 'operator', 'Analyse #406.'),
            ev(2, 'assistant', 'Voici #406.'),
            ev(3, 'operator', 'Merci pour #406.'),
        ]
        echo_cands = [{'id': 'e2', 'seq': 2, 'text': 'Voici #406.'}]
        echo_map, echo_ev = pf.detect_operator_reuse(echo_events, candidates=echo_cands)
        self.assertEqual(echo_map['e2']['label'], 'unknown')
        self.assertEqual(echo_ev, [])


class HandoffPrefilterSelectionTest(unittest.TestCase):
    def test_expired_blocker_downgraded_while_active_blocker_is_mandatory(self):
        cands = [
            {'id': 'old_err', 'seq': 1, 'text': 'FAILED sur reprise/foo_bar.py : code 1.'},
            {'id': 'fix_err', 'seq': 2, 'text': 'Corrigé sur reprise/foo_bar.py : Ran 12 tests OK.'},
            {'id': 'live_err', 'seq': 3, 'text': 'Blocage actif quota_blocked sur reprise/baz_qux.py HTTP 429.'},
            {'id': 'fill_1', 'seq': 4, 'text': 'Je continue la lecture du fichier sans nouveauté particulière.'},
        ]
        rep = pf.select_candidates(cands, budget_tokens=45)
        kept_ids = {r['id'] for r in rep['retained']}
        all_rows = {r['id']: r for r in rep['retained'] + rep['dropped']}
        self.assertTrue(all_rows['live_err']['mandatory'])
        self.assertFalse(all_rows['old_err']['mandatory'])
        self.assertIn('live_err', kept_ids)
        self.assertGreater(all_rows['live_err']['structural_score'], all_rows['old_err']['structural_score'])

    def test_mandatory_allowlist_capped_at_35_percent_of_budget(self):
        # 5 interdictions obligatoires longues (~30 tokens chacune) vs budget 100 -> plafond 35 tokens = 1 max garantie.
        cands = [
            {'id': 'm%d' % i, 'seq': i, 'role': 'operator', 'estimated_tokens': 30,
             'text': 'NE JAMAIS toucher au fichier critique_%d sans validation opérateur.' % i}
            for i in range(1, 6)
        ] + [
            {'id': 'fact_dense', 'seq': 10, 'estimated_tokens': 25,
             'text': 'Ran 55 tests in 0.2s OK sur reprise/handoff_assistant_facts.py commit 123abcd.'}
        ]
        rep = pf.select_candidates(cands, budget_tokens=100, mandatory_budget_share=0.35)
        # La phase allowlist ne consomme pas > 35 tokens ; la densité sélectionne ensuite dans le budget restant.
        mandatory_allow = [r for r in rep['retained'] if r['reason'] == 'mandatory_allowlist']
        self.assertLessEqual(sum(r['estimated_tokens'] for r in mandatory_allow), 35)
        self.assertLessEqual(rep['used_tokens'], 100)
        self.assertIn('fact_dense', {r['id'] for r in rep['retained']})

    def test_small_session_fits_budget_without_fixed_20_percent_cut(self):
        cands = [
            {'id': 's1', 'seq': 1, 'text': 'Verdict Ran 10 tests OK sur reprise/a_b.py.'},
            {'id': 's2', 'seq': 2, 'text': 'Commit abcdef1 prêt pour #406.'},
            {'id': 's3', 'seq': 3, 'text': 'Question ouverte : faut-il activer BM25 ?'},
            {'id': 's4', 'seq': 4, 'text': 'Décision opérateur : valider le prototype.'},
        ]
        rep = pf.select_candidates(cands, budget_tokens=5000)
        self.assertEqual(rep['retained_count'], 4)
        self.assertEqual(rep['dropped_count'], 0)
        self.assertEqual([r['id'] for r in rep['retained']], ['s1', 's2', 's3', 's4'])

    def test_redundancy_cap_preserves_useful_corroboration(self):
        # Deux phrases très proches lexicalement mais à forte utilité gardent leur corroboration quand le budget le permet,
        # alors qu'un doublon de faible utilité perd en densité face à un sujet distinct.
        cands = [
            {'id': 'v1', 'seq': 1, 'text': 'Verdict critique Ran 59 tests OK sur module_alpha_beta et commit deadbee.'},
            {'id': 'v2', 'seq': 2, 'text': 'Confirmation Ran 59 tests OK sur module_alpha_beta et commit deadbee.'},
            {'id': 'distinct', 'seq': 3, 'text': 'Blocage résolu sur module_gamma_delta : PermissionError corrigée sur /tmp/x.py.'},
        ]
        p_map = {'v1': 0.9, 'v2': 0.85, 'distinct': 0.85}
        rep = pf.select_candidates(cands, budget_tokens=70, p_text_map=p_map, redundancy_cap=0.35)
        all_rows = {r['id']: r for r in rep['retained'] + rep['dropped']}
        self.assertLessEqual(all_rows['v2']['redundancy_penalty'], 0.35)
        # Avec budget serré pour ~2 items (~24 tokens chacun => 48), distinct passe devant le quasi-doublon v2.
        rep_tight = pf.select_candidates(cands, budget_tokens=52, p_text_map=p_map, redundancy_cap=0.35)
        kept = [r['id'] for r in rep_tight['retained']]
        self.assertIn('distinct', kept)
        # Restitution strictement chronologique.
        seqs = [r['seq'] for r in rep['retained']]
        self.assertEqual(seqs, sorted(seqs))

    def test_determinism_and_chronological_order(self):
        cands = [
            {'id': 'c5', 'seq': 5, 'text': 'Premier en list mais seq=5 sur a/b.py.'},
            {'id': 'c1', 'seq': 1, 'text': 'Décision : garder API pure.'},
            {'id': 'c3', 'seq': 3, 'text': 'Ran 20 tests OK sur c/d.py.'},
            {'id': 'c2', 'seq': 2, 'text': 'Question : quel seuil pour maxEnt ?'},
        ]
        r1 = pf.select_candidates(cands, budget_tokens=80)
        r2 = pf.select_candidates(list(reversed(cands)), budget_tokens=80)
        self.assertEqual([r['id'] for r in r1['retained']], [r['id'] for r in r2['retained']])
        seqs = [r['seq'] for r in r1['retained']]
        self.assertEqual(seqs, sorted(seqs))

    def test_operator_event_resolves_open_question_and_blocker(self):
        cands = [
            {'id': 'q_old', 'seq': 1, 'text': 'Question : faut-il activer module_alpha_ctl ?'},
            {'id': 'blk_old', 'seq': 2, 'text': 'FAILED HTTP 503 sur reprise/alpha_ctl.py.'},
            {'id': 'q_live', 'seq': 3, 'text': 'Question : quel budget sur module_beta_ctl ?'},
        ]
        # Aucune résolution dans cands, mais events contient la réponse et la résolution opérateur.
        events_unresolved = [ev(1, 'assistant', cands[0]['text']), ev(2, 'assistant', cands[1]['text']), ev(3, 'assistant', cands[2]['text'])]
        events_resolved = events_unresolved + [
            ev(4, 'operator', 'Oui retenu pour module_alpha_ctl, et reprise/alpha_ctl.py est résolu OK.'),
        ]
        rep_un = pf.select_candidates(cands, budget_tokens=500, events=events_unresolved)
        rep_res = pf.select_candidates(cands, budget_tokens=500, events=events_resolved)
        rows_un = {r['id']: r for r in rep_un['retained']}
        rows_res = {r['id']: r for r in rep_res['retained']}

        self.assertTrue(rows_un['blk_old']['mandatory'])
        self.assertFalse(rows_res['blk_old']['mandatory'])
        self.assertLess(rows_res['blk_old']['structural_score'], rows_un['blk_old']['structural_score'])
        self.assertLess(rows_res['q_old']['structural_score'], rows_un['q_old']['structural_score'])
        # q_live n'est ni mentionnée ni répondue à seq=4.
        self.assertEqual(rows_res['q_live']['structural_score'], rows_un['q_live']['structural_score'])

    def test_permutation_invariance_on_tied_candidates(self):
        # Même à seq égal et avec entrée permutée ([a, b] vs [b, a]), la sélection est strictement identique.
        a = {'id': 'alpha', 'seq': 5, 'estimated_tokens': 20, 'text': 'Verdict 10/10 OK sur mod_x.py.'}
        b = {'id': 'beta', 'seq': 5, 'estimated_tokens': 20, 'text': 'Verdict 10/10 OK sur mod_x.py.'}
        r1 = pf.select_candidates([a, b], budget_tokens=20)
        r2 = pf.select_candidates([b, a], budget_tokens=20)
        self.assertEqual(len(r1['retained']), 1)
        self.assertEqual([r['id'] for r in r1['retained']], [r['id'] for r in r2['retained']])

        bm1 = pf.rank_bm25_mmr([a, b], budget_tokens=20, query_terms=['verdict'])
        bm2 = pf.rank_bm25_mmr([b, a], budget_tokens=20, query_terms=['verdict'])
        self.assertEqual(len(bm1['retained']), 1)
        self.assertEqual([r['id'] for r in bm1['retained']], [r['id'] for r in bm2['retained']])

    def test_bm25_mmr_baseline_respects_budget_diversity_and_order(self):
        cands = [
            {'id': 'b1', 'seq': 1, 'text': 'Erreur HTTP 429 quota_blocked sur reprise/expert_mcp.py.'},
            {'id': 'b2', 'seq': 2, 'text': 'Erreur HTTP 429 quota_blocked sur reprise/expert_mcp.py encore observée.'},
            {'id': 'b3', 'seq': 3, 'text': 'Tests unitaires 91/91 OK sur tools/tests/test_project_policy.py.'},
            {'id': 'b4', 'seq': 4, 'text': 'Analyse du délai timeout sur reprise/expert_mcp.py et reprise/handoff_prefilter.py.'},
        ]
        rep = pf.rank_bm25_mmr(cands, budget_tokens=48)
        self.assertEqual(rep['scorer_version'], 'bm25-mmr')
        self.assertLessEqual(rep['used_tokens'], 48)
        seqs = [r['seq'] for r in rep['retained']]
        self.assertEqual(seqs, sorted(seqs))
        self.assertGreaterEqual(rep['retained_count'], 2)

    def test_sub_millisecond_per_sentence_latency_100_phrases(self):
        cands = []
        for i in range(100):
            if i % 5 == 0:
                txt = 'Verdict Ran %d tests OK sur reprise/mod_%d.py commit dead%03x.' % (i + 1, i, i)
            elif i % 7 == 0:
                txt = 'Question ouverte #%d : faut-il ajuster le module_%d ?' % (i, i)
            else:
                txt = 'Observation intermédiaire numéro %d sur le traitement courant.' % i
            cands.append({'id': 'p%d' % i, 'seq': i + 1, 'text': txt})
        t0 = time.perf_counter()
        rep = pf.select_candidates(cands, budget_tokens=600)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        self.assertGreater(rep['retained_count'], 0)
        # Budget < 1 ms par phrase (< 100 ms ici, visant < 25 ms sur Python CPython).
        self.assertLess(dt_ms, 50.0, 'Latence excessive : %.2f ms pour 100 phrases' % dt_ms)

    def test_blocker_without_id_not_falsely_resolved_by_unrelated_later_turn(self):
        # Blocage sans identifiant (seq=1) vs succès sans lien (seq=3) : reste actif.
        unrelated = [
            {'id': 'blk', 'seq': 1, 'text': 'Blocage critique : service injoignable.'},
            {'id': 'mid', 'seq': 2, 'text': 'Je vérifie autre chose dans un fichier voisin.'},
            {'id': 'ok', 'seq': 3, 'text': 'Ran 10 tests OK ailleurs.'},
        ]
        rep_unrel = pf.select_candidates(unrelated, budget_tokens=500)
        by_id = {r['id']: r for r in rep_unrel['retained']}
        self.assertTrue(by_id['blk']['mandatory'])

        # Si le tour immédiatement adjacent (seq=2) résout explicitement : expire.
        adjacent = [
            {'id': 'blk', 'seq': 1, 'text': 'Blocage critique : service injoignable.'},
            {'id': 'fix', 'seq': 2, 'text': 'C est résolu OK.'},
        ]
        rep_adj = pf.select_candidates(adjacent, budget_tokens=500)
        by_id_adj = {r['id']: r for r in rep_adj['retained']}
        self.assertFalse(by_id_adj['blk']['mandatory'])

    def test_budget_zero_and_tier0_precedence_in_mandatory_cap(self):
        cands = [
            {'id': 'dec', 'seq': 10, 'estimated_tokens': 40, 'text': 'Décision opérateur: garder mode compact.'},
            {'id': 'blk', 'seq': 9, 'estimated_tokens': 40, 'text': 'Blocage actif unavailable sur démon local.'},
            {'id': 'no', 'seq': 1, 'estimated_tokens': 25, 'text': 'NE JAMAIS écrire dans SQLite.'},
        ]
        zero = pf.select_candidates(cands, budget_tokens=0)
        self.assertEqual(zero['retained'], [])
        self.assertEqual(zero['used_tokens'], 0)

        # Cap 35% de 80 = 28 tokens : seul un item rentre dans allowlist -> tier 0 ('no') gagne devant dec/blk.
        capped = pf.select_candidates(cands, budget_tokens=80, mandatory_budget_share=0.35)
        allow = [r['id'] for r in capped['retained'] if r['reason'] == 'mandatory_allowlist']
        self.assertEqual(allow, ['no'])

    def test_repeated_operator_mentions_do_not_inflate_reuse_score(self):
        events_once = [
            ev(1, 'assistant', 'Correction sur commit abcdef1.'),
            ev(2, 'operator', 'Tu valides abcdef1 ?'),
        ]
        events_thrice = events_once + [
            ev(3, 'operator', 'Je reparle de abcdef1.'),
            ev(4, 'operator', 'Toujours sur abcdef1.'),
        ]
        cands = [{'id': 'c1', 'seq': 1, 'text': 'Correction sur commit abcdef1.'}]
        m1, _ = pf.detect_operator_reuse(events_once, candidates=cands)
        m3, _ = pf.detect_operator_reuse(events_thrice, candidates=cands)
        self.assertEqual(m1['c1']['score'], m3['c1']['score'])
        self.assertEqual(m3['c1']['identifiers'], ['sha:abcdef1'])


class HandoffAssistantFactsPrefilterIntegrationTest(unittest.TestCase):
    def test_extract_optin_prefilter_hybrid_and_bm25_and_validation(self):
        secret = 'sk-ant-' + 'Q1w2E3r4' * 4
        events = [
            ev(1, 'operator', 'Vérifie la compaction sur #406.'),
            ev(2, 'assistant', 'Bonjour, je regarde cela.'),
            ev(3, 'assistant', 'Je poursuis ma lecture tranquille.'),
            ev(4, 'assistant', 'Ran 59 tests in 0.35s OK sur reprise/handoff_assistant_facts.py (%s).' % secret),
            ev(5, 'assistant', 'NE JAMAIS contourner le contrat checkpoint_completions.'),
        ]
        seen_order = []

        def fake(instructions, morceau, schema_path=None, model=None):
            seen_order.append(morceau)
            return json.dumps({'facts': [{'kind': 'fait', 'statement': sp.redact(morceau), 'source': 'assistant'}]})

        with mock.patch.object(af, 'CACHE_DIR', None):
            rep_hybrid = af.extract(events, model='system', respond=fake, parallel=1, prefilter='hybrid')
            seen_bm = []
            rep_bm = af.extract(
                events, model='system',
                respond=lambda *a, **k: (seen_bm.append(a[1]) or json.dumps({'facts': []})),
                parallel=1, prefilter='bm25_mmr',
            )
            rep_none = af.extract(events, model='system', respond=lambda *a, **k: json.dumps({'facts': []}), parallel=1)

        self.assertEqual(rep_hybrid['status'], 'ok')
        self.assertFalse(rep_hybrid['incomplete'])
        self.assertGreaterEqual(rep_hybrid['prefiltered_chunks'], 1)
        self.assertIn('pré-filtre', rep_hybrid['reason'])
        # NE JAMAIS (tier 0) passe en premier sous budget temps serré.
        self.assertTrue(seen_order[0].startswith('NE JAMAIS'))
        self.assertEqual(rep_bm['status'], 'ok')
        self.assertEqual(len(seen_bm), 4)
        self.assertEqual(rep_none['prefiltered_chunks'], 0)
        with self.assertRaises(ValueError):
            af.extract(events, model='system', respond=fake, prefilter='invalid_mode')


if __name__ == '__main__':
    unittest.main()
