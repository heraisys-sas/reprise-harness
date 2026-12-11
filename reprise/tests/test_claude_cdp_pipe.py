"""Tests unitaires pour claude_cdp_pipe.py.

Tous les tests utilisent des mocks et le helper test_bidirectional().
Aucun Chrome réel n'est lancé.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

# Autonome : ne dépend pas d'un autre module de test pour trouver reprise/ (#423).
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class TestPipeBidirectional(unittest.TestCase):
    """Vérifier que le framing NUL fonctionne avec un enfant simulé."""

    def test_bidirectional_echo(self):
        """test_bidirectional() doit renvoyer True avec cat."""
        from claude_cdp_pipe import test_bidirectional
        self.assertTrue(test_bidirectional())

    def test_bidirectional_json_roundtrip(self):
        """Test JSON+NUL en boucle via cat."""
        rA, wA = os.pipe()
        rB, wB = os.pipe()

        proc = subprocess.Popen(
            ['cat'],
            stdin=rA, stdout=wB, stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )

        os.close(rA)
        os.close(wB)

        # Envoyer plusieurs frames
        messages = [
            {"id": 1, "method": "Test.get", "params": {}},
            {"id": 2, "method": "Runtime.evaluate", "params": {"expression": "1+1"}},
        ]
        for msg in messages:
            payload = json.dumps(msg).encode() + b'\0'
            os.write(wA, payload)

            raw = bytearray()
            deadline = time.monotonic() + 2
            while b'\0' not in raw and time.monotonic() < deadline:
                try:
                    chunk = os.read(rB, 4096)
                    if not chunk:
                        break
                    raw.extend(chunk)
                except BlockingIOError:
                    time.sleep(0.05)

            frame = raw.rstrip(b'\0')
            parsed = json.loads(frame.decode('utf-8'))
            self.assertEqual(parsed, msg)

        os.close(wA)
        os.close(rB)
        proc.wait(timeout=5)


class TestTerminateChrome(unittest.TestCase):
    """Vérifier terminate_chrome sur des processus fictifs."""

    def test_terminate_none(self):
        """terminate_chrome(None) ne doit pas planter."""
        from claude_cdp_pipe import terminate_chrome
        result = terminate_chrome(None)
        self.assertIsNone(result)

    def test_terminate_sigterm_then_sigkill(self):
        """terminate_chrome envoie SIGTERM, attend borné, puis SIGKILL."""
        from claude_cdp_pipe import terminate_chrome
        mock_proc = mock.MagicMock()
        mock_proc.wait.side_effect = subprocess.TimeoutExpired(['fake'], 1)
        terminate_chrome(mock_proc, timeout=0.1)
        mock_proc.terminate.assert_called_once()
        mock_proc.kill.assert_called_once()


class TestProfileHelpers(unittest.TestCase):
    """Vérifier les helpers de profil/verrouillage."""

    def test_profile_dir_default(self):
        """_profile_dir retourne le chemin par défaut."""
        from claude_cdp_pipe import _profile_dir
        path = _profile_dir()
        self.assertIsInstance(path, Path)
        # macOS: ~/.local/share/claude-cdp/chrome
        self.assertIn('claude-cdp', path.parts)
        self.assertEqual(path.name, 'chrome')

    def test_profile_dir_env_override(self):
        """L'environnement CLAUDE_CDP_PROFILE override le chemin."""
        with mock.patch.dict(os.environ, {'CLAUDE_CDP_PROFILE': '/tmp/test-profile'}):
            from claude_cdp_pipe import _profile_dir
            path = _profile_dir()
            self.assertEqual(str(path), '/tmp/test-profile')

    def test_chrome_bin_default(self):
        """_chrome_bin retourne le chemin Google Chrome par défaut."""
        from claude_cdp_pipe import _chrome_bin
        self.assertIn('Google Chrome', _chrome_bin())

    def test_chrome_bin_env_override(self):
        """L'environnement CLAUDE_CDP_CHROME override le chemin."""
        with mock.patch.dict(os.environ, {'CLAUDE_CDP_CHROME': '/usr/bin/chromium'}):
            from claude_cdp_pipe import _chrome_bin
            self.assertEqual(_chrome_bin(), '/usr/bin/chromium')

    def test_sweep_dead_lock_no_file(self):
        """sweep_dead_lock sans fichier retourne False (rien à balayer)."""
        from claude_cdp_pipe import sweep_dead_lock
        with tempfile.TemporaryDirectory() as td:
            lock_path = Path(td) / 'test-pid'
            result = sweep_dead_lock(lock_path)
            self.assertFalse(result)

    def test_sweep_dead_lock_dead_process(self):
        """sweep_dead_lock avec PID mort supprime le fichier."""
        from claude_cdp_pipe import sweep_dead_lock
        with tempfile.TemporaryDirectory() as td:
            lock_path = Path(td) / 'test-pid'
            lock_path.write_text('99999999')  # PID inexistant
            result = sweep_dead_lock(lock_path)
            self.assertTrue(result)
            self.assertFalse(lock_path.exists())

    def test_lock_pid_le_one_is_never_probed_issue_94(self):
        """Un verrou à 0, -1 ou 1 vise un groupe ou launchd : verrou libre, aucun kill."""
        from claude_cdp_pipe import check_profile_busy, sweep_dead_lock
        with tempfile.TemporaryDirectory() as td, mock.patch('claude_cdp_pipe.os.kill') as kill:
            lock_path = Path(td) / 'test-pid'
            for value in ('0', '-1', '1', '-4242'):
                lock_path.write_text(value)
                self.assertIsNone(check_profile_busy(lock_path))
                self.assertTrue(sweep_dead_lock(lock_path))
                self.assertFalse(lock_path.exists())
            kill.assert_not_called()

    def test_check_profile_busy_alive(self):
        """check_profile_busy avec PID vivant retourne dict."""
        # Utiliser notre propre PID (toujours vivant)
        from claude_cdp_pipe import check_profile_busy
        with tempfile.TemporaryDirectory() as td:
            lock_path = Path(td) / 'test-pid'
            lock_path.write_text(str(os.getpid()))
            result = check_profile_busy(lock_path)
            self.assertIsNotNone(result)
            self.assertFalse(result['ok'])
            self.assertEqual(result['status'], 'profile_busy')

    def test_check_profile_busy_dead(self):
        """check_profile_busy avec PID mort retourne None."""
        from claude_cdp_pipe import check_profile_busy
        with tempfile.TemporaryDirectory() as td:
            lock_path = Path(td) / 'test-pid'
            lock_path.write_text('99999999')
            result = check_profile_busy(lock_path)
            self.assertIsNone(result)

    def test_write_lock(self):
        """write_lock écrit le PID dans le fichier."""
        from claude_cdp_pipe import write_lock
        with tempfile.TemporaryDirectory() as td:
            lock_path = Path(td) / 'test-pid'
            write_lock(lock_path, 12345)
            self.assertEqual(lock_path.read_text().strip(), '12345')


class TestLaunchChromeBlocked(unittest.TestCase):
    """Vérifier que launch_chrome échoue gracieusement sans Chrome."""

    def test_launch_chrome_missing_binary(self):
        """launch_chrome avec un bininaire inexistant lève RuntimeError."""
        from claude_cdp_pipe import launch_chrome
        with tempfile.TemporaryDirectory() as td:
            profile = Path(td) / 'profile'
            with mock.patch('claude_cdp_pipe._chrome_bin', return_value='/nonexistent/chrome'):
                with self.assertRaises(RuntimeError):
                    launch_chrome(profile)


class TestSingletonLockSweep(unittest.TestCase):
    """#105 : SingletonLock supprimé seulement s'il est prouvé orphelin."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.profile = Path(self.td.name) / 'chrome'
        self.profile.mkdir()
        self.env = mock.patch.dict(os.environ, {'CLAUDE_CDP_PROFILE': str(self.profile)})
        self.env.start()
        self.host = mock.patch('claude_cdp_pipe.socket.gethostname', return_value='mac.home')
        self.host.start()
        self.stderr = mock.patch('claude_cdp_pipe.sys.stderr')
        self.stderr.start()

    def tearDown(self):
        self.stderr.stop()
        self.host.stop()
        self.env.stop()
        self.td.cleanup()

    def _lock(self, target, profile=None):
        lock = (profile or self.profile) / 'SingletonLock'
        os.symlink(target, lock)
        return lock

    def _sweep(self, kill_effect=None, profile=None):
        from claude_cdp_pipe import sweep_orphan_singleton_lock
        with mock.patch('claude_cdp_pipe.os.kill', side_effect=kill_effect) as kill:
            return sweep_orphan_singleton_lock(profile or self.profile), kill

    def test_absent(self):
        result, kill = self._sweep()
        self.assertEqual(result['decision'], 'absent')
        kill.assert_not_called()

    def test_dead_pid_same_host_removed_with_companions(self):
        lock = self._lock('mac.home-91060')
        os.symlink('/nonexistent/socket', self.profile / 'SingletonSocket')
        os.symlink('123456', self.profile / 'SingletonCookie')
        result, kill = self._sweep(ProcessLookupError)
        kill.assert_called_once_with(91060, 0)
        self.assertEqual(result['decision'], 'removed')
        self.assertFalse(os.path.lexists(lock))
        self.assertFalse(os.path.lexists(self.profile / 'SingletonSocket'))
        self.assertFalse(os.path.lexists(self.profile / 'SingletonCookie'))

    def test_hyphenated_hostname_parsed(self):
        lock = self._lock('mac-pro.local-4242')
        with mock.patch('claude_cdp_pipe.socket.gethostname', return_value='mac-pro.local'):
            result, kill = self._sweep(ProcessLookupError)
        kill.assert_called_once_with(4242, 0)
        self.assertEqual(result['decision'], 'removed')
        self.assertFalse(os.path.lexists(lock))

    def test_alive_pid_kept(self):
        lock = self._lock('mac.home-4769')
        os.symlink('123456', self.profile / 'SingletonCookie')
        result, _ = self._sweep(None)
        self.assertEqual(result['decision'], 'alive')
        self.assertTrue(lock.is_symlink())
        self.assertTrue((self.profile / 'SingletonCookie').is_symlink())

    def test_permission_error_means_alive(self):
        lock = self._lock('mac.home-4769')
        result, _ = self._sweep(PermissionError)
        self.assertEqual(result['decision'], 'alive')
        self.assertTrue(lock.is_symlink())

    def test_foreign_host_kept_without_probe(self):
        lock = self._lock('other.host-91060')
        result, kill = self._sweep(ProcessLookupError)
        self.assertEqual(result['decision'], 'foreign_host')
        kill.assert_not_called()
        self.assertTrue(lock.is_symlink())

    def test_invalid_or_unparsable_kept_without_probe(self):
        for target, decision in (('mac.home-1', 'invalid_pid'), ('mac.home-0', 'invalid_pid'),
                                 ('garbage', 'unparsable'), ('mac.home-12a', 'unparsable'),
                                 ('-123', 'unparsable')):
            lock = self._lock(target)
            result, kill = self._sweep(ProcessLookupError)
            self.assertEqual(result['decision'], decision, target)
            kill.assert_not_called()
            self.assertTrue(lock.is_symlink())
            lock.unlink()

    def test_regular_file_kept(self):
        lock = self.profile / 'SingletonLock'
        lock.write_text('mac.home-91060')
        result, kill = self._sweep(ProcessLookupError)
        self.assertEqual(result['decision'], 'not_symlink')
        kill.assert_not_called()
        self.assertTrue(lock.exists())

    def test_non_dedicated_profile_kept_even_if_dead(self):
        other = Path(self.td.name) / 'user-chrome'
        other.mkdir()
        lock = self._lock('mac.home-91060', profile=other)
        result, kill = self._sweep(ProcessLookupError, profile=other)
        self.assertEqual(result['decision'], 'not_dedicated')
        kill.assert_not_called()
        self.assertTrue(lock.is_symlink())

    def test_launch_chrome_sweeps_before_launch(self):
        import claude_cdp_pipe
        lock = self._lock('mac.home-91060')
        seen = {}

        def fake_launch(program, arguments, *, label='CDP'):
            seen['lock_present'] = os.path.lexists(lock)
            proc = mock.Mock(pid=4769)
            return mock.Mock(), proc

        real_kill = os.kill
        def kill(pid, sig):
            if pid == 91060:
                raise ProcessLookupError
            return real_kill(pid, sig)

        with mock.patch.object(claude_cdp_pipe, 'launch_cdp_process', side_effect=fake_launch) as launch, \
                mock.patch('claude_cdp_pipe.os.kill', side_effect=kill):
            transport, proc = claude_cdp_pipe.launch_chrome(self.profile)
        launch.assert_called_once()
        self.assertFalse(seen['lock_present'])
        self.assertEqual(proc.pid, 4769)


class TestBuildChromeArgs(unittest.TestCase):
    """Vérifier les arguments Chrome générés."""

    def test_build_chrome_args(self):
        from claude_cdp_pipe import build_chrome_args
        with tempfile.TemporaryDirectory() as td:
            profile = Path(td) / 'profile'
            args = build_chrome_args(profile)
            self.assertIn('--remote-debugging-pipe', args)
            self.assertIn(f'--user-data-dir={profile}', args)
            self.assertIn('--app=https://claude.ai', args)
            self.assertIn('--disable-blink-features=AutomationControlled', args)
            self.assertIn('--no-first-run', args)
            self.assertIn('--no-default-browser-check', args)


class TestPipeTimeout(unittest.TestCase):
    """Vérifier le timeout CDP et l'état mort du transport après expiration."""

    @staticmethod
    def _close_quiet(handle):
        try:
            handle.close()
        except OSError:
            pass

    def test_call_times_out_then_transport_is_dead(self):
        """Aucune réponse : TimeoutError borné, puis RuntimeError sur réutilisation."""
        from claude_cdp_pipe import PipeTransport
        r_read, w_keep = os.pipe()   # le transport lit r_read ; w_keep reste ouvert
        r_keep, w_write = os.pipe()  # le transport écrit w_write ; r_keep reste ouvert
        self.addCleanup(os.close, w_keep)
        self.addCleanup(os.close, r_keep)
        transport = PipeTransport(mock.MagicMock(), r_read, w_write, timeout=0.5)
        self.addCleanup(self._close_quiet, transport._writer)
        self.addCleanup(self._close_quiet, transport._reader)

        start = time.monotonic()
        with self.assertRaises(TimeoutError):
            transport.call('Target.getTargets', {})
        self.assertLess(time.monotonic() - start, 5, 'timeout non appliqué')

        with self.assertRaisesRegex(RuntimeError, 'dead'):
            transport.call('Target.getTargets', {})


class TestPickAndAttachOrigin(unittest.TestCase):
    """Vérifie que pick_and_attach valide l'origine exacte https://claude.ai."""

    def _make_transport(self, urls):
        from claude_cdp_pipe import PipeTransport
        t = PipeTransport.__new__(PipeTransport)
        t._id = 0
        t._session_id = None
        t._dead = False
        t._notifications = []
        calls = []

        def fake_call(method, params=None):
            calls.append((method, params))
            if method == 'Target.getTargets':
                return {'targetInfos': [{'type': 'page', 'url': u, 'targetId': f'T{i}'}
                                        for i, u in enumerate(urls)]}
            if method == 'Target.attachToTarget':
                return {'sessionId': 'S-ok'}
            return {}

        t.call = fake_call
        return t, calls

    def test_rejects_spoofed_origins_and_partial_chat_ids(self):
        chat_id = '12345678-1234-1234-1234-123456789abc'
        for bad_url in (
            f'https://evil.test/claude.ai/chat/{chat_id}',
            f'https://claude.ai.evil.test/chat/{chat_id}',
            f'http://claude.ai/chat/{chat_id}',
            f'https://user@claude.ai/chat/{chat_id}',
            f'https://evil.test/?url=https://claude.ai/chat/{chat_id}',
            f'https://claude.ai/chat/{chat_id}extra',
        ):
            with self.subTest(bad_url=bad_url):
                t, _ = self._make_transport([bad_url])
                with self.assertRaises(RuntimeError):
                    t.pick_and_attach(chat_id)

    def test_accepts_exact_https_claude_ai_chat_url(self):
        chat_id = '12345678-1234-1234-1234-123456789abc'
        for ok_url in (
            f'https://claude.ai/chat/{chat_id}',
            f'https://claude.ai/chat/{chat_id}?q=1#frag',
        ):
            with self.subTest(ok_url=ok_url):
                t, calls = self._make_transport([f'https://evil.test/claude.ai/chat/{chat_id}', ok_url])
                sid = t.pick_and_attach(chat_id)
                self.assertEqual(sid, 'S-ok')
                self.assertEqual(calls[-1], ('Target.attachToTarget', {'targetId': 'T1', 'flatten': True}))


if __name__ == '__main__':
    unittest.main()
