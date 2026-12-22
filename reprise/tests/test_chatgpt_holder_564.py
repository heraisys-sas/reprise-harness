"""#564 lot 2 : holder ChatGPT enfant de Reprise (récupération du profil, service)."""
import os
from pathlib import Path
import signal
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import chatgpt_desktop_pipe as pipe  # noqa: E402
import chatgpt_holder as _holder  # noqa: E402
import managed_services  # noqa: E402


class ReclaimProfileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'profiles'
        self.root.mkdir(mode=0o700)
        self.profile = self.root / 'dedicated'
        self.lock = self.root / '.dedicated.cdp-pipe.lock'
        self.cmd = ('/Applications/ReChatGPT.app/Contents/MacOS/ChatGPT --remote-debugging-pipe '
                    '--user-data-dir=%s --no-first-run' % self.profile)

    def reclaim(self, table, **kw):
        kills = []
        result = pipe.reclaim_profile(self.root, table=table, kill=lambda pid, sig: kills.append((pid, sig)),
                                      alive=kw.pop('alive', lambda pid: False), sleep=lambda s: None, **kw)
        return result, kills

    def test_live_holder_socket_is_held_and_untouched(self):
        with mock.patch.object(_holder, '_holder_connect', return_value=mock.MagicMock()):
            result, kills = self.reclaim([(500, 1, self.cmd)])
        self.assertEqual(result['status'], 'held')
        self.assertEqual(kills, [])

    def test_orphaned_instance_of_this_profile_is_terminated_and_stale_lock_removed(self):
        self.lock.write_text('500')
        result, kills = self.reclaim([(500, 1, self.cmd), (501, 500, 'renderer ' + self.cmd)])
        self.assertEqual(result, {'status': 'clear', 'terminated': [500], 'stale_lock_removed': True})
        self.assertEqual(kills, [(500, signal.SIGTERM)])
        self.assertFalse(self.lock.exists())

    def test_instance_that_ignores_sigterm_is_killed(self):
        result, kills = self.reclaim([(500, 1, self.cmd)], alive=lambda pid: True)
        self.assertEqual(kills, [(500, signal.SIGTERM), (500, signal.SIGKILL)])
        self.assertEqual(result['terminated'], [500])

    def test_lock_owner_with_live_holder_parent_is_held(self):
        # Holder (détaché ou non) en cours de démarrage : socket pas encore lié.
        self.lock.write_text('500')
        result, kills = self.reclaim([(500, 4242, self.cmd)])
        self.assertEqual(result, {'status': 'held', 'reason': 'lock_owner_alive'})
        self.assertEqual(kills, [])
        self.assertTrue(self.lock.exists())

    def test_fresh_empty_lock_is_held_old_one_is_removed(self):
        self.lock.write_text('')
        self.assertEqual(self.reclaim([])[0]['reason'], 'lock_starting')
        old = time.time() - 3600
        os.utime(self.lock, (old, old))
        self.assertEqual(self.reclaim([])[0]['stale_lock_removed'], True)

    def test_other_profiles_and_prefix_paths_are_never_touched(self):
        other = self.cmd.replace(str(self.profile), str(self.profile) + '-copy')
        no_pipe = self.cmd.replace('--remote-debugging-pipe ', '')
        result, kills = self.reclaim([(600, 1, other), (601, 1, no_pipe)])
        self.assertEqual(kills, [])
        self.assertEqual(result['terminated'], [])

    def test_profile_path_with_spaces_matches_exactly(self):
        self.assertTrue(pipe._owns_profile('x --remote-debugging-pipe --user-data-dir=/a b/dedicated', Path('/a b/dedicated')))
        self.assertFalse(pipe._owns_profile('x --remote-debugging-pipe --user-data-dir=/a b/dedicated2', Path('/a b/dedicated')))


class SupervisedServeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'profiles'
        self.binary = Path(tmp.name) / 'ReChatGPT'
        self.binary.write_text('#!/bin/sh\nexit 0\n')
        self.binary.chmod(0o700)

    def test_held_profile_refuses_before_any_launch(self):
        with mock.patch.object(_holder, 'reclaim_profile', return_value={'status': 'held', 'reason': 'lock_owner_alive'}), \
             mock.patch.object(_holder, 'launch_cdp_process') as launch:
            result = pipe.serve(self.binary, self.root, supervised=True)
        launch.assert_not_called()
        self.assertEqual(result['reason'], 'holder_already_running')

    def test_supervised_holder_closes_its_instance_when_it_ends(self):
        proc = mock.Mock(pid=777)
        proc.poll.return_value = None
        with mock.patch.object(_holder, 'reclaim_profile', return_value={'status': 'clear'}), \
             mock.patch.object(_holder, 'launch_cdp_process', return_value=(mock.MagicMock(), proc)), \
             mock.patch.object(_holder, 'census', return_value={'status': 'target_missing'}), \
             mock.patch.object(_holder.time, 'sleep'), \
             mock.patch.object(_holder, 'terminate_chrome') as terminate:
            result = pipe.serve(self.binary, self.root, supervised=True)
        self.assertEqual(result['reason'], 'holder_not_ready')
        terminate.assert_called_once_with(proc, timeout=5)
        self.assertFalse((self.root / '.dedicated.cdp-pipe.lock').exists())
        self.assertEqual(pipe._SUPERVISED_RUNTIME, {})

    def test_unsupervised_holder_keeps_pre_564_contract(self):
        proc = mock.Mock(pid=778)
        proc.poll.return_value = None
        with mock.patch.object(_holder, 'launch_cdp_process', return_value=(mock.MagicMock(), proc)), \
             mock.patch.object(_holder, 'census', return_value={'status': 'target_missing'}), \
             mock.patch.object(_holder.time, 'sleep'), \
             mock.patch.object(_holder, 'terminate_chrome') as terminate:
            pipe.serve(self.binary, self.root)
        terminate.assert_not_called()

    def test_guard_exit_closes_owned_instance_then_exits(self):
        proc = mock.Mock()
        proc.poll.return_value = None
        pipe._SUPERVISED_RUNTIME['runtime'] = {'proc': proc}
        self.addCleanup(pipe._SUPERVISED_RUNTIME.clear)
        with mock.patch.object(_holder, 'terminate_chrome') as terminate, \
             mock.patch.object(_holder.os, '_exit') as exit_:
            pipe.guard_exit()
        terminate.assert_called_once_with(proc, timeout=3)
        exit_.assert_called_once_with(75)

    def test_cli_serve_is_refused(self):
        with mock.patch.object(_holder, 'serve') as serve, mock.patch('sys.stdout'):
            code = pipe.main(['serve'])
        serve.assert_not_called()
        self.assertEqual(code, 2)


class HolderServiceRunTests(unittest.TestCase):
    def run_holder(self, outcome):
        with mock.patch.object(pipe, 'serve', return_value=outcome) as serve, mock.patch('sys.stderr'):
            code = managed_services.main(['chatgpt-holder'], environ={'REPRISE_PARENT_PID': '4242'},
                                         install=mock.Mock())
        serve.assert_called_once_with(name='dedicated', supervised=True)
        return code

    def test_exit_codes(self):
        self.assertEqual(self.run_holder({'status': 'refused', 'reason': 'holder_already_running'}), 73)
        self.assertEqual(self.run_holder({'status': 'refused', 'reason': 'binary_unavailable'}), 78)
        self.assertEqual(self.run_holder({'status': 'holder_stopped'}), 0)
        self.assertEqual(self.run_holder({'status': 'refused', 'reason': 'holder_not_ready'}), 1)

    def test_holder_guard_closes_rechatgpt_first(self):
        install = mock.Mock()
        with mock.patch.object(pipe, 'serve', return_value={'status': 'holder_stopped'}), mock.patch('sys.stderr'):
            managed_services.main(['chatgpt-holder'], environ={'REPRISE_PARENT_PID': '4242'}, install=install)
        self.assertIs(install.call_args.kwargs['on_exit'], managed_services._holder_guard_exit)

    def test_refused_without_parent(self):
        with mock.patch.object(pipe, 'serve') as serve, mock.patch('sys.stderr'):
            self.assertEqual(managed_services.main(['chatgpt-holder'], environ={}), 2)
        serve.assert_not_called()


class HolderDriftTests(unittest.TestCase):
    def test_app_bundle_holder_is_managed(self):
        ident = pipe.holder_identity('/Applications/Reprise.app/Contents/Resources/helpers/chatgpt_desktop_pipe.py')
        self.assertTrue(ident['managed'])
        self.assertTrue(ident['app_bundle'])
        self.assertIsNone(ident['release_identity'])
        self.assertFalse(pipe.holder_identity('/tmp/source/reprise/chatgpt_desktop_pipe.py')['managed'])

    def drift(self, started_at, op_start):
        import managed_update
        record = {'pid': 9, 'script': 's', 'managed': True, 'app_bundle': True,
                  'release_identity': None, 'started_at': started_at}
        with mock.patch.object(pipe, 'live_holder_record', return_value=('live', record)):
            return managed_update.chatgpt_holder_drift('/home', 'f' * 64, op_start)

    def test_app_bundle_holder_current_after_relaunch(self):
        observed, update = self.drift(200.0, 100.0)
        self.assertTrue(observed['current'])
        self.assertIsNone(update)

    def test_app_bundle_holder_started_before_operation_is_outdated(self):
        observed, update = self.drift(50.0, 100.0)
        self.assertFalse(observed['current'])
        self.assertEqual(update['reason'], 'holder_app_not_relaunched')


class ParentGuardFdTests(unittest.TestCase):
    @unittest.skipUnless(hasattr(__import__('select'), 'kqueue'), 'kqueue (macOS/BSD)')
    def test_kqueue_never_lands_on_cdp_fds(self):
        # launch_cdp_process réaffecte les fd 3/4 : le kqueue du garde-fou doit être au-dessus.
        import parent_guard
        queue = parent_guard._kqueue()
        try:
            self.assertGreaterEqual(queue.fileno(), parent_guard._LOW_FDS)
        finally:
            queue.close()


if __name__ == '__main__':
    unittest.main()
