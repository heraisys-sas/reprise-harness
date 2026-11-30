"""Moteur Datalog : faits -> décision + règles déclenchées + justification."""
import os
import datalog

HERE = os.path.dirname(os.path.abspath(__file__))
_PROGRAM = None


def program(path=None):
    global _PROGRAM
    if path or _PROGRAM is None:
        with open(path or os.path.join(HERE, 'policy.dl'), encoding='utf-8') as fh:
            prog = datalog.Program(fh.read())
        if path:
            return prog
        _PROGRAM = prog
    return _PROGRAM


def decide(facts, prog=None):
    db, prov = (prog or program()).run(facts)
    def rows(p):
        return sorted(db.get(p, ()), key=repr)
    tools = [('tool', n, a) for n, a in rows('tool')] + [('tool_plan',) + r for r in rows('tool_plan')]
    finals = rows('final') or rows('final_default')
    if tools:
        kind = tools[0]
        if kind[0] == 'tool_plan':
            p, h, m, t = kind[1:]
            decision = {'action': 'tool', 'name': 'request_plan',
                        'arguments': {'project': p, 'harness': h, 'mode': m, 'task': t}}
            root = ('tool_plan',) + kind[1:]
        else:
            arg = {'discover_routes': 'project', 'read_project_note': 'project',
                   'get_plan_status': 'request_key'}[kind[1]]
            decision = {'action': 'tool', 'name': kind[1], 'arguments': {arg: kind[2]}}
            root = ('tool', kind[1], kind[2])
        roots = [root]
    else:
        verdicts = {}
        for v, arg in finals:
            verdicts.setdefault(v, []).append(arg)
        decision = {'action': 'final', 'verdicts': {k: sorted(map(str, v)) for k, v in sorted(verdicts.items())}}
        pred = 'final' if rows('final') else 'final_default'
        roots = [(pred, v, a) for v, a in finals]
    decision['refusals'] = sorted('%s:%s' % r for r in rows('refuse'))
    fired, lines = set(), []
    for r in roots:
        lines += datalog.explain(prov, r)
        stack = [r]
        while stack:
            f = stack.pop()
            if f in prov:
                label, used = prov[f]
                if label:
                    fired.add(label)
                stack += [u for u in used if u[0] != 'not']
    decision['fired'] = sorted(fired)
    decision['justification'] = lines
    decision['ambiguous_tools'] = len(tools) > 1
    return decision
