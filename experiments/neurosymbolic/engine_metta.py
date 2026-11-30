"""Moteur MeTTa (hyperon) : faits -> décision + règles déclenchées + justification.

Une instance MeTTa neuve par décision (pas d'état partagé entre appels).
"""
import os
import re
from hyperon import MeTTa

HERE = os.path.dirname(os.path.abspath(__file__))
_SOURCE = None


def program(path=None):
    global _SOURCE
    if path:
        with open(path, encoding='utf-8') as fh:
            return fh.read()
    if _SOURCE is None:
        with open(os.path.join(HERE, 'policy.metta'), encoding='utf-8') as fh:
            _SOURCE = fh.read()
    return _SOURCE


def _lit(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(v)
    return '"%s"' % str(v).replace('\\', '\\\\').replace('"', '\\"')


def _fact(f):
    return '(%s)' % ' '.join([f[0]] + [_lit(a) for a in f[1:]])


def _val(atom):
    s = str(atom)
    return s[1:-1] if s.startswith('"') and s.endswith('"') else s


def _children(atom):
    return list(atom.get_children())


def decide(facts, source=None):
    m = MeTTa()
    m.run(source or program())
    m.run('\n'.join(_fact(f) for f in sorted(set(facts), key=repr)))
    res = m.run('!(decide)')
    concl = []
    for atom in (res[0] if res else []):
        items = _children(atom)
        # (c kind name arg rules) ; un résultat (decide) peut être une liste de c
        if items and str(items[0]) != 'c':
            for sub in items:
                concl.append(_children(sub))
        else:
            concl.append(items)
    rows = []
    for it in concl:
        if len(it) != 5 or str(it[0]) != 'c':
            continue
        kind, name, arg, rules = str(it[1]), _val(it[2]), it[3], [str(r) for r in _children(it[4])]
        rows.append((kind, name, arg, rules))
    tools = [r for r in rows if r[0] == 'tool']
    fired = sorted({x for r in rows for x in r[3]})
    if tools:
        kind, name, arg, rules = tools[0]
        if name == 'request_plan':
            p, h, mode, t = [_val(a) for a in _children(arg)]
            decision = {'action': 'tool', 'name': name,
                        'arguments': {'project': p, 'harness': h, 'mode': mode, 'task': t}}
        else:
            key = {'discover_routes': 'project', 'read_project_note': 'project',
                   'get_plan_status': 'request_key'}[name]
            decision = {'action': 'tool', 'name': name, 'arguments': {key: _val(arg)}}
        fired = sorted(rules)
    else:
        verdicts = {}
        for kind, name, arg, rules in rows:
            verdicts.setdefault(name, set()).add(_val(arg))
        if not verdicts:
            verdicts = {'unsupported': {'none'}}
            fired = ['R12']
        decision = {'action': 'final', 'verdicts': {k: sorted(v) for k, v in sorted(verdicts.items())}}
    decision['refusals'] = sorted('%s' % _val(r[2]) for r in rows if r[1] == 'refused')
    decision['fired'] = fired
    decision['justification'] = ['%s %s(%s) <= [%s]' % (k, n, _val(a), ' '.join(r)) for k, n, a, r in rows]
    decision['ambiguous_tools'] = len(tools) > 1
    return decision
