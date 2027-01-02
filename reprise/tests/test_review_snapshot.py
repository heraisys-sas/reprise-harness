"""Tests for sanitized APFS/git-archive review snapshots and worktree routing (#830)."""
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import autoclaw_expert
import claude_expert
import dsh_expert
import expert_mcp
import reprise_verify as rv
import review_snapshot
import review_worktree

ID = '12345678-1234-4234-8234-123456789abc'


def _git(cwd, *args):
    subprocess.run(['git', '-C', str(cwd), *args], check=True, capture_output=True, text=True)


def _init_repo(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    _git(root, 'init', '-b', 'dev')
    _git(root, 'config', 'user.email', 'test@example.invalid')
    _git(root, 'config', 'user.name', 'Test')
    (root / '.gitignore').write_text('.env\nbuild/\n', encoding='utf-8')
    (root / 'app.py').write_text('VALUE = 1\n', encoding='utf-8')
    (root / 'server.pem').write_text('PLACEHOLDER_PEM_DATA\n', encoding='utf-8')
    _git(root, 'add', '.gitignore', 'app.py', 'server.pem')
    _git(root, 'commit', '-m', 'init')
    # Local uncommitted edit + untracked non-ignored file + ignored files + symlinks.
    (root / 'app.py').write_text('VALUE = 2\n', encoding='utf-8')
    (root / 'new_helper.py').write_text('def ok(): return True\n', encoding='utf-8')
    (root / '.env').write_text('LOCAL_FLAG=fixture\n', encoding='utf-8')
    (root / 'build').mkdir()
    (root / 'build' / 'cache.bin').write_bytes(b'cache')
    outside = root.parent / 'outside-fixture.txt'
    outside.write_text('outside', encoding='utf-8')
    (root / 'escape_link').symlink_to(outside)
    (root / 'ignored_link').symlink_to('.env')
    (root / 'safe_link').symlink_to('app.py')
    return root


class ReviewSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.state = self.base / 'state'
        self.state.mkdir(mode=0o700)
        self.repo = _init_repo(self.base / 'repo')

    def _assert_scrubbed(self, snap, expect_escape_removed=True, expect_ignored_removed=True):
        tree = Path(snap['tree'])
        self.assertTrue(tree.is_dir())
        self.assertEqual((tree / 'app.py').read_text(encoding='utf-8'), 'VALUE = 2\n')
        self.assertTrue((tree / 'new_helper.py').is_file())
        self.assertTrue((tree / 'safe_link').is_symlink())
        for forbidden in ('.git', '.env', 'server.pem', 'build/cache.bin', 'escape_link', 'ignored_link'):
            self.assertFalse((tree / forbidden).exists() or (tree / forbidden).is_symlink(), forbidden)
        if expect_ignored_removed:
            self.assertGreaterEqual(snap['removed_ignored'], 1)
        self.assertGreaterEqual(snap['removed_sensitive'], 1)
        self.assertGreaterEqual(snap['removed_symlinks'], 2 if expect_escape_removed else 1)
        summary = review_snapshot.summary(snap)
        self.assertNotIn('root', summary)
        self.assertNotIn('tree', summary)
        self.assertEqual(summary['mode'], snap['mode'])
        root = Path(snap['root'])
        self.assertFalse((root / 'index').exists())
        self.assertFalse((root / 'objects').exists())
        review_snapshot.cleanup(snap)
        self.assertFalse(root.exists())

    def test_snapshot_scrubs_git_ignored_sensitive_and_symlinks(self):
        try:
            snap = review_snapshot.create(self.state, self.repo)
        except rv.VerifyRefused:
            # Non-APFS platforms (e.g. Linux CI) fall back to git_archive, which refuses absolute symlinks.
            (self.repo / 'escape_link').unlink()
            snap = review_snapshot.create(self.state, self.repo)
            self.addCleanup(review_snapshot.cleanup, snap)
            self.assertEqual(snap['mode'], 'git_archive')
            self._assert_scrubbed(snap, expect_escape_removed=False, expect_ignored_removed=False)
            return
        self.addCleanup(review_snapshot.cleanup, snap)
        self.assertIn(snap['mode'], ('apfs_clone', 'git_archive'))
        self._assert_scrubbed(snap, expect_escape_removed=snap['mode'] == 'apfs_clone',
                              expect_ignored_removed=snap['mode'] == 'apfs_clone')

    def test_snapshot_git_archive_fallback_also_scrubs(self):
        # git_archive refuses absolute symlinks up front (defense in depth).
        with patch.object(rv, '_clonefile', side_effect=OSError(errno.ENOTSUP, 'no clonefile')):
            with self.assertRaises(rv.VerifyRefused):
                review_snapshot.create(self.state, self.repo)
            (self.repo / 'escape_link').unlink()
            snap = review_snapshot.create(self.state, self.repo)
        self.addCleanup(review_snapshot.cleanup, snap)
        self.assertEqual(snap['mode'], 'git_archive')
        self.assertIn('clonefile', snap['fallback_reason'])
        self._assert_scrubbed(snap, expect_escape_removed=False, expect_ignored_removed=False)


class ReadOnlyClaudeGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'proj'
        self.snap = Path(self.temp.name) / 'snap'
        self.root.mkdir()
        self.snap.mkdir()

    def _init_event(self, **overrides):
        base = {
            'type': 'system', 'subtype': 'init', 'apiKeySource': 'none',
            'mcp_servers': [], 'tools': ['Read', 'Glob', 'Grep'],
            'permissionMode': 'dontAsk', 'cwd': str(self.snap),
            'model': 'claude-sonnet-5-6',
        }
        return base | overrides

    def test_read_only_gate_accepts_exact_isolation_and_fails_closed(self):
        self.assertIsNone(claude_expert.read_only_gate(self._init_event(), self.snap, 'sonnet'))
        for bad in (
            {'apiKeySource': 'ANTHROPIC_API_KEY'},
            {'mcp_servers': [{'name': 'x', 'status': 'connected'}]},
            {'tools': ['Read', 'Glob', 'Grep', 'Bash']},
            {'tools': ['Read', 'Write']},
            {'permissionMode': 'bypassPermissions'},
            {'cwd': str(self.root)},
            {'model': 'claude-opus-5-6'},
        ):
            with self.subTest(bad=bad):
                self.assertIsNotNone(claude_expert.read_only_gate(self._init_event(**bad), self.snap, 'sonnet'))

    def test_read_only_review_streams_verifies_init_and_reconstructs_max_tokens(self):
        import claude_worker
        head = 'Part 1 ex'
        tail = '. Part 2 done.'
        events = [
            self._init_event(),
            {'type': 'assistant', 'message': {'id': 'm1', 'stop_reason': 'max_tokens',
                                              'content': [{'type': 'text', 'text': head}]}},
            {'type': 'assistant', 'message': {'id': 'm2', 'stop_reason': 'end_turn',
                                              'content': [{'type': 'text', 'text': tail}]}},
            {'type': 'result', 'subtype': 'success', 'is_error': False,
             'num_turns': 2, 'result': tail, 'modelUsage': {'claude-sonnet-5-6': {}}},
        ]

        def fake_stream(command, cwd, env, prompt, deadline, on_event):
            self.assertEqual(Path(cwd).resolve(), self.snap.resolve())
            self.assertEqual(command[command.index('--tools') + 1], 'Read,Glob,Grep')
            self.assertEqual(command[command.index('--allowedTools') + 1], 'Read,Glob,Grep')
            self.assertEqual(env['CLAUDE_CODE_MAX_TURNS'], str(claude_expert.READ_ONLY_MAX_TURNS))
            sid = command[command.index('--session-id') + 1]
            for ev in events:
                payload = dict(ev, session_id=sid) if ev.get('type') == 'result' else ev
                self.assertTrue(on_event(payload))
            return 0

        with patch.object(claude_expert, 'preflight', return_value=None), \
             patch.object(claude_worker, 'stream', side_effect=fake_stream):
            res = claude_expert.review('/claude', self.root, 'Review', model='sonnet',
                                       read_only_root=self.snap)
        self.assertEqual(res['status'], 'finished')
        self.assertIs(res['resumable'], False)
        self.assertEqual(res['read_only_tools'], ['Read', 'Glob', 'Grep'])
        self.assertEqual(res['response'], head + tail)
        self.assertIs(res['continued_after_max_tokens'], True)

    def test_read_only_review_refuses_bad_init_and_resume(self):
        import claude_worker
        with self.assertRaises(ValueError):
            claude_expert.review('/claude', self.root, 'Review', model='sonnet',
                                 thread_id=ID, read_only_root=self.snap)

        def bad_stream(command, cwd, env, prompt, deadline, on_event):
            self.assertFalse(on_event(self._init_event(tools=['Read', 'Bash'])))
            return 0

        with patch.object(claude_expert, 'preflight', return_value=None), \
             patch.object(claude_worker, 'stream', side_effect=bad_stream):
            res = claude_expert.review('/claude', self.root, 'Review', model='sonnet',
                                       read_only_root=self.snap)
        self.assertEqual(res['status'], 'blocked_isolation')
        self.assertIs(res['inference_may_have_started'], True)


class WorktreeRoutingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / 'proj'
        self.wt = self.base / 'wt'
        self.state = self.base / 'state'
        self.root.mkdir()
        self.wt.mkdir()
        self.state.mkdir(mode=0o700)

    def test_render_wording_distinguishes_in_worktree(self):
        matter = {'source': {'issue': 42, 'files': 1, 'merge_base': 'aaa', 'head': 'bbb'},
                  'parts': [('diff a.py', '+x\n')], 'unread': [], 'evidence': []}
        in_text = review_worktree.render(matter, 'codex', 'Review', in_worktree=True)
        out_text = review_worktree.render(matter, 'metaai', 'Review', in_worktree=False)
        self.assertIn('Your working directory contains the issue 42 files', in_text)
        self.assertNotIn('may be another version', in_text)
        self.assertIn('may be another version', out_text)

    def test_dsh_and_autoclaw_run_in_workdir_and_mark_non_resumable(self):
        seen_cwds = []

        def fake_dsh_run(command, cwd, env, prompt, timeout, **kwargs):
            seen_cwds.append(('dsh', Path(cwd).resolve()))
            line = json.dumps({'type': 'text', 'text': 'OK', 'sessionId': 's1'})
            return 0, line + '\n', ''

        with patch.object(dsh_expert, 'preflight', return_value=None), \
             patch.object(dsh_expert, 'ignored_entries', return_value=[]), \
             patch.object(dsh_expert, 'run', side_effect=fake_dsh_run):
            res = dsh_expert.review('/dsh', self.root, 'Review',
                                    route={'provider': 'asi-cloud', 'model': 'asi1'},
                                    profile='reprise-dsh', state=self.state, workdir=self.wt)
        self.assertIs(res['resumable'], False)
        self.assertEqual(seen_cwds[0], ('dsh', self.wt.resolve()))

        def fake_ac_run(command, cwd, env, timeout, **kwargs):
            seen_cwds.append(('autoclaw', Path(cwd).resolve()))
            line = json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False,
                               'sessionId': 's2', 'result': 'OK'})
            return 0, line + '\n', ''

        with patch.object(autoclaw_expert, 'preflight', return_value=(None, {'app': '1', 'zcode': '1', 'pinned': True})), \
             patch.object(autoclaw_expert, 'check_route', return_value=None), \
             patch.object(autoclaw_expert, 'write_config', return_value=({'personal': str(self.state / 'p.json'), 'builtin': str(self.state / 'b.json')}, 'd', {'personal_sha256': 'x'})), \
             patch.object(autoclaw_expert, 'run', side_effect=fake_ac_run):
            (self.state / 'p.json').write_text('{}')
            res_ac = autoclaw_expert.review('/ac', self.root, 'Review',
                                            route={'provider': 'z', 'model': 'm'},
                                            home=self.state, state=self.state, workdir=self.wt)
        self.assertIs(res_ac['resumable'], False)
        self.assertEqual(seen_cwds[1], ('autoclaw', self.wt.resolve()))

    def test_expert_mcp_routes_codex_and_cleans_claude_snapshot_on_error(self):
        repo = _init_repo(self.base / 'issue-wt')
        if sys.platform != 'darwin':
            # Non-APFS git_archive fallback refuses absolute symlinks.
            (repo / 'escape_link').unlink()
        bridge = expert_mcp.Bridge(self.root, {}, self.state)
        self.addCleanup(bridge.close)
        bridge.program = 'codex'
        bridge.claude_program = '/claude'
        bridge.claude_subscription_only = True
        bridge._codex_catalog_cache = {
            'models': [{'model': 'gpt-6.1-sol', 'displayName': 'gpt-6.1-sol',
                        'supportedReasoningEfforts': ['low', 'medium', 'high']}],
            'source': 'live', 'updated_at': '2026-12-28T00:00:00+00:00', 'error': None,
        }
        bridge._codex_catalog_time = 10**12
        matter = {'worktree': str(repo), 'parts': [('diff app.py', '+x\n')], 'unread': [],
                  'evidence': [{'path': 'git-diff:issues/99', 'sha256': 'a' * 64}],
                  'source': {'issue': 99, 'files': 1, 'merge_base': 'aaa', 'head': 'bbb'}}
        with patch.object(review_worktree, 'collect', return_value=matter), \
             patch.object(review_worktree, 'changed', return_value=False), \
             patch.object(expert_mcp, 'review', return_value={'status': 'finished', 'response': 'ok'}) as codex_run:
            res = bridge.call('reprise_delegate', {'question': 'Check', 'kind': 'review',
                                                   'backend': 'codex', 'issue': 99, 'request_key': 'k-wt-codex'})
        self.assertEqual(res['status'], 'finished')
        self.assertEqual(Path(codex_run.call_args.args[2]).resolve(), repo.resolve())

        created_roots = []
        orig_create = review_snapshot.create

        def spy_create(state, source):
            snap = orig_create(state, source)
            created_roots.append(Path(snap['root']))
            return snap

        with patch.object(review_worktree, 'collect', return_value=matter), \
             patch.object(review_worktree, 'changed', return_value=False), \
             patch.object(review_snapshot, 'create', side_effect=spy_create), \
             patch.object(expert_mcp.claude_expert, 'review', side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError):
                bridge.call('reprise_delegate', {'question': 'Check', 'kind': 'review',
                                                 'backend': 'claude-code', 'issue': 99, 'request_key': 'k-wt-claude'})
        self.assertEqual(len(created_roots), 1)
        self.assertFalse(created_roots[0].exists())

        # Snapshot failure must fall back to out-of-worktree wording (Meta AI finding #831).
        with patch.object(review_worktree, 'collect', return_value=matter), \
             patch.object(review_worktree, 'changed', return_value=False), \
             patch.object(review_snapshot, 'create', side_effect=rv.VerifyRefused('no snap')), \
             patch.object(expert_mcp.claude_expert, 'review', return_value={'status': 'finished', 'response': 'ok'}) as run_claude:
            fallback_res = bridge.call('reprise_delegate', {'question': 'Check fallback', 'kind': 'review',
                                                            'backend': 'claude-code', 'issue': 99,
                                                            'request_key': 'k-wt-claude-fallback'})
        self.assertEqual(fallback_res['snapshot']['mode'], 'none')
        self.assertIn('may be another version', run_claude.call_args.kwargs['evidence'])
        self.assertNotIn('Your working directory contains', run_claude.call_args.kwargs['evidence'])
        self.assertIsNone(run_claude.call_args.kwargs['read_only_root'])


if __name__ == '__main__':
    unittest.main()
