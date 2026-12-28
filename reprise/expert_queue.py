"""Bounded cross-bridge FIFO wait queue over expert_active_turns (#781).

Never holds a SQLite transaction while waiting. Dead-owner and expired tickets
are pruned before admission and on every wait tick, so a crashed bridge never
blocks other callers. When a backend reaches `max_queue_depth`, callers receive
an explicit `queue_full` backpressure refusal instead of unbounded waiting.
"""
import sqlite3
import time
import uuid

from delegation_store import owner_alive
import expert_slots

DEFAULT_QUEUE_WAIT_SECONDS = 30.0
MAX_QUEUE_WAIT_SECONDS = 300.0
INITIAL_POLL_SECONDS = 0.05
MAX_POLL_SECONDS = 0.5


def install(db):
    db.execute('''CREATE TABLE IF NOT EXISTS expert_slot_queue(
        backend TEXT NOT NULL,
        ticket_id TEXT PRIMARY KEY,
        request_key TEXT,
        owner TEXT NOT NULL,
        enqueued_at REAL NOT NULL,
        expires_at REAL NOT NULL)''')
    db.execute('''CREATE INDEX IF NOT EXISTS idx_expert_slot_queue_fifo
        ON expert_slot_queue(backend, enqueued_at, ticket_id)''')
    db.execute('''CREATE TABLE IF NOT EXISTS expert_queue_waits(
        scope TEXT NOT NULL,
        request_key TEXT NOT NULL,
        queue_wait_ms INTEGER NOT NULL,
        recorded_at REAL NOT NULL,
        PRIMARY KEY(scope, request_key))''')


def record_wait(db, scope, request_key, wait_ms):
    """Best-effort recording of queue wait time outside the delegation payload (#783)."""
    if not request_key or isinstance(wait_ms, bool) or not isinstance(wait_ms, (int, float)) or wait_ms < 0:
        return
    try:
        with db:
            db.execute(
                'INSERT OR REPLACE INTO expert_queue_waits(scope, request_key, queue_wait_ms, recorded_at) '
                'VALUES (?,?,?,?)',
                (str(scope), str(request_key), int(round(wait_ms)), time.time()))
    except sqlite3.Error:
        pass


def _prune_locked(db, backend=None, now=None):
    now = time.time() if now is None else float(now)
    if backend is not None:
        rows = db.execute(
            'SELECT ticket_id, owner, expires_at FROM expert_slot_queue WHERE backend=?',
            (backend,)).fetchall()
    else:
        rows = db.execute('SELECT ticket_id, owner, expires_at FROM expert_slot_queue').fetchall()
    removed = 0
    for ticket_id, owner, expires_at in rows:
        if expires_at <= now or not owner_alive(owner):
            db.execute('DELETE FROM expert_slot_queue WHERE ticket_id=?', (ticket_id,))
            removed += 1
    return removed


def prune(db, backend=None, now=None):
    with db:
        return _prune_locked(db, backend=backend, now=now)


def depth(db, backend, now=None):
    now = time.time() if now is None else float(now)
    rows = db.execute(
        'SELECT owner, expires_at FROM expert_slot_queue WHERE backend=?',
        (backend,)).fetchall()
    return sum(1 for owner, expires_at in rows if expires_at > now and owner_alive(owner))


def snapshot(db, experts, now=None):
    """Per-backend live occupancy + bounded queue parameters for reprise_backends."""
    now = time.time() if now is None else float(now)
    active = {}
    try:
        for backend, count in db.execute(
                'SELECT backend, COUNT(*) FROM expert_active_turns GROUP BY backend').fetchall():
            active[backend] = count
    except sqlite3.OperationalError:
        pass
    queued = {}
    try:
        for backend, owner, expires_at in db.execute(
                'SELECT backend, owner, expires_at FROM expert_slot_queue').fetchall():
            if expires_at > now and owner_alive(owner):
                queued[backend] = queued.get(backend, 0) + 1
    except sqlite3.OperationalError:
        pass
    out = {}
    for backend, entry in (experts or {}).items():
        out[backend] = {
            'capacity': entry.get('capacity', 1),
            'active': active.get(backend, 0),
            'queued': queued.get(backend, 0),
            'queue_depth': entry.get('queue_depth', 0),
            'queue_wait_seconds': entry.get('queue_wait_seconds', DEFAULT_QUEUE_WAIT_SECONDS),
        }
    return out


def _delete_ticket(db, ticket_id):
    try:
        with db:
            db.execute('DELETE FROM expert_slot_queue WHERE ticket_id=?', (ticket_id,))
    except sqlite3.Error:
        pass


def _is_head(db, backend, ticket_id):
    row = db.execute(
        'SELECT ticket_id FROM expert_slot_queue WHERE backend=? ORDER BY enqueued_at, ticket_id LIMIT 1',
        (backend,)).fetchone()
    return row is not None and row[0] == ticket_id


def _active_thread_slot(db, name, args, backend):
    thread_id = args.get('thread_id')
    if name in ('reprise_followup', 'codex_followup') and isinstance(thread_id, str) and thread_id:
        row = db.execute('SELECT slot FROM expert_active_turns WHERE backend=? AND thread_id=?',
                         (backend, thread_id)).fetchone()
        return row is not None
    return False


def enqueue_or_wait(db, experts, name, args, *, owner, max_queue_depth=None,
                    max_wait_seconds=None, cancel=None, clock=time.monotonic,
                    now_fn=time.time, sleep_fn=None, acquire_fn=None):
    """Strict FIFO bounded wait queue over expert_active_turns.

    New callers never jump ahead of live waiters (followup reuse on an already
    active thread bypasses the queue because it acquires no extra slot).
    """
    backend = args.get('backend', 'codex')
    if not isinstance(backend, str) or not backend:
        backend = 'codex'
    acquire = acquire_fn or (lambda n, a: expert_slots.acquire_slot(db, experts, n, a))
    entry = (experts or {}).get(backend) or {}
    q_depth = entry.get('queue_depth', 0) if max_queue_depth is None else max_queue_depth
    q_wait = entry.get('queue_wait_seconds', DEFAULT_QUEUE_WAIT_SECONDS) if max_wait_seconds is None else max_wait_seconds
    q_depth = int(q_depth)
    q_wait = min(max(float(q_wait), 0.0), MAX_QUEUE_WAIT_SECONDS)

    if _active_thread_slot(db, name, args, backend):
        slot = acquire(name, args)
        if slot is not None:
            return {'status': 'acquired', 'slot': slot, 'backend': backend, 'queued': False, 'waited_seconds': 0.0}

    started = clock()
    deadline = started + q_wait
    ticket_id = uuid.uuid4().hex

    if q_depth <= 0 or q_wait <= 0:
        now = now_fn()
        db_started = not db.in_transaction
        if db_started:
            db.execute('BEGIN IMMEDIATE')
        try:
            _prune_locked(db, backend=backend, now=now)
            current = db.execute(
                'SELECT COUNT(*) FROM expert_slot_queue WHERE backend=?',
                (backend,)).fetchone()[0]
            if db_started:
                db.execute('COMMIT')
        except BaseException:
            if db_started and db.in_transaction:
                db.execute('ROLLBACK')
            raise
        if current == 0:
            slot = acquire(name, args)
            if slot is not None:
                return {'status': 'acquired', 'slot': slot, 'backend': backend, 'queued': False, 'waited_seconds': 0.0}
        return {'status': 'busy', 'slot': None, 'backend': backend, 'queue_state': 'disabled'}

    # Atomic check-and-ticket before trying acquire(): prevents a later caller
    # from jumping ahead of a waiter that failed acquire() before enqueueing.
    db_started = not db.in_transaction
    if db_started:
        db.execute('BEGIN IMMEDIATE')
    try:
        now = now_fn()
        expires_at = now + q_wait
        _prune_locked(db, backend=backend, now=now)
        current = db.execute(
            'SELECT COUNT(*) FROM expert_slot_queue WHERE backend=?',
            (backend,)).fetchone()[0]
        if current >= q_depth:
            if db_started:
                db.execute('ROLLBACK')
            return {
                'status': 'queue_full', 'slot': None, 'backend': backend,
                'reason_code': 'queue_full', 'queue_depth': current,
                'max_queue_depth': q_depth, 'waited_seconds': 0.0,
            }
        db.execute(
            'INSERT INTO expert_slot_queue(backend, ticket_id, request_key, owner, enqueued_at, expires_at) '
            'VALUES (?,?,?,?,?,?)',
            (backend, ticket_id, args.get('request_key'), str(owner), now, expires_at))
        if db_started:
            db.execute('COMMIT')
    except BaseException:
        if db_started and db.in_transaction:
            db.execute('ROLLBACK')
        raise

    delay = INITIAL_POLL_SECONDS
    first_try = True
    try:
        while True:
            if cancel is not None and cancel.is_set():
                return {
                    'status': 'cancelled', 'slot': None, 'backend': backend,
                    'reason_code': 'cancelled', 'waited_seconds': round(clock() - started, 3),
                }
            prune(db, backend=backend, now=now_fn())
            if _is_head(db, backend, ticket_id):
                slot = acquire(name, args)
                if slot is not None:
                    return {
                        'status': 'acquired', 'slot': slot, 'backend': backend,
                        'queued': not first_try, 'waited_seconds': round(clock() - started, 3),
                    }
            first_try = False
            remaining = deadline - clock()
            if remaining <= 0:
                return {
                    'status': 'queue_timeout', 'slot': None, 'backend': backend,
                    'reason_code': 'queue_timeout', 'max_wait_seconds': q_wait,
                    'waited_seconds': round(clock() - started, 3),
                }
            step = min(delay, remaining)
            if cancel is not None:
                if cancel.wait(step):
                    return {
                        'status': 'cancelled', 'slot': None, 'backend': backend,
                        'reason_code': 'cancelled', 'waited_seconds': round(clock() - started, 3),
                    }
            elif sleep_fn is not None:
                sleep_fn(step)
            else:
                time.sleep(step)
            delay = min(delay * 2, MAX_POLL_SECONDS)
    finally:
        _delete_ticket(db, ticket_id)
