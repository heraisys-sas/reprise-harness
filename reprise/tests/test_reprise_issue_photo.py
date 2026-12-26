# -*- coding: utf-8 -*-
"""Photos des dossiers d'issue (docs/specs/PHOTOS-ISSUE.md) : vrais depots git temporaires, aucun reseau."""
import fcntl
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import reprise_issue_photo as photo
import reprise_issue_take as take_mod
from test_reprise_issue_take import GIT_ENV, git

REPO = 'o/r'


class PhotoTests(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, GIT_ENV)
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(take_mod._PINNED.clear)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        self.base = os.path.join(self.root, 'etat', 'photos')
        self.bare = os.path.join(self.root, 'origin.git')
        git(self.root, 'init', '--bare', '-q', self.bare)
        seed = os.path.join(self.root, 'seed')
        git(self.root, 'init', '-q', seed)
        self.write(seed, 'a.txt', 'un\ndeux\ntrois\nquatre\ncinq\n')
        self.write(seed, 'b.txt', 'b\n')
        self.write(seed, '.gitignore', 'build/\n')
        git(seed, 'add', '.')
        git(seed, 'commit', '-qm', 'init')
        git(seed, 'push', '-q', self.bare, 'HEAD:refs/heads/dev')
        self.seed = seed
        self.codex = self.workspace('codex')
        self.claude = self.workspace('claude')

    def write(self, folder, name, text):
        path = Path(folder, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def read(self, folder, name):
        return Path(folder, name).read_text()

    def workspace(self, name):
        """Clone d'un agent et son dossier issues/7, epingle comme a la prise."""
        clone = os.path.join(self.root, name)
        git(self.root, 'clone', '-q', '--branch', 'dev', self.bare, clone)
        tree = os.path.join(clone, 'issues', '7')
        git(clone, 'worktree', 'add', '-q', '-b', name + '/7', tree)
        take_mod.pin_worktree(tree)
        return tree

    def take(self, tree, phase='fin', **kw):
        return photo.take(tree, 7, phase, repo=REPO, base=self.base, **kw)

    def restore(self, tree, **kw):
        return photo.restore(tree, 7, repo=REPO, base=self.base, **kw)

    def store(self):
        return photo.store_path(REPO, self.base)

    def state(self, tree):
        return (git(tree, 'status', '--porcelain', '--untracked-files=all'), git(tree, 'rev-parse', 'HEAD'),
                git(tree, 'for-each-ref'), git(tree, 'count-objects', '-v'))

    def test_photo_garde_tout_sans_toucher_au_clone(self):
        self.write(self.codex, 'a.txt', 'change\n')
        self.write(self.codex, 'neuf/é [1].txt', 'neuf\n')
        os.unlink(os.path.join(self.codex, 'b.txt'))
        self.write(self.codex, 'build/x.o', 'ignore\n')
        git(self.codex, 'add', 'a.txt')
        before = self.state(self.codex)
        taken = self.take(self.codex, actor='codex', delegation='d-1')
        self.assertEqual(self.state(self.codex), before)
        names = git(self.store(), '-c', 'core.quotePath=false', 'ls-tree', '-r', '--name-only', taken['ref'])
        self.assertEqual(names.splitlines(), ['.gitignore', 'a.txt', 'neuf/é [1].txt'])
        (listed,) = photo.photos(REPO, 7, self.base)
        self.assertEqual((listed['ref'], listed['actor'], listed['delegation'], listed['files'], listed['branch']),
                         (taken['ref'], 'codex', 'd-1', 3, 'codex/7'))
        self.assertEqual(os.stat(self.store()).st_mode & 0o777, 0o700)
        self.assertEqual(git(self.store(), 'remote'), '')

    def test_photo_survit_a_la_suppression_du_clone_avec_les_commits_non_pousses(self):
        self.write(self.codex, 'a.txt', 'commit local\n')
        git(self.codex, 'commit', '-qam', 'local')
        self.write(self.codex, 'b.txt', 'pas commite\n')
        self.take(self.codex)
        shutil.rmtree(os.path.join(self.root, 'codex'))
        git(self.store(), 'fsck', '--strict')
        self.restore(self.claude)
        self.assertEqual((self.read(self.claude, 'a.txt'), self.read(self.claude, 'b.txt')),
                         ('commit local\n', 'pas commite\n'))

    def test_reprise_par_un_autre_agent_sans_bouger_sa_branche(self):
        self.write(self.codex, 'neuf.txt', 'neuf\n')
        os.unlink(os.path.join(self.codex, 'b.txt'))
        self.take(self.codex)
        head = git(self.claude, 'rev-parse', 'HEAD')
        result = self.restore(self.claude)
        self.assertEqual(result['files'], ['b.txt', 'neuf.txt'])
        self.assertEqual(git(self.claude, 'rev-parse', 'HEAD'), head)
        self.assertEqual(git(self.claude, 'status', '--porcelain'), 'D b.txt\n?? neuf.txt')
        self.assertNotIn('refs/reprise', git(self.claude, 'for-each-ref'))

    def test_reprise_garde_ce_que_dev_a_recu_depuis(self):
        self.write(self.codex, 'a.txt', 'UN\ndeux\ntrois\nquatre\ncinq\n')
        self.take(self.codex)
        self.write(self.claude, 'a.txt', 'un\ndeux\ntrois\nquatre\nCINQ\n')
        git(self.claude, 'commit', '-qam', 'dev avance')
        self.restore(self.claude)
        self.assertEqual(self.read(self.claude, 'a.txt'), 'UN\ndeux\ntrois\nquatre\nCINQ\n')

    def test_conflit_ou_ecrasement_refuse_sans_rien_modifier(self):
        self.write(self.codex, 'a.txt', 'codex\n')
        self.write(self.codex, 'neuf.txt', 'codex\n')
        self.take(self.codex)
        for name, commit in (('a.txt', False), ('neuf.txt', False), ('a.txt', True)):
            with self.subTest(name=name, commit=commit):
                self.write(self.claude, name, 'claude\n')
                if commit:
                    git(self.claude, 'commit', '-qam', 'autre')
                before = self.state(self.claude)[:3]
                with self.assertRaises(photo.PhotoRefused):
                    self.restore(self.claude)
                self.assertEqual(self.state(self.claude)[:3], before)
                self.assertEqual(self.read(self.claude, name), 'claude\n')
                if not commit:
                    git(self.claude, 'checkout', '-q', '.')
                    git(self.claude, 'clean', '-fdq')

    def test_changement_local_sans_rapport_est_garde(self):
        self.write(self.codex, 'a.txt', 'codex\n')
        self.take(self.codex)
        self.write(self.claude, 'b.txt', 'local\n')
        self.restore(self.claude)
        self.assertEqual((self.read(self.claude, 'a.txt'), self.read(self.claude, 'b.txt')), ('codex\n', 'local\n'))

    def test_secrets_gros_fichiers_et_depots_imbriques_sont_omis_et_nommes(self):
        self.write(self.codex, '.env', 'CLE=secret\n')
        self.write(self.codex, 'gros.bin', 'x' * 64)
        self.write(self.codex, 'ok.txt', 'ok\n')
        git(self.codex, 'init', '-q', 'imbrique')
        self.write(self.codex, 'imbrique/f', 'f\n')
        with mock.patch.object(photo, 'MAX_FILE_BYTES', 32):
            taken = self.take(self.codex)
        self.assertEqual({o['path']: o['reason'] for o in taken['omitted']},
                         {'.env': 'nom_sensible', 'gros.bin': 'trop_gros', 'imbrique/': 'depot_imbrique'})
        names = git(self.store(), 'ls-tree', '-r', '--name-only', taken['ref']).splitlines()
        self.assertEqual(names, ['.gitignore', 'a.txt', 'b.txt', 'ok.txt'])
        self.assertEqual(self.restore(self.claude)['omitted_count'], 3)

    def test_etat_identique_ne_cree_pas_de_photo(self):
        first = self.take(self.codex, 'debut')
        self.assertNotIn('unchanged', first)
        again = self.take(self.codex, 'fin')
        self.assertTrue(again['unchanged'])
        self.assertEqual((again['ref'], len(photo.photos(REPO, 7, self.base))), (first['ref'], 1))

    def test_photo_choisie(self):
        self.write(self.codex, 'a.txt', 'v1\n')
        old = self.take(self.codex, now=1000)
        self.write(self.codex, 'a.txt', 'v2\n')
        self.take(self.codex, now=2000)
        self.restore(self.claude, ref=old['ref'])
        self.assertEqual(self.read(self.claude, 'a.txt'), 'v1\n')
        with self.assertRaises(photo.PhotoRefused):
            self.restore(self.claude, ref='refs/reprise/issues/7/absente')

    def test_agent_au_travail_bloque_la_reprise(self):
        self.write(self.codex, 'a.txt', 'v1\n')
        self.take(self.codex)
        lock = os.path.join(take_mod.worktree_git_dir(self.claude)[0], photo.LOCK_NAME)
        with open(lock, 'a') as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(photo.PhotoRefused):
                self.restore(self.claude)

    def test_capture_ne_leve_jamais(self):
        view = photo.capture(os.path.join(self.root, 'absent'), 7, 'fin', repo=REPO, base=self.base)
        self.assertIn('photo impossible', view['error'])
        self.assertIn('error', photo.capture(self.codex, 7, 'fin'))  # origin local : projet GitHub inconnu

    def test_cli(self):
        self.write(self.codex, 'a.txt', 'v1\n')

        def run(*args):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = photo.main([*args, '--repo', REPO, '--store', self.base])
            return code, out.getvalue(), err.getvalue()
        codex, claude = os.path.join(self.root, 'codex'), os.path.join(self.root, 'claude')
        self.assertEqual(run('photos', '--workspace', codex)[:2], (0, 'Aucune photo.\n'))
        code, out, _ = run('photo', '--issue', '7', '--workspace', codex)
        self.assertEqual((code, 'Photo prise' in out), (0, True), out)
        code, out, _ = run('restore', '--issue', '7', '--workspace', claude, '--json')
        self.assertEqual((code, json.loads(out)['files']), (0, ['a.txt']))
        code, _, err = run('restore', '--issue', '8', '--workspace', claude)
        self.assertEqual((code, 'issues/8 absent' in err), (1, True), err)


if __name__ == '__main__':
    unittest.main()
