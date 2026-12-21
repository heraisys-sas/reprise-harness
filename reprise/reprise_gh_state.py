# -*- coding: utf-8 -*-
"""Consolidated GH state registry gh-state.sqlite (reviews + work), Phase 3a D07.

Preserves gh-actors.sqlite as a strictly separate identity/trust boundary.
Python 3.9 compatible, zero external dependencies.
"""
import os
import sqlite3
import stat
import sys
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


def _has_table(path, table):
    try:
        with sqlite_wal_kit.connect_ro_wal_safe(path, timeout=1.0) as conn:
            if conn is None:
                return False
            return conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone() is not None
    except (OSError, sqlite3.Error):
        return False


def resolve_existing_read_path(explicit_path=None, state_path=None,
                               legacy_filename=LEGACY_WORK_FILENAME, required_table=None):
    """Pick gh-state.sqlite if present (and containing required_table), else fall back to legacy file."""
    if explicit_path:
        candidate = os.path.abspath(explicit_path)
        if os.path.isfile(candidate):
            if required_table is None or _has_table(candidate, required_table):
                return candidate
        # If caller passed default/legacy path and the sibling has the table, resolve cleanly.
        base = os.path.dirname(candidate)
        alt_name = legacy_filename if os.path.basename(candidate) == DEFAULT_STATE_FILENAME else DEFAULT_STATE_FILENAME
        alt = os.path.join(base, alt_name)
        if os.path.isfile(alt) and (required_table is None or _has_table(alt, required_table)):
            return alt
        return candidate
    primary = os.path.abspath(state_path or DEFAULT_STATE_PATH)
    if os.path.isfile(primary) and (required_table is None or _has_table(primary, required_table)):
        return primary
    legacy = os.path.join(os.path.dirname(primary), legacy_filename)
    if os.path.isfile(legacy) and (required_table is None or _has_table(legacy, required_table)):
        return legacy
    return primary


def migrate_legacy_tables(db, target_path, legacy_filename, tables):
    """Idempotently copy rows from a legacy sibling SQLite file into gh-state.sqlite without deleting it."""
    if os.path.basename(os.path.abspath(target_path)) != DEFAULT_STATE_FILENAME:
        return False
    marker = 'legacy_imported:%s' % legacy_filename
    db.execute(sqlite_wal_kit.SCHEMA_MIGRATIONS_SQL)
    legacy_path = os.path.join(os.path.dirname(os.path.abspath(target_path)), legacy_filename)
    try:
        info = os.lstat(legacy_path)
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        sys.stderr.write('reprise_gh_state: legacy %s skipped (non-regular, symlink, or owner mismatch)\n' % legacy_filename)
        return False
    if os.path.islink(legacy_path):
        sys.stderr.write('reprise_gh_state: legacy %s skipped (symlink)\n' % legacy_filename)
        return False
    db.execute('BEGIN IMMEDIATE')
    try:
        already = db.execute(
            'SELECT 1 FROM schema_migrations WHERE component=?', (marker,)
        ).fetchone()
        if already is not None:
            db.execute('COMMIT')
            return False
        with sqlite_wal_kit.connect_ro_wal_safe(legacy_path, timeout=2.0) as src:
            if src is None:
                db.execute('COMMIT')
                return False
            src_tables = {
                row[0] for row in src.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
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
                if not rows:
                    continue
                dst_before = db.execute('SELECT COUNT(*) FROM %s' % table).fetchone()[0]
                placeholders = ', '.join('?' for _ in shared)
                db.executemany(
                    'INSERT OR IGNORE INTO %s(%s) VALUES (%s)' % (table, col_sql, placeholders),
                    rows,
                )
                if dst_before == 0:
                    dst_after = db.execute('SELECT COUNT(*) FROM %s' % table).fetchone()[0]
                    if dst_after < len(rows):
                        raise sqlite3.IntegrityError(
                            'Legacy migration incomplete for %s: %d/%d' % (table, dst_after, len(rows))
                        )
        db.execute(
            'INSERT INTO schema_migrations(component, version, applied_at) VALUES (?,?,?)',
            (marker, 1, time.time()),
        )
        db.execute('COMMIT')
        return True
    except BaseException:
        if db.in_transaction:
            db.execute('ROLLBACK')
        raise
