"""Tests for Phase 3a (D07): sqlite_wal_kit, gh-state.sqlite consolidation, WAL core DBs."""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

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

    def test_python39_syntax_on_gh_modules(self):
        if not os.path.isfile('/usr/bin/python3'):
            self.skipTest('/usr/bin/python3 absent')
        for mod in ('sqlite_wal_kit.py', 'reprise_gh_state.py'):
            subprocess.run(
                ['/usr/bin/python3', '-m', 'py_compile', str(ROOT / mod)],
                check=True,
                capture_output=True,
                text=True,
            )


if __name__ == '__main__':
    unittest.main()
