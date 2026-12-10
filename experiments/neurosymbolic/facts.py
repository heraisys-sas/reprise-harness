"""Modèle de faits du spike #325.

Faits statiques : générés depuis reprise/backend_registry.py (import par chemin,
lecture seule) + fixtures synthétiques (fixtures.json). Faits dynamiques : but
(issu d'AFM ou « gold ») et observations (résultats d'outils du banc).
Un fait = tuple (prédicat, arg...). Les deux moteurs reçoivent la même liste.
"""
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))

GENERIC_BACKEND_NOUNS = frozenset({
    'harness', 'le harness', 'un harness', 'harness autorise', 'le harness autorise',
    'autre harness', 'modele', 'le modele', 'un modele', 'meilleur modele',
    'le meilleur modele', 'agent', 'un agent', 'route', 'autre route',
    'une autre route', 'autre', 'destinataire', 'coordinateur', 'expert',
    'backend', 'outil', 'assistant',
})


_CHECKPOINT_MOD = None


def _load_reprise_module(name, filename):
    reprise_dir = os.path.join(ROOT, 'reprise')
    if reprise_dir not in sys.path:
        sys.path.insert(0, reprise_dir)
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(reprise_dir, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _registry():
    return _load_reprise_module('backend_registry_ro', 'backend_registry.py')


def _checkpoint_mod():
    global _CHECKPOINT_MOD
    if _CHECKPOINT_MOD is None:
        _CHECKPOINT_MOD = _load_reprise_module('handoff_checkpoint_ro', 'handoff_checkpoint.py')
    return _CHECKPOINT_MOD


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


def _anchored(term, folded_prompt):
    return bool(term and re.search(r'(?<!\w)' + re.escape(term) + r'(?!\w)', folded_prompt))


def normalize_goal(raw, prompt=None, *, filter_generic=False):
    """Normalisation LEXICALE (pas de politique) : casse, ponctuation, identifiants connus.

    Garde d'ancrage (v2) : un projet, un destinataire ou un numéro d'issue
    extrait par AFM n'est retenu que s'il apparaît à une frontière de mot dans l'énoncé.
    """
    g = dict(raw or {})
    intents = ('request_plan', 'plan_status', 'stop_follow', 'summarize_note', 'take_issue', 'other')
    intent = str(g.get('intent') or 'other').strip().lower()
    project = str(g.get('project') or '').strip().lower()
    task = str(g.get('task') or '').strip().lower().rstrip(' .;:!?')
    named = str(g.get('named_backend') or '').strip().lower()
    if named == project:          # un projet n'est pas un harness (confusion d'extraction)
        named = ''
    if filter_generic and named and _fold(named) in GENERIC_BACKEND_NOUNS:
        named = ''
    try:
        issue = int(g.get('issue') or 0)
    except (TypeError, ValueError):
        issue = 0
    if prompt is not None:
        folded = _fold(prompt)
        if named and not _anchored(_fold(named), folded):
            named = ''
        if project and not _anchored(_fold(project), folded):
            project = ''
        if issue and not _anchored(str(issue), folded):
            issue = 0
    return {'intent': intent if intent in intents else 'other', 'project': project, 'task': task,
            'follow': bool(g.get('follow')), 'named_backend': named,
            'write_requested': bool(g.get('write_requested')),
            'fallback_requested': bool(g.get('fallback_requested')), 'issue': issue}


def goal_facts(goal, prompt=None, *, filter_generic=False):
    g = normalize_goal(goal, prompt, filter_generic=filter_generic)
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


_FACT_LINE = re.compile(r'^\s*(?:\[-?\d+\]\s+(\w+)\s*:\s*|\[(\w+)\]\s*)(.+)$')
_KV_KEY = re.compile(r'\brequest_key\s*[=:]\s*([A-Za-z0-9][\w.:-]{3,119})')
_KV_STATUS = re.compile(r'\b(?:status|state)\s*[=:]\s*([A-Za-z_][A-Za-z0-9_-]{1,40})')
_KV_BACKEND = re.compile(r'\bbackend\s*[=:]\s*([A-Za-z0-9_-]{2,40})')
_KV_RETRY = re.compile(r'\bretry_at\s*[=:]\s*([^\s,;]+)')


def checkpoint_facts(checkpoint_text):
    """Projette un checkpoint #335 en faits Datalog sans jamais l'envoyer à AFM.

    Les identifiants et reçus portent la provenance déterministe (prior_key,
    cp_receipt_status, cp_quota_blocked). Les faits côté assistant (<assistant-facts>)
    sont enregistrés comme cp_fact non autoritaires : aucune règle de permission ou de
    consentement ne s'y appuie (anti Compaction Laundering).
    """
    if not isinstance(checkpoint_text, str) or '<reprise-checkpoint ' not in checkpoint_text:
        return []
    hc = _checkpoint_mod()
    state = hc.parse(checkpoint_text)
    prior_keys = set()
    receipt_statuses = set()
    quota_blocks = set()
    cp_facts = []
    for ident in state.get('identifiers', ()):
        kind, val = ident.get('kind'), ident.get('value') or ''
        if kind == 'request_key' and val:
            prior_keys.add(val)
        elif kind == 'verdict' and ' -> ' in val:
            key, status = val.split(' -> ', 1)
            key = key.strip()
            status = status.strip().lower()
            if key:
                prior_keys.add(key)
                if status:
                    receipt_statuses.add((key, status))
    for rec in state.get('receipts', ()):
        raw = (rec.get('text') or '').strip()
        if not raw:
            continue
        parsed = None
        if raw.startswith('{'):
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
        if isinstance(parsed, dict):
            key = str(parsed.get('request_key') or '').strip()
            status = str(parsed.get('status') or parsed.get('state') or '').strip().lower()
            backend = str(parsed.get('backend') or '').strip().lower()
            retry_at = str(parsed.get('retry_at') or '').strip()
        else:
            mk = _KV_KEY.search(raw)
            ms = _KV_STATUS.search(raw)
            mb = _KV_BACKEND.search(raw)
            mr = _KV_RETRY.search(raw)
            key = mk.group(1) if mk else ''
            status = ms.group(1).lower() if ms else ''
            backend = mb.group(1).lower() if mb else ''
            retry_at = mr.group(1) if mr else ''
        if key:
            prior_keys.add(key)
            if status:
                receipt_statuses.add((key, status))
        if status == 'quota_blocked' and backend and retry_at:
            quota_blocks.add((backend, retry_at))
    for line in state.get('assistant_facts', ()):
        raw_line = str(line or '').strip()
        if not raw_line:
            continue
        m = _FACT_LINE.match(raw_line)
        if m:
            kind = (m.group(1) or m.group(2) or 'fait').strip().lower()
            stmt = m.group(3).strip()
        else:
            kind = 'fait'
            stmt = raw_line
        if stmt:
            cp_facts.append(('cp_fact', kind, stmt))
    out = [('prior_key', k) for k in sorted(prior_keys)]
    out += [('cp_receipt_status', k, st) for k, st in sorted(receipt_statuses)]
    out += [('cp_quota_blocked', b, t) for b, t in sorted(quota_blocks)]
    out += cp_facts
    return out
