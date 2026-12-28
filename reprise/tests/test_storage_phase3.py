"""Tests for Phase 3a (D07): sqlite_wal_kit, gh-state.sqlite consolidation, WAL core DBs."""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import expert_mcp  # noqa: E402
import policy_facts  # noqa: E402
import reprise_gh_pulls  # noqa: E402
import reprise_gh_state  # noqa: E402
import reprise_issue_gc  # noqa: E402
import reprise_issue_work as work  # noqa: E402
import reprise_verify  # noqa: E402
import rule_proposals  # noqa: E402
import sqlite_wal_kit  # noqa: E402
import state_install  # noqa: E402


class StoragePhase3Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()

    def test_sqlite_wal_kit_enable_migrations_and_ro_dir_wal(self):
        ro_dir = self.base / 'ro-db'
        ro_dir.mkdir(mode=0o700)
        db_path = ro_dir / 'sample.sqlite'
        db = sqlite3.connect(str(db_path))
        try:
            sqlite_wal_kit.enable_wal(db)
            self.assertEqual(db.execute('PRAGMA journal_mode').fetchone()[0].lower(), 'wal')
            sqlite_wal_kit.ensure_schema_migrations(db, 'sample', 1)
            sqlite_wal_kit.ensure_schema_migrations(db, 'sample', 1)
            db.execute('CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT)')
            db.execute("INSERT INTO t VALUES (1, 'wal-visible')")
            db.commit()
            # Keep an uncheckpointed WAL file present, then make directory read-only.
            db.execute('PRAGMA wal_autocheckpoint=0')
            db.execute("INSERT INTO t VALUES (2, 'wal-uncheckpointed')")
            db.commit()
            self.assertTrue((ro_dir / 'sample.sqlite-wal').is_file())
            os.chmod(ro_dir, 0o500)
            self.addCleanup(lambda: os.chmod(ro_dir, 0o700))
            with sqlite_wal_kit.connect_ro_wal_safe(db_path) as ro:
                rows = ro.execute('SELECT v FROM t ORDER BY id').fetchall()
            self.assertEqual(rows, [('wal-visible',), ('wal-uncheckpointed',)])
        finally:
            os.chmod(ro_dir, 0o700)
            db.close()

        # Future component version in schema_migrations must raise ValueError.
        future = sqlite3.connect(str(db_path))
        try:
            future.execute("UPDATE schema_migrations SET version=99 WHERE component='sample'")
            future.commit()
            with self.assertRaises(ValueError):
                sqlite_wal_kit.ensure_schema_migrations(future, 'sample', 1)
        finally:
            future.close()

    def test_unreadable_file_closes_its_connection(self):
        # #706 : un fichier illisible lève DatabaseError, pas OperationalError ; la connexion
        # restait ouverte et son avertissement tombait au hasard dans un autre test.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'illisible.sqlite'
            path.write_bytes(b'illisible' * 200)
            opened, real = [], sqlite3.connect
            with patch.object(sqlite_wal_kit.sqlite3, 'connect',
                              side_effect=lambda *a, **k: opened.append(real(*a, **k)) or opened[-1]):
                with self.assertRaises(sqlite3.DatabaseError):
                    sqlite_wal_kit.open_ro_wal_safe(path)
            self.assertEqual(len(opened), 1)
            with self.assertRaises(sqlite3.ProgrammingError):  # déjà fermée
                opened[0].execute('SELECT 1')

    def test_gh_state_consolidates_reviews_and_work_and_migrates_legacy(self):
        gh_dir = self.base / 'gh-state'
        gh_dir.mkdir(mode=0o700)
        legacy_reviews = gh_dir / 'gh-reviews.sqlite'
        legacy_work = gh_dir / 'gh-work.sqlite'

        # Seed legacy databases before consolidation.
        r_old = reprise_gh_pulls.ReviewStore(str(legacy_reviews))
        r_old.record_pull('o/r', 42, 'claude', 'claude-code', 'tok-1', now=100.0)
        r_old.close()
        w_old = work.WorkStore(str(legacy_work))
        w_old.db.execute(
            'INSERT INTO work_issues(repo, number, actor, harness, state, lease_until, created_at, updated_at) '
            'VALUES (?,?,?,?,?,?,?,?)',
            ('o/r', 7, 'codex', 'codex', 'taken', time.time() + 3600, 10.0, 20.0),
        )
        w_old.close()

        target = str(gh_dir / 'gh-state.sqlite')
        r_new = reprise_gh_pulls.ReviewStore(target)
        w_new = work.WorkStore(target)
        try:
            self.assertEqual(r_new.db.execute('PRAGMA journal_mode').fetchone()[0].lower(), 'wal')
            self.assertEqual(w_new.db.execute('PRAGMA journal_mode').fetchone()[0].lower(), 'wal')
            self.assertEqual(r_new.pull_author('o/r', 42), {'actor': 'claude', 'harness': 'claude-code'})
            row = w_new.db.execute('SELECT harness FROM work_issues WHERE repo=? AND number=?', ('o/r', 7)).fetchone()
            self.assertEqual(row[0], 'codex')
            # Legacy files are preserved untouched.
            self.assertTrue(legacy_reviews.is_file())
            self.assertTrue(legacy_work.is_file())
            # Second open is idempotent.
            self.assertFalse(reprise_gh_state.migrate_legacy_tables(
                r_new.db, target, 'gh-reviews.sqlite', ('gh_pulls',)))
        finally:
            r_new.close()
            w_new.close()

        # Read-only callers read consolidated gh-state.sqlite (even when passed gh-work.sqlite path).
        ro_gc = reprise_issue_gc._ReadOnlyWorkStore(target)
        try:
            self.assertEqual([r['number'] for r in ro_gc.rows()], [7])
        finally:
            ro_gc.close()
        facts = policy_facts.claim_facts(str(legacy_work), now=100.0)
        self.assertIn(('claim', 7, 'codex', 0.022), facts)

    def test_core_databases_use_wal_and_schema_migrations(self):
        state = self.base / 'state'
        state.mkdir(mode=0o700)
        project = self.base / 'proj'
        project.mkdir()
        subprocess.run(['git', '-C', str(project), 'init', '-q'], check=True)

        bridge = expert_mcp.Bridge(project, {}, state)
        try:
            self.assertEqual(bridge.db.execute('PRAGMA journal_mode').fetchone()[0].lower(), 'wal')
            ver = bridge.db.execute(
                "SELECT version FROM schema_migrations WHERE component='expert_mcp'").fetchone()[0]
            self.assertEqual(ver, 1)
        finally:
            bridge.close()

        with reprise_verify.VerifyStore(state) as vs:
            self.assertEqual(vs.db.execute('PRAGMA journal_mode').fetchone()[0].lower(), 'wal')
            ver = vs.db.execute(
                "SELECT version FROM schema_migrations WHERE component='reprise_verify'").fetchone()[0]
            self.assertEqual(ver, 1)

        ps = rule_proposals.Store(state)
        try:
            self.assertEqual(ps.db.execute('PRAGMA journal_mode').fetchone()[0].lower(), 'wal')
            ver = ps.db.execute(
                "SELECT version FROM schema_migrations WHERE component='rule_proposals'").fetchone()[0]
            self.assertEqual(ver, 1)
        finally:
            ps.close()

    def test_state_install_import_wal_and_rejects_future_schema_migrations(self):
        src = self.base / 'src-state'
        src.mkdir(mode=0o700)
        db = sqlite3.connect(str(src / 'verify.sqlite'))
        sqlite_wal_kit.enable_wal(db)
        sqlite_wal_kit.ensure_schema_migrations(db, 'reprise_verify', 1)
        db.execute('CREATE TABLE v(k TEXT PRIMARY KEY)')
        db.execute("INSERT INTO v VALUES ('ok')")
        db.commit()
        db.close()

        dst = self.base / 'dst-state'
        state_install.import_state(src, dst, source_stopped=True)
        imported = sqlite3.connect(str(dst / 'verify.sqlite'))
        try:
            self.assertEqual(imported.execute('SELECT k FROM v').fetchone()[0], 'ok')
        finally:
            imported.close()

        # Bump schema_migrations beyond supported max and verify import refuses.
        bad_src = self.base / 'bad-src'
        bad_src.mkdir(mode=0o700)
        bad_db = sqlite3.connect(str(bad_src / 'verify.sqlite'))
        sqlite_wal_kit.ensure_schema_migrations(bad_db, 'reprise_verify', 99)
        bad_db.close()
        with self.assertRaises(ValueError):
            state_install.import_state(bad_src, self.base / 'dst-bad', source_stopped=True)

    def test_m1_managed_ro_connection_and_m2_error_filter(self):
        ro_dir = self.base / 'm1-ro'
        ro_dir.mkdir(mode=0o700)
        db_path = ro_dir / 'm1.sqlite'
        db = sqlite3.connect(str(db_path))
        try:
            sqlite_wal_kit.enable_wal(db)
            db.execute('CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT)')
            db.execute("INSERT INTO t VALUES (1, 'a')")
            db.commit()
            db.execute('PRAGMA wal_autocheckpoint=0')
            db.execute("INSERT INTO t VALUES (2, 'wal-uncheckpointed')")
            db.commit()
            db.execute('PRAGMA locking_mode=NORMAL')
        finally:
            db.close()
        shm = ro_dir / 'm1.sqlite-shm'
        if shm.exists():
            shm.unlink()
        os.chmod(ro_dir, 0o500)
        self.addCleanup(lambda: os.chmod(ro_dir, 0o700))
        managed = sqlite_wal_kit.connect_ro_managed(db_path)
        tmpdir = getattr(managed, '_tmpdir', None)
        self.assertIsNotNone(tmpdir)
        self.assertTrue(os.path.isdir(tmpdir))
        with managed as mconn:
            mconn.row_factory = sqlite3.Row
            row = mconn.execute('SELECT v FROM t WHERE id=2').fetchone()
            self.assertEqual(row['v'], 'wal-uncheckpointed')
        self.assertFalse(os.path.exists(tmpdir))
        os.chmod(ro_dir, 0o700)

        # M2: locked/busy OperationalError must NOT trigger temp-copy fallback.
        self.assertFalse(sqlite_wal_kit._is_ro_wal_error(sqlite3.OperationalError('database is locked')))
        self.assertTrue(sqlite_wal_kit._is_ro_wal_error(sqlite3.OperationalError('attempt to write a readonly database')))

    def test_concurrent_schema_migrations_and_gh_reviews_import(self):
        import threading
        db_path = self.base / 'race.sqlite'
        errors = []

        def init_one():
            conn = sqlite3.connect(str(db_path), timeout=5)
            try:
                sqlite_wal_kit.ensure_schema_migrations(conn, 'race_comp', 1)
            except Exception as exc:
                errors.append(exc)
            finally:
                conn.close()

        threads = [threading.Thread(target=init_one) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertEqual(errors, [])

        # B2: concurrent migrate_legacy_tables on PK-less gh_reviews must import rows exactly once.
        gh_dir = self.base / 'race-gh'
        gh_dir.mkdir(mode=0o700)
        legacy = gh_dir / 'gh-reviews.sqlite'
        old = reprise_gh_pulls.ReviewStore(str(legacy))
        old.record_review('o/r', 99, 'a' * 40, 'claude', 'claude-code', 'tok-1', 'approve', now=10.0)
        old.close()
        target = str(gh_dir / 'gh-state.sqlite')
        target_store = reprise_gh_pulls.ReviewStore(target)
        target_store.close()
        # Reset marker to force two concurrent imports racing inside BEGIN IMMEDIATE.
        reset = sqlite3.connect(target)
        reset.execute("DELETE FROM schema_migrations WHERE component='legacy_imported:gh-reviews.sqlite'")
        reset.execute('DELETE FROM gh_reviews')
        reset.commit()
        reset.close()
        imp_errors = []

        def import_one():
            conn = sqlite3.connect(target, timeout=5, isolation_level=None)
            try:
                reprise_gh_state.migrate_legacy_tables(
                    conn, target, 'gh-reviews.sqlite', ('gh_reviews',))
            except Exception as exc:
                imp_errors.append(exc)
            finally:
                conn.close()

        imp_threads = [threading.Thread(target=import_one) for _ in range(4)]
        for t in imp_threads:
            t.start()
        for t in imp_threads:
            t.join(timeout=10)
        self.assertEqual(imp_errors, [])
        check = sqlite3.connect(target)
        try:
            self.assertEqual(check.execute('SELECT COUNT(*) FROM gh_reviews').fetchone()[0], 1)
        finally:
            check.close()

    def test_m4_fallback_when_gh_state_lacks_work_issues_and_m5_future_refusal(self):
        gh_dir = self.base / 'm4-gh'
        gh_dir.mkdir(mode=0o700)
        legacy_work = gh_dir / 'gh-work.sqlite'
        w_old = work.WorkStore(str(legacy_work))
        w_old.db.execute(
            'INSERT INTO work_issues(repo, number, actor, harness, state, lease_until, created_at, updated_at) '
            'VALUES (?,?,?,?,?,?,?,?)',
            ('o/r', 12, 'codex', 'codex', 'taken', time.time() + 3600, 10.0, 20.0),
        )
        w_old.close()
        # gh-state.sqlite exists (created by ReviewStore) without work_issues table.
        state_db = gh_dir / 'gh-state.sqlite'
        rs = reprise_gh_pulls.ReviewStore(str(state_db))
        rs.db.execute('DROP TABLE IF EXISTS work_issues')
        rs.close()
        chosen = reprise_gh_state.resolve_existing_read_path(
            explicit_path=str(state_db), legacy_filename='gh-work.sqlite', required_table='work_issues')
        self.assertEqual(chosen, str(legacy_work))
        facts = policy_facts.claim_facts(str(state_db), now=100.0)
        self.assertIn(('claim', 12, 'codex', 0.022), facts)

        # M5: future schema version must be refused BEFORE switching journal_mode or creating tables.
        fut_path = gh_dir / 'future.sqlite'
        fut = sqlite3.connect(str(fut_path))
        fut.execute('CREATE TABLE schema_migrations(component TEXT PRIMARY KEY, version INTEGER NOT NULL, applied_at REAL NOT NULL)')
        fut.execute("INSERT INTO schema_migrations VALUES ('gh_reviews', 99, 0.0)")
        fut.commit()
        fut.close()
        os.chmod(fut_path, 0o600)
        with self.assertRaises(ValueError):
            reprise_gh_pulls.ReviewStore(str(fut_path))
        verify = sqlite3.connect(str(fut_path))
        try:
            self.assertNotEqual(verify.execute('PRAGMA journal_mode').fetchone()[0].lower(), 'wal')
            self.assertIsNone(verify.execute("SELECT 1 FROM sqlite_master WHERE name='gh_pulls'").fetchone())
        finally:
            verify.close()

    def test_python39_syntax_on_gh_modules(self):
        if not os.path.isfile('/usr/bin/python3'):
            self.skipTest('/usr/bin/python3 absent')
        for mod in ('sqlite_wal_kit.py', 'reprise_gh_state.py'):
            subprocess.run(
                ['/usr/bin/python3', '-I', '-c',
                 f"import sys; sys.path.insert(0, {str(ROOT)!r}); __import__({mod[:-3]!r})"],
                check=True,
                capture_output=True,
                text=True,
            )


if __name__ == '__main__':
    unittest.main()
