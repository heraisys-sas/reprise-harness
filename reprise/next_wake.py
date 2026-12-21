"""Prochaine échéance de relance, lisible par le harness : STATE/next-wake.json (#575).

Lecture seule des échéances déjà planifiées (Codex, agy, Claude Code) ; jamais AutoClaw (aucune
échéance fournisseur). Le fichier est toujours réécrit, avec next_due null s'il n'y a rien à
attendre, pour qu'un fichier ancien se distingue d'une absence d'échéance (generated_at).
"""
import datetime as dt
import json
import os
from pathlib import Path
import sqlite3
import time

import agy_continuation
import claude_code_continuation
import scheduler

SCHEMA_VERSION = 1
NAME = 'next-wake.json'
LIMIT = 50


def _rows(db, sql):
    try:
        return db.execute(sql).fetchall()
    except sqlite3.Error:
        return []   # table absente (adaptateur jamais initialisé) : aucune échéance


def candidates(db):
    found = []
    if scheduler.enabled(db):
        for ident, due, status in _rows(db, "SELECT session, due, status FROM tasks "
                                            "WHERE status IN ('ready','waiting_quota')"):
            found.append(('codex', ident, due, status))
    if agy_continuation.enabled(db):
        for ident, due in _rows(db, "SELECT conversation, due FROM agy_continuations WHERE status='scheduled'"):
            found.append(('antigravity', ident, due, 'scheduled'))
    if claude_code_continuation.enabled(db):
        for ident, due in _rows(db, "SELECT session_id, due FROM claude_code_continuations "
                                    "WHERE status='scheduled'"):
            found.append(('claude-code', ident, due, 'scheduled'))
    valid = [item for item in found if isinstance(item[2], (int, float)) and not isinstance(item[2], bool)
             and item[2] == item[2] and abs(item[2]) != float('inf')]
    valid.sort(key=lambda item: item[2])
    return valid


def iso(epoch):
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def document(db, now=None):
    now = time.time() if now is None else now
    items = candidates(db)
    return {'schema_version': SCHEMA_VERSION, 'generated_at': now,
            'next_due': items[0][2] if items else None,
            'next_due_iso': iso(items[0][2]) if items else None,
            'source': items[0][0] if items else None,
            'candidates': [{'source': s, 'id': i, 'due': d, 'due_iso': iso(d), 'status': st}
                           for s, i, d, st in items[:LIMIT]]}


def write(db, state, now=None):
    """Écrit atomiquement STATE/next-wake.json (0600) ; rend le document."""
    data = document(db, now)
    directory = Path(state)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / NAME
    temporary = directory / ('.%s.%d.tmp' % (NAME, os.getpid()))
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    try:
        temporary.unlink()
    except FileNotFoundError:
        pass
    descriptor = os.open(str(temporary), flags, 0o600)
    try:
        with os.fdopen(descriptor, 'w') as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(data, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise
    return data
