# -*- coding: utf-8 -*-
"""Tests de la prise d'issue (#299 L3) : depot git temporaire, faux origin (bare),
transport GitHub simule, registre de jetons reel ; aucun reseau, aucun gh reel."""

import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import reprise_gh
import reprise_gh_actors
import reprise_gh_mcp
import reprise_issue_take as take_mod
import reprise_issue_work as work
from test_reprise_gh_claim import TOKEN, FakeGitHub, _Resp

REPO = 'o/r'
N = 299
GIT_ENV = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1',
           'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid',
           'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid'}


class Crash(BaseException):
    """Interruption brutale simulee (non interceptee par take)."""


def git(cwd, *args):
    return subprocess.run(('git', '-c', 'commit.gpgsign=false', '-c', 'init.defaultBranch=dev') + args,
                          cwd=cwd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True).stdout.strip()


class LinkedFake(FakeGitHub):
    """createLinkedBranch cree aussi la branche dans le faux origin (comme GitHub)."""

    def __init__(self, bare, commits=(), **kw):
        FakeGitHub.__init__(self, **kw)
        self.bare = bare
        self.commits = set(commits)

    def __call__(self, req, timeout=None):
        prefix = 'https://api.github.com/repos/o/r/commits/'
        if req.get_method() == 'GET' and req.full_url.startswith(prefix):
            self.calls.append(('GET', req.full_url.split('api.github.com', 1)[1], None))
            if req.full_url[len(prefix):] not in self.commits:
                raise urllib.error.HTTPError(req.full_url, 422, 'Unprocessable', {},
                                             io.BytesIO(b'{"message":"No commit found for SHA"}'))
            return _Resp({'sha': req.full_url[len(prefix):]})
        response = FakeGitHub.__call__(self, req, timeout)
        body = json.loads(req.data.decode('utf-8')) if req.data else None
        if body and body.get('query') == reprise_gh.GRAPHQL_CREATE_LINKED_BRANCH:
            name = body['variables']['name']
            git(self.bare, 'update-ref', 'refs/heads/' + name, git(self.bare, 'rev-parse', 'dev'))
        return response

    def count(self, kind):
        if kind == 'link':
            return sum(1 for c in self.calls if c[1] == '/graphql'
                       and c[2]['query'] == reprise_gh.GRAPHQL_CREATE_LINKED_BRANCH)
        if kind == 'comment':
            return sum(1 for c in self.calls if c[0] == 'POST' and c[1].endswith('/comments'))
        if kind == 'labels':
            return sum(1 for c in self.calls if c[0] == 'POST' and c[1].endswith('/labels'))
        raise KeyError(kind)


class TakeBase(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, GIT_ENV)
        env.start()
        self.addCleanup(env.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = os.path.realpath(self.tmp.name)
        self.root = root
        self.state = os.path.join(root, 'state')
        os.mkdir(self.state, 0o700)
        self.policy = os.path.join(self.state, 'gh-policy.json')
        self.audit = os.path.join(self.state, 'gh-audit.jsonl')
        self.registry = os.path.join(self.state, 'gh-actors.sqlite')
        reprise_gh.save_policy(reprise_gh.default_policy(), self.policy)
        # Faux origin bare avec une branche dev, puis workspace clone.
        self.bare = os.path.join(root, 'origin.git')
        git(root, 'init', '--bare', '-q', self.bare)
        seed = os.path.join(root, 'seed')
        git(root, 'init', '-q', seed)
        Path(seed, 'README').write_text('x\n')
        git(seed, 'add', 'README')
        git(seed, 'commit', '-q', '-m', 'init')
        git(seed, 'push', '-q', self.bare, 'HEAD:refs/heads/dev')
        self.dev_sha = git(self.bare, 'rev-parse', 'dev')
        self.ws = os.path.join(root, 'ws')
        git(root, 'clone', '-q', '--branch', 'dev', self.bare, self.ws)
        self.store = work.WorkStore(os.path.join(self.state, 'gh-work.sqlite'))
        self.addCleanup(self.store.close)
        self.tokens = {}

    def token(self, actor='claude', harness=None):
        if actor not in self.tokens:
            registry = reprise_gh_actors.ActorRegistry(self.registry, repo_root=Path(__file__).parents[2])
            try:
                out = registry.issue(actor, harness or actor, os.path.join(self.state, 'jeton-' + actor))
            finally:
                registry.close()
            self.tokens[actor] = reprise_gh_actors.read_token_file(out['token_file'])
        return self.tokens[actor]

    def take(self, fake, actor='claude', **extra):
        kwargs = dict(repo=REPO, store=self.store, registry_path=self.registry, policy_path=self.policy,
                      audit_path=self.audit, token_provider=lambda: TOKEN)
        kwargs.update(extra)
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', fake):
            return take_mod.take(actor, N, self.token(actor), self.ws, **kwargs)

    def worktrees(self):
        out = git(self.ws, 'worktree', 'list', '--porcelain')
        return [l[len('worktree '):] for l in out.splitlines() if l.startswith('worktree ')]

    def audit_text(self):
        with open(self.audit, encoding='utf-8') as handle:
            return handle.read()

    def set_row(self, state, lease_until):
        self.store.db.execute('UPDATE work_issues SET state=?, lease_until=? WHERE repo=? AND number=?',
                              (state, lease_until, REPO, N))


class TakeTest(TakeBase):
    def test_prise_nominale(self):
        fake = LinkedFake(self.bare)
        result = self.take(fake)
        target = os.path.join(self.ws, 'issues', str(N))
        self.assertEqual(result, {'workdir': target, 'branch': 'claude/299-travail', 'status': 'taken'})
        self.assertEqual(git(target, 'rev-parse', '--abbrev-ref', 'HEAD'), 'claude/299-travail')
        self.assertEqual(git(target, 'rev-parse', 'HEAD'), self.dev_sha)
        row = self.store.issue(REPO, N)
        self.assertEqual((row['state'], row['harness'], row['base_sha'], row['worktree']),
                         (work.TAKEN, 'claude', self.dev_sha, target))
        self.assertEqual(sorted(fake.labels), ['agent:claude', 'work:active'])
        self.assertEqual((fake.count('link'), fake.count('comment')), (1, 1))
        self.assertIn('<!-- agent-claim: claude ', fake.comments[0])
        # issues/ jamais versionne depuis le workspace.
        self.assertEqual(git(self.ws, 'status', '--porcelain'), '')
        self.assertNotIn(TOKEN, self.audit_text())

    def test_rappel_idempotent(self):
        fake = LinkedFake(self.bare)
        first = self.take(fake)
        writes = len(fake.writes())
        again = self.take(fake)
        self.assertEqual(again, dict(first, status='already_yours'))
        self.assertEqual(len(fake.writes()), writes)
        self.assertEqual(len(self.worktrees()), 2)

    def test_branche_liee_existante_reutilisee(self):
        git(self.bare, 'update-ref', 'refs/heads/claude/299-ancienne', self.dev_sha)
        fake = LinkedFake(self.bare, linked=['claude/299-ancienne'])
        result = self.take(fake)
        self.assertEqual(result['branch'], 'claude/299-ancienne')
        self.assertEqual(fake.count('link'), 0)

    def test_prise_par_un_autre_bail_valide(self):
        self.store.claim(REPO, N, 'codex', 'codex')
        fake = LinkedFake(self.bare, labels=['agent:codex'])
        with self.assertRaises(work.IssueTaken) as caught:
            self.take(fake)
        self.assertEqual(str(caught.exception), 'issue déjà prise par codex')
        self.assertEqual(fake.calls, [])
        self.assertFalse(os.path.exists(os.path.join(self.ws, 'issues', str(N))))

    def test_label_etranger_non_conforme_non_recopie(self):
        fake = LinkedFake(self.bare, labels=['agent:x y<script>'])
        with self.assertRaises(work.IssueTaken) as caught:
            self.take(fake)
        self.assertEqual(str(caught.exception), 'issue déjà prise par un autre agent')

    def test_label_du_harness_appelant_adopte(self):
        fake = LinkedFake(self.bare, labels=['agent:claude'])
        self.assertEqual(self.take(fake)['status'], 'taken')
        self.assertEqual(self.store.issue(REPO, N)['actor'], 'claude')

    def test_marqueur_etranger_perime_reprise_tracee(self):
        old = reprise_gh.claim_marker('codex', 'codex/299-x', now=time.time() - 25 * 3600)
        fake = LinkedFake(self.bare, labels=['agent:codex', 'work:active'], comments=[old])
        self.assertEqual(self.take(fake)['status'], 'taken')
        self.assertNotIn('agent:codex', fake.labels)
        self.assertIn('réservation périmée de codex', fake.comments[-1])
        self.assertIn('stale_takeover', self.audit_text())

    def test_marqueur_etranger_recent_refuse(self):
        recent = reprise_gh.claim_marker('codex', 'codex/299-x', now=time.time() - 3600)
        fake = LinkedFake(self.bare, labels=['agent:codex'], comments=[recent])
        with self.assertRaises(work.IssueTaken) as caught:
            self.take(fake)
        self.assertEqual(str(caught.exception), 'issue déjà prise par codex')
        self.assertEqual(fake.writes(), [])

    def commit_checks(self, fake):
        return [c[1] for c in fake.calls if '/commits/' in c[1]]

    def test_marqueur_recent_commit_absent_refus_non_prouve(self):
        recent = reprise_gh.claim_marker('codex', 'codex/299-x', now=time.time() - 3600)
        fake = LinkedFake(self.bare, labels=['agent:codex'], comments=[recent + '\nCommité : `88853a7`.'])
        with self.assertRaises(take_mod.ClaimUnproven) as caught:
            self.take(fake)
        self.assertIsInstance(caught.exception, work.IssueTaken)
        self.assertIn('réservation non prouvée : commit 88853a7 introuvable', str(caught.exception))
        self.assertEqual(fake.writes(), [])
        self.assertIn('unproven_sha', self.audit_text())

    def test_marqueur_recent_commit_present_refus_classique(self):
        recent = reprise_gh.claim_marker('codex', 'codex/299-x', now=time.time() - 3600)
        fake = LinkedFake(self.bare, labels=['agent:codex'], commits=['88853a7'],
                          comments=[recent + '\nCommité : `88853a7`.'])
        with self.assertRaises(work.IssueTaken) as caught:
            self.take(fake)
        self.assertEqual(str(caught.exception), 'issue déjà prise par codex')
        self.assertEqual(self.commit_checks(fake), ['/repos/o/r/commits/88853a7'])

    def test_marqueur_perime_commit_absent_signale_dans_la_reprise(self):
        old = reprise_gh.claim_marker('codex', 'codex/299-x', now=time.time() - 25 * 3600)
        fake = LinkedFake(self.bare, labels=['agent:codex'], comments=[old + '\nCommité : `88853a7`.'])
        self.assertEqual(self.take(fake)['status'], 'taken')
        self.assertIn('Commit annoncé introuvable sur le remote (travail non poussé) : `88853a7`',
                      fake.comments[-1])

    def test_marqueur_sans_sha_aucune_verification(self):
        recent = reprise_gh.claim_marker('codex', 'codex/299-x', now=time.time() - 3600)
        fake = LinkedFake(self.bare, labels=['agent:codex'], comments=[recent + '\nbase dev 617f161'])
        with self.assertRaises(work.IssueTaken):
            self.take(fake)
        self.assertEqual(self.commit_checks(fake), [])

    def test_label_d_un_autre_sans_registre_refuse(self):
        fake = LinkedFake(self.bare, labels=['agent:codex', 'work:active'])
        with self.assertRaises(work.IssueTaken) as caught:
            self.take(fake)
        self.assertEqual(str(caught.exception), 'issue déjà prise par codex')
        self.assertEqual(fake.writes(), [])
        self.assertEqual(self.store.issue(REPO, N)['state'], work.RELEASED)
        # Liberation cote GitHub : la prise suivante passe.
        fake.labels = []
        self.assertEqual(self.take(fake)['status'], 'taken')

    def test_bail_expire_reprise_avec_takeover(self):
        self.store.claim(REPO, N, 'codex', 'codex')
        self.set_row(work.TAKEN, time.time() - 10)
        fake = LinkedFake(self.bare, labels=['agent:codex', 'work:active'])
        self.assertEqual(self.take(fake)['status'], 'taken')
        self.assertEqual(sorted(fake.labels), ['agent:claude', 'work:active'])
        self.assertEqual(self.store.issue(REPO, N)['actor'], 'claude')

    def test_handoff_vaut_liberation(self):
        self.store.claim(REPO, N, 'codex', 'codex')
        self.set_row(work.HANDOFF, time.time() + 3600)
        git(self.bare, 'update-ref', 'refs/heads/codex/299-suite', self.dev_sha)
        fake = LinkedFake(self.bare, labels=['agent:codex', 'work:available'], linked=['codex/299-suite'])
        result = self.take(fake)
        # Branche liee du harness precedent reprise telle quelle.
        self.assertEqual((result['status'], result['branch']), ('taken', 'codex/299-suite'))
        self.assertNotIn('agent:codex', fake.labels)

    def test_rejeu_claim_pending_conserve_takeover_apres_echec_github(self):
        old = reprise_gh.claim_marker('codex', 'codex/299-x', now=time.time() - 25 * 3600)
        fake = LinkedFake(self.bare, labels=['agent:codex', 'work:active'], comments=[old])
        real_claim = reprise_gh.claim_issue
        seen_takeovers = []

        def claim_once_fails(*args, **kwargs):
            seen_takeovers.append(kwargs.get('takeover'))
            if len(seen_takeovers) == 1:
                raise reprise_gh.GhError('502 Bad Gateway')
            return real_claim(*args, **kwargs)

        with mock.patch.object(reprise_gh, 'claim_issue', side_effect=claim_once_fails):
            with self.assertRaises(take_mod.GitHubFailed):
                self.take(fake)
            self.assertEqual(self.store.issue(REPO, N)['state'], work.CLAIM_PENDING)
            result = self.take(fake)
        self.assertEqual(result['status'], 'taken')
        self.assertEqual(seen_takeovers, [True, True])
        self.assertNotIn('agent:codex', fake.labels)

    def test_crash_apres_claim_github_puis_rappel(self):
        fake = LinkedFake(self.bare)
        with mock.patch.object(take_mod, 'prepare_worktree', side_effect=Crash()):
            with self.assertRaises(Crash):
                self.take(fake)
        self.assertEqual(self.store.issue(REPO, N)['state'], work.CLAIM_PENDING)
        self.assertIn('agent:claude', fake.labels)
        result = self.take(fake)
        self.assertEqual(result['status'], 'taken')
        self.assertEqual((fake.count('link'), fake.count('comment'), fake.count('labels')), (1, 1, 1))
        self.assertEqual(len(self.worktrees()), 2)
        self.assertEqual(self.take(fake)['status'], 'already_yours')

    def test_crash_apres_worktree_avant_transition(self):
        fake = LinkedFake(self.bare)
        with mock.patch.object(work.WorkStore, 'advance', side_effect=Crash()):
            with self.assertRaises(Crash):
                self.take(fake)
        self.assertTrue(os.path.isdir(os.path.join(self.ws, 'issues', str(N))))
        result = self.take(fake)
        self.assertEqual(result['status'], 'taken')
        self.assertEqual(len(self.worktrees()), 2)
        self.assertEqual(fake.count('comment'), 1)

    def test_erreur_github_phrase_fixe_puis_reconciliation(self):
        fake = LinkedFake(self.bare)
        fake.fail_comment = 1
        with self.assertRaises(take_mod.GitHubFailed) as caught:
            self.take(fake)
        self.assertEqual(str(caught.exception), take_mod.GitHubFailed.message)
        self.assertIn('502', self.audit_text())
        self.assertEqual(self.take(fake)['status'], 'taken')
        self.assertEqual(len(fake.comments), 1)  # 2 POST : l'echec 502 puis le seul publie
        self.assertEqual(fake.count('link'), 1)

    def test_worktree_hors_zone_refuse(self):
        outside = os.path.join(self.root, 'ailleurs')
        os.mkdir(outside)
        os.symlink(outside, os.path.join(self.ws, 'issues'))
        fake = LinkedFake(self.bare)
        with self.assertRaises(take_mod.WorktreeRefused):
            self.take(fake)
        self.assertEqual(fake.calls, [])
        os.unlink(os.path.join(self.ws, 'issues'))
        os.mkdir(os.path.join(self.ws, 'issues'))
        os.symlink(outside, os.path.join(self.ws, 'issues', str(N)))
        with self.assertRaises(take_mod.WorktreeRefused):
            self.take(fake)
        self.assertEqual(os.listdir(outside), [])

    def test_dossier_de_revue_intact_remplace_par_la_prise(self):
        path, created, fetched = take_mod.review_worktree(self.ws, N, 'dev')
        self.assertEqual((created, fetched, take_mod.delegation_mark(path)), (True, True, self.dev_sha))
        fake = LinkedFake(self.bare)
        result = self.take(fake)
        self.assertEqual((result['status'], result['workdir']), ('taken', path))
        self.assertTrue(git(path, 'symbolic-ref', 'HEAD').startswith('refs/heads/'))
        self.assertIsNone(take_mod.delegation_mark(path))
        mark = json.loads(Path(take_mod.worktree_git_dir(path)[0], take_mod.MARK_NAME).read_text())
        self.assertEqual((set(mark), mark['issue']), ({'at', 'issue'}, N))
        with self.assertRaises(take_mod.WorktreeRefused):  # dossier de l'agent : jamais touche
            take_mod.review_worktree(self.ws, N, 'dev')
        self.assertFalse(take_mod.release_review_worktree(path))

    def test_fichier_ignore_garde_le_dossier_de_revue_sans_bloquer_la_prise(self):
        path = take_mod.review_worktree(self.ws, N, 'dev')[0]
        Path(self.ws, '.git', 'info', 'exclude').write_text('*.local\n__pycache__/\nissues/\n')
        note = Path(path, 'essai.local')
        note.write_text('travail\n')
        self.assertFalse(take_mod.release_review_worktree(path))
        self.assertEqual(note.read_text(), 'travail\n')
        self.assertEqual(self.take(LinkedFake(self.bare))['status'], 'taken')
        self.assertEqual(note.read_text(), 'travail\n')  # bascule sur la branche, sans recreer le dossier
        self.assertTrue(git(path, 'symbolic-ref', 'HEAD').startswith('refs/heads/'))
        self.assertIsNone(take_mod.delegation_mark(path))

    def test_nouvelle_tete_de_revue_garde_les_fichiers_ignores(self):
        path = take_mod.review_worktree(self.ws, N, 'dev')[0]
        Path(self.ws, '.git', 'info', 'exclude').write_text('*.local\nissues/\n')
        note = Path(path, 'essai.local')
        note.write_text('travail\n')
        seed = os.path.join(self.root, 'seed')
        Path(seed, 'neuf').write_text('n\n')
        git(seed, 'add', 'neuf')
        git(seed, 'commit', '-q', '-m', 'travail')
        git(seed, 'push', '-q', self.bare, 'HEAD:refs/heads/codex/%d-essai' % N)
        self.assertEqual(take_mod.review_worktree(self.ws, N, 'dev')[:2], (path, False))
        self.assertTrue(os.path.isfile(os.path.join(path, 'neuf')))
        self.assertEqual(take_mod.delegation_mark(path), git(path, 'rev-parse', 'HEAD'))
        self.assertEqual(note.read_text(), 'travail\n')

    def test_fichier_ignore_que_la_branche_suit_n_est_pas_ecrase(self):
        path = take_mod.review_worktree(self.ws, N, 'dev')[0]
        Path(self.ws, '.git', 'info', 'exclude').write_text('*.local\nissues/\n')
        note = Path(path, 'essai.local')
        note.write_text('travail\n')
        seed = os.path.join(self.root, 'seed')
        Path(seed, 'essai.local').write_text('suivi\n')
        git(seed, 'add', '-f', 'essai.local')
        git(seed, 'commit', '-q', '-m', 'travail')
        git(seed, 'push', '-q', self.bare, 'HEAD:refs/heads/codex/%d-essai' % N)
        with self.assertRaises(take_mod.WorktreeRefused):
            take_mod.review_worktree(self.ws, N, 'dev')
        self.assertEqual(note.read_text(), 'travail\n')

    def test_cache_ignore_ne_garde_pas_le_dossier_de_revue(self):
        path = take_mod.review_worktree(self.ws, N, 'dev')[0]
        Path(self.ws, '.git', 'info', 'exclude').write_text('__pycache__/\nissues/\n')
        Path(path, '__pycache__').mkdir()
        Path(path, '__pycache__', 'a.pyc').write_text('x')
        self.assertTrue(take_mod.release_review_worktree(path))
        self.assertFalse(os.path.exists(path))

    def test_dossier_de_revue_modifie_refuse_la_prise(self):
        path = take_mod.review_worktree(self.ws, N, 'dev')[0]
        Path(path, 'README').write_text('modifie\n')
        with self.assertRaises(take_mod.WorktreeRefused):
            self.take(LinkedFake(self.bare))
        self.assertEqual(Path(path, 'README').read_text(), 'modifie\n')

    def test_revue_d_une_branche_poussee_depuis_un_autre_clone(self):
        seed = os.path.join(self.root, 'seed')
        Path(seed, 'neuf').write_text('n\n')
        git(seed, 'add', 'neuf')
        git(seed, 'commit', '-q', '-m', 'travail')
        git(seed, 'push', '-q', self.bare, 'HEAD:refs/heads/codex/%d-essai' % N)
        path = take_mod.review_worktree(self.ws, N, 'dev')[0]
        self.assertTrue(os.path.isfile(os.path.join(path, 'neuf')))

    def test_dossier_occupe_refuse(self):
        os.makedirs(os.path.join(self.ws, 'issues', str(N)))
        fake = LinkedFake(self.bare)
        with self.assertRaises(take_mod.WorktreeRefused):
            self.take(fake)
        self.assertEqual(len(self.worktrees()), 1)

    def test_workspace_lien_symbolique_refuse(self):
        link = os.path.join(self.root, 'ws-lien')
        os.symlink(self.ws, link)
        with self.assertRaises(take_mod.WorkspaceRefused):
            take_mod.take('claude', N, self.token(), link, repo=REPO, store=self.store,
                          registry_path=self.registry)

    def test_jeton_invalide_ou_d_un_autre_acteur(self):
        with self.assertRaises(take_mod.AuthRefused):
            take_mod.take('claude', N, None, self.ws, repo=REPO, store=self.store, registry_path=self.registry)
        with self.assertRaises(take_mod.AuthRefused):
            take_mod.take('claude', N, self.token('codex'), self.ws, repo=REPO, store=self.store,
                          registry_path=self.registry)

    def test_harness_distinct_lu_dans_le_registre(self):
        self.token('bot1', harness='claude')
        fake = LinkedFake(self.bare)
        result = self.take(fake, actor='bot1')
        self.assertTrue(result['branch'].startswith('claude/'))
        self.assertIn('agent:claude', fake.labels)
        self.assertEqual(self.store.issue(REPO, N)['harness'], 'claude')


class TakePinTest(TakeBase):
    """#315 : empreinte du .git figee avant le passage taken ; echec -> prise annulee."""

    def test_pin_ecrit_avant_advance(self):
        seen = []
        real = work.WorkStore.advance

        def advance(store, *args, **kwargs):
            git_dir = take_mod.worktree_git_dir(kwargs['worktree'])[0]
            seen.append(take_mod.read_pin(git_dir))
            return real(store, *args, **kwargs)

        with mock.patch.object(work.WorkStore, 'advance', advance):
            result = self.take(LinkedFake(self.bare))
        self.assertEqual(result['status'], 'taken')
        self.assertEqual(sorted(seen[0]), ['git_file', 'inode'])

    def test_echec_d_epinglage_annule_la_prise(self):
        with mock.patch.object(take_mod, 'pin_worktree', side_effect=take_mod.WorktreeTampered()), \
                mock.patch.object(work.WorkStore, 'advance') as advance:
            with self.assertRaises(take_mod.WorktreeTampered):
                self.take(LinkedFake(self.bare))
        advance.assert_not_called()
        self.assertNotEqual(self.store.issue(REPO, N)['state'], work.TAKEN)


class LinkedWorkspaceTest(TakeBase):
    """Topologie reelle : workspaces = worktrees lies partageant un common dir."""

    def setUp(self):
        TakeBase.setUp(self)
        self.main = self.ws
        self.ws = os.path.join(self.root, 'ws-claude')
        git(self.main, 'worktree', 'add', '-q', '--detach', self.ws, 'origin/dev')

    def test_prise_nominale_depuis_worktree_lie(self):
        fake = LinkedFake(self.bare)
        result = self.take(fake)
        self.assertEqual(result['workdir'], os.path.join(self.ws, 'issues', str(N)))
        self.assertEqual(git(result['workdir'], 'rev-parse', 'HEAD'), self.dev_sha)
        self.assertEqual(git(self.ws, 'status', '--porcelain'), '')

    def test_handoff_branche_tenue_par_un_worktree_voisin(self):
        self.store.claim(REPO, N, 'codex', 'codex')
        self.set_row(work.HANDOFF, time.time() + 3600)
        git(self.bare, 'update-ref', 'refs/heads/codex/299-suite', self.dev_sha)
        git(self.main, 'fetch', '-q', 'origin')
        sibling = os.path.join(self.main, 'issues', str(N))
        git(self.main, 'worktree', 'add', '-q', '-b', 'codex/299-suite', sibling, 'origin/codex/299-suite')
        fake = LinkedFake(self.bare, labels=['agent:codex'], linked=['codex/299-suite'])
        with self.assertRaises(take_mod.BranchBusy):
            self.take(fake)
        self.assertEqual(self.store.issue(REPO, N)['state'], work.CLAIM_PENDING)
        self.assertIn(sibling, self.audit_text())
        # L'operateur retire le worktree voisin : le rappel reconcilie sans doublon.
        git(self.main, 'worktree', 'remove', sibling)
        self.assertEqual(self.take(fake)['status'], 'taken')
        self.assertEqual(len(fake.comments), 1)


def _frame(ident, method, params=None):
    message = {'jsonrpc': '2.0', 'id': ident, 'method': method}
    if params is not None:
        message['params'] = params
    return (json.dumps(message) + '\n').encode('utf-8')


class TakeMcpTest(TakeBase):
    def server(self, token=True, workspace=True, allow_write=True):
        return reprise_gh_mcp.GhServer(
            'claude', allow_write=allow_write, policy_path=self.policy, audit_path=self.audit, token_provider=lambda: TOKEN,
            token=self.token() if token else None, registry_path=self.registry,
            workspace=self.ws if workspace else None, repo=REPO,
            work_path=os.path.join(self.state, 'gh-work.sqlite'))

    def frames(self, server, *frames):
        out = io.BytesIO()
        reprise_gh_mcp.serve(server, io.BytesIO(b''.join(frames)), out)
        return [json.loads(x) for x in out.getvalue().splitlines() if x.strip()]

    def names(self, server):
        return [t['name'] for t in self.frames(server, _frame(1, 'tools/list'))[0]['result']['tools']]

    def test_jeton_absent_outil_non_expose(self):
        server = self.server(token=False)
        self.assertNotIn('reprise_issue_take', self.names(server))
        reply = self.frames(server, _frame(2, 'tools/call', {'name': 'reprise_issue_take',
                                                             'arguments': {'number': N}}))[0]
        self.assertTrue(reply['result']['isError'])
        self.assertNotIn('reprise_issue_take', self.names(self.server(workspace=False)))
        self.assertNotIn('reprise_issue_take', self.names(self.server(allow_write=False)))

    def test_outil_expose_et_appel(self):
        server = self.server()
        names = self.names(server)
        self.assertIn('reprise_issue_take', names)
        tool = [t for t in self.frames(server, _frame(1, 'tools/list'))[0]['result']['tools']
                if t['name'] == 'reprise_issue_take'][0]
        self.assertEqual(list(tool['inputSchema']['properties']), ['number'])
        fake = LinkedFake(self.bare)
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', fake):
            replies = self.frames(
                server,
                _frame(2, 'tools/call', {'name': 'reprise_issue_take', 'arguments': {'number': N}}),
                _frame(3, 'tools/call', {'name': 'reprise_issue_take',
                                         'arguments': {'number': N, 'harness': 'codex'}}),
                _frame(4, 'tools/call', {'name': 'reprise_issue_take',
                                         'arguments': {'number': N, 'workspace': '/tmp'}}))
        result = json.loads(replies[0]['result']['content'][0]['text'])
        self.assertEqual(result['status'], 'taken')
        self.assertEqual(result['workdir'], os.path.join(self.ws, 'issues', str(N)))
        for reply in replies[1:]:
            self.assertTrue(reply['result']['isError'])
            self.assertIn('Argument inconnu', reply['result']['content'][0]['text'])

    def test_refus_phrase_fixe_sans_detail_brut(self):
        server = self.server()
        fake = LinkedFake(self.bare)
        fake.fail_comment = 1
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', fake):
            reply = self.frames(server, _frame(2, 'tools/call', {'name': 'reprise_issue_take',
                                                                 'arguments': {'number': N}}))[0]
        self.assertTrue(reply['result']['isError'])
        self.assertEqual(reply['result']['content'][0]['text'], 'Erreur : %s' % take_mod.GitHubFailed.message)

    def test_revocation_sans_redemarrage(self):
        server = self.server()
        registry = reprise_gh_actors.ActorRegistry(self.registry, repo_root=Path(__file__).parents[2])
        try:
            registry.revoke('claude')
        finally:
            registry.close()
        fake = LinkedFake(self.bare)
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', fake):
            reply = self.frames(server, _frame(2, 'tools/call', {'name': 'reprise_issue_take',
                                                                 'arguments': {'number': N}}))[0]
        self.assertEqual(reply['result']['content'][0]['text'], 'Erreur : %s' % take_mod.AuthRefused.message)
        self.assertEqual(fake.calls, [])


class ChooseBranchTest(unittest.TestCase):
    def test_linked_branch_never_starts_with_a_dash(self):
        """Revue Meta AI : une branche liee « -x/N » ne devient jamais une option git."""
        issue = {'title': 'Sujet'}
        self.assertEqual(take_mod.choose_branch('claude', 7, issue, ['-f/7-x', '--upload-pack/7']), 'claude/7-sujet')
        self.assertEqual(take_mod.choose_branch('claude', 7, issue, ['codex/7-x']), 'codex/7-x')


if __name__ == '__main__':
    unittest.main()
