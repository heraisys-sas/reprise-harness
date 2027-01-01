# -*- coding: utf-8 -*-
"""Historique unifié en lecture seule des délégations et revues (#874).

Conception consolidée Claude Code + Codex (01/01/2027) :
- Lecture stricte `mode=ro` via `sqlite_wal_kit.connect_ro_managed` (sans `immutable=1`).
- Liste blanche stricte : jamais de `result` brut, prompt, réponse ni `token_id`.
- Liens explicites `exact` / `inferred` / `none` (jamais additionnés silencieusement).
- Quatre couches d’arêtes strictement séparées : reviews, requests, chains, substitutions.
Python 3.9+, stdlib uniquement.
"""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import time

import app_paths
import reprise_gh_state
import sqlite_wal_kit

SCHEMA_VERSION = 1
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_REASON_CHARS = 200
VALID_KINDS = ('all', 'reviews', 'delegations', 'requests', 'chains', 'substitutions')
VALID_LAYERS = ('reviews', 'requests', 'chains', 'substitutions')
VALID_LINKS = ('all', 'exact', 'inferred', 'none')
UNKNOWN_FILTER = '__unknown__'
NO_REPO_FILTER = '__none__'

_STATE_SEARCH_FR = {
    'approve': 'approuvee approuvée ok',
    'request_changes': 'modifs modifications demandees demandées orange',
    'recorded': 'terminee terminée enregistree enregistrée',
    'dispatched': 'terminee terminée envoyee envoyée',
    'finished': 'terminee terminée',
    'sent': 'envoyee envoyée',
    'indeterminate': 'incertaine',
    'running': 'en cours',
    'active': 'en cours active',
    'awaiting_human': 'en attente',
    'awaiting_approval': 'en attente',
    'substituted': 'substituee substituée substitution',
    'failed': 'echec échec erreur',
    'interrupted': 'interrompue arret arrêt',
    'owner_unavailable': 'proprietaire absent',
}
_LINK_SEARCH_FR = {
    'exact': 'exact certifie certifié',
    'inferred': 'probable infere inféré',
    'none': 'non liee liée sans lien',
}
_HARNESS_SEARCH_FR = {
    'metaai': 'meta ai metaai',
    'claude-code': 'claude code claude-code',
    'claude-desktop': 'claude desktop claude-desktop',
    'antigravity': 'antigravity agy',
}

# Aligné sur AgentMap.routeClientMap : regroupe les variantes sans perdre le détail.
HARNESS_FAMILY = {
    'antigravity-app': 'antigravity',
    'antigravity-cli': 'antigravity',
    'claude-code-worker': 'claude-code',
}

_REQUEST_KEY_NUM_RE = re.compile(
    r'^(?:agy|claude|claude-desktop|codex|dsh|metaai|asi1)[-_](\d{2,5})[-_]'
)
_SECRET_RE = re.compile(
    r'(?:sk-[A-Za-z0-9_-]{8,}|rgh_[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9_-]{8,}'
    r'|AIza[A-Za-z0-9_-]{12,}|Bearer\s+[A-Za-z0-9._~+/=-]{8,})'
)
_TERMINAL_PROVEN = frozenset({'native:completed', 'native:interrupted'})


def _redact(text, limit=MAX_REASON_CHARS):
    if not isinstance(text, str):
        return None
    cleaned = _SECRET_RE.sub('[masqué]', text.replace('\n', ' ').replace('\r', ' ')).strip()
    if not cleaned:
        return None
    if len(cleaned) > limit:
        return cleaned[:limit - 1] + '…'
    return cleaned


def _parse_route(value):
    """Extrait (backend_ou_chaine, libelle_court) depuis un nom simple ou un JSON routing_events."""
    if not value or not isinstance(value, str):
        return None, None
    cleaned = value.strip()
    if not cleaned:
        return None, None
    if cleaned.startswith('{'):
        obj = _safe_json_obj(cleaned)
        if obj:
            backend = obj.get('backend')
            provider = obj.get('provider')
            model = obj.get('model')
            effort = obj.get('effort')
            b_s = backend.strip() if isinstance(backend, str) and backend.strip() else None
            p_s = provider.strip() if isinstance(provider, str) and provider.strip() else None
            m_s = model.strip() if isinstance(model, str) and model.strip() else None
            e_s = effort.strip() if isinstance(effort, str) and effort.strip() else None
            base = b_s or p_s or m_s
            if base:
                extra = m_s if (m_s and m_s != base) else (e_s if (not b_s and not p_s) else None)
                label = f"{base} ({extra})" if extra else base
                return base, label
        # Jamais exposer un objet JSON brut dans l'interface.
        return 'route-inconnue', 'Route non reconnue'
    return cleaned, cleaned


def _family(name):
    backend, _ = _parse_route(name)
    if not backend:
        return None
    return HARNESS_FAMILY.get(backend, backend)


def _scope_hash(scope):
    return hashlib.sha256((scope or '').encode('utf-8', errors='replace')).hexdigest()[:8]


def _safe_json_obj(raw):
    if not isinstance(raw, str) or not raw:
        return None
    try:
        obj = json.loads(raw)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _table_set(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _columns(conn, table):
    return {r[1] for r in conn.execute('PRAGMA table_info("%s")' % table.replace('"', '""'))}


def _open_source(path):
    """Retourne (conn, status_str) sans jamais écrire ni utiliser immutable=1."""
    p = Path(path).expanduser()
    if not p.is_file():
        return None, 'absent'
    try:
        conn = sqlite_wal_kit.connect_ro_managed(str(p), timeout=2.0)
        if conn is None:
            return None, 'absent'
        return conn, 'ok'
    except sqlite3.OperationalError as exc:
        msg = str(exc).lower()
        if 'locked' in msg or 'busy' in msg:
            return None, 'locked'
        return None, 'error'
    except (OSError, sqlite3.Error):
        return None, 'error'


def _norm_repo(value):
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned if cleaned else None


def _infer_from_request_key(request_key, number_to_repos):
    if not isinstance(request_key, str):
        return None, None
    match = _REQUEST_KEY_NUM_RE.match(request_key)
    if not match:
        return None, None
    num = int(match.group(1))
    repos = number_to_repos.get(num)
    # Numéro ambigu (plusieurs dépôts) ou inconnu -> aucun lien inféré.
    if not repos or len(repos) != 1:
        return None, None
    return next(iter(repos)), num


def _load_gh(conn):
    tables = _table_set(conn)
    pulls = {}
    merges = {}
    issue_by_pull = {}
    recorded_by_key = defaultdict(list)
    number_to_repos = defaultdict(set)
    reviews = []
    requests = []

    if 'gh_pulls' in tables:
        cols = _columns(conn, 'gh_pulls')
        sel_ts = 'created_at' if 'created_at' in cols else 'NULL'
        for repo, number, author_harness, created_at in conn.execute(
            f'SELECT repo, number, author_harness, {sel_ts} FROM gh_pulls'
        ):
            r = _norm_repo(repo)
            if r and isinstance(number, int):
                pulls[(r, number)] = {
                    'author_harness': author_harness or None,
                    'created_at': float(created_at) if isinstance(created_at, (int, float)) else None,
                }
                number_to_repos[number].add(r)

    if 'gh_merges' in tables:
        cols = _columns(conn, 'gh_merges')
        sel_override = 'override_reason' if 'override_reason' in cols else 'NULL'
        sel_ci = 'ci_state' if 'ci_state' in cols else 'NULL'
        sel_at = 'merged_at' if 'merged_at' in cols else 'NULL'
        for repo, number, head_sha, merge_sha, harness, override_reason, ci_state, merged_at in conn.execute(
            f'SELECT repo, number, head_sha, merge_sha, harness, {sel_override}, {sel_ci}, {sel_at} FROM gh_merges'
        ):
            r = _norm_repo(repo)
            if r and isinstance(number, int):
                merges[(r, number)] = {
                    'head_sha': head_sha,
                    'merge_sha': merge_sha,
                    'harness': harness or None,
                    'override_reason': _redact(override_reason),
                    'ci_state': ci_state,
                    'merged_at': float(merged_at) if isinstance(merged_at, (int, float)) else None,
                }
                number_to_repos[number].add(r)

    if 'work_issues' in tables:
        cols = _columns(conn, 'work_issues')
        if {'repo', 'number', 'pull'}.issubset(cols):
            for repo, number, pull in conn.execute('SELECT repo, number, pull FROM work_issues'):
                r = _norm_repo(repo)
                if r and isinstance(number, int):
                    number_to_repos[number].add(r)
                    if isinstance(pull, int):
                        issue_by_pull[(r, pull)] = number

    if 'gh_recorded_delegations' in tables:
        for rk, repo, number, head_sha, result_sha, rev_harness, verdict, ts in conn.execute(
            'SELECT request_key, repo, number, head_sha, result_sha256, reviewer_harness, verdict, ts '
            'FROM gh_recorded_delegations'
        ):
            if rk:
                recorded_by_key[str(rk)].append({
                    'repo': _norm_repo(repo),
                    'number': int(number) if isinstance(number, int) else None,
                    'head_sha': head_sha,
                    'result_sha256': result_sha,
                    'reviewer_harness': rev_harness,
                    'verdict': verdict,
                    'ts': float(ts) if isinstance(ts, (int, float)) else None,
                })

    if 'gh_reviews' in tables:
        for rowid, repo, number, head_sha, reviewer_harness, verdict, ts in conn.execute(
            'SELECT rowid, repo, number, head_sha, reviewer_harness, verdict, ts FROM gh_reviews'
        ):
            r = _norm_repo(repo)
            if not r or not isinstance(number, int):
                continue
            number_to_repos[number].add(r)
            pull = pulls.get((r, number))
            merge = merges.get((r, number))
            author = pull['author_harness'] if pull else None
            author_basis = 'gh_pulls' if pull else 'missing_from_gh_pulls'
            if pull and not author:
                author_basis = 'null_author_harness'
            merged_match = None
            if merge and merge.get('head_sha') and head_sha:
                merged_match = (str(merge['head_sha']).lower() == str(head_sha).lower())
            reviews.append({
                'id': f'review:{rowid}',
                'kind': 'review',
                'ts': float(ts) if isinstance(ts, (int, float)) else None,
                'ts_source': 'gh_reviews.ts' if isinstance(ts, (int, float)) else 'none',
                'repo': r,
                'number': number,
                'subject_kind': 'pull',
                'issue': issue_by_pull.get((r, number)),
                'from': _family(author),
                'raw_from': author,
                'to': _family(reviewer_harness),
                'raw_to': reviewer_harness or None,
                'author_basis': author_basis,
                'state': str(verdict or 'unknown').lower(),
                'head_sha': head_sha,
                'merged_head_match': merged_match,
                'merge_sha': merge.get('merge_sha') if merge else None,
                'merge_ci_state': merge.get('ci_state') if merge else None,
                'override_reason': merge.get('override_reason') if merge else None,
                'link_source': 'exact',
                'link_basis': 'gh_reviews',
            })

    if 'gh_review_requests' in tables:
        for rowid, task_id, repo, number, head_sha, harness, requested_by, status, ts in conn.execute(
            'SELECT rowid, task_id, repo, number, head_sha, harness, requested_by, status, ts '
            'FROM gh_review_requests'
        ):
            r = _norm_repo(repo)
            if not r or not isinstance(number, int):
                continue
            number_to_repos[number].add(r)
            requests.append({
                'id': f'request:{rowid}',
                'kind': 'request',
                'ts': float(ts) if isinstance(ts, (int, float)) else None,
                'ts_source': 'gh_review_requests.ts' if isinstance(ts, (int, float)) else 'none',
                'repo': r,
                'number': number,
                'subject_kind': 'pull',
                'issue': issue_by_pull.get((r, number)),
                'from': _family(requested_by),
                'raw_from': requested_by or None,
                'to': _family(harness),
                'raw_to': harness or None,
                'state': str(status or 'unknown').lower(),
                'head_sha': head_sha,
                'task_id': task_id,
                'link_source': 'exact',
                'link_basis': 'gh_review_requests',
            })

    return {
        'reviews': reviews,
        'requests': requests,
        'pulls': pulls,
        'merges': merges,
        'issue_by_pull': issue_by_pull,
        'recorded_by_key': recorded_by_key,
        'number_to_repos': number_to_repos,
    }


def _load_expert(conn, gh_data):
    tables = _table_set(conn)
    turns = {}
    routing_by_key = {}
    substitutions = []
    delegations = []
    by_scope_key = {}
    scope_counts_by_key = defaultdict(int)
    number_to_repos = gh_data['number_to_repos']
    recorded_by_key = gh_data['recorded_by_key']
    issue_by_pull = gh_data['issue_by_pull']

    if 'delegation_turns' in tables:
        cols = _columns(conn, 'delegation_turns')
        sel_ev = 'terminal_evidence' if 'terminal_evidence' in cols else 'NULL'
        sel_wc = 'work_completed' if 'work_completed' in cols else '0'
        for scope, rk, thread_id, turn_id, phase, wc, te, started_at, updated_at in conn.execute(
            f'SELECT scope, request_key, thread_id, turn_id, phase, {sel_wc}, {sel_ev}, started_at, updated_at '
            'FROM delegation_turns'
        ):
            turns[(scope or '', rk)] = {
                'thread_id': thread_id,
                'turn_id': turn_id,
                'phase': phase,
                'work_completed': bool(wc),
                'terminal_evidence': te,
                'started_at': float(started_at) if isinstance(started_at, (int, float)) else None,
                'updated_at': float(updated_at) if isinstance(updated_at, (int, float)) else None,
            }

    if 'routing_events' in tables:
        cols = _columns(conn, 'routing_events')
        has_req = 'requested_route' in cols
        has_srv = 'served_route' in cols
        has_rsn = 'reason' in cols
        sel_req = 'requested_route' if has_req else 'NULL'
        sel_srv = 'served_route' if has_srv else 'NULL'
        sel_rsn = 'reason' if has_rsn else 'NULL'
        for rowid, ts, ev_type, tool, channel, req_route, srv_route, level, term_state, rk, reason in conn.execute(
            f'SELECT rowid, ts, type, tool, channel, {sel_req}, {sel_srv}, level, terminal_state, request_key, {sel_rsn} '
            'FROM routing_events ORDER BY ts ASC, rowid ASC'
        ):
            ts_f = float(ts) if isinstance(ts, (int, float)) else None
            if rk:
                prev = routing_by_key.get(rk)
                if prev is None:
                    routing_by_key[rk] = {
                        'ts': ts_f,
                        'channel': channel,
                        'requested_route': req_route,
                        'served_route': srv_route,
                        'level': level,
                        'type': ev_type,
                        'reason': _redact(reason),
                    }
            if ev_type == 'routing_substituted':
                _, raw_req_label = _parse_route(req_route or channel)
                _, raw_srv_label = _parse_route(srv_route or channel)
                substitutions.append({
                    'id': f'substitution:{rowid}',
                    'kind': 'substitution',
                    'ts': ts_f,
                    'ts_source': 'routing_events.ts' if ts_f is not None else 'none',
                    'repo': None,
                    'number': None,
                    'subject_kind': None,
                    'issue': None,
                    'from': _family(req_route or channel),
                    'raw_from': raw_req_label,
                    'to': _family(srv_route or channel),
                    'raw_to': raw_srv_label,
                    'state': str(term_state or 'substituted').lower(),
                    'request_key': rk,
                    'level': level,
                    'tool': tool,
                    'reason': _redact(reason),
                    'link_source': 'none',
                    'link_basis': 'none',
                })

    if 'delegation_requests' in tables:
        raw_rows = conn.execute(
            'SELECT scope, request_key, parent, root, depth, state, result, acknowledged '
            'FROM delegation_requests'
        ).fetchall()
        for scope, rk, *_ in raw_rows:
            if rk:
                scope_counts_by_key[str(rk)] += 1

        for scope, rk, parent, root, depth, state, raw_result, acked in raw_rows:
            scope_s = scope or ''
            rk_s = str(rk or '')
            res_obj = _safe_json_obj(raw_result)
            turn = turns.get((scope_s, rk_s))
            route = routing_by_key.get(rk_s)

            backend = None
            if res_obj:
                backend = res_obj.get('backend') or res_obj.get('channel')
            if not backend and route:
                backend = route.get('served_route') or route.get('channel')
            _, raw_backend_label = _parse_route(backend)
            _, raw_req_label = _parse_route((route or {}).get('requested_route'))
            _, raw_srv_label = _parse_route((route or {}).get('served_route'))
            caller = res_obj.get('caller_backend') if res_obj else None
            thread_id = (turn or {}).get('thread_id') or (res_obj or {}).get('thread_id')
            phase = (turn or {}).get('phase') or (res_obj or {}).get('phase')
            term_ev = (turn or {}).get('terminal_evidence') or (res_obj or {}).get('terminal_evidence')
            if term_ev in _TERMINAL_PROVEN:
                turn_completed = True
            elif turn and turn.get('phase') in ('active', 'interrupted', 'awaiting_approval', 'owner_unavailable'):
                turn_completed = False
            else:
                turn_completed = None

            ts = None
            ts_source = 'none'
            duration_s = None
            if turn and turn.get('started_at') is not None:
                ts = turn['started_at']
                ts_source = 'delegation_turns.started_at'
                if term_ev in _TERMINAL_PROVEN and turn.get('updated_at') is not None:
                    duration_s = max(0.0, turn['updated_at'] - turn['started_at'])
            elif turn and turn.get('updated_at') is not None:
                ts = turn['updated_at']
                ts_source = 'delegation_turns.updated_at'
            elif route and route.get('ts') is not None:
                ts = route['ts']
                ts_source = 'routing_events.ts'
            elif res_obj and isinstance(res_obj.get('duration_ms'), (int, float)):
                duration_s = max(0.0, float(res_obj['duration_ms']) / 1000.0)

            # Résolution stricte des liens : exact / inferred / none.
            link_source = 'none'
            link_basis = 'none'
            repo = None
            number = None
            subject_kind = None
            issue = None

            rec_list = recorded_by_key.get(rk_s) or []
            if len(rec_list) == 1 and scope_counts_by_key.get(rk_s) == 1:
                rec = rec_list[0]
                if rec.get('repo') and rec.get('number') is not None:
                    repo, number = rec['repo'], rec['number']
                    subject_kind = 'pull'
                    issue = issue_by_pull.get((repo, number))
                    link_source, link_basis = 'exact', 'gh_recorded_delegations'

            if link_source == 'none' and res_obj:
                rs = res_obj.get('review_source')
                if isinstance(rs, dict) and isinstance(rs.get('issue'), int) and rs['issue'] > 0:
                    repo = _norm_repo(rs.get('repo'))
                    number = int(rs['issue'])
                    subject_kind = 'issue'
                    issue = number
                    link_source, link_basis = 'exact', 'review_source.issue'

            if link_source == 'none':
                inf_repo, inf_num = _infer_from_request_key(rk_s, number_to_repos)
                if inf_repo and inf_num is not None:
                    repo, number = inf_repo, inf_num
                    subject_kind = 'pr_or_issue'
                    link_source, link_basis = 'inferred', 'request_key_pattern'

            status_val = str(state or 'unknown').lower()
            reason_val = None
            if res_obj:
                reason_val = _redact(res_obj.get('error') or res_obj.get('dispatch_error')
                                     or res_obj.get('final_reason') or res_obj.get('delivery_reason'))
            if not reason_val and route:
                reason_val = route.get('reason')

            item_id = f'delegation:{_scope_hash(scope_s)}:{rk_s}'
            item = {
                'id': item_id,
                'kind': 'delegation',
                'ts': ts,
                'ts_source': ts_source,
                'repo': repo,
                'number': number,
                'subject_kind': subject_kind,
                'issue': issue,
                'from': _family(caller),
                'raw_from': caller or None,
                'to': _family(backend),
                'raw_to': raw_backend_label,
                'parent_to': None,
                'raw_parent_to': None,
                'state': status_val,
                'acknowledged': bool(acked),
                'request_key': rk_s,
                'scope': scope_s,
                'parent': parent or None,
                'root': root or rk_s,
                'depth': int(depth) if isinstance(depth, int) else 0,
                'thread_id': thread_id,
                'phase': phase,
                'turn_completed': turn_completed,
                'terminal_evidence': term_ev,
                'duration_s': round(duration_s, 1) if duration_s is not None else None,
                'result_sha256': None,
                '_raw_result': raw_result if isinstance(raw_result, str) and raw_result else None,
                'requested_route': raw_req_label,
                'served_route': raw_srv_label,
                'reason': reason_val,
                'link_source': link_source,
                'link_basis': link_basis,
            }
            delegations.append(item)
            by_scope_key[(scope_s, rk_s)] = item

        # Second passage : renseigner parent_to (pour filtrer les arêtes Chaînes) et l'héritage de lien.
        for item in delegations:
            if item['parent']:
                direct_parent = by_scope_key.get((item['scope'], item['parent']))
                if direct_parent:
                    item['parent_to'] = direct_parent.get('to')
                    item['raw_parent_to'] = direct_parent.get('raw_to')
            if item['link_source'] != 'none' or not item['parent']:
                continue
            visited = {item['request_key']}
            cur_parent = item['parent']
            while cur_parent and cur_parent not in visited:
                visited.add(cur_parent)
                parent_item = by_scope_key.get((item['scope'], cur_parent))
                if not parent_item:
                    break
                if parent_item['link_source'] != 'none' and parent_item['number'] is not None:
                    item['repo'] = parent_item['repo']
                    item['number'] = parent_item['number']
                    item['subject_kind'] = parent_item['subject_kind']
                    item['issue'] = parent_item['issue']
                    item['link_source'] = 'inferred'
                    item['link_basis'] = 'parent_chain'
                    break
                cur_parent = parent_item['parent']

        # Compléter les substitutions ayant un lien exact ou inféré par request_key unique.
        for sub in substitutions:
            rk_s = sub.get('request_key')
            if not rk_s or scope_counts_by_key.get(rk_s) != 1:
                continue
            match_item = next((d for d in delegations if d['request_key'] == rk_s), None)
            if match_item and match_item['link_source'] != 'none':
                sub['repo'] = match_item['repo']
                sub['number'] = match_item['number']
                sub['subject_kind'] = match_item['subject_kind']
                sub['issue'] = match_item['issue']
                sub['link_source'] = 'inferred'
                sub['link_basis'] = 'routing_request_key'

    return {'delegations': delegations, 'substitutions': substitutions, 'by_scope_key': by_scope_key}


def _chain_edges(delegations, by_scope_key):
    edges = []
    for child in delegations:
        if not child.get('parent'):
            continue
        parent = by_scope_key.get((child['scope'], child['parent']))
        if not parent:
            continue
        edges.append({
            'from': parent.get('to'),
            'to': child.get('to'),
            'state': child.get('state'),
            'ts': child.get('ts'),
            'repo': child.get('repo'),
            'number': child.get('number'),
            'link_source': child.get('link_source'),
            'search_text': f"{parent.get('request_key')} {child.get('request_key')}",
        })
    return edges


def _matches(item, *, repo=None, number=None, link='all', days=0, now=None,
             search='', from_h=None, to_h=None, check_edge=True, edge_from_field='from'):
    if repo == NO_REPO_FILTER:
        if item.get('repo') is not None:
            return False
    elif repo and (item.get('repo') or '') != repo:
        return False
    if number is not None and item.get('number') != number and item.get('issue') != number:
        return False
    if link != 'all' and item.get('link_source') != link:
        return False
    if days and days > 0:
        ts = item.get('ts')
        cutoff = (time.time() if now is None else now) - days * 86400
        if ts is None or ts < cutoff:
            return False
    if check_edge and from_h is not None:
        src_val = item.get(edge_from_field)
        if from_h == UNKNOWN_FILTER:
            if src_val is not None:
                return False
        elif src_val != from_h:
            return False
    if check_edge and to_h is not None:
        if to_h == UNKNOWN_FILTER:
            if item.get('to') is not None:
                return False
        elif item.get('to') != to_h:
            return False
    if search:
        needle = search.lower()
        state_val = str(item.get('state') or '').lower()
        link_val = str(item.get('link_source') or '').lower()
        from_val = str(item.get(edge_from_field) or item.get('from') or '').lower()
        to_val = str(item.get('to') or '').lower()
        hay = ' '.join(str(x or '') for x in (
            item.get('repo'), item.get('number'), item.get('issue'),
            item.get('request_key'), item.get('thread_id'), item.get('head_sha'),
            item.get('from'), item.get('raw_from'), item.get('parent_to'),
            item.get('to'), item.get('raw_to'), item.get('requested_route'), item.get('served_route'),
            item.get('state'), _STATE_SEARCH_FR.get(state_val, ''),
            item.get('link_source'), _LINK_SEARCH_FR.get(link_val, ''),
            _HARNESS_SEARCH_FR.get(from_val, ''), _HARNESS_SEARCH_FR.get(to_val, ''),
            item.get('reason'), item.get('link_basis'),
            item.get('search_text'),
            'auto-revue auto revue' if (item.get('kind') == 'review' and item.get('from') and item.get('from') == item.get('to')) else '',
        )).lower()
        if needle not in hay:
            return False
    return True


def _aggregate_edges(layer, rows):
    grouped = {}
    for row in rows:
        key = (row.get('from'), row.get('to'))
        entry = grouped.get(key)
        if entry is None:
            entry = {'kind': layer, 'from': key[0], 'to': key[1], 'count': 0}
            if layer == 'reviews':
                entry['verdicts'] = {}
            elif layer == 'requests':
                entry['statuses'] = {}
            else:
                entry['states'] = {}
            grouped[key] = entry
        entry['count'] += 1
        state = str(row.get('state') or 'unknown').lower()
        bucket = 'verdicts' if layer == 'reviews' else ('statuses' if layer == 'requests' else 'states')
        entry[bucket][state] = entry[bucket].get(state, 0) + 1
    return sorted(grouped.values(), key=lambda e: (-e['count'], e['from'] or 'zzz', e['to'] or 'zzz'))


def _build_subjects(all_items):
    buckets = {}
    for item in all_items:
        num = item.get('number')
        if num is None:
            continue
        repo = item.get('repo')
        link = item.get('link_source', 'none')
        if link == 'none':
            continue
        key = (repo, num)
        entry = buckets.get(key)
        if entry is None:
            entry = {
                'repo': repo,
                'number': num,
                'issue': item.get('issue'),
                'last_activity': None,
                'has_exact': False,
                'has_inferred': False,
                'counts': {'reviews': 0, 'requests': 0, 'exact_delegations': 0,
                           'inferred_delegations': 0, 'substitutions': 0},
            }
            buckets[key] = entry
        if item.get('issue') and not entry['issue']:
            entry['issue'] = item['issue']
        ts = item.get('ts')
        if ts is not None and (entry['last_activity'] is None or ts > entry['last_activity']):
            entry['last_activity'] = ts
        if link == 'exact':
            entry['has_exact'] = True
        elif link == 'inferred':
            entry['has_inferred'] = True
        kind = item.get('kind')
        if kind == 'review':
            entry['counts']['reviews'] += 1
        elif kind == 'request':
            entry['counts']['requests'] += 1
        elif kind == 'delegation':
            if link == 'exact':
                entry['counts']['exact_delegations'] += 1
            else:
                entry['counts']['inferred_delegations'] += 1
        elif kind == 'substitution':
            entry['counts']['substitutions'] += 1
    out = []
    for entry in buckets.values():
        entry['link_source'] = 'exact' if entry.pop('has_exact') else 'inferred'
        entry.pop('has_inferred')
        out.append(entry)
    return sorted(out, key=lambda s: (-(s['last_activity'] or 0.0), s['repo'] or 'zzz', -s['number']))


def _sort_key(item):
    ts = item.get('ts')
    return (0 if ts is not None else 1, -(ts or 0.0), item.get('id') or '')


def _materialize_item(item, compute_sha=False):
    out = {k: v for k, v in item.items() if k != '_raw_result'}
    if compute_sha:
        raw = item.get('_raw_result')
        if raw:
            out['result_sha256'] = hashlib.sha256(raw.encode('utf-8', errors='replace')).hexdigest()
    return out


def _build_chain(target, by_scope_key):
    scope = target['scope']
    root_key = target.get('root') or target['request_key']
    members = {
        d['request_key']: d for (sc, _), d in by_scope_key.items()
        if sc == scope and (d.get('root') or d['request_key']) == root_key
    }
    children = defaultdict(list)
    roots = []
    for rk, node in members.items():
        parent_rk = node.get('parent')
        if parent_rk and parent_rk in members and parent_rk != rk:
            children[parent_rk].append(rk)
        else:
            roots.append(rk)
    sort_rk = lambda r: (members[r].get('ts') or 0.0, r)
    roots.sort(key=sort_rk)
    for rk in children:
        children[rk].sort(key=sort_rk)

    seen = set()
    ordered = []

    def _visit(rk, dfs_depth):
        if rk in seen:
            return
        seen.add(rk)
        node = members[rk]
        ordered.append({
            'id': node['id'],
            'request_key': node['request_key'],
            'parent': node.get('parent'),
            'depth': dfs_depth,
            'recorded_depth': node.get('depth', 0),
            'to': node.get('to'),
            'raw_to': node.get('raw_to'),
            'state': node.get('state'),
            'ts': node.get('ts'),
            'selected': node['id'] == target['id'],
            'absent': False,
        })
        for child_rk in children.get(rk, []):
            _visit(child_rk, dfs_depth + 1)

    for rk in roots:
        _visit(rk, 0)
    # Cycles éventuels sans racine : ajouter tous les membres restants.
    for rk in sorted(members.keys(), key=sort_rk):
        _visit(rk, 0)

    parent_missing = bool(target.get('parent') and (scope, target['parent']) not in by_scope_key)
    if parent_missing:
        ordered.insert(0, {
            'id': None,
            'request_key': target['parent'],
            'parent': None,
            'depth': max(0, target.get('depth', 1) - 1),
            'recorded_depth': max(0, target.get('depth', 1) - 1),
            'to': None,
            'raw_to': None,
            'state': 'absent',
            'ts': None,
            'selected': False,
            'absent': True,
        })
    return ordered


def load_all(state_dir, gh_state_path):
    sources = []
    ex_path = Path(state_dir).expanduser() / 'expert.sqlite'
    gh_conn, gh_status = _open_source(gh_state_path)
    sources.append({'id': 'gh-state', 'status': gh_status})
    if gh_conn is not None:
        try:
            gh_data = _load_gh(gh_conn)
        except sqlite3.OperationalError as exc:
            sources[-1]['status'] = 'locked' if 'locked' in str(exc).lower() else 'error'
            gh_data = {'reviews': [], 'requests': [], 'recorded_by_key': defaultdict(list),
                       'number_to_repos': defaultdict(set), 'issue_by_pull': {}}
        finally:
            gh_conn.close()
    else:
        gh_data = {'reviews': [], 'requests': [], 'recorded_by_key': defaultdict(list),
                   'number_to_repos': defaultdict(set), 'issue_by_pull': {}}

    ex_conn, ex_status = _open_source(ex_path)
    sources.append({'id': 'expert', 'status': ex_status})
    if ex_conn is not None:
        try:
            ex_data = _load_expert(ex_conn, gh_data)
        except sqlite3.OperationalError as exc:
            sources[-1]['status'] = 'locked' if 'locked' in str(exc).lower() else 'error'
            ex_data = {'delegations': [], 'substitutions': [], 'by_scope_key': {}}
        finally:
            ex_conn.close()
    else:
        ex_data = {'delegations': [], 'substitutions': [], 'by_scope_key': {}}

    ok_count = sum(1 for s in sources if s['status'] == 'ok')
    if ok_count == len(sources):
        status = 'ok'
    elif ok_count > 0:
        status = 'partial'
    else:
        status = 'unavailable'
    return status, sources, gh_data, ex_data


def query_history(state_dir, gh_state_path, *, kind='all', layer='reviews',
                  repo=None, number=None, link='all', days=0, search='',
                  from_h=None, to_h=None, limit=DEFAULT_LIMIT, cursor=None,
                  detail_id=None, no_facets=False, now=None):
    status, sources, gh_data, ex_data = load_all(state_dir, gh_state_path)
    all_items = (
        gh_data['reviews'] + gh_data['requests']
        + ex_data['delegations'] + ex_data['substitutions']
    )

    if detail_id:
        for item in all_items:
            if item['id'] == detail_id:
                payload = _materialize_item(item, compute_sha=True)
                if item['kind'] == 'delegation':
                    payload['chain'] = _build_chain(item, ex_data['by_scope_key'])
                return {
                    'schema_version': SCHEMA_VERSION,
                    'status': status,
                    'generated_at': time.time() if now is None else now,
                    'sources': sources,
                    'item': payload,
                }
        return {
            'schema_version': SCHEMA_VERSION,
            'status': 'not_found',
            'generated_at': time.time() if now is None else now,
            'sources': sources,
            'item': None,
        }

    # Sujets disponibles indépendamment du filtre de sujet courant (sauf --no-facets).
    subjects = [] if no_facets else _build_subjects(all_items)

    # Ensemble de la couche sélectionnée pour le graphe/matrice (toujours 1 seule couche sémantique).
    chain_rows = _chain_edges(ex_data['delegations'], ex_data['by_scope_key'])
    if no_facets:
        edges = []
    else:
        layer_sources = {
            'reviews': gh_data['reviews'],
            'requests': gh_data['requests'],
            'chains': chain_rows,
            'substitutions': ex_data['substitutions'],
        }
        base_layer_rows = [
            r for r in layer_sources.get(layer, [])
            if _matches(r, repo=repo, number=number, link=link, days=days, now=now,
                        search=search, check_edge=False)
        ]
        edges = _aggregate_edges(layer, base_layer_rows)

    # Table filtrée selon l'onglet kind + filtre de couche/arête éventuel.
    edge_from_field = 'from'
    if kind == 'reviews':
        pool = gh_data['reviews']
    elif kind == 'requests':
        pool = gh_data['requests']
    elif kind == 'delegations':
        pool = ex_data['delegations']
    elif kind == 'chains':
        pool = [d for d in ex_data['delegations'] if d.get('parent')]
        edge_from_field = 'parent_to'
    elif kind == 'substitutions':
        pool = ex_data['substitutions']
    else:
        pool = all_items

    # Compter les éléments sans date qui correspondent aux autres filtres.
    undated_total = sum(
        1 for r in pool
        if r.get('ts') is None and _matches(
            r, repo=repo, number=number, link=link, days=0, now=now,
            search=search, from_h=from_h, to_h=to_h, edge_from_field=edge_from_field,
        )
    )
    matched = [
        r for r in pool
        if _matches(r, repo=repo, number=number, link=link, days=days, now=now,
                    search=search, from_h=from_h, to_h=to_h, edge_from_field=edge_from_field)
    ]
    matched.sort(key=_sort_key)

    # Pagination stable par curseur opaque (curseur périmé -> cursor_expired: True, items: []).
    start = 0
    cursor_expired = False
    if cursor:
        found_idx = None
        for idx, item in enumerate(matched):
            if item['id'] == cursor:
                found_idx = idx
                break
        if found_idx is None:
            cursor_expired = True
        else:
            start = found_idx + 1
    bounded_limit = max(1, min(MAX_LIMIT, int(limit)))
    if cursor_expired:
        page = []
        next_cursor = None
    else:
        raw_page = matched[start:start + bounded_limit]
        page = [_materialize_item(item, compute_sha=False) for item in raw_page]
        next_cursor = page[-1]['id'] if (start + bounded_limit) < len(matched) and page else None

    unlinked_count = sum(1 for r in matched if r.get('link_source') == 'none')
    inferred_count = sum(1 for r in matched if r.get('link_source') == 'inferred')
    exact_count = sum(1 for r in matched if r.get('link_source') == 'exact')
    unknown_author = sum(1 for r in gh_data['reviews'] if r.get('from') is None)
    global_unlinked = sum(1 for r in all_items if r.get('link_source') == 'none')
    global_exact = sum(1 for r in all_items if r.get('link_source') == 'exact')
    global_inferred = sum(1 for r in all_items if r.get('link_source') == 'inferred')
    undated_excluded = undated_total if (days and days > 0) else 0

    totals_filtered = {
        'matched': len(matched),
        'exact': exact_count,
        'inferred': inferred_count,
        'unlinked': unlinked_count,
        'undated': undated_total,
        'undated_excluded': undated_excluded,
    }
    totals_global = {
        'all': len(all_items),
        'reviews': len(gh_data['reviews']),
        'requests': len(gh_data['requests']),
        'delegations': len(ex_data['delegations']),
        'chains': len(chain_rows),
        'substitutions': len(ex_data['substitutions']),
        'exact': global_exact,
        'inferred': global_inferred,
        'unlinked': global_unlinked,
        'unknown_author_reviews': unknown_author,
    }
    # Conserve `totals` pour compatibilité ascendante.
    totals = dict(totals_filtered)
    totals.update({k: totals_global[k] for k in ('reviews', 'requests', 'delegations', 'chains', 'substitutions', 'unknown_author_reviews')})

    return {
        'schema_version': SCHEMA_VERSION,
        'status': status,
        'generated_at': time.time() if now is None else now,
        'sources': sources,
        'kind': kind,
        'layer': layer,
        'cursor_expired': cursor_expired,
        'totals': totals,
        'totals_filtered': totals_filtered,
        'totals_global': totals_global,
        'subjects': subjects,
        'edges': edges,
        'items': page,
        'next_cursor': next_cursor,
    }


def main(root, argv=None):
    parser = argparse.ArgumentParser(
        prog='reprise delegation-history',
        description='Historique unifié des délégations et revues en lecture seule (#874).',
    )
    parser.add_argument('--state', default=None, help="Dossier d'état Reprise")
    parser.add_argument('--gh-state', default=None, help='Chemin gh-state.sqlite')
    parser.add_argument('--kind', choices=VALID_KINDS, default='all')
    parser.add_argument('--layer', choices=VALID_LAYERS, default='reviews')
    parser.add_argument('--repo', default=None)
    parser.add_argument('--number', type=int, default=None)
    parser.add_argument('--link', choices=VALID_LINKS, default='all')
    parser.add_argument('--from', dest='from_h', default=None)
    parser.add_argument('--to', dest='to_h', default=None)
    parser.add_argument('--days', type=int, default=0)
    parser.add_argument('--search', default='')
    parser.add_argument('--limit', type=int, default=DEFAULT_LIMIT)
    parser.add_argument('--cursor', default=None)
    parser.add_argument('--detail', default=None)
    parser.add_argument('--no-facets', action='store_true')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)

    state_dir = Path(args.state).expanduser() if args.state else app_paths.state_directory(root)
    gh_state = args.gh_state or reprise_gh_state.DEFAULT_STATE_PATH
    result = query_history(
        state_dir, gh_state,
        kind=args.kind, layer=args.layer,
        repo=args.repo, number=args.number, link=args.link,
        days=args.days, search=args.search,
        from_h=args.from_h, to_h=args.to_h,
        limit=args.limit, cursor=args.cursor, detail_id=args.detail,
        no_facets=args.no_facets,
    )
    json.dump(result, sys.stdout, ensure_ascii=False, indent=None if args.json else 2)
    sys.stdout.write('\n')
    return 0
