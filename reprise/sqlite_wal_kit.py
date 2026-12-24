# -*- coding: utf-8 -*-
"""Shared SQLite WAL, schema_migrations and WAL-safe RO reader helpers (Phase 3a, D07).

Python 3.9 compatible, zero external dependencies (used by reprise_gh* scripts).
Never alters connection isolation_level/autocommit (preserves delegation_store).
"""
from contextlib import contextmanager
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote

SCHEMA_MIGRATIONS_SQL = (
    'CREATE TABLE IF NOT EXISTS schema_migrations ('
    'component TEXT PRIMARY KEY, '
    'version INTEGER NOT NULL, '
    'applied_at REAL NOT NULL)'
)


def _is_ro_wal_error(exc):
    msg = str(exc).lower()
    if 'locked' in msg or 'busy' in msg:
        return False
    return ('readonly' in msg or 'read-only' in msg
            or 'unable to open' in msg or 'attempt to write' in msg)


def enable_wal(db, busy_timeout_ms=5000):
    """Enable WAL mode and safe concurrency pragmas without changing transaction semantics."""
    db.execute('PRAGMA busy_timeout=%d' % int(busy_timeout_ms))
    try:
        mode = db.execute('PRAGMA journal_mode=WAL').fetchone()
        if mode and str(mode[0]).lower() != 'wal':
            sys.stderr.write('sqlite_wal_kit: journal_mode=%s (expected wal)\n' % mode[0])
    except sqlite3.OperationalError as exc:
        sys.stderr.write('sqlite_wal_kit: enable_wal failed (%s)\n' % type(exc).__name__)
    db.execute('PRAGMA synchronous=NORMAL')
    db.execute('PRAGMA temp_store=MEMORY')


def check_component_version(db, component, version):
    """Refuse a database whose recorded schema_migrations version exceeds version (read-only check)."""
    has_table = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone()
    if has_table is None:
        return
    row = db.execute(
        'SELECT version FROM schema_migrations WHERE component=?', (str(component),)
    ).fetchone()
    if row is not None and int(row[0]) > int(version):
        raise ValueError(
            'Unsupported %s schema version: %s > %s' % (component, row[0], version)
        )


def ensure_schema_migrations(db, component, version):
    """Create schema_migrations if needed, atomically record component version, refuse newer schemas."""
    version = int(version)
    db.execute(SCHEMA_MIGRATIONS_SQL)
    db.execute(
        'INSERT OR IGNORE INTO schema_migrations(component, version, applied_at) VALUES (?,?,?)',
        (str(component), version, time.time()),
    )
    row = db.execute(
        'SELECT version FROM schema_migrations WHERE component=?',
        (str(component),),
    ).fetchone()
    if db.in_transaction:
        db.commit()
    if row is not None and int(row[0]) > version:
        raise ValueError(
            'Unsupported %s schema version: %s > %s' % (component, row[0], version)
        )


def check_schema_migrations(db, max_versions):
    """Raise ValueError if schema_migrations records a version higher than max_versions allows."""
    has_table = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone()
    if has_table is None:
        return
    for component, version in db.execute('SELECT component, version FROM schema_migrations').fetchall():
        if component in max_versions and int(version) > int(max_versions[component]):
            raise ValueError(
                'Version de schema SQLite %s=%s posterieure au support (%s) : import refuse.'
                % (component, version, max_versions[component])
            )


def _ro_uri(path):
    return 'file:%s?mode=ro' % quote(os.path.realpath(str(path)))


def copy_private(src, dst):
    """Copy src to dst (0600) in a child process so closing src cannot drop parent POSIX fcntl locks."""
    subprocess.run(['/bin/cp', '--', os.path.abspath(str(src)), os.path.abspath(str(dst))],
                   check=True, timeout=10)
    os.chmod(dst, 0o600)


_copy_via_subprocess = copy_private


def private_file(path):
    """Create/validate a private (0600) regular DB file owned by us without dropping fcntl locks."""
    path = str(path)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        except FileExistsError:
            info = os.lstat(path)
        else:
            os.close(fd)
            return path
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError('SQLite state file must be a regular file owned by the current user')
    if stat.S_IMODE(info.st_mode) & 0o077:
        os.chmod(path, 0o600)
    for suffix in ('-wal', '-shm'):
        sidecar = path + suffix
        try:
            sinfo = os.lstat(sidecar)
        except FileNotFoundError:
            continue
        if stat.S_ISREG(sinfo.st_mode) and sinfo.st_uid == os.getuid() and (stat.S_IMODE(sinfo.st_mode) & 0o077):
            os.chmod(sidecar, 0o600)
    return path


def prepare_channel_db(db, component, version, busy_timeout_ms=5000):
    """Refuse future schemas before touching the file, then WAL + busy_timeout + schema_migrations."""
    check_component_version(db, component, version)
    enable_wal(db, busy_timeout_ms)
    ensure_schema_migrations(db, component, version)


def open_ro_wal_safe(path, timeout=2.0, autocommit=False):
    """Open SQLite DB read-only; if WAL in an RO directory blocks -shm, copy db+wal to a 0700 tmpdir.

    Returns (connection, tmpdir_path_or_None). Returns (None, None) if file is absent.
    Caller must close via close_ro_wal_safe(conn, tmpdir).
    """
    if path is None:
        return None, None
    raw = str(path)
    if not os.path.isfile(raw):
        return None, None
    resolved = os.path.realpath(raw)
    extra = {'isolation_level': None} if autocommit else {}
    try:
        conn = sqlite3.connect(_ro_uri(resolved), uri=True, timeout=timeout, **extra)
        try:
            conn.execute('PRAGMA query_only=ON')
            conn.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchall()
            return conn, None
        except BaseException:  # y compris DatabaseError d'un fichier illisible (#706)
            conn.close()
            raise
    except sqlite3.OperationalError as exc:
        if not _is_ro_wal_error(exc):
            raise
    tmpdir = tempfile.mkdtemp(prefix='reprise-ro-wal-')
    conn = None
    try:
        name = os.path.basename(resolved)
        dst = os.path.join(tmpdir, name)
        _copy_via_subprocess(resolved, dst)
        wal = resolved + '-wal'
        if os.path.isfile(wal):
            _copy_via_subprocess(wal, dst + '-wal')
        conn = sqlite3.connect(_ro_uri(dst), uri=True, timeout=timeout, **extra)
        conn.execute('PRAGMA query_only=ON')
        return conn, tmpdir
    except (subprocess.SubprocessError, OSError) as exc:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise sqlite3.OperationalError('unable to open database copy (%s)' % type(exc).__name__)
    except BaseException:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise


def close_ro_wal_safe(conn, tmpdir=None):
    try:
        if conn is not None:
            conn.close()
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)


class _ManagedROConnection(object):
    """Wrap a temporary-copy SQLite connection so .close() deletes its private tmpdir."""

    def __init__(self, conn, tmpdir):
        object.__setattr__(self, '_conn', conn)
        object.__setattr__(self, '_tmpdir', tmpdir)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, '_conn'), name)

    def __setattr__(self, name, value):
        if name in ('row_factory', 'text_factory'):
            setattr(object.__getattribute__(self, '_conn'), name, value)
        else:
            object.__setattr__(self, name, value)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def close(self):
        conn = object.__getattribute__(self, '_conn')
        tmpdir = object.__getattribute__(self, '_tmpdir')
        object.__setattr__(self, '_tmpdir', None)
        close_ro_wal_safe(conn, tmpdir)


def connect_ro_managed(path, timeout=2.0, autocommit=False):
    """Open a WAL-safe read-only connection that cleans up any tmpdir when .close() is called."""
    conn, tmpdir = open_ro_wal_safe(path, timeout=timeout, autocommit=autocommit)
    if conn is None:
        return None
    if tmpdir is not None:
        return _ManagedROConnection(conn, tmpdir)
    return conn


def open_read_only(path, timeout=2.0, autocommit=False):
    """Like connect_ro_managed but raises sqlite3.OperationalError if the file is absent (as mode=ro did)."""
    conn = connect_ro_managed(path, timeout=timeout, autocommit=autocommit)
    if conn is None:
        raise sqlite3.OperationalError('unable to open database file')
    return conn


@contextmanager
def connect_ro_wal_safe(path, timeout=2.0):
    """Context manager yielding a WAL-safe read-only sqlite3.Connection (or None if absent)."""
    conn, tmpdir = open_ro_wal_safe(path, timeout=timeout)
    try:
        yield conn
    finally:
        close_ro_wal_safe(conn, tmpdir)
