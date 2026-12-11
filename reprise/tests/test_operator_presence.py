import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import operator_presence as op  # noqa: E402
import project_commands  # noqa: E402
import reprise_gh  # noqa: E402

SHA = 'a' * 64


def runner(stdout, code=0):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, json.loads(kwargs['input'])))
        return subprocess.CompletedProcess(argv, code, json.dumps(stdout), '')
    run.calls = calls
    return run


class ConfirmTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(delete=False)
        self.binary = self.tmp.name

    def tearDown(self):
        Path(self.binary).unlink(missing_ok=True)

    def test_confirmed_for_same_sha(self):
        run = runner({'confirmed': True, 'sha256': SHA})
        self.assertTrue(op.confirm(SHA, 'Déplacer #3', run=run, binary=self.binary))
        self.assertEqual(run.calls[0][1], {'reason': 'Déplacer #3', 'sha256': SHA})

    def test_other_sha_is_refused(self):
        with self.assertRaises(op.PresenceRefused) as ctx:
            op.confirm(SHA, 'x', run=runner({'confirmed': True, 'sha256': 'b' * 64}), binary=self.binary)
        self.assertEqual(ctx.exception.code, 'refused')

    def test_cancel_and_unavailable_are_named(self):
        for code, status in (('cancelled', 1), ('unavailable', 3)):
            with self.assertRaises(op.PresenceRefused) as ctx:
                op.confirm(SHA, 'x', run=runner({'confirmed': False, 'code': code}, status), binary=self.binary)
            self.assertEqual(ctx.exception.code, code)

    def test_missing_helper_and_bad_sha(self):
        with self.assertRaises(op.PresenceRefused) as ctx:
            op.confirm(SHA, 'x', run=runner({}), binary='/nonexistent/Presence')
        self.assertEqual(ctx.exception.code, 'helper_absent')
        with self.assertRaises(op.PresenceRefused) as ctx:
            op.confirm('nope', 'x', run=runner({}), binary=self.binary)
        self.assertEqual(ctx.exception.code, 'invalid_request')

    def test_helper_failure_is_refusal(self):
        def broken(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, 120)
        with self.assertRaises(op.PresenceRefused):
            op.confirm(SHA, 'x', run=broken, binary=self.binary)


class AuthTests(unittest.TestCase):
    def test_write_auth(self):
        never = mock.Mock(side_effect=AssertionError('no prompt at a terminal'))
        self.assertEqual(op.write_auth(SHA, 'x', True, lambda: True, never), 'tty')
        self.assertEqual(op.write_auth(SHA, 'x', False, lambda: False, never), 'no_tty')
        self.assertEqual(op.write_auth(SHA, 'x', True, lambda: False, lambda s, r: True), 'presence')

    def test_policy_accepts_presence_only_for_operator(self):
        policy = {'enabled': True, 'default': 'allow', 'rules': []}
        self.assertEqual(reprise_gh.decide(policy, 'operator', 'issue.label', None, 'presence')[0], 'allow')
        self.assertEqual(reprise_gh.decide(policy, 'operator', 'issue.label', None, 'no_tty')[1], 'operator_requires_tty')
        self.assertEqual(reprise_gh.decide(policy, 'operator', 'issue.label', None, 'forged')[1], 'operator_requires_tty')
        self.assertEqual(reprise_gh.decide(policy, 'codex', 'issue.label', None, 'presence')[1], 'auth_presence')


class KanbanMoveTests(unittest.TestCase):
    def setUp(self):
        self.registry = mock.Mock()
        self.registry.get.return_value = {'source_repository': '/repo'}
        self.issue = {'number': 7, 'labels': [{'name': 'etape:veille'}]}
        self.writes = []
        steps = {'workflow': {'cycle_template': {'steps': [{'id': 'veille'}, {'id': 'revue'}]}}}
        self.patches = [
            mock.patch('project_registry._git_origin', return_value='https://github.com/o/r.git'),
            mock.patch.object(project_commands.project_workflow, 'show', return_value=steps),
            mock.patch.object(reprise_gh, '_isatty', return_value=False),
            mock.patch.object(reprise_gh, 'get_issue', side_effect=lambda actor, repo, n, auth: self.issue),
            mock.patch.object(reprise_gh, 'add_labels', side_effect=lambda a, r, n, labels, auth: self.writes.append(('add', auth))),
            mock.patch.object(reprise_gh, 'remove_label', side_effect=lambda a, r, n, name, auth: self.writes.append(('remove', auth))),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()

    def sha(self):
        return project_commands.kanban_move(self.registry, 'p', 7, 'etape', 'revue')['sha256']

    def test_presence_confirmed_writes_with_presence_auth(self):
        sha, seen = self.sha(), []
        done = project_commands.kanban_move(self.registry, 'p', 7, 'etape', 'revue', sha, presence=True,
                                            confirmer=lambda s, reason: seen.append((s, reason)) or True)
        self.assertTrue(done['applied'])
        self.assertEqual(seen[0][0], sha)
        self.assertIn('#7', seen[0][1])
        self.assertEqual(self.writes, [('add', 'presence'), ('remove', 'presence')])

    def test_stale_sha_never_prompts(self):
        prompt = mock.Mock()
        with self.assertRaises(ValueError):
            project_commands.kanban_move(self.registry, 'p', 7, 'etape', 'revue', 'b' * 64, presence=True, confirmer=prompt)
        prompt.assert_not_called()
        self.assertEqual(self.writes, [])

    def test_refused_presence_writes_nothing(self):
        def refuse(s, reason):
            raise op.PresenceRefused('cancelled', 'annulé')
        with self.assertRaises(op.PresenceRefused):
            project_commands.kanban_move(self.registry, 'p', 7, 'etape', 'revue', self.sha(), presence=True, confirmer=refuse)
        self.assertEqual(self.writes, [])

    def test_without_presence_flag_policy_still_requires_terminal(self):
        project_commands.kanban_move(self.registry, 'p', 7, 'etape', 'revue', self.sha())
        self.assertEqual(self.writes[0][1], 'no_tty')  # reprise_gh refusera : operator_requires_tty


if __name__ == '__main__':
    unittest.main()
