"""Mode ombre du moteur de politique (#325) : calcule, compare, journalise. NE DÉCIDE RIEN.

Points d'observation (la décision réelle est déjà prise quand observe() est appelée) :
- explicit_admission : expert_mcp, après routing_events.admissible(automatic=False) ;
  mode « explicit » si l'appel nomme le backend, « default » sinon (backend par défaut) ;
- chain_candidates : expert_router.chain_candidates (premier admissible de la chaîne) ;
- substitute_for_target : expert_router.substitute_for_target (classement par prix
  NON reproduit : seule l'admission du backend servi est comparée).

Garanties :
- observe() ne lève jamais et ne retourne rien d'utilisable : la décision réelle
  ne dépend en aucun cas du moteur (try/except total, y compris l'import) ;
- faits lus en SQLite mode=ro (policy_facts) ; aucune écriture en base ;
- journal JSONL dédié dans l'état Reprise (policy-shadow.jsonl, 0600), borné
  (MAX_JOURNAL_BYTES) avec rotation .1 ; ni prompt, ni chemin, ni thread_id :
  seulement des noms de backend, des raisons et des faits de politique ;
- désactivable : REPRISE_POLICY_SHADOW=0 (ou off/false/no) ;
- règles candidates et approuvées du proposeur (rule_proposals) évaluées à part,
  chacune isolément : une règle invalide ne casse que sa propre évaluation.
"""
import json
import os
from pathlib import Path
import time

import backend_registry
import policy_engine
import policy_facts
import route_confidence

JOURNAL_NAME = 'policy-shadow.jsonl'
MAX_JOURNAL_BYTES = 4 * 1024 * 1024
ENV_SWITCH = 'REPRISE_POLICY_SHADOW'
ENGINE_MAX_SECONDS = 0.2
JOURNAL_VERSION = 1
POINTS = ('explicit_admission', 'chain_candidates', 'substitute_for_target')


def enabled(environ=None):
    environ = os.environ if environ is None else environ
    return str(environ.get(ENV_SWITCH, '1')).strip().lower() not in ('0', 'off', 'false', 'no')


def journal_path(state_dir):
    return Path(state_dir) / JOURNAL_NAME


# --------------------------------------------------------------------------
# Évaluation (pure : faits -> verdict)
# --------------------------------------------------------------------------

def verdict_from(db, prov):
    refused = {}
    for reason, name in sorted(db.get('r_refuse', ())):
        label = prov.get(('r_refuse', reason, name), (None, ()))[0]
        refused.setdefault(name, []).append({'reason': reason, 'rule': label})
    admitted = sorted(name for (name,) in db.get('r_admit', ()))
    choice = sorted(name for (name,) in db.get('r_choice', ()))
    named = {name: cls for name, cls in sorted(db.get('r_named_billing', ()))}
    return {'admitted': admitted, 'refused': refused, 'choice': choice[0] if choice else None,
            'named_billing': named}


def run(facts, *, program=None, extra_rules=(), max_seconds=None):
    prog = program or policy_engine.load_policy(extra_rules=tuple(extra_rules))
    db, prov = prog.run(facts, max_seconds=ENGINE_MAX_SECONDS if max_seconds is None else max_seconds)
    return prog, db, prov, verdict_from(db, prov)


def dynamic_facts(requested, mode, *, db=None, chain=None, configured=None, disabled=(), flags=(), now=None,
                  routes=None):
    """Faits propres à une décision (rejouables) : requête, mesures, manifeste, drapeaux.
    routes : {backend: route nommée} pour un backend à routes (#310)."""
    names = sorted(set(requested) | set(chain or ()))
    facts = policy_facts.request_facts(requested, mode, chain=chain, configured=configured, flags=flags)
    facts += [('manifest_disabled', name) for name in sorted(set(disabled))]
    facts += policy_facts.route_facts(db, names, now=now, routes=routes)
    return facts


def compare(point, verdict, actual, requested):
    """Retourne (agree, kind, backends). kind : None|stricter|looser|choice.

    stricter : le moteur refuse ce que le réel admet ; looser : l'inverse.
    Le réel n'est pas la vérité : une divergence n'implique pas que la règle a tort."""
    refused = verdict['refused']
    if point == 'explicit_admission':
        name = requested[0] if requested else None
        engine_ok = name in verdict['admitted']
        real_ok = bool(actual.get('allowed'))
        if engine_ok == real_ok:
            return True, None, []
        kind = 'stricter' if real_ok else 'looser'
    elif point == 'chain_candidates':
        real, engine = actual.get('choice'), verdict['choice']
        if real == engine:
            return True, None, []
        name = real if real is not None else engine
        if real is not None and engine is None or real is not None and real in refused:
            kind = 'stricter'
            name = real
        elif real is None:
            kind = 'looser'
        else:
            kind = 'choice'
    else:
        real = actual.get('choice')
        if real is None or real in verdict['admitted']:
            return True, None, []
        name, kind = real, 'stricter'
    return False, kind, [name] if name else []


def proofs(prog, prov, verdict, names):
    out = []
    for name in names:
        roots = [('r_refuse', item['reason'], name) for item in verdict['refused'].get(name, [])]
        if not roots:
            roots = [('r_admit', name)] if name in verdict['admitted'] else []
        for root in roots:
            out.append(policy_engine.proof_tree(prov, root, sources=prog.sources,
                                                uncertain=route_confidence.uncertain))
    return out


def outcome(verdict):
    return {'admitted': verdict['admitted'], 'choice': verdict['choice']}


def direction(base, other):
    a, b = set(base['admitted']), set(other['admitted'])
    if a == b and base['choice'] == other['choice']:
        return None
    if b < a or (b == a and other['choice'] is None):
        return 'stricter'
    if b > a:
        return 'looser'
    return 'mixed'


def candidate_rules(state_dir):
    try:
        import rule_proposals
        return rule_proposals.shadow_rules(state_dir)
    except Exception as error:  # noqa: BLE001 - store absent ou illisible : aucune règle candidate
        return []


def evaluate_candidates(facts, base, rules):
    rows = []
    for rule in rules:
        try:
            _, _, _, verdict = run(facts, extra_rules=(rule['rule'],))
            rows.append({'fingerprint': rule['fingerprint'], 'status': rule['status'],
                         'changed': direction(outcome(base), outcome(verdict))})
        except Exception as error:  # noqa: BLE001 - n'invalide que cette règle
            rows.append({'fingerprint': rule['fingerprint'], 'status': rule['status'],
                         'error': type(error).__name__})
    return rows


# --------------------------------------------------------------------------
# Journal borné
# --------------------------------------------------------------------------

def append(state_dir, entry, max_bytes=MAX_JOURNAL_BYTES):
    path = journal_path(state_dir)
    line = (json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n').encode('utf-8')
    if len(line) > max_bytes // 4:
        entry = {k: v for k, v in entry.items() if k not in ('proof', 'facts')}
        entry['truncated'] = True
        line = (json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n').encode('utf-8')
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        size = 0
    if size + len(line) > max_bytes:
        os.replace(path, path.with_name(path.name + '.1'))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def read_journal(state_dir, since=None):
    entries = []
    base = journal_path(state_dir)
    for path in (base.with_name(base.name + '.1'), base):
        try:
            with open(path, encoding='utf-8') as fh:
                for line in fh:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict) and (since is None or entry.get('ts', 0) >= since):
                        entries.append(entry)
        except FileNotFoundError:
            continue
    return entries


# --------------------------------------------------------------------------
# Point d'entrée du mode ombre
# --------------------------------------------------------------------------

def observe(point, *, state_dir, db_path, mode, requested, actual, chain=None, configured=None,
            disabled=(), now=None, environ=None, routes=None):
    """Compare le moteur à la décision réelle et journalise. Ne lève jamais, retourne None."""
    try:
        if not enabled(environ) or state_dir is None:
            return None
        now = time.time() if now is None else now
        requested = [str(name) for name in requested]
        flags = policy_facts.env_flags(environ)
        db = policy_facts.connect_ro(db_path)
        try:
            facts = dynamic_facts(requested, mode, db=db, chain=chain, configured=configured,
                                  disabled=disabled, flags=flags, now=now, routes=routes)
        finally:
            if db is not None:
                db.close()
        full = policy_facts.registry_facts() + facts
        prog, _, prov, verdict = run(full)
        agree, kind, names = compare(point, verdict, actual, requested)
        entry = {'v': JOURNAL_VERSION, 'ts': round(now, 3), 'point': point, 'mode': mode,
                 'requested': requested, 'actual': actual, 'engine': verdict, 'agree': agree,
                 'kind': kind, 'backends': names, 'flags': list(flags),
                 'facts': [list(f) for f in facts]}
        if not agree:
            entry['proof'] = proofs(prog, prov, verdict, names)
        rules = candidate_rules(state_dir)
        if rules:
            entry['candidates'] = evaluate_candidates(full, verdict, rules)
        append(state_dir, entry)
    except Exception as error:  # noqa: BLE001 - le mode ombre ne casse jamais la décision réelle
        try:
            if state_dir is not None:
                append(state_dir, {'v': JOURNAL_VERSION, 'ts': round(time.time(), 3), 'point': point,
                                   'error': type(error).__name__})
        except Exception:  # noqa: BLE001
            pass
    return None


def observe_bridge(bridge, point, mode, requested, actual, *, chain=None, configured=None, routes=None):
    """Adaptateur pour ExpertBridge : chemins dérivés à l'appel (jamais à l'import)."""
    try:
        db_path = getattr(bridge, 'db_path', None)
        if db_path is None:
            return None
        experts = getattr(bridge, 'experts', None) or {}
        disabled = [name for name, entry in experts.items()
                    if isinstance(entry, dict) and entry.get('enabled', True) is False]
        observe(point, state_dir=Path(db_path).parent, db_path=db_path, mode=mode,
                requested=list(requested), actual=dict(actual), chain=list(chain) if chain else None,
                configured=sorted(configured) if configured is not None else None, disabled=disabled,
                routes=dict(routes) if routes else None)
    except Exception:  # noqa: BLE001
        pass
    return None


# --------------------------------------------------------------------------
# Rejeu et rapport (contrat JSON : docs/contracts/POLICY-ENGINE-CONTRACT.md)
# --------------------------------------------------------------------------

def replay(entry, extra_rules=()):
    """Rejoue une décision journalisée (registre courant + faits enregistrés)."""
    facts = policy_facts.registry_facts() + [tuple(f) for f in entry.get('facts', ())]
    return run(facts, extra_rules=extra_rules, max_seconds=1.0)


def _summary(entries):
    out = {'decisions': len(entries), 'agreements': 0, 'divergences': 0,
           'stricter': 0, 'looser': 0, 'choice': 0}
    for entry in entries:
        if entry.get('agree'):
            out['agreements'] += 1
        else:
            out['divergences'] += 1
            out[entry.get('kind') or 'choice'] += 1
    return out


def report(state_dir, *, now=None, window_days=14, limit=20, environ=None):
    now = time.time() if now is None else now
    entries = read_journal(state_dir, since=now - window_days * 86400)
    errors = [e for e in entries if 'error' in e]
    valid = [e for e in entries if 'error' not in e]
    main = valid
    named = [e for e in valid if e.get('point') == 'explicit_admission' and e.get('mode') == 'explicit'
             and (e.get('engine') or {}).get('named_billing')]
    by_point = {point: _summary([e for e in main if e.get('point') == point]) for point in POINTS}
    divergences = [e for e in main if not e.get('agree')][-limit:]
    candidates = {}
    for entry in valid:
        for row in entry.get('candidates', ()):
            slot = candidates.setdefault(row['fingerprint'], {'fingerprint': row['fingerprint'], 'evaluated': 0,
                                                              'changed': 0, 'stricter': 0, 'looser': 0,
                                                              'mixed': 0, 'errors': 0})
            slot['evaluated'] += 1
            if row.get('error'):
                slot['errors'] += 1
            elif row.get('changed'):
                slot['changed'] += 1
                slot[row['changed']] += 1
    reconcile = None
    try:
        db = policy_facts.connect_ro(Path(state_dir) / 'expert.sqlite')
        if db is not None:
            try:
                facts = policy_facts.registry_facts() + policy_facts.delegation_facts(db)
            finally:
                db.close()
            _, pdb, _, _ = run(facts, max_seconds=1.0)
            reconcile = len(pdb.get('needs_reconcile', ()))
    except Exception:  # noqa: BLE001 - rapport : donnée indisponible, jamais d'arrêt
        reconcile = None
    return {
        'schema': 'reprise.policy.shadow-report/v1',
        'generated_at': round(now, 3),
        'window_days': window_days,
        'enabled': enabled(environ),
        'decides': False,
        'summary': _summary(main),
        'by_point': by_point,
        # R04 (#310 décidé) : routes paid/unknown nommées, admises ; comptées à part, jamais apprises.
        'named_paid': {'admissions': len(named),
                       'by_class': {cls: sum(1 for e in named if cls in e['engine']['named_billing'].values())
                                    for cls in ('paid', 'unknown')},
                       'rule': 'R04', 'decision': '#310', 'excluded_from_proposals': True},
        'errors': len(errors),
        'delegations_to_reconcile': reconcile,
        'recent_divergences': [{'ts': e['ts'], 'point': e['point'], 'kind': e.get('kind'),
                                'backends': e.get('backends', []), 'actual': e.get('actual'),
                                'engine': e.get('engine'), 'proof': e.get('proof', [])} for e in divergences],
        'candidates': sorted(candidates.values(), key=lambda row: row['fingerprint']),
    }


def render_report(result):
    s = result['summary']
    lines = ['Moteur de politique — mode ombre (aucune décision) ; fenêtre %d j ; %s' % (
        result['window_days'], 'actif' if result['enabled'] else 'désactivé (%s)' % ENV_SWITCH),
        'Décisions observées : %d ; accords : %d ; divergences : %d (moteur plus strict %d, plus permissif %d, choix %d)' % (
            s['decisions'], s['agreements'], s['divergences'], s['stricter'], s['looser'], s['choice']),
        'R04 (#310) : %d route(s) paid/unknown nommée(s), admises (hors apprentissage)' % result['named_paid']['admissions'],
        'Erreurs du moteur (sans effet sur le réel) : %d' % result['errors']]
    for d in result['recent_divergences']:
        reasons = ['%s:%s[%s]' % (name, item['reason'], item['rule'])
                   for name in d['backends'] for item in (d['engine'] or {}).get('refused', {}).get(name, [])]
        lines.append('  %s %s %s %s' % (time.strftime('%d/%m %H:%M', time.localtime(d['ts'])), d['point'],
                                         d['kind'], ', '.join(reasons) or ', '.join(d['backends'])))
    for c in result['candidates']:
        lines.append('  règle %s : %d évaluations, %d changements (strict %d, permissif %d), %d erreurs' % (
            c['fingerprint'][:12], c['evaluated'], c['changed'], c['stricter'], c['looser'], c['errors']))
    return '\n'.join(lines)


def status_line(environ=None):
    """Ligne d'état (setup_check) : charge et stratifie la politique, lit le drapeau. Aucune base ouverte."""
    prog = policy_engine.load_policy()
    labels = sorted({r[0] for r in prog.rules if r[0]})
    return {'enabled': enabled(environ), 'rules': len(prog.rules), 'labels': labels,
            'backends': len(backend_registry.BACKENDS)}
