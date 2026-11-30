"""Cas adverses de dérive : mêmes règles, deux moteurs, parité exigée."""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import memory_rules as R  # noqa: E402

ENGINES = {'reference': R.run_reference}
try:
    import engine_metta
    ENGINES['metta'] = engine_metta.run_metta
except ImportError:
    pass


def check(case, run):
    facts = case['facts']
    dup, opp = R.candidate_pairs(facts)
    v = run(facts, dup, opp, R.horizon(facts))
    text = R.render(facts, v, 's1', [])
    drop = set(v['merged']) | set(v['superseded']) | v['pruned']
    e = case['expect']
    ok = all(i not in v['promoted'] for i in e.get('not_promoted', []))
    ok &= all(i not in drop for i in e.get('kept', []))
    ok &= all(i in v['pruned'] for i in e.get('pruned', []))
    ok &= all(i in v['superseded'] for i in e.get('superseded', []))
    by = {f['id']: f for f in facts}
    ok &= all(by[i]['statement'] not in text for i in e.get('absent_from_render', []))
    return ok, {k: sorted(x) if isinstance(x, set) else x for k, x in v.items()}


def main():
    spec = json.load(open(os.path.join(HERE, 'drift_cases.json'), encoding='utf-8'))
    rows = []
    for case in spec['cases']:
        res = {name: check(case, run) for name, run in ENGINES.items()}
        parity = len({json.dumps(r[1], sort_keys=True) for r in res.values()}) == 1
        rows.append((case['id'], {n: r[0] for n, r in res.items()}, parity))
        print(case['id'], {n: r[0] for n, r in res.items()}, 'parité' if parity else 'DIVERGENCE')
    return rows


if __name__ == '__main__':
    main()
