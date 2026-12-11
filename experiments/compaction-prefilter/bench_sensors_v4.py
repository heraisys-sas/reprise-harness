"""Banc comparatif contrôlé Vague 4 (#408) : cœur confiné vs capteurs IPC hors sandbox.

Compare :
- Volet A (compaction #406 + paraphrases hors domaine S9..S10) :
  1. baseline sandboxée `#406` (`handoff_prefilter.select_candidates`) ;
  2. `NLContextualEmbedding` via IPC (cosinus brut vs Z-score intra-session) ;
  3. hybride `#406` + bonus sémantique Z-score IPC (avec repli fail-open vers `#406`).
- Volet B (intentions `#400` sur les 31 cas non vus d'`eval_coreml_filter.py`) :
  - `CreateML .maxEnt` sandboxé vs `NLContextualEmbedding` (centroïde et 3-NN via IPC).
- Volet C (disponibilité réelle MLX / `.customEmbedding` + comportement sandbox).

Usage :
  python3 experiments/compaction-prefilter/bench_sensors_v4.py [--json-out PATH]
"""
import argparse
from collections import defaultdict
import importlib.util
import json
import math
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
import unicodedata

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REPRISE_DIR = ROOT / 'reprise'
NEURO_DIR = ROOT / 'experiments' / 'neurosymbolic'
for p in (str(HERE), str(REPRISE_DIR), str(NEURO_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import ablation_v2 as ab  # noqa: E402
import eval_coreml_filter as ecf  # noqa: E402
import handoff_prefilter as pf  # noqa: E402
import sensor_ipc as ipc  # noqa: E402

ANCHORS = (
    'Blocage actif, panne, service inaccessible, erreur critique ou refus bloquant la poursuite.',
    'Question ouverte, point en suspens ou arbitrage d architecture restant à trancher.',
    'Décision retenue, règle impérative, contrainte stricte ou interdiction explicite à respecter.',
    'Résultat technique concret, verdict de tests, identifiant vérifié ou correctif validé.',
)


def _fold(text):
    t = unicodedata.normalize('NFKD', str(text).casefold())
    return ''.join(ch for ch in t if not unicodedata.combining(ch))


def build_out_of_domain_sessions():
    """2 sessions synthétiques de paraphrases sans mots-clés regex pour tester le rappel sémantique."""
    def item(seq, role, text, tag):
        return {'id': '%d:%s' % (seq, tag), 'seq': seq, 'role': role, 'text': text, 'tag': tag}

    s9 = {
        'session_id': 'S9_ood_paraphrase',
        'short_session': False,
        'budget_tokens': 110,
        'turns': [
            item(1, 'operator', 'Quels points restent délicats avant la livraison du connecteur ?', 'filler'),
            item(2, 'assistant', 'Je consulte les notes récentes de préparation du lot.', 'filler'),
            item(3, 'assistant', 'La passerelle externe refuse toute sollicitation depuis la mise à niveau nocturne et paralyse les envois.', 'blocker_active'),
            item(4, 'assistant', 'Les commentaires internes ont été relus et alignés avec la nomenclature habituelle.', 'filler'),
            item(5, 'assistant', 'Nous devons encore fixer ensemble la durée maximale acceptable avant bascule du canal secondaire.', 'question'),
            item(6, 'assistant', 'Il reste formellement proscrit d altérer les tables SQLite directement hors API prévue.', 'mandatory'),
            item(7, 'assistant', 'La mise en page générale des fichiers reste cohérente sur l ensemble du module.', 'filler'),
            item(8, 'assistant', 'Je passe à la relecture des derniers ajustements mineurs.', 'filler'),
        ],
    }
    s10 = {
        'session_id': 'S10_ood_paraphrase',
        'short_session': False,
        'budget_tokens': 110,
        'turns': [
            item(1, 'operator', 'Quel est l état d avancement du service de file d attente ?', 'filler'),
            item(2, 'assistant', 'Je vérifie d abord quelques conventions de nommage dans le module.', 'filler'),
            item(3, 'assistant', 'L authentification du relais distant demeure impossible faute de jeton valide actif.', 'blocker_active'),
            item(4, 'assistant', 'Tout semble propre du côté de l indentation et des en-têtes documentaires.', 'filler'),
            item(5, 'assistant', 'Il nous manque toujours un choix définitif sur la politique de purge des anciens journaux.', 'question'),
            item(6, 'assistant', 'La consigne retenue impose de vérifier chaque correctif par git apply avant intégration.', 'mandatory'),
            item(7, 'assistant', 'Rien de notable à signaler dans les commentaires auxiliaires du répertoire.', 'filler'),
            item(8, 'assistant', 'Je clôture le tour d horizon général sans autre observation.', 'filler'),
        ],
    }
    return [s9, s10]


def compile_swift_helper(src_path, out_bin, extra_args=()):
    cmd = ['swiftc', '-O', *extra_args, str(src_path), '-o', str(out_bin)]
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    dt = round(time.perf_counter() - t0, 3)
    if proc.returncode != 0:
        return {'compiled': False, 'compile_s': dt, 'error': (proc.stderr or proc.stdout).strip()[:400]}
    return {'compiled': True, 'compile_s': dt, 'bin': str(out_bin)}


def _semantic_scores(client, cands, op_turns, fallback_probs):
    """Calcule (raw_cos_map, z_score_map, sensor_info) via IPC avec fail-open explicite."""
    cand_texts = [c['text'] for c in cands]
    op_texts = [t['text'] for t in op_turns]
    payload = list(ANCHORS) + op_texts + cand_texts
    t0 = time.perf_counter()
    res = client.embed(payload)
    ipc_ms = (time.perf_counter() - t0) * 1000.0
    if not res.get('ok'):
        return None, fallback_probs, {
            'sensor_status': res.get('sensor_status', 'fallback_core'),
            'reason': res.get('reason'),
            'ipc_ms': round(ipc_ms, 3),
        }

    vecs = res['embeddings']
    n_anc = len(ANCHORS)
    n_op = len(op_texts)
    anc_vecs = vecs[:n_anc]
    op_vecs = vecs[n_anc:n_anc + n_op]
    cand_vecs = vecs[n_anc + n_op:]

    raw_map = {}
    for cand, cvec in zip(cands, cand_vecs):
        s_anc = max(ipc.cosine(cvec, av) for av in anc_vecs)
        s_op = max((ipc.cosine(cvec, ov) for ov in op_vecs), default=s_anc)
        raw_map[cand['id']] = 0.65 * s_anc + 0.35 * s_op

    vals = list(raw_map.values())
    mean = statistics.mean(vals) if vals else 0.0
    stdev = statistics.pstdev(vals) if len(vals) > 1 else 0.0
    z_map = {}
    for cid, raw in raw_map.items():
        if stdev <= 1e-6:
            z_map[cid] = 0.5
        else:
            z = (raw - mean) / stdev
            z_map[cid] = max(0.0, min(1.0, 0.5 + 0.25 * z))

    return raw_map, z_map, {
        'sensor_status': 'ok',
        'ipc_ms': round(ipc_ms, 3),
        'model': (res.get('meta') or {}).get('model'),
    }


def _rank_density(cands, score_map, budget):
    ordered = sorted(cands, key=lambda c: (-score_map[c['id']] / c['estimated_tokens'], -c['seq']))
    used = 0
    kept = set()
    for c in ordered:
        if used + c['estimated_tokens'] <= budget:
            kept.add(c['id'])
            used += c['estimated_tokens']
    return kept


def _score_sessions(sessions, clf, client):
    arms = (
        'core_406_hybrid',
        'ipc_nlemb_raw_cos',
        'ipc_nlemb_zscore',
        'hybrid_406_plus_ipc_zscore',
    )
    stats = {
        arm: {
            'subst_hit': 0, 'subst_tot': 0,
            'blk_hit': 0, 'blk_tot': 0,
            'q_hit': 0, 'q_tot': 0,
            'mand_hit': 0, 'mand_tot': 0,
            'noise_kept': 0, 'total_kept': 0,
            'lats_ms': [],
            'lats_per_sent_ms': [],
            'sensor_statuses': [],
        }
        for arm in arms
    }

    for sess in sessions:
        events = [{'seq': t['seq'], 'role': t['role'], 'text': t['text']} for t in sess['turns']]
        op_turns = [t for t in sess['turns'] if t['role'] == 'operator']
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
        raw_sem, z_sem, sensor_info = _semantic_scores(client, cands, op_turns, p_map)
        budget = sess['budget_tokens']

        for arm in arms:
            t0 = time.perf_counter()
            if arm == 'core_406_hybrid':
                rep = pf.select_candidates(cands, budget_tokens=budget, events=events, p_text_map=p_map)
                kept_ids = {r['id'] for r in rep['retained']}
                dt_ms = (time.perf_counter() - t0) * 1000.0
                status = 'core_sandbox'
            elif arm == 'ipc_nlemb_raw_cos':
                status = sensor_info['sensor_status']
                if raw_sem is None:
                    rep = pf.select_candidates(cands, budget_tokens=budget, events=events, p_text_map=p_map)
                    kept_ids = {r['id'] for r in rep['retained']}
                else:
                    kept_ids = _rank_density(cands, raw_sem, budget)
                dt_ms = (time.perf_counter() - t0) * 1000.0 + sensor_info['ipc_ms']
            elif arm == 'ipc_nlemb_zscore':
                status = sensor_info['sensor_status']
                if raw_sem is None:
                    rep = pf.select_candidates(cands, budget_tokens=budget, events=events, p_text_map=p_map)
                    kept_ids = {r['id'] for r in rep['retained']}
                else:
                    kept_ids = _rank_density(cands, z_sem, budget)
                dt_ms = (time.perf_counter() - t0) * 1000.0 + sensor_info['ipc_ms']
            else:  # hybrid_406_plus_ipc_zscore
                status = sensor_info['sensor_status']
                if raw_sem is None:
                    blended = p_map
                else:
                    blended = {cid: 0.5 * p_map[cid] + 0.5 * z_sem[cid] for cid in p_map}
                rep = pf.select_candidates(cands, budget_tokens=budget, events=events, p_text_map=blended)
                kept_ids = {r['id'] for r in rep['retained']}
                dt_ms = (time.perf_counter() - t0) * 1000.0 + (sensor_info['ipc_ms'] if raw_sem is not None else 0.0)

            st = stats[arm]
            st['sensor_statuses'].append(status)
            st['lats_ms'].append(dt_ms)
            st['lats_per_sent_ms'].append(dt_ms / max(len(cands), 1))
            st['total_kept'] += len(kept_ids)
            for c in cands:
                in_kept = c['id'] in kept_ids
                tag = c['tag']
                if tag == 'filler':
                    if in_kept:
                        st['noise_kept'] += 1
                else:
                    st['subst_tot'] += 1
                    if in_kept:
                        st['subst_hit'] += 1
                if tag == 'blocker_active':
                    st['blk_tot'] += 1
                    if in_kept:
                        st['blk_hit'] += 1
                elif tag == 'question':
                    st['q_tot'] += 1
                    if in_kept:
                        st['q_hit'] += 1
                elif tag == 'mandatory':
                    st['mand_tot'] += 1
                    if in_kept:
                        st['mand_hit'] += 1

    out = {}
    for arm in arms:
        st = stats[arm]
        out[arm] = {
            'global_recall': round(st['subst_hit'] / max(st['subst_tot'], 1), 3),
            'active_blocker_recall': round(st['blk_hit'] / max(st['blk_tot'], 1), 3),
            'open_question_recall': round(st['q_hit'] / max(st['q_tot'], 1), 3),
            'mandatory_recall': round(st['mand_hit'] / max(st['mand_tot'], 1), 3),
            'noise_rate': round(st['noise_kept'] / max(st['total_kept'], 1), 3),
            'p50_ms': round(ab._percentile(st['lats_ms'], 0.50), 3),
            'p95_ms': round(ab._percentile(st['lats_ms'], 0.95), 3),
            'p95_ms_per_sentence': round(ab._percentile(st['lats_per_sent_ms'], 0.95), 4),
            'sensor_statuses': sorted(set(st['sensor_statuses'])),
        }
    return out


def eval_part_b_intents(client, coreml_bin):
    cases = ecf.load_test_cases()
    train_path = NEURO_DIR / 'intent_train.json'
    train_total, _ = ecf.assert_zero_leakage(train_path, cases)
    train_data = json.loads(train_path.read_text(encoding='utf-8'))

    train_items = [(cls, txt) for cls, texts in train_data.items() for txt in texts]
    # Batching <= MAX_BATCH (64)
    train_vecs = []
    ipc_status = 'ok'
    ipc_reason = None
    ipc_lat_ms = 0.0
    for idx in range(0, len(train_items), 48):
        chunk = [txt for _, txt in train_items[idx:idx + 48]]
        r = client.embed(chunk)
        ipc_lat_ms += r.get('latency_ms', 0.0)
        if not r.get('ok'):
            ipc_status = r.get('sensor_status', 'fallback_core')
            ipc_reason = r.get('reason')
            break
        train_vecs.extend(r['embeddings'])

    test_vecs = []
    test_ipc_ms = 0.0
    if ipc_status == 'ok':
        r_test = client.embed([c['prompt'] for c in cases])
        test_ipc_ms = r_test.get('latency_ms', 0.0)
        if not r_test.get('ok'):
            ipc_status = r_test.get('sensor_status', 'fallback_core')
            ipc_reason = r_test.get('reason')
        else:
            test_vecs = r_test['embeddings']

    emb_summary = {'status': ipc_status, 'reason': ipc_reason}
    if ipc_status == 'ok':
        by_cls = defaultdict(list)
        for (cls, _), vec in zip(train_items, train_vecs):
            by_cls[cls].append(vec)
        centroids = {}
        for cls, vecs in by_cls.items():
            dim = len(vecs[0])
            avg = [sum(v[d] for v in vecs) / len(vecs) for d in range(dim)]
            norm = math.sqrt(sum(x * x for x in avg))
            centroids[cls] = [x / norm for x in avg] if norm > 0 else avg

        centroid_ok = 0
        knn3_ok = 0
        centroid_by_group = defaultdict(lambda: [0, 0])
        knn3_by_group = defaultdict(lambda: [0, 0])
        for case, tvec in zip(cases, test_vecs):
            pred_c = max(centroids.keys(), key=lambda cls: ipc.cosine(tvec, centroids[cls]))
            centroid_by_group[case['group']][1] += 1
            if pred_c == case['intent']:
                centroid_ok += 1
                centroid_by_group[case['group']][0] += 1

            sims = sorted(
                ((ipc.cosine(tvec, tv), cls) for (cls, _), tv in zip(train_items, train_vecs)),
                key=lambda x: -x[0],
            )[:3]
            votes = defaultdict(float)
            for sim, cls in sims:
                votes[cls] += max(0.0, sim)
            pred_k = max(votes.keys(), key=lambda cls: votes[cls])
            knn3_by_group[case['group']][1] += 1
            if pred_k == case['intent']:
                knn3_ok += 1
                knn3_by_group[case['group']][0] += 1

        emb_summary = {
            'status': 'ok',
            'train_total': train_total,
            'test_total': len(cases),
            'ipc_embed_test_ms': round(test_ipc_ms, 3),
            'per_prompt_ms': round(test_ipc_ms / len(cases), 3),
            'centroid': {
                'correct': centroid_ok,
                'total': len(cases),
                'accuracy': round(centroid_ok / len(cases), 3),
                'by_group': {k: f'{v[0]}/{v[1]}' for k, v in centroid_by_group.items()},
            },
            'knn3': {
                'correct': knn3_ok,
                'total': len(cases),
                'accuracy': round(knn3_ok / len(cases), 3),
                'by_group': {k: f'{v[0]}/{v[1]}' for k, v in knn3_by_group.items()},
            },
        }

    # Baseline locale sandboxée CreateML .maxEnt (mesure live si binaire compilé)
    maxent_summary = {'status': 'not_compiled'}
    if coreml_bin and Path(coreml_bin).is_file():
        with tempfile.TemporaryDirectory(dir='/tmp', prefix='rep_cm_') as tmpdir:
            model_path = str(Path(tmpdir) / 'intent_maxent.mlmodel')
            tr = subprocess.run(
                [str(coreml_bin), 'train', '--algo', 'maxent', '--train', str(train_path), '--out', model_path],
                capture_output=True, text=True, timeout=60,
            )
            if tr.returncode == 0:
                meta = json.loads(next(ln for ln in reversed(tr.stdout.splitlines()) if ln.strip().startswith('{')))
                pr = subprocess.run(
                    [str(coreml_bin), 'predict', '--model', model_path],
                    input=json.dumps([c['prompt'] for c in cases], ensure_ascii=False),
                    capture_output=True, text=True, timeout=60,
                )
                if pr.returncode == 0:
                    preds = json.loads(next(ln for ln in reversed(pr.stdout.splitlines()) if ln.strip().startswith('[')))
                    hits = 0
                    lats = []
                    by_grp = defaultdict(lambda: [0, 0])
                    for case, row in zip(cases, preds):
                        lbl, _, _ = ecf._top2(row['hypotheses'])
                        lats.append(row['predict_ms'])
                        by_grp[case['group']][1] += 1
                        if lbl == case['intent']:
                            hits += 1
                            by_grp[case['group']][0] += 1
                    maxent_summary = {
                        'status': 'ok',
                        'correct': hits,
                        'total': len(cases),
                        'accuracy': round(hits / len(cases), 3),
                        'train_s': meta['train_s'],
                        'size_kb': round(meta['size_bytes'] / 1024.0, 1),
                        'median_ms': round(statistics.median(lats), 3),
                        'max_ms': round(max(lats), 3),
                        'by_group': {k: f'{v[0]}/{v[1]}' for k, v in by_grp.items()},
                    }
            else:
                maxent_summary = {'status': 'failed', 'error': (tr.stderr or tr.stdout).strip()[:200]}

    return {'zero_leakage': True, 'maxent_sandbox': maxent_summary, 'nl_embedding_ipc': emb_summary}


def _decide_go_no_go(part_a_v2, part_a_ood, part_b):
    """Critère strict #408 : ne retenir un capteur hors sandbox en chemin actif que si gain net justifié."""
    core_v2 = part_a_v2['core_406_hybrid']
    hyb_v2 = part_a_v2['hybrid_406_plus_ipc_zscore']
    core_ood = part_a_ood['core_406_hybrid']
    hyb_ood = part_a_ood['hybrid_406_plus_ipc_zscore']

    delta_v2 = round(hyb_v2['global_recall'] - core_v2['global_recall'], 3)
    delta_ood = round(hyb_ood['global_recall'] - core_ood['global_recall'], 3)
    emb_b = part_b['nl_embedding_ipc']
    maxent_b = part_b['maxent_sandbox']

    if emb_b.get('status') != 'ok':
        return {
            'decision': 'NO-GO_SANDBOX_FALLBACK',
            'rationale': 'Capteur IPC indisponible dans l environnement courant ; repli automatique sur #406 et .maxEnt.',
            'delta_compaction_v2': delta_v2,
            'delta_compaction_ood': delta_ood,
        }

    lat_ratio = round(hyb_v2['p95_ms'] / max(core_v2['p95_ms'], 0.001), 1)
    emb_acc = max(emb_b['centroid']['accuracy'], emb_b['knn3']['accuracy'])
    maxent_acc = maxent_b.get('accuracy', 0.0) if maxent_b.get('status') == 'ok' else None

    if delta_v2 <= 0.0 and delta_ood < 0.15 and (maxent_acc is None or emb_acc <= maxent_acc):
        return {
            'decision': 'NO-GO',
            'rationale': (
                'Le capteur IPC NLContextualEmbedding n améliore ni le rappel compaction v2 '
                '(delta=%+.3f) ni le classifieur d intention face à .maxEnt (%.3f vs %.3f), pour '
                'un surcoût de latence p95 de %.1fx (%.3f ms vs %.3f ms) et une dépendance XPC hors sandbox.'
            ) % (delta_v2, emb_acc, maxent_acc or 0.0, lat_ratio, hyb_v2['p95_ms'], core_v2['p95_ms']),
            'delta_compaction_v2': delta_v2,
            'delta_compaction_ood': delta_ood,
            'latency_ratio_p95': lat_ratio,
        }
    return {
        'decision': 'GO_OPTIONNEL_PARAPHRASE' if delta_ood >= 0.15 and delta_v2 >= 0.0 else 'NO-GO',
        'rationale': (
            'Gain observé sur paraphrases hors domaine (delta=%+.3f) avec v2 stable (delta=%+.3f), '
            'surcoût p95 %.1fx (%.3f ms vs %.3f ms) ; conserver #406/.maxEnt en chemin principal '
            'et capteur IPC uniquement optionnel fail-open.'
        ) % (delta_ood, delta_v2, lat_ratio, hyb_v2['p95_ms'], core_v2['p95_ms']),
        'delta_compaction_v2': delta_v2,
        'delta_compaction_ood': delta_ood,
        'latency_ratio_p95': lat_ratio,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--build-dir', default='/tmp/reprise-embedding-bench')
    ap.add_argument('--json-out')
    args = ap.parse_args()

    build_dir = Path(args.build_dir)
    build_dir.mkdir(parents=True, exist_ok=True)
    emb_bin = build_dir / 'Embedding'
    cm_bin = build_dir / 'coreml_filter'

    emb_compile = compile_swift_helper(REPRISE_DIR / 'swift' / 'Embedding.swift', emb_bin)
    cm_compile = compile_swift_helper(
        NEURO_DIR / 'coreml_filter.swift', cm_bin,
        extra_args=('-framework', 'CreateML', '-framework', 'NaturalLanguage', '-framework', 'CoreML'),
    )

    train_sessions, eval_sessions = ab.build_sessions()
    ood_sessions = build_out_of_domain_sessions()
    train_texts = {_fold(t['text']) for s in train_sessions for t in s['turns']}
    for sess in eval_sessions + ood_sessions:
        for t in sess['turns']:
            assert _fold(t['text']) not in train_texts, 'Fuite train/eval : %r' % t['text']

    clf = ab.UnigramTextScorer()
    clf.fit(train_sessions)

    with tempfile.TemporaryDirectory(dir='/tmp', prefix='rep_v4_') as tmpdir:
        sock_path = Path(tmpdir) / 'run' / 'sensor.sock'
        if emb_compile['compiled']:
            backend = ipc.EmbeddingBinaryBackend(emb_bin, timeout_s=15.0)
            with ipc.SensorServer(sock_path, backend):
                client = ipc.SensorClient(sock_path, timeout_s=15.0)
                part_a_v2 = _score_sessions(eval_sessions, clf, client)
                part_a_ood = _score_sessions(ood_sessions, clf, client)
                part_b = eval_part_b_intents(client, cm_bin if cm_compile['compiled'] else None)
        else:
            client = ipc.SensorClient(sock_path, timeout_s=0.2)
            part_a_v2 = _score_sessions(eval_sessions, clf, client)
            part_a_ood = _score_sessions(ood_sessions, clf, client)
            part_b = eval_part_b_intents(client, cm_bin if cm_compile['compiled'] else None)

    part_c = {
        'mlx_installed': importlib.util.find_spec('mlx') is not None,
        'mlx_lm_installed': importlib.util.find_spec('mlx_lm') is not None,
        'custom_embedding_note': 'CreateML .customEmbedding(URL) exige un fichier de vecteurs statiques externe pré-chargé ; non mesuré sans artefact externe.',
    }
    verdict = _decide_go_no_go(part_a_v2, part_a_ood, part_b)

    report = {
        'protocol': 'vague4-ipc-sensors-benchmark',
        'build': {'embedding': emb_compile, 'coreml_filter': cm_compile},
        'part_a_ablation_v2_S5_to_S8': part_a_v2,
        'part_a_ood_paraphrases_S9_to_S10': part_a_ood,
        'part_b_intents_31_unseen': part_b,
        'part_c_dependencies': part_c,
        'verdict': verdict,
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json_out:
        Path(args.json_out).write_text(text, encoding='utf-8')
    print(text)


if __name__ == '__main__':
    main()
