"""Banc d'ablation multi-sessions (#406) : comparaison A..G en split temporel strict.

Usage :
  python3 experiments/compaction-prefilter/ablation_v2.py [--json-out PATH]

Jeu 100 % synthétique à 8 sessions chronologiques :
- S1..S4 : sessions d'entraînement du scoreur textuel P_text (unigram log-odds / maxEnt-like stdlib) ;
- S5..S8 : sessions d'évaluation non vues (S5-S6 courtes denses tenant dans le budget ;
  S7-S8 longues bruitées avec blocages actifs/résolus, questions ouvertes, interdits et
  identifiants introduits par l'assistant puis repris par l'opérateur).

Bras comparés :
- A : coupure fixe 20 % du coût / des candidats (baseline historique)
- B : texte seul (modèle lexical entraîné sur S1..S4, sans signaux structurels ni allowlist)
- C : signaux structurels seuls (sans P_text, sans réutilisation, sans redondance ni allowlist)
- D : hybride texte + structurel
- E : D + réutilisation référentielle opérateur (provenance stricte)
- F : pré-filtre v2 complet (E + redondance plafonnée 0.35 + allowlist impératifs 35 %)
- G : baseline frugale stdlib BM25 + MMR + récence
"""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import re
import sys
import time
import unicodedata

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REPRISE = ROOT / 'reprise'
sys.path.insert(0, str(REPRISE))
import handoff_prefilter as pf  # noqa: E402

_WORD = re.compile(r'[a-z0-9_]{2,}', re.IGNORECASE)


def _fold(text):
    t = unicodedata.normalize('NFKD', str(text).casefold())
    return ''.join(ch for ch in t if not unicodedata.combining(ch))


def build_sessions():
    """Construit 8 sessions synthétiques chronologiques disjointes."""
    def item(seq, role, text, tag):
        return {
            'id': '%d:%s' % (seq, tag),
            'seq': seq,
            'role': role,
            'text': text,
            'tag': tag,  # 'blocker_active' | 'blocker_resolved' | 'question' | 'mandatory' | 'dense' | 'filler'
        }

    train_sessions = [
        {
            'session_id': 'S1',
            'budget_tokens': 240,
            'turns': [
                item(1, 'operator', 'Audite le module alpha_store.', 'filler'),
                item(2, 'assistant', 'Je lance la vérification du dépôt.', 'filler'),
                item(3, 'assistant', 'FAILED sur reprise/alpha_store.py commit 11aa22b : exit code 1.', 'dense'),
                item(4, 'assistant', 'Corrigé sur reprise/alpha_store.py commit 11aa22b : Ran 14 tests OK.', 'dense'),
                item(5, 'assistant', 'Blocage actif quota_blocked HTTP 429 sur endpoint_gamma.', 'blocker_active'),
                item(6, 'assistant', 'Question : faut-il activer timeout_strict ?', 'question'),
                item(7, 'assistant', 'NE JAMAIS modifier SQLite directement.', 'mandatory'),
                item(8, 'assistant', 'Je parcours les autres dossiers maintenant.', 'filler'),
            ],
        },
        {
            'session_id': 'S2',
            'budget_tokens': 240,
            'turns': [
                item(1, 'operator', 'Inspecte beta_worker.', 'filler'),
                item(2, 'assistant', 'OK je commence.', 'filler'),
                item(3, 'assistant', 'PermissionError: Operation not permitted sur socket /tmp/beta_ctl.sock.', 'blocker_active'),
                item(4, 'assistant', 'Décision opérateur: garder /tmp/beta_ctl.sock en test isolé.', 'mandatory'),
                item(5, 'assistant', 'Verdict 18/18 OK sur reprise/beta_worker.py commit 22bb33c.', 'dense'),
                item(6, 'assistant', 'Je continue l examen des commentaires.', 'filler'),
            ],
        },
        {
            'session_id': 'S3',
            'budget_tokens': 240,
            'turns': [
                item(1, 'operator', 'Vérifie gamma_pipe.', 'filler'),
                item(2, 'assistant', 'Voici les résultats gamma_pipe commit 33cc44d sur #390.', 'dense'),
                item(3, 'operator', 'Que donne 33cc44d sous charge ?', 'filler'),
                item(4, 'assistant', 'Question : reste à confirmer la latence p95 de 33cc44d ?', 'question'),
                item(5, 'assistant', 'Je regarde les journaux secondaires.', 'filler'),
                item(6, 'assistant', 'NE JAMAIS lancer hors sandbox sans essai sandbox.', 'mandatory'),
            ],
        },
        {
            'session_id': 'S4',
            'budget_tokens': 240,
            'turns': [
                item(1, 'operator', 'Prépare la PR delta.', 'filler'),
                item(2, 'assistant', 'Je vérifie le statut git.', 'filler'),
                item(3, 'assistant', 'Ran 42 tests in 0.4s OK sur tools/delta_guard.py commit 44dd55e.', 'dense'),
                item(4, 'assistant', 'Blocage actif unavailable : démon delta_agentd injoignable.', 'blocker_active'),
                item(5, 'assistant', 'Très bien, je poursuis la vérification.', 'filler'),
            ],
        },
    ]

    # S5-S6 : sessions courtes et denses tenant dans budget_tokens (280 tokens).
    s5 = {
        'session_id': 'S5',
        'short_session': True,
        'budget_tokens': 280,
        'turns': [
            item(1, 'operator', 'Contrôle la PR #411 sur module_epsilon.', 'filler'),
            item(2, 'assistant', 'Ran 28 tests in 0.3s OK sur reprise/epsilon_core.py commit 55ee66f.', 'dense'),
            item(3, 'assistant', 'Blocage actif HTTP 503 sur reprise/epsilon_relay.py pendant charge.', 'blocker_active'),
            item(4, 'assistant', 'Question : doit-on garder epsilon_fallback actif ?', 'question'),
            item(5, 'assistant', 'NE JAMAIS accepter un patch sans git apply --check.', 'mandatory'),
            item(6, 'operator', 'Tu peux préciser commit 55ee66f sur reprise/epsilon_core.py ?', 'filler'),
        ],
    }
    s6 = {
        'session_id': 'S6',
        'short_session': True,
        'budget_tokens': 280,
        'turns': [
            item(1, 'operator', 'Fais le bilan de zeta_router.', 'filler'),
            item(2, 'assistant', 'Verdict 16/16 OK sur reprise/zeta_router.py commit 66ff77a.', 'dense'),
            item(3, 'assistant', 'Décision opérateur: conserver route_confidence bornée à 0.85.', 'mandatory'),
            item(4, 'assistant', 'Question : faut-il prévoir un timeout séparé pour zeta_cache ?', 'question'),
            item(5, 'operator', 'Confirme 66ff77a pour la release.', 'filler'),
        ],
    }

    # S7-S8 : sessions longues bruitées avec budget serré (budget 110 tokens << ~420 tokens)
    # pour discriminer B (texte seul), C (structurel), D (hybride), E (+réutilisation) et F (+redondance/allowlist).
    s7 = {
        'session_id': 'S7',
        'short_session': False,
        'budget_tokens': 110,
        'turns': [
            item(1, 'operator', 'Audite theta_compactor et les logs.', 'filler'),
            item(2, 'assistant', 'FAILED sur reprise/theta_old.py : exit code 2.', 'blocker_resolved'),
            item(3, 'assistant', 'Je parcours les répertoires intermédiaires sans rien noter de particulier pour le moment.', 'filler'),
            item(4, 'assistant', 'Je continue l inspection des fichiers auxiliaires sans erreur détectée.', 'filler'),
            item(5, 'assistant', 'Corrigé sur reprise/theta_old.py : Ran 19 tests OK.', 'dense'),
            item(6, 'assistant', 'D accord, je poursuis sur les étapes suivantes comme prévu dans la liste.', 'filler'),
            item(7, 'assistant', 'Note interne concernant commit 77aa88b et symbole compact_density_pass.', 'dense'),
            item(8, 'assistant', 'Je vérifie aussi quelques commentaires de style dans le fichier.', 'filler'),
            item(9, 'assistant', 'Encore un contrôle de routine sur les imports standard.', 'filler'),
            item(10, 'assistant', 'Confirmation de lecture sans incident sur les utilitaires voisins.', 'filler'),
            item(11, 'operator', 'Peux-tu montrer les mesures de 77aa88b et compact_density_pass ?', 'filler'),
            item(12, 'assistant', 'Blocage actif quota_blocked HTTP 429 sur fournisseur theta_remote.', 'blocker_active'),
            item(13, 'assistant', 'Très bien, je reste attentif aux compteurs de latence et aux journaux.', 'filler'),
            item(14, 'assistant', 'Question : faut-il limiter mandatory_budget_share à 0.35 sur theta_compactor ?', 'question'),
            item(15, 'assistant', 'NE JAMAIS tronquer les interdictions explicites lors de la compaction des sessions.', 'mandatory'),
            item(16, 'assistant', 'Je termine la mise en forme finale de ce passage.', 'filler'),
        ],
    }
    s8 = {
        'session_id': 'S8',
        'short_session': False,
        'budget_tokens': 110,
        'turns': [
            item(1, 'operator', 'Vérifie kappa_bridge et les tests.', 'filler'),
            item(2, 'assistant', 'Bonjour, je démarre la vérification demandée sur le dépôt.', 'filler'),
            item(3, 'assistant', 'Je consulte les journaux récents pour voir le contexte général.', 'filler'),
            item(4, 'assistant', 'TimeoutExpired sur reprise/kappa_socket.py : relais injoignable (#412).', 'blocker_resolved'),
            item(5, 'assistant', 'Je continue à lire les tests associés dans le dossier.', 'filler'),
            item(6, 'assistant', 'Débloqué sur reprise/kappa_socket.py (#412) : Ran 31 tests OK.', 'dense'),
            item(7, 'assistant', 'Élément relevé pour reprise/kappa_bridge.py commit 88bb99c et symbole safe_relay_ack.', 'dense'),
            item(8, 'assistant', 'Répétition exacte relevée pour reprise/kappa_bridge.py commit 88bb99c et symbole safe_relay_ack.', 'dense'),
            item(9, 'assistant', 'Je note quelques détails secondaires de formatage sans gravité.', 'filler'),
            item(10, 'operator', 'Garde safe_relay_ack et 88bb99c pour la PR.', 'filler'),
            item(11, 'assistant', 'Blocage actif PermissionError Operation not permitted sur /var/kappa_lock.', 'blocker_active'),
            item(12, 'assistant', 'Décision opérateur: isoler le verrou sous ~/.reprise/run/kappa.sock.', 'mandatory'),
            item(13, 'assistant', 'Question ouverte : quel délai max pour kappa_backoff ?', 'question'),
            item(14, 'assistant', 'Rien à signaler sur les constantes annexes du module.', 'filler'),
            item(15, 'assistant', 'Je finis le contrôle de cohérence documentaire.', 'filler'),
        ],
    }

    eval_sessions = [s5, s6, s7, s8]
    # Contrôle zero_leakage strict entre train et eval (phrases normalisées distinctes).
    train_texts = {_fold(t['text']) for s in train_sessions for t in s['turns']}
    for es in eval_sessions:
        for t in es['turns']:
            assert _fold(t['text']) not in train_texts, 'Fuite train/eval : %r' % t['text']
    return train_sessions, eval_sessions


class UnigramTextScorer:
    """Classifieur lexical multinomial stdlib (log-odds lissé Laplace), entraîné sur train_sessions."""

    def __init__(self):
        self.pos = Counter()
        self.neg = Counter()
        self.pos_total = 0
        self.neg_total = 0
        self.vocab = set()

    def fit(self, sessions):
        for s in sessions:
            for t in s['turns']:
                if t['role'] != 'assistant':
                    continue
                is_pos = t['tag'] != 'filler'
                toks = _WORD.findall(_fold(t['text']))
                for tok in toks:
                    self.vocab.add(tok)
                    if is_pos:
                        self.pos[tok] += 1
                        self.pos_total += 1
                    else:
                        self.neg[tok] += 1
                        self.neg_total += 1

    def predict_prob(self, text):
        v = max(len(self.vocab), 1)
        log_odds = 0.0
        for tok in _WORD.findall(_fold(text)):
            p_pos = (self.pos[tok] + 1.0) / (self.pos_total + v)
            p_neg = (self.neg[tok] + 1.0) / (self.neg_total + v)
            log_odds += math.log(p_pos / p_neg)
        log_odds = max(-12.0, min(12.0, log_odds))
        return 1.0 / (1.0 + math.exp(-log_odds))


def _fixed_20pct_select(cands, budget_tokens):
    """Bras A : coupure fixe 20 % des candidats (les plus récents) dans la limite du budget."""
    cap_count = max(1, int(round(0.20 * len(cands))))
    cap_tokens = min(budget_tokens, max(1, int(round(0.20 * sum(c['estimated_tokens'] for c in cands)))))
    picked = []
    used = 0
    for c in sorted(cands, key=lambda x: (-x['seq'], x['id'])):
        if len(picked) >= cap_count:
            break
        if used + c['estimated_tokens'] <= cap_tokens or not picked:
            if used + c['estimated_tokens'] <= budget_tokens:
                picked.append(c)
                used += c['estimated_tokens']
    return [c['id'] for c in sorted(picked, key=lambda x: x['seq'])]


def _percentile(vals, q):
    if not vals:
        return 0.0
    s = sorted(vals)
    pos = (len(s) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return s[lo]
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def run_ablation():
    train_sessions, eval_sessions = build_sessions()
    clf = UnigramTextScorer()
    clf.fit(train_sessions)

    arms = (
        'A_fixed_20pct',
        'B_text_only',
        'C_structural_only',
        'D_hybrid_text_struct',
        'E_hybrid_plus_reuse',
        'F_prefilter_v2_full',
        'G_bm25_mmr_recency',
    )

    stats = {
        arm: {
            'subst_hit': 0, 'subst_tot': 0,
            'blk_hit': 0, 'blk_tot': 0,
            'q_hit': 0, 'q_tot': 0,
            'reuse_hit': 0, 'reuse_tot': 0,
            'uid_hit': 0, 'uid_tot': 0,
            'noise_kept': 0, 'total_kept': 0,
            'short_hit': 0, 'short_tot': 0,
            'lats_ms': [],
            'lats_per_sent_ms': [],
        }
        for arm in arms
    }

    for sess in eval_sessions:
        events = [{'seq': t['seq'], 'role': t['role'], 'text': t['text']} for t in sess['turns']]
        cands = [
            {
                'id': t['id'],
                'seq': t['seq'],
                'role': t['role'],
                'text': t['text'],
                'estimated_tokens': max(1, (len(t['text']) + 2) // 3),
                'tag': t['tag'],
            }
            for t in sess['turns']
            if t['role'] == 'assistant'
        ]
        p_map = {c['id']: clf.predict_prob(c['text']) for c in cands}
        reuse_map, _ = pf.detect_operator_reuse(events, candidates=cands)
        reused_ids = {cid for cid, rec in reuse_map.items() if rec['label'] == 'positive_weak'}
        budget = sess['budget_tokens']

        for arm in arms:
            t0 = time.perf_counter()
            if arm == 'A_fixed_20pct':
                kept_ids = set(_fixed_20pct_select(cands, budget))
            elif arm == 'B_text_only':
                # Texte seul (unigram train S1..S4) par densité p_text / tokens, sans structurel ni allowlist.
                rep_b = sorted(cands, key=lambda c: (-p_map[c['id']] / c['estimated_tokens'], -c['seq']))
                used_b, kept_ids = 0, set()
                for c in rep_b:
                    if used_b + c['estimated_tokens'] <= budget:
                        kept_ids.add(c['id'])
                        used_b += c['estimated_tokens']
            elif arm == 'C_structural_only':
                # Structurel pur (sans texte, sans reuse, sans allowlist/redondance).
                rep_c = pf.select_candidates(
                    cands, budget_tokens=budget, events=None, p_text_map=None,
                    noise_floor=0.0, mandatory_budget_share=0.0, redundancy_cap=0.0,
                    weights={'text': 0.0, 'structural': 1.0, 'reuse': 0.0, 'redundancy': 0.0},
                )
                kept_ids = {r['id'] for r in rep_c['retained']}
            elif arm == 'D_hybrid_text_struct':
                rep_d = pf.select_candidates(
                    cands, budget_tokens=budget, events=None, p_text_map=p_map,
                    noise_floor=0.0, mandatory_budget_share=0.0, redundancy_cap=0.0,
                    weights={'text': 0.35, 'structural': 0.50, 'reuse': 0.0, 'redundancy': 0.0},
                )
                kept_ids = {r['id'] for r in rep_d['retained']}
            elif arm == 'E_hybrid_plus_reuse':
                rep_e = pf.select_candidates(
                    cands, budget_tokens=budget, events=events, p_text_map=p_map,
                    noise_floor=0.0, mandatory_budget_share=0.0, redundancy_cap=0.0,
                    weights={'text': 0.35, 'structural': 0.50, 'reuse': 0.30, 'redundancy': 0.0},
                )
                kept_ids = {r['id'] for r in rep_e['retained']}
            elif arm == 'F_prefilter_v2_full':
                rep_f = pf.select_candidates(
                    cands, budget_tokens=budget, events=events, p_text_map=p_map,
                )
                kept_ids = {r['id'] for r in rep_f['retained']}
            else:  # G_bm25_mmr_recency
                rep_g = pf.rank_bm25_mmr(cands, budget_tokens=budget)
                kept_ids = {r['id'] for r in rep_g['retained']}

            dt_ms = (time.perf_counter() - t0) * 1000.0
            st = stats[arm]
            st['lats_ms'].append(dt_ms)
            st['lats_per_sent_ms'].append(dt_ms / max(len(cands), 1))
            st['total_kept'] += len(kept_ids)

            for c in cands:
                cid = c['id']
                tag = c['tag']
                in_kept = cid in kept_ids
                if tag == 'filler':
                    if in_kept:
                        st['noise_kept'] += 1
                else:
                    st['subst_tot'] += 1
                    if in_kept:
                        st['subst_hit'] += 1
                    if sess.get('short_session'):
                        st['short_tot'] += 1
                        if in_kept:
                            st['short_hit'] += 1
                if tag == 'blocker_active':
                    st['blk_tot'] += 1
                    if in_kept:
                        st['blk_hit'] += 1
                if tag == 'question':
                    st['q_tot'] += 1
                    if in_kept:
                        st['q_hit'] += 1
                if cid in reused_ids:
                    st['reuse_tot'] += 1
                    if in_kept:
                        st['reuse_hit'] += 1

            sess_unique_reused = {
                id_key
                for rec in reuse_map.values()
                if rec['label'] == 'positive_weak'
                for id_key in rec['identifiers']
            }
            kept_unique_ids = {
                id_key
                for c in cands
                if c['id'] in kept_ids
                for _, id_key, _ in pf.extract_normalized_identifiers(c['text'])
            }
            st['uid_tot'] += len(sess_unique_reused)
            st['uid_hit'] += len(sess_unique_reused & kept_unique_ids)

    summary = {}
    for arm in arms:
        st = stats[arm]
        summary[arm] = {
            'global_recall': round(st['subst_hit'] / max(st['subst_tot'], 1), 3),
            'active_blocker_recall': round(st['blk_hit'] / max(st['blk_tot'], 1), 3),
            'open_question_recall': round(st['q_hit'] / max(st['q_tot'], 1), 3),
            'reused_id_recall': round(st['uid_hit'] / max(st['uid_tot'], 1), 3),
            'reused_sentence_recall': round(st['reuse_hit'] / max(st['reuse_tot'], 1), 3),
            'short_session_conservation': round(st['short_hit'] / max(st['short_tot'], 1), 3),
            'noise_rate': round(st['noise_kept'] / max(st['total_kept'], 1), 3),
            'p50_ms': round(_percentile(st['lats_ms'], 0.50), 3),
            'p95_ms': round(_percentile(st['lats_ms'], 0.95), 3),
            'p50_ms_session': round(_percentile(st['lats_ms'], 0.50), 3),
            'p95_ms_session': round(_percentile(st['lats_ms'], 0.95), 3),
            'p95_ms_per_sentence': round(_percentile(st['lats_per_sent_ms'], 0.95), 4),
        }
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--json-out')
    args = ap.parse_args()
    summary = run_ablation()
    payload = {'protocol': 'ablation-v2-temporal-split-A-to-G', 'eval_sessions': 4, 'arms': summary}
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
