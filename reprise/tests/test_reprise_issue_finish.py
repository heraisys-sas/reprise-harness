# -*- coding: utf-8 -*-
"""Tests de la fin de travail (#299 L5) : depot git temporaire, faux origin bare,
GitHub simule (issue, PR, commentaires, labels) ; aucun reseau, aucun gh reel."""

import io
import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import reprise_gh
import reprise_gh_mcp
import reprise_gh_pulls
import reprise_issue_finish as finish_mod
import reprise_issue_save as save_mod
import reprise_issue_work as work
from test_reprise_gh_claim import TOKEN, _Resp
from test_reprise_issue_save import SaveBase
from test_reprise_issue_take import N, REPO, Crash, LinkedFake, git
from test_reprise_gh_mcp import _frame

SUMMARY = 'Ajoute la fin de travail.'
RELEASE_RE = re.compile(r'^<!-- agent-release: claude \d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z -->\n')


class FinishFake(LinkedFake):
    """LinkedFake + titre d'issue, PR (liste, creation) et commentaires de PR."""

    def __init__(self, bare, **kw):
        LinkedFake.__init__(self, bare, **kw)
        self.pulls = []
        self.pull_comments = {}
        self.fail_pull = 0

    def __call__(self, req, timeout=None):
        method, url = req.get_method(), req.full_url
        path = url.split('api.github.com', 1)[1]
        body = json.loads(req.data.decode('utf-8')) if req.data else None
        if method == 'GET' and path == '/repos/o/r/issues/299':
            self.calls.append((method, path, body))
            return _Resp({'node_id': 'I_kwDOissue299', 'title': 'Titre de l issue',
                          'labels': [{'name': x} for x in self.labels]})
        if path.startswith('/repos/o/r/pulls'):
            self.calls.append((method, path, body))
            if method == 'GET':
                query = dict(x.split('=', 1) for x in path.split('?', 1)[1].split('&'))
                return _Resp([p for p in self.pulls if 'o:' + p['head']['ref'] == query['head']
                              and p['base']['ref'] == query['base']])
            if method == 'POST' and path == '/repos/o/r/pulls':
                if self.fail_pull:
                    self.fail_pull -= 1
                    import urllib.error
                    raise urllib.error.HTTPError(url, 502, 'Bad Gateway', {}, io.BytesIO(b'{}'))
                number = 400 + len(self.pulls)
                pull = {'number': number, 'html_url': 'https://github.com/o/r/pull/%d' % number,
                        'head': {'ref': body['head']}, 'base': {'ref': body['base']}, 'title': body['title'],
                        'body': body['body']}
                self.pulls.append(pull)
                return _Resp(pull, 201)
        match = re.match(r'^/repos/o/r/issues/(\d+)/comments(\?per_page=100)?$', path)
        if match and match.group(1) != str(N):
            self.calls.append((method, path, body))
            number = int(match.group(1))
            if method == 'GET':
                return _Resp([{'body': x} for x in self.pull_comments.get(number, [])])
            self.pull_comments.setdefault(number, []).append(body['body'])
            return _Resp({'html_url': 'https://github.com/o/r/pull/%d#c1' % number}, 201)
        return LinkedFake.__call__(self, req, timeout)

    def posts(self, suffix):
        return [c for c in self.calls if c[0] == 'POST' and c[1].endswith(suffix)]


class FinishBase(SaveBase):
    def setUp(self):
        SaveBase.setUp(self)
        # #327 : la verification exigee par defaut est testee dans test_reprise_verify.
        patcher = mock.patch.object(finish_mod, 'REQUIRE_VERIFY_DEFAULT', False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.fake = FinishFake(self.bare, linked=list(self.fake.linked), labels=list(self.fake.labels),
                               comments=list(self.fake.comments))
        self.reviews = os.path.join(self.state, 'gh-reviews.sqlite')

    def saved(self, name='src/f.py', text='print(1)\n'):
        self.write(name, text)
        return self.save('travail')['commit']

    def finish(self, outcome='done', summary=SUMMARY, actor='claude', **extra):
        kwargs = dict(repo=REPO, store=self.store, registry_path=self.registry, policy_path=self.policy,
                      audit_path=self.audit, token_provider=lambda: TOKEN, reviews_path=self.reviews)
        kwargs.update(extra)
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.fake):
            return finish_mod.finish(actor, summary, outcome, self.token(actor), self.ws, **kwargs)

    def state_of(self):
        return self.store.issue(REPO, N)['state']

    def refused(self, exc_type, text, outcome='done', **extra):
        before = len(self.fake.writes())
        remote = self.remote()
        with self.assertRaises(exc_type) as caught:
            self.finish(outcome, **extra)
        self.assertEqual(str(caught.exception), text)
        self.assertEqual(len(self.fake.writes()), before)  # aucune ecriture GitHub
        self.assertEqual(self.remote(), remote)              # rien de pousse
        self.assertEqual(self.state_of(), work.TAKEN)
        return caught.exception


class DoneTest(FinishBase):
    def test_done_nominal_pr_vers_dev(self):
        head = self.saved()
        with mock.patch.object(reprise_gh_pulls, 'merge') as merge:
            result = self.finish()
        merge.assert_not_called()
        self.assertEqual(result, {'pull': 400, 'html_url': 'https://github.com/o/r/pull/400',
                                  'review_requested': True, 'author_known': True})
        (created,) = self.fake.posts('/repos/o/r/pulls')
        payload = created[2]
        self.assertEqual((payload['base'], payload['head'], payload['title']),
                         ('dev', 'claude/299-travail', 'Titre de l issue'))
        self.assertEqual(payload['body'], SUMMARY + '\n\nCloses #299')
        (review,) = self.fake.pull_comments[400]
        self.assertTrue(review.startswith('<!-- reprise-review-request: claude %s -->' % head))
        self.assertIn('reprise_gh_review', review)
        self.assertEqual(sorted(self.fake.labels), ['agent:claude', 'work:active'])  # actif jusqu'a fusion
        self.assertFalse(any(c[0] == 'PUT' for c in self.fake.calls))           # jamais de fusion
        row = self.store.issue(REPO, N)
        self.assertEqual((row['state'], row['pull']), (work.FINISHED, 400))
        store = reprise_gh_pulls.ReviewStore(self.reviews)
        try:
            self.assertEqual(store.pull_author('o/r', 400), {'actor': 'claude', 'harness': 'claude'})
        finally:
            store.close()
        self.assertEqual(git(self.wt, 'status', '--porcelain'), '')
        self.assertNotIn(TOKEN, self.audit_text())
        self.assertIn('"finish": "done"', self.audit_text())

    def test_pr_deja_existante_renvoyee(self):
        self.saved()
        self.fake.pulls.append({'number': 42, 'html_url': 'https://github.com/o/r/pull/42',
                                'head': {'ref': 'claude/299-travail'}, 'base': {'ref': 'dev'}})
        result = self.finish()
        self.assertEqual((result['pull'], result['html_url']), (42, 'https://github.com/o/r/pull/42'))
        self.assertEqual(self.fake.posts('/repos/o/r/pulls'), [])
        self.assertEqual(len(self.fake.pull_comments[42]), 1)
        self.assertIs(result['author_known'], False)
        store = reprise_gh_pulls.ReviewStore(self.reviews)
        try:
            self.assertIsNone(store.pull_author('o/r', 42))  # auteur inconnu conserve
            policy = reprise_gh.load_policy(self.policy)
            verdict = reprise_gh_pulls.evaluate(reprise_gh.review_params(policy, 'default-pull-merge'),
                                                store.pull_author('o/r', 42), [])
            self.assertEqual((verdict['author_known'], verdict['required']), (False, 2))
        finally:
            store.close()

    def test_crash_apres_creation_pr_puis_rappel(self):
        self.saved()
        with mock.patch.object(reprise_gh, 'comment', side_effect=Crash()):
            with self.assertRaises(Crash):
                self.finish()
        self.assertEqual(self.state_of(), work.FINISH_PENDING)
        result = self.finish()
        self.assertEqual(result['pull'], 400)
        self.assertEqual(len(self.fake.posts('/repos/o/r/pulls')), 1)
        self.assertEqual(len(self.fake.pull_comments[400]), 1)
        self.assertEqual(self.state_of(), work.FINISHED)

    def test_conflit_avec_dev(self):
        self.saved('README', 'branche\n')
        other = os.path.join(self.root, 'autre')
        git(self.root, 'clone', '-q', '--branch', 'dev', self.bare, other)
        Path(other, 'README').write_text('dev\n')
        git(other, 'commit', '-q', '-am', 'dev avance')
        git(other, 'push', '-q', 'origin', 'dev')
        head = git(self.wt, 'rev-parse', 'HEAD')
        exc = self.refused(finish_mod.DevConflict, "dev a avancé et entre en conflit : demande à l'opérateur")
        self.assertEqual(self.fake.posts('/repos/o/r/pulls'), [])
        self.assertEqual(git(self.wt, 'rev-parse', 'HEAD'), head)
        self.assertEqual(git(self.wt, 'status', '--porcelain'), '')
        self.assertIn('README', exc.detail)
        self.assertIn('DevConflict', self.audit_text())

    def test_dev_avance_sans_conflit_accepte(self):
        self.saved()
        other = os.path.join(self.root, 'autre')
        git(self.root, 'clone', '-q', '--branch', 'dev', self.bare, other)
        Path(other, 'autre.txt').write_text('dev\n')
        git(other, 'add', 'autre.txt')
        git(other, 'commit', '-q', '-m', 'dev avance')
        git(other, 'push', '-q', 'origin', 'dev')
        self.assertEqual(self.finish()['pull'], 400)

    def test_branche_distante_modifiee(self):
        self.saved()
        human = os.path.join(self.root, 'humain')
        git(self.root, 'clone', '-q', '--branch', self.branch, self.bare, human)
        Path(human, 'h.txt').write_text('h\n')
        git(human, 'add', 'h.txt')
        git(human, 'commit', '-q', '-m', 'humain')
        git(human, 'push', '-q', 'origin', self.branch)
        self.refused(save_mod.BranchMoved, "la branche a été modifiée hors de Reprise : demande à l'opérateur")
        self.refused(save_mod.BranchMoved, "la branche a été modifiée hors de Reprise : demande à l'opérateur",
                     outcome='handoff')

    def test_changements_non_enregistres(self):
        self.saved()
        calls = len(self.fake.calls)
        self.write('src/g.py', 'x\n')
        self.refused(finish_mod.UnsavedChanges, "enregistre d'abord avec reprise_issue_save")
        os.remove(os.path.join(self.wt, 'src/g.py'))
        Path(self.wt, 'README').write_text('modifie\n')
        self.refused(finish_mod.UnsavedChanges, "enregistre d'abord avec reprise_issue_save", outcome='handoff')
        git(self.wt, 'commit', '-q', '-am', 'local non pousse')
        self.refused(finish_mod.UnsavedChanges, "enregistre d'abord avec reprise_issue_save")
        self.assertEqual(len(self.fake.calls), calls)  # refus avant tout appel GitHub
        git(self.wt, 'reset', '-q', '--hard', 'HEAD~1')
        self.store.db.execute('UPDATE work_issues SET state=? WHERE repo=? AND number=?',
                              (work.SAVE_PENDING, REPO, N))
        with self.assertRaises(finish_mod.UnsavedChanges):
            self.finish()

    def test_rien_a_proposer(self):
        self.refused(finish_mod.NothingToPropose,
                     'aucun commit à proposer par rapport à dev : enregistre ton travail avec reprise_issue_save')

    def test_rejeu_meme_cle(self):
        self.saved()
        first = self.finish(idempotency_key='k1')
        calls = len(self.fake.calls)
        writes = len(self.fake.writes())
        with mock.patch.object(finish_mod, '_done', wraps=finish_mod._done) as done:
            again = self.finish(idempotency_key='k1')
        self.assertEqual(again, first)
        done.assert_not_called()
        self.assertEqual(len(self.fake.calls), calls)
        with self.assertRaises(work.IdempotencyConflict):
            self.finish(summary='autre resume', idempotency_key='k1')
        # Autre cle apres succes : resultat existant, aucune ecriture.
        self.assertEqual(self.finish(idempotency_key='k2'), first)
        self.assertEqual(len(self.fake.writes()), writes)
        with self.assertRaises(finish_mod.NoIssueTaken):
            self.finish('handoff')

    def test_crash_entre_finished_et_finish_op(self):
        self.saved()
        real = work.WorkStore.finish_op

        def crash(store, actor, key, state, *a, **kw):
            if state == 'succeeded':
                raise Crash()
            return real(store, actor, key, state, *a, **kw)

        with mock.patch.object(work.WorkStore, 'finish_op', crash):
            with self.assertRaises(Crash):
                self.finish()
        self.assertEqual(self.state_of(), work.FINISHED)
        writes = len(self.fake.writes())
        self.assertEqual(self.finish(), {'pull': 400, 'html_url': 'https://github.com/o/r/pull/400',
                                         'review_requested': True, 'author_known': True})
        self.assertEqual(len(self.fake.writes()), writes)

    def test_echec_github_transitoire_rejouable(self):
        self.saved()
        self.fake.fail_pull = 1
        with self.assertRaises(finish_mod.FinishGitHubFailed):
            self.finish(idempotency_key='k1')
        self.assertEqual(self.state_of(), work.TAKEN)
        self.assertEqual(self.finish(idempotency_key='k1')['pull'], 400)

    def test_base_main_impossible(self):
        self.saved()
        for base in ('main', 'Main', None):
            with self.subTest(base=base):
                with self.assertRaises(finish_mod.BaseRefused):
                    self.finish(base=base)
        self.assertEqual(self.fake.calls, [])  # refus avant toute E/S GitHub
        with mock.patch.object(reprise_gh_pulls, 'create_pull', wraps=reprise_gh_pulls.create_pull) as create:
            self.finish()
        self.assertEqual(create.call_args[0][4], 'dev')

    def test_resume_invalide(self):
        self.saved()
        for summary in ('', 'x' * 4001, 'a\x00b', 'jeton gh' + 'p_' + 'A1b2C3d4' * 5):
            with self.assertRaises(finish_mod.SummaryRefused):
                self.finish(summary=summary)
        with self.assertRaises(finish_mod.OutcomeRefused):
            self.finish(outcome='merge')


class HandoffTest(FinishBase):
    def test_handoff_nominal_puis_reprise_par_un_autre(self):
        head = self.saved()
        result = self.finish('handoff')
        self.assertEqual(result, {'released': True, 'branch': 'claude/299-travail', 'head_sha': head})
        checkpoint = self.fake.comments[-1]
        self.assertRegex(checkpoint, RELEASE_RE)
        self.assertIn(head, checkpoint)
        self.assertIn('claude/299-travail', checkpoint)
        self.assertIn(SUMMARY, checkpoint)
        self.assertEqual(self.fake.labels, ['work:available'])
        self.assertEqual(self.state_of(), work.HANDOFF)
        self.assertEqual(self.fake.posts('/repos/o/r/pulls'), [])
        # Rappel : rien de duplique (issue liberee).
        with self.assertRaises(finish_mod.NoIssueTaken):
            self.finish('handoff')
        # Reprise par un autre harness via take.
        taken = self.take(self.fake, actor='codex')
        self.assertEqual((taken['status'], taken['branch']), ('taken', 'claude/299-travail'))
        row = self.store.issue(REPO, N)
        self.assertEqual((row['actor'], row['harness'], row['state'], row['head_sha']),
                         ('codex', 'codex', work.TAKEN, head))
        self.assertEqual(sorted(self.fake.labels), ['agent:codex', 'work:active'])

    def test_handoff_crash_apres_commentaire_sans_doublon(self):
        self.saved()
        with mock.patch.object(reprise_gh, 'add_labels', side_effect=Crash()):
            with self.assertRaises(Crash):
                self.finish('handoff')
        comments = len(self.fake.comments)
        self.finish('handoff')
        self.assertEqual(len(self.fake.comments), comments)
        self.assertEqual(self.fake.labels, ['work:available'])


class FinishMcpTest(FinishBase):
    def server(self, **kw):
        return reprise_gh_mcp.GhServer(
            'claude', allow_write=kw.get('allow_write', True), policy_path=self.policy, audit_path=self.audit,
            token_provider=lambda: TOKEN, token=self.token() if kw.get('token', True) else None,
            registry_path=self.registry, reviews_path=self.reviews,
            workspace=self.ws if kw.get('workspace', True) else None, repo=REPO,
            work_path=os.path.join(self.state, 'gh-work.sqlite'))

    def frames(self, server, *frames):
        out = io.BytesIO()
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', self.fake):
            reprise_gh_mcp.serve(server, io.BytesIO(b''.join(frames)), out)
        return [json.loads(x) for x in out.getvalue().splitlines() if x.strip()]

    def tools(self, server):
        return {t['name']: t for t in self.frames(server, _frame(1, 'tools/list'))[0]['result']['tools']}

    def test_exposition(self):
        tool = self.tools(self.server())['reprise_issue_finish']
        props = tool['inputSchema']['properties']
        self.assertEqual(sorted(props), ['idempotency_key', 'number', 'outcome', 'summary'])
        self.assertEqual(props['summary']['maxLength'], 4000)
        self.assertEqual(props['outcome']['enum'], ['done', 'handoff'])
        for kw in ({'token': False}, {'allow_write': False}, {'workspace': False}):
            self.assertNotIn('reprise_issue_finish', self.tools(self.server(**kw)))

    def test_appel_et_refus(self):
        self.saved()
        replies = self.frames(
            self.server(),
            _frame(2, 'tools/call', {'name': 'reprise_issue_finish',
                                     'arguments': {'summary': 's', 'outcome': 'done', 'base': 'main'}}),
            _frame(3, 'tools/call', {'name': 'reprise_issue_finish',
                                     'arguments': {'summary': 's', 'outcome': 'merge'}}),
            _frame(4, 'tools/call', {'name': 'reprise_issue_finish',
                                     'arguments': {'summary': SUMMARY, 'outcome': 'done'}}))
        self.assertIn('Argument inconnu', replies[0]['result']['content'][0]['text'])
        self.assertTrue(replies[1]['result']['isError'])
        result = json.loads(replies[2]['result']['content'][0]['text'])
        self.assertEqual((result['pull'], result['review_requested']), (400, True))
        self.assertEqual(self.fake.posts('/repos/o/r/pulls')[0][2]['base'], 'dev')


class MultiIssueFinishTest(FinishBase):
    """#774 : finish cible par number, insensible a la casse du depot, NotOwner."""

    def _add_second_issue(self, number=300, actor='claude', branch='claude/300-autre', repo=REPO):
        import reprise_issue_take as take_mod
        wt2 = os.path.join(self.ws, take_mod.ISSUES_DIR, str(number))
        git(self.ws, 'worktree', 'add', '-q', '-b', branch, wt2, 'origin/dev')
        git(self.ws, 'push', '-q', 'origin', 'refs/heads/%s:refs/heads/%s' % (branch, branch))
        wt2 = os.path.realpath(wt2)
        take_mod.pin_worktree(wt2)
        head = git(wt2, 'rev-parse', 'HEAD')
        self.store.claim(repo, number, actor, actor)
        self.store.advance(repo, number, actor, work.TAKEN, branch=branch, worktree=wt2,
                           base_sha=head, head_sha=head)
        return wt2, head

    def test_deux_issues_actives_finish_et_casse_repo(self):
        self.saved()
        self._add_second_issue(300)
        with self.assertRaises(finish_mod.SeveralIssuesTaken) as caught:
            self.finish('done')
        self.assertIn('plusieurs issues prises', str(caught.exception))
        self.assertIn('#299', str(caught.exception))
        self.assertIn('#300', str(caught.exception))

        # Casse mixte sur repo acceptee par active_issue (LOWER(repo)=?).
        self.assertEqual(finish_mod.active_issue(self.store, 'claude', 'O/R', number=N)['number'], N)
        result = self.finish('done', number=N)
        self.assertEqual(result['pull'], 400)
        self.assertEqual(self.store.issue(REPO, N)['state'], work.FINISHED)
        self.assertEqual(self.store.issue(REPO, 300)['state'], work.TAKEN)

        # finished_result cible par number meme avec une deuxieme issue terminee.
        self.store.advance(REPO, 300, 'claude', work.FINISH_PENDING)
        self.store.advance(REPO, 300, 'claude', work.FINISHED, pull=401)
        rs = reprise_gh_pulls.ReviewStore(self.reviews)
        try:
            self.assertIsNone(finish_mod.finished_result(self.store, rs, 'claude', 'O/R'))
            self.assertEqual(finish_mod.finished_result(self.store, rs, 'claude', 'O/R', number=N)['pull'], 400)
            self.assertEqual(finish_mod.finished_result(self.store, rs, 'claude', 'O/R', number=300)['pull'], 401)
        finally:
            rs.close()

    def test_finish_wrong_actor_et_number_invalide(self):
        self._add_second_issue(300, actor='codex', branch='codex/300-autre')
        with self.assertRaises(work.NotOwner):
            self.finish('handoff', number=300)
        for bad in (True, 0, -2, '299', 2 ** 63):
            with self.subTest(bad=bad), self.assertRaises(work.WorkError):
                self.finish('handoff', number=bad)

    def test_finish_replay_casse_repo_et_claim_pending(self):
        self.saved()
        first = self.finish('done', idempotency_key='fk-casse', number=N)
        self.assertEqual(self.finish('done', idempotency_key='fk-casse', repo='O/R', number=N), first)
        self.store.claim(REPO, 301, 'claude', 'claude')
        with self.assertRaises(work.WorkError) as caught:
            finish_mod.active_issue(self.store, 'claude', REPO, number=301)
        self.assertIn('Prise déjà en cours', str(caught.exception))


if __name__ == '__main__':
    unittest.main()
