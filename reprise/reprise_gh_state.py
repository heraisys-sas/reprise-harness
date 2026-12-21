# -*- coding: utf-8 -*-
"""Consolidated GH state registry gh-state.sqlite (reviews + work), Phase 3a D07.

Preserves gh-actors.sqlite as a strictly separate identity/trust boundary.
Python 3.9 compatible, zero external dependencies.
"""
import os
import stat
import time

import reprise_gh_actors
import sqlite_wal_kit

DEFAULT_STATE_FILENAME = 'gh-state.sqlite'
DEFAULT_STATE_PATH = os.path.join(reprise_gh_actors.DEFAULT_STATE_DIR, DEFAULT_STATE_FILENAME)
LEGACY_REVIEWS_FILENAME = 'gh-reviews.sqlite'
LEGACY_WORK_FILENAME = 'gh-work.sqlite'


def default_state_path(registry_path=None, explicit_path=None):
    """Single rule for CLI and MCP: explicit path, else sibling gh-state.sqlite, else default."""
    if explicit_path:
        return os.path.abspath(explicit_path)
    if registry_path:
        return os.path.join(os.path.dirname(os.path.abspath(registry_path)), DEFAULT_STATE_FILENAME)
    return DEFAULT_STATE_PATH


def resolve_existing_read_path(explicit_path=None, state_path=None, legacy_filename=LEGACY_WORK_FILENAME):
    """Pick gh-state.sqlite if present, else fall back to legacy file for read-only callers."""
    if explicit_path:
        return os.path.abspath(explicit_path)
    primary = os.path.abspath(state_path or DEFAULT_STATE_PATH)
    if os.path.isfile(primary):
        return primary
    legacy = os.path.join(os.path.dirname(primary), legacy_filename)
    if os.path.isfile(legacy):
        return legacy
    return primary


def migrate_legacy_tables(db, target_path, legacy_filename, tables):
    """Idempotently copy rows from a legacy sibling SQLite file into gh-state.sqlite without deleting it."""
    if os.path.basename(os.path.abspath(target_path)) != DEFAULT_STATE_FILENAME:
        return False
    marker = 'legacy_imported:%s' % legacy_filename
    db.execute(sqlite_wal_kit.SCHEMA_MIGRATIONS_SQL)
    already = db.execute(
        'SELECT 1 FROM schema_migrations WHERE component=?', (marker,)
    ).fetchone()
    if already is not None:
        return False
    legacy_path = os.path.join(os.path.dirname(os.path.abspath(target_path)), legacy_filename)
    try:
        info = os.lstat(legacy_path)
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        return False
    with sqlite_wal_kit.connect_ro_wal_safe(legacy_path, timeout=2.0) as src:
        if src is None:
            return False
        src_tables = {
            row[0] for row in src.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        copies = []
        for table in tables:
            if table not in src_tables:
                continue
            src_cols = [r[1] for r in src.execute('PRAGMA table_info(%s)' % table).fetchall()]
            dst_cols = {r[1] for r in db.execute('PRAGMA table_info(%s)' % table).fetchall()}
            shared = [c for c in src_cols if c in dst_cols]
            if not shared:
                continue
            col_sql = ', '.join(shared)
            rows = src.execute('SELECT %s FROM %s' % (col_sql, table)).fetchall()
            copies.append((table, col_sql, shared, rows))
    db.execute('BEGIN IMMEDIATE')
    try:
        for table, col_sql, shared, rows in copies:
            if not rows:
                continue
            placeholders = ', '.join('?' for _ in shared)
            db.executemany(
                'INSERT OR IGNORE INTO %s(%s) VALUES (%s)' % (table, col_sql, placeholders),
                rows,
            )
        db.execute(
            'INSERT OR IGNORE INTO schema_migrations(component, version, applied_at) VALUES (?,?,?)',
            (marker, 1, time.time()),
        )
        db.execute('COMMIT')
    except BaseException:
        if db.in_transaction:
            db.execute('ROLLBACK')
        raise
    return True
