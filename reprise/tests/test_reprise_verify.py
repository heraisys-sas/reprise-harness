"""Tests de reprise_verify (#327) : faux projet Git, commande déclarée, sandbox-exec réel."""
import errno
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
import expert_mcp  # noqa: E402
from project_registry import ProjectRegistry  # noqa: E402
import reprise_issue_finish as finish_mod  # noqa: E402
import reprise_issue_save as save_mod  # noqa: E402
import reprise_verify as rv  # noqa: E402
import test_reprise_issue_finish as finish_tests  # noqa: E402

SANDBOX = rv.sandbox_available()


def git(cwd, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@e', GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@e')
    return subprocess.run(['git', '-C', str(cwd), *args], check=True, capture_output=True, text=True,
                          env=env).stdout.strip()


MOD_A = 'def add(a, b):\n    return a + b\n'
MOD_B = 'def mul(a, b):\n    return a * b\n'
HEADER = 'import os, sys, unittest\nsys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pkg"))\n'
TEST_A = HEADER + 'import mod_a\n\nclass A(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(mod_a.add(1, 2), 3)\n'
TEST_B = HEADER + 'from mod_b import mul\n\nclass B(unittest.TestCase):\n    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n'
TEST_SLOW = HEADER + '''import subprocess, time
HERE = os.path.dirname(os.path.abspath(__file__))

class Slow(unittest.TestCase):
    def test_slow(self):
        if os.path.exists(os.path.join(HERE, "..", "SLOW")):
            child = subprocess.Popen(["sleep", "60"])
            with open(os.path.join(HERE, "..", "child.pid"), "w") as f:
                f.write(str(child.pid))
            time.sleep(60)
'''
TEST_FLAKY = HEADER + '''HERE = os.path.dirname(os.path.abspath(__file__))

class Flaky(unittest.TestCase):
    def test_once(self):
        flag = os.path.join(HERE, "..", "FLAKY")
        if os.path.exists(flag):
            os.remove(flag)
            self.fail("échec transitoire")
'''
PROBE = '''import os, pwd, socket, json
out = {"home": os.environ.get("HOME"), "tmpdir": os.environ.get("TMPDIR"), "env": sorted(os.environ)}
real = pwd.getpwuid(os.getuid()).pw_dir
try:
    open(os.path.join(real, "rv-probe-should-fail"), "w").close()
    out["write_real_home"] = "allowed"
    os.remove(os.path.join(real, "rv-probe-should-fail"))
except OSError as e:
    out["write_real_home"] = "denied"
try:
    socket.create_connection(("1.1.1.1", 443), timeout=3).close()
    out["network"] = "open"
except OSError as e:
    out["network"] = "denied" if e.errno == 1 else "error %s" % e.errno
for name in (".codex", ".ssh", ".reprise", ".claude", "Library/Keychains"):
    try:
        os.listdir(os.path.join(real, name))
        out[name] = "readable"
    except OSError as e:
        out[name] = "denied" if e.errno == 1 else "absent"
with open("probe.json", "w") as f:
    json.dump(out, f)
'''


class FakeProject(unittest.TestCase):
    """Dépôt Git temporaire (branche dev), registre et commande déclarée."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='rvt-', dir=rv._tmp_root())).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # Instantanés des jobs admis mais jamais lancés par un test.
        self.addCleanup(lambda: rv.sweep_snapshots(self.state, set(), time.time() + 2 * rv.SNAPSHOT_ORPHAN_S))
        self.repo = self.tmp / 'repo'
        self.state = self.tmp / 'state'
        (self.repo / 'pkg').mkdir(parents=True)
        (self.repo / 'tests').mkdir()
        (self.repo / 'pkg/mod_a.py').write_text(MOD_A)
        (self.repo / 'pkg/mod_b.py').write_text(MOD_B)
        (self.repo / 'tests/test_mod_a.py').write_text(TEST_A)
        (self.repo / 'tests/test_mod_b.py').write_text(TEST_B)
        (self.repo / 'tests/test_slow.py').write_text(TEST_SLOW)
        (self.repo / 'tests/test_flaky.py').write_text(TEST_FLAKY)
        (self.repo / 'README.md').write_text('# fake\n')
        (self.repo / '.gitignore').write_text('/issues/\n*.pid\nSLOW\nFLAKY\nprobe.json\n')
        git(self.repo, 'init', '-q', '-b', 'dev')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'base')
        self.registry = ProjectRegistry(self.state)
        self.addCleanup(self.registry.close)
        self.project = self.registry.create('Fake', self.repo, self.repo)
        self.config = {'full': ['{python}', '-B', '-m', 'unittest', 'discover', '-s', 'tests', '-q'],
                       'targeted': {'argv': ['{python}', '-B', '-m', 'unittest', '{modules}', '-q'],
                                    'tests_dir': 'tests'},
                       'timeouts': {'targeted': 60, 'full': 60}}
        self.registry.set_verify(self.project['id'], self.config)
        self.wt = self.repo / 'issues' / '7'
        git(self.repo, 'worktree', 'add', '-q', '-b', 'feature', str(self.wt), 'dev')

    def keep_snapshots(self):
        """Instantanés conservés jusqu'à la fin du test (#431) : la commande n'écrit plus dans le worktree."""
        kept = []
        real = rv._remove_snapshot
        patcher = mock.patch.object(rv, '_remove_snapshot', lambda root: root and kept.append(root))
        patcher.start()
        self.addCleanup(lambda: [real(root) for root in kept])
        self.addCleanup(patcher.stop)
        return kept

    def snapshot_file(self, kept, name):
        roots = [root for root in kept if (Path(root) / 'tree' / name).exists()]
        self.assertTrue(roots, 'aucun instantané ne contient ' + name)
        return Path(roots[-1]) / 'tree' / name

    def submit(self, level='targeted', inline=True, **args):
        args.setdefault('worktree', str(self.wt))
        spawn = (lambda state, key: rv.run_job(state, key)) if inline else None
        return rv.submit(self.state, self.repo, dict(args, level=level), harness='test-harness',
                         harness_source='clientInfo', spawn=spawn)

    def verdict(self, level='targeted', **args):
        result = self.submit(level, **args)
        if result['status'] == 'admitted':
            result = rv.wait(self.state, result['request_key'], 60)
        self.assertEqual(result['status'], 'finished', result)
        return result['verdict']


@unittest.skipUnless(SANDBOX, 'sandbox-exec indisponible')
class VerifyRunTests(FakeProject):
    def test_full_passes_then_cached_without_rerun(self):
        verdict = self.verdict('full')
        self.assertEqual(verdict['status'], 'passed', verdict)
        self.assertEqual(verdict['counts']['tests'], 4)
        self.assertEqual(verdict['isolation']['kind'], 'sandbox-exec')
        self.assertFalse(verdict['cached'])
        self.assertEqual(verdict['tree_hash'], git(self.wt, 'rev-parse', 'HEAD^{tree}'))
        self.assertEqual(verdict['interpreter']['path'], os.path.realpath(sys.executable))
        with mock.patch.object(rv, 'execute', side_effect=AssertionError('relancé')):
            again = self.verdict('full')
            targeted = self.verdict('targeted')  # full du même arbre couvre targeted
        self.assertTrue(again['cached'])
        self.assertEqual(targeted['level'], 'full')
        self.assertTrue(targeted['cached'])

    def test_targeted_selects_changed_module_and_imputes_regression(self):
        (self.wt / 'pkg/mod_a.py').write_text('def add(a, b):\n    return a - b\n')
        verdict = self.verdict('targeted')
        self.assertEqual(verdict['level'], 'targeted')
        self.assertTrue(verdict['partial'])
        self.assertEqual((verdict['selected'], verdict['total']), (1, 4))
        self.assertEqual(verdict['status'], 'failed')
        self.assertEqual(verdict['failed_tests'], ['test_mod_a.A.test_add'])
        self.assertLessEqual(len(verdict['failures'][0]['excerpt'].splitlines()), rv.EXCERPT_LINES)
        self.assertEqual(verdict['regressions'], ['test_mod_a.A.test_add'])
        self.assertEqual(verdict['imputation'], 'regression')
        self.assertTrue(verdict['log_retained'])
        with rv.VerifyStore(self.state) as store:
            row = store.db.execute('SELECT harness, imputable, status FROM verify_observations').fetchone()
        self.assertEqual(tuple(row), ('test-harness', 1, 'failed'))

    def test_non_python_change_escalates_to_full(self):
        (self.wt / 'data.json').write_text('{}')
        verdict = self.verdict('targeted')
        self.assertEqual((verdict['level'], verdict['requested_level']), ('full', 'targeted'))
        self.assertIn('non Python', verdict['escalation_reason'])
        self.assertFalse(verdict['partial'])

    def test_timeout_kills_process_group(self):
        config = dict(self.config, timeouts={'targeted': 3, 'full': 3})
        self.registry.set_verify(self.project['id'], config)
        (self.wt / 'SLOW').write_text('1')
        kept = self.keep_snapshots()
        verdict = self.verdict('full')
        self.assertEqual(verdict['status'], 'timeout')
        self.assertEqual(verdict['imputation'], 'excluded')
        pid = int(self.snapshot_file(kept, 'child.pid').read_text())
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            self.fail('descendant encore vivant après le timeout')

    def test_flaky_rerun_passes(self):
        (self.wt / 'FLAKY').write_text('1')
        (self.wt / 'tests/test_flaky.py').write_text(TEST_FLAKY + '\n')
        verdict = self.verdict('targeted')
        self.assertEqual(verdict['status'], 'flaky', verdict)
        self.assertEqual(verdict['flaky_tests'], ['test_flaky.Flaky.test_once'])
        self.assertEqual(verdict['imputation'], 'excluded')

    def test_isolation_home_env_network_and_writes(self):
        (self.wt / 'probe.py').write_text(PROBE)
        self.registry.set_verify(self.project['id'], {'full': ['{python}', '-I', 'probe.py']})
        kept = self.keep_snapshots()
        with mock.patch.dict(os.environ, {'RV_SECRET_TOKEN': 'x'}):
            verdict = self.verdict('full')
        self.assertEqual(verdict['status'], 'passed', verdict)
        self.assertFalse((self.wt / 'probe.json').exists())  # le worktree n'est jamais écrit (#431)
        probe = json.loads(self.snapshot_file(kept, 'probe.json').read_text())
        self.assertNotEqual(probe['home'], os.path.expanduser('~'))
        self.assertTrue(probe['home'].startswith(rv._tmp_root()))
        self.assertNotIn('RV_SECRET_TOKEN', probe['env'])
        self.assertEqual(probe['write_real_home'], 'denied')
        self.assertEqual(probe['network'], 'denied')
        for name in ('.codex', '.ssh', '.reprise', '.claude', 'Library/Keychains'):
            self.assertNotEqual(probe[name], 'readable', name)

    def test_async_runner_and_wait_result_via_bridge(self):
        bridge = expert_mcp.Bridge(self.repo, {}, str(self.state), allowed_tools=['reprise_verify', 'wait_result'])
        self.addCleanup(bridge.db.close)
        bridge.dispatch({'method': 'initialize', 'params': {'clientInfo': {'name': 'dsh'}}})
        admitted = bridge.call('reprise_verify', {'issue': 7, 'level': 'full'})
        self.assertEqual(admitted['status'], 'admitted')
        self.assertEqual(admitted['next_call']['tool'], 'wait_result')
        again = bridge.call('reprise_verify', {'issue': 7, 'level': 'full'})
        self.assertEqual(again['request_key'], admitted['request_key'])  # job en cours dédupliqué
        result = bridge.wait_result({'request_key': admitted['request_key'], 'wait_seconds': 60})
        self.assertEqual(result['verdict']['status'], 'passed', result)
        content = expert_mcp.wait_content(result, 1)
        self.assertFalse(content['isError'])
        with rv.VerifyStore(self.state) as store:
            self.assertEqual(store.db.execute('SELECT harness FROM verify_observations').fetchone()[0], 'dsh')
        bridge.caller_backend = 'dsh'
        self.assertEqual(bridge._verify_source(), rv.DSH_TURN)
        listed = bridge.dispatch({'method': 'tools/list'})
        self.assertEqual(sorted(t['name'] for t in listed['tools']), ['reprise_verify', 'wait_result'])


class VerifyRefusalTests(FakeProject):
    def test_undeclared_command_refused(self):
        self.registry.set_verify(self.project['id'], None)
        with self.assertRaisesRegex(rv.VerifyRefused, 'non déclarée'):
            self.submit('full')

    def test_model_cannot_supply_command(self):
        with self.assertRaises(rv.VerifyRefused):
            rv.submit(self.state, self.repo, {'level': 'full', 'command': 'rm -rf /'}, spawn=lambda *a: None)
        with self.assertRaises(ValueError):
            rv.validate_config({'full': 'python3 -m unittest'})

    def test_worktree_outside_project_refused(self):
        other = self.tmp / 'other'
        other.mkdir()
        git(other, 'init', '-q')
        with self.assertRaisesRegex(rv.VerifyRefused, 'hors du projet'):
            self.submit('full', worktree=str(other))
        fake_issue = self.repo / 'issues' / '8'
        fake_issue.mkdir()
        git(fake_issue, 'init', '-q')  # sous issues/ mais autre dépôt
        with self.assertRaisesRegex(rv.VerifyRefused, 'dépôt Git différent'):
            self.submit('full', worktree=str(fake_issue))
        link = self.tmp / 'link'
        link.symlink_to(self.wt)
        with self.assertRaisesRegex(rv.VerifyRefused, 'symbolique'):
            self.submit('full', worktree=str(link))

    def test_linked_worktree_anywhere_is_accepted(self):
        linked = self.tmp / 'ailleurs' / 'source'
        git(self.repo, 'worktree', 'add', '-q', '-b', 'sujet', str(linked), 'dev')
        result = rv.submit(self.state, self.repo, {'worktree': str(linked), 'level': 'full'}, spawn=lambda *a: None)
        self.assertEqual(result['status'], 'admitted')

    def test_sandbox_unavailable_is_explicit_error(self):
        with mock.patch.object(rv, 'sandbox_available', return_value=False):
            verdict = self.verdict('full')
        self.assertEqual((verdict['status'], verdict['reason']), ('error', 'isolation_unavailable'))
        self.assertEqual(verdict['isolation']['kind'], 'none')
        with rv.VerifyStore(self.state) as store:  # error jamais mis en cache
            self.assertIsNone(store.cached(self.project['id'], verdict['tree_hash'], 'full',
                                           store.job(store.db.execute('SELECT request_key FROM verify_jobs')
                                                     .fetchone()[0])['command_sha']))

    def test_tree_hash_counts_untracked_and_matches_commit(self):
        before = rv.tree_hash(self.wt)
        self.assertEqual(before, git(self.wt, 'rev-parse', 'HEAD^{tree}'))
        (self.wt / 'new.py').write_text('x = 1\n')
        objects_before = git(self.wt, 'count-objects', '-v')
        index_before = Path(git(self.wt, 'rev-parse', '--git-path', 'index')).read_bytes()
        dirty = rv.tree_hash(self.wt)
        self.assertNotEqual(dirty, before)
        self.assertEqual(git(self.wt, 'count-objects', '-v'), objects_before)  # rien écrit dans le dépôt
        self.assertEqual(Path(git(self.wt, 'rev-parse', '--git-path', 'index')).read_bytes(), index_before)
        git(self.wt, 'add', '-A')
        git(self.wt, 'commit', '-qm', 'save')
        self.assertEqual(git(self.wt, 'rev-parse', 'HEAD^{tree}'), dirty)

    def test_in_tree_program_never_run_outside_sandbox(self):
        marker = self.tmp / 'ran-outside'
        script = self.wt / 'run.sh'
        script.write_text('#!/bin/sh\ntouch %s\n' % marker)
        script.chmod(0o755)
        self.registry.set_verify(self.project['id'], {'full': ['./run.sh']})
        plan = rv.make_plan(self.registry.get(self.project['id']), self.wt, 'full')
        self.assertEqual(plan['interpreter']['version'], 'in-tree')
        self.assertFalse(marker.exists())

    def test_stale_running_job_becomes_error(self):
        result = rv.submit(self.state, self.repo, {'worktree': str(self.wt), 'level': 'full'},
                           spawn=lambda *a: None)
        with rv.VerifyStore(self.state) as store:
            store.started(result['request_key'], runner_pid=2 ** 22 + 12345)
        waited = rv.wait(self.state, result['request_key'], 5)
        self.assertEqual((waited['verdict']['status'], waited['verdict']['reason']), ('error', 'runner_lost'))


class VerifyQueueTests(FakeProject):
    """File d'attente, temps d'attente et base. Hors de VerifyRefusalTests, rejouée dans le bac à sable."""

    def queue(self, count, source=None):
        keys = []
        for index in range(count):
            (self.wt / 'pkg/mod_a.py').write_text(MOD_A + '# %d\n' % index)
            result = rv.submit(self.state, self.repo, {'worktree': str(self.wt), 'level': 'full'},
                               harness_source=source, spawn=lambda *a: None)
            keys.append(result.get('request_key') or result['status'])
        return keys

    def test_third_job_waits_for_its_turn_then_runs(self):
        first, _, third = self.queue(3)
        done = []
        with mock.patch.object(rv, 'execute', side_effect=lambda *a, **k: done.append(1) or {
                'status': None, 'exit_code': 0, 'output': '', 'duration_s': 0, 'isolation': {}}):
            runner = threading.Thread(target=rv.run_job, args=(self.state, third))
            runner.start()
            time.sleep(1.2)
            with rv.VerifyStore(self.state) as store:
                job = store.job(third)
                self.assertEqual((job['status'], job['runner_pid'], done), ('queued', os.getpid(), []))
                store.finish(first, {'status': 'passed'})
            runner.join(20)
        with rv.VerifyStore(self.state) as store:
            job = store.job(third)
        self.assertEqual(job['status'], 'passed')
        self.assertLess(job['deadline'], time.time() + 60 * 3 + 121)  # l'attente ne compte pas dans la borne

    def run_with_base(self, base_output, failing=None):
        failing = failing or '\n'.join(['=' * 70, 'FAIL: test_x (test_a.A.test_x) (i=1)', '-' * 70, 'AssertionError', '',
                             '-' * 70, 'Ran 1 test in 0.1s', '', 'FAILED (failures=1)'])
        runs = []

        def execute(argv, cwd, tree, timeout, **kw):
            runs.append(tree)
            output = base_output if 'rv-base-' in str(tree) else failing
            return {'status': None, 'exit_code': 1, 'output': output or failing, 'duration_s': 0, 'isolation': {}}
        verdicts = []
        with mock.patch.object(rv, 'execute', side_effect=execute):
            for index in range(2):
                (self.wt / 'pkg/mod_a.py').write_text(MOD_A + '# %d\n' % index)
                verdicts.append(self.verdict('full'))
        return verdicts, sum('rv-base-' in str(tree) for tree in runs)

    def test_base_is_tested_once_and_shared_failures_are_not_imputed(self):
        verdicts, base_runs = self.run_with_base(None)
        self.assertEqual([(v['status'], v['imputation'], v['regressions'], v['preexisting_failures'])
                          for v in verdicts], [('known_failures', 'preexisting', [], 1)] * 2)
        self.assertEqual(verdicts[0]['failures'][0]['test'], 'test_a.A.test_x')  # signalés, pas masqués
        self.assertEqual((verdicts[0]['failed_tests'], base_runs), (['test_a.A.test_x'], 1))

    def test_base_that_crashes_before_any_test_is_unknown(self):
        verdicts, _ = self.run_with_base('Traceback\nPermissionError')
        self.assertEqual([(v['status'], v['imputation']) for v in verdicts], [('failed', 'base_unknown')] * 2)

    @staticmethod
    def output(tests):
        blocks = [line for test in tests for line in
                  ('=' * 70, 'FAIL: %s (%s)' % (test.rsplit('.', 1)[-1], test), '-' * 70, 'AssertionError', '')]
        return '\n'.join(blocks + ['-' * 70, 'Ran 20 tests in 0.1s', '', 'FAILED (failures=%d)' % len(tests)])

    def test_regression_is_shown_before_known_failures(self):
        known = ['test_a.A.test_%02d' % index for index in range(rv.MAX_FAILURES + 2)]
        verdicts, _ = self.run_with_base(self.output(known), self.output(known + ['test_z.Z.test_new']))
        verdict = verdicts[0]
        self.assertEqual((verdict['status'], verdict['imputation'], verdict['regressions'],
                          verdict['preexisting_failures']),
                         ('failed', 'regression', ['test_z.Z.test_new'], len(known)))
        self.assertEqual(verdict['failures'][0]['test'], 'test_z.Z.test_new')

    def test_failure_without_a_test_name_is_never_called_known(self):
        base = self.output(['test_a.A.test_x'])
        for failing in (self.output(['test_a.A.test_x', 'lot-3']),
                        base.replace('failures=1', 'failures=2')):  # échec compté mais absent de la sortie
            with self.subTest(failing=failing[-20:]):
                verdict = self.run_with_base(base, failing)[0][0]
                self.assertEqual((verdict['status'], verdict['imputation'], verdict['regressions']),
                                 ('failed', 'base_unknown', None))
                with rv.VerifyStore(self.state) as store:
                    store.db.execute('DELETE FROM verify_jobs')
                    store.db.commit()

    def test_full_queue_is_busy(self):
        self.assertEqual(self.queue(rv.MAX_ACTIVE + 1)[-1], 'busy')

    def test_turn_wait_counts_overlapping_jobs_once(self):
        self.assertEqual(rv.turn_wait_seconds(self.state / 'absent', 0), 0)
        since = time.time()
        first, second = self.queue(2, source=rv.DSH_TURN)
        self.queue(3)
        with rv.VerifyStore(self.state) as store:
            for key, start, end in ((first, 10, 60), (second, 20, None)):
                store.db.execute('UPDATE verify_jobs SET created_at=?, finished_at=? WHERE request_key=?',
                                 (since + start, end and since + end, key))
            store.db.commit()
        self.assertAlmostEqual(rv.turn_wait_seconds(self.state, since, now=since + 100), 90, delta=.01)
        self.assertEqual(rv.turn_wait_seconds(self.state, since + 50, now=since + 100), 0)  # demandés avant le tour


@unittest.skipUnless(SANDBOX, 'sandbox-exec indisponible')
class OperatorCliTests(FakeProject):
    def test_check_command_submits_and_waits(self):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = rv.main(['check', '--state', str(self.state), '--project-root', str(self.repo),
                            '--worktree', str(self.wt), '--level', 'full', '--wait', '60'])
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(json.loads(out.getvalue())['verdict']['status'], 'passed')


class VerifyUnitTests(unittest.TestCase):
    def test_parse_unittest_and_bounded_failures(self):
        blocks = []
        for i in range(50):
            blocks.append('=' * 70 + '\nFAIL: test_%d (test_m.C.test_%d)\n' % (i, i) + '-' * 70 + '\n'
                          + '\n'.join('ligne %d %s' % (j, 'x' * 80) for j in range(40)))
        output = '\n'.join(blocks) + '\n' + '-' * 70 + '\nRan 60 tests in 0.1s\n\nFAILED (failures=50, skipped=2)\n'
        verdict = rv.classify({'status': None, 'exit_code': 1, 'output': output, 'duration_s': 1})
        self.assertEqual(verdict['counts'], {'tests': 60, 'failures': 50, 'errors': 0, 'skipped': 2})
        self.assertEqual(verdict['status'], 'failed')
        self.assertLessEqual(len(verdict['failures']), rv.MAX_FAILURES)
        self.assertLessEqual(sum(len(f['excerpt']) for f in verdict['failures']), rv.FAILURES_BUDGET)
        self.assertEqual(len(verdict['failed_tests']), 50)
        result = {'status': 'finished', 'request_key': 'verify-x', 'backend': 'verify', 'completed': True,
                  'verdict': dict(verdict, failed_tests=verdict['failed_tests'][:20])}
        content = expert_mcp.bounded_content(result, 'x' * 200)
        self.assertLessEqual(len(json.dumps(content)), expert_mcp.TRANSPORT_LIMIT)

    def test_redaction(self):
        text = rv.redact('token=ghp_abcdefghijklmnopqrstuvwxyz /Users/someone/x', home='/Users/someone')
        self.assertNotIn('ghp_', text)
        self.assertIn('~/x', text)

    def test_targeted_heuristic(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        (tmp / 't').mkdir()
        (tmp / 't/test_alpha.py').write_text('import alpha\n')
        (tmp / 't/test_other.py').write_text('from beta import x\nREAD = "NOTES.md"\n')
        (tmp / 't/helpers.py').write_text('')
        cfg = {'tests_dir': 't'}
        self.assertEqual(rv.select_targeted(tmp, cfg, ['alpha.py']), (['test_alpha'], None))
        self.assertEqual(rv.select_targeted(tmp, cfg, ['src/beta.py', 'NOTES.md'])[0], ['test_other'])
        self.assertIsNone(rv.select_targeted(tmp, cfg, ['gamma.py'])[0])
        self.assertIsNone(rv.select_targeted(tmp, cfg, ['t/helpers.py'])[0])
        self.assertIsNone(rv.select_targeted(tmp, cfg, ['build.sh'])[0])
        self.assertIsNone(rv.select_targeted(tmp, cfg, [])[0])

    def test_registry_migration_adds_verify_column(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        db = sqlite3.connect(tmp / 'projects.sqlite')
        db.execute('CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL,'
                   ' root_path TEXT NOT NULL, source_repository TEXT NOT NULL, source_common_dir TEXT NOT NULL,'
                   ' created_at TEXT)')
        db.execute("INSERT INTO projects VALUES('p','P','p','/r','/r','/r/.git','now')")
        db.commit()
        db.close()
        with ProjectRegistry(tmp) as registry:
            self.assertIsNone(registry.get('p')['verify'])

    def test_notifications_and_retention(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        with rv.VerifyStore(tmp) as store:
            job = {'request_key': 'verify-1', 'project_id': 'p', 'worktree': str(tmp), 'tree_hash': 't',
                   'command_sha': 'c', 'harness': 'h', 'harness_source': None}
            failed = {'status': 'failed', 'level': 'targeted', 'failed_tests': ['a.b']}
            self.assertEqual(store.observe(job, failed, cached=False), [])
            self.assertEqual(store.observe(job, failed, cached=False), [])
            self.assertEqual(store.observe(job, failed, cached=False), ['repeated_failures_no_progress'])
            self.assertEqual(store.observe(job, dict(failed, level='full'), cached=False)[0], 'full_failed')
            self.assertEqual(store.observe(job, {'status': 'timeout', 'level': 'full'}, cached=False), [])
            self.assertEqual(store.observe(job, {'status': 'error', 'level': 'full'}, cached=False),
                             ['repeated_infrastructure_failure'])
            for i in range(7):
                store.save_log('verify-%d' % i, tmp, 'token=ghp_abcdefghijklmnopqrstuvwxyz')
            store.prune()
            self.assertEqual(len(list(store.logs_dir.glob('*.log'))), rv.LOGS_PER_WORKTREE)
            self.assertNotIn('ghp_', next(store.logs_dir.glob('*.log')).read_text())
            store.db.execute('UPDATE verify_observations SET at=0')
            store.prune()
            self.assertEqual(store.db.execute('SELECT count(*) FROM verify_observations').fetchone()[0], 0)

    def test_tmp_root_uses_tmpdir_under_reprise_verify(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('REPRISE_VERIFY', None)
            expected_default = '/private/tmp' if os.path.isdir('/private/tmp') else tempfile.gettempdir()
            self.assertEqual(rv._tmp_root(), expected_default)
        tmp = Path(tempfile.mkdtemp(prefix='rvt-env-')).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.dict(os.environ, {'REPRISE_VERIFY': '1', 'TMPDIR': str(tmp)}):
            self.assertEqual(rv._tmp_root(), str(tmp))
        with mock.patch.dict(os.environ, {'REPRISE_VERIFY': '1', 'TMPDIR': str(tmp / 'absent')}):
            expected_fallback = '/private/tmp' if os.path.isdir('/private/tmp') else tempfile.gettempdir()
            self.assertEqual(rv._tmp_root(), expected_fallback)


class RequireVerifyTests(finish_tests.FinishBase):
    """require_verify : save (désactivé par défaut), finish done (full exigé par défaut)."""

    def record(self, status, level='full'):
        tree = rv.tree_hash(self.wt)
        plan = {'level': level, 'requested_level': level, 'command_sha': 'c', 'tree_hash': tree, 'timeout': 1,
                'command': 'x', 'cwd': '.', 'interpreter': {}}
        with rv.VerifyStore(self.state) as store:
            key = rv.KEY_PREFIX + os.urandom(4).hex()
            store.create(key, 'p', self.wt, plan, None, None)
            store.finish(key, {'status': status, 'level': level})

    def test_save_requires_passed_verdict_when_asked(self):
        self.write('src/f.py', 'print(1)\n')
        with self.assertRaises(save_mod.VerifyRequired):
            self.save('travail', require_verify=True, verify_state=self.state, idempotency_key='k1')
        self.record('failed', 'targeted')
        with self.assertRaises(save_mod.VerifyRequired):
            self.save('travail', require_verify=True, verify_state=self.state, idempotency_key='k1')
        self.record('passed', 'targeted')
        result = self.save('travail', require_verify=True, verify_state=self.state, idempotency_key='k1')
        self.assertEqual(result['status'], 'saved')  # la clé refusée n'était pas consommée
        self.write('src/g.py', 'print(2)\n')
        self.assertEqual(self.save('autre')['status'], 'saved')  # défaut : pas d'exigence

    def declare(self, full):
        with ProjectRegistry(self.state) as registry:
            project = registry.create('P', self.ws, self.ws)
            registry.set_verify(project['id'], {'full': full})

    def test_finish_passes_when_no_command_declared(self):
        self.saved()
        with mock.patch.object(finish_mod, 'REQUIRE_VERIFY_DEFAULT', True):
            result = self.finish(verify_state=self.state)
        self.assertEqual((result['review_requested'], result['verify']), (True, 'not_configured'))

    @unittest.skipUnless(SANDBOX, 'sandbox-exec indisponible')
    def test_finish_launches_full_verification_then_passes(self):
        self.saved()
        self.declare(['/usr/bin/true'])
        with mock.patch.object(finish_mod, 'REQUIRE_VERIFY_DEFAULT', True), \
                mock.patch.object(rv, 'spawn_runner', lambda state, key: None):
            with self.assertRaises(finish_mod.VerifyPending) as first:
                self.finish(verify_state=self.state)
            key = first.exception.request_key
            self.assertIn(key, str(first.exception))
            with self.assertRaises(finish_mod.VerifyPending) as again:  # job en cours : même clé
                self.finish(verify_state=self.state)
            self.assertEqual(again.exception.request_key, key)
            self.assertEqual(self.state_of(), 'taken')
            rv.run_job(self.state, key)
            self.assertEqual(rv.wait(self.state, key, 5)['verdict']['status'], 'passed')
            result = self.finish(verify_state=self.state)
        self.assertEqual((result['review_requested'], result['verify']), (True, 'passed'))

    def test_finish_passes_with_failures_already_on_the_base(self):
        self.saved()
        self.declare(['/usr/bin/true'])
        verdict = {'imputation': 'preexisting', 'failed_tests': ['test_a.A.test_x']}
        with mock.patch.object(rv, 'submit', return_value={'status': 'finished', 'verdict': verdict}):
            for status in ('known_failures', 'failed'):  # failed : verdict en cache plus ancien
                verdict['status'] = status
                self.assertEqual(finish_mod.verify_gate(self.wt, self.state), 'preexisting_failures')
            verdict['imputation'] = 'regression'
            with self.assertRaises(finish_mod.VerifyFailed):
                finish_mod.verify_gate(self.wt, self.state)

    @unittest.skipUnless(SANDBOX, 'sandbox-exec indisponible')
    def test_finish_refuses_failed_verdict_without_relaunch(self):
        self.saved()
        self.declare(['/usr/bin/false'])
        with mock.patch.object(finish_mod, 'REQUIRE_VERIFY_DEFAULT', True), \
                mock.patch.object(rv, 'spawn_runner', lambda state, key: rv.run_job(state, key)):
            with self.assertRaises(finish_mod.VerifyFailed):  # lancé puis exécuté en ligne : failed en cache
                try:
                    self.finish(verify_state=self.state)
                except finish_mod.VerifyPending as pending:
                    rv.wait(self.state, pending.request_key, 5)
                    self.finish(verify_state=self.state)
            with mock.patch.object(rv, 'execute', side_effect=AssertionError('relancé')):
                with self.assertRaisesRegex(finish_mod.VerifyFailed, 'verify_failed'):
                    self.finish(verify_state=self.state)


class VerifyHardeningBloc3Tests(FakeProject):
    """Non-régression des durcissements bloc 3 sur reprise_verify (#327)."""

    def test_verifystore_precreates_0600_without_umask_and_closes_on_init_failure(self):
        tmp_state = self.tmp / 'store-init'
        with mock.patch.object(rv.os, 'umask', side_effect=AssertionError('umask interdit')):
            store = rv.VerifyStore(tmp_state)
            try:
                self.assertEqual(os.stat(tmp_state / 'verify.sqlite').st_mode & 0o777, 0o600)
            finally:
                store.close()

        closed = []
        real_connect = rv.sqlite3.connect

        class FailingConn:
            def __init__(self, real):
                self._real = real

            def __setattr__(self, name, value):
                if name == '_real':
                    super().__setattr__(name, value)
                else:
                    setattr(self._real, name, value)

            def __getattr__(self, name):
                return getattr(self._real, name)

            def executescript(self, sql):
                raise RuntimeError('schema boom')

            def close(self):
                closed.append(True)
                self._real.close()

        with mock.patch.object(rv.sqlite3, 'connect', side_effect=lambda *a, **kw: FailingConn(real_connect(*a, **kw))):
            with self.assertRaisesRegex(RuntimeError, 'schema boom'):
                rv.VerifyStore(self.tmp / 'store-fail')
        self.assertEqual(closed, [True])

    def test_finish_returns_rowcount_bool_and_reap_stale_skips_observe_when_already_finished(self):
        result = rv.submit(self.state, self.repo, {'worktree': str(self.wt), 'level': 'full'}, spawn=lambda *a: None)
        key = result['request_key']
        with rv.VerifyStore(self.state) as store:
            store.started(key, runner_pid=2 ** 22 + 12345)
            job = store.job(key)
            self.assertTrue(store.finish(key, {'status': 'passed', 'level': 'full'}))
            self.assertFalse(store.finish(key, {'status': 'error', 'level': 'full'}))
            with mock.patch.object(store, 'observe', side_effect=AssertionError('observe ne doit pas tourner')):
                reaped = rv.reap_stale(store, job)
            self.assertEqual(reaped['status'], 'passed')

    def test_merge_base_and_base_failures_harden_git_flags_and_catch_oserror(self):
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd)
            raise OSError('git missing')

        with mock.patch.object(rv.subprocess, 'run', side_effect=fake_run):
            self.assertIsNone(rv.merge_base(self.wt, 'dev'))
        self.assertIn('-c', calls[0])
        self.assertIn('core.fsmonitor=false', calls[0])
        self.assertIn('core.hooksPath=/dev/null', calls[0])

        mb = rv.merge_base(self.wt, 'dev')
        self.assertIsNotNone(mb)
        base_tree = git(self.wt, 'rev-parse', mb + '^{tree}')
        plan = rv.make_plan(self.registry.get(self.project['id']), self.wt, 'full')
        plan['merge_base'] = mb
        with rv.VerifyStore(self.state) as store:
            job = {'project_id': self.project['id']}
            archive_calls = []

            def fake_archive(cmd, **kw):
                archive_calls.append(cmd)
                if 'archive' in cmd:
                    raise subprocess.TimeoutExpired(cmd, 1)
                return subprocess.CompletedProcess(cmd, 0, stdout=base_tree + '\n', stderr='')

            with mock.patch.object(rv.subprocess, 'run', side_effect=fake_archive):
                self.assertIsNone(rv._base_failures(store, job, plan, self.wt, lambda *a, **k: {}, str(self.tmp)))
        archive_cmd = [c for c in archive_calls if 'archive' in c][0]
        self.assertIn('core.fsmonitor=false', archive_cmd)
        self.assertIn('core.hooksPath=/dev/null', archive_cmd)

    @unittest.skipUnless(SANDBOX, 'sandbox-exec indisponible')
    def test_sandbox_profile_bounds_unix_sockets_file_writes_and_escapes_regex(self):
        outside_sock = Path(tempfile.mkdtemp(prefix='rv-out-', dir=rv._tmp_root())).resolve() / 'ext.sock'
        self.addCleanup(lambda: shutil.rmtree(outside_sock.parent, ignore_errors=True))
        probe = f'''import os, socket, json
from pathlib import Path
tmpdir = Path(os.environ["TMPDIR"]).resolve()
parent_tmp = tmpdir.parent
res = {{}}
try:
    (parent_tmp / "escape.txt").write_text("bad")
    res["parent_write"] = "allowed"
except OSError as e:
    res["parent_write"] = f"denied:{{e.errno}}"
try:
    (Path.cwd().parent / "snap_escape.txt").write_text("bad")
    res["snapshot_root_write"] = "allowed"
except OSError as e:
    res["snapshot_root_write"] = f"denied:{{e.errno}}"
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
try:
    s.bind(str(tmpdir / "ok.sock"))
    res["tmpdir_sock"] = "ok"
finally:
    s.close()
s2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
try:
    s2.bind({str(outside_sock)!r})
    res["outside_sock"] = "allowed"
except OSError as e:
    res["outside_sock"] = f"denied:{{e.errno}}"
finally:
    s2.close()
with open("sb_probe.json", "w") as f:
    json.dump(res, f)
'''
        (self.wt / 'sb_probe.py').write_text(probe)
        self.registry.set_verify(self.project['id'], {'full': ['{python}', '-I', 'sb_probe.py']})
        kept = self.keep_snapshots()
        verdict = self.verdict('full')
        self.assertEqual(verdict['status'], 'passed', verdict)
        data = json.loads(self.snapshot_file(kept, 'sb_probe.json').read_text())
        self.assertTrue(data['parent_write'].startswith('denied:'), data)
        self.assertTrue(data['snapshot_root_write'].startswith('denied:'), data)  # hors de l'arbre figé (#431)
        self.assertEqual(data['tmpdir_sock'], 'ok', data)
        self.assertTrue(data['outside_sock'].startswith('denied:'), data)

        # Vérifie aussi l'échappement regex SBPL pour \ et " et la résolution de deny_paths/allow_read
        fake_home = '/Users/weird"dir\\name'
        with mock.patch.object(rv.os.path, 'expanduser', return_value=fake_home), \
                mock.patch.object(rv.pwd, 'getpwuid', return_value=mock.Mock(pw_dir=fake_home)):
            profile = rv.sandbox_profile(self.wt, self.tmp, deny_paths=[self.tmp / 'd'], allow_read=[self.tmp / 'a'])
        self.assertNotIn('path-regex #"^/"', profile)
        proc = subprocess.run([rv.SANDBOX_EXEC, '-p', profile, '/usr/bin/true'], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    @unittest.skipUnless(SANDBOX, 'sandbox-exec indisponible')
    def test_verify_refusal_tests_pass_inside_verify_sandbox(self):
        result = rv.execute(
            [os.path.realpath(sys.executable), '-B', '-m', 'unittest', 'test_reprise_verify.VerifyRefusalTests', '-q'],
            cwd=Path(__file__).resolve().parent,
            worktree=self.wt,
            timeout=60,
        )
        self.assertEqual(result['exit_code'], 0, result)
        self.assertIn('OK', result['output'])


class SnapshotTests(FakeProject):
    """Instantané de l'état testé (#431, SPEC-CI-PROJETS §3) : sans sandbox pour la part Git."""

    def admin_index(self):
        return Path(git(self.wt, 'rev-parse', '--git-path', 'index')).read_bytes()

    def snapshots_of_state(self):
        mine = str(Path(self.state).resolve())
        found = []
        for root in Path(rv._tmp_root()).glob(rv.SNAPSHOT_PREFIX + '*'):
            try:
                if json.loads((root / rv.SNAPSHOT_MARKER).read_text()).get('state') == mine:
                    found.append(root)
            except (OSError, ValueError):
                pass
        return found

    def take(self, config=None):
        snap = rv.take_snapshot(self.state, self.wt, rv.validate_config(config or self.config))
        self.addCleanup(rv._remove_snapshot, snap['root'])
        return snap

    def test_snapshot_tree_equals_source_and_leaves_index_and_objects_untouched(self):
        (self.wt / 'pkg/mod_a.py').write_text('def add(a, b):\n    return a - b\n')
        (self.wt / 'new.py').write_text('x = 1\n')
        index_before = self.admin_index()
        objects_before = git(self.wt, 'count-objects', '-v')
        snap = self.take()
        self.assertEqual(snap['tree'], rv.tree_hash(self.wt))
        self.assertEqual(snap['head'], git(self.wt, 'rev-parse', 'HEAD'))
        self.assertTrue((Path(snap['root']) / 'tree' / 'new.py').is_file())
        if snap['mode'] == 'git_archive':
            self.assertTrue(snap['fallback_reason'])
        else:
            self.assertEqual(snap['mode'], 'apfs_clone')
        mb = rv.merge_base(snap['source'], 'dev', head=snap['head'])
        self.assertEqual(rv.changed_files(snap['source'], mb, tree=snap['tree'], extra=snap['env']),
                         ['new.py', 'pkg/mod_a.py'])
        self.assertEqual(self.admin_index(), index_before)
        self.assertEqual(git(self.wt, 'count-objects', '-v'), objects_before)

    def test_snapshot_of_main_checkout_matches_source(self):
        (self.repo / 'README.md').write_text('# changed\n')
        index_before = rv._git_path(self.repo, 'index').read_bytes()
        snap = rv.take_snapshot(self.state, self.repo, rv.validate_config(self.config))
        self.addCleanup(rv._remove_snapshot, snap['root'])
        self.assertEqual(snap['tree'], rv.tree_hash(self.repo))
        self.assertEqual(rv._git_path(self.repo, 'index').read_bytes(), index_before)

    def test_snapshot_is_frozen_against_later_source_edits(self):
        snap = self.take()
        (self.wt / 'pkg/mod_a.py').write_text('changed = True\n')
        self.assertEqual((Path(snap['root']) / 'tree/pkg/mod_a.py').read_text(), MOD_A)

    def test_archive_fallback_is_named_and_reproduces_the_tree(self):
        (self.wt / 'new.py').write_text('x = 1\n')
        with mock.patch.object(rv, '_clonefile', side_effect=OSError(errno.EXDEV, 'cross-device')):
            snap = self.take()
        self.assertEqual(snap['mode'], 'git_archive')
        self.assertIn('clonefile', snap['fallback_reason'])
        self.assertEqual(snap['tree'], rv.tree_hash(self.wt))
        self.assertEqual((Path(snap['root']) / 'tree/new.py').read_text(), 'x = 1\n')
        self.assertFalse((Path(snap['root']) / 'tree/.git').exists())

    def test_unexpected_clone_error_is_refused_not_degraded(self):
        with mock.patch.object(rv, '_clonefile', side_effect=OSError(errno.ENOSPC, 'full')):
            with self.assertRaises(rv.VerifyRefused):
                self.take()
        self.assertEqual(self.snapshots_of_state(), [])

    def test_exclude_removes_ignored_caches_and_refuses_tracked_paths(self):
        cache = self.wt / 'pkg/__pycache__'
        cache.mkdir()
        (cache / 'mod_a.cpython.pyc').write_bytes(b'x')
        (self.wt / '.gitignore').write_text('/issues/\n*.pid\nSLOW\nFLAKY\nprobe.json\n__pycache__/\n')
        config = dict(self.config, snapshot={'exclude': ['**/__pycache__']})
        try:
            snap = self.take(config)
        except rv.VerifyRefused:
            raise
        if snap['mode'] == 'apfs_clone':
            self.assertFalse((Path(snap['root']) / 'tree/pkg/__pycache__').exists())
            self.assertTrue(cache.is_dir())  # la source n'est jamais touchée
            self.assertEqual(snap['tree'], rv.tree_hash(self.wt))
            with self.assertRaises(rv.VerifyRefused):
                self.take(dict(self.config, snapshot={'exclude': ['pkg']}))

    def test_exclude_never_follows_symlinks_out_of_the_clone(self):
        outside = Path(tempfile.mkdtemp(prefix='rv-out-', dir=rv._tmp_root())).resolve()
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / '__pycache__').mkdir()
        (outside / '__pycache__' / 'x.pyc').write_bytes(b'x')
        os.symlink(outside, self.wt / 'linked')
        (self.wt / '.gitignore').write_text('/issues/\n*.pid\nSLOW\nFLAKY\nprobe.json\n__pycache__/\nlinked\n')
        snap = self.take(dict(self.config, snapshot={'exclude': ['**/__pycache__']}))
        self.assertTrue((outside / '__pycache__' / 'x.pyc').is_file())
        self.assertTrue(snap['tree'])

    def test_exclude_refuses_ignored_directory_with_tracked_files(self):
        (self.wt / 'build').mkdir()
        (self.wt / 'build' / 'keep.txt').write_text('k')
        (self.wt / '.gitignore').write_text('/issues/\n*.pid\nSLOW\nFLAKY\nprobe.json\nbuild/\n')
        git(self.wt, 'add', '-f', 'build/keep.txt', '.gitignore')
        git(self.wt, 'commit', '-qm', 'keep')
        with mock.patch.object(rv, '_clonefile', wraps=rv._clonefile) as clone:
            try:
                self.take(dict(self.config, snapshot={'exclude': ['build']}))
            except rv.VerifyRefused as exc:
                self.assertIn('suivis', str(exc))
            else:
                self.assertFalse(clone.called and sys.platform == 'darwin', 'exclusion de fichiers suivis acceptée')
        self.assertTrue((self.wt / 'build' / 'keep.txt').is_file())

    def test_config_validates_snapshot_fields(self):
        for bad in ({'exclude': '/abs'}, {'exclude': ['../x']}, {'deps': [1]}, {'other': []}):
            with self.assertRaises(rv.VerifyRefused):
                rv.validate_config(dict(self.config, snapshot=bad))
        ok = rv.validate_config(dict(self.config, snapshot={'deps': ['.venv']}))
        self.assertEqual(ok['snapshot'], {'exclude': [], 'deps': ['.venv']})

    def test_sweep_only_removes_this_stores_orphans(self):
        snap = self.take()
        other = Path(tempfile.mkdtemp(prefix=rv.SNAPSHOT_PREFIX, dir=rv._tmp_root()))
        self.addCleanup(shutil.rmtree, other, True)
        (other / rv.SNAPSHOT_MARKER).write_text(json.dumps({'state': '/elsewhere', 'pid': 1, 'at': 0}))
        rv.sweep_snapshots(self.state, set())  # pid vivant et récent : conservé
        self.assertTrue(Path(snap['root']).is_dir())
        rv.sweep_snapshots(self.state, {snap['root']}, now=time.time() + 2 * rv.SNAPSHOT_ORPHAN_S)
        self.assertTrue(Path(snap['root']).is_dir())  # référencé par un job actif
        rv.sweep_snapshots(self.state, set(), now=time.time() + 2 * rv.SNAPSHOT_ORPHAN_S)
        self.assertFalse(Path(snap['root']).exists())
        self.assertTrue(other.is_dir())


    def test_sweep_orphans_removes_only_marked_folders_of_dead_processes(self):
        dead = subprocess.Popen(['true'])
        dead.wait()
        old = time.time() - rv.SNAPSHOT_LOST_S - 60
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(rv, '_tmp_root', return_value=tmp):
            cases = {'rv-dead': (dead.pid, time.time()), 'rv-base-dead': (dead.pid, time.time()),
                     'rvsnap-dead-old': (dead.pid, old), 'rvsnap-dead-recent': (dead.pid, time.time()),
                     'rv-alive': (os.getpid(), old), 'rv-unmarked': None, 'other-dead': (dead.pid, old)}
            for name, owner in cases.items():
                (Path(tmp) / name / 'tree').mkdir(parents=True)
                if owner:
                    (Path(tmp) / name / rv.SNAPSHOT_MARKER).write_text(json.dumps({'pid': owner[0], 'at': owner[1]}))
            rv.sweep_orphans()
            # Instantané récent : son runner détaché peut survivre au processus qui l'a pris.
            self.assertEqual(sorted(os.listdir(tmp)), ['other-dead', 'rv-alive', 'rv-unmarked', 'rvsnap-dead-recent'])


@unittest.skipUnless(SANDBOX, 'sandbox-exec indisponible')
class SnapshotRunTests(FakeProject):
    def test_job_runs_in_snapshot_names_mode_and_removes_it(self):
        index_before = Path(git(self.wt, 'rev-parse', '--git-path', 'index')).read_bytes()
        verdict = self.verdict('full')
        self.assertEqual(verdict['status'], 'passed', verdict)
        self.assertEqual(verdict['snapshot']['mode'], 'apfs_clone')
        self.assertEqual(verdict['tree_hash'], git(self.wt, 'rev-parse', 'HEAD^{tree}'))
        self.assertEqual(Path(git(self.wt, 'rev-parse', '--git-path', 'index')).read_bytes(), index_before)
        self.assertEqual(SnapshotTests.snapshots_of_state(self), [])
        with rv.VerifyStore(self.state) as store:
            self.assertEqual(store.db.execute('SELECT worktree FROM verify_jobs').fetchone()[0], str(self.wt))

    def test_cache_hit_takes_no_snapshot(self):
        self.verdict('full')
        with mock.patch.object(rv, 'take_snapshot', side_effect=AssertionError('instantané pris')):
            self.assertTrue(self.verdict('full')['cached'])

    def test_archive_fallback_without_declared_deps_runs_and_with_missing_deps_errors(self):
        with mock.patch.object(rv, '_clonefile', side_effect=OSError(errno.ENOTSUP, 'no')):
            verdict = self.verdict('full')
        self.assertEqual(verdict['status'], 'passed', verdict)
        self.assertEqual(verdict['snapshot']['mode'], 'git_archive')
        self.assertIn('fallback_reason', verdict['snapshot'])
        self.registry.set_verify(self.project['id'], dict(self.config, snapshot={'deps': ['.venv']}))
        (self.wt / 'touch.py').write_text('')
        with mock.patch.object(rv, '_clonefile', side_effect=OSError(errno.ENOTSUP, 'no')):
            verdict = self.verdict('full')
        self.assertEqual(verdict['status'], 'error')
        self.assertEqual(verdict['reason'], 'snapshot_without_deps: .venv')
        self.assertEqual(SnapshotTests.snapshots_of_state(self), [])

    def test_safe_tar_members_refuses_absolute_and_escaping_symlinks(self):
        import io
        import tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode='w') as tar:
            esc = tarfile.TarInfo('sub/escape')
            esc.type = tarfile.SYMTYPE
            esc.linkname = '../../outside'
            tar.addfile(esc)
        buf.seek(0)
        with tempfile.TemporaryDirectory() as target, tarfile.open(fileobj=buf, mode='r') as tar:
            with self.assertRaises(rv.VerifyRefused):
                rv._safe_tar_members(tar, Path(target), allow_symlinks=True)
        buf2 = io.BytesIO()
        with tarfile.open(fileobj=buf2, mode='w') as tar:
            ab = tarfile.TarInfo('abs')
            ab.type = tarfile.SYMTYPE
            ab.linkname = '/etc/passwd'
            tar.addfile(ab)
        buf2.seek(0)
        with tempfile.TemporaryDirectory() as target, tarfile.open(fileobj=buf2, mode='r') as tar:
            with self.assertRaises(rv.VerifyRefused):
                rv._safe_tar_members(tar, Path(target), allow_symlinks=True)
        # Chaine de liens symboliques : d/s -> .. puis e -> d/s/.. sort de target.
        with tempfile.TemporaryDirectory() as target:
            d = Path(target) / 'd'
            d.mkdir()
            (d / 's').symlink_to('..')
            (Path(target) / 'e').symlink_to('d/s/..')
            with self.assertRaises(rv.VerifyRefused):
                rv._verify_extracted_symlinks(target)
        # Membre traversant un lien symbolique (casse differente, protection sans data_filter).
        buf3 = io.BytesIO()
        with tarfile.open(fileobj=buf3, mode='w') as tar:
            ln = tarfile.TarInfo('A')
            ln.type = tarfile.SYMTYPE
            ln.linkname = 'B/s/..'
            tar.addfile(ln)
            f = tarfile.TarInfo('a/x')
            f.size = 2
            tar.addfile(f, io.BytesIO(b'hi'))
        buf3.seek(0)
        with tempfile.TemporaryDirectory() as target, tarfile.open(fileobj=buf3, mode='r') as tar:
            with self.assertRaises(rv.VerifyRefused):
                rv._safe_tar_members(tar, Path(target), allow_symlinks=True)
        # Lien valide sous un chemin cible passant par un alias symbolique (ex. /var -> /private/var).
        with tempfile.TemporaryDirectory() as base:
            real_dir = Path(base) / 'real'
            real_dir.mkdir()
            (real_dir / 'file.txt').write_text('ok', encoding='utf-8')
            (real_dir / 'link').symlink_to('file.txt')
            alias = Path(base) / 'alias'
            alias.symlink_to(real_dir)
            rv._verify_extracted_symlinks(alias)
        # Collisions de liens symboliques apres normalisation.
        buf4 = io.BytesIO()
        with tarfile.open(fileobj=buf4, mode='w') as tar:
            for nm in ('Dup', 'dup'):
                m = tarfile.TarInfo(nm)
                m.type = tarfile.SYMTYPE
                m.linkname = 'ok'
                tar.addfile(m)
        buf4.seek(0)
        with tempfile.TemporaryDirectory() as target, tarfile.open(fileobj=buf4, mode='r') as tar:
            with self.assertRaises(rv.VerifyRefused):
                rv._safe_tar_members(tar, Path(target), allow_symlinks=True)


if __name__ == '__main__':
    unittest.main()
