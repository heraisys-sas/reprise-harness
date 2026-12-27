# -*- coding: utf-8 -*-
"""Fin du travail sur issue par Reprise (#299, lot L5 « terminer »).

finish(actor, summary, outcome) agit sur l'unique issue de l'acteur en taken
(ou finish_pending : reprise apres interruption), sous operation_lock(common_dir) :

  begin_op -> taken -> finish_pending -> controles locaux (arbre propre,
  HEAD == head_sha) -> fetch + revalidation (branche distante == head_sha) ->
  - done    : fetch de dev, fusion d'essai LOCALE (git merge-tree : rien d'ecrit
              dans le worktree, rien de pousse) ; conflit -> refus. PR vers dev
              (base imposee, toute autre base refusee en dur) via
              reprise_gh_pulls.create_pull, ou PR ouverte existante renvoyee ;
              commentaire de demande de revue croisee sur la PR (marqueur
              reprise-review-request, jamais double). Labels inchanges
              (agent:* et work:active restent jusqu'a la fusion). -> finished.
              JAMAIS de fusion.
  - handoff : commentaire checkpoint sur l'issue (marqueur agent-release en
              1re ligne, branche, head_sha, resume), retrait de agent:<harness>
              et work:active, pose de work:available -> handoff (liberation :
              l'issue est reservable par tous via reprise_issue_take).
  -> finish_op.

Choix documentes :
- SAVE_PENDING (enregistrement interrompu) ou changements locaux (fichiers non
  commites, commit non pousse) -> « enregistre d'abord avec reprise_issue_save ».
- Idempotence : cle explicite (rejeu = resultat enregistre, aucun appel ; meme
  cle, autres arguments -> IdempotencyConflict) ou cle unique par appel ; chaque
  etape GitHub est relue avant ecriture (PR existante, marqueurs, labels), donc
  un rappel apres crash ne duplique rien. Echecs GitHub/git -> op 'unknown'
  (rejouable) ; refus deterministes -> op 'failed'.
- Toutes les operations GitHub passent par reprise_gh.request (politique v2 +
  audit) : read, pull.create, issue.comment, issue.label. Aucun gh en sous-processus.
- Une PR existante non creee par Reprise est renvoyee telle quelle : auteur
  inconnu conserve (min_reviewers_unknown_author), signale par author_known: false.
- Rappel de done sans issue active : resultat reconstruit depuis la ligne finished
  de l'acteur et son numero de PR (couvre un crash entre finished et finish_op).

Refus = phrases fixes (WorkError) ; le detail ne va que dans l'audit JSONL.
Convention du depot : compatible Python 3.9, zero dependance.
"""
import hashlib
import re
import subprocess
import time
import uuid

import reprise_gh
import reprise_gh_pulls
import reprise_issue_save as save_mod
import reprise_issue_take as take_mod
import reprise_issue_work as work

OP = 'issue.finish'
BASE = 'dev'
OUTCOMES = ('done', 'handoff')
MAX_SUMMARY_CHARS = 4000
MAX_TITLE_CHARS = 256
WORK_AVAILABLE = 'work:available'
_AUDIT_DETAIL = 300
_CONTROL_RE = re.compile(r'[\x00-\x08\x0b-\x1f\x7f]')


class NoIssueTaken(save_mod.NoIssueTaken):
    pass


class SeveralIssuesTaken(work.WorkError):
    message = ("plusieurs issues prises : termine ou libere les autres d'abord "
               "(reprise_issue_finish agit sur l'unique issue prise)")


class UnsavedChanges(work.WorkError):
    message = "enregistre d'abord avec reprise_issue_save"


class SummaryRefused(work.WorkError):
    message = 'Resume invalide : texte non vide de 4000 caracteres au plus, sans caractere de controle ni secret.'


class OutcomeRefused(work.WorkError):
    message = "outcome invalide : 'done' ou 'handoff'"


class BaseRefused(work.WorkError):
    message = "seule la base dev est admise : l'integration vers main releve de l'operateur"


class DevConflict(work.WorkError):
    message = "dev a avancé et entre en conflit : demande à l'opérateur"


class NothingToPropose(work.WorkError):
    message = 'aucun commit à proposer par rapport à dev : enregistre ton travail avec reprise_issue_save'


class PolicyRefused(work.WorkError):
    message = 'Fin de travail refusee par la politique Reprise.'


class FinishGitHubFailed(work.WorkError):
    message = 'Fin de travail interrompue cote GitHub : relance reprise_issue_finish.'


class FinishGitFailed(work.WorkError):
    message = 'Fin de travail interrompue cote git : relance reprise_issue_finish.'


class VerifyPending(work.WorkError):
    """#327 : verification full lancee par finish ; l'agent la suit puis rappelle finish."""

    def __init__(self, request_key):
        super(VerifyPending, self).__init__(
            "verify_pending : verification full lancee par Reprise (request_key %s) ; suis-la avec "
            "wait_result puis rappelle reprise_issue_finish." % request_key)
        self.request_key = request_key


class VerifyFailed(work.WorkError):
    """#327 : un verdict non passed existe deja pour l'arbre courant (pas de relance en boucle)."""

    def __init__(self, status, tests, failures=None):
        listed = ', '.join(tests[:3]) + (' ...' if len(tests) > 3 else '')
        super(VerifyFailed, self).__init__(
            "verify_failed : verdict full %s pour l'arbre enregistre (%s) ; corrige, enregistre avec "
            "reprise_issue_save puis rappelle reprise_issue_finish." % (status, listed or '%s echec(s)' % (failures or 0)))
        self.status = status


class VerifyBusy(work.WorkError):
    message = "verify_busy : verifications Reprise au plafond ; rappelle reprise_issue_finish plus tard."


class KeyFailed(work.WorkError):
    message = ("Cette cle d'idempotence correspond a une fin de travail refusee : "
               "corrige puis relance avec une nouvelle cle.")


_TRANSIENT = (FinishGitHubFailed, FinishGitFailed, save_mod.CredentialsMissing, work.OperationBusy)


# ------------------------------------------------------------------ controles

def check_summary(summary):
    if (not isinstance(summary, str) or not summary.strip() or len(summary) > MAX_SUMMARY_CHARS
            or _CONTROL_RE.search(summary) or save_mod.scan_line(summary)):
        raise SummaryRefused()
    return summary.strip()


def check_base(base):
    """Base imposee : dev. main (ou toute autre) refusee avant toute E/S."""
    if base != BASE:
        raise BaseRefused()
    return base


def active_issue(store, actor, repo, number=None):
    save_mod.check_number(number)
    if number is not None:
        rows = store.db.execute(
            'SELECT %s FROM work_issues WHERE LOWER(repo)=? AND number=? AND state IN (?, ?, ?) '
            'ORDER BY CASE WHEN actor=? THEN 0 ELSE 1 END, repo'
            % ', '.join(work._ISSUE_COLUMNS),
            (repo.lower(), number, work.TAKEN, work.SAVE_PENDING, work.FINISH_PENDING, actor)).fetchall()
        if not rows:
            other = store.db.execute(
                'SELECT actor, state FROM work_issues WHERE LOWER(repo)=? AND number=? AND state IN (?, ?, ?, ?) '
                'ORDER BY CASE WHEN actor=? THEN 0 ELSE 1 END, repo',
                (repo.lower(), number, work.CLAIM_PENDING, work.TAKEN,
                 work.SAVE_PENDING, work.FINISH_PENDING, actor)).fetchone()
            if other is not None and other[0] != actor:
                raise work.NotOwner()
            if other is not None and other[1] == work.CLAIM_PENDING:
                raise work.WorkError('Prise déjà en cours pour #%d : réessaie dans un instant.' % number)
            raise NoIssueTaken()
        row = work._row_dict(rows[0])
        if row['actor'] != actor:
            raise work.NotOwner()
        if row['state'] == work.SAVE_PENDING:
            raise UnsavedChanges()
        return row
    rows = store.db.execute(
        'SELECT %s FROM work_issues WHERE actor=? AND LOWER(repo)=? AND state IN (?, ?, ?) ORDER BY number'
        % ', '.join(work._ISSUE_COLUMNS),
        (actor, repo.lower(), work.TAKEN, work.SAVE_PENDING, work.FINISH_PENDING)).fetchall()
    if not rows:
        raise NoIssueTaken()
    if len(rows) > 1:
        raise save_mod.several_issues_error(SeveralIssuesTaken, [work._row_dict(r) for r in rows],
                                            'reprise_issue_finish')
    row = work._row_dict(rows[0])
    if row['state'] == work.SAVE_PENDING:
        raise UnsavedChanges()
    return row


def check_saved(worktree, head_sha):
    """Arbre propre (fichiers suivis et non suivis) et HEAD == head_sha (rien de non pousse)."""
    status = save_mod._git_raw(worktree, 'status', '--porcelain', '--untracked-files=all')
    if status.strip() or not head_sha or save_mod._rev(worktree, 'HEAD') != head_sha:
        raise UnsavedChanges()


def fetch_base(worktree, remote, auth):
    save_mod._git(worktree, 'fetch', '--no-tags', remote,
                  '+refs/heads/%s:refs/remotes/%s/%s' % (BASE, remote, BASE), env=auth.env)
    sha = save_mod._rev(worktree, 'refs/remotes/%s/%s' % (remote, BASE))
    if not sha:
        raise subprocess.CalledProcessError(1, ('git', 'fetch', BASE), '', 'base ref missing')
    return sha


def trial_merge(worktree, base_sha, head_sha):
    """Fusion d'essai locale (git merge-tree --write-tree) : aucun fichier ni ref modifie.
    Conflit (code 1) -> DevConflict ; autre echec git -> CalledProcessError."""
    code, out, err = save_mod._run(worktree, ('merge-tree', '--write-tree', '--name-only', '--no-messages',
                                              base_sha, head_sha))
    if code == 1:
        exc = DevConflict()
        exc.detail = 'merge-tree conflict: %s' % ' '.join(out.split()[1:6])
        raise exc
    if code != 0:
        raise subprocess.CalledProcessError(code, ('git', 'merge-tree'), out, err)


# ------------------------------------------------------------------ GitHub

def _gh(gh_kwargs):
    """kwargs de reprise_gh : policy_path, audit_path, token_provider, audit_extra, auth, token_id, registry_path."""
    return {k: gh_kwargs.get(k) for k in ('policy_path', 'audit_path', 'token_provider', 'audit_extra',
                                          'auth', 'token_id', 'registry_path')}


def _pulls_kwargs(gh_kwargs):
    kw = _gh(gh_kwargs)
    del kw['auth'], kw['token_id']  # portes par l'identite who
    return kw


def _check_policy(actor, repo, ops, gh_kwargs):
    policy = reprise_gh.load_policy(gh_kwargs.get('policy_path'),
                                    registry_path=gh_kwargs.get('registry_path'))
    for op in ops:
        decision, reason, _rule = reprise_gh.decide(policy, actor, op, repo, 'ok')
        if decision != 'allow':
            exc = PolicyRefused()
            exc.detail = '%s %s %s' % (op, decision, reason)
            raise exc


def find_pull(actor, repo, branch, gh_kwargs):
    """PR ouverte branche -> dev (None sinon)."""
    owner = repo.split('/')[0]
    _status, pulls = reprise_gh.request(
        actor, 'GET', '/repos/%s/pulls?head=%s:%s&base=%s&state=open&per_page=100' % (repo, owner, branch, BASE),
        op='read', repo=repo, **_gh(gh_kwargs))
    for pull in pulls if isinstance(pulls, list) else []:
        if not isinstance(pull, dict):
            continue
        head, base = pull.get('head') or {}, pull.get('base') or {}
        if head.get('ref') == branch and base.get('ref') == BASE and type(pull.get('number')) is int:
            return {'number': pull['number'], 'html_url': pull.get('html_url')}
    return None


def _comments(actor, repo, number, gh_kwargs):
    """Corps des commentaires (limite comme L2 : 100 premiers)."""
    _status, items = reprise_gh.request(actor, 'GET', '/repos/%s/issues/%d/comments?per_page=100' % (repo, number),
                                        op='read', repo=repo, **_gh(gh_kwargs))
    return [c.get('body') or '' for c in items if isinstance(c, dict)] if isinstance(items, list) else []


def review_marker(harness, head_sha):
    return '<!-- reprise-review-request: %s %s -->' % (harness, head_sha)


def release_marker(harness, now=None):
    stamp = time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(now))
    return '<!-- agent-release: %s %s -->' % (harness, stamp)


def _release_posted(bodies, harness, branch, head_sha):
    prefix = '<!-- agent-release: %s ' % harness
    return any(b.startswith(prefix) and head_sha in b and branch in b for b in bodies)


# ------------------------------------------------------------------ fin

def _audit(gh_kwargs, actor, path, status, error=None, **fields):
    extra = dict(gh_kwargs.get('audit_extra') or {})
    extra.update({'op': OP, 'auth': gh_kwargs.get('auth'), 'token_id': gh_kwargs.get('token_id')})
    extra.update(fields)
    reprise_gh.audit(gh_kwargs.get('audit_path') or reprise_gh.DEFAULT_AUDIT_PATH, actor, 'FINISH', path,
                     status, error=None if error is None else str(error)[:_AUDIT_DETAIL], extra=extra)


def _detail(exc):
    if isinstance(exc, subprocess.CalledProcessError):
        return '%s: %s' % (' '.join(str(x) for x in exc.cmd[:3]), (exc.stderr or '').strip())
    return getattr(exc, 'detail', None) or '%s: %s' % (type(exc).__name__, exc)


# #327 : outcome done exige par defaut un verdict reprise_verify full passed sur l'arbre enregistre.
REQUIRE_VERIFY_DEFAULT = True
VERIFY_LEVEL = 'full'


def finish(actor, summary, outcome, token, workspace, idempotency_key=None, repo=None, store=None,
           registry_path=None, reviews_path=None, review_store=None, remote='origin', base=BASE,
           now=None, require_verify=None, verify_state=None, number=None, **gh_kwargs):
    """Termine (done : PR vers dev) ou passe la main (handoff) sur l'issue prise par l'acteur du jeton.

    number (#774, decision operateur 27/12) : facultatif si une seule issue est active ;
    requis pour lever l'ambiguite quand l'acteur en detient plusieurs.

    Retour done -> {pull, html_url, review_requested} ; handoff -> {released, branch, head_sha}.
    gh_kwargs : policy_path, audit_path, token_provider, audit_extra.
    """
    save_mod.check_number(number)
    check_base(base)
    if outcome not in OUTCOMES:
        raise OutcomeRefused()
    summary = check_summary(summary)
    if idempotency_key is not None and (not isinstance(idempotency_key, str) or not idempotency_key
                                        or len(idempotency_key) > 200):
        raise work.WorkError("Cle d'idempotence invalide : texte non vide de 200 caracteres au plus.")
    token_id, harness = take_mod.identity(actor, token, registry_path)
    gh_kwargs = dict(gh_kwargs, auth='ok', token_id=token_id,
                     registry_path=gh_kwargs.get('registry_path') or registry_path)
    workspace, common_dir = take_mod.check_workspace(workspace)
    try:
        repo = reprise_gh.repo_slug(repo or take_mod.repo_from_workspace(workspace, remote) or '')
    except reprise_gh.GhError:
        raise take_mod.WorkspaceRefused() from None
    own_store = store is None
    store = store or work.WorkStore()
    own_reviews = review_store is None
    path = '/repos/%s/issues' % repo
    try:
        with work.operation_lock(common_dir):
            replay = _replay(store, actor, repo, summary, outcome, idempotency_key, now, number=number)
            if replay is not None:
                _audit(gh_kwargs, actor, path, 'ok', finish='replay', outcome=outcome)
                return replay
            if own_reviews:
                review_store = reprise_gh_pulls.ReviewStore(
                    reprise_gh_pulls.default_reviews_path(registry_path, reviews_path))
            try:
                row = active_issue(store, actor, repo, number=number)  # relue sous le verrou
            except NoIssueTaken:
                done = finished_result(store, review_store, actor, repo, number=number) if outcome == 'done' else None
                if done is None:
                    raise
                _audit(gh_kwargs, actor, path, 'ok', finish='already_finished', pull=done['pull'])
                return done
            path = '/repos/%s/issues/%d' % (repo, row['number'])
            verify = None
            if outcome == 'done' and (REQUIRE_VERIFY_DEFAULT if require_verify is None else require_verify):
                # Avant begin_op : un refus ne consomme pas la cle (rejouable apres verification).
                worktree = save_mod._check_worktree(workspace, row)
                check_saved(worktree, row['head_sha'])  # jamais de verification d'un arbre non enregistre
                verify = verify_gate(worktree, verify_state)
            result = _finish(store, review_store, actor, harness, token_id, repo, row, workspace, summary,
                             outcome, idempotency_key, remote, now, path, gh_kwargs)
            return dict(result, verify=verify) if verify and isinstance(result, dict) else result
    except work.WorkError as exc:
        _audit(gh_kwargs, actor, path, 'refused', error=_detail(exc), refusal=type(exc).__name__,
               outcome=outcome)
        raise
    finally:
        if own_reviews and review_store is not None:
            review_store.close()
        if own_store:
            store.close()


def verify_gate(worktree, verify_state=None):
    """#327 : 'passed', 'preexisting_failures' ou 'not_configured' ; sinon VerifyPending / VerifyFailed / VerifyBusy / VerifyRequired.

    Projet sans commande declaree : finish passe (verify: not_configured), sans bloquer un harness
    qui n'a pas l'outil. Commande declaree : verdict full du meme arbre en cache -> passed ou
    verify_failed ; sinon finish lance lui-meme la verification full (job reprise_verify) et refuse
    avec verify_pending et sa request_key (suivie par wait_result, puis nouvel appel de finish)."""
    import os.path
    import reprise_verify as rv
    from project_registry import ProjectRegistry
    try:
        state = verify_state or rv.default_state()
    except Exception:
        raise save_mod.VerifyRequired() from None
    if not os.path.isfile(os.path.join(str(state), 'projects.sqlite')):
        return 'not_configured'
    try:
        registry = ProjectRegistry(state, read_only=True)
    except Exception:
        raise save_mod.VerifyRequired() from None  # registre illisible : refus (fail-closed)
    try:
        try:
            project = rv.find_project(registry, worktree)
        except rv.VerifyRefused:
            return 'not_configured'
        if not project.get('verify'):
            return 'not_configured'
        try:
            result = rv.submit(state, worktree, {'project': project['id'], 'worktree': str(worktree),
                                                 'level': VERIFY_LEVEL},
                               harness='reprise_issue_finish', harness_source='finish', registry=registry)
        except (rv.VerifyRefused, OSError, subprocess.SubprocessError) as exc:
            error = save_mod.VerifyRequired()
            error.detail = 'verify refused: %s' % type(exc).__name__
            raise error from None
    finally:
        registry.close()
    if result.get('status') == 'admitted':
        raise VerifyPending(result['request_key'])
    if result.get('status') == 'busy':
        raise VerifyBusy()
    verdict = result.get('verdict') or {}
    if verdict.get('status') == 'passed':
        return 'passed'
    # 'failed' + 'preexisting' : verdicts en cache antérieurs au statut known_failures.
    if verdict.get('status') in ('known_failures', 'failed') and verdict.get('imputation') == 'preexisting':
        return 'preexisting_failures'  # déjà en échec sur la base : signalé dans le reçu, sans bloquer
    raise VerifyFailed(verdict.get('status'), list(verdict.get('failed_tests') or []),
                       len(verdict.get('failures') or []))


def finished_result(store, review_store, actor, repo, number=None):
    """Rappel de done apres succes (y compris crash entre finished et finish_op) : resultat
    reconstruit depuis la ligne finished de l'acteur (ciblee par number si fourni, #774)."""
    save_mod.check_number(number)
    if number is not None:
        rows = store.db.execute(
            'SELECT %s FROM work_issues WHERE actor=? AND LOWER(repo)=? AND number=? AND state=? AND pull IS NOT NULL'
            % ', '.join(work._ISSUE_COLUMNS), (actor, repo.lower(), number, work.FINISHED)).fetchall()
    else:
        rows = store.db.execute(
            'SELECT %s FROM work_issues WHERE actor=? AND LOWER(repo)=? AND state=? AND pull IS NOT NULL'
            % ', '.join(work._ISSUE_COLUMNS), (actor, repo.lower(), work.FINISHED)).fetchall()
    if len(rows) != 1:
        return None
    pull = work._row_dict(rows[0])['pull']
    author = review_store.pull_author(reprise_gh_pulls.canonical_repo(repo), pull)
    return {'pull': pull, 'html_url': 'https://github.com/%s/pull/%d' % (repo, pull), 'review_requested': True,
            'author_known': author is not None}


def _key(idempotency_key):
    if idempotency_key is None:
        return '%s:auto:%s' % (OP, uuid.uuid4().hex)
    return '%s:%s' % (OP, hashlib.sha256(idempotency_key.encode('utf-8')).hexdigest())


def _args(repo, number, outcome, summary):
    return {'repo': repo, 'number': number, 'outcome': outcome, 'summary': summary}


def _replay(store, actor, repo, summary, outcome, idempotency_key, now, number=None):
    """Rejeu d'une cle explicite deja reussie : resultat enregistre, meme si l'issue n'est plus
    active (finished/handoff). Autres arguments -> IdempotencyConflict (via begin_op)."""
    if idempotency_key is None:
        return None
    recorded = store.op(actor, _key(idempotency_key))
    if not recorded or recorded['op'] != OP or recorded['state'] != 'succeeded':
        return None
    target = recorded['number'] if number is None else number
    arg_repo = (recorded['repo'] if isinstance(recorded['repo'], str)
                and recorded['repo'].lower() == repo.lower() else repo)
    again = store.begin_op(actor, _key(idempotency_key), OP, _args(arg_repo, target, outcome, summary),
                           recorded['repo'], target, now=now)
    return again['result']


def _finish(store, review_store, actor, harness, token_id, repo, row, workspace, summary, outcome,
            idempotency_key, remote, now, path, gh_kwargs):
    number = row['number']
    store_repo = row['repo']
    key = _key(idempotency_key)
    recorded = store.begin_op(actor, key, OP, _args(repo, number, outcome, summary), store_repo, number, now=now)
    if recorded['status'] == 'succeeded':
        _audit(gh_kwargs, actor, path, 'ok', finish='replay', outcome=outcome)
        return recorded['result']
    if recorded['status'] == 'failed':
        raise KeyFailed()
    auth = None
    try:
        _check_policy(actor, repo, ('pull.create', 'issue.comment') if outcome == 'done'
                      else ('issue.comment', 'issue.label'), gh_kwargs)
        worktree = save_mod._check_worktree(workspace, row)
        check_saved(worktree, row['head_sha'])  # avant tout appel reseau
        if row['state'] == work.TAKEN:
            row = store.advance(store_repo, number, actor, work.FINISH_PENDING, now=now)
        auth = save_mod._GitAuth(save_mod.remote_url(worktree, remote), gh_kwargs.get('token_provider'))
        remote_sha = save_mod.fetch_branch(worktree, remote, row['branch'], auth)
        if remote_sha != row['head_sha']:
            exc = save_mod.BranchMoved()
            exc.detail = 'remote %s != head_sha %s' % (remote_sha, row['head_sha'])
            raise exc
        if outcome == 'done':
            result, fields = _done(review_store, actor, harness, token_id, repo, row, worktree, summary,
                                   remote, auth, gh_kwargs)
            to_state = work.FINISHED
        else:
            result, fields = _handoff(actor, harness, repo, row, summary, now, gh_kwargs)
            to_state = work.HANDOFF
    except work.WorkError as exc:
        _abort(store, actor, key, store_repo, number, now, exc)
        raise
    except reprise_gh.GhError as exc:
        _audit(gh_kwargs, actor, path, 'error', error=str(exc), step='github', outcome=outcome)
        _abort(store, actor, key, store_repo, number, now, FinishGitHubFailed())
        raise FinishGitHubFailed() from None
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        _audit(gh_kwargs, actor, path, 'error', error=_detail(exc), step='git', outcome=outcome)
        _abort(store, actor, key, store_repo, number, now, FinishGitFailed())
        raise FinishGitFailed() from None
    finally:
        if auth is not None:
            auth.close()
    store.advance(store_repo, number, actor, to_state, now=now, **fields)
    store.finish_op(actor, key, 'succeeded', result, now=now)
    _audit(gh_kwargs, actor, path, 'ok', finish=outcome, head_sha=row['head_sha'], **fields)
    return result


def _done(review_store, actor, harness, token_id, repo, row, worktree, summary, remote, auth, gh_kwargs):
    number, branch, head_sha = row['number'], row['branch'], row['head_sha']
    base_sha = fetch_base(worktree, remote, auth)
    if save_mod._is_ancestor(worktree, head_sha, base_sha):
        raise NothingToPropose()
    trial_merge(worktree, base_sha, head_sha)  # conflit -> refus, rien n'est pousse
    who = reprise_gh_pulls.identity(actor, harness, 'ok', token_id)
    pull = find_pull(actor, repo, branch, gh_kwargs)
    if pull is None:
        issue = reprise_gh.get_issue(actor, repo, number, **_gh(gh_kwargs))
        title = (issue.get('title') if isinstance(issue, dict) else None) or 'Issue #%d' % number
        body = '%s\n\nCloses #%d' % (summary, number)
        try:
            created = reprise_gh_pulls.create_pull(who, review_store, repo, branch, check_base(BASE),
                                                   title[:MAX_TITLE_CHARS], body, **_pulls_kwargs(gh_kwargs))
            pull = {'number': created['number'], 'html_url': created['html_url']}
        except reprise_gh.GhError as exc:
            if getattr(exc, 'status', None) != 422:
                raise
            pull = find_pull(actor, repo, branch, gh_kwargs)  # creee entre-temps (reponse perdue)
            if pull is None:
                raise
        if type(pull.get('number')) is not int:
            raise reprise_gh.GhError('PR : numero absent de la reponse GitHub')
    # PR existante non creee par Reprise : auteur inconnu conserve (regle min_reviewers_unknown_author).
    author_known = review_store.pull_author(reprise_gh_pulls.canonical_repo(repo), pull['number']) is not None
    marker = review_marker(harness, head_sha)
    if not any(marker in b for b in _comments(actor, repo, pull['number'], gh_kwargs)):
        text = ("%s\n**Demande de revue croisée** : PR ouverte par %s pour l'issue #%d sur `%s`.\n\n"
                "Relire depuis un autre harness avec `reprise_gh_review` (une revue par `reprise_delegate` n'est pas enregistrée) ; "
                "la fusion reste soumise à la règle de revue (`reprise_gh_merge`)."
                % (marker, harness, number, head_sha[:12]))
        reprise_gh.comment(actor, pull['number'], repo, text, **_gh(gh_kwargs))
    return ({'pull': pull['number'], 'html_url': pull.get('html_url'), 'review_requested': True,
             'author_known': author_known},
            {'pull': pull['number']})


def _handoff(actor, harness, repo, row, summary, now, gh_kwargs):
    number, branch, head_sha = row['number'], row['branch'], row['head_sha']
    kw = _gh(gh_kwargs)
    if not _release_posted(_comments(actor, repo, number, gh_kwargs), harness, branch, head_sha):
        text = ('%s\n**Passation** par %s : travail suspendu et libéré (reprenable avec `reprise_issue_take`).\n\n'
                '- Branche : `%s`\n- head_sha : `%s`\n\n%s'
                % (release_marker(harness, now), harness, branch, head_sha, summary))
        reprise_gh.comment(actor, number, repo, text, **kw)
    reprise_gh.remove_label(actor, repo, number, 'agent:%s' % harness, **kw)
    reprise_gh.remove_label(actor, repo, number, reprise_gh.WORK_ACTIVE, **kw)
    reprise_gh.add_labels(actor, repo, number, [WORK_AVAILABLE], **kw)
    return {'released': True, 'branch': branch, 'head_sha': head_sha}, {}


def _abort(store, actor, key, repo, number, now, exc):
    try:
        current = store.issue(repo, number)
        if current and current['state'] == work.FINISH_PENDING and current['actor'] == actor:
            store.fail(repo, number, actor, now=now)
    finally:
        recorded = store.op(actor, key)
        if isinstance(exc, _TRANSIENT) and recorded and recorded['state'] == 'unknown':
            return
        store.finish_op(actor, key, 'unknown' if isinstance(exc, _TRANSIENT) else 'failed',
                        {'refusal': type(exc).__name__}, now=now)
