# -*- coding: utf-8 -*-
"""Tests du nettoyage (#299 L6) : depot git temporaire, faux origin bare, GitHub
simule ; aucun reseau, aucun gh reel."""

import io
import os
import re
import shutil
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import reprise_gh
import reprise_issue_gc as gc_mod
import reprise_issue_work as work
from test_reprise_gh_claim import TOKEN
from test_reprise_issue_finish import FinishBase, FinishFake
from test_reprise_gh_claim import _Resp
from test_reprise_issue_take import N, REPO, git

RELEASE_RE = re.compile(r'^<!-- agent-release: reprise \d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z -->\n')
LATER = 3 * 24 * 3600


class GcFake(FinishFake):
    """FinishFake + lecture d'une PR (merged, head, base)."""

    def __init__(self, bare, **kw):
        FinishFake.__init__(self, bare, **kw)
        self.merged = set()
        self.closed = set()

    def __call__(self, req, timeout=None):
        path = req.full_url.split('api.github.com', 1)[1]
        match = re.match(r'^/repos/o/r/pulls/(\d+)$', path)
        if req.get_method() == 'GET' and match:
            number = int(match.group(1))
            self.calls.append(('GET', path, None))
            (pull,) = [p for p in self.pulls if p['number'] == number]
            sha = git(self.bare, 'rev-parse', 'refs/heads/' + pull['head']['ref'])
            state = 'closed' if number in self.merged | self.closed else 'open'
            return _Resp({'number': number, 'merged': number in self.merged, 'state': state,
                          'head': {'ref': pull['head']['ref'], 'sha': sha}, 'base': pull['base']})
        return FinishFake.__call__(self, req, timeout)


class GcBase(FinishBase):
    def setUp(self):
        FinishBase.setUp(self)
        self.fake = GcFake(self.bare, linked=list(self.fake.linked), labels=list(self.fake.labels),
                           comments=list(self.fake.comments))
        self.work_path = os.path.join(self.state, 'gh-work.sqlite')

    def done(self):
        self.saved()
        self.finish()
        self.assertEqual(self.state_of(), work.FINISHED)

    def gc(self, apply_changes=False, now=None, **extra):
        kwargs = dict(repo=REPO, apply_changes=apply_changes, work_path=self.work_path, now=now,
                      policy_path=self.policy, audit_path=self.audit, token_provider=lambda: TOKEN,
                      auth='tty')
        kwargs.update(extra)
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.fake):
            return gc_mod.run(self.ws, **kwargs)

    def local_branch(self):
        return git(self.ws, 'branch', '--list', self.branch)

    def snapshot(self):
        rows = self.store.rows()
        return (len(self.fake.writes()), rows, git(self.ws, 'worktree', 'list', '--porcelain'),
                sorted(self.fake.labels), os.path.isdir(self.wt), self.local_branch(),
                os.path.exists(os.path.join(git(self.ws, 'rev-parse', '--path-format=absolute',
                                                '--git-common-dir'), work.LOCK_NAME)))


class MergedTest(GcBase):
    def test_pr_fusionnee_nettoyage_complet(self):
        self.done()
        self.fake.merged.add(400)
        remote = self.remote()
        dry = self.gc()
        (item,) = dry['merged']
        self.assertEqual((item['number'], item['pull'], item['problems']), (N, 400, []))
        self.assertTrue(os.path.isdir(self.wt))
        result = self.gc(apply_changes=True)
        self.assertEqual(result['merged'][0]['outcome'], 'nettoyee')
        self.assertFalse(os.path.exists(self.wt))
        self.assertEqual(self.local_branch(), '')
        self.assertEqual(self.remote(), remote)  # branche distante conservee
        self.assertEqual(self.fake.labels, [])
        self.assertEqual(self.state_of(), work.RELEASED)
        self.assertNotIn(self.wt, git(self.ws, 'worktree', 'list', '--porcelain'))
        self.assertFalse(any(c[0] == 'DELETE' and '/git/refs' in c[1] for c in self.fake.calls))
        again = self.gc(apply_changes=True)  # rejeu : plus rien
        self.assertEqual((again['merged'], again['expired']), ([], []))
        self.assertNotIn(TOKEN, self.audit_text())

    def test_reprise_apres_interruption_etat_merged(self):
        self.done()
        self.fake.merged.add(400)
        self.store.mark_merged(REPO, N, pull=400)
        result = self.gc(apply_changes=True)
        self.assertEqual(result['merged'][0]['outcome'], 'nettoyee')
        self.assertEqual(self.state_of(), work.RELEASED)

    def test_changements_non_enregistres_rien_supprime(self):
        self.done()
        self.fake.merged.add(400)
        self.write('brouillon.txt', 'non suivi\n')
        before = self.snapshot()
        result = self.gc(apply_changes=True)
        (item,) = result['merged']
        self.assertEqual(item['outcome'], 'bloquee')
        self.assertIn('changements_non_enregistres', item['problems'])
        self.assertEqual(self.snapshot()[:6], before[:6])
        self.assertEqual(self.state_of(), work.FINISHED)
        self.assertIn('bloquée', gc_mod.render(dict(result, mode='dry-run')))

    def test_fichier_ignore_par_git_rien_supprime(self):
        self.done()
        self.fake.merged.add(400)
        with open(os.path.join(self.ws, '.git', 'info', 'exclude'), 'a') as handle:
            handle.write('\n*.local\n')
        self.write('essai.local', 'travail\n')
        result = self.gc(apply_changes=True)
        (item,) = result['merged']
        self.assertEqual(item['outcome'], 'bloquee')
        self.assertIn('essai.local', item['problems'][0])
        self.assertTrue(os.path.isfile(os.path.join(self.wt, 'essai.local')))

    def test_commit_non_pousse_rien_supprime(self):
        self.done()
        self.fake.merged.add(400)
        self.write('src/g.py', 'print(2)\n')
        git(self.wt, 'add', '-A')
        git(self.wt, 'commit', '-q', '-m', 'local seulement')
        result = self.gc(apply_changes=True)
        self.assertEqual(result['merged'][0]['problems'], ['commits_non_enregistres'])
        self.assertTrue(os.path.isdir(self.wt))
        self.assertNotEqual(self.local_branch(), '')
        self.assertEqual(sorted(self.fake.labels), ['agent:claude', 'work:active'])

    def test_pr_ouverte_conservee_meme_bail_expire(self):
        self.done()
        result = self.gc(apply_changes=True, now=time.time() + LATER)
        self.assertEqual([x['number'] for x in result['waiting']], [N])
        self.assertEqual(result['expired'], [])
        self.assertEqual(self.state_of(), work.FINISHED)
        self.assertEqual(sorted(self.fake.labels), ['agent:claude', 'work:active'])


class ExpiredTest(GcBase):
    def test_bail_expire_libere_et_commente(self):
        later = time.time() + LATER
        result = self.gc(apply_changes=True, now=later)
        (item,) = result['expired']
        self.assertEqual((item['number'], item['cause'], item['outcome']), (N, 'bail', 'liberee'))
        bodies = [c[2]['body'] for c in self.fake.posts('/issues/%d/comments' % N)]
        released = [b for b in bodies if b.startswith('<!-- agent-release: reprise ')]
        self.assertEqual(len(released), 1)
        self.assertTrue(RELEASE_RE.match(released[0]))
        self.assertIn('motif : bail expiré', released[0])
        self.assertEqual(self.fake.labels, ['work:available'])
        self.assertEqual(self.state_of(), work.RELEASED)
        self.assertTrue(os.path.isdir(self.wt))  # worktree conserve, seulement liste
        again = self.gc(apply_changes=True, now=later)
        self.assertEqual(again['expired'], [])

    def test_commentaire_pas_double_apres_interruption(self):
        later = time.time() + LATER
        with mock.patch.object(work.WorkStore, 'release_expired', side_effect=OSError('crash')):
            first = self.gc(apply_changes=True, now=later)
        self.assertTrue(first['expired'][0]['outcome'].startswith('erreur'))
        self.fake.comments = [c[2]['body'] for c in self.fake.posts('/issues/%d/comments' % N)]
        self.gc(apply_changes=True, now=later)
        bodies = [c[2]['body'] for c in self.fake.posts('/issues/%d/comments' % N)]
        self.assertEqual(sum(1 for b in bodies if b.startswith('<!-- agent-release: reprise ')), 1)
        self.assertEqual(self.state_of(), work.RELEASED)

    def test_bail_courant_non_libere(self):
        result = self.gc(apply_changes=True)
        self.assertEqual(result['expired'], [])
        self.assertEqual(self.state_of(), work.TAKEN)

    def test_store_rows_et_release_expired(self):
        row = self.store.issue(REPO, N)
        self.assertEqual([r['number'] for r in self.store.rows([work.TAKEN])], [N])
        self.assertEqual(self.store.rows([work.FINISHED]), [])
        self.assertIsNone(self.store.release_expired(REPO, N, now=row['lease_until'] - 1))
        self.assertEqual(self.store.release_expired(REPO, N, now=row['lease_until'] + 1)['state'], work.RELEASED)
        self.assertIsNone(self.store.release_expired(REPO, N, now=row['lease_until'] + 1))


class DryRunTest(GcBase):
    def test_dry_run_n_ecrit_rien(self):
        self.done()
        self.fake.merged.add(400)
        missing = os.path.join(self.root, 'disparu')
        git(self.ws, 'worktree', 'add', '-q', '-b', 'x/disparu', missing, 'origin/dev')
        shutil.rmtree(missing)
        before, ncalls = self.snapshot(), len(self.fake.calls)
        result = self.gc(now=time.time() + LATER)
        self.assertEqual(result['mode'], 'dry-run')
        self.assertEqual(len(result['merged']), 1)
        self.assertEqual([o['kind'] for o in result['orphans']], ['absent'])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual({c[0] for c in self.fake.calls[ncalls:]}, {'GET'})  # lectures seules
        text = gc_mod.render(result)
        self.assertIn('à nettoyer', text)
        self.assertIn('prune proposé', text)
        self.assertIn("Dry-run : rien n'a été modifié", text)

    def test_dry_run_sans_registre_ne_cree_rien(self):
        absent = os.path.join(self.state, 'autre', 'gh-work.sqlite')
        result = self.gc(work_path=absent)
        self.assertEqual((result['merged'], result['expired']), ([], []))
        self.assertFalse(os.path.exists(os.path.dirname(absent)))

    def test_apply_sans_terminal_refuse(self):
        before = self.snapshot()
        with self.assertRaises(gc_mod.GcRefused):
            self.gc(apply_changes=True, auth='no_tty', now=time.time() + LATER)
        self.assertEqual(self.snapshot(), before)

    def test_cli(self):
        argv = ['gc', '--workspace', self.ws, '--repo', REPO, '--work-db', self.work_path,
                '--policy', self.policy, '--audit', self.audit]
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.fake), \
                mock.patch.object(reprise_gh, '_isatty', return_value=False), \
                mock.patch.object(reprise_gh, 'resolve_token', return_value=TOKEN), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(gc_mod.main(argv), 0)
            self.assertEqual(gc_mod.main(argv + ['--apply']), 1)
            self.assertEqual(gc_mod.main(['gc', '--workspace', 'relatif']), 2)
        self.assertIn('reprise work gc (dry-run)', out.getvalue())
        self.assertIn('terminal interactif', err.getvalue())
        self.assertEqual(self.state_of(), work.TAKEN)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            gc_mod.main(['gc', '--dry-run', '--apply'])

    def test_dry_run_lit_le_registre_en_lecture_seule_sans_workstore_rw(self):
        self.done()
        self.fake.merged.add(400)
        os.chmod(self.work_path, 0o444)
        self.addCleanup(os.chmod, self.work_path, 0o600)
        with mock.patch.object(work, 'WorkStore', side_effect=AssertionError('WorkStore RW interdit en dry-run')):
            result = self.gc(now=time.time() + LATER)
        self.assertEqual(result['mode'], 'dry-run')
        self.assertEqual(len(result['merged']), 1)


class OrphanTest(GcBase):
    def test_orphelins_listes_prune_et_sessions(self):
        session = os.path.join(self.root, 'claude-501', 'sess', 'scratchpad', 'wtX')
        git(self.ws, 'worktree', 'add', '-q', '-b', 'x/session', session, 'origin/dev')
        missing = os.path.join(self.root, 'disparu')
        git(self.ws, 'worktree', 'add', '-q', '-b', 'x/disparu', missing, 'origin/dev')
        shutil.rmtree(missing)
        stray = os.path.join(self.ws, 'issues', '77')
        git(self.ws, 'worktree', 'add', '-q', '-b', 'x/stray', stray, 'origin/dev')
        kinds = {o['path']: o['kind'] for o in self.gc()['orphans']}
        self.assertEqual(kinds, {session: 'session', missing: 'absent', stray: 'non_enregistre'})
        self.assertNotIn(self.wt, kinds)  # worktree de l'issue active : enregistre
        result = self.gc(apply_changes=True)
        self.assertEqual(result['prune'], 'applique')
        listed = git(self.ws, 'worktree', 'list', '--porcelain')
        self.assertNotIn(missing, listed)
        self.assertIn(session, listed)
        self.assertIn(stray, listed)
        self.assertTrue(os.path.isdir(session) and os.path.isdir(stray))
        # Worktree de session absent : prune global saute, rien retire.
        shutil.rmtree(session)
        result = self.gc(apply_changes=True)
        self.assertTrue(result['prune'].startswith('saute'))
        self.assertIn(session, git(self.ws, 'worktree', 'list', '--porcelain'))


class ListAndReleaseTest(GcBase):
    """#774 : reprise work list (lecture seule) et reprise work release (operateur, idempotent)."""

    def test_list_active_en_lecture_seule(self):
        with mock.patch.object(work, 'WorkStore', side_effect=AssertionError('RW interdit')):
            data = gc_mod.list_active(self.ws, repo=REPO, work_path=self.work_path, now=time.time())
        self.assertEqual(len(data['items']), 1)
        self.assertEqual((data['items'][0]['number'], data['items'][0]['state'], data['items'][0]['expired']),
                         (N, work.TAKEN, False))
        self.assertIn('#299', gc_mod.render_list(data))
        self.assertIn('claude/299-travail', gc_mod.render_list(data))

    def test_release_dry_run_puis_refus_sans_tty(self):
        self.write('sale.txt', 'brouillon\n')
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.fake):
            dry = gc_mod.release_issue(self.ws, N, repo=REPO, apply_changes=False,
                                       work_path=self.work_path, policy_path=self.policy,
                                       audit_path=self.audit, token_provider=lambda: TOKEN, auth='no_tty')
        self.assertEqual(dry['mode'], 'dry-run')
        self.assertTrue(dry['active_row'])
        self.assertTrue(dry['worktree_info']['dirty'])
        self.assertEqual(dry['labels_to_remove'], ['agent:claude', 'work:active'])
        self.assertEqual(self.state_of(), work.TAKEN)
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.fake):
            with self.assertRaises(gc_mod.GcRefused):
                gc_mod.release_issue(self.ws, N, repo=REPO, apply_changes=True,
                                     work_path=self.work_path, policy_path=self.policy,
                                     audit_path=self.audit, token_provider=lambda: TOKEN, auth='no_tty')
        self.assertEqual(self.state_of(), work.TAKEN)

    def test_release_apply_worktree_sale_preserve_et_idempotent(self):
        self.write('sale.txt', 'travail a garder\n')
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.fake):
            res = gc_mod.release_issue(self.ws, N, repo=REPO, apply_changes=True,
                                       target_state='blocked', reason='attente décision',
                                       work_path=self.work_path, policy_path=self.policy,
                                       audit_path=self.audit, token_provider=lambda: TOKEN, auth='tty')
        self.assertEqual(res['outcome'], 'liberee')
        self.assertTrue(res['comment_posted'])
        self.assertEqual(self.state_of(), work.RELEASED)
        self.assertEqual(self.fake.labels, ['work:blocked'])
        self.assertTrue(os.path.isfile(os.path.join(self.wt, 'sale.txt')))
        bodies = [c[2]['body'] for c in self.fake.posts('/issues/%d/comments' % N)]
        rel_comments = [b for b in bodies if b.startswith('<!-- agent-release: reprise ')]
        self.assertEqual(len(rel_comments), 1)
        self.assertIn('attente décision', rel_comments[0])
        self.assertIn('changements non enregistrés', rel_comments[0])
        self.assertIn('"op": "work.release"', self.audit_text())

        # Rejeu : plus rien a faire (idempotent).
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.fake):
            again = gc_mod.release_issue(self.ws, N, repo=REPO, apply_changes=True,
                                         target_state='blocked', reason='attente décision',
                                         work_path=self.work_path, policy_path=self.policy,
                                         audit_path=self.audit, token_provider=lambda: TOKEN, auth='tty')
        self.assertEqual(again['outcome'], 'deja_liberee')

    def test_release_nettoie_labels_residuels_sans_ligne_active(self):
        self.store.release(REPO, N)
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.fake):
            res = gc_mod.release_issue(self.ws, N, repo=REPO, apply_changes=True,
                                       target_state='available', work_path=self.work_path,
                                       policy_path=self.policy, audit_path=self.audit,
                                       token_provider=lambda: TOKEN, auth='tty')
        self.assertEqual(res['outcome'], 'liberee')
        self.assertEqual(self.fake.labels, ['work:available'])

    def test_release_pose_label_cible_meme_sans_ligne_ni_retrait(self):
        self.store.release(REPO, N)
        self.fake.labels = []
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.fake):
            res = gc_mod.release_issue(self.ws, N, repo=REPO, apply_changes=True,
                                       target_state='blocked', work_path=self.work_path,
                                       policy_path=self.policy, audit_path=self.audit,
                                       token_provider=lambda: TOKEN, auth='tty')
            again = gc_mod.release_issue(self.ws, N, repo=REPO, apply_changes=True,
                                         target_state='blocked', work_path=self.work_path,
                                         policy_path=self.policy, audit_path=self.audit,
                                         token_provider=lambda: TOKEN, auth='tty')
        self.assertEqual(res['outcome'], 'liberee')
        self.assertEqual(self.fake.labels, ['work:blocked'])
        self.assertEqual(again['outcome'], 'deja_liberee')

    def test_release_retire_tous_labels_agent_et_deduplique_par_etat(self):
        self.fake.labels = ['agent:claude', 'agent:codex', 'work:active']
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.fake):
            r1 = gc_mod.release_issue(self.ws, N, repo=REPO, apply_changes=True,
                                      target_state='available', reason='pause',
                                      work_path=self.work_path, policy_path=self.policy,
                                      audit_path=self.audit, token_provider=lambda: TOKEN, auth='tty')
            r2 = gc_mod.release_issue(self.ws, N, repo=REPO, apply_changes=True,
                                      target_state='blocked', reason='pause',
                                      work_path=self.work_path, policy_path=self.policy,
                                      audit_path=self.audit, token_provider=lambda: TOKEN, auth='tty')
        self.assertEqual(r1['outcome'], 'liberee')
        self.assertEqual(sorted(r1['labels_removed']), ['agent:claude', 'agent:codex', 'work:active'])
        self.assertTrue(r1['comment_posted'])
        self.assertEqual(r2['outcome'], 'liberee')
        self.assertTrue(r2['comment_posted'])
        self.assertEqual(self.fake.labels, ['work:blocked'])
        posts = [c[2]['body'] for c in self.fake.posts('/issues/%d/comments' % N)
                 if c[2]['body'].startswith('<!-- agent-release: reprise ')]
        self.assertEqual(len(posts), 2)
        self.assertIn('work:available', posts[0])
        self.assertIn('work:blocked', posts[1])

    def test_release_refuse_mauvais_workspace_et_motif_sensible(self):
        other_ws = os.path.join(self.root, 'autre-ws')
        self.store.db.execute('UPDATE work_issues SET worktree=? WHERE repo=? AND number=?',
                              (os.path.join(other_ws, 'issues', str(N)), REPO, N))
        self.store.db.commit()
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.fake):
            dry = gc_mod.release_issue(self.ws, N, repo=REPO, apply_changes=False,
                                       work_path=self.work_path, policy_path=self.policy,
                                       audit_path=self.audit, token_provider=lambda: TOKEN, auth='no_tty')
            self.assertTrue(dry['worktree_info']['mismatch'])
            self.assertNotIn(other_ws, gc_mod.render_release(dry))
            with self.assertRaises(gc_mod.GcRefused):
                gc_mod.release_issue(self.ws, N, repo=REPO, apply_changes=True,
                                     work_path=self.work_path, policy_path=self.policy,
                                     audit_path=self.audit, token_provider=lambda: TOKEN, auth='tty')
        self.assertEqual(self.state_of(), work.TAKEN)
        self.assertEqual(self.fake.posts('/issues/%d/comments' % N), [])

        for bad_reason in ('ligne1\nligne2', 'tok ' + 'ghp_' + 'a' * 36, 'voir /Users/alice/secret',
                           'bloqué:/Users/alice/p', '/users/alice/p', '/Volumes/Disque/x', '~/secret'):
            with self.subTest(bad=bad_reason), self.assertRaises(work.WorkError):
                gc_mod.release_issue(self.ws, N, repo=REPO, apply_changes=False, reason=bad_reason,
                                     work_path=self.work_path, policy_path=self.policy,
                                     audit_path=self.audit, token_provider=lambda: TOKEN, auth='no_tty')

    def test_gc_casse_repo_lease_none_marker_et_comments_pagines(self):
        # _worktree_info : head_sha absent avec HEAD local -> unpushed=True (avant suppression par gc).
        info = gc_mod._worktree_info(self.ws, N, {'head_sha': None})
        self.assertTrue(info['unpushed'])

        # _clean_merged / _release_expired respectent la casse stockee (row['repo']).
        self.done()
        self.store.db.execute('UPDATE work_issues SET repo=? WHERE repo=? AND number=?',
                              ('O/R', REPO, N))
        self.fake.merged.add(400)
        self.fake.labels = ['agent:claude', 'agent:codex', 'work:active']
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.fake):
            res = self.gc(apply_changes=True, repo=REPO.lower(), now=time.time() + LATER)
        self.assertEqual(res['merged'][0]['outcome'], 'nettoyee')
        self.assertEqual(self.store.issue('O/R', N)['state'], work.RELEASED)
        self.assertEqual(self.fake.labels, [])

        # Marker de liberation : distinct dans la meme seconde et stable en sans-registre.
        k1 = gc_mod._release_marker_key({'created_at': 1000.1}, 'work:available', 'r')
        k2 = gc_mod._release_marker_key({'created_at': 1000.2}, 'work:available', 'r')
        self.assertNotEqual(k1, k2)
        self.assertEqual(gc_mod._release_marker_key(None, 'work:available', 'r'),
                         gc_mod._release_marker_key(None, 'work:available', 'r'))

        # list_active supporte lease_until=None.
        fake_ro = mock.MagicMock()
        fake_ro.rows.return_value = [{'repo': REPO, 'number': 1, 'actor': 'a', 'harness': 'h',
                                      'state': work.TAKEN, 'branch': 'b', 'worktree': None,
                                      'pull': None, 'head_sha': None, 'lease_until': None}]
        with mock.patch.object(gc_mod, '_open_read_only', return_value=fake_ro):
            listed = gc_mod.list_active(self.ws, repo=REPO, work_path=self.work_path)
        self.assertFalse(listed['items'][0]['expired'])

        # _comments pagine au-dela de 100 commentaires.
        page1 = [{'body': 'c%d' % i} for i in range(100)]
        page2 = [{'body': 'dernier'}]
        with mock.patch.object(reprise_gh, 'request', side_effect=[(200, page1), (200, page2)]) as req:
            bodies = gc_mod._comments('operator', REPO, N, {})
        self.assertEqual(len(bodies), 101)
        self.assertEqual(bodies[-1], 'dernier')
        self.assertEqual(req.call_count, 2)

        # Table sans colonne connue -> [] sans sqlite3.Error.
        import sqlite3
        ro = gc_mod._ReadOnlyWorkStore(self.work_path)
        try:
            with mock.patch.object(ro, 'db') as fake_db:
                fake_db.execute.return_value = [(0, 'x')]
                self.assertEqual(ro.rows(), [])
                fake_db.execute.side_effect = [
                    [(0, 'repo'), (1, 'number')],
                    sqlite3.DatabaseError('page corrompue'),
                ]
                with self.assertRaises(work.StoreError):
                    ro.rows()
        finally:
            ro.close()

    def test_worktree_illisible_et_erreurs_sqlite(self):
        with mock.patch.object(gc_mod, '_git', side_effect=gc_mod.take_mod.WorktreeTampered()):
            info = gc_mod._worktree_info(self.ws, N, {'head_sha': 'abc'})
            self.assertFalse(info['readable'])
            self.assertTrue(info['dirty'])
            with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.fake):
                res = gc_mod.release_issue(self.ws, N, repo=REPO, apply_changes=True,
                                           work_path=self.work_path, policy_path=self.policy,
                                           audit_path=self.audit, token_provider=lambda: TOKEN, auth='tty')
        self.assertEqual(res['outcome'], 'liberee')
        bodies = [c[2]['body'] for c in self.fake.posts('/issues/%d/comments' % N)]
        self.assertIn('worktree illisible', bodies[-1])

        import sqlite3
        ro = gc_mod._ReadOnlyWorkStore(self.work_path)
        try:
            with mock.patch.object(ro, 'db') as fake_db:
                fake_db.execute.side_effect = sqlite3.DatabaseError('corrompu')
                with self.assertRaises(work.StoreError):
                    ro.rows()
        finally:
            ro.close()

        err = io.StringIO()
        with mock.patch.object(gc_mod, 'list_active', side_effect=sqlite3.DatabaseError('boom')), \
                redirect_stderr(err):
            code = gc_mod.main(['list', '--workspace', self.ws])
        self.assertEqual(code, 1)
        self.assertIn('Erreur', err.getvalue())


class DispatchTest(unittest.TestCase):
    def test_reprise_work_route_vers_gc(self):
        text = Path(__file__).parents[1].joinpath('reprise').read_text(encoding='utf-8')
        self.assertIn("sys.argv[1] == 'work'", text)
        self.assertIn('reprise_issue_gc.main(sys.argv[2:])', text)


if __name__ == '__main__':
    unittest.main()
