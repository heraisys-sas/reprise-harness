"""PR, revue croisee, fusion et suivi CI du service gh Reprise (#270, lot 3).

Decisions operateur du 28/11 : chaque route est un harness distinct ; une PR
d'auteur inconnu exige 2 revues ; le contournement se demande depuis Reprise
(CLI operateur, terminal, motif) et se trace ; une CI rouge apres fusion ouvre
une issue (une seule par SHA).

#309 : avant le PUT, la base de la PR doit figurer dans `bases` de la regle
pull.merge (defaut `dev`) et la CI du head_sha revu doit etre verte ; refus
audites `base_not_allowed` / `ci_not_green`. Le contournement operateur
(terminal, motif) leve base et CI absente/rouge, jamais une CI en cours.

Le harness d'un acteur vient toujours du registre des jetons (reprise_gh_actors),
jamais d'un argument. Les registres `gh_pulls`, `gh_reviews` et `gh_merges`
vivent dans `gh-state.sqlite` (0600, dossier 0700, WAL ; ancien `gh-reviews.sqlite`
importe puis conserve), a cote du registre des acteurs : le pont MCP y ecrit sans
toucher aux empreintes de jetons.

L'approbation GitHub native est inutilisable (compte partage) : la preuve de
revue est le registre Reprise, sur le head_sha exact lu par Reprise, et la
fusion envoie ce sha a GitHub (`PUT .../merge` avec `sha`), qui refuse si le
head a bouge depuis.

Convention du depot : compatible Python 3.9, zero dependance.
"""
import json
import os
import re
import sqlite3
import stat
import time

import reprise_gh
import reprise_gh_actors
import reprise_gh_state
import sqlite_wal_kit

DEFAULT_REVIEWS_PATH = reprise_gh_state.DEFAULT_STATE_PATH
VERDICTS = ('approve', 'request_changes')
VERIFIED_DELEGATE_ACTOR = 'reprise-verified-delegate'
MERGE_METHODS = ('merge', 'squash', 'rebase')
MIN_OVERRIDE_REASON = 10
CI_LABEL = 'ci:red'
_SHA_RE = re.compile(r'^[0-9a-f]{40,64}$')
NONE_SWEEP_SECONDS = 7 * 24 * 3600   # CI `none` rebalayee 7 jours apres la fusion
REPORT_STALE_SECONDS = 10 * 60      # reservation failure_reporting reprise apres 10 min
_EXTRA_MERGE_COLUMNS = (('merged_at', 'REAL'), ('ci_reserved_at', 'REAL'), ('override_note', 'TEXT'))
_FAILED = ('failure', 'error', 'cancelled', 'timed_out')
_RERUNNABLE = ('cancelled', 'failure', 'timed_out')
# Codes HTTP ou GitHub n'a pas accepte la relance : la reservation est liberee.
_RERUN_REJECTED = (400, 401, 403, 404, 409, 422, 429)

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS gh_pulls (
        repo TEXT NOT NULL, number INTEGER NOT NULL, author_actor TEXT NOT NULL,
        author_harness TEXT NOT NULL, token_id TEXT, created_at REAL NOT NULL,
        PRIMARY KEY (repo, number))""",
    """CREATE TABLE IF NOT EXISTS gh_reviews (
        repo TEXT NOT NULL, number INTEGER NOT NULL, head_sha TEXT NOT NULL,
        reviewer_actor TEXT NOT NULL, reviewer_harness TEXT NOT NULL, token_id TEXT,
        verdict TEXT NOT NULL, ts REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS gh_merges (
        repo TEXT NOT NULL, number INTEGER NOT NULL, merge_sha TEXT NOT NULL,
        head_sha TEXT NOT NULL, actor TEXT NOT NULL, harness TEXT NOT NULL,
        override_reason TEXT, ci_state TEXT, ci_checked_at REAL, ci_issue_number INTEGER,
        merged_at REAL, ci_reserved_at REAL, override_note TEXT, PRIMARY KEY (repo, merge_sha))""",
    """CREATE TABLE IF NOT EXISTS gh_merge_requests (
        repo TEXT NOT NULL, number INTEGER NOT NULL, head_sha TEXT NOT NULL,
        actor TEXT NOT NULL, harness TEXT NOT NULL, token_id TEXT,
        reason TEXT NOT NULL, ci_state TEXT, reviews_json TEXT,
        status TEXT NOT NULL, ts REAL NOT NULL, resolved_at REAL,
        resolved_by TEXT, merge_sha TEXT,
        PRIMARY KEY (repo, number, head_sha))""",
    # #764 : table additive ; la cle primaire porte le plafond d'une relance.
    """CREATE TABLE IF NOT EXISTS gh_ci_reruns (
        repo TEXT NOT NULL, head_sha TEXT NOT NULL, run_id INTEGER NOT NULL,
        number INTEGER NOT NULL, actor TEXT NOT NULL, token_id TEXT,
        state TEXT NOT NULL, http_status INTEGER, ts REAL NOT NULL,
        PRIMARY KEY (repo, head_sha, run_id))""",
    """CREATE TABLE IF NOT EXISTS gh_review_requests (
        task_id TEXT PRIMARY KEY, repo TEXT NOT NULL, number INTEGER NOT NULL,
        head_sha TEXT NOT NULL, harness TEXT NOT NULL, requested_by TEXT NOT NULL,
        status TEXT NOT NULL, ts REAL NOT NULL)""",
    # #804 : empreinte des revues croisees issues de reprise_delegate enregistrees par l'operateur.
    """CREATE TABLE IF NOT EXISTS gh_recorded_delegations (
        request_key TEXT PRIMARY KEY, repo TEXT NOT NULL, number INTEGER NOT NULL,
        head_sha TEXT NOT NULL, result_sha256 TEXT NOT NULL, reviewer_harness TEXT NOT NULL,
        verdict TEXT NOT NULL, recorded_by TEXT NOT NULL, ts REAL NOT NULL)""",
)


def canonical_repo(repo, pull=None):
    """Cle de registre : full_name GitHub (base.repo, sinon racine) en minuscules, sinon repo.lower().

    GitHub ignore la casse d'OWNER/REPO : sans cette cle, `O/r` contournait les
    revues et l'auteur enregistres sous `o/r` (revue #270).
    """
    full_name = None
    if isinstance(pull, dict):
        base_repo = (pull.get('base') or {}).get('repo') if isinstance(pull.get('base'), dict) else None
        full_name = (base_repo or {}).get('full_name') if isinstance(base_repo, dict) else None
        full_name = full_name or pull.get('full_name')
    if isinstance(full_name, str) and reprise_gh._REPO_RE.match(full_name):
        return full_name.lower()
    return repo.lower()


def default_reviews_path(registry_path=None, reviews_path=None):
    """Regle unique, pont et CLI : --reviews, sinon gh-state.sqlite frere de --registry, sinon defaut."""
    if reviews_path:
        return os.path.abspath(reviews_path)
    if registry_path:
        return os.path.join(os.path.dirname(os.path.abspath(registry_path)), reprise_gh_state.DEFAULT_STATE_FILENAME)
    return DEFAULT_REVIEWS_PATH


class ReviewStore(object):
    """Registres gh_pulls / gh_reviews / gh_merges (0600, dossier 0700)."""

    def __init__(self, path=None):
        self.path = os.path.abspath(path or DEFAULT_REVIEWS_PATH)
        try:
            reprise_gh_actors._private_dir(os.path.dirname(self.path))
        except reprise_gh_actors.ActorError as exc:
            raise reprise_gh.GhError(str(exc)) from None
        descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        try:
            mode = stat.S_IMODE(os.fstat(descriptor).st_mode)
        finally:
            os.close(descriptor)
        if mode & 0o077:
            raise reprise_gh.GhError('Le registre des revues gh doit etre prive (0600)')
        self.db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        sqlite_wal_kit.check_component_version(self.db, 'gh_reviews', 1)
        sqlite_wal_kit.enable_wal(self.db)
        for statement in SCHEMA:
            self.db.execute(statement)
        # Retrocompatible : registres crees avant ces colonnes.
        present = {row[1] for row in self.db.execute('PRAGMA table_info(gh_merges)')}
        for name, kind in _EXTRA_MERGE_COLUMNS:
            if name not in present:
                try:
                    self.db.execute('ALTER TABLE gh_merges ADD COLUMN %s %s' % (name, kind))
                except sqlite3.OperationalError as exc:
                    # Migration concurrente : un autre processus a deja ajoute la colonne.
                    if 'duplicate column' not in str(exc):
                        raise
        sqlite_wal_kit.ensure_schema_migrations(self.db, 'gh_reviews', 1)
        reprise_gh_state.migrate_legacy_tables(
            self.db, self.path, reprise_gh_state.LEGACY_REVIEWS_FILENAME,
            ('gh_pulls', 'gh_reviews', 'gh_merges', 'gh_merge_requests'),
        )

    def close(self):
        self.db.close()

    def record_pull(self, repo, number, actor, harness, token_id, now=None):
        self.db.execute('INSERT OR REPLACE INTO gh_pulls VALUES (?,?,?,?,?,?)',
                        (repo, number, actor, harness, token_id, time.time() if now is None else now))

    def pull_author(self, repo, number):
        row = self.db.execute('SELECT author_actor, author_harness FROM gh_pulls WHERE repo=? AND number=?',
                              (repo, number)).fetchone()
        return {'actor': row[0], 'harness': row[1]} if row else None

    def record_review(self, repo, number, head_sha, actor, harness, token_id, verdict, now=None):
        self.db.execute('INSERT INTO gh_reviews VALUES (?,?,?,?,?,?,?,?)',
                        (repo, number, head_sha, actor, harness, token_id, verdict,
                         time.time() if now is None else now))

    def reviews(self, repo, number, head_sha):
        rows = self.db.execute('SELECT reviewer_actor, reviewer_harness, verdict FROM gh_reviews '
                               'WHERE repo=? AND number=? AND head_sha=? ORDER BY ts',
                               (repo, number, head_sha)).fetchall()
        return [{'actor': r[0], 'harness': r[1], 'verdict': r[2]} for r in rows]

    def record_review_request(self, repo, number, head_sha, harness, task_id, requested_by, now=None):
        """Revue confiee a un harness sans client MCP (#663) ; statut sent."""
        self.db.execute('INSERT INTO gh_review_requests VALUES (?,?,?,?,?,?,?,?)',
                        (task_id, repo, number, head_sha, harness, requested_by, 'sent',
                         time.time() if now is None else now))

    def review_requests(self, repo, number, head_sha, status):
        rows = self.db.execute('SELECT task_id, ts FROM gh_review_requests WHERE repo=? AND number=? '
                               'AND head_sha=? AND status=? ORDER BY ts',
                               (repo, number, head_sha, status)).fetchall()
        return [{'task_id': r[0], 'ts': r[1]} for r in rows]

    def set_review_request(self, task_id, status):
        self.db.execute('UPDATE gh_review_requests SET status=? WHERE task_id=?', (status, task_id))

    def recorded_delegation(self, request_key):
        row = self.db.execute(
            'SELECT repo, number, head_sha, result_sha256, reviewer_harness, verdict, recorded_by, ts '
            'FROM gh_recorded_delegations WHERE request_key=?',
            (request_key,)).fetchone()
        if not row:
            return None
        return dict(zip(('repo', 'number', 'head_sha', 'result_sha256', 'reviewer_harness',
                         'verdict', 'recorded_by', 'ts'), row))

    def record_delegation(self, request_key, repo, number, head_sha, result_sha256,
                          reviewer_harness, verdict, recorded_by, now=None):
        self.db.execute('INSERT INTO gh_recorded_delegations VALUES (?,?,?,?,?,?,?,?,?)',
                        (request_key, repo, number, head_sha, result_sha256, reviewer_harness,
                         verdict, recorded_by, time.time() if now is None else now))

    def auto_review_cycles(self, repo, number):
        """Nombre de head_sha distincts ayant recu request_changes par revue auto Reprise."""
        row = self.db.execute(
            "SELECT COUNT(DISTINCT head_sha) FROM gh_reviews "
            "WHERE repo=? AND number=? AND reviewer_actor='reprise-auto-review' "
            "AND verdict='request_changes'",
            (repo, number)).fetchone()
        return int(row[0] or 0) if row else 0

    def record_merge(self, repo, number, merge_sha, head_sha, actor, harness, override_reason, now=None):
        self.db.execute('INSERT OR REPLACE INTO gh_merges (repo, number, merge_sha, head_sha, actor, harness, '
                        'override_reason, merged_at) VALUES (?,?,?,?,?,?,?,?)',
                        (repo, number, merge_sha, head_sha, actor, harness, override_reason,
                         time.time() if now is None else now))

    def merge_row(self, repo, merge_sha):
        row = self.db.execute('SELECT number, ci_state, ci_issue_number FROM gh_merges '
                              'WHERE repo=? AND merge_sha=?', (repo, merge_sha)).fetchone()
        return {'number': row[0], 'ci_state': row[1], 'ci_issue_number': row[2]} if row else None

    def set_ci(self, repo, merge_sha, state, issue_number=None, now=None):
        """Etat CI ; une reservation failure_reporting sans issue n'est liberee que par une CI
        verte (relance apres une interruption) ; pending la conserve (reponse perdue)."""
        self.db.execute("UPDATE gh_merges SET ci_state=?, ci_checked_at=?, "
                        "ci_issue_number=COALESCE(ci_issue_number, ?) WHERE repo=? AND merge_sha=? "
                        "AND (COALESCE(ci_state, '') != 'failure_reporting' OR ? IS NOT NULL OR ? = 'success')",
                        (state, time.time() if now is None else now, issue_number, repo, merge_sha,
                         issue_number, state))

    def reserve_report(self, repo, merge_sha, now=None):
        """Reservation atomique avant le POST de l'issue CI rouge ; False si deja prise."""
        now = time.time() if now is None else now
        cursor = self.db.execute(
            "UPDATE gh_merges SET ci_state='failure_reporting', ci_reserved_at=? "
            "WHERE repo=? AND merge_sha=? AND ci_issue_number IS NULL "
            "AND (COALESCE(ci_state, '') != 'failure_reporting' OR ci_reserved_at IS NULL "
            "OR ci_reserved_at < ?)", (now, repo, merge_sha, now - REPORT_STALE_SECONDS))
        return cursor.rowcount == 1

    def reserve_rerun(self, repo, head_sha, run_id, number, actor, token_id, now=None):
        """Reservation atomique avant le POST (#764) ; False si la relance est deja consommee."""
        try:
            self.db.execute('INSERT INTO gh_ci_reruns VALUES (?,?,?,?,?,?,?,?,?)',
                            (repo, head_sha, run_id, number, actor, token_id, 'pending', None,
                             time.time() if now is None else now))
        except sqlite3.IntegrityError:
            return False
        return True

    def set_rerun(self, repo, head_sha, run_id, state, http_status=None):
        self.db.execute('UPDATE gh_ci_reruns SET state=?, http_status=? '
                        'WHERE repo=? AND head_sha=? AND run_id=?',
                        (state, http_status, repo, head_sha, run_id))

    def release_rerun(self, repo, head_sha, run_id):
        """Libere une reservation dont GitHub a refuse le POST (jamais une issue incertaine)."""
        self.db.execute("DELETE FROM gh_ci_reruns WHERE repo=? AND head_sha=? AND run_id=? "
                        "AND state='pending'", (repo, head_sha, run_id))

    def set_override_note(self, repo, merge_sha, note):
        self.db.execute('UPDATE gh_merges SET override_note=? WHERE repo=? AND merge_sha=?',
                        (note, repo, merge_sha))

    def ci_candidates(self, repo=None, now=None):
        """Fusions a reprendre : pending ; failure sans issue ; none de moins de 7 jours ;
        reservation failure_reporting perimee (plus de 10 minutes)."""
        now = time.time() if now is None else now
        query = ("SELECT repo, number, merge_sha FROM gh_merges WHERE (ci_state='pending' "
                 "OR (ci_state='failure' AND ci_issue_number IS NULL) "
                 "OR (ci_state='none' AND merged_at >= ?) "
                 "OR (ci_state='failure_reporting' AND ci_issue_number IS NULL "
                 "AND (ci_reserved_at IS NULL OR ci_reserved_at < ?)))")
        params = [now - NONE_SWEEP_SECONDS, now - REPORT_STALE_SECONDS]
        if repo is not None:
            query += ' AND repo=?'
            params.append(repo.lower())
        rows = self.db.execute(query + ' ORDER BY merged_at', params).fetchall()
        return [{'repo': r[0], 'number': r[1], 'merge_sha': r[2]} for r in rows]


    def record_merge_request(self, repo, number, head_sha, actor, harness, token_id, reason, ci_state, reviews):
        with self.db:
            self.db.execute(
                'INSERT OR REPLACE INTO gh_merge_requests '
                '(repo, number, head_sha, actor, harness, token_id, reason, ci_state, reviews_json, status, ts) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (repo, int(number), head_sha, actor, harness, token_id, reason, ci_state,
                 json.dumps(reviews, ensure_ascii=False), 'pending', time.time()),
            )

    def get_merge_request(self, repo, number, head_sha):
        with self.db:
            row = self.db.execute(
                'SELECT repo, number, head_sha, actor, harness, reason, ci_state, status, ts, resolved_at, resolved_by, merge_sha '
                'FROM gh_merge_requests WHERE repo = ? AND number = ? AND head_sha = ?',
                (repo, int(number), head_sha),
            ).fetchone()
        if row is None:
            return None
        keys = ('repo', 'number', 'head_sha', 'actor', 'harness', 'reason', 'ci_state',
                'status', 'ts', 'resolved_at', 'resolved_by', 'merge_sha')
        return dict(zip(keys, row))

    def list_merge_requests(self, status='pending'):
        with self.db:
            if status is None:
                rows = self.db.execute(
                    'SELECT repo, number, head_sha, actor, harness, reason, ci_state, status, ts '
                    'FROM gh_merge_requests ORDER BY ts DESC'
                ).fetchall()
            else:
                rows = self.db.execute(
                    'SELECT repo, number, head_sha, actor, harness, reason, ci_state, status, ts '
                    'FROM gh_merge_requests WHERE status = ? ORDER BY ts DESC',
                    (status,),
                ).fetchall()
        keys = ('repo', 'number', 'head_sha', 'actor', 'harness', 'reason', 'ci_state', 'status', 'ts')
        return [dict(zip(keys, row)) for row in rows]

    def resolve_merge_request(self, repo, number, head_sha, status, resolved_by, merge_sha=None):
        with self.db:
            self.db.execute(
                'UPDATE gh_merge_requests SET status = ?, resolved_at = ?, resolved_by = ?, merge_sha = ? '
                'WHERE repo = ? AND number = ? AND head_sha = ?',
                (status, time.time(), resolved_by, merge_sha, repo, int(number), head_sha),
            )


def identity(actor, harness, auth, token_id):
    """Identite d'appel : le harness vient du registre des jetons, jamais d'un argument."""
    return {'actor': actor, 'harness': harness, 'auth': auth, 'token_id': token_id}


def _request(who, method, path, body=None, op=None, repo=None, **kwargs):
    return reprise_gh.request(who['actor'], method, path, body, op=op, repo=repo,
                              auth=who['auth'], token_id=who['token_id'], **kwargs)


def _audit(who, method, path, status, error=None, kwargs=None, **fields):
    kwargs = kwargs or {}
    extra = dict(kwargs.get('audit_extra') or {})
    extra.update({'auth': who['auth'], 'token_id': who['token_id']})
    extra.update(fields)
    reprise_gh.audit(kwargs.get('audit_path') or reprise_gh.DEFAULT_AUDIT_PATH, who['actor'], method,
                     path, status, error=error, extra=extra)


def _number(value):
    if type(value) is not int or value < 1:
        raise reprise_gh.GhError('number : entier positif attendu')
    return value


def _open_pull(who, repo, number, **kwargs):
    """Lit la PR et renvoie son head_sha ; refuse une PR fermee ou fusionnee."""
    _status, pull = _request(who, 'GET', '/repos/%s/pulls/%d' % (repo, number), op='read', **kwargs)
    if not isinstance(pull, dict):
        raise reprise_gh.GhError('PR #%d : reponse GitHub inattendue' % number)
    if pull.get('merged') or pull.get('state') != 'open':
        raise reprise_gh.GhError('PR #%d : fermee ou deja fusionnee' % number)
    head = (pull.get('head') or {}).get('sha')
    if not isinstance(head, str) or not _SHA_RE.match(head):
        raise reprise_gh.GhError('PR #%d : head_sha illisible' % number)
    return head, pull


def create_pull(who, store, repo, head, base, title, body, **kwargs):
    """POST /repos/{r}/pulls (op pull.create), puis enregistre l'auteur et son harness."""
    repo = reprise_gh.repo_slug(repo)
    payload = {'title': title, 'head': head, 'base': base, 'body': body}
    status, pull = _request(who, 'POST', '/repos/%s/pulls' % repo, payload, op='pull.create',
                            repo=repo, **kwargs)
    number = pull.get('number') if isinstance(pull, dict) else None
    if type(number) is int:
        store.record_pull(canonical_repo(repo, pull), number, who['actor'], who['harness'], who['token_id'])
    return {'status': status, 'number': number,
            'html_url': pull.get('html_url') if isinstance(pull, dict) else None}


def review(who, store, repo, number, verdict, body, **kwargs):
    """Revue Reprise : head_sha lu par Reprise, commentaire balise, puis registre."""
    repo = reprise_gh.repo_slug(repo)
    number = _number(number)
    if verdict not in VERDICTS:
        raise reprise_gh.GhError('verdict : approve ou request_changes')
    head_sha, pull = _open_pull(who, repo, number, **kwargs)
    key = canonical_repo(repo, pull)
    marker = '<!-- reprise-review: %s %s %s %s -->' % (who['actor'], who['harness'], verdict, head_sha)
    text = '%s\n\n**Revue Reprise** (%s, harness %s) : `%s` sur `%s`.\n\n%s' % (
        marker, who['actor'], who['harness'], verdict, head_sha[:12], body)
    status, payload = _request(who, 'POST', '/repos/%s/issues/%d/comments' % (repo, number),
                               {'body': text}, op='pull.review', repo=repo, **kwargs)
    store.record_review(key, number, head_sha, who['actor'], who['harness'], who['token_id'], verdict)
    return {'status': status, 'head_sha': head_sha, 'verdict': verdict,
            'html_url': payload.get('html_url') if isinstance(payload, dict) else None}


def evaluate(params, author, reviews):
    """Regle de fusion sur les revues du head courant.

    approve comptes par harness distincts, hors harness de l'auteur si
    distinct_from_author ; tout request_changes bloque ; minimum
    min_reviewers (auteur connu) ou min_reviewers_unknown_author.
    """
    excluded = set()
    if author and params.get('distinct_from_author', True):
        excluded.add(author['harness'])
    blockers = sorted({r['harness'] for r in reviews if r['verdict'] == 'request_changes'})
    approved = sorted({r['harness'] for r in reviews if r['verdict'] == 'approve'} - excluded)
    required = params['min_reviewers'] if author else params['min_reviewers_unknown_author']
    return {'satisfied': not blockers and len(approved) >= required, 'required': required,
            'approved_harnesses': approved, 'excluded_harnesses': sorted(excluded),
            'blocking_harnesses': blockers, 'missing': max(0, required - len(approved)),
            'author_known': bool(author)}


def _refusal_message(number, head_sha, verdict, auto_skipped=None):
    parts = ['Fusion de #%d refusee (review_required) sur le head %s.' % (number, head_sha[:12])]
    if auto_skipped:
        parts.append('Revue automatique ignoree (%s).' % auto_skipped)
    if verdict['blocking_harnesses']:
        parts.append('request_changes en cours depuis : %s ; une nouvelle revue exige un nouveau head.'
                     % ', '.join(verdict['blocking_harnesses']))
    if verdict['missing']:
        parts.append('%d revue(s) approve manquante(s) sur %d (auteur %s)'
                     % (verdict['missing'], verdict['required'],
                        'connu' if verdict['author_known'] else 'inconnu : 2 harness distincts'))
        if verdict['excluded_harnesses']:
            parts.append('harness exclus (auteur) : %s' % ', '.join(verdict['excluded_harnesses']))
        if verdict['approved_harnesses']:
            parts.append('deja comptes : %s' % ', '.join(verdict['approved_harnesses']))
    parts.append('Faire relire par un autre harness, qui enregistre lui-meme son verdict avec '
                 'reprise_gh_review (acces gh « write » requis). Une revue par reprise_delegate '
                 'n\'est pas comptee tant qu\'elle n\'est pas enregistree via '
                 '`reprise gh record-review --number %d --request-key <cle>` (operateur, #804).' % number)
    return ' '.join(parts)


def _read_delegation_receipt(state_dir, request_key, project_root=None):
    """Lit en lecture seule (mode=ro) un recu durable dans expert.sqlite (#804)."""
    import hashlib
    from pathlib import Path
    from urllib.parse import quote
    db_path = Path(state_dir).expanduser().resolve() / 'expert.sqlite'
    if not db_path.is_file():
        raise reprise_gh.GhError('Base des delegations introuvable : %s' % db_path)
    uri = 'file:%s?mode=ro' % quote(str(db_path))
    conn = sqlite3.connect(uri, uri=True, timeout=5)
    try:
        cols = {row[1] for row in conn.execute('PRAGMA table_info(delegation_requests)')}
        if not {'request_key', 'state', 'result'}.issubset(cols):
            raise reprise_gh.GhError('Schema delegation_requests incomplet dans %s' % db_path)
        has_scope = 'scope' in cols
        has_sha = 'result_sha256' in cols
        select_cols = ['state', 'result']
        if has_scope:
            select_cols.append('scope')
        if has_sha:
            select_cols.append('result_sha256')
        if project_root and has_scope:
            scope_root = str(Path(project_root).expanduser().resolve())
            rows = conn.execute(
                'SELECT %s FROM delegation_requests WHERE request_key=? AND (scope=? OR scope LIKE ?)'
                % ', '.join(select_cols),
                (request_key, scope_root, scope_root + ':%')).fetchall()
        else:
            rows = conn.execute(
                'SELECT %s FROM delegation_requests WHERE request_key=?' % ', '.join(select_cols),
                (request_key,)).fetchall()
    except sqlite3.Error as exc:
        raise reprise_gh.GhError('Lecture expert.sqlite impossible : %s' % type(exc).__name__) from None
    finally:
        conn.close()
    if not rows:
        raise reprise_gh.GhError('Recu introuvable pour request_key=%s' % request_key)
    if len(rows) > 1:
        raise reprise_gh.GhError('request_key ambigu (%d scopes) ; preciser --project-root.' % len(rows))
    row = dict(zip(select_cols, rows[0]))
    if row['state'] != 'recorded':
        raise reprise_gh.GhError('Recu %s non terminal (state=%s) ; seul recorded est admis.'
                                 % (request_key, row['state']))
    raw_result = row.get('result')
    if not isinstance(raw_result, str) or not raw_result.strip():
        raise reprise_gh.GhError('Recu %s sans resultat persisté.' % request_key)
    try:
        result = json.loads(raw_result)
    except ValueError:
        raise reprise_gh.GhError('Recu %s : JSON de resultat invalide.' % request_key) from None
    if not isinstance(result, dict):
        raise reprise_gh.GhError('Recu %s : objet de resultat attendu.' % request_key)
    canonical = json.dumps(result, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    digest = hashlib.sha256(canonical).hexdigest()
    stored_sha = row.get('result_sha256')
    if isinstance(stored_sha, str) and stored_sha and stored_sha.lower() != digest:
        raise reprise_gh.GhError('Empreinte SHA-256 incoherente pour request_key=%s.' % request_key)
    return result, digest


def record_delegated_review(who, store, repo, number, request_key, *, state_dir,
                            requester_harness=None, project_root=None, **kwargs):
    """Enregistre dans gh_reviews une revue croisee verifiee depuis expert.sqlite (#804).

    Operateur uniquement (tty ou presence macOS). N'envoie aucun sensitive_path a Meta AI.
    Exige un recu `recorded`/`finished`, `result_sha256` verifie, commit exact (review_source.head
    et/ou ligne Commit >= 12 hex), verdict fail-closed et relecteur distinct de l'auteur et du demandeur.
    """
    import reprise_gh_autoreview
    import reprise_gh_metaai
    repo = reprise_gh.repo_slug(repo)
    number = _number(number)
    if who['actor'] != reprise_gh.OPERATOR or who['auth'] not in ('tty', 'presence'):
        raise reprise_gh.GhError('Enregistrement de recu verifie : operateur (terminal ou presence) seulement')
    if not isinstance(request_key, str) or not request_key.strip() or len(request_key) > 128:
        raise reprise_gh.GhError('request_key : chaine non vide (<= 128 car.) attendue')
    request_key = request_key.strip()
    result, digest = _read_delegation_receipt(state_dir, request_key, project_root=project_root)
    if result.get('status') != 'finished':
        raise reprise_gh.GhError('Recu %s : status=%s (finished requis).'
                                 % (request_key, result.get('status')))
    reviewer_harness = str(result.get('backend') or '').strip().lower()
    if not reviewer_harness:
        raise reprise_gh.GhError('Recu %s : backend relecteur absent.' % request_key)
    response = result.get('response')
    if not isinstance(response, str) or not response.strip():
        raise reprise_gh.GhError('Recu %s : reponse vide.' % request_key)
    head_sha, pull = _open_pull(who, repo, number, **kwargs)
    key = canonical_repo(repo, pull)
    prior = store.recorded_delegation(request_key)
    if prior is not None:
        if prior['repo'] == key and prior['number'] == number and prior['head_sha'] == head_sha:
            return {'status': 200, 'already_recorded': True, 'head_sha': head_sha,
                    'verdict': prior['verdict'], 'harness': prior['reviewer_harness'],
                    'request_key': request_key, 'result_sha256': prior['result_sha256']}
        raise reprise_gh.GhError('request_key=%s deja enregistre pour %s#%d (%s).'
                                 % (request_key, prior['repo'], prior['number'], prior['head_sha'][:12]))
    author = store.pull_author(key, number)
    if author and reviewer_harness == str(author['harness']).strip().lower():
        raise reprise_gh.GhError('Relecteur (%s) identique au harness auteur de #%d.'
                                 % (reviewer_harness, number))
    if requester_harness and reviewer_harness == requester_harness.strip().lower():
        raise reprise_gh.GhError('Relecteur (%s) identique au harness demandeur.' % reviewer_harness)
    review_source = result.get('review_source') if isinstance(result.get('review_source'), dict) else {}
    source_head = review_source.get('head')
    commit_matches = [v.lower() for v in reprise_gh_metaai._COMMIT_LINE_RE.findall(response)]
    if not source_head and not commit_matches:
        raise reprise_gh.GhError(
            'Recu %s sans engagement de commit (ni review_source.head ni ligne Commit : <sha>).'
            % request_key)
    if isinstance(source_head, str) and source_head and source_head.lower() != head_sha.lower():
        raise reprise_gh.GhError(
            'review_source.head (%s) different du head_sha actuel (%s) de #%d.'
            % (source_head[:12], head_sha[:12], number))
    if any(len(v) < reprise_gh_metaai.MIN_COMMIT_CHARS or not head_sha.lower().startswith(v)
           for v in commit_matches):
        raise reprise_gh.GhError(
            'Ligne Commit du verdict incoherente avec head_sha %s de #%d.' % (head_sha[:12], number))
    verdict, detail = reprise_gh_autoreview.parse_verdict(response)
    if verdict is None:
        raise reprise_gh.GhError('Verdict inexploitable (%s) pour request_key=%s.' % (detail, request_key))
    body = reprise_gh_autoreview._sanitize_comment_body(detail[:50000])
    marker = '<!-- reprise-review: %s %s %s %s -->' % (
        VERIFIED_DELEGATE_ACTOR, reviewer_harness, verdict, head_sha)
    text = ('%s\n\n**Revue croisee verifiee par Reprise** (recu `%s`, backend `%s`, empreinte `%s`) : '
            '`%s` sur `%s`.\n\n%s'
            % (marker, request_key, reviewer_harness, digest[:12], verdict, head_sha[:12], body))
    status, payload = _request(who, 'POST', '/repos/%s/issues/%d/comments' % (repo, number),
                               {'body': text}, op='pull.review', repo=repo, **kwargs)
    with store.db:
        store.record_review(key, number, head_sha, VERIFIED_DELEGATE_ACTOR, reviewer_harness, None, verdict)
        store.record_delegation(request_key, key, number, head_sha, digest, reviewer_harness,
                                verdict, who['actor'])
    return {'status': status, 'already_recorded': False, 'head_sha': head_sha, 'verdict': verdict,
            'harness': reviewer_harness, 'request_key': request_key, 'result_sha256': digest,
            'html_url': payload.get('html_url') if isinstance(payload, dict) else None}


def merge(who, store, repo, number, method='merge', override_reason=None,
          auto_review=True, reviewer=None, **kwargs):
    """Fusion sous regle de revue ; contournement operateur seulement (CLI, terminal, motif).

    Ordre (#309, #633) : base autorisee, revues (revue croisee automatique par Reprise
    si manquante et CI verte), CI du head_sha (success exigee ; pending toujours refusee ;
    absente, rouge ou illisible levee par le seul contournement), puis PUT avec ce head_sha.
    Apres fusion, lecture CI non bloquante (ci_check).
    """
    repo = reprise_gh.repo_slug(repo)
    number = _number(number)
    if method not in MERGE_METHODS:
        raise reprise_gh.GhError('method : merge, squash ou rebase')
    path = '/repos/%s/pulls/%d/merge' % (repo, number)
    policy = reprise_gh.load_policy(kwargs.get('policy_path'), registry_path=kwargs.get('registry_path'))
    decision, reason, rule = reprise_gh.decide(policy, who['actor'], 'pull.merge', repo, who['auth'])
    if decision == 'deny':
        _audit(who, 'PUT', path, 'refused', kwargs=kwargs, op='pull.merge', decision=decision,
               reason=reason, rule=rule)
        raise reprise_gh.GhError('Fusion refusee pour « %s » (%s)' % (who['actor'], reason))
    if override_reason is not None:
        reason_text = override_reason.strip() if isinstance(override_reason, str) else ''
        if who['actor'] != reprise_gh.OPERATOR or who['auth'] != 'tty':
            raise reprise_gh.GhError('Contournement : operateur au terminal seulement')
        if len(reason_text) < MIN_OVERRIDE_REASON:
            raise reprise_gh.GhError('Contournement : --reason de %d caracteres au moins' % MIN_OVERRIDE_REASON)
        override_reason = reason_text
    head_sha, pull = _open_pull(who, repo, number, **kwargs)
    key = canonical_repo(repo, pull)
    base = (pull.get('base') or {}).get('ref')
    allowed = reprise_gh.merge_bases(policy, rule)
    if base not in allowed and override_reason is None:
        _audit(who, 'PUT', path, 'refused', kwargs=kwargs, op='pull.merge', decision=decision,
               reason='base_not_allowed', rule=rule, head_sha=head_sha, base=base, allowed_bases=allowed)
        raise reprise_gh.GhError(
            'Fusion de #%d refusee (base_not_allowed) : base « %s » hors de %s ; une autre base '
            'reste a l\'operateur (reprise gh merge --override-review --reason).' % (number, base, ', '.join(allowed)))
    grant, verdict, auto_result, ci_before = None, None, None, None
    if decision == 'review_required' and override_reason is None:
        import reprise_gh_metaai
        metaai = reprise_gh_metaai.collect_for_merge(who, store, repo, key, number, head_sha, **kwargs)
        verdict = evaluate(reprise_gh.review_params(policy, rule), store.pull_author(key, number),
                           store.reviews(key, number, head_sha))
        auto_skipped = None
        if not verdict['satisfied'] and not verdict['blocking_harnesses'] and auto_review:
            ci_before = _ci_gate(who, path, repo, number, head_sha, decision, rule, override_reason, **kwargs)
            import reprise_gh_autoreview
            excluded = set(verdict['excluded_harnesses']) | {who['harness']} | set(verdict['approved_harnesses'])
            skip_info = {}
            auto_result = reprise_gh_autoreview.run_auto_review(
                who, store, repo, key, number, head_sha, excluded,
                reviewer=reviewer, auto_review=auto_review, skip_info=skip_info, **kwargs)
            if auto_result is None:
                auto_skipped = skip_info.get('reason')
            else:
                verdict = evaluate(reprise_gh.review_params(policy, rule), store.pull_author(key, number),
                                   store.reviews(key, number, head_sha))
                if auto_result['verdict'] == 'request_changes':
                    _audit(who, 'PUT', path, 'refused', kwargs=kwargs, op='pull.merge', decision=decision,
                           reason='auto_review_requested_changes', rule=rule, head_sha=head_sha,
                           auto_reviewer=auto_result['harness'], auto_review_sha256=auto_result['sha256'])
                    raise reprise_gh.GhError(
                        '%s\n\nConstats revue automatique (%s) :\n%s'
                        % (_refusal_message(number, head_sha, verdict),
                           auto_result['harness'], auto_result['body'][:4000]))
                # Re-check CI after auto-review finishes so ci_before is fresh before PUT /merge.
                ci_before = None
        if not verdict['satisfied']:
            _audit(who, 'PUT', path, 'refused', kwargs=kwargs, op='pull.merge', decision=decision,
                   reason='reviews_missing', rule=rule, head_sha=head_sha, missing=verdict['missing'],
                   blocking=verdict['blocking_harnesses'],
                   **({'auto_review_skipped': auto_skipped} if auto_skipped else {}))
            refusal = _refusal_message(number, head_sha, verdict, auto_skipped=auto_skipped)
            if metaai and metaai['status'] != 'recorded':
                refusal += ' Revue demandee a Meta AI : %s.' % {
                    'waiting': 'reponse en attente', 'unclear': 'reponse sans verdict exploitable',
                }.get(metaai['status'], 'pont illisible (%s)' % metaai.get('reason'))
            raise reprise_gh.GhError(refusal)
        grant = 'review_satisfied'
    elif decision == 'review_required':
        grant = 'operator_override'
    if ci_before is None:
        ci_before = _ci_gate(who, path, repo, number, head_sha, decision, rule, override_reason, **kwargs)
    merge_kwargs = dict(kwargs)
    extra = dict(kwargs.get('audit_extra') or {}, base=base, ci_before=ci_before)
    if override_reason is not None:
        extra['override_reason'] = override_reason[:500]
    merge_kwargs['audit_extra'] = extra
    status, payload = _request(who, 'PUT', path, {'sha': head_sha, 'merge_method': method},
                               op='pull.merge', repo=repo, review_grant=grant, **merge_kwargs)
    merge_sha = payload.get('sha') if isinstance(payload, dict) else None
    if not (isinstance(payload, dict) and payload.get('merged') and isinstance(merge_sha, str)
            and _SHA_RE.match(merge_sha)):
        raise reprise_gh.GhError('Fusion de #%d : reponse GitHub sans sha de fusion' % number)
    store.record_merge(key, number, merge_sha, head_sha, who['actor'], who['harness'], override_reason)
    if override_reason is not None:
        # Commentaire poste apres la fusion reussie : jamais de faux contournement si le PUT echoue.
        note = ('<!-- reprise-override: %s %s %s -->\n\n**Fusion sans revue requise** par l\'operateur '
                '(contournement trace par Reprise) sur `%s` (base `%s`, CI `%s`).\n\nMotif : %s'
                % (who['actor'], head_sha, method, head_sha[:12], base, ci_before, override_reason))
        try:
            _request(who, 'POST', '/repos/%s/issues/%d/comments' % (repo, number), {'body': note},
                     op='pull.merge', repo=repo, review_grant=grant, **merge_kwargs)
            store.set_override_note(key, merge_sha, 'posted')
        except Exception as exc:
            message = str(exc) if isinstance(exc, reprise_gh.GhError) else type(exc).__name__
            store.set_override_note(key, merge_sha, 'failed: %s' % message[:200])
            _audit(who, 'POST', '/repos/%s/issues/%d/comments' % (repo, number), 'override_comment_failed',
                   error=message, kwargs=kwargs, op='pull.merge', merge_sha=merge_sha)
    result = {'status': status, 'merged': True, 'merge_sha': merge_sha, 'head_sha': head_sha,
              'override': override_reason is not None, 'reviewed_by': (verdict or {}).get('approved_harnesses'),
              'base': base, 'ci_before': ci_before}
    if auto_result is not None:
        result['auto_reviewed_by'] = auto_result['harness']
        result['auto_review_sha256'] = auto_result['sha256']
    result.update(_safe_ci(who, store, key, number, merge_sha, **kwargs))
    return result


def _ci_gate(who, path, repo, number, head_sha, decision, rule, override_reason, **kwargs):
    """CI du head_sha avant le PUT (#309) ; renvoie l'etat lu ou leve GhError (refus audite).

    success passe ; pending refuse toujours (CI en cours) ; none, failure ou
    lecture impossible refusent sauf contournement operateur deja valide.
    """
    failed, error = [], None
    try:
        state, failed = ci_state(who, repo, head_sha, **kwargs)
    except Exception as exc:
        state = 'unknown'
        error = (str(exc) if isinstance(exc, reprise_gh.GhError) else type(exc).__name__)[:200]
    if state == 'success' or (override_reason is not None and state != 'pending'):
        return state
    _audit(who, 'PUT', path, 'refused', error=error, kwargs=kwargs, op='pull.merge', decision=decision,
           reason='ci_not_green', rule=rule, head_sha=head_sha, ci_state=state,
           ci_failed=[f['name'] for f in failed])
    if state == 'pending':
        detail = 'CI en cours sur ce head ; relancer la fusion une fois la CI terminee'
    elif state == 'failure':
        detail = 'CI en echec (%s)' % ', '.join(str(f['name']) for f in failed)
    elif state == 'none':
        detail = 'aucune CI sur ce head'
    else:
        detail = 'CI illisible (%s)' % error
    raise reprise_gh.GhError('Fusion de #%d refusee (ci_not_green) sur le head %s : %s.'
                             % (number, head_sha[:12], detail))


def _safe_ci(who, store, repo, number, merge_sha, **kwargs):
    """CI non bloquante : un echec de lecture est audite, la fusion reste acquise."""
    try:
        state, issue_number = ci_check(who, store, repo, number, merge_sha, **kwargs)
        return {'ci_state': state, 'ci_issue_number': issue_number}
    except Exception as exc:
        message = str(exc) if isinstance(exc, reprise_gh.GhError) else type(exc).__name__
        try:
            store.set_ci(repo, merge_sha, 'pending')
        except sqlite3.Error:
            pass
        _audit(who, 'CI', '/repos/%s/commits/%s' % (repo, merge_sha), 'ci_read_failed', error=message,
               kwargs=kwargs, op='ci.read', number=number)
        return {'ci_state': 'unknown', 'ci_issue_number': None, 'ci_error': message[:200]}


def ci_state(who, repo, sha, **kwargs):
    """(etat, echecs) ; etat ∈ success | failure | pending | none.

    Combine les statuts (liste `statuses`, l'etat global vaut pending sans
    statut) et les check-runs. failure si un statut ou un check-run est
    failure, error, cancelled ou timed_out.
    """
    _s, combined = _request(who, 'GET', '/repos/%s/commits/%s/status' % (repo, sha), op='read', **kwargs)
    check_runs = []
    for page in range(1, 11):
        _c, runs = _request(who, 'GET', '/repos/%s/commits/%s/check-runs?per_page=100&page=%d' % (repo, sha, page),
                            op='read', **kwargs)
        batch = (runs or {}).get('check_runs') or [] if isinstance(runs, dict) else []
        check_runs.extend(batch)
        if len(batch) < 100:
            break
    statuses = (combined or {}).get('statuses') or [] if isinstance(combined, dict) else []
    failed, pending = [], False
    for item in statuses:
        state = item.get('state')
        if state in _FAILED:
            failed.append({'name': item.get('context'), 'url': item.get('target_url'), 'state': state})
        elif state != 'success':
            pending = True
    for run in check_runs:
        if run.get('status') != 'completed':
            pending = True
        elif run.get('conclusion') in _FAILED:
            failed.append({'name': run.get('name'), 'url': run.get('html_url'), 'state': run.get('conclusion')})
    if failed:
        return 'failure', failed
    if pending:
        return 'pending', []
    return ('success' if statuses or check_runs else 'none'), []


def _label_exists(who, repo, **kwargs):
    try:
        _request(who, 'GET', '/repos/%s/labels/%s' % (repo, CI_LABEL), op='read', **kwargs)
        return True
    except reprise_gh.GhError:
        return False


def _marker(repo, number, sha):
    return '<!-- reprise-ci-red: %s#%d %s -->' % (repo, number, sha)


def _existing_ci_issue(who, repo, sha, **kwargs):
    """Issue ouverte portant deja le marqueur reprise-ci-red de ce sha (reponse perdue, course)."""
    _status, issues = _request(who, 'GET', '/repos/%s/issues?state=open&per_page=100' % repo,
                               op='read', **kwargs)
    for issue in issues if isinstance(issues, list) else []:
        body = issue.get('body') if isinstance(issue, dict) else None
        if isinstance(body, str) and 'reprise-ci-red:' in body and sha in body:
            number = issue.get('number')
            if type(number) is int:
                return number
    return None


def ci_check(who, store, repo, number, merge_sha, **kwargs):
    """Lit la CI du commit fusionne ; failure = une issue par SHA, puis enregistre.

    Idempotence : reservation atomique `failure_reporting` avant le POST, puis
    recherche du marqueur dans les issues ouvertes avant toute creation.
    """
    state, failed = ci_state(who, repo, merge_sha, **kwargs)
    row = store.merge_row(repo, merge_sha) or {}
    issue_number = row.get('ci_issue_number')
    if state != 'failure' or issue_number is not None:
        store.set_ci(repo, merge_sha, state, issue_number)
        return state, issue_number
    if not store.reserve_report(repo, merge_sha):
        return 'failure_reporting', None
    issue_number = _existing_ci_issue(who, repo, merge_sha, **kwargs)
    if issue_number is None:
        lines = [_marker(repo, number, merge_sha), '',
                 'CI rouge apres la fusion par Reprise.', '',
                 '- PR : https://github.com/%s/pull/%d' % (repo, number),
                 '- Commit : https://github.com/%s/commit/%s' % (repo, merge_sha), '', 'En echec :']
        lines += ['- %s (%s) %s' % (f['name'], f['state'], f['url'] or '') for f in failed]
        labels = [CI_LABEL] if _label_exists(who, repo, **kwargs) else []
        _status, payload = reprise_gh.create_issue(
            who['actor'], repo, 'CI rouge après fusion de #%d (%s)' % (number, merge_sha[:7]),
            '\n'.join(lines), labels, auth=who['auth'], token_id=who['token_id'], **kwargs)
        issue_number = payload.get('number') if isinstance(payload, dict) else None
    store.set_ci(repo, merge_sha, 'failure', issue_number)
    return 'failure', issue_number


def _rerun_pull(who, repo, run, allowed, head_ref, **kwargs):
    """(pr, None) pour la PR ouverte dont le head est celui du run, sinon (None, motif)."""
    linked = run.get('pull_requests')
    numbers = [p.get('number') for p in linked if isinstance(p, dict)] if isinstance(linked, list) else []
    numbers = [n for n in numbers if type(n) is int and n > 0][:10]
    why = 'run_without_pr'
    for number in numbers:
        _status, pull = _request(who, 'GET', '/repos/%s/pulls/%d' % (repo, number), op='read',
                                 repo=repo, **kwargs)
        if not isinstance(pull, dict) or pull.get('state') != 'open' or pull.get('merged'):
            why = 'pr_not_open'
            continue
        head, base = pull.get('head') or {}, pull.get('base') or {}
        if head.get('sha') != run['head_sha']:
            why = 'stale_head_sha'
        elif canonical_repo(repo, pull) != repo.lower():
            why = 'pr_other_repo'
        elif base.get('ref') not in allowed:
            why = 'base_not_allowed'
        elif head_ref is not None and (
                head.get('ref') != head_ref
                or str((head.get('repo') or {}).get('full_name')).lower() != repo.lower()):
            why = 'pr_not_taken_issue'
        else:
            return dict(pull, number=number), None
    return None, why


def _has_failed_job(who, repo, run_id, **kwargs):
    """Au moins un job cancelled / failure / timed_out sur la derniere tentative (10 pages au plus)."""
    for page in range(1, 11):
        _status, data = _request(
            who, 'GET', '/repos/%s/actions/runs/%d/jobs?filter=latest&per_page=100&page=%d' % (repo, run_id, page),
            op='read', repo=repo, **kwargs)
        jobs = data.get('jobs') if isinstance(data, dict) else None
        if not isinstance(jobs, list):
            raise reprise_gh.GhError('Run %d : liste des jobs illisible' % run_id)
        if any(isinstance(j, dict) and j.get('conclusion') in _RERUNNABLE for j in jobs):
            return True
        if len(jobs) < 100:
            break
    return False


def rerun_failed(who, store, repo, run_id, head_ref=None, **kwargs):
    """Relance les jobs en echec d'un run de PR ouverte (op ci.rerun_failed, #764).

    Une seule relance par (repo, head_sha, run_id). La reservation precede le
    POST ; elle n'est liberee que si GitHub a refuse l'appel. Reponse perdue,
    5xx ou interruption : la relance reste consommee (fail-closed).
    head_ref : branche imposee a la PR (acteur confine a son issue).
    """
    repo = reprise_gh.repo_slug(repo)
    if type(run_id) is not int or run_id < 1:
        raise reprise_gh.GhError('run_id : entier positif attendu')
    run_path = '/repos/%s/actions/runs/%d' % (repo, run_id)
    path = run_path + '/rerun-failed-jobs'
    policy = reprise_gh.load_policy(kwargs.get('policy_path'), registry_path=kwargs.get('registry_path'))
    decision, reason, rule = reprise_gh.decide(policy, who['actor'], 'ci.rerun_failed', repo, who['auth'])

    def refuse(why, message, **fields):
        _audit(who, 'POST', path, 'refused', error=message, kwargs=kwargs, op='ci.rerun_failed',
               decision='deny', reason=why, rule=rule, run_id=run_id, **fields)
        raise reprise_gh.GhError('Relance du run %d refusee (%s) : %s.' % (run_id, why, message))

    if decision != 'allow':
        refuse(reason if decision == 'deny' else 'review_required',
               'politique %s pour « %s »' % (decision, who['actor']))
    _status, run = _request(who, 'GET', run_path, op='read', repo=repo, **kwargs)
    head_sha = run.get('head_sha') if isinstance(run, dict) else None
    if not isinstance(head_sha, str) or not _SHA_RE.match(head_sha) or run.get('id') != run_id:
        refuse('run_unreadable', 'reponse GitHub inattendue')
    if run.get('status') != 'completed':
        refuse('run_active', 'run non termine (%s)' % str(run.get('status'))[:40], head_sha=head_sha)
    if run.get('conclusion') == 'success':
        refuse('run_green', 'run deja vert', head_sha=head_sha)
    merge_rule = reprise_gh.decide(policy, who['actor'], 'pull.merge', repo, who['auth'])[2]
    allowed = reprise_gh.merge_bases(policy, merge_rule)
    pull, why = _rerun_pull(who, repo, run, allowed, head_ref, **kwargs)
    if pull is None:
        refuse(why, 'aucune PR ouverte admissible pour le head %s (bases : %s)'
               % (head_sha[:12], ', '.join(allowed)), head_sha=head_sha)
    number = pull['number']
    if not _has_failed_job(who, repo, run_id, **kwargs):
        refuse('no_failed_job', 'aucun job relancable', head_sha=head_sha, pull=number)
    # Token resolu avant la reservation : un trousseau indisponible ne consomme rien.
    token = (kwargs.get('token_provider') or reprise_gh.resolve_token)()
    key = canonical_repo(repo, pull)
    if not store.reserve_rerun(key, head_sha, run_id, number, who['actor'], who['token_id']):
        refuse('rerun_limit', 'relance deja tentee pour ce head (1 au plus)', head_sha=head_sha, pull=number)
    post_kwargs = dict(kwargs, token_provider=lambda: token)
    post_kwargs['audit_extra'] = dict(kwargs.get('audit_extra') or {}, run_id=run_id, head_sha=head_sha,
                                      pull=number)
    try:
        status, _payload = _request(who, 'POST', path, op='ci.rerun_failed', repo=repo, **post_kwargs)
    except reprise_gh.GhError as exc:
        if exc.status in _RERUN_REJECTED:
            store.release_rerun(key, head_sha, run_id)
            raise
        store.set_rerun(key, head_sha, run_id, 'unknown', exc.status)
        raise reprise_gh.GhError(
            'Relance du run %d au resultat incertain : elle reste comptee, aucune nouvelle tentative. %s'
            % (run_id, exc), status=exc.status) from None
    store.set_rerun(key, head_sha, run_id, 'accepted', status)
    return {'status': status, 'run_id': run_id, 'head_sha': head_sha, 'number': number}


def merge_request_digest(repo, number, head_sha):
    import hashlib
    return hashlib.sha256(('%s#%d@%s' % (repo.lower(), int(number), head_sha)).encode('utf-8')).hexdigest()


def merge_request(who, store, repo, number, reason, **kwargs):
    repo = reprise_gh.repo_slug(repo)
    number = _number(number)
    reason_text = reason.strip() if isinstance(reason, str) else ''
    if len(reason_text) < MIN_OVERRIDE_REASON:
        raise reprise_gh.GhError('Demande de fusion : motif de %d caracteres au moins' % MIN_OVERRIDE_REASON)
    path = '/repos/%s/pulls/%d' % (repo, number)
    policy = reprise_gh.load_policy(kwargs.get('policy_path'), registry_path=kwargs.get('registry_path'))
    decision, deny_reason, rule = reprise_gh.decide(policy, who['actor'], 'pull.merge', repo, who['auth'])
    head_sha, pull = _open_pull(who, repo, number, **kwargs)
    key = canonical_repo(repo, pull)
    reviews = store.reviews(key, number, head_sha)
    verdict = evaluate(reprise_gh.review_params(policy, rule), store.pull_author(key, number), reviews)
    if verdict['blocking_harnesses']:
        _audit(who, 'POST', path, 'refused', kwargs=kwargs, op='pull.merge_request',
               reason='blocking_reviews', head_sha=head_sha, blocking=verdict['blocking_harnesses'])
        raise reprise_gh.GhError('Demande de fusion de #%d refusee (request_changes) : %s' % (
            number, ', '.join(verdict['blocking_harnesses'])))
    ci_val, _ci_failed = ci_state(who, repo, head_sha, **kwargs)
    store.record_merge_request(
        key, number, head_sha, who['actor'], who['harness'], who.get('token_id'),
        reason_text[:500], ci_val, reviews,
    )
    _audit(who, 'POST', path, 'requested', kwargs=kwargs, op='pull.merge_request',
           decision=decision, reason=deny_reason, head_sha=head_sha, ci_state=ci_val)
    return {
        'status': 'requested', 'repo': key, 'number': number, 'head_sha': head_sha,
        'ci_state': ci_val, 'reviews_satisfied': verdict['satisfied'],
        'digest': merge_request_digest(key, number, head_sha),
    }


def confirm_merge_request(who, store, repo, number, head_sha, method='merge', confirm_fn=None, **kwargs):
    """Confirme par presence operateur une demande de fusion (#596 ; CI 'none' admise pour PR sans CI).

    Refuse toujours failure, pending, unknown, base hors politique et request_changes ;
    re-verifie head, base, revues et CI juste apres la confirmation.
    """
    repo = reprise_gh.repo_slug(repo)
    number = _number(number)
    if method not in MERGE_METHODS:
        raise reprise_gh.GhError('method : merge, squash ou rebase')
    if who['actor'] != reprise_gh.OPERATOR:
        raise reprise_gh.GhError('Confirmation de fusion : operateur seulement')
    path = '/repos/%s/pulls/%d/merge' % (repo, number)
    current_head, pull = _open_pull(who, repo, number, **kwargs)
    key = canonical_repo(repo, pull)
    if current_head != head_sha:
        _audit(who, 'PUT', path, 'refused', kwargs=kwargs, op='pull.merge_request.confirm',
               reason='head_changed', expected_head=head_sha, current_head=current_head)
        raise reprise_gh.GhError('Fusion de #%d refusee : le head a bouge (%s -> %s).' % (
            number, head_sha[:12], current_head[:12]))
    req = store.get_merge_request(key, number, head_sha)
    if req is None or req['status'] != 'pending':
        raise reprise_gh.GhError('Aucune demande de fusion en attente pour %s#%d@%s.' % (
            key, number, head_sha[:12]))
    policy = reprise_gh.load_policy(kwargs.get('policy_path'), registry_path=kwargs.get('registry_path'))
    decision, deny_reason, rule = reprise_gh.decide(policy, who['actor'], 'pull.merge', repo, who['auth'])
    if decision == 'deny':
        _audit(who, 'PUT', path, 'refused', kwargs=kwargs, op='pull.merge_request.confirm',
               decision=decision, reason=deny_reason, rule=rule, head_sha=head_sha)
        raise reprise_gh.GhError('Fusion de #%d refusee pour « %s » (%s)' % (number, who['actor'], deny_reason))
    allowed = reprise_gh.merge_bases(policy, rule)

    def _check_confirm_state(target_pull, stage):
        current_base = (target_pull.get('base') or {}).get('ref')
        if current_base not in allowed:
            _audit(who, 'PUT', path, 'refused', kwargs=kwargs, op='pull.merge_request.confirm',
                   reason='base_not_allowed', rule=rule, head_sha=head_sha, base=current_base,
                   allowed_bases=allowed, stage=stage)
            raise reprise_gh.GhError('Fusion de #%d refusee (base_not_allowed) : base « %s » hors de %s.'
                                     % (number, current_base, ', '.join(allowed)))
        current_verdict = evaluate(reprise_gh.review_params(policy, rule), store.pull_author(key, number),
                                   store.reviews(key, number, head_sha))
        if current_verdict['blocking_harnesses']:
            _audit(who, 'PUT', path, 'refused', kwargs=kwargs, op='pull.merge_request.confirm',
                   reason='blocking_reviews', head_sha=head_sha,
                   blocking=current_verdict['blocking_harnesses'], stage=stage)
            raise reprise_gh.GhError('Fusion de #%d refusee (request_changes) : %s' % (
                number, ', '.join(current_verdict['blocking_harnesses'])))
        try:
            state, failed = ci_state(who, repo, head_sha, **kwargs)
        except Exception as exc:
            err = (str(exc) if isinstance(exc, reprise_gh.GhError) else type(exc).__name__)[:200]
            _audit(who, 'PUT', path, 'refused', error=err, kwargs=kwargs, op='pull.merge_request.confirm',
                   reason='ci_not_green', rule=rule, head_sha=head_sha, ci_state='unknown', stage=stage)
            raise reprise_gh.GhError('Fusion de #%d refusee (ci_not_green) : CI illisible (%s).' % (number, err))
        if state not in ('success', 'none'):
            _audit(who, 'PUT', path, 'refused', kwargs=kwargs, op='pull.merge_request.confirm',
                   reason='ci_not_green', rule=rule, head_sha=head_sha, ci_state=state,
                   ci_failed=[f.get('name') for f in failed], stage=stage)
            raise reprise_gh.GhError('Fusion de #%d refusee (ci_not_green) sur le head %s : %s.'
                                     % (number, head_sha[:12], state))
        return current_base, current_verdict, state

    base, verdict, ci_before = _check_confirm_state(pull, 'before_confirm')
    digest = merge_request_digest(key, number, head_sha)
    if confirm_fn is None:
        import operator_presence
        confirm_fn = operator_presence.confirm
    import secret_patterns
    import unicodedata
    safe_reason = ''.join(' ' if ch in '\r\n\t' else ch for ch in req['reason'][:120]
                          if ch in '\r\n\t' or unicodedata.category(ch)[0] != 'C').strip()
    prompt = 'Fusionner %s#%d (%s, base=%s, CI=%s) : %s' % (
        key, number, head_sha[:12], base, ci_before, safe_reason)
    try:
        confirm_fn(digest, prompt)
    except Exception as err:
        _audit(who, 'PUT', path, 'refused', kwargs=kwargs, op='pull.merge_request.confirm',
               reason='presence_refused', head_sha=head_sha)
        raise reprise_gh.GhError('Fusion de #%d refusee (presence_refused) : %s' % (number, err))
    # Relecture juste avant le PUT : bloque un retargeting de base ou une CI passee rouge.
    rechecked_head, rechecked_pull = _open_pull(who, repo, number, **kwargs)
    if rechecked_head != head_sha:
        _audit(who, 'PUT', path, 'refused', kwargs=kwargs, op='pull.merge_request.confirm',
               reason='head_changed', expected_head=head_sha, current_head=rechecked_head, stage='after_confirm')
        raise reprise_gh.GhError('Fusion de #%d refusee : le head a bouge (%s -> %s).' % (
            number, head_sha[:12], rechecked_head[:12]))
    base, verdict, ci_before = _check_confirm_state(rechecked_pull, 'after_confirm')
    is_override = (decision == 'review_required' and not verdict['satisfied']) or ci_before != 'success'
    override_reason = secret_patterns.redact(req['reason']) if is_override else None
    payload = {'merge_method': method, 'sha': head_sha}
    grant = None
    if decision == 'review_required':
        grant = 'operator_override' if is_override else 'review_satisfied'
    status, data = _request(who, 'PUT', path, body=payload, op='pull.merge', repo=repo,
                            review_grant=grant, **kwargs)
    merge_sha = data.get('sha') if isinstance(data, dict) else None
    if isinstance(merge_sha, str) and _SHA_RE.match(merge_sha):
        store.record_merge(key, number, merge_sha, head_sha, who['actor'], who['harness'], override_reason)
        if override_reason is not None:
            note = ('<!-- reprise-override: %s %s %s -->\n\n**Fusion confirmee par presence operateur** '
                    'sur `%s` (base `%s`, CI `%s`).\n\nMotif : %s'
                    % (who['actor'], head_sha, method, head_sha[:12], base, ci_before, override_reason))
            try:
                _request(who, 'POST', '/repos/%s/issues/%d/comments' % (repo, number), {'body': note},
                         op='pull.merge', repo=repo, review_grant=grant, **kwargs)
                store.set_override_note(key, merge_sha, 'posted')
            except Exception as exc:
                message = str(exc) if isinstance(exc, reprise_gh.GhError) else type(exc).__name__
                store.set_override_note(key, merge_sha, 'failed: %s' % message[:200])
                _audit(who, 'POST', '/repos/%s/issues/%d/comments' % (repo, number), 'override_comment_failed',
                       error=message, kwargs=kwargs, op='pull.merge', merge_sha=merge_sha)
    store.resolve_merge_request(key, number, head_sha, 'merged', who['actor'], merge_sha=merge_sha)
    result = {'status': status, 'merged': True, 'repo': key, 'number': number,
              'head_sha': head_sha, 'merge_sha': merge_sha, 'base': base, 'ci_before': ci_before,
              'override': is_override}
    if isinstance(merge_sha, str) and _SHA_RE.match(merge_sha):
        result.update(_safe_ci(who, store, key, number, merge_sha, **kwargs))
    return result


def ci_sweep(who, store, repo=None, **kwargs):
    """Repasse sur les fusions pending (et rouges sans issue) ; op ci.sweep."""
    if repo is not None:
        repo = reprise_gh.repo_slug(repo).lower()
    policy = reprise_gh.load_policy(kwargs.get('policy_path'), registry_path=kwargs.get('registry_path'))
    decision, reason, rule = reprise_gh.decide(policy, who['actor'], 'ci.sweep', repo, who['auth'])
    if decision != 'allow':
        _audit(who, 'SWEEP', repo or '*', 'refused', kwargs=kwargs, op='ci.sweep', decision=decision,
               reason=reason, rule=rule)
        raise reprise_gh.GhError('ci-sweep refuse pour « %s » (%s)' % (who['actor'], reason))
    results = []
    for row in store.ci_candidates(repo):
        result = _safe_ci(who, store, row['repo'], row['number'], row['merge_sha'], **kwargs)
        results.append(dict(row, **result))
    return results
