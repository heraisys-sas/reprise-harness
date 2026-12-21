"""Shared SQLite scope, private-file opener, safe-close and additive migration helpers."""
import os
from pathlib import Path
import sqlite3
import stat
import weakref


def resolve_project_scope(project_root):
    root = Path(project_root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError('Project directory required')
    return root, str(root)


def ensure_private_db_file(path):
    """Pre-create or validate a regular 0600 non-symlink SQLite file before connect."""
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError(f'Fichier SQLite non régulier ou propriétaire invalide : {path}')
        if info.st_mode & 0o077:
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def safe_close(*connections):
    for conn in connections:
        if conn is None:
            continue
        try:
            conn.close()
        except sqlite3.Error:
            pass


def open_private_sqlite(path, *, timeout=2.0, wal=False, busy_timeout_ms=None,
                        check_same_thread=True, row_factory=None, readonly=False):
    path = Path(path)
    if readonly:
        db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro',
                             timeout=0, isolation_level=None, uri=True,
                             check_same_thread=check_same_thread)
    else:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        ensure_private_db_file(path)
        db = sqlite3.connect(str(path), timeout=timeout, check_same_thread=check_same_thread)
        if wal:
            db.execute('PRAGMA journal_mode=WAL')
        if busy_timeout_ms is not None:
            db.execute(f'PRAGMA busy_timeout={int(busy_timeout_ms)}')
    if row_factory is not None:
        db.row_factory = row_factory
    return db


def register_safe_close(owner, *connections):
    return weakref.finalize(owner, safe_close, *connections)


def ensure_columns(db, table, definitions):
    """Idempotent additive ALTER TABLE ADD COLUMN for missing columns."""
    existing = {row[1] for row in db.execute(f'PRAGMA table_info({table})')}
    added = []
    for name, ddl in definitions:
        if name not in existing:
            db.execute(f'ALTER TABLE {table} ADD COLUMN {name} {ddl}')
            added.append(name)
    return added


def bounded_str(value, name, maximum, *, exc_type=ValueError):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise exc_type(f'Invalid {name}')
    return value


def validate_limit(limit, minimum=1, maximum=100, *, exc_type=ValueError):
    if isinstance(limit, bool) or not isinstance(limit, int) or not (minimum <= limit <= maximum):
        raise exc_type(f'Limit must be an integer in [{minimum}, {maximum}]')
    return limit
