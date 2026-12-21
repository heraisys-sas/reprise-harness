"""Read-only summaries for App Intents (Siri, Raccourcis); no write, no model, no delegation."""
import contextlib
import json
from pathlib import Path
import sqlite3
import time

import run_status

BLOCKED = frozenset(('needs_review', 'failed', 'needs_path', 'waiting_quota', 'quota_blocked', 'needs_input',
                     'blocked_trust', 'blocked_auth', 'blocked_owner', 'blocked_parent', 'blocked_session',
                     'blocked_permission', 'engine_unavailable', 'stopped'))
ACTIVE = frozenset(('launching', 'running'))
EXCERPT = 280


def _readonly(path):
    path = Path(path)
    if not path.is_file():
        return None
    import sqlite_wal_kit
    conn = sqlite_wal_kit.connect_ro_managed(path, timeout=1)
    if conn is not None:
        conn.row_factory = sqlite3.Row
    return conn


def _query(db, sql, args=()):
    try:
        return db.execute(sql, args).fetchall()
    except sqlite3.OperationalError:  # Table not created yet: nothing observed.
        return []


def _plural(count, word):
    return f"{count} {word}{'s' if count > 1 else ''}"


def _age(seconds):
    minutes = max(0, int(seconds // 60))
    if minutes < 60:
        return f'{minutes} min'
    return f'{minutes // 60} h' if minutes < 2880 else f'{minutes // 1440} j'


def summary(state, now=None):
    now = time.time() if now is None else now
    db = _readonly(Path(state) / 'tasks.sqlite')
    if db is None:
        return {'status': 'empty', 'dialog': 'Aucun état local Reprise pour l’instant.'}
    with contextlib.closing(db):
        try:  # Same effective status as the dashboard (SELECT only, bounded log reads).
            effective = [row['status'] for row in run_status.rows(db, state)]
        except sqlite3.OperationalError:
            effective = [row['status'] for row in _query(db, 'SELECT status FROM tasks')]
        meta = _query(db, "SELECT value FROM scheduler_meta WHERE key='health_anomalies'")
        anomalies = [a for a in (json.loads(meta[0]['value']) if meta else [])
                     if isinstance(a, dict) and not a.get('acknowledged')]
        latest = _query(db, 'SELECT observed_at,data FROM quota_observations WHERE id IN '
                            '(SELECT MAX(id) FROM quota_observations GROUP BY route_key)')
    used, observed = None, None
    for row in latest:
        data = json.loads(row['data'])
        for pool in data.get('pools') or []:
            for window in pool.get('windows') or []:
                value = window.get('used_percent')
                if isinstance(value, (int, float)) and (used is None or value > used):
                    used, observed = value, row['observed_at']
    result = {'status': 'ok', 'sessions': len(effective),
              'blocked': sum(s in BLOCKED for s in effective), 'active': sum(s in ACTIVE for s in effective),
              'anomalies': len(anomalies), 'quota_used_percent': used, 'quota_observed_at': observed}
    parts = [_plural(result['sessions'], 'session') + ' suivie' + ('s' if result['sessions'] > 1 else '')]
    if result['active']:
        parts.append(f"{result['active']} en cours")
    parts.append(_plural(result['blocked'], 'bloquée') if result['blocked'] else 'aucune bloquée')
    parts.append(_plural(result['anomalies'], 'anomalie') if result['anomalies'] else 'aucune anomalie')
    parts.append('quotas non observés' if used is None
                 else f'quota le plus entamé : {round(used)} % (lu il y a {_age(now - observed)})')
    result['dialog'] = ' · '.join(parts) + '.'
    return result


def last_delegation(state):
    db = _readonly(Path(state) / 'expert.sqlite')
    rows = []
    if db is not None:
        with contextlib.closing(db):
            rows = _query(db, '''SELECT r.request_key,r.state,r.result,t.phase,t.updated_at
                FROM delegation_requests r LEFT JOIN delegation_turns t
                ON t.scope=r.scope AND t.request_key=r.request_key
                ORDER BY COALESCE(t.updated_at,0) DESC, r.rowid DESC LIMIT 1''')
    if not rows:
        return {'status': 'empty', 'dialog': 'Aucune délégation enregistrée.'}
    row = rows[0]
    text = None
    if row['result'] is not None:
        value = json.loads(row['result'])
        text = value if isinstance(value, str) else next(
            (value[k] for k in ('answer', 'summary', 'text', 'output') if isinstance(value, dict) and isinstance(value.get(k), str)),
            json.dumps(value, ensure_ascii=False))
        text = ' '.join(text.split())
        if len(text) > EXCERPT:
            text = text[:EXCERPT - 1].rstrip() + '…'
    result = {'status': 'ok', 'request_key': row['request_key'], 'state': row['state'],
              'phase': row['phase'], 'updated_at': row['updated_at'], 'excerpt': text}
    head = 'Dernière délégation : ' + ('résultat enregistré' if row['state'] == 'recorded' else f"état {row['state']}")
    result['dialog'] = head + (f' — {text}' if text else '.')
    return result


def main(state, argv):
    operation = argv[0] if argv else ''
    if operation not in ('intent-status', 'intent-last-delegation') or len(argv) != 1:
        print(json.dumps({'status': 'invalid_request'}))
        return 2
    try:
        value = summary(state) if operation == 'intent-status' else last_delegation(state)
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError):
        value = {'status': 'unavailable', 'dialog': 'État local illisible pour l’instant.'}
    print(json.dumps(value, ensure_ascii=False))
    return 0
