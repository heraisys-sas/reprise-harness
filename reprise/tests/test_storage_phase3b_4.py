"""Tests Phase 3b/4 (D07) : lecteurs RO WAL-safe et bases de canaux (WAL, 0600, schema_migrations)."""
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import chatgpt_quick  # noqa: E402
import claude_desktop  # noqa: E402
import claude_session_store  # noqa: E402
import codex_thread_observer  # noqa: E402
import desktop_task_store  # noqa: E402
import expert_mcp  # noqa: E402
import metaai_taskstore  # noqa: E402
import sqlite_wal_kit  # noqa: E402


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.state = self.base / 'state'
        self.project = self.base / 'proj'
        self.project.mkdir()

    def journal(self, db):
        return db.execute('PRAGMA journal_mode').fetchone()[0].lower()

    def future(self, path, component):
        db = sqlite3.connect(str(path))
        db.execute(sqlite_wal_kit.SCHEMA_MIGRATIONS_SQL)
        db.execute('INSERT INTO schema_migrations VALUES (?,?,0)', (component, 99))
        db.commit()
        db.close()


class ReadOnlyHelpers(Base):
    def make_wal_db(self, directory):
        directory.mkdir(mode=0o700)
        path = directory / 'x.sqlite'
        db = sqlite3.connect(str(path))
        sqlite_wal_kit.enable_wal(db)
        db.execute('CREATE TABLE t(v TEXT)')
        db.commit()
        db.execute('PRAGMA wal_autocheckpoint=0')
        db.execute("INSERT INTO t VALUES ('in-wal')")
        db.commit()
        return db, path

    def test_open_read_only_missing_raises_operational_error(self):
        with self.assertRaises(sqlite3.OperationalError):
            sqlite_wal_kit.open_read_only(self.base / 'absent.sqlite')

    def test_open_read_only_autocommit_and_readonly(self):
        db, path = self.make_wal_db(self.base / 'd')
        self.addCleanup(db.close)
        ro = sqlite_wal_kit.open_read_only(path, timeout=0, autocommit=True)
        try:
            self.assertIsNone(ro.isolation_level)
            self.assertEqual(ro.execute('SELECT v FROM t').fetchall(), [('in-wal',)])
            with self.assertRaises(sqlite3.OperationalError):
                ro.execute('INSERT INTO t VALUES (1)')
        finally:
            ro.close()

    def test_fallback_copy_in_readonly_directory_and_cleanup(self):
        db, path = self.make_wal_db(self.base / 'd')
        self.addCleanup(db.close)
        real = sqlite3.connect
        first = []

        def flaky(*a, **k):
            if not first:
                first.append(1)
                raise sqlite3.OperationalError('attempt to write a readonly database')
            return real(*a, **k)

        with mock.patch.object(sqlite_wal_kit.sqlite3, 'connect', flaky):
            ro = sqlite_wal_kit.open_read_only(path, autocommit=True)
        tmpdir = object.__getattribute__(ro, '_tmpdir')
        self.assertTrue(os.path.isdir(tmpdir))
        self.assertEqual(mode(tmpdir), 0o700)
        ro.row_factory = sqlite3.Row
        self.assertEqual(ro.execute('SELECT v FROM t').fetchone()['v'], 'in-wal')
        ro.close()
        self.assertFalse(os.path.exists(tmpdir))

    def test_locked_database_does_not_fall_back_to_copy(self):
        db, path = self.make_wal_db(self.base / 'd')
        self.addCleanup(db.close)
        with mock.patch.object(sqlite_wal_kit.sqlite3, 'connect',
                               side_effect=sqlite3.OperationalError('database is locked')):
            with self.assertRaises(sqlite3.OperationalError):
                sqlite_wal_kit.open_read_only(path)

    def test_private_file_modes_and_symlink_refused(self):
        target = self.base / 'f.sqlite'
        target.write_bytes(b'')
        os.chmod(target, 0o644)
        sqlite_wal_kit.private_file(target)
        self.assertEqual(mode(target), 0o600)
        link = self.base / 'link.sqlite'
        link.symlink_to(target)
        with self.assertRaises((OSError, ValueError)):
            sqlite_wal_kit.private_file(link)

    def test_codex_thread_observer_reads_via_kit(self):
        db_path = self.base / 'state_5.sqlite'
        db = sqlite3.connect(str(db_path))
        db.execute('CREATE TABLE threads(id TEXT, title TEXT, first_user_message TEXT, preview TEXT, '
                   'updated_at_ms INTEGER, cwd TEXT, model TEXT, archived INTEGER, source TEXT, '
                   'recency_at_ms INTEGER)')
        db.execute("INSERT INTO threads VALUES ('t1','titre',NULL,NULL,1,'/x','m',0,'cli',2)")
        db.commit()
        db.close()
        rows = codex_thread_observer.read_index(db_path=db_path)
        self.assertEqual([r['thread_id'] for r in rows], ['t1'])
        with self.assertRaises(sqlite3.OperationalError):
            codex_thread_observer.read_index(db_path=self.base / 'absent.sqlite')

    def test_expert_ledger_readers_use_kit(self):
        path = self.base / 'expert.sqlite'
        db = sqlite3.connect(str(path))
        db.execute('CREATE TABLE delegation_requests(scope TEXT, request_key TEXT, result TEXT)')
        db.execute('INSERT INTO delegation_requests VALUES (?,?,?)',
                   ('s', 'k1', '{"backend": "metaai"}'))
        db.commit()
        db.close()
        self.assertEqual(expert_mcp._ledger_backend(str(path), 's', 'k1'), 'metaai')
        self.assertIsNone(expert_mcp._ledger_result(str(self.base / 'absent.sqlite'), 's', 'k1'))

    def test_desktop_open_reader_reads_wal_without_creating(self):
        store = desktop_task_store.TaskStore(self.state, self.project)
        try:
            reader = desktop_task_store.TaskStore.open_reader(self.state, self.project)
            self.assertIsNone(reader.observe_result('k1'))
            reader.db.close()
        finally:
            store.db.close()
        with self.assertRaises(sqlite3.OperationalError):
            desktop_task_store.TaskStore.open_reader(self.base / 'nowhere', self.project)

    def test_claude_session_store_open_database(self):
        self.assertIsNone(claude_session_store.open_database(self.state))
        db = claude_session_store.open_database(self.state, write=True)
        try:
            self.assertEqual(self.journal(db), 'wal')
            self.assertEqual(mode(self.state / 'quick.sqlite'), 0o600)
        finally:
            db.close()
        ro = claude_session_store.open_database(self.state)
        ro.close()


class ChannelDatabases(Base):
    def check(self, db, path, component):
        self.assertEqual(self.journal(db), 'wal')
        self.assertEqual(mode(path), 0o600)
        self.assertGreaterEqual(db.execute('PRAGMA busy_timeout').fetchone()[0], 2000)
        self.assertEqual(db.execute('SELECT version FROM schema_migrations WHERE component=?',
                                    (component,)).fetchone()[0], 1)

    def test_quick_sqlite(self):
        store = desktop_task_store.TaskStore(self.state, self.project)
        try:
            self.check(store.db, self.state / 'quick.sqlite', 'quick')
        finally:
            store.db.close()

    def test_chatgpt_sqlite(self):
        endpoint = chatgpt_quick.Endpoint(self.state, self.project)
        try:
            self.check(endpoint.db, self.state / 'chatgpt.sqlite', 'chatgpt_quick')
        finally:
            endpoint.close()

    def test_metaai_tasks_sqlite(self):
        path = self.base / 'metaai-tasks.sqlite'
        store = metaai_taskstore.TaskStore(path)
        try:
            self.check(store._conn, path, 'metaai_tasks')
        finally:
            store._conn.close()

    def test_connection_sqlite(self):
        db = claude_desktop.open_state(self.state)
        try:
            self.check(db, self.state / 'connection.sqlite', 'connection')
        finally:
            db.close()

    def test_future_version_refused_without_migrating(self):
        cases = (
            ('quick.sqlite', 'quick', lambda: desktop_task_store.TaskStore(self.state, self.project)),
            ('chatgpt.sqlite', 'chatgpt_quick', lambda: chatgpt_quick.Endpoint(self.state, self.project)),
            ('connection.sqlite', 'connection', lambda: claude_desktop.open_state(self.state)),
            ('metaai-tasks.sqlite', 'metaai_tasks',
             lambda: metaai_taskstore.TaskStore(self.state / 'metaai-tasks.sqlite')),
        )
        self.state.mkdir(mode=0o700)
        for name, component, opener in cases:
            with self.subTest(name=name):
                path = self.state / name
                self.future(path, component)
                with self.assertRaises(ValueError):
                    opener()
                db = sqlite3.connect(str(path))
                try:
                    self.assertNotEqual(self.journal(db), 'wal')
                    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    self.assertEqual(tables, {'schema_migrations'})
                finally:
                    db.close()

    def test_symlinked_channel_db_refused(self):
        self.state.mkdir(mode=0o700)
        real = self.base / 'real.sqlite'
        real.write_bytes(b'')
        (self.state / 'quick.sqlite').symlink_to(real)
        with self.assertRaises((OSError, ValueError)):
            desktop_task_store.TaskStore(self.state, self.project)

    def test_private_file_preserves_fcntl_lock_and_hardens_sidecars(self):
        import fcntl
        self.state.mkdir(mode=0o700)
        db_path = self.state / 'locktest.sqlite'
        sqlite_wal_kit.private_file(db_path)
        db_path.chmod(0o644)
        wal = self.state / 'locktest.sqlite-wal'
        shm = self.state / 'locktest.sqlite-shm'
        wal.write_bytes(b'w')
        shm.write_bytes(b's')
        wal.chmod(0o644)
        shm.chmod(0o644)
        holder = os.open(str(db_path), os.O_RDWR)
        try:
            fcntl.lockf(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
            sqlite_wal_kit.private_file(db_path)
            self.assertEqual(mode(db_path), 0o600)
            self.assertEqual(mode(wal), 0o600)
            self.assertEqual(mode(shm), 0o600)
            probe = subprocess.run(
                [sys.executable, '-c',
                 'import fcntl, os, sys; fd=os.open(sys.argv[1], os.O_RDWR); '
                 'fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)',
                 str(db_path)],
                capture_output=True, text=True)
            self.assertNotEqual(probe.returncode, 0, 'fcntl lock was dropped by private_file()')
        finally:
            os.close(holder)

    def test_claude_desktop_quick_closes_db_on_prepare_error(self):
        import claude_desktop_quick
        self.state.mkdir(mode=0o700)
        real_connect = sqlite3.connect
        opened = []

        def track(*a, **k):
            conn = real_connect(*a, **k)
            opened.append(conn)
            return conn

        with mock.patch.object(claude_desktop_quick.sqlite3, 'connect', side_effect=track), \
             mock.patch.object(sqlite_wal_kit, 'prepare_channel_db', side_effect=ValueError('future')):
            with self.assertRaises(ValueError):
                claude_desktop_quick.Endpoint(self.project, self.state)
        self.assertEqual(len(opened), 1)
        with self.assertRaises(sqlite3.ProgrammingError):
            opened[0].execute('SELECT 1')

    def test_boundary_databases_untouched(self):
        self.state.mkdir(mode=0o700)
        for name in ('gh-actors.sqlite', 'local-admissions.sqlite', 'projects.sqlite'):
            self.assertNotIn(name, Path(sqlite_wal_kit.__file__).read_text())

    def test_py39_compat_of_kit_and_gh_modules(self):
        if not os.path.isfile('/usr/bin/python3'):
            self.skipTest('/usr/bin/python3 absent')
        code = ('import sys; sys.path.insert(0, %r); import sqlite_wal_kit, reprise_gh_state; '
                'print(sys.version_info[:2])' % str(ROOT))
        out = subprocess.run(['/usr/bin/python3', '-I', '-B', '-c', code], check=True,
                             capture_output=True, text=True)
        self.assertIn('(3,', out.stdout)


if __name__ == '__main__':
    unittest.main()
