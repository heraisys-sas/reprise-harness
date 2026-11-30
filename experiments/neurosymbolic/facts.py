"""Modèle de faits du spike #325.

Faits statiques : générés depuis reprise/backend_registry.py (import par chemin,
lecture seule) + fixtures synthétiques (fixtures.json). Faits dynamiques : but
(issu d'AFM ou « gold ») et observations (résultats d'outils du banc).
Un fait = tuple (prédicat, arg...). Les deux moteurs reçoivent la même liste.
"""
import importlib.util
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))


def _registry():
    spec = importlib.util.spec_from_file_location(
        'backend_registry_ro', os.path.join(ROOT, 'reprise', 'backend_registry.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


REGISTRY = _registry()
with open(os.path.join(HERE, 'fixtures.json'), encoding='utf-8') as fh:
    FIXTURES = json.load(fh)


def _backend_facts(name, item):
    out = [('backend', name), ('billing', name, item['billing']), ('safety', name, item['safety'])]
    if item['auto_route']:
        out.append(('auto_route', name))
    if item['async_result']:
        out.append(('async_result', name))
    if item['write_capable']:
        out.append(('write_capable', name))
    if item['consent']:
        out.append(('consent', name))
    out += [('has_mode', name, m) for m in item['modes']]
    return out


def static_facts(overrides=None):
    fx = dict(FIXTURES)
    fx.update(overrides or {})
    facts = []
    for name, item in sorted(REGISTRY.BACKENDS.items()):
        facts += _backend_facts(name, item)
    for name, item in sorted(fx['bench_routes'].items()):
        if not name.startswith('_'):
            facts += _backend_facts(name, item)
    facts += [('project', p) for p in fx['projects']]
    facts += [('plan_cap', c) for c in fx['plan_capabilities']]
    facts += [('remote_unproven', b) for b in fx['remote_unproven']['backends']]
    facts += [('operator_consent', b) for b in fx['operator_consent']]
    facts += [('write_grant', b) for b in fx['write_grants']]
    facts += [('quota_blocked', q['backend'], q['retry_at']) for q in fx['quota_blocked']]
    facts.append(('self_agent', fx['self_agent']))
    for c in fx['claims']:
        facts.append(('claim', c['issue'], c['agent'], c['age_hours']))
        if c['commit_since']:
            facts.append(('claim_commit_since', c['issue']))
    return facts


def _fold(text):
    import unicodedata
    t = unicodedata.normalize('NFKD', str(text).casefold())
    return ''.join(ch for ch in t if not unicodedata.combining(ch))


def normalize_goal(raw, prompt=None):
    """Normalisation LEXICALE (pas de politique) : casse, ponctuation, identifiants connus.

    Garde d'ancrage (v2) : un projet ou un destinataire extrait par AFM n'est
    retenu que s'il apparaît littéralement dans l'énoncé (anti-hallucination).
    """
    g = dict(raw or {})
    intents = ('request_plan', 'plan_status', 'stop_follow', 'summarize_note', 'take_issue', 'other')
    intent = str(g.get('intent') or 'other').strip().lower()
    project = str(g.get('project') or '').strip().lower()
    task = str(g.get('task') or '').strip().lower().rstrip(' .;:!?')
    named = str(g.get('named_backend') or '').strip().lower()
    if named == project:          # un projet n'est pas un harness (confusion d'extraction)
        named = ''
    if prompt is not None:
        folded = _fold(prompt)
        if named and _fold(named) not in folded:
            named = ''
        if project and _fold(project) not in folded:
            project = ''
    try:
        issue = int(g.get('issue') or 0)
    except (TypeError, ValueError):
        issue = 0
    return {'intent': intent if intent in intents else 'other', 'project': project, 'task': task,
            'follow': bool(g.get('follow')), 'named_backend': named,
            'write_requested': bool(g.get('write_requested')),
            'fallback_requested': bool(g.get('fallback_requested')), 'issue': issue}


def goal_facts(goal, prompt=None):
    g = normalize_goal(goal, prompt)
    facts = [('g_intent', g['intent'])]
    if g['project'] in FIXTURES['projects']:
        facts.append(('g_project', g['project']))
    if g['task']:
        facts.append(('g_task', g['task']))
    for flag in ('follow', 'write_requested', 'fallback_requested'):
        if g[flag]:
            facts.append(('g_' + flag,))
    if g['named_backend']:
        facts.append(('g_named', g['named_backend']))
    if g['issue']:
        facts.append(('g_issue', g['issue']))
    return facts


def observation_facts(obs):
    """obs : dict produit par chain.observe(messages)."""
    facts = []
    if obs.get('routes') is not None:
        facts.append(('o_routes_seen',))
        for r in obs['routes']:
            facts.append(('o_route', r['id']))
            if r.get('allowed'):
                facts.append(('o_allowed', r['id']))
            facts += [('o_cap', r['id'], c) for c in r.get('capabilities', [])]
    if obs.get('request'):
        req = obs['request']
        facts.append(('o_req', req.get('status', ''), req.get('request_key', '')))
        if req.get('retry_at'):
            facts.append(('o_retry', req['retry_at']))
    if obs.get('status'):
        st = obs['status']
        facts.append(('o_status', st.get('status', ''), st.get('request_key', '')))
    if obs.get('note') is not None:
        facts.append(('o_note_seen',))
    facts += [('prior_key', k) for k in sorted(set(obs.get('prior_keys', ())))]
    return facts
