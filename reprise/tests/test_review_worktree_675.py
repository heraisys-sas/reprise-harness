"""#675 : diff et fichiers d'un worktree d'issue joints à toute revue.

Dépôts réels, faux CLI : aucune inférence, aucun réseau."""
from pathlib import Path
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import backend_registry
import chatgpt_quick
import dsh_jobs
import expert_mcp
import reprise_verify
import review_worktree
from metaai_taskstore import TaskStore
from test_delegate_uniform_646 import FAKE_CLAUDE

SECRET = 'ghp_' + 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8'


def git(cwd, *args):
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *args], cwd=cwd,
                   check=True, capture_output=True)


class ReviewWorktree(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()
        self.root, self.state, self.bin = (self.tmp / name for name in ('projet', 'state', 'bin'))
        for folder in (self.root, self.state, self.bin):
            folder.mkdir(mode=0o700)
        git(self.root, 'init', '-b', 'dev')
        (self.root / 'a.py').write_text('ancienne = 1\n')
        (self.root / '.gitignore').write_text('issues/\n')
        git(self.root, 'add', '.')
        git(self.root, 'commit', '-m', 'base')
        self.tree = self.root / 'issues' / '7'
        git(self.root, 'worktree', 'add', '-b', 'fix/7', str(self.tree))
        (self.tree / 'a.py').write_text('commitee = 2\n')
        git(self.tree, 'commit', '-am', 'fix')
        (self.tree / 'neuf.py').write_text('non_suivi = 3\n')
        claude = self.bin / 'claude'
        # Le faux CLI partagé, qui garde en plus le prompt reçu.
        claude.write_text('#!' + sys.executable + FAKE_CLAUDE.replace(
            'sys.stdin.read()',
            "open(os.path.join(here, 'prompt'), 'w').write(sys.stdin.read())\n"
            "    if '--tools' in argv and argv[argv.index('--tools') + 1]:\n"
            "        print(json.dumps({'type': 'system', 'subtype': 'init', 'apiKeySource': 'none', "
            "'mcp_servers': [], 'tools': argv[argv.index('--tools') + 1].split(','), "
            "'permissionMode': 'dontAsk', 'cwd': os.getcwd(), 'model': 'claude-sonnet-test'}))"))
        claude.chmod(0o755)
        self.bridge = expert_mcp.Bridge(self.root, {}, self.state, claude_program=str(claude),
                                        chatgpt_state=str(self.state),
                                        automatic_fallback_enabled=False)
        self.addCleanup(self.bridge.close)

    def delegate(self, key='k', **extra):
        args = dict({'question': 'Relis', 'kind': 'review', 'backend': 'claude-code', 'issue': 7,
                     'request_key': key}, **extra)
        return self.bridge.call('reprise_delegate', {k: v for k, v in args.items() if v is not None})

    def prompt(self):
        return (self.bin / 'prompt').read_text()

    def refused(self, text, **extra):
        with self.assertRaisesRegex(ValueError, text):
            self.delegate(**extra)
        self.assertFalse((self.bin / 'prompt').exists())

    def test_diff_and_files_come_from_the_issue_worktree(self):
        result = self.delegate(paths=['a.py', 'neuf.py'])
        self.assertEqual(result['status'], 'finished', result)
        prompt = self.prompt()
        for expected in ('-ancienne = 1', '+commitee = 2', '+non_suivi = 3',
                         '--- a.py (full content) ---\ncommitee = 2\n'):
            self.assertIn(expected, prompt)
        self.assertEqual((result['review_source']['issue'], result['review_source']['files']), (7, 2))
        argv = json.loads((self.bin / 'calls').read_text())['argv']
        self.assertEqual(argv[argv.index('--tools') + 1], 'Read,Glob,Grep')  # #830 : snapshot lecture seule
        self.assertIn(result['snapshot']['mode'], ('apfs_clone', 'git_archive'))

    def test_worktree_is_left_untouched(self):
        before = subprocess.check_output(['git', 'status', '--porcelain'], cwd=self.tree)
        self.delegate()
        self.assertEqual(subprocess.check_output(['git', 'status', '--porcelain'], cwd=self.tree), before)

    def test_receipt_mode_carries_the_same_evidence(self):
        self.assertEqual(self.delegate(return_mode='receipt')['status'], 'admitted')
        done = self.bridge.call('wait_result', {'request_key': 'k', 'wait_seconds': 30})
        self.assertEqual((done['status'], done['review_source']['issue']), ('finished', 7), done)
        self.assertIn('+commitee = 2', self.prompt())

    def test_receipt_verify_targets_the_issue_worktree(self):
        with patch.object(dsh_jobs, 'spawn', return_value=1) as spawn:
            self.delegate(return_mode='receipt', verify='targeted')
        path = self.tmp / 'payload.json'
        path.write_text(json.dumps(spawn.call_args.args[2]))
        with patch.object(dsh_jobs, '_execute', return_value={'status': 'finished'}), \
                patch.object(dsh_jobs, '_publish'), patch.object(dsh_jobs, 'ADMISSION_WAIT', 0), \
                patch.object(dsh_jobs, 'attach_verify', side_effect=lambda result, *a, **k: result) as verify:
            dsh_jobs.main([str(path)])
        self.assertEqual(verify.call_args.kwargs['issue'], 7)

    def test_change_during_the_turn_is_reported_without_voiding_the_answer(self):
        real = expert_mcp.claude_expert.review

        def edit(*args, **kwargs):
            result = real(*args, **kwargs)
            (self.tree / 'a.py').write_text('changee = 4\n')
            return result
        with patch.object(expert_mcp.claude_expert, 'review', side_effect=edit):
            result = self.delegate()
        self.assertEqual((result['status'], result['response']), ('finished', 'Revue Claude.'))
        self.assertTrue(result['review_source']['changed_during_review'])

    def test_secrets_are_masked_and_sensitive_files_withheld(self):
        (self.tree / 'conf.py').write_text('token = "%s"\n' % SECRET)
        (self.tree / '.env').write_text('CLE=valeur-privee\n')
        result = self.delegate(paths=['conf.py', '.env'])
        prompt = self.prompt()
        self.assertEqual(result['status'], 'finished')
        self.assertNotIn(SECRET, prompt)
        self.assertNotIn('valeur-privee', prompt)
        self.assertIn('.env', result['review_source']['omitted_sensitive'])
        self.assertIn('Withheld (sensitive file names): .env', prompt)

    def test_what_does_not_fit_is_named_and_the_rest_is_sent(self):
        (self.tree / 'gros.py').write_text('x = 1\n' * 500)
        with patch.object(review_worktree, 'DEFAULT_BUDGET', 2000):
            result = self.delegate()
        self.assertEqual(result['review_source']['not_included'], ['diff gros.py'])
        self.assertIn('Not included, too large for this expert (say so in the review): diff gros.py', self.prompt())
        self.assertIn('+commitee = 2', self.prompt())

    def test_a_single_oversized_diff_is_cut_with_a_mark(self):
        matter = {'parts': [('diff a.py', 'é' * 5000)], 'source': {}}
        with patch.object(review_worktree, 'DEFAULT_BUDGET', 2000):
            text = review_worktree.render(matter, 'codex', 'Q')
        self.assertIn('[CUT HERE: diff a.py', text)
        self.assertEqual(matter['source'], {'cut': 'diff a.py'})
        self.assertLess(len(text.encode()), 2200)

    def test_most_recent_worktree_wins_and_others_are_named(self):
        other = self.tmp / 'autre'
        git(self.root, 'worktree', 'add', '-b', 'autre', str(other))
        git(other, 'worktree', 'add', '-b', 'vieux/7', str(other / 'issues' / '7'))
        with patch.dict(os.environ, {'GIT_COMMITTER_DATE': '2099-01-01T00:00:00Z'}):
            git(self.tree, 'commit', '--allow-empty', '-m', 'recent')
        project = {'root_path': str(self.root), 'source_repository': None, 'workspaces': {'x': str(other)}}
        with patch.object(reprise_verify, 'find_project', return_value=project):
            result = self.delegate()
        self.assertEqual((result['review_source']['workspace'], result['review_source']['other_workspaces']),
                         ('projet', ['autre']))

    def test_nothing_to_review_is_refused_before_dispatch(self):
        self.refused('positive integer', issue=0)
        self.refused('positive integer', backend='codex', mode='implementation')

    def test_paths_alone_reach_experts_that_only_got_names(self):
        """chatgpt ignorait `paths` en silence."""
        result = self.delegate(backend='chatgpt', issue=None, paths=['a.py'])
        self.assertIn('ancienne = 1', self.chatgpt_prompt())
        self.assertNotIn('issue', result['review_source'])

    def chatgpt_prompt(self):
        db = sqlite3.connect(self.state / 'chatgpt.sqlite')
        try:
            return db.execute('SELECT prompt FROM chatgpt_submissions').fetchone()[0]
        finally:
            db.close()

    def test_chatgpt_prompt_stays_within_its_transport_limit(self):
        for n in range(6):
            (self.tree / ('f%d.py' % n)).write_text('valeur = 1\n' * 500)
        result = self.delegate(backend='chatgpt')
        self.assertLessEqual(len(self.chatgpt_prompt()), chatgpt_quick.chatgpt_desktop_pipe.MAX_PROMPT_CHARS)
        self.assertTrue(result['review_source']['not_included'])

    def test_every_backend_receives_the_diff(self):
        """Frontière de chaque adaptateur : la matière lui est transmise, quel que soit l'expert."""
        targets = {'codex': (expert_mcp, 'review'), 'claude-code': (expert_mcp.claude_expert, 'review'),
                   'claude-desktop': (expert_mcp.claude_desktop, 'review'),
                   'chatgpt': (expert_mcp.chatgpt_quick, 'review'), 'ironclaw': (expert_mcp.ironclaw, 'review'),
                   'foundation-models': (expert_mcp.apple_expert, 'review'), 'dsh': (expert_mcp.dsh_expert, 'review'),
                   'autoclaw': (expert_mcp.autoclaw_expert, 'review'), 'remote-ssh': (expert_mcp.remote_agent, 'review'),
                   'antigravity-cli': (expert_mcp.antigravity_expert, 'review_cli'),
                   'antigravity-app': (expert_mcp.antigravity_expert, 'review_app')}
        self.assertEqual(set(targets) | {'metaai', 'autoclaw-app'}, set(backend_registry.HANDLER_BACKENDS))
        bridge = self.bridge
        bridge.program = bridge.dsh_program = bridge.autoclaw_program = '/bin/true'
        bridge.dsh_profile, bridge.autoclaw_home = 'reprise-dsh', str(self.tmp)
        bridge.antigravity_app = bridge.antigravity_cli_program = '/bin/true'
        bridge.antigravity_cli_home = bridge.antigravity_key_file = str(self.tmp)
        bridge.desktop_values = {'socket': '/nul'}
        catalog = {'models': [{'model': 'gpt-6.1-sol', 'default': True}], 'source': 'test', 'updated_at': None,
                   'error': None}
        for backend, (module, name) in targets.items():
            with self.subTest(backend=backend), patch.object(module, name) as adapter, \
                    patch.object(expert_mcp.ironclaw, 'validate_values'), \
                    patch.object(expert_mcp.remote_agent, 'choose', return_value='box'), \
                    patch.object(bridge, '_codex_catalog', return_value=catalog), \
                    patch.object(expert_mcp.apple_expert, 'configured', return_value=True), \
                    patch.object(expert_mcp.autoclaw_expert, 'check_route'):
                adapter.return_value = {'status': 'finished', 'response': 'ok', 'backend': backend}
                result = self.delegate('t-' + backend, backend=backend, paths=['a.py'],
                                       **({'model': 'gpt-6.1-sol'} if backend == 'codex' else {}))
                self.assertTrue(adapter.called, result)
                self.assertIn('+commitee = 2', adapter.call_args.kwargs['evidence'])
                self.assertIsNone(adapter.call_args.kwargs.get('paths', adapter.call_args.kwargs.get('paths_')))
                self.assertEqual(result['review_source']['issue'], 7)

    def test_metaai_task_carries_the_diff(self):
        bridge, tasks = self.bridge, TaskStore(str(self.tmp / 'tasks.sqlite'))
        self.addCleanup(tasks._conn.close)
        bridge.metaai_values = {'enabled': True, 'taskstore': str(self.tmp / 'tasks.sqlite'),
                                'bridge_root': str(self.tmp / 'pont')}
        bridge.metaai_tasks, bridge.metaai_inbox = tasks, self.tmp / 'pont' / 'inbox'
        result = bridge.call('reprise_delegate', {'question': 'Relis', 'kind': 'review', 'backend': 'metaai',
                                                  'issue': 7, 'request_key': 'meta'})
        self.assertEqual((result['status'], result['review_source']['issue']), ('admitted', 7), result)
        self.assertIn('+commitee = 2', json.loads(Path(result['inbox_file']).read_text())['question'])

    def test_paths_and_issue_are_described(self):
        tool = next(t for t in expert_mcp.TOOLS if t['name'] == 'reprise_delegate')
        for name in ('paths', 'issue'):
            self.assertIn('worktree', tool['inputSchema']['properties'][name]['description'])

    # #740 : worktree manquant créé par Reprise, retiré si l'expert ne répond pas.

    def created(self, issue=8):
        return self.root / 'issues' / str(issue)

    def unanswered(self, **extra):
        with patch.object(expert_mcp.claude_expert, 'review', return_value={'status': 'timed_out', 'response': None}):
            return self.delegate(issue=8, **extra)

    def test_framing_review_creates_the_missing_worktree_and_is_sent(self):
        result = self.delegate(issue=8)
        self.assertEqual(result['status'], 'finished', result)
        source = result['review_source']
        self.assertEqual((source['worktree_created'], source['files']), (str(self.created()), 0))
        self.assertIn('No code change is attached for issue 8', self.prompt())
        self.assertTrue((self.created() / 'a.py').is_file())
        branches = subprocess.check_output(['git', 'branch', '--format=%(refname:short)'], cwd=self.root, text=True)
        self.assertNotIn('8', branches)  # ni branche, ni réservation
        # Une seconde revue réutilise le dossier et ne le dit pas créé.
        self.assertNotIn('worktree_created', self.delegate('k2', issue=8, question='k2')['review_source'])

    def test_created_worktree_follows_the_issue_branch(self):
        self.delegate(issue=8)
        git(self.root, 'worktree', 'add', '-b', 'codex/8-sujet', str(self.tmp / 'ailleurs'))
        (self.tmp / 'ailleurs' / 'a.py').write_text('branche = 8\n')
        git(self.tmp / 'ailleurs', 'commit', '-am', 'travail')
        result = self.delegate('k2', issue=8, question='k2')
        self.assertEqual(result['review_source']['files'], 1)
        self.assertIn('+branche = 8', self.prompt())

    def test_no_answer_removes_only_the_folder_created_for_it(self):
        source = self.unanswered()['review_source']
        self.assertEqual(source['worktree_removed'], str(self.created()))
        self.assertFalse(self.created().exists())
        with patch.object(expert_mcp.claude_expert, 'review', return_value={'status': 'timed_out', 'response': None}):
            self.delegate('k2', question='k2')  # issue 7 : préexistant
        self.assertTrue(self.tree.is_dir())
        self.delegate('k3', issue=8, question='k3')
        self.unanswered(key='k4', question='k4')  # créé pour k3, qui a répondu
        self.assertTrue(self.created().is_dir())

    def test_no_answer_keeps_a_folder_holding_work(self):
        def work(commit):
            def run(*args, **kwargs):
                (self.created() / 'a.py').write_text('travail = 1\n')
                if commit:
                    git(self.created(), 'commit', '-am', 'travail')
                return {'status': 'failed', 'response': None}
            return run
        for commit in (False, True):
            with self.subTest(commit=commit), patch.object(expert_mcp.claude_expert, 'review', side_effect=work(commit)):
                source = self.delegate('k%d' % commit, issue=8, question='k%d' % commit)['review_source']
                self.assertEqual(source['worktree_kept'], str(self.created()))
                self.assertEqual((self.created() / 'a.py').read_text(), 'travail = 1\n')
            git(self.root, 'worktree', 'remove', '--force', str(self.created()))

    def test_nothing_is_left_when_nothing_is_sent(self):
        with self.assertRaises(ValueError):
            self.delegate(issue=8, paths=['absent.py'])
        self.assertFalse(self.created().exists())
        with patch.object(expert_mcp.claude_expert, 'review', side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.delegate('k2', issue=8, question='k2')
        self.assertFalse(self.created().exists())

    def test_replayed_key_leaves_no_new_folder(self):
        self.unanswered()
        self.assertEqual(self.unanswered()['status'], 'timed_out')
        self.assertFalse(self.created().exists())

    def test_review_is_sent_even_when_the_folder_cannot_be_created(self):
        self.created().mkdir()
        (self.created() / 'note').write_text('à moi\n')
        result = self.delegate(issue=8, paths=['a.py'])
        self.assertEqual(result['status'], 'finished', result)
        self.assertIn('/issues/8', result['review_source']['worktree_unavailable'])
        self.assertIn('ancienne = 1', self.prompt())
        self.assertTrue((self.created() / 'note').is_file())

    def test_detached_turn_settles_the_folder_at_its_end(self):
        for status, there in (('timed_out', False), ('finished', True)):
            with self.subTest(status=status):
                with patch.object(dsh_jobs, 'spawn', return_value=1) as spawn:
                    self.delegate(status, issue=8, question=status, return_mode='receipt')
                self.assertTrue(self.created().is_dir())  # tour en cours : gardé
                path = self.tmp / 'payload.json'
                path.write_text(json.dumps(spawn.call_args.args[2]))
                stored = []
                with patch.object(dsh_jobs, '_execute', return_value={'status': status}), \
                        patch.object(dsh_jobs, '_store_result', side_effect=lambda *a: stored.append(a[3])), \
                        patch.object(dsh_jobs, '_publish'), patch.object(dsh_jobs, 'ADMISSION_WAIT', 0):
                    dsh_jobs.main([str(path)])
                self.assertEqual(self.created().is_dir(), there, stored)

    def test_lost_runner_removes_the_folder(self):
        (self.bin / 'hang').touch()
        self.assertEqual(self.delegate(issue=8, return_mode='receipt')['status'], 'admitted')
        pid = self.bridge.db.execute('SELECT pid FROM dsh_jobs').fetchone()[0]
        os.killpg(pid, signal.SIGKILL)
        lost = self.bridge.call('wait_result', {'request_key': 'k', 'wait_seconds': 20})
        self.assertEqual(lost['status'], 'indeterminate', lost)
        self.assertFalse(self.created().exists())


if __name__ == '__main__':
    unittest.main()
