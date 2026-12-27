"""#323 : sockets des démons Reprise regroupés dans ~/.reprise/run (source unique runtime_paths).

Aucun test n'écrit dans le vrai domicile : chaque dossier est temporaire.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from support_tmp import short_tmp  # noqa: E402
import runtime_paths  # noqa: E402
from runtime_paths import RunDirError  # noqa: E402

REPO = ROOT.parent
OLD_PATTERNS = ('.claude-desktop/quick-entry', 'quick-entry-reprise', '.reprise/metaai-reprise-trigger', 'dedicated.pipe.sock')


class RunDirTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='rp', dir=short_tmp())).resolve()
        self.addCleanup(lambda: subprocess.run(['rm', '-rf', str(self.root)], check=False))

    def test_constants_live_under_run_dir(self):
        self.assertEqual(runtime_paths.RUN_DIR, Path.home() / '.reprise/run')
        for path in (runtime_paths.QUICK_APPLY_SOCKET, runtime_paths.METAAI_TRIGGER_SOCKET,
                     runtime_paths.CHATGPT_PIPE_SOCKET):
            self.assertEqual(path.parent, runtime_paths.RUN_DIR)
            runtime_paths.check_socket_path(path)  # tient dans sun_path pour ce domicile
        self.assertEqual(runtime_paths.QUICK_APPLY_SOCKET.name, 'quick-entry.sock')

    def test_ensure_run_dir_creates_private_directory_and_is_idempotent(self):
        target = self.root / 'home/.reprise/run'
        runtime_paths.ensure_run_dir(target)
        self.assertEqual(os.stat(target).st_mode & 0o777, 0o700)
        runtime_paths.ensure_run_dir(target)

    def test_ensure_run_dir_refuses_open_mode_without_fixing_it(self):
        target = self.root / 'run'
        target.mkdir(mode=0o755)
        os.chmod(target, 0o755)
        with self.assertRaises(RunDirError) as caught:
            runtime_paths.ensure_run_dir(target)
        self.assertIn('0700', str(caught.exception))
        self.assertEqual(os.stat(target).st_mode & 0o777, 0o755)

    def test_ensure_run_dir_refuses_symlink_and_file(self):
        real = self.root / 'real'
        real.mkdir(mode=0o700)
        link = self.root / 'link'
        link.symlink_to(real)
        with self.assertRaises(RunDirError):
            runtime_paths.ensure_run_dir(link)
        plain = self.root / 'plain'
        plain.write_text('x')
        with self.assertRaises(RunDirError):
            runtime_paths.ensure_run_dir(plain)

    def test_ensure_run_dir_refuses_foreign_owner(self):
        target = self.root / 'run'
        target.mkdir(mode=0o700)
        with unittest.mock.patch.object(runtime_paths.os, 'getuid', return_value=os.getuid() + 1):
            with self.assertRaises(RunDirError):
                runtime_paths.ensure_run_dir(target)

    def test_sun_path_limit_is_explicit(self):
        with self.assertRaises(RunDirError) as caught:
            runtime_paths.check_socket_path('/tmp/' + 'x' * 120 + '.sock')
        self.assertIn('trop long', str(caught.exception))
        runtime_paths.check_socket_path('/tmp/' + 'x' * 90 + '.sock')

    def test_prepare_socket_outside_run_dir_keeps_plain_private_parent(self):
        path = self.root / 'other/q.sock'
        runtime_paths.prepare_socket(path)
        self.assertTrue(path.parent.is_dir())

    def test_legacy_paths_are_recognised_with_home_or_tilde(self):
        home = self.root / 'h'
        legacy = runtime_paths.legacy_paths(home)
        for key in runtime_paths.LEGACY_SOCKET_KEYS:
            self.assertTrue(runtime_paths.is_legacy_socket(legacy[key], home))
        self.assertTrue(runtime_paths.is_legacy_socket('~/.reprise/metaai-reprise-trigger.sock', home))
        self.assertFalse(runtime_paths.is_legacy_socket('~/' + runtime_paths.METAAI_TRIGGER_SOCKET_REL, home))
        self.assertFalse(runtime_paths.is_legacy_socket(None))

    def test_ensure_run_dir_refuses_symlink_non_dir_foreign_or_oserror_parent(self):
        real_dir = self.root / 'real_parent'
        real_dir.mkdir(mode=0o700)
        sym_parent = self.root / 'sym_parent'
        sym_parent.symlink_to(real_dir)
        with self.assertRaises(RunDirError):
            runtime_paths.ensure_run_dir(sym_parent / 'run')

        file_parent = self.root / 'file_parent'
        file_parent.write_text('x')
        with self.assertRaises(RunDirError):
            runtime_paths.ensure_run_dir(file_parent / 'run')

        valid_parent = self.root / 'ok_parent'
        valid_parent.mkdir(mode=0o700)
        real_lstat = os.lstat

        def fake_lstat(p):
            info = real_lstat(p)
            if Path(p) == valid_parent:
                return os.stat_result((info.st_mode, info.st_ino, info.st_dev, info.st_nlink,
                                       info.st_uid + 1, info.st_gid, info.st_size,
                                       info.st_atime, info.st_mtime, info.st_ctime))
            return info

        with unittest.mock.patch.object(runtime_paths.os, 'lstat', side_effect=fake_lstat):
            with self.assertRaises(RunDirError):
                runtime_paths.ensure_run_dir(valid_parent / 'run')

        with unittest.mock.patch.object(runtime_paths.os, 'lstat', side_effect=PermissionError('denied')):
            with self.assertRaises(RunDirError):
                runtime_paths.ensure_run_dir(valid_parent / 'run')

    def test_prepare_socket_and_is_legacy_socket_normalize_dot_segments(self):
        home = self.root / 'h'
        self.assertTrue(runtime_paths.is_legacy_socket('~/.reprise/./metaai-reprise-trigger.sock', home=home))
        self.assertTrue(runtime_paths.is_legacy_socket('~/.reprise/sub/../metaai-reprise-trigger.sock', home=home))

        fake_run_dir = self.root / 'h/.reprise/run'
        with unittest.mock.patch.object(runtime_paths, 'RUN_DIR', fake_run_dir):
            sock = runtime_paths.prepare_socket(fake_run_dir / '../run/./quick-entry.sock')
        self.assertEqual(sock, fake_run_dir / 'quick-entry.sock')
        self.assertTrue(fake_run_dir.is_dir())
        self.assertEqual(os.stat(fake_run_dir).st_mode & 0o777, 0o700)


class SingleSourceTests(unittest.TestCase):
    """Chaque appelant dérive de runtime_paths ; les fichiers non Python portent un miroir vérifié."""

    def test_python_callers_use_the_constant(self):
        import claude_desktop
        import claude_desktop_rpc
        import chatgpt_desktop_pipe
        import desktop_patch
        import harness_integration
        self.assertEqual(claude_desktop.DEFAULT_SOCKET, runtime_paths.QUICK_APPLY_SOCKET)
        self.assertEqual(claude_desktop_rpc.REPRISE_DISPATCH_SOCKET, runtime_paths.QUICK_APPLY_SOCKET)
        self.assertEqual(desktop_patch.SOCKET, runtime_paths.QUICK_APPLY_SOCKET)
        self.assertEqual(harness_integration.DESKTOP_SOCKET, runtime_paths.QUICK_APPLY_SOCKET)
        self.assertEqual(chatgpt_desktop_pipe.HOLDER_SOCKET_PATH, runtime_paths.CHATGPT_PIPE_SOCKET)
        # Profil explicite (tests, exécutions isolées) : socket à côté du profil.
        self.assertEqual(chatgpt_desktop_pipe._holder_socket_path('/tmp/p'), Path('/tmp/p/chatgpt-cdp.sock'))

    def test_injection_is_generated_from_the_constant_with_new_marker(self):
        import desktop_patch
        self.assertIn("'/" + runtime_paths.QUICK_APPLY_SOCKET_REL + "'", desktop_patch.INJECTION)
        self.assertIn("'/" + runtime_paths.RELAY_DIAG_LOG_REL + "'", desktop_patch.INJECTION)
        self.assertNotIn('.claude-desktop', desktop_patch.INJECTION)
        self.assertNotIn('__SOCKET_REL__', desktop_patch.INJECTION)
        self.assertIn('mkdirSync', desktop_patch.INJECTION)
        self.assertNotIn(desktop_patch.MARKER, desktop_patch.LEGACY_MARKERS)
        self.assertEqual(desktop_patch.stale_marker('x ' + desktop_patch.LEGACY_MARKERS[0]), desktop_patch.LEGACY_MARKERS[0])
        self.assertIsNone(desktop_patch.stale_marker('x ' + desktop_patch.MARKER))

    def test_non_python_mirrors_match_runtime_paths(self):
        import claude_quickentry_patch as cqp
        self.assertEqual(cqp.SOCKET_SENTINEL, runtime_paths.QUICK_APPLY_SOCKET_REL)
        inject = (ROOT / 'tools/reprise_qe_inject.js').read_text()
        self.assertIn('"' + runtime_paths.QUICK_APPLY_SOCKET_REL + '"', inject)
        self.assertIn(cqp.PAYLOAD_MARKER, inject)
        dylib = (ROOT / 'metaai_reprise.m').read_text()
        self.assertIn('@"' + runtime_paths.METAAI_TRIGGER_SOCKET_REL + '"', dylib)
        example = json.loads((ROOT / 'metaai-config.example.json').read_text())
        self.assertEqual(example['ui_socket'], '~/' + runtime_paths.METAAI_TRIGGER_SOCKET_REL)
        plist = (ROOT / 'quick-entry-com.example.reprise.plist').read_text()
        self.assertIn('__HOME__/' + runtime_paths.QUICK_APPLY_SOCKET_REL, plist)
        for module in ('deploy/ansible/roles/reprise_services/library/reprise_app_services.py',
                       'deploy/ansible/roles/reprise_diag/library/reprise_diag.py'):
            self.assertIn('"~/' + runtime_paths.QUICK_APPLY_SOCKET_REL + '"', (REPO / module).read_text())
        swift = (ROOT / 'swift/Dashboard.swift').read_text()
        self.assertIn('"~/' + runtime_paths.QUICK_APPLY_SOCKET_REL + '"', swift)

    def test_metaai_build_passes_socket_to_the_compiler_and_detects_stale_copy(self):
        import metaai_reprise_build as build
        self.assertEqual(build.METAAI_TRIGGER_SOCKET, runtime_paths.METAAI_TRIGGER_SOCKET)
        source = (ROOT / 'metaai_reprise_build.py').read_text()
        self.assertIn('-DREPRISE_METAAI_SOCKET_REL=@"{METAAI_TRIGGER_SOCKET_REL}"', source)
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / 'ReMetaAI.app'
            sparkle = app / build.SPARKLE_REL
            sparkle.parent.mkdir(parents=True)
            sparkle.write_bytes(b'.reprise/Sparkle-real .reprise/metaai-reprise-trigger.sock')
            with unittest.mock.patch.object(build.subprocess, 'run',
                                            return_value=subprocess.CompletedProcess([], 0)):
                self.assertFalse(build.patched_state(app)['socket_current'])
                sparkle.write_bytes(b'.reprise/Sparkle-real ' + runtime_paths.METAAI_TRIGGER_SOCKET_REL.encode())
                self.assertTrue(build.patched_state(app)['socket_current'])

    def test_metaaid_replaces_a_legacy_ui_socket(self):
        import importlib
        import metaaid
        real_read = Path.read_text
        read_paths = []

        def guarded_read_text(path_self, *args, **kwargs):
            read_paths.append(path_self)
            return real_read(path_self, *args, **kwargs)

        with unittest.mock.patch.object(Path, 'read_text', autospec=True, side_effect=guarded_read_text):
            importlib.reload(metaaid)
            self.assertIsNone(metaaid.CFG)
            self.assertIsNone(metaaid.BRIDGE_ROOT)
            self.assertEqual(read_paths, [])

        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'metaai.json'
            config.write_text(json.dumps({'ui_socket': '~/.reprise/metaai-reprise-trigger.sock'}))
            with unittest.mock.patch.object(metaaid, 'CONFIG_PATH', config), \
                 unittest.mock.patch.object(metaaid, 'log'):
                cfg = metaaid.load_config()
        self.assertEqual(cfg['ui_socket'], '~/' + runtime_paths.METAAI_TRIGGER_SOCKET_REL)

    def test_managed_integrations_plan_the_new_socket(self):
        import claude_code_integration
        home = Path('/Users/x')
        entry = claude_code_integration.desired_entry(Path('/r'), home, Path('/p'))
        self.assertIn(str(home / runtime_paths.QUICK_APPLY_SOCKET_REL), entry['args'])
        import harness_integration
        self.assertEqual(harness_integration._current_desktop_socket(str(runtime_paths.legacy_paths()['quick_apply'])),
                         str(runtime_paths.QUICK_APPLY_SOCKET))
        self.assertEqual(harness_integration._current_desktop_socket('/explicit.sock'), '/explicit.sock')

    def test_configured_legacy_desktop_socket_is_ignored(self):
        import sqlite3
        import claude_desktop
        import engines
        db = sqlite3.connect(':memory:')
        engines.setup(db)
        db.execute('INSERT OR REPLACE INTO engine_settings VALUES (?,?)',
                   ('claude-desktop', json.dumps({'socket': str(runtime_paths.legacy_paths()['quick_apply'])})))
        self.assertIsNone(claude_desktop._configured_socket(db))
        db.close()


class ObsoletePathScanTests(unittest.TestCase):
    """Les anciens chemins ne survivent que dans des mentions historiques explicites."""

    ALLOWED = re.compile(r'^(docs/archive/|archive/|CHANGELOG\.md|docs/runbooks/RUN-SOCKETS-MIGRATION\.md|'
                         r'reprise/runtime_paths\.py|reprise/tests/test_runtime_paths\.py|reprise/tests/test_setup_check\.py)')

    def test_no_live_reference_to_old_paths(self):
        if not (REPO / '.git').exists():
            self.skipTest('hors dépôt Git')
        args = ['git', '-C', str(REPO), 'grep', '-n']
        for pattern in OLD_PATTERNS:
            args += ['-e', pattern]
        found = subprocess.run(args, capture_output=True, text=True)
        offenders = [line for line in found.stdout.splitlines()
                     if not self.ALLOWED.match(line) and '#323' not in line]
        self.assertEqual(offenders, [])


if __name__ == '__main__':
    unittest.main()
