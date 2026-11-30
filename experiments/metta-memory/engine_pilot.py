"""Bras (e) : AFM exposé à MeTTa comme atomes ancrés (hyperon 0.2.9, OperationAtom)."""
import os

from hyperon import MeTTa, OperationAtom

import memory_rules as R
import microq as Q
from engine_metta import run_metta

HERE = os.path.dirname(os.path.abspath(__file__))
BATCH = 250


def drive_metta(units, scope, afm):
    m = MeTTa()
    by_seq = {u[0]: u for u in units}
    classified = {}

    def afm_classify(seq):
        u = by_seq[int(seq)]
        classified[u[0]] = Q.classify(afm, u[2])
        return None  # la réponse est stockée avec sa provenance (seq) ; MeTTa reçoit ()

    facts_by_id = {}

    def afm_contradicts(a, b):
        return Q.contradicts(afm, facts_by_id[int(a)]['statement'], facts_by_id[int(b)]['statement'])

    with open(os.path.join(HERE, 'memory_pilot.metta'), encoding='utf-8') as fh:
        pilot = fh.read()

    def fresh():
        inst = MeTTa()
        inst.register_atom('afm-classify', OperationAtom('afm-classify', afm_classify, ['Number', 'Atom'], unwrap=True))
        inst.register_atom('afm-contradicts', OperationAtom('afm-contradicts', afm_contradicts,
                                                            ['Number', 'Number', 'Bool'], unwrap=True))
        inst.run(pilot)
        return inst

    # hyperon 0.2.9 : panique Rust non rattrapable (hyperon-space/src/index/trie.rs:179, unwrap sur None)
    # au-delà de ~730 atomes (unit ...) interrogés par match dans un même espace (mesuré sur une session réelle).
    # Contournement : un espace par lot de BATCH tours ; la règle est locale à un tour, le résultat est identique.
    for start in range(0, len(units), BATCH):
        part = fresh()
        part.run('\n'.join('(unit %d "%s" %d %s)' % (u[0], u[1], len(u[2].strip()),
                                                        'True' if u[2].strip().lower() in Q.ACKS else 'False')
                             for u in units[start:start + BATCH]))
        part.run('!(ask $u)')
    m = fresh()
    facts = []
    for u in units:
        if u[0] in classified:
            facts += Q.facts_from(classified[u[0]], u, scope, len(facts) + 1)
    facts_by_id.update({f['id']: f for f in facts})
    dup, cand = Q.lexical_opp_candidates(facts)
    m.run('\n'.join('(cand %d %d)' % p for p in cand))
    m.run('!(confirm)')
    opp = sorted(tuple(int(str(c)) for c in list(a.get_children())[1:])
                 for a in m.run('!(match &self (opp $a $b) (opp $a $b))')[0])
    return facts, dup, opp, run_metta(facts, dup, opp, R.horizon(facts))
