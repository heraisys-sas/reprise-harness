"""#638 : mort silencieuse de ReChatGPT (enfant du holder) détectée et tracée."""
import io
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import chatgpt_desktop_pipe as pipe  # noqa: E402
import chatgpt_holder as _holder  # noqa: E402


def child(pid, returncode=None):
    proc = mock.Mock(pid=pid)
    proc.poll.return_value = returncode
    return proc


class ChildExitInfoTests(unittest.TestCase):
    def info(self, runtime):
        err = io.StringIO()
        with mock.patch.object(sys, 'stderr', err):
            result = pipe._child_exit_info(runtime)
        return result, err.getvalue()

    def test_alive_child_has_no_exit_info_and_no_log(self):
        runtime = {'proc': child(10)}
        result, log = self.info(runtime)
        self.assertIsNone(result)
        self.assertEqual(log, '')
        self.assertNotIn('child_exit', runtime)

    def test_missing_proc_is_not_an_exit(self):
        self.assertEqual(self.info({})[0], None)

    def test_normal_exit(self):
        result, log = self.info({'proc': child(11, 0)})
        self.assertEqual((result['pid'], result['returncode'], result['signal']),
                         (11, 0, None))
        self.assertIn('exited_at', result)
        self.assertIn('pid=11 returncode=0 signal=None', log)

    def test_signal_crash_maps_negative_returncode(self):
        for returncode, number in ((-11, 11), (-9, 9)):
            with self.subTest(returncode=returncode):
                result, log = self.info({'proc': child(12, returncode)})
                self.assertEqual(result['returncode'], returncode)
                self.assertEqual(result['signal'], number)
                self.assertIn('signal=%d' % number, log)

    def test_logged_once_and_memoized(self):
        runtime = {'proc': child(13, -11)}
        first, log1 = self.info(runtime)
        second, log2 = self.info(runtime)
        self.assertIn('child exited', log1)
        self.assertEqual(log2, '')
        self.assertIs(first, second)

    def test_release_marks_exit_as_expected(self):
        proc = child(14, None)
        runtime = {'proc': proc, 'transport': mock.MagicMock()}
        proc.poll.side_effect = [None, 0, 0]
        with mock.patch.object(_holder, 'terminate_chrome'):
            self.assertEqual(pipe._holder_release(runtime), {'status': 'released'})
        proc.poll.side_effect = None
        proc.poll.return_value = -15
        result, _ = self.info(runtime)
        self.assertTrue(result['expected'])


class HolderDiagChildExitTests(unittest.TestCase):
    def test_dead_child_reports_child_exited_without_census(self):
        runtime = {'proc': child(20, -11), 'transport': mock.MagicMock()}
        with mock.patch.object(_holder, 'census') as census, \
                mock.patch.object(sys, 'stderr', io.StringIO()):
            result = pipe._holder_diag(runtime)
        census.assert_not_called()
        self.assertEqual(result['status'], 'child_exited')
        self.assertIsNone(result['diag'])
        self.assertEqual(result['child_exit']['signal'], 11)
        self.assertEqual(result['child_exit']['pid'], 20)

    def test_live_child_without_pipe_stays_pipe_unavailable(self):
        runtime = {'proc': child(21, None), 'transport': mock.MagicMock()}
        with mock.patch.object(_holder, 'census', side_effect=TimeoutError):
            result = pipe._holder_diag(runtime)
        self.assertEqual(result, {'status': 'pipe_unavailable', 'diag': None})


class EnsureAfterChildExitTests(unittest.TestCase):
    def test_ensure_relaunches_and_resets_exit_memory(self):
        dead = child(30, -9)
        fresh = child(31, None)
        runtime = {'proc': dead, 'transport': mock.MagicMock()}
        new_transport = mock.MagicMock()
        err = io.StringIO()
        with mock.patch.object(sys, 'stderr', err), \
                mock.patch.object(_holder, 'build_args', return_value=[]), \
                mock.patch.object(_holder, 'terminate_chrome'), \
                mock.patch.object(_holder, 'launch_cdp_process',
                                  return_value=(new_transport, fresh)), \
                mock.patch.object(_holder, 'census',
                                  side_effect=[TimeoutError, {'status': 'ready'}]), \
                mock.patch.object(_holder.time, 'sleep'):
            before = pipe._holder_diag(runtime)
            self.assertEqual(before['status'], 'child_exited')
            result = pipe._holder_ensure(runtime, Path('/x/ChatGPT'), Path('/x/p'))
        self.assertEqual(result, {'status': 'ready', 'verified': True})
        self.assertIs(runtime['proc'], fresh)
        self.assertIs(runtime['transport'], new_transport)
        self.assertNotIn('child_exit', runtime)
        self.assertEqual(err.getvalue().count('child exited'), 1)
        # Le nouvel enfant vivant n'est plus signalé comme mort.
        self.assertIsNone(pipe._child_exit_info(runtime))

    def test_new_child_death_is_logged_again(self):
        runtime = {'proc': child(40, 0)}
        err = io.StringIO()
        with mock.patch.object(sys, 'stderr', err):
            pipe._child_exit_info(runtime)
            runtime.pop('child_exit')            # ce que fait _holder_relaunch
            runtime['proc'] = child(41, -11)
            info = pipe._child_exit_info(runtime)
        self.assertEqual(info['pid'], 41)
        self.assertEqual(err.getvalue().count('child exited'), 2)


if __name__ == '__main__':
    unittest.main()
