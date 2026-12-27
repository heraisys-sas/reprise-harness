"""Concurrency slot acquisition, terminal release and undispatched Codex release."""
import sqlite3
import time

from delegation_store import owner_alive

# Refusals recorded before any native dispatch (#265).
PRE_DISPATCH_REFUSALS = (
    'quota_blocked', 'billing_unverified', 'blocked_auth', 'engine_unavailable',
    'dispatch_refused', 'busy', 'blocked_owner', 'blocked_session',
)


def account_key(db, values, backend):
    if backend not in ('codex', 'codex-cli', 'codex-server', 'codex-parent'):
        return None
    try:
        import quota_knowledge
        row = db.execute("SELECT value FROM quota_identity_meta WHERE key='local_salt'").fetchone()
        if not row:
            return None
        data = quota_knowledge.Registry(db, initialize=False).latest(backend, values)
    except (ValueError, OSError, KeyError, sqlite3.OperationalError):
        return None
    return (data or {}).get('account_key')


def acquire_slot(db, experts, name, args):
    backend = args.get('backend', 'codex')
    if not isinstance(backend, str) or not backend:
        backend = 'codex'
    now = time.time()
    thread_id = args.get('thread_id')
    if name in ('reprise_followup', 'codex_followup') and isinstance(thread_id, str) and thread_id:
        row = db.execute('SELECT slot, request_key FROM expert_active_turns WHERE backend=? AND thread_id=?',
                         (backend, thread_id)).fetchone()
        if row:
            db.execute('UPDATE expert_active_turns SET heartbeat_at=? WHERE backend=? AND slot=?',
                       (now, backend, row[0]))
            db.commit()
            return (backend, row[0], None)
    entry = experts.get(backend)
    capacity = entry['capacity'] if entry else 1
    for index in range(capacity):
        slot = str(index)
        try:
            db.execute(
                'INSERT INTO expert_active_turns(backend, slot, thread_id, request_key, started_at, heartbeat_at) '
                'VALUES (?,?,?,?,?,?)',
                (backend, slot, thread_id if isinstance(thread_id, str) else None,
                 args.get('request_key'), now, now))
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            continue
        return (backend, slot, args.get('request_key'))
    return None


def release_slot(db, slot):
    backend, name, key = slot
    if key is None:
        # Remove orphan NULL-key slots inserted before admission failed (#244).
        db.execute('DELETE FROM expert_active_turns WHERE backend=? AND slot=? AND request_key IS NULL',
                   (backend, name))
    else:
        db.execute('DELETE FROM expert_active_turns WHERE backend=? AND slot=? AND request_key=?',
                   (backend, name, key))
    db.commit()


def release_terminal_slots(db, scope):
    """Release only slots backed by an observed terminal receipt (never by age).

    `indeterminate` is also the state of a turn still running (#767): without a result, its slot
    is released only once the bridge that admitted it is gone."""
    db.execute('''DELETE FROM expert_active_turns WHERE request_key IN (
        SELECT t.request_key FROM expert_active_turns t
        JOIN delegation_turns d ON d.scope=? AND d.request_key=t.request_key
        WHERE d.phase IN ('finished','interrupted'))''', (scope,))
    rows = db.execute('''SELECT t.request_key, r.state, r.result IS NOT NULL, r.admitted_owner
        FROM expert_active_turns t JOIN delegation_requests r ON r.scope=? AND r.request_key=t.request_key
        WHERE r.state IN ('recorded','indeterminate')''', (scope,)).fetchall()
    for key, state, answered, owner in rows:
        if state == 'recorded' or answered or not owner_alive(owner):
            db.execute('DELETE FROM expert_active_turns WHERE request_key=?', (key,))
    db.commit()


def release_undispatched(bridge, key):
    event = bridge.db.execute(
        'SELECT channel, terminal_state FROM routing_events WHERE request_key=? ORDER BY id DESC LIMIT 1',
        (key,)).fetchone()
    if event is None or event[0] != 'codex':
        raise ValueError('Absence of dispatch is only provable for a routed Codex admission')
    evidence = {
        'backend': 'codex',
        'routing_terminal_state': event[1],
        'native_turn': None,
        'pre_dispatch_refusal': event[1] in PRE_DISPATCH_REFUSALS,
    }
    result = bridge.requests.release_undispatched(key, evidence)
    return bridge._bounded_full(key, dict(result, automatic_fallback=False))
