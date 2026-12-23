"""Issue #303 : verification git apply --check des patchs rendus, hors workspace, sans application."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
import patch_check

GOOD = '''Voici le correctif :

```diff
diff --git a/a.txt b/a.txt
--- a/a.txt
+++ b/a.txt
@@ -1,3 +1,3 @@
 one
-two
+deux
 three
```
'''
INVENTED = '''--- a/a.txt
+++ b/a.txt
@@ -1,3 +1,3 @@
     TOOLS = [
-two
+deux
 three
'''


def git(cwd, *args):
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM='1', GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t',
               GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@t')
    return subprocess.run(['git', *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout


class PatchCheckTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'repo'
        self.root.mkdir()
        git(self.root, 'init', '-q')
        (self.root / 'a.txt').write_text('one\ntwo\nthree\n')
        git(self.root, 'add', 'a.txt')
        git(self.root, 'commit', '-qm', 'base')
        self.baseline = git(self.root, 'rev-parse', 'HEAD').strip()
        # Le workspace diverge apres la baseline : la verification doit l'ignorer.
        (self.root / 'a.txt').write_text('changed locally\n')

    def assert_untouched(self):
        self.assertEqual((self.root / 'a.txt').read_text(), 'changed locally\n')
        self.assertEqual(git(self.root, 'status', '--porcelain'), ' M a.txt\n')
        self.assertEqual(len(git(self.root, 'worktree', 'list').splitlines()), 1)

    def test_applies_against_baseline_not_workspace(self):
        verdict = patch_check.check(self.root, GOOD, self.baseline)
        self.assertEqual(verdict['patch_check'], 'applies')
        self.assertEqual(verdict['baseline'], self.baseline)
        self.assertFalse(verdict['applied'])
        self.assert_untouched()

    def test_invented_context_conflicts(self):
        verdict = patch_check.check(self.root, INVENTED, self.baseline)
        self.assertEqual(verdict['patch_check'], 'conflicts')
        self.assertIn('a.txt', verdict['error'])
        self.assert_untouched()

    def test_malformed_diff_is_not_a_patch(self):
        verdict = patch_check.check(self.root, 'diff --git a/a.txt b/a.txt\nnot a hunk at all\n', self.baseline)
        self.assertEqual(verdict['patch_check'], 'not_a_patch')
        self.assert_untouched()

    def test_prose_without_diff_has_no_verdict(self):
        self.assertIsNone(patch_check.check(self.root, 'Aucun changement requis.', self.baseline))
        self.assertIsNone(patch_check.check(self.root, None, self.baseline))

    def test_head_fallback_and_non_repository(self):
        self.assertEqual(patch_check.head(self.root), self.baseline)
        self.assertEqual(patch_check.check(self.root, GOOD)['baseline_source'], 'head_at_check')
        with tempfile.TemporaryDirectory() as plain:
            self.assertIsNone(patch_check.head(plain))
            self.assertEqual(patch_check.check(plain, GOOD)['patch_check'], 'unavailable')

    def test_unknown_baseline_is_unavailable(self):
        verdict = patch_check.check(self.root, GOOD, '0' * 40)
        self.assertEqual(verdict['patch_check'], 'unavailable')

    def test_response_text_walks_result_dicts(self):
        self.assertIn('diff --git', patch_check.response_text({'answer': {'text': GOOD}, 'n': 1}))

    def test_bridge_annotates_receipt_issue_303(self):
        import expert_mcp
        bridge = expert_mcp.Bridge.__new__(expert_mcp.Bridge)
        bridge.root = self.root
        receipt = bridge._with_patch_check({'status': 'finished'}, {'text': GOOD}, self.baseline)
        self.assertEqual(receipt['patch_check']['patch_check'], 'applies')
        self.assertEqual(bridge._with_patch_check({'status': 'finished'}, 'prose', self.baseline),
                         {'status': 'finished'})
        self.assert_untouched()


    def test_oversized_response_is_unavailable_not_a_partial_patch(self):
        text = patch_check.response_text(GOOD + 'x' * patch_check.MAX_PATCH_CHARS)
        self.assertEqual(len(text), patch_check.MAX_PATCH_CHARS + 1)
        verdict = patch_check.check(self.root, text, self.baseline)
        self.assertEqual(verdict['patch_check'], 'unavailable')
        self.assertEqual(len(patch_check.response_text([GOOD, 'y' * patch_check.MAX_PATCH_CHARS])),
                         patch_check.MAX_PATCH_CHARS + 1)
        self.assert_untouched()

    def test_search_replace_blocks_checked_against_baseline(self):
        good = ('FICHIER: a.txt\n'
                'CHERCHER (ligne exacte, unique dans le fichier):\n'
                'two\n'
                'REMPLACER PAR:\n'
                'deux\n')
        verdict = patch_check.check(self.root, good, self.baseline)
        self.assertEqual(verdict['patch_check'], 'applies')
        self.assertEqual(verdict['format'], 'search_replace')
        self.assertEqual(verdict['blocks'], 1)
        self.assertFalse(verdict['applied'])
        self.assertEqual(patch_check.check(self.root, good.replace('two', 'absent'),
                                           self.baseline)['patch_check'], 'conflicts')
        self.assertEqual(patch_check.check(self.root, good.replace('a.txt', '../etc/passwd'),
                                           self.baseline)['patch_check'], 'not_a_patch')
        self.assertEqual(patch_check.check(self.root, good.replace('a.txt', 'C:/x.txt'),
                                           self.baseline)['patch_check'], 'not_a_patch')
        # Suppression vide suivie immédiatement d'un autre FICHIER : le 2e bloc doit être vérifié.
        delete_then_bad = ('FICHIER: a.txt\nCHERCHER:\ntwo\nREMPLACER PAR:\n'
                           'FICHIER: ../evil.txt\nCHERCHER:\nthree\nREMPLACER PAR:\nx\n')
        self.assertEqual(patch_check.check(self.root, delete_then_bad, self.baseline)['patch_check'], 'not_a_patch')
        # Deux paires CHERCHER/REMPLACER PAR sous le même FICHIER : la 2e doit être vérifiée.
        multi_same_file = ('FICHIER: a.txt\nCHERCHER:\none\nREMPLACER PAR:\nun\n'
                           'CHERCHER:\nabsent\nREMPLACER PAR:\nx\n')
        self.assertEqual(patch_check.check(self.root, multi_same_file, self.baseline)['patch_check'], 'conflicts')
        # Correspondance par ligne entière : "tw" ne doit pas matcher "two".
        self.assertEqual(patch_check.check(self.root, good.replace('two', 'tw'),
                                           self.baseline)['patch_check'], 'conflicts')
        # Bloc incomplet refusé.
        incomplete = 'FICHIER: a.txt\nCHERCHER:\ntwo\nREMPLACER PAR:\nun\nCHERCHER:\nthree\n'
        self.assertEqual(patch_check.check(self.root, incomplete, self.baseline)['patch_check'], 'not_a_patch')
        self.assert_untouched()


if __name__ == '__main__':
    unittest.main()
