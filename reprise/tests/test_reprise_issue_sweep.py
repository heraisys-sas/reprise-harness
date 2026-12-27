# -*- coding: utf-8 -*-
"""Menage des dossiers d'issue et des photos : vrais depots git temporaires, aucun reseau."""
import fcntl
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import reprise_gh_pulls
import reprise_issue_photo as photo
import reprise_issue_sweep as sweep
import reprise_issue_take as take_mod
import reprise_issue_work as work
from test_reprise_issue_photo import REPO, PhotoTests as _Photo, git

DAY = sweep.DAY


class SweepTests(unittest.TestCase):
    write, read, workspace = _Photo.write, _Photo.read, _Photo.workspace

    def setUp(self):
        _Photo.setUp(self)
        self.work_path = os.path.join(self.root, 'gh-work.sqlite')
        for name in ('codex', 'claude'):  # nom de projet lu sur l'URL du remote, jamais contactee
            git(os.path.join(self.root, name), 'remote', 'set-url', 'origin', 'https://github.com/o/r.git')
        self.now = time.time()

    def mark(self, tree, **extra):
        path = os.path.join(take_mod.worktree_git_dir(tree)[0], take_mod.MARK_NAME)
        Path(path).write_text(json.dumps(dict({'at': self.now, 'issue': 7}, **extra)))

    def run_sweep(self, days, apply_changes=True):
        return sweep.sweep_folders([os.path.join(self.root, 'codex')], apply_changes, self.now + days * DAY,
                                   self.work_path, self.base)

    def row(self, state, lease_days, pull=None):
        with_store = work.WorkStore(self.work_path)
        with_store.db.execute(
            'INSERT INTO work_issues (repo, number, actor, harness, token_id, branch, worktree, state, pull, '
            'lease_until, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
            (REPO, 7, 'codex', 'codex', 't', 'codex/7', self.codex, state, pull,
             self.now + lease_days * DAY, self.now, self.now))
        with_store.db.commit()
        with_store.close()

    def test_dossier_preexistant_jamais_touche(self):
        self.write(self.codex, 'neuf.txt', 'x\n')
        self.assertEqual(self.run_sweep(400), [])
        self.assertTrue(os.path.isdir(self.codex))

    def test_dossier_inactif_photographie_puis_retire_et_recuperable(self):
        self.mark(self.codex)
        self.write(self.codex, 'neuf.txt', 'travail\n')
        self.assertEqual(self.run_sweep(13), [])
        (planned,) = self.run_sweep(15, apply_changes=False)
        self.assertEqual((planned['action'], os.path.isdir(self.codex)), ('remove', True))
        (item,) = self.run_sweep(15)
        self.assertEqual((item['action'], os.path.exists(self.codex)), ('removed', False), item)
        self.assertIn('codex/7', git(os.path.join(self.root, 'codex'), 'branch', '--list', 'codex/7'))
        photo.restore(self.claude, 7, repo=REPO, base=self.base)
        self.assertEqual(self.read(self.claude, 'neuf.txt'), 'travail\n')

    def test_ce_que_la_photo_ne_garde_pas_empeche_le_retrait(self):
        self.mark(self.codex)
        for name in ('.env', 'prive.pem'):
            with self.subTest(name=name):
                self.write(self.codex, name, 'secret\n')
                if name == 'prive.pem':  # ignore par Git : invisible pour la photo
                    self.write(self.codex, '.gitignore', 'build/\n*.pem\n')
                (item,) = self.run_sweep(15)
                self.assertEqual((item['action'], os.path.isdir(self.codex)), ('keep', True), item)
                self.assertIn(name, item['reason'])
                os.unlink(os.path.join(self.codex, name))

    def test_fichier_ou_dossier_ignore_non_sensible_empeche_le_retrait(self):
        """#746 : un ignore non sensible n'est ni photographie ni signale -> il interdit le retrait."""
        self.mark(self.codex)
        self.write(self.codex, '.gitignore', 'build/\n*.local\n')
        self.write(self.codex, 'essai.local', 'travail\n')
        self.write(self.codex, 'build/artefact.txt', 'x\n')
        (item,) = self.run_sweep(15)
        self.assertEqual((item['action'], os.path.isdir(self.codex)), ('keep', True), item)
        self.assertIn('essai.local', item['reason'])
        self.assertIn('build/', item['reason'])
        self.assertEqual(self.read(self.codex, 'essai.local'), 'travail\n')
        self.assertEqual(self.read(self.codex, 'build/artefact.txt'), 'x\n')

    def test_caches_et_dossiers_vides_ne_gardent_pas_le_dossier(self):
        self.mark(self.codex)
        self.write(self.codex, '.gitignore', 'build/\n__pycache__/\n.DS_Store\n')
        os.makedirs(os.path.join(self.codex, 'build', 'vide'))
        self.write(self.codex, 'outil/__pycache__/a.pyc', 'x\n')
        self.write(self.codex, '.pytest_cache/.gitignore', '*\n')  # pytest ignore son propre cache
        self.write(self.codex, '.pytest_cache/v/n', 'x\n')
        self.write(self.codex, '.DS_Store', 'x\n')
        (item,) = self.run_sweep(15)
        self.assertEqual((item['action'], os.path.exists(self.codex)), ('removed', False), item)

    def test_secret_dans_un_cache_empeche_le_retrait(self):
        self.mark(self.codex)
        self.write(self.codex, '.gitignore', '__pycache__/\n')
        self.write(self.codex, '__pycache__/.env', 'secret\n')
        (item,) = self.run_sweep(15)
        self.assertEqual((item['action'], os.path.isdir(self.codex)), ('keep', True), item)

    def test_fichier_ignore_apparu_pendant_la_photo_empeche_le_retrait(self):
        self.mark(self.codex)
        self.write(self.codex, '.gitignore', '*.local\n')
        real = photo.take

        def take(*args, **kwargs):
            result = real(*args, **kwargs)
            self.write(self.codex, 'essai.local', 'travail\n')
            return result

        with mock.patch.object(photo, 'take', take):
            (item,) = self.run_sweep(15)
        self.assertEqual(item['action'], 'keep', item)
        self.assertIn('essai.local', item['reason'])
        self.assertEqual(self.read(self.codex, 'essai.local'), 'travail\n')

    def test_agent_au_travail_ou_bail_en_cours(self):
        self.mark(self.codex)
        with open(os.path.join(take_mod.worktree_git_dir(self.codex)[0], photo.LOCK_NAME), 'a') as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual([i['action'] for i in self.run_sweep(15)], ['keep'])
        self.row(work.TAKEN, 20)
        self.assertEqual(self.run_sweep(15), [])
        self.assertTrue(os.path.isdir(self.codex))

    def test_pr_fusionnee_par_reprise_retiree_apres_un_jour(self):
        self.mark(self.codex)
        self.row(work.FINISHED, 1, pull=12)
        self.assertEqual(self.run_sweep(2), [])
        store = work.WorkStore(self.work_path)
        store.db.execute(next(s for s in reprise_gh_pulls.SCHEMA if 'gh_merges (' in s))
        store.db.execute("INSERT INTO gh_merges (repo, number, merge_sha, head_sha, actor, harness) "
                         "VALUES ('O/R', 12, 'm', 'h', 'operator', 'operator')")
        store.db.commit()
        store.close()
        self.assertEqual(self.run_sweep(0.5), [])
        self.assertEqual([i['action'] for i in self.run_sweep(2)], ['removed'])

    def test_dossier_de_revue_intact_retire_apres_un_jour_sinon_garde(self):
        head = git(self.codex, 'rev-parse', 'HEAD')
        self.mark(self.codex, review_head=head)
        self.write(self.codex, 'note.txt', 'x\n')
        self.assertEqual(self.run_sweep(2), [])
        os.unlink(os.path.join(self.codex, 'note.txt'))
        self.assertEqual([i['action'] for i in self.run_sweep(2)], ['removed'])

    def test_dossiers_reellement_crees_par_reprise(self):
        """Repere ecrit par reprise_issue_take (#740) : prise et revue creees sont menagees, reutilisation non."""
        clone = os.path.join(self.root, 'codex')
        git(clone, 'remote', 'set-url', 'origin', self.bare)
        common = take_mod.check_workspace(clone)[1]
        taken = take_mod.prepare_worktree(clone, common, 8, 'codex/8-x', 'dev')[0]
        review = take_mod.review_worktree(clone, 9, 'dev')[0]
        take_mod.prepare_worktree(clone, common, 7, 'codex/7', 'dev')  # existait deja : pas de repere
        git(clone, 'remote', 'set-url', 'origin', 'https://github.com/o/r.git')
        for tree in (taken, review):
            take_mod.pin_worktree(tree)
        self.assertEqual([(i['issue'], i['action']) for i in self.run_sweep(2)], [(9, 'removed')])
        self.assertEqual([(i['issue'], i['action']) for i in self.run_sweep(15)], [(8, 'removed')])
        self.assertTrue(os.path.isdir(self.codex))

    def test_expiration_garde_plus_longtemps_la_derniere_photo(self):
        refs = []
        for age in (100, 40, 35):
            self.write(self.codex, 'a.txt', 'v%d\n' % age)
            refs.append(photo.take(self.codex, 7, 'fin', repo=REPO, base=self.base, now=self.now - age * DAY)['ref'])
        self.assertEqual(sorted(sweep.expire_photos(False, self.now, self.base)), sorted(refs[:2]))
        self.assertEqual(len(photo.photos(REPO, 7, self.base)), 3)
        sweep.expire_photos(True, self.now, self.base)
        self.assertEqual([p['ref'] for p in photo.photos(REPO, 7, self.base)], refs[2:])
        sweep.expire_photos(True, self.now + 60 * DAY, self.base)
        self.assertEqual(photo.photos(REPO, 7, self.base), [])

    def test_retrait_repart_d_une_photo_fraiche(self):
        """Une photo ancienne du meme etat ne doit pas faire expirer aussitot le travail retire."""
        self.mark(self.codex)
        self.write(self.codex, 'neuf.txt', 'x\n')
        photo.take(self.codex, 7, 'fin', repo=REPO, base=self.base, now=self.now)
        self.run_sweep(89)
        sweep.expire_photos(True, self.now + 100 * DAY, self.base)
        self.assertEqual([p['phase'] for p in photo.photos(REPO, 7, self.base)], ['menage'])


if __name__ == '__main__':
    unittest.main()
