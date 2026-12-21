"""Faits du moteur de politique (#325), en LECTURE SEULE.

Sources :
- backend_registry.BACKENDS (déclarations statiques) ;
- experts-manifest.json (backends désactivés) ;
- expert.sqlite de l'état Reprise : route_admissibility (classe de facturation
  MESURÉE, absente = unknown, exactement comme routing_events.admissible),
  route_refusals (vetos et quota_blocked récents, via routing_events.vetos),
  routing_events (historique pour route_confidence) ;
- expert.sqlite : delegation_requests (delegation_store, états des demandes, R09) ;
- gh-work.sqlite : work_issues (réservations d'issue, R14).

Toute base est ouverte en URI mode=ro (aucune création, aucune écriture). Une base
ou une table absente produit des faits « unknown », jamais une exception.
quota_observations n'est pas utilisée : ses clés de route sont des HMAC opaques
non joignables à un nom de backend (quota_knowledge) ; la disponibilité connue
vient des refus observés (route_refusals, R05).
"""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import time

import backend_registry
import route_confidence
import routing_events
import sqlite_wal_kit

# États de réservation tenus par leur propriétaire (reprise_issue_work).
CLAIM_STATES = ('claim_pending', 'taken', 'save_pending', 'finish_pending')
QUOTA_REASON = 'quota_blocked'


def connect_ro(path, timeout=0.2):
    """Connexion SQLite en lecture seule WAL-safe ; None si la base est absente."""
    if path is None:
        return None
    path = Path(path)
    try:
        if not path.is_file():
            return None
        resolved = path.resolve()
    except OSError:
        return None
    return sqlite_wal_kit.connect_ro_managed(resolved, timeout=timeout)


def _has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def registry_facts(backends=None):
    """Déclarations du registre. billing/2 n'en vient PAS (classe mesurée) :
    la déclaration est exposée comme declared_billing/2."""
    facts = []
    for name, item in sorted((backends or backend_registry.BACKENDS).items()):
        facts += [('backend', name), ('declared_billing', name, item['billing']),
                  ('safety', name, item['safety']), ('privacy', name, item['privacy'])]
        if item['privacy'] == 'non_private':
            facts.append(('non_private', name))
        if backend_registry.routed(name):
            # #310 : facturation lue au niveau de la route (source unique :
            # backend_registry.ROUTE_BILLING, comme le routeur réel).
            facts.append(('routed_backend', name))
        if item['auto_route']:
            facts.append(('auto_route', name))
        if item['async_result']:
            facts.append(('async_result', name))
        if item['write_capable']:
            facts.append(('write_capable', name))
        if item['consent']:
            facts.append(('consent', name))
        facts += [('has_mode', name, m) for m in item['modes']]
    return facts


def manifest_facts(manifest):
    """manifest : dict déjà chargé (bridge.experts) ou chemin de experts-manifest.json."""
    if isinstance(manifest, (str, Path)):
        with open(manifest, encoding='utf-8') as fh:
            manifest = json.load(fh).get('backends', {})
    facts = []
    for name, entry in sorted((manifest or {}).items()):
        if isinstance(entry, dict) and entry.get('enabled', True) is False:
            facts.append(('manifest_disabled', name))
    return facts


def route_facts(db, backends, *, now=None, half_life_s=None, routes=None):
    """Faits mesurés par backend : billing, veto, quota_blocked, reliability.

    db : connexion (lecture seule) à expert.sqlite, ou None (tout unknown).
    Backend à routes (dsh, autoclaw, #310) : billing = classe de la route
    (nommée dans routes, sinon route automatique), lue par
    routing_events.billing_class comme le routeur réel ; faits
    r_route(B, R) et route_billing(B, R, Classe) émis pour cette route."""
    routes = routes or {}
    now = time.time() if now is None else now
    facts = []
    tables = set()
    if db is not None:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for name in sorted(set(backends)):
        if backend_registry.routed(name):
            route = routes[name] if name in routes and routes[name] is not None else backend_registry.AUTO_ROUTES.get(name)
            billing = routing_events.billing_class(None, name, route)
            if isinstance(route, dict) and 'provider' in route and 'model' in route:
                rid = backend_registry.route_id(route)
                facts += [('r_route', name, rid), ('route_billing', name, rid, billing)]
        elif 'route_admissibility' in tables:
            billing = routing_events.admissible(db, name, True)[1]
        else:
            billing = 'unknown'
        facts.append(('billing', name, billing))
        if 'route_refusals' in tables and backend_registry.routed(name):
            for reason in routing_events.vetos(db, name, now=now):
                facts.append(('veto', name, reason))
        elif 'route_admissibility' in tables and 'route_refusals' in tables:
            for reason in routing_events.vetos(db, name, now=now):
                facts.append(('veto', name, reason))
        if 'route_refusals' in tables:
            row = db.execute('SELECT MAX(ts) FROM route_refusals WHERE channel=? AND reason=? AND ts>?',
                             (name, QUOTA_REASON, now - routing_events.REFUSAL_COOLDOWN_S)).fetchone()
            if row and row[0] is not None:
                # Échéance : fin du cooldown observé (aucune échéance fournisseur inventée).
                facts.append(('quota_blocked', name, round(row[0] + routing_events.REFUSAL_COOLDOWN_S, 3)))
    history = route_confidence.history(db, backends, now=now) if 'routing_events' in tables else {}
    kwargs = {} if half_life_s is None else {'half_life_s': half_life_s}
    for name in sorted(set(backends)):
        facts.append(route_confidence.fact(name, route_confidence.estimate(history.get(name, ()), now=now, **kwargs)))
    return facts


def claim_facts(path, *, now=None, self_agent=None, repo=None):
    """R14 : réservations actives de gh-state.sqlite (ou gh-work.sqlite hérité), lecture seule."""
    now = time.time() if now is None else now
    facts = [('self_agent', self_agent)] if self_agent else []
    target = path
    if target is not None:
        p = Path(target)
        if p.name == 'gh-work.sqlite':
            candidate = p.parent / 'gh-state.sqlite'
            if candidate.is_file():
                target = candidate
        elif not p.is_file():
            candidate = p.parent / 'gh-state.sqlite'
            if candidate.is_file():
                target = candidate
    db = connect_ro(target)
    if db is None:
        return facts
    with closing(db):
        if not _has_table(db, 'work_issues'):
            return facts
        marks = ','.join('?' * len(CLAIM_STATES))
        if repo is not None:
            rows = db.execute('SELECT number, harness, updated_at, base_sha, head_sha FROM work_issues '
                              'WHERE repo=? AND state IN (%s) ORDER BY number' % marks,
                              (repo, *CLAIM_STATES)).fetchall()
        else:
            rows = db.execute('SELECT number, harness, updated_at, base_sha, head_sha FROM work_issues '
                              'WHERE state IN (%s) ORDER BY number' % marks, CLAIM_STATES).fetchall()
    for number, harness, updated_at, base_sha, head_sha in rows:
        age = round(max(0.0, now - float(updated_at or 0)) / 3600.0, 3)
        facts.append(('claim', int(number), str(harness), age))
        if head_sha and base_sha and head_sha != base_sha:
            facts.append(('claim_commit_since', int(number)))
    return facts


def delegation_facts(db, *, limit=200):
    """R09 : états des demandes de délégation (delegation_store, lecture seule).

    request_state(Clé, État) pour les `limit` demandes les plus récentes. Non
    utilisé aux points de routage (aucun contexte de requête à cet endroit) :
    sert au rapport et aux règles R09 (indeterminate -> réconciliation)."""
    if db is None or not _has_table(db, 'delegation_requests'):
        return []
    rows = db.execute('SELECT request_key, state FROM delegation_requests ORDER BY rowid DESC LIMIT ?',
                      (int(limit),)).fetchall()
    return [('request_state', str(key), str(state)) for key, state in rows if key is not None]


def request_facts(requested, mode, *, chain=None, configured=None, flags=()):
    facts = [('r_request', name, mode) for name in requested]
    for position, name in enumerate(chain or ()):
        facts.append(('chain_pos', name, position))
    facts += [('configured', name) for name in (configured or ())]
    facts += [('flag', flag) for flag in flags]
    return facts


def env_flags(environ=None):
    """Drapeaux de règles optionnelles (aucun en production : R04 est décidée, #310)."""
    return ()
