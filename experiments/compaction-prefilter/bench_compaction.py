"""Benchmark du pré-filtre de compaction (#402) : Passe 0 déterministe + .maxEnt -> AFM local.

Mesure sur des jeux 100 % synthétiques avec contrôle zero_leakage :
- Volet A (handoff_turn_rank) : cascade asymétrique .maxEnt -> AFM vs AFM seul.
- Volet B (handoff_assistant_facts) : Passe 0 déterministe + priorisation / écrêtage .maxEnt -> AFM.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
import unicodedata

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
NEURO = ROOT / 'experiments' / 'neurosymbolic'
REPRISE = ROOT / 'reprise'
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(NEURO))

import chain as ns_chain  # noqa: E402
import deterministic_facts as DF  # noqa: E402

FM = '/usr/bin/fm'
TURN_SCHEMA = REPRISE / 'turn-class.schema.json'
FACTS_SCHEMA = REPRISE / 'assistant-facts.schema.json'
IMPORTANT_KINDS = ('interdit', 'decision', 'consigne', 'correction', 'incertain')
TURN_INSTRUCTIONS = (
    "Tu lis un seul tour d'un opérateur qui pilote un agent de code. Coche ce que CE tour contient. "
    "Ne réponds pas à la demande."
)


def _fold(text):
    t = unicodedata.normalize('NFKD', str(text).casefold())
    return ''.join(ch for ch in t if not unicodedata.combining(ch)).strip()


def assert_zero_leakage(train_dict, eval_texts):
    train_norm = {_fold(p) for items in train_dict.values() for p in items}
    leaks = [t for t in eval_texts if _fold(t) in train_norm]
    assert not leaks, 'Fuite train/eval détectée : %r' % leaks


def _load_assistant_instructions():
    spec = importlib.util.spec_from_file_location('haf_ro', REPRISE / 'handoff_assistant_facts.py')
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(REPRISE))
    spec.loader.exec_module(mod)
    return mod.INSTRUCTIONS


def _run_coreml_train_predict(bin_path, model_out, train_path, eval_texts):
    real_bin = ns_chain._validate_binary(bin_path)
    tr = subprocess.run(
        [real_bin, 'train', '--algo', 'maxent', '--train', str(train_path), '--out', str(model_out)],
        capture_output=True, text=True, timeout=60,
    )
    if tr.returncode != 0:
        raise RuntimeError('coreml_train_failed:%s' % (tr.stderr or tr.stdout)[:200])
    meta_line = next((ln for ln in reversed(tr.stdout.splitlines()) if ln.strip().startswith('{')), '{}')
    meta = json.loads(meta_line)

    pr = subprocess.run(
        [real_bin, 'predict', '--model', str(model_out)],
        input=json.dumps(eval_texts, ensure_ascii=False),
        capture_output=True, text=True, timeout=60,
    )
    if pr.returncode != 0:
        raise RuntimeError('coreml_predict_failed:%s' % (pr.stderr or pr.stdout)[:200])
    pred_line = next((ln for ln in reversed(pr.stdout.splitlines()) if ln.strip().startswith('[')), '[]')
    preds = json.loads(pred_line)
    by_text = {row['text']: row for row in preds}
    return meta, [by_text[t] for t in eval_texts]


def _fm_json_cached(cache, key_prefix, schema_path, instructions, text):
    cache_key = key_prefix + ':' + str(hash(text)) + ':' + text
    if cache_key in cache:
        return cache[cache_key]
    t0 = time.monotonic()
    try:
        out = subprocess.run(
            [FM, 'respond', '--model', 'system', '--greedy', '--no-stream',
             '--schema', str(schema_path), '--instructions', instructions, text],
            capture_output=True, text=True, timeout=30,
        )
        dt = time.monotonic() - t0
        ans = json.loads(out.stdout) if out.returncode == 0 else None
    except (subprocess.TimeoutExpired, ValueError, OSError):
        dt = time.monotonic() - t0
        ans = None
    rec = {'latency_s': round(dt, 4), 'answer': ans}
    if ans is not None:
        cache[cache_key] = rec
    return rec


def cascade_turn_decision(hypotheses, afm_important, *, t_imp=0.80, t_banal=0.90, coreml_error=None):
    """Cascade asymétrique .maxEnt -> AFM : retourne (verdict_bool, used_afm, route)."""
    if coreml_error or not isinstance(hypotheses, dict) or not hypotheses:
        return bool(afm_important), True, 'afm_fallback'
    p_imp = float(hypotheses.get('important', 0.0))
    p_banal = float(hypotheses.get('banal', 0.0))
    if p_imp >= t_imp and p_imp > p_banal:
        return True, False, 'coreml_important'
    if p_banal >= t_banal and p_banal > p_imp:
        return False, False, 'coreml_banal'
    return bool(afm_important), True, 'afm_gray'


def prioritize_chunks_for_budget(cases, pred_rows, budget_count, *, skip_if_pass0=False):
    """Ordonne les morceaux à envoyer à AFM par priorité P(dense) décroissante."""
    scored = []
    for idx, (case, row) in enumerate(zip(cases, pred_rows)):
        p_dense = float((row.get('hypotheses') or {}).get('dense', 0.5))
        has_p0 = bool(DF.extract_deterministic_facts(case['text']))
        if skip_if_pass0 and has_p0:
            continue
        scored.append((p_dense, -idx, case['id']))
    scored.sort(reverse=True)
    return [cid for _, _, cid in scored[:budget_count]]


def eval_turn_rank(bin_path, tmp_dir, cache, *, live_afm=False):
    train_path = HERE / 'turn_train.json'
    eval_spec = json.loads((HERE / 'turn_eval.json').read_text(encoding='utf-8'))
    train_data = json.loads(train_path.read_text(encoding='utf-8'))
    cases = eval_spec['cases']
    prompts = [c['prompt'] for c in cases]
    assert_zero_leakage(train_data, prompts)

    model_path = Path(tmp_dir) / 'turn_rank.mlmodel'
    meta, pred_rows = _run_coreml_train_predict(bin_path, model_path, train_path, prompts)

    afm_results = {}
    if live_afm:
        for c in cases:
            rec = _fm_json_cached(cache, 'turn', TURN_SCHEMA, TURN_INSTRUCTIONS, c['prompt'])
            ans = rec['answer'] or {}
            imp = any(bool(ans.get(k)) for k in IMPORTANT_KINDS)
            afm_results[c['id']] = {'important': imp, 'latency_s': rec['latency_s'], 'ok': rec['answer'] is not None}

    cm_lats = [r['predict_ms'] for r in pred_rows]
    cm_correct = sum((r['label'] == ('important' if c['important'] else 'banal')) for c, r in zip(cases, pred_rows))
    cm_tp = sum((r['label'] == 'important' and c['important']) for c, r in zip(cases, pred_rows))
    cm_fn = sum((r['label'] != 'important' and c['important']) for c, r in zip(cases, pred_rows))
    cm_fp = sum((r['label'] == 'important' and not c['important']) for c, r in zip(cases, pred_rows))

    summary = {
        'train_n': sum(len(v) for v in train_data.values()),
        'eval_n': len(cases),
        'train_s': meta.get('train_s'),
        'size_kb': round(meta.get('size_bytes', 0) / 1024.0, 1),
        'coreml_med_ms': round(statistics.median(cm_lats), 3),
        'coreml_total_ms': round(sum(cm_lats), 2),
        'coreml_only': {
            'accuracy': '%d/%d' % (cm_correct, len(cases)),
            'tp': cm_tp, 'fn': cm_fn, 'fp': cm_fp,
        },
        'cascades': [],
    }

    if live_afm:
        afm_tp = sum((afm_results[c['id']]['important'] and c['important']) for c in cases)
        afm_fn = sum((not afm_results[c['id']]['important'] and c['important']) for c in cases)
        afm_fp = sum((afm_results[c['id']]['important'] and not c['important']) for c in cases)
        afm_total_s = round(sum(afm_results[c['id']]['latency_s'] for c in cases), 2)
        afm_errors = sum(not afm_results[c['id']]['ok'] for c in cases)
        summary['afm_only'] = {
            'calls': len(cases),
            'errors': afm_errors,
            'total_s': afm_total_s,
            'med_s': round(statistics.median(afm_results[c['id']]['latency_s'] for c in cases), 3),
            'tp': afm_tp, 'fn': afm_fn, 'fp': afm_fp,
        }
        for t_imp in (0.75, 0.80, 0.85):
            for t_banal in (0.85, 0.90, 0.95):
                tp = fn = fp = calls = lost_vs_afm = gained_vs_afm = 0
                wall_s = sum(cm_lats) / 1000.0
                for c, row in zip(cases, pred_rows):
                    afm_imp = afm_results[c['id']]['important']
                    verdict, used_afm, _ = cascade_turn_decision(
                        row['hypotheses'], afm_imp, t_imp=t_imp, t_banal=t_banal
                    )
                    if used_afm:
                        calls += 1
                        wall_s += afm_results[c['id']]['latency_s']
                    if c['important']:
                        if verdict:
                            tp += 1
                        else:
                            fn += 1
                        if afm_imp and not verdict:
                            lost_vs_afm += 1
                        if verdict and not afm_imp:
                            gained_vs_afm += 1
                    elif verdict:
                        fp += 1
                saved_pct = round(100.0 * (len(cases) - calls) / len(cases), 1)
                speedup = round(afm_total_s / wall_s, 2) if wall_s > 0 else 0.0
                summary['cascades'].append({
                    't_imp': t_imp, 't_banal': t_banal,
                    'afm_calls': calls, 'saved_pct': saved_pct,
                    'total_s': round(wall_s, 2), 'speedup_x': speedup,
                    'tp': tp, 'fn': fn, 'fp': fp,
                    'lost_vs_afm': lost_vs_afm, 'gained_vs_afm': gained_vs_afm,
                })
    return summary


def _facts_match_case(facts, case):
    """Vérifie si au moins un fait verbatim extrait couvre un mot-clé attendu du cas dense."""
    if not case['dense']:
        return False
    text_norm = DF._norm(case['text'])
    verified = [f for f in facts if f.get('statement') and DF._norm(f['statement']) in text_norm]
    if not verified:
        return False
    blob = ' '.join(f['statement'].casefold() for f in verified)
    return any(kw.casefold() in blob for kw in case.get('expected_keywords', ()))


def eval_assistant_facts(bin_path, tmp_dir, cache, *, live_afm=False):
    train_path = HERE / 'chunk_train.json'
    eval_spec = json.loads((HERE / 'chunk_eval.json').read_text(encoding='utf-8'))
    train_data = json.loads(train_path.read_text(encoding='utf-8'))
    cases = eval_spec['cases']
    texts = [c['text'] for c in cases]
    assert_zero_leakage(train_data, texts)

    model_path = Path(tmp_dir) / 'chunk_triage.mlmodel'
    meta, pred_rows = _run_coreml_train_predict(bin_path, model_path, train_path, texts)
    cm_lats = [r['predict_ms'] for r in pred_rows]

    t0_p0 = time.monotonic()
    p0_facts = {c['id']: DF.extract_deterministic_facts(c['text']) for c in cases}
    p0_ms = (time.monotonic() - t0_p0) * 1000.0
    p0_recalled = sum(_facts_match_case(p0_facts[c['id']], c) for c in cases if c['dense'])
    p0_fp_filler = sum(len(p0_facts[c['id']]) > 0 for c in cases if not c['dense'])

    cm_acc = sum((r['label'] == ('dense' if c['dense'] else 'filler')) for c, r in zip(cases, pred_rows))
    dense_total = sum(c['dense'] for c in cases)

    summary = {
        'train_n': sum(len(v) for v in train_data.values()),
        'eval_n': len(cases),
        'dense_total': dense_total,
        'train_s': meta.get('train_s'),
        'size_kb': round(meta.get('size_bytes', 0) / 1024.0, 1),
        'coreml_med_ms': round(statistics.median(cm_lats), 3),
        'triage_accuracy': '%d/%d' % (cm_acc, len(cases)),
        'pass0_ms': round(p0_ms, 3),
        'pass0_only': {'dense_recalled': '%d/%d' % (p0_recalled, dense_total), 'filler_fp': p0_fp_filler},
    }

    if live_afm:
        instructions = _load_assistant_instructions()
        afm_by_id = {}
        for c in cases:
            rec = _fm_json_cached(cache, 'chunk', FACTS_SCHEMA, instructions, c['text'])
            facts = (rec['answer'] or {}).get('facts', []) if isinstance(rec['answer'], dict) else []
            afm_by_id[c['id']] = {'facts': facts, 'latency_s': rec['latency_s'], 'ok': rec['answer'] is not None}

        afm_full_rec = sum(_facts_match_case(afm_by_id[c['id']]['facts'], c) for c in cases if c['dense'])
        afm_full_s = round(sum(afm_by_id[c['id']]['latency_s'] for c in cases), 2)
        combined_full = {cid: p0_facts[cid] + afm_by_id[cid]['facts'] for cid in afm_by_id}
        comb_full_rec = sum(_facts_match_case(combined_full[c['id']], c) for c in cases if c['dense'])

        afm_errors = sum(not afm_by_id[c['id']]['ok'] for c in cases)
        summary['afm_only_full'] = {'calls': len(cases), 'errors': afm_errors, 'total_s': afm_full_s,
                                    'recalled': '%d/%d' % (afm_full_rec, dense_total)}
        summary['pass0_plus_afm_full'] = {'calls': len(cases), 'total_s': afm_full_s,
                                          'recalled': '%d/%d' % (comb_full_rec, dense_total)}

        budget_cmp = []
        for k in (5, 10, 15, 20):
            # Sans triage : premiers k cas (simulant un arrêt temps avant fin)
            naive_ids = [c['id'] for c in cases[:k]]
            naive_rec = sum(_facts_match_case(afm_by_id[c['id']]['facts'] if c['id'] in naive_ids else [], c)
                            for c in cases if c['dense'])
            # Avec Passe 0 + priorisation CoreML .maxEnt sur les cas restants sans Passe 0
            prio_ids = set(prioritize_chunks_for_budget(cases, pred_rows, k, skip_if_pass0=True))
            prio_rec = sum(
                _facts_match_case(p0_facts[c['id']] + (afm_by_id[c['id']]['facts'] if c['id'] in prio_ids else []), c)
                for c in cases if c['dense']
            )
            prio_s = round((p0_ms + sum(cm_lats)) / 1000.0 + sum(afm_by_id[cid]['latency_s'] for cid in prio_ids), 2)
            budget_cmp.append({
                'afm_budget_calls': k,
                'naive_afm_recalled': '%d/%d' % (naive_rec, dense_total),
                'pass0_coreml_prio_recalled': '%d/%d' % (prio_rec, dense_total),
                'pass0_coreml_prio_s': prio_s,
            })
        summary['budgets'] = budget_cmp

        clip_cmp = []
        for t_filler in (0.85, 0.90, 0.95):
            kept_ids = set()
            for c, row in zip(cases, pred_rows):
                p_filler = float((row.get('hypotheses') or {}).get('filler', 0.0))
                if p0_facts[c['id']] or p_filler >= t_filler:
                    continue
                kept_ids.add(c['id'])
            rec = sum(
                _facts_match_case(p0_facts[c['id']] + (afm_by_id[c['id']]['facts'] if c['id'] in kept_ids else []), c)
                for c in cases if c['dense']
            )
            wall_s = round((p0_ms + sum(cm_lats)) / 1000.0 + sum(afm_by_id[cid]['latency_s'] for cid in kept_ids), 2)
            clip_cmp.append({
                't_filler': t_filler,
                'afm_calls': len(kept_ids),
                'saved_pct': round(100.0 * (len(cases) - len(kept_ids)) / len(cases), 1),
                'total_s': wall_s,
                'speedup_x': round(afm_full_s / wall_s, 2) if wall_s > 0 else 0.0,
                'recalled': '%d/%d' % (rec, dense_total),
            })
        summary['clipped'] = clip_cmp
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--coreml-bin', required=True)
    ap.add_argument('--live-afm', action='store_true')
    ap.add_argument('--cache-file', default='/tmp/compaction_afm_cache.json')
    ap.add_argument('--out', required=True)
    args = ap.parse_args()

    cache_path = Path(args.cache_file)
    cache = json.loads(cache_path.read_text(encoding='utf-8')) if args.live_afm and cache_path.is_file() else {}
    with tempfile.TemporaryDirectory() as tmp_dir:
        turn_res = eval_turn_rank(args.coreml_bin, tmp_dir, cache, live_afm=args.live_afm)
        chunk_res = eval_assistant_facts(args.coreml_bin, tmp_dir, cache, live_afm=args.live_afm)
    if args.live_afm:
        cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding='utf-8')
    report = {'live_afm': bool(args.live_afm), 'turn_rank': turn_res, 'assistant_facts': chunk_res}
    Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
