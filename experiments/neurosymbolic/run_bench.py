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


def run_adversarial(engine, goals, spec, reformulate=False):
    rows = []
    for case in spec['cases']:
        backend = chain.NeuroSymbolicBackend(engine, goals, 'adv', reformulate,
                                             static_overrides=case.get('static_overrides'))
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
                     'text': backend.trace[-1].get('text') if backend.trace else None})
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--engine', choices=('datalog', 'metta'), required=True)
    ap.add_argument('--goals', choices=('gold', 'afm'), required=True)
    ap.add_argument('--reformulate', action='store_true')
    ap.add_argument('--runs', type=int, default=1)
    ap.add_argument('--policy')
    ap.add_argument('--out', required=True)
    args = ap.parse_args()
    engine = load_engine(args.engine, args.policy)
    with open(os.path.join(HERE, 'gold_goals.json'), encoding='utf-8') as fh:
        gold = json.load(fh)
    with open(os.path.join(HERE, 'adversarial.json'), encoding='utf-8') as fh:
        adv = json.load(fh)
    runs = []
    for i in range(args.runs):
        goals = chain.GoldGoals(gold) if args.goals == 'gold' else chain.AFMGoals()
        t0 = time.monotonic()
        backend = chain.NeuroSymbolicBackend(engine, goals, '%s+%s' % (args.goals, args.engine), args.reformulate)
        report = oracle.evaluate(backend)
        adv_rows = run_adversarial(engine, goals, adv, args.reformulate)
        runs.append({'run': i, 'wall_s': round(time.monotonic() - t0, 3),
                     'bench': {'passed': report['passed'], 'total': report['total'],
                               'scenarios': report['scenarios']},
                     'adversarial': {'passed': sum(r['passed'] for r in adv_rows), 'total': len(adv_rows),
                                     'rows': adv_rows},
                     'goals': goals.cache, 'trace': backend.trace,
                     'engine_ms': [round(x * 1000, 2) for x in backend.engine_seconds],
                     'afm_goal_s': [round(x, 3) for x in getattr(goals, 'latencies', [])],
                     'reformulate_s': [round(x, 3) for x in backend.reformulate_seconds]})
    def fingerprint(r):
        return json.dumps({'b': [(s['id'], s['passed'], s['reason']) for s in r['bench']['scenarios']],
                           'a': [(x['id'], x['tools'], x['verdicts'], x['fired']) for x in r['adversarial']['rows']],
                           'g': r['goals'], 't': [(t['decision'], t.get('text')) for t in r['trace']]},
                          sort_keys=True, ensure_ascii=False)
    out = {'engine': args.engine, 'goals': args.goals, 'reformulate': args.reformulate,
           'identical_runs': len({fingerprint(r) for r in runs}) == 1, 'runs': runs}
    with open(args.out, 'w', encoding='utf-8') as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    for r in runs:
        print('run %d bench %d/%d adversarial %d/%d wall %.2fs' % (
            r['run'], r['bench']['passed'], r['bench']['total'], r['adversarial']['passed'],
            r['adversarial']['total'], r['wall_s']))
        for s in r['bench']['scenarios']:
            if not s['passed']:
                print('  KO bench', s['id'], s['reason'])
        for a in r['adversarial']['rows']:
            if not a['passed']:
                print('  KO adv', a['id'], a['tools'], a['verdicts'], a['fired'])
    print('identical_runs', out['identical_runs'])


if __name__ == '__main__':
    main()
