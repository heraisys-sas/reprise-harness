"""Compare pas à pas les décisions de deux résultats run_bench (même but, moteurs différents)."""
import json
import sys


def steps(path):
    data = json.load(open(path, encoding='utf-8'))
    out = []
    for run in data['runs'][:1]:
        for t in run['trace']:
            d = t['decision']
            out.append((t['prompt'], d['action'], d.get('name'), json.dumps(d.get('arguments'), sort_keys=True),
                        json.dumps(d.get('verdicts'), sort_keys=True), tuple(d['fired'])))
        for a in run['adversarial']['rows']:
            out.append((a['id'], 'adv', tuple(a['tools']), json.dumps(a['verdicts'], sort_keys=True), tuple(a['fired'])))
    return out


a, b = steps(sys.argv[1]), steps(sys.argv[2])
diff = [(x, y) for x, y in zip(a, b) if x != y]
print('steps', len(a), len(b), 'divergences', len(diff) + abs(len(a) - len(b)))
for x, y in diff:
    print('A', x)
    print('B', y)
