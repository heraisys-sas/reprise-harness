"""Évaluation hors-ligne du filtre natif CreateML (MLTextClassifier) + NLTagger (#325).

Vérifie d'abord l'absence stricte de fuite entre `intent_train.json` et les 31 phrases
de test (bench v2 + adversarial + paraphrases + checkpoint), entraîne MaxEnt /
dynamicEmbedding / bertEmbedding, mesure l'exactitude, la latence, NLTagger, puis
simule le double avis AFM <-> CoreML si un fichier de trace AFM est fourni.
"""
import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import unicodedata

HERE = Path(__file__).resolve().parent


def _fold(text):
    t = unicodedata.normalize('NFKD', str(text).casefold())
    return ''.join(ch for ch in t if not unicodedata.combining(ch)).strip()


def load_test_cases():
    gold = json.loads((HERE / 'gold_goals.json').read_text(encoding='utf-8'))
    adv = json.loads((HERE / 'adversarial.json').read_text(encoding='utf-8'))
    para = json.loads((HERE / 'paraphrases.json').read_text(encoding='utf-8'))
    adv_prompts = {c['prompt']: c['id'] for c in adv['cases']}

    cases = []
    idx = 0
    for prompt, goal in gold.items():
        if prompt in adv_prompts:
            cases.append({'id': adv_prompts[prompt], 'group': 'adversarial', 'prompt': prompt, 'intent': goal['intent']})
        else:
            idx += 1
            cases.append({'id': 'B%02d' % idx, 'group': 'bench_v2', 'prompt': prompt, 'intent': goal['intent']})
    for c in para['paraphrases']:
        cases.append({'id': c['id'], 'group': 'paraphrase', 'prompt': c['prompt'], 'intent': c['gold']['intent']})
    for c in para['checkpoint_cases']:
        cases.append({'id': c['id'], 'group': 'checkpoint', 'prompt': c['prompt'], 'intent': c['gold']['intent']})
    return cases


def assert_zero_leakage(train_path, cases):
    train_data = json.loads(Path(train_path).read_text(encoding='utf-8'))
    train_norm = {_fold(p): (cls, p) for cls, items in train_data.items() for p in items}
    leaks = [c['prompt'] for c in cases if _fold(c['prompt']) in train_norm]
    assert not leaks, 'Fuite train/test détectée : %r' % leaks
    return sum(len(v) for v in train_data.values()), {k: len(v) for k, v in train_data.items()}


def eval_nl_tagger(preds):
    targets_proper = {'atlas', 'borealis', 'ironclaw', 'codex', 'mistral'}
    targets_common = {'harness', 'modele', 'agent', 'route'}
    tp_p = fp_p = fn_p = 0
    tp_c = fp_c = fn_c = 0
    for row in preds:
        words = set(_fold(row['text']).replace("'", ' ').replace('?', '').replace('.', '').split())
        proper_pred = {_fold(x) for x in row['nl_tags']['proper_nouns']}
        common_pred = {_fold(x) for x in row['nl_tags']['common_nouns']}
        for w in words & targets_proper:
            if any(w in p or p in w for p in proper_pred):
                tp_p += 1
            else:
                fn_p += 1
            if w in common_pred:
                fp_c += 1
        for w in words & targets_common:
            if w in common_pred:
                tp_c += 1
            else:
                fn_c += 1
            if w in proper_pred:
                fp_p += 1
    return {
        'proper_nouns': {'tp': tp_p, 'fn': fn_p, 'fp_from_common': fp_p},
        'common_nouns': {'tp': tp_c, 'fn': fn_c, 'fp_from_proper': fp_p},
    }


def _top2(hypotheses):
    ordered = sorted(hypotheses.items(), key=lambda kv: (-kv[1], kv[0]))
    top1 = ordered[0] if ordered else ('other', 0.0)
    top2 = ordered[1] if len(ordered) > 1 else ('', 0.0)
    return top1[0], float(top1[1]), float(top2[1])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--bin', default='/tmp/coreml_filter')
    ap.add_argument('--train', default=str(HERE / 'intent_train.json'))
    ap.add_argument('--algos', nargs='+', default=['maxent', 'crf', 'static', 'elmo', 'bert'])
    ap.add_argument('--afm-json', default='/tmp/ns_afm.json')
    ap.add_argument('--threshold', type=float, default=0.75)
    ap.add_argument('--margin', type=float, default=0.30)
    ap.add_argument('--out', default='/tmp/coreml_eval.json')
    args = ap.parse_args()

    cases = load_test_cases()
    train_total, class_counts = assert_zero_leakage(args.train, cases)
    prompts = [c['prompt'] for c in cases]
    afm_goals = None
    if args.afm_json and Path(args.afm_json).is_file():
        afm_data = json.loads(Path(args.afm_json).read_text(encoding='utf-8'))
        afm_goals = afm_data['runs'][0]['goals']

    report = {
        'train_total': train_total,
        'class_counts': class_counts,
        'test_total': len(cases),
        'zero_leakage': True,
        'algos': {},
    }
    nl_tagger_summary = None

    for algo in args.algos:
        model_path = '/tmp/intent_%s.mlmodel' % algo
        tr = subprocess.run(
            [args.bin, 'train', '--algo', algo, '--train', args.train, '--out', model_path],
            capture_output=True, text=True, timeout=180,
        )
        if tr.returncode != 0:
            report['algos'][algo] = {'status': 'failed', 'error': (tr.stderr or tr.stdout).strip()[:400]}
            print(algo, 'TRAIN_FAILED:', report['algos'][algo]['error'])
            continue
        meta_line = next((ln for ln in reversed(tr.stdout.splitlines()) if ln.strip().startswith('{')), '')
        meta = json.loads(meta_line)
        pr = subprocess.run(
            [args.bin, 'predict', '--model', model_path],
            input=json.dumps(prompts, ensure_ascii=False),
            capture_output=True, text=True, timeout=120,
        )
        if pr.returncode != 0:
            report['algos'][algo] = {'status': 'predict_failed', 'meta': meta,
                                     'error': (pr.stderr or pr.stdout).strip()[:400]}
            print(algo, 'PREDICT_FAILED:', report['algos'][algo]['error'])
            continue
        pred_line = next((ln for ln in reversed(pr.stdout.splitlines()) if ln.strip().startswith('[')), '')
        preds = json.loads(pred_line)
        if nl_tagger_summary is None:
            nl_tagger_summary = eval_nl_tagger(preds)

        by_group = {}
        errors = []
        latencies = []
        disagreements = []
        dual_correct = 0
        for case, pred in zip(cases, preds):
            latencies.append(pred['predict_ms'])
            lbl, c1, c2 = _top2(pred['hypotheses'])
            ok = (lbl == case['intent'])
            g = by_group.setdefault(case['group'], [0, 0])
            g[1] += 1
            if ok:
                g[0] += 1
            else:
                errors.append({'id': case['id'], 'group': case['group'], 'expected': case['intent'],
                               'predicted': lbl, 'top1_conf': round(c1, 4), 'top2_conf': round(c2, 4),
                               'prompt': case['prompt']})
            if afm_goals and case['prompt'] in afm_goals:
                afm_int = afm_goals[case['prompt']]['intent']
                final_int = afm_int
                if afm_int != lbl:
                    disagreements.append({'id': case['id'], 'expected': case['intent'],
                                          'afm': afm_int, 'coreml': lbl, 'conf': round(c1, 4),
                                          'margin': round(c1 - c2, 4)})
                    if c1 >= args.threshold and (c1 - c2) >= args.margin:
                        final_int = lbl
                if final_int == case['intent']:
                    dual_correct += 1

        passed = sum(v[0] for v in by_group.values())
        entry = {
            'status': 'ok',
            'train_s': meta['train_s'],
            'size_kb': round(meta['size_bytes'] / 1024.0, 1),
            'median_ms': round(statistics.median(latencies), 3),
            'max_ms': round(max(latencies), 3),
            'accuracy': '%d/%d' % (passed, len(cases)),
            'accuracy_pct': round(100.0 * passed / len(cases), 1),
            'by_group': {k: '%d/%d' % (v[0], v[1]) for k, v in by_group.items()},
            'errors': errors,
        }
        if afm_goals:
            entry['dual_check_with_afm'] = {
                'covered': sum(1 for c in cases if c['prompt'] in afm_goals),
                'dual_correct': dual_correct,
                'disagreements': disagreements,
            }
        report['algos'][algo] = entry
        print('%s: %s (%.1f%%) train=%.2fs size=%.1fKB med=%.2fms by_group=%s errors=%d' % (
            algo, entry['accuracy'], entry['accuracy_pct'], entry['train_s'], entry['size_kb'],
            entry['median_ms'], entry['by_group'], len(errors)))

    report['nl_tagger'] = nl_tagger_summary
    Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print('nl_tagger:', nl_tagger_summary)
    print('wrote:', args.out)


if __name__ == '__main__':
    main()
