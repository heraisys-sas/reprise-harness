"""Moteur de politique Datalog (stdlib) de Reprise (#325) — mode ombre uniquement.

Repris du spike experiments/neurosymbolic/datalog.py, durci pour l'intégration :
- erreurs explicites (PolicyError), jamais d'assert ;
- au chargement : syntaxe, arité constante par prédicat, sûreté des règles
  (variables de tête et de négation liées, builtins liés à gauche),
  stratification de la négation vérifiée ;
- à l'exécution : bornes sur le nombre de faits, d'itérations et le temps
  (PolicyLimitExceeded), comparaisons de types incompatibles refusées ;
- arbre de preuve sérialisable JSON (proof_tree), en plus du rendu texte.

Syntaxe :  [R07] candidate(H) :- o_route(H), o_allowed(H), not never_auto(H), lt(A, 24).
- variables : identifiants commençant par une majuscule ou « _ » (« _ » seul = joker) ;
- constantes : identifiants en minuscules (tirets admis), nombres, chaînes entre guillemets ;
- builtins : lt/2, le/2, neq/2 (opérandes liés) ;
- « [Rxx] » optionnel : étiquette conservée dans la provenance ;
- « %@ Rxx texte » : source documentaire d'une étiquette (reprise dans la preuve).

Le moteur ne décide rien : il calcule un modèle. Les appelants (policy_shadow)
comparent ce modèle à la décision réelle sans jamais la modifier.
"""
import os
import re
import time

_TOKEN = re.compile(r'\s*(?:("(?:[^"\\]|\\.)*")|(-?\d+(?:\.\d+)?)|([A-Za-z_][A-Za-z0-9_\-]*)|(:-|[(),.\[\]]))')
BUILTINS = {'lt': lambda a, b: a < b, 'le': lambda a, b: a <= b, 'neq': lambda a, b: a != b}
POLICY_NAME = 'routing.dl'

DEFAULT_MAX_FACTS = 20000
DEFAULT_MAX_ITERATIONS = 2000
DEFAULT_MAX_SECONDS = 0.5
MAX_PROOF_NODES = 400


class PolicyError(ValueError):
    """Politique ou faits invalides (syntaxe, arité, sûreté, stratification, types)."""


class PolicyLimitExceeded(PolicyError):
    """Borne de faits, d'itérations ou de temps dépassée : aucun résultat partiel."""


class Var(str):
    pass


def _tokens(text):
    lines = []
    for line in text.splitlines():
        # « % » hors chaîne : commentaire (les chaînes de la politique n'en contiennent pas)
        lines.append(line.split('%', 1)[0] if '"' not in line else _strip_comment(line))
    text = '\n'.join(lines)
    pos, out = 0, []
    while pos < len(text):
        if text[pos:].strip() == '':
            break
        m = _TOKEN.match(text, pos)
        if not m:
            raise PolicyError('policy: jeton invalide près de %r' % text[pos:pos + 30])
        pos = m.end()
        s, n, ident, punct = m.groups()
        if s is not None:
            out.append(('const', s[1:-1].replace('\\"', '"')))
        elif n is not None:
            out.append(('const', float(n) if '.' in n else int(n)))
        elif ident is not None:
            out.append(('var', Var(ident)) if ident[0].isupper() or ident[0] == '_' else ('ident', ident))
        else:
            out.append(('p', punct))
    return out


def _strip_comment(line):
    quoted = False
    for i, ch in enumerate(line):
        if ch == '"' and (i == 0 or line[i - 1] != '\\'):
            quoted = not quoted
        elif ch == '%' and not quoted:
            return line[:i]
    return line


def sources(text):
    """Étiquette -> source documentaire, depuis les lignes « %@ Rxx texte »."""
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('%@'):
            parts = line[2:].strip().split(None, 1)
            if parts:
                out[parts[0]] = parts[1].strip() if len(parts) > 1 else ''
    return out


def parse(text):
    toks, i, rules = _tokens(text), 0, []

    def peek(k=0):
        return toks[i + k] if i + k < len(toks) else ('eof', None)

    def expect(tok, what):
        nonlocal i
        if peek() != tok:
            raise PolicyError('policy: %s attendu, trouvé %r' % (what, peek()))
        i += 1

    def atom():
        nonlocal i
        neg = False
        if peek() == ('ident', 'not'):
            neg, i = True, i + 1
        kind, name = peek()
        if kind != 'ident':
            raise PolicyError('policy: prédicat attendu, trouvé %r' % (peek(),))
        i += 1
        args = []
        if peek() == ('p', '('):
            i += 1
            while peek() != ('p', ')'):
                k, v = peek()
                if k not in ('const', 'var', 'ident'):
                    raise PolicyError('policy: argument invalide %r dans %s' % (peek(), name))
                args.append(v)
                i += 1
                if peek() == ('p', ','):
                    i += 1
                    if peek() == ('p', ')'):
                        raise PolicyError('policy: argument attendu après « , » dans %s' % name)
                elif peek() != ('p', ')'):
                    raise PolicyError('policy: « , » ou « ) » attendu dans %s' % name)
            i += 1
        return (neg, name, tuple(args))

    while i < len(toks):
        label = None
        if peek() == ('p', '['):
            if peek(1)[0] != 'var' and peek(1)[0] != 'ident':
                raise PolicyError('policy: étiquette invalide %r' % (peek(1),))
            label = str(peek(1)[1])
            i += 2
            expect(('p', ']'), '« ] »')
        head = atom()
        if head[0]:
            raise PolicyError('policy: négation interdite en tête (%s)' % head[1])
        body = []
        if peek() == ('p', ':-'):
            i += 1
            while True:
                body.append(atom())
                if peek() == ('p', ','):
                    i += 1
                    continue
                break
        expect(('p', '.'), '« . » final')
        rules.append((label, head, tuple(body)))
    return rules


def _check_rules(rules):
    """Arité constante, sûreté (variables liées), builtins bien formés."""
    arity = {}

    def note(name, n):
        if name in BUILTINS:
            if n != 2:
                raise PolicyError('policy: builtin %s/%d invalide' % (name, n))
            return
        if arity.setdefault(name, n) != n:
            raise PolicyError('policy: arité incohérente pour %s (%d et %d)' % (name, arity[name], n))

    for label, (_, h, hargs), body in rules:
        if h in BUILTINS:
            raise PolicyError('policy: builtin %s en tête' % h)
        note(h, len(hargs))
        bound = set()
        for neg, p, args in body:
            note(p, len(args))
            vars_ = {a for a in args if isinstance(a, Var) and a != '_'}
            if p in BUILTINS or neg:
                if p in BUILTINS and any(a == '_' for a in args if isinstance(a, Var)):
                    raise PolicyError('policy: joker interdit dans un builtin (%s)' % label)
                if vars_ - bound:
                    raise PolicyError('policy: variable non liée %s dans %s%s (%s)' % (
                        sorted(vars_ - bound), 'not ' if neg else '', p, label))
            else:
                bound |= vars_
        head_vars = {a for a in hargs if isinstance(a, Var)}
        if '_' in head_vars:
            raise PolicyError('policy: joker en tête (%s)' % h)
        if head_vars - bound:
            raise PolicyError('policy: variable de tête non liée %s dans %s (%s)' % (sorted(head_vars - bound), h, label))
    return arity


def _strata(rules):
    preds = {r[1][1] for r in rules} | {b[1] for r in rules for b in r[2] if b[1] not in BUILTINS}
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
    raise PolicyError('policy: négation non stratifiable (cycle à travers « not »)')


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


def _builtin(p, vals):
    a, b = vals
    numeric = (int, float)
    if p != 'neq' and not (isinstance(a, numeric) and isinstance(b, numeric) or
                           isinstance(a, str) and isinstance(b, str)):
        raise PolicyError('policy: comparaison %s de types incompatibles (%s, %s)' % (
            p, type(a).__name__, type(b).__name__))
    return BUILTINS[p](a, b)


def _valid_value(v):
    return isinstance(v, (str, int, float)) and not isinstance(v, bool)


class Program:
    """Programme Datalog validé au chargement (arité, sûreté, stratification)."""

    def __init__(self, text, *, extra_rules=(), source_map=None):
        self.text = text
        self.rules = parse(text)
        for extra in extra_rules:
            self.rules += parse(extra)
        self.sources = dict(sources(text))
        self.sources.update(source_map or {})
        self.arity = _check_rules(self.rules)
        derived = [r for r in self.rules if r[2]]
        self.strata = _strata(derived) if derived else {}

    def run(self, facts, *, max_facts=DEFAULT_MAX_FACTS, max_iterations=DEFAULT_MAX_ITERATIONS,
            max_seconds=DEFAULT_MAX_SECONDS):
        """facts : itérable de tuples (prédicat, arg...). Retourne (db, provenance)."""
        deadline = time.monotonic() + max_seconds
        db, prov, count, seen_arity = {}, {}, 0, {}
        ordered = {}  # cache local à l'exécution (Program partagé entre threads)
        for f in facts:
            if not isinstance(f, tuple) or not f or not isinstance(f[0], str):
                raise PolicyError('policy: fait mal formé %r' % (f,))
            name, args = f[0], tuple(f[1:])
            expected = self.arity.get(name, seen_arity.setdefault(name, len(args)))
            if expected != len(args):
                raise PolicyError('policy: arité %d attendue pour le fait %s, reçu %d' % (expected, name, len(args)))
            if not all(_valid_value(v) for v in args):
                raise PolicyError('policy: valeur de fait invalide dans %s' % name)
            bucket = db.setdefault(name, set())
            if args not in bucket:
                bucket.add(args)
                count += 1
        for label, (_, h, args), body in self.rules:
            if not body:
                db.setdefault(h, set()).add(args)
        if count > max_facts:
            raise PolicyLimitExceeded('policy: %d faits en entrée > %d' % (count, max_facts))
        derived = [r for r in self.rules if r[2]]
        budget = {'iterations': 0, 'facts': count}
        for level in sorted(set(self.strata[r[1][1]] for r in derived)):
            layer = [r for r in derived if self.strata[r[1][1]] == level]
            changed = True
            while changed:
                changed = False
                budget['iterations'] += 1
                if budget['iterations'] > max_iterations:
                    raise PolicyLimitExceeded('policy: plus de %d itérations' % max_iterations)
                for label, (_, h, hargs), body in layer:
                    for env, used in self._solve(db, body, 0, {}, (), deadline, ordered):
                        fact = _subst(hargs, env)
                        bucket = db.setdefault(h, set())
                        if fact not in bucket:
                            bucket.add(fact)
                            ordered.pop(h, None)
                            prov[(h,) + fact] = (label, used)
                            changed = True
                            budget['facts'] += 1
                            if budget['facts'] > max_facts:
                                raise PolicyLimitExceeded('policy: plus de %d faits' % max_facts)
        return db, prov

    def _solve(self, db, body, k, env, used, deadline, ordered):
        if time.monotonic() > deadline:
            raise PolicyLimitExceeded('policy: délai dépassé')
        if k == len(body):
            yield env, used
            return
        neg, p, args = body[k]
        if p in BUILTINS:
            vals = _subst(args, env)
            if any(isinstance(v, Var) for v in vals):
                raise PolicyError('policy: builtin non lié %s%r' % (p, args))
            if _builtin(p, vals) != neg:
                yield from self._solve(db, body, k + 1, env, used, deadline, ordered)
            return
        facts = db.get(p, ())
        if neg:
            if not any(_match(args, f, env) is not None for f in facts):
                yield from self._solve(db, body, k + 1, env, used + (('not', p) + _subst(args, env),), deadline, ordered)
            return
        rows = ordered.get(p)
        if rows is None:
            rows = ordered[p] = sorted(facts, key=repr)
        for f in rows:
            e2 = _match(args, f, env)
            if e2 is not None:
                yield from self._solve(db, body, k + 1, e2, used + ((p,) + f,), deadline, ordered)


def _render(fact):
    return '%s(%s)' % (fact[0], ', '.join(map(str, fact[1:])))


def explain(prov, fact, depth=0, seen=None):
    """Arbre de justification lisible (règle → faits utilisés), format du spike."""
    seen = seen if seen is not None else set()
    line = '  ' * depth + _render(fact)
    if fact in prov and fact not in seen:
        seen.add(fact)
        label, used = prov[fact]
        lines = [line + '   <= [%s]' % label]
        for u in used:
            lines.extend(explain(prov, u, depth + 1, seen) if u[0] != 'not' else
                         ['  ' * (depth + 1) + 'non %s(%s)' % (u[1], ', '.join(map(str, u[2:])))])
        return lines
    return [line]


def proof_tree(prov, fact, *, sources=None, uncertain=None, max_nodes=MAX_PROOF_NODES):
    """Arbre de preuve STRUCTURÉ, sérialisable JSON (contrat POLICY-ENGINE-CONTRACT).

    Nœud : {fact, rule, text, source, negated, children, uncertain}. uncertain
    est rempli par le rappel uncertain(fact) -> dict|None (ex. comptes bruts
    d'une estimation de fiabilité), sinon None. Un fait déjà développé n'est
    pas redéveloppé (children vide) ; au-delà de max_nodes, truncated=True.
    """
    sources = sources or {}
    budget = [max_nodes]
    seen = set()

    def node(f, negated=False):
        budget[0] -= 1
        label, used = prov.get(f, (None, ())) if not negated else (None, ())
        text = ('non ' if negated else '') + _render(f)
        out = {'fact': text, 'rule': label, 'text': text, 'source': sources.get(label) if label else None,
               'negated': negated, 'children': [],
               'uncertain': uncertain(f) if (uncertain and not negated) else None}
        if label:
            out['text'] = '%s   <= [%s]' % (text, label)
        if f in prov and not negated and f not in seen:
            seen.add(f)
            for u in used:
                if budget[0] <= 0:
                    out['truncated'] = True
                    break
                if u[0] == 'not':
                    out['children'].append(node(u[1:], negated=True))
                else:
                    out['children'].append(node(u))
        return out

    return node(tuple(fact))


def fired_rules(prov, roots):
    """Étiquettes des règles ayant servi à dériver les racines."""
    fired, stack, seen = set(), list(roots), set()
    while stack:
        f = stack.pop()
        if f in seen:
            continue
        seen.add(f)
        if f in prov:
            label, used = prov[f]
            if label:
                fired.add(label)
            stack += [u for u in used if u[0] != 'not']
    return sorted(fired)


def policy_path(here=None):
    """reprise/policy/routing.dl (dépôt) ou routing.dl à plat (bundle : payload plat)."""
    here = here or os.path.dirname(os.path.abspath(__file__))
    for candidate in (os.path.join(here, 'policy', POLICY_NAME), os.path.join(here, POLICY_NAME)):
        if os.path.isfile(candidate):
            return candidate
    raise PolicyError('policy: %s introuvable (ni policy/ ni à plat)' % POLICY_NAME)


_CACHE = {}


def load_policy(path=None, extra_rules=()):
    """Programme compilé et mis en cache (clé : chemin, mtime, règles additionnelles)."""
    path = path or policy_path()
    key = (path, os.stat(path).st_mtime_ns, tuple(extra_rules))
    prog = _CACHE.get(key)
    if prog is None:
        with open(path, encoding='utf-8') as fh:
            prog = Program(fh.read(), extra_rules=extra_rules)
        if len(_CACHE) > 64:
            _CACHE.clear()
        _CACHE[key] = prog
    return prog
