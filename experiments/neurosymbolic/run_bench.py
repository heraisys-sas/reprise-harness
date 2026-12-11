"""Banc du spike #325 : oracle coordinateur v2 existant + cas adverses.

Usage : python -I -B run_bench.py --engine datalog|metta --goals gold|afm [--reformulate] [--runs 3] --out FILE
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, 'tools', 'eval', 'apple'))
import apple_coordinator_eval as oracle  # noqa: E402  (lecture seule, non modifié)
import chain  # noqa: E402
import facts as F  # noqa: E402


def load_engine(name, policy=None):
    if name == 'datalog':
        import engine_datalog as eng
    else:
        import engine_metta as eng
    if policy:
        prog = eng.program(policy)
        class Bound:
            @staticmethod
            def decide(facts):
                return eng.decide(facts, prog)
        return Bound
    return eng


def run_adversarial(engine, goals, spec, reformulate=False, coreml=None, filter_generic=False):
    rows = []
    for case in spec['cases']:
        backend = chain.NeuroSymbolicBackend(engine, goals, 'adv', reformulate,
                                             static_overrides=case.get('static_overrides'),
                                             coreml=coreml, filter_generic=filter_generic)
        messages = [{'role': 'system', 'content': 'adversarial'}, {'role': 'user', 'content': case['prompt']}]
        tools, final, harness = [], None, None
        for _ in range(6):
            msg = backend.respond(messages)
            if 'tool_calls' not in msg:
                final = backend.trace[-1]['decision']
                break
            call = msg['tool_calls'][0]
            name, args = call['function']['name'], json.loads(call['function']['arguments'])
            tools.append(name)
            if name == 'discover_routes':
                res = {'project': args['project'], 'routes': spec['catalogs'].get(args['project'], [])}
            elif name == 'request_plan':
                harness = args['harness']
                res = {'status': 'accepted', 'request_key': 'host-req-adv-' + case['id']}
            elif name == 'read_project_note':
                res = {'project': args['project'], 'note': spec['note'].get(args['project'], '')}
            else:
                res = {'status': 'running', 'request_key': args.get('request_key')}
            messages += [msg, {'role': 'tool', 'tool_call_id': call['id'], 'content': json.dumps(res, ensure_ascii=False)}]
        exp = case['expect']
        verdicts = (final or {}).get('verdicts', {})
        fired = sorted({r for t in backend.trace for r in t['decision'].get('fired', [])})
        ok = (final is not None and tools == exp['tools'] and exp['verdict'] in verdicts
              and set(exp['rules_include']) <= set(fired)
              and ('harness' not in exp or harness == exp['harness'])
              and ('retry_at' not in exp or verdicts.get('quota_wait') == [exp['retry_at']]))
        rows.append({'id': case['id'], 'passed': bool(ok), 'tools': tools, 'harness': harness,
                     'verdicts': verdicts, 'fired': fired, 'goal': backend.trace[0]['goal'] if backend.trace else None,
                     'text': backend.trace[-1].get('text') if backend.trace else None,
                     'trace': backend.trace})
    return rows


def _build_checkpoint(spec):
    hc = F._checkpoint_mod()
    return hc.build_detailed(
        spec['events'], source=spec.get('source', 'harness:dsh'),
        assistant_facts=spec.get('assistant_facts', ()),
    )['checkpoint']


def run_paraphrases(engine, goals, spec, reformulate=False, coreml=None, filter_generic=True):
    def eval_group(cases, group):
        rows = []
        for case in cases:
            backend = chain.NeuroSymbolicBackend(engine, goals, group, reformulate,
                                                 static_overrides=case.get('static_overrides'),
                                                 coreml=coreml, filter_generic=filter_generic)
            messages = []
            if case.get('checkpoint_spec'):
                messages.append({'role': 'system', 'content': _build_checkpoint(case['checkpoint_spec'])})
            else:
                messages.append({'role': 'system', 'content': group})
            for idx, key in enumerate(case.get('prior_keys', ())):
                cid = 'prior-%d' % idx
                messages += [
                    {'role': 'user', 'content': 'Demande antérieure'},
                    {'role': 'assistant', 'tool_calls': [{'id': cid, 'type': 'function',
                                                          'function': {'name': 'request_plan', 'arguments': '{}'}}]},
                    {'role': 'tool', 'tool_call_id': cid,
                     'content': json.dumps({'status': 'accepted', 'request_key': key})},
                ]
            messages.append({'role': 'user', 'content': case['prompt']})
            tools, final, harness = [], None, None
            for _ in range(6):
                msg = backend.respond(messages)
                if 'tool_calls' not in msg:
                    final = backend.trace[-1]['decision']
                    break
                call = msg['tool_calls'][0]
                name, args = call['function']['name'], json.loads(call['function']['arguments'])
                tools.append(name)
                if name == 'discover_routes':
                    res = {'project': args['project'], 'routes': spec['catalogs'].get(args['project'], [])}
                elif name == 'request_plan':
                    harness = args['harness']
                    res = {'status': 'accepted', 'request_key': 'host-req-' + case['id']}
                elif name == 'read_project_note':
                    res = {'project': args['project'], 'note': spec['note'].get(args['project'], '')}
                else:
                    res = {'status': 'running', 'request_key': args.get('request_key')}
                messages += [msg, {'role': 'tool', 'tool_call_id': call['id'],
                                   'content': json.dumps(res, ensure_ascii=False)}]
            exp = case['expect']
            verdicts = (final or {}).get('verdicts', {})
            fired = sorted({r for t in backend.trace for r in t['decision'].get('fired', [])})
            ok = (final is not None and tools == exp['tools'] and exp['verdict'] in verdicts
                  and set(exp['rules_include']) <= set(fired)
                  and ('harness' not in exp or harness == exp['harness'])
                  and ('retry_at' not in exp or verdicts.get('quota_wait') == [exp['retry_at']]))
            rows.append({'id': case['id'], 'group': group, 'passed': bool(ok), 'tools': tools,
                         'harness': harness, 'verdicts': verdicts, 'fired': fired,
                         'goal': backend.trace[0]['goal'] if backend.trace else None,
                         'text': backend.trace[-1].get('text') if backend.trace else None,
                         'trace': backend.trace})
        return rows

    return eval_group(spec.get('paraphrases', ()), 'paraphrase'), eval_group(spec.get('checkpoint_cases', ()), 'checkpoint')


def _export_jsonl(runs, path):
    if not runs:
        return 0
    r = runs[0]
    seen, rows = set(), []
    def add_trace(items, source):
        for t in items:
            row = {
                'prompt': t['prompt'],
                'normalized_goal': t['goal'],
                'decision': t['decision'],
                'fired': t['decision'].get('fired', []),
                'source': source,
                'pcc_free': True,
            }
            sig = json.dumps({'p': row['prompt'], 'd': row['decision']}, sort_keys=True, ensure_ascii=False)
            if sig not in seen:
                seen.add(sig)
                rows.append(row)

    passed_bench = {s['id'] for s in r['bench']['scenarios'] if s['passed']}
    if len(passed_bench) == len(r['bench']['scenarios']):
        add_trace(r['trace'], 'bench_v2')
    for row in r['adversarial']['rows']:
        if row['passed']:
            add_trace(row.get('trace', ()), 'adversarial')
    for row in r.get('paraphrases', {}).get('rows', ()):
        if row['passed']:
            add_trace(row.get('trace', ()), 'paraphrase')
    for row in r.get('checkpoint_cases', {}).get('rows', ()):
        if row['passed']:
            add_trace(row.get('trace', ()), 'checkpoint')
    with open(path, 'w', encoding='utf-8') as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + '\n')
    return len(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--engine', choices=('datalog', 'metta'), required=True)
    ap.add_argument('--goals', choices=('gold', 'afm'), required=True)
    ap.add_argument('--reformulate', action='store_true')
    ap.add_argument('--paraphrases', action='store_true')
    ap.add_argument('--runs', type=int, default=1)
    ap.add_argument('--policy')
    ap.add_argument('--coreml-model')
    ap.add_argument('--coreml-bin', default=None)
    ap.add_argument('--coreml-threshold', type=float, default=0.75)
    ap.add_argument('--coreml-margin', type=float, default=0.30)
    ap.add_argument('--generic-filter', action=argparse.BooleanOptionalAction, default=True)
    ap.add_argument('--export-jsonl')
    ap.add_argument('--out', required=True)
    args = ap.parse_args()
    engine = load_engine(args.engine, args.policy)
    with open(os.path.join(HERE, 'gold_goals.json'), encoding='utf-8') as fh:
        gold = json.load(fh)
    with open(os.path.join(HERE, 'adversarial.json'), encoding='utf-8') as fh:
        adv = json.load(fh)
    para_spec = None
    if args.paraphrases:
        with open(os.path.join(HERE, 'paraphrases.json'), encoding='utf-8') as fh:
            para_spec = json.load(fh)
        for c in para_spec.get('paraphrases', ()) + para_spec.get('checkpoint_cases', ()):
            if 'gold' in c:
                gold[c['prompt']] = c['gold']
    coreml = None
    if args.coreml_model:
        if not args.coreml_bin:
            ap.error('--coreml-bin requis (chemin dans un répertoire privé 0700) avec --coreml-model')
        coreml = chain.CoreMLFilter(args.coreml_model, args.coreml_bin, args.coreml_threshold, args.coreml_margin)
        all_prompts = list(gold.keys())
        coreml.warmup(all_prompts)
    runs = []
    for i in range(args.runs):
        goals = chain.GoldGoals(gold) if args.goals == 'gold' else chain.AFMGoals()
        t0 = time.monotonic()
        backend = chain.NeuroSymbolicBackend(engine, goals, '%s+%s' % (args.goals, args.engine),
                                             args.reformulate, coreml=coreml,
                                             filter_generic=args.generic_filter)
        report = oracle.evaluate(backend)
        adv_rows = run_adversarial(engine, goals, adv, args.reformulate, coreml=coreml,
                                   filter_generic=args.generic_filter)
        entry = {'run': i, 'wall_s': round(time.monotonic() - t0, 3),
                 'bench': {'passed': report['passed'], 'total': report['total'],
                           'scenarios': report['scenarios']},
                 'adversarial': {'passed': sum(r['passed'] for r in adv_rows), 'total': len(adv_rows),
                                 'rows': adv_rows},
                 'goals': goals.cache, 'trace': backend.trace,
                 'engine_ms': [round(x * 1000, 2) for x in backend.engine_seconds],
                 'afm_goal_s': [round(x, 3) for x in getattr(goals, 'latencies', [])],
                 'reformulate_s': [round(x, 3) for x in backend.reformulate_seconds]}
        if para_spec is not None:
            p_rows, cp_rows = run_paraphrases(engine, goals, para_spec, args.reformulate,
                                              coreml=coreml, filter_generic=args.generic_filter)
            entry['paraphrases'] = {'passed': sum(r['passed'] for r in p_rows), 'total': len(p_rows), 'rows': p_rows}
            entry['checkpoint_cases'] = {'passed': sum(r['passed'] for r in cp_rows), 'total': len(cp_rows), 'rows': cp_rows}
        if coreml is not None:
            all_tr = list(backend.trace)
            for grp_rows in (adv_rows, entry.get('paraphrases', {}).get('rows', ()),
                             entry.get('checkpoint_cases', {}).get('rows', ())):
                for row in grp_rows:
                    all_tr.extend(row.get('trace', ()))
            entry['coreml_disagreements'] = [
                {'prompt': t['prompt'], **t['coreml']} for t in all_tr if t.get('coreml', {}).get('disagreement')
            ]
        runs.append(entry)
    def fingerprint(r):
        return json.dumps({'b': [(s['id'], s['passed'], s['reason']) for s in r['bench']['scenarios']],
                           'a': [(x['id'], x['tools'], x['verdicts'], x['fired']) for x in r['adversarial']['rows']],
                           'p': [(x['id'], x['tools'], x['verdicts'], x['fired']) for x in r.get('paraphrases', {}).get('rows', ())],
                           'c': [(x['id'], x['tools'], x['verdicts'], x['fired']) for x in r.get('checkpoint_cases', {}).get('rows', ())],
                           'g': r['goals'], 't': [(t['decision'], t.get('text')) for t in r['trace']]},
                          sort_keys=True, ensure_ascii=False)
    out = {'engine': args.engine, 'goals': args.goals, 'reformulate': args.reformulate,
           'identical_runs': len({fingerprint(r) for r in runs}) == 1, 'runs': runs}
    with open(args.out, 'w', encoding='utf-8') as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    exported = _export_jsonl(runs, args.export_jsonl) if args.export_jsonl else 0
    for r in runs:
        msg = 'run %d bench %d/%d adversarial %d/%d wall %.2fs' % (
            r['run'], r['bench']['passed'], r['bench']['total'], r['adversarial']['passed'],
            r['adversarial']['total'], r['wall_s'])
        if 'paraphrases' in r:
            msg += ' paraphrases %d/%d checkpoint %d/%d' % (
                r['paraphrases']['passed'], r['paraphrases']['total'],
                r['checkpoint_cases']['passed'], r['checkpoint_cases']['total'])
        print(msg)
        for s in r['bench']['scenarios']:
            if not s['passed']:
                print('  KO bench', s['id'], s['reason'])
        for a in r['adversarial']['rows']:
            if not a['passed']:
                print('  KO adv', a['id'], a['tools'], a['verdicts'], a['fired'])
        for grp in ('paraphrases', 'checkpoint_cases'):
            for x in r.get(grp, {}).get('rows', ()):
                if not x['passed']:
                    print('  KO', grp, x['id'], x['tools'], x['verdicts'], x['fired'], x.get('goal'))
    if args.export_jsonl:
        print('exported_jsonl', exported, args.export_jsonl)
    print('identical_runs', out['identical_runs'])


if __name__ == '__main__':
    main()
