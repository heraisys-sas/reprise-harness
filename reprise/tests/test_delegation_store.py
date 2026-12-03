import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
from delegation_store import _root_git_context, file_evidence


class FileEvidenceGitContextTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_non_git_root_returns_none_and_missing_file_cites_root(self):
        self.assertIsNone(_root_git_context(self.root))
        with self.assertRaises(ValueError) as ctx:
            file_evidence(self.root, ['missing.py'])
        msg = str(ctx.exception)
        self.assertTrue(msg.startswith('Project file not found'))
        self.assertEqual(
            msg,
            f'Project file not found (project_root={self.root}, branch=unknown, commit=unknown)',
        )

    def test_branch_ref_git_context(self):
        git_dir = self.root / '.git'
        (git_dir / 'refs' / 'heads' / 'feature').mkdir(parents=True)
        (git_dir / 'HEAD').write_text('ref: refs/heads/feature/demo\n', encoding='utf-8')
        (git_dir / 'refs' / 'heads' / 'feature' / 'demo').write_text(
            'abcdef1234567890abcdef1234567890abcdef12\n', encoding='utf-8'
        )
        self.assertEqual(_root_git_context(self.root), ('feature/demo', 'abcdef1'))
        with self.assertRaises(ValueError) as ctx:
            file_evidence(self.root, ['missing.py'])
        self.assertEqual(
            str(ctx.exception),
            f'Project file not found (project_root={self.root}, branch=feature/demo, commit=abcdef1)',
        )

    def test_packed_refs_and_detached_head(self):
        git_dir = self.root / '.git'
        git_dir.mkdir()
        (git_dir / 'HEAD').write_text('ref: refs/heads/dev\n', encoding='utf-8')
        (git_dir / 'packed-refs').write_text(
            '# pack-refs with: peeled fully-peeled sorted\n'
            '1234567890abcdef1234567890abcdef12345678 refs/heads/dev\n',
            encoding='utf-8',
        )
        self.assertEqual(_root_git_context(self.root), ('dev', '1234567'))

        (git_dir / 'HEAD').write_text('9876543210fedcba9876543210fedcba98765432\n', encoding='utf-8')
        self.assertEqual(_root_git_context(self.root), ('detached', '9876543'))

    def test_linked_worktree_gitdir_file(self):
        main_git = self.root / 'main-repo' / '.git'
        (main_git / 'refs' / 'heads').mkdir(parents=True)
        (main_git / 'refs' / 'heads' / 'dev').write_text(
            'deadbeef1234567890abcdef1234567890abcdef\n', encoding='utf-8'
        )
        wt_git = main_git / 'worktrees' / 'wt1'
        wt_git.mkdir(parents=True)
        (wt_git / 'HEAD').write_text('ref: refs/heads/dev\n', encoding='utf-8')
        (wt_git / 'commondir').write_text('../..\n', encoding='utf-8')

        wt_root = self.root / 'wt1'
        wt_root.mkdir()
        (wt_root / '.git').write_text(f'gitdir: {wt_git}\n', encoding='utf-8')

        self.assertEqual(_root_git_context(wt_root), ('dev', 'deadbee'))

    def test_unreadable_head_returns_none(self):
        git_dir = self.root / '.git'
        git_dir.mkdir()
        (git_dir / 'HEAD').mkdir()  # directory instead of file -> OSError on open
        self.assertIsNone(_root_git_context(self.root))


if __name__ == '__main__':
    unittest.main()
