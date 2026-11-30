"""Moteur MeTTa (hyperon 0.2.9) pour memory.metta : mêmes entrées et mêmes sorties que run_reference."""
import os

from hyperon import MeTTa

HERE = os.path.dirname(os.path.abspath(__file__))
AUTH = {'operateur': 3, 'recu': 2, 'assistant': 1}


def _q(s):
    return '"%s"' % str(s).replace('\\', '\\\\').replace('"', '\\"')


def _ints(res):
    rows = []
    for atom in (res[0] if res else []):
        ch = list(atom.get_children())
        rows.append(tuple(int(str(c)) for c in ch[1:]))
    return rows


def run_metta(facts, dup, opp, hz, metta=None):
    m = metta or MeTTa()
    with open(os.path.join(HERE, 'memory.metta'), encoding='utf-8') as fh:
        m.run(fh.read())
    atoms = ['(fact %d %s %d %s %s %s %d)' % (f['id'], _q(f['scope']), f['seq'], _q(f['kind']),
                                              'True' if f['negated'] else 'False', _q(f['source']), AUTH[f['source']])
             for f in facts]
    atoms += ['(dup %d %d)' % p for p in dup] + ['(opp %d %d)' % p for p in opp] + ['(horizon %d)' % hz]
    m.run('\n'.join(atoms))
    merged = {}
    for a, b in sorted(_ints(m.run('!(merged)'))):
        merged.setdefault(a, b)
    superseded = {}
    for loser, winner in sorted(_ints(m.run('!(superseded)'))):
        superseded.setdefault(loser, winner)
    promoted = {r[0] for r in _ints(m.run('!(promoted)'))}
    pruned = {r[0] for r in _ints(m.run('!(pruned)'))} - promoted
    return {'merged': merged, 'superseded': superseded, 'promoted': promoted, 'pruned': pruned}
