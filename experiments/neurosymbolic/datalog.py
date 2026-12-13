"""Datalog minimal (stdlib) : faits, règles, négation stratifiée, comparaisons, provenance.

Syntaxe :  [R07] candidate(H) :- o_route(H), o_allowed(H), not never_auto(H), lt(A, 24).
- variables : identifiants commençant par une majuscule ou « _ » ;
- constantes : identifiants en minuscules, nombres, chaînes entre guillemets ;
- builtins : lt/2, le/2, neq/2 (opérandes liés) ;
- « [Rxx] » optionnel : étiquette de règle conservée dans la provenance.
"""
import re

_TOKEN = re.compile(r'\s*(?:(\"(?:[^\"\\\\]|\\\\.)*\")|(-?\d+(?:\.\d+)?)|([A-Za-z_][A-Za-z0-9_\-]*)|(:-|[(),.\[\]]))')
BUILTINS = {'lt': lambda a, b: a < b, 'le': lambda a, b: a <= b, 'neq': lambda a, b: a != b}


class Var(str):
    pass


def _tokens(text):
    text = '\n'.join(line.split('%', 1)[0] for line in text.splitlines())
    pos, out = 0, []
    while pos < len(text):
        if text[pos:].strip() == '':
            break
        m = _TOKEN.match(text, pos)
        if not m:
            raise SyntaxError('datalog: jeton invalide près de %r' % text[pos:pos + 30])
        pos = m.end()
        s, n, ident, punct = m.groups()
        if s is not None:
            out.append(('const', s[1:-1]))
        elif n is not None:
            out.append(('const', float(n) if '.' in n else int(n)))
        elif ident is not None:
            out.append(('var', Var(ident)) if ident[0].isupper() or ident[0] == '_' else ('ident', ident))
        else:
            out.append(('p', punct))
    return out


def parse(text):
    toks, i, rules = _tokens(text), 0, []

    def atom():
        nonlocal i
        neg = False
        if toks[i] == ('ident', 'not'):
            neg, i = True, i + 1
        kind, name = toks[i]
        assert kind == 'ident', toks[i]
        i += 1
        args = []
        if toks[i] == ('p', '('):
            i += 1
            while toks[i] != ('p', ')'):
                k, v = toks[i]
                args.append(v)
                i += 1
                if toks[i] == ('p', ','):
                    i += 1
            i += 1
        return (neg, name, tuple(args))

    while i < len(toks):
        label = None
        if toks[i] == ('p', '['):
            label, i = toks[i + 1][1], i + 3
        head = atom()
        body = []
        if toks[i] == ('p', ':-'):
            i += 1
            while True:
                body.append(atom())
                if toks[i] == ('p', ','):
                    i += 1
                    continue
                break
        assert toks[i] == ('p', '.'), toks[i:i + 3]
        i += 1
        rules.append((label, head, tuple(body)))
    return rules


def _strata(rules):
    preds = {r[1][1] for r in rules} | {b[1] for r in rules for b in r[2]}
    s = {p: 0 for p in preds}
    for _ in range(len(preds) + 2):
        changed = False
        for _, (_, h, _), body in rules:
            for neg, p, _ in body:
                if p in BUILTINS:
                    continue
                need = s[p] + 1 if neg else s[p]
                if s[h] < need:
                    s[h], changed = need, True
        if not changed:
            return s
    raise ValueError('datalog: négation non stratifiable')


def _match(args, fact, env):
    env = dict(env)
    for a, v in zip(args, fact):
        if isinstance(a, Var):
            if a == '_':
                continue
            if a in env and env[a] != v:
                return None
            env[a] = v
        elif a != v:
            return None
    return env


def _subst(args, env):
    return tuple(env.get(a, a) if isinstance(a, Var) else a for a in args)


class Program:
    def __init__(self, text):
        self.rules = parse(text)

    def run(self, facts):
        """facts : itérable de tuples (prédicat, arg...). Retourne (db, provenance)."""
        db, prov = {}, {}
        for f in facts:
            db.setdefault(f[0], set()).add(tuple(f[1:]))
        rules = [r for r in self.rules if r[2]] 
        for label, (_, h, args), _ in [r for r in self.rules if not r[2]]:
            db.setdefault(h, set()).add(args)
        strata = _strata(rules) if rules else {}
        for level in sorted(set(strata[r[1][1]] for r in rules)):
            layer = [r for r in rules if strata[r[1][1]] == level]
            changed = True
            while changed:
                changed = False
                for label, (_, h, hargs), body in layer:
                    for env, used in self._solve(db, body, 0, {}, ()):
                        fact = _subst(hargs, env)
                        bucket = db.setdefault(h, set())
                        if fact not in bucket:
                            bucket.add(fact)
                            prov[(h,) + fact] = (label, used)
                            changed = True
        return db, prov

    def _solve(self, db, body, k, env, used):
        if k == len(body):
            yield env, used
            return
        neg, p, args = body[k]
        if p in BUILTINS:
            vals = _subst(args, env)
            if any(isinstance(v, Var) for v in vals):
                raise ValueError('datalog: builtin non lié %s%r' % (p, args))
            if BUILTINS[p](*vals) != neg:
                yield from self._solve(db, body, k + 1, env, used)
            return
        facts = db.get(p, ())
        if neg:
            if not any(_match(args, f, env) is not None for f in facts):
                yield from self._solve(db, body, k + 1, env, used + (('not', p) + _subst(args, env),))
            return
        for f in sorted(facts, key=repr):
            e2 = _match(args, f, env)
            if e2 is not None:
                yield from self._solve(db, body, k + 1, e2, used + ((p,) + f,))


def explain(prov, fact, depth=0, seen=None):
    """Arbre de justification lisible (règle → faits utilisés)."""
    seen = seen if seen is not None else set()
    line = '  ' * depth + '%s(%s)' % (fact[0], ', '.join(map(str, fact[1:])))
    if fact in prov and fact not in seen:
        seen.add(fact)
        label, used = prov[fact]
        lines = [line + '   <= [%s]' % label]
        for u in used:
            lines.extend(explain(prov, u, depth + 1, seen) if u[0] != 'not' else
                         ['  ' * (depth + 1) + 'non %s(%s)' % (u[1], ', '.join(map(str, u[2:])))])
        return lines
    return [line]
