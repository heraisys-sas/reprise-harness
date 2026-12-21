# -*- coding: utf-8 -*-
"""Socle du travail sur issue pilote par Reprise (#299, lot L1).

Reprise exposera aux harness trois outils MCP (reprise_issue_take / save /
finish) ; Reprise seul manipule git et GitHub. Ce module en est le socle,
sans aucun appel reseau ni git :

- registre SQLite `gh-work.sqlite` (0600, dossier 0700, liens symboliques
  refuses) : tables `work_issues` (une ligne par issue) et `work_ops`
  (cles d'idempotence par acteur) ;
- machine a etats formelle (`TRANSITIONS`) : toute transition hors table est
  refusee par une exception typee ;
- reservation atomique (BEGIN IMMEDIATE + UPDATE/INSERT avec rowcount == 1) ;
- bail renouvele a chaque operation reussie du proprietaire ; `gc(now)` ne
  libere que les baux expires, jamais sur l'absence de commit ;
- verrou flock non bloquant dans le common-dir git fourni.

Les refus portent une phrase fixe actionnable, sans chemin prive ni secret.
Le parametre `harness` sera lu dans le registre des jetons (reprise_gh_actors)
en L3 ; il n'est jamais fourni par un argument d'outil.

Convention du depot : compatible Python 3.9, zero dependance.
"""
import errno
import fcntl
import hashlib
import json
import os
import sqlite3
import stat
import time
from contextlib import contextmanager

import reprise_gh_actors
import reprise_gh_state
import sqlite_wal_kit

DEFAULT_WORK_PATH = reprise_gh_state.DEFAULT_STATE_PATH
DEFAULT_LEASE_SECONDS = 24 * 3600
LOCK_NAME = 'reprise-issue-work.lock'

CLAIM_PENDING = 'claim_pending'
TAKEN = 'taken'
SAVE_PENDING = 'save_pending'
FINISH_PENDING = 'finish_pending'
FINISHED = 'finished'
HANDOFF = 'handoff'
MERGED = 'merged'
RELEASED = 'released'
STATES = (CLAIM_PENDING, TAKEN, SAVE_PENDING, FINISH_PENDING, FINISHED, HANDOFF, MERGED, RELEASED)
ACTIVE_STATES = tuple(s for s in STATES if s != RELEASED)

# Table formelle des transitions autorisees (from -> {to}). Aucune autre.
TRANSITIONS = {
    RELEASED: frozenset({CLAIM_PENDING}),                      # reservation (ou absence de ligne)
    CLAIM_PENDING: frozenset({TAKEN, RELEASED}),               # succes / echec (etat precedent)
    TAKEN: frozenset({SAVE_PENDING, FINISH_PENDING, MERGED, RELEASED}),
    SAVE_PENDING: frozenset({TAKEN, RELEASED}),                # succes ou echec -> taken
    FINISH_PENDING: frozenset({FINISHED, HANDOFF, TAKEN, RELEASED}),  # echec -> taken
    FINISHED: frozenset({MERGED, RELEASED}),
    HANDOFF: frozenset({CLAIM_PENDING, RELEASED}),            # handoff vaut liberation : reservable par tous
    MERGED: frozenset({RELEASED}),
}
# Etat precedent d'un etat *_pending, rejoint sur echec.
PENDING_PREVIOUS = {CLAIM_PENDING: RELEASED, SAVE_PENDING: TAKEN, FINISH_PENDING: TAKEN}
# Transitions du proprietaire qui achevent une operation reussie : elles renouvellent le bail.
_RENEWING = frozenset({(CLAIM_PENDING, TAKEN), (SAVE_PENDING, TAKEN),
                       (FINISH_PENDING, FINISHED), (FINISH_PENDING, HANDOFF)})
# Etats ou le proprietaire qui reprend son issue recoit la ligne courante (bail renouvele).
_OWNER_WORKING = frozenset({CLAIM_PENDING, TAKEN, SAVE_PENDING, FINISH_PENDING})

OP_STATES = ('pending', 'succeeded', 'failed', 'unknown')
_OP_FINAL = ('succeeded', 'failed', 'unknown')

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS work_issues (
        repo TEXT NOT NULL, number INTEGER NOT NULL, actor TEXT NOT NULL, harness TEXT NOT NULL,
        token_id TEXT, branch TEXT, worktree TEXT, base_sha TEXT, head_sha TEXT,
        state TEXT NOT NULL, pull INTEGER, lease_until REAL NOT NULL,
        created_at REAL NOT NULL, updated_at REAL NOT NULL, perimeter_json TEXT,
        PRIMARY KEY (repo, number))""",
    """CREATE TABLE IF NOT EXISTS work_ops (
        key TEXT NOT NULL, actor TEXT NOT NULL, repo TEXT, number INTEGER, op TEXT NOT NULL,
        args_sha256 TEXT NOT NULL, state TEXT NOT NULL, result_json TEXT,
        created_at REAL NOT NULL, updated_at REAL NOT NULL,
        PRIMARY KEY (actor, key))""",
)
_ISSUE_COLUMNS = ('repo', 'number', 'actor', 'harness', 'token_id', 'branch', 'worktree', 'base_sha',
                  'head_sha', 'state', 'pull', 'lease_until', 'created_at', 'updated_at', 'perimeter_json')
_UPDATABLE = frozenset({'token_id', 'branch', 'worktree', 'base_sha', 'head_sha', 'pull', 'perimeter_json'})
# Colonnes ajoutees apres la creation du schema : migration idempotente a l'ouverture.
_ISSUE_MIGRATIONS = (('perimeter_json', 'TEXT'),)


class WorkError(Exception):
    """Refus type : phrase fixe actionnable (sans chemin prive ni secret)."""
    message = "Operation refusee par Reprise."

    def __init__(self, message=None):
        super(WorkError, self).__init__(message or self.message)


class StoreError(WorkError):
    message = "Le registre de travail Reprise est inutilisable ; signale-le a l'operateur."


class TransitionRefused(WorkError):
    message = "Transition d'etat refusee : reprends l'issue avec reprise_issue_take."


class IssueTaken(WorkError):
    def __init__(self, harness):
        super(IssueTaken, self).__init__('issue déjà prise par %s' % harness)
        self.harness = harness


class NotOwner(WorkError):
    message = "Tu ne detiens pas cette issue : reserve-la d'abord avec reprise_issue_take."


class LeaseExpired(WorkError):
    message = "Ta reservation de cette issue a expire : reprends-la avec reprise_issue_take."


class UnknownIssue(WorkError):
    message = "Issue inconnue du registre de travail : reserve-la d'abord avec reprise_issue_take."


class IdempotencyConflict(WorkError):
    message = "Cle d'idempotence deja utilisee avec d'autres arguments : choisis une nouvelle cle."


class UnknownOperation(WorkError):
    message = "Cle d'idempotence inconnue : relance l'operation avec begin."


class OperationBusy(WorkError):
    message = 'une autre opération est en cours, réessaie dans une minute'


def args_sha256(args):
    """Empreinte canonique des arguments d'une operation."""
    try:
        encoded = json.dumps(args, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    except (TypeError, ValueError):
        raise WorkError("Arguments d'operation non serialisables en JSON.") from None
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


def _check_transition(from_state, to_state):
    if to_state not in STATES or to_state not in TRANSITIONS.get(from_state, ()):
        raise TransitionRefused()


def _row_dict(row):
    return dict(zip(_ISSUE_COLUMNS, row)) if row else None


def _now(now):
    return time.time() if now is None else float(now)


class WorkStore(object):
    """Registre gh-state.sqlite (ancien gh-work.sqlite importe) : issues en cours et cles d'idempotence."""

    def __init__(self, path=None, lease_seconds=DEFAULT_LEASE_SECONDS):
        if not (isinstance(lease_seconds, (int, float)) and lease_seconds > 0):
            raise WorkError('Duree de bail invalide : nombre de secondes positif attendu.')
        self.lease_seconds = float(lease_seconds)
        self.path = os.path.abspath(path or DEFAULT_WORK_PATH)
        directory = os.path.dirname(self.path)
        try:
            reprise_gh_actors._private_dir(directory)
            if os.path.islink(directory):
                raise StoreError('Le dossier du registre de travail ne doit pas etre un lien symbolique.')
        except reprise_gh_actors.ActorError:
            raise StoreError('Le dossier du registre de travail doit etre prive (0700).') from None
        try:
            descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise StoreError('Le registre de travail ne doit pas etre un lien symbolique.') from None
            raise StoreError() from None
        try:
            info = os.fstat(descriptor)
        finally:
            os.close(descriptor)
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
            raise StoreError('Le registre de travail doit etre un fichier prive (0600).')
        self.db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        sqlite_wal_kit.check_component_version(self.db, 'gh_work', 1)
        sqlite_wal_kit.enable_wal(self.db)
        for statement in SCHEMA:
            self.db.execute(statement)
        self._migrate()
        sqlite_wal_kit.ensure_schema_migrations(self.db, 'gh_work', 1)
        reprise_gh_state.migrate_legacy_tables(
            self.db, self.path, reprise_gh_state.LEGACY_WORK_FILENAME,
            ('work_issues', 'work_ops'),
        )

    def _migrate(self):
        """Ajoute les colonnes manquantes d'un registre anterieur (idempotent, concurrent-safe)."""
        for name, kind in _ISSUE_MIGRATIONS:
            present = [r[1] for r in self.db.execute('PRAGMA table_info(work_issues)')]
            if name in present:
                continue
            try:
                self.db.execute('ALTER TABLE work_issues ADD COLUMN %s %s' % (name, kind))
            except sqlite3.OperationalError:
                # Ajout concurrent par une autre ouverture : verifier plutot que masquer.
                if name not in [r[1] for r in self.db.execute('PRAGMA table_info(work_issues)')]:
                    raise StoreError() from None

    def close(self):
        self.db.close()

    # -- transactions -------------------------------------------------------
    @contextmanager
    def _immediate(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
        except BaseException:
            self.db.execute('ROLLBACK')
            raise
        else:
            self.db.execute('COMMIT')

    def _get(self, repo, number):
        row = self.db.execute('SELECT %s FROM work_issues WHERE repo=? AND number=?' % ', '.join(_ISSUE_COLUMNS),
                              (repo, number)).fetchone()
        return _row_dict(row)

    def _update(self, row, to_state, now, lease_until=None, fields=None):
        """UPDATE garde par l'etat lu ; rowcount == 1 sinon refus."""
        _check_transition(row['state'], to_state)
        values = dict(fields or {})
        unknown = set(values) - _UPDATABLE
        if unknown:
            raise WorkError('Champ de travail non modifiable.')
        values['state'] = to_state
        values['updated_at'] = now
        if lease_until is not None:
            values['lease_until'] = lease_until
        names = sorted(values)
        cursor = self.db.execute(
            'UPDATE work_issues SET %s WHERE repo=? AND number=? AND state=?'
            % ', '.join('%s=?' % name for name in names),
            [values[name] for name in names] + [row['repo'], row['number'], row['state']])
        if cursor.rowcount != 1:
            raise TransitionRefused()
        updated = dict(row)
        updated.update(values)
        return updated

    # -- lecture ------------------------------------------------------------
    def issue(self, repo, number):
        return self._get(repo, number)

    def expired(self, row, now):
        return now > row['lease_until']

    # -- reservation --------------------------------------------------------
    def claim(self, repo, number, actor, harness, token_id=None, now=None):
        """Reserve l'issue (-> claim_pending). Une seule reservation gagne.

        `harness` vient du registre des jetons (reprise_gh_actors, branche en L3),
        jamais d'un argument d'outil MCP. Une issue en handoff vaut liberation :
        tout acteur (ancien compris) la reserve sans attendre le bail.
        Un autre acteur dont le bail court encore -> IssueTaken. Un bail expire
        passe d'abord par X -> released (dans la meme transaction), puis
        released -> claim_pending. Le proprietaire qui reprend son issue active
        recoit la ligne courante, bail renouvele (`already` = True).
        """
        now = _now(now)
        lease_until = now + self.lease_seconds
        with self._immediate():
            row = self._get(repo, number)
            if row is None:
                cursor = self.db.execute(
                    'INSERT OR IGNORE INTO work_issues (repo, number, actor, harness, token_id, state, '
                    'lease_until, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)',
                    (repo, number, actor, harness, token_id, CLAIM_PENDING, lease_until, now, now))
                if cursor.rowcount != 1:
                    raise TransitionRefused()
                return dict(self._get(repo, number), already=False)
            if row['state'] not in (RELEASED, HANDOFF) and not self.expired(row, now):
                if row['actor'] != actor:
                    raise IssueTaken(row['harness'])
                if row['state'] not in _OWNER_WORKING:
                    raise TransitionRefused()
                self.db.execute('UPDATE work_issues SET lease_until=?, updated_at=? WHERE repo=? AND number=?',
                                (lease_until, now, repo, number))
                return dict(self._get(repo, number), already=True)
            if row['state'] not in (RELEASED, HANDOFF):
                row = self._update(row, RELEASED, now)  # bail expire : liberation tracee par la table
            _check_transition(row['state'], CLAIM_PENDING)
            cursor = self.db.execute(
                'UPDATE work_issues SET actor=?, harness=?, token_id=?, branch=NULL, worktree=NULL, '
                'base_sha=NULL, head_sha=NULL, pull=NULL, perimeter_json=NULL, state=?, lease_until=?, created_at=?, updated_at=? '
                'WHERE repo=? AND number=? AND state=?',
                (actor, harness, token_id, CLAIM_PENDING, lease_until, now, now, repo, number, row['state']))
            if cursor.rowcount != 1:
                raise TransitionRefused()
            return dict(self._get(repo, number), already=False)

    # -- transitions du proprietaire ------------------------------------------
    def advance(self, repo, number, actor, to_state, now=None, **fields):
        """Transition demandee par l'acteur proprietaire (bail en cours)."""
        now = _now(now)
        with self._immediate():
            row = self._get(repo, number)
            if row is None:
                raise UnknownIssue()
            if row['state'] == RELEASED or row['actor'] != actor:
                if row['state'] != RELEASED and not self.expired(row, now):
                    raise IssueTaken(row['harness'])
                raise NotOwner()
            if self.expired(row, now):
                raise LeaseExpired()
            renew = (row['state'], to_state) in _RENEWING
            return self._update(row, to_state, now, now + self.lease_seconds if renew else None, fields)

    def fail(self, repo, number, actor, now=None):
        """Echec d'une operation *_pending : retour a l'etat precedent, sans renouveler le bail."""
        now = _now(now)
        with self._immediate():
            row = self._get(repo, number)
            if row is None:
                raise UnknownIssue()
            if row['actor'] != actor or row['state'] == RELEASED:
                raise NotOwner()
            if row['state'] not in PENDING_PREVIOUS:
                raise TransitionRefused()
            return self._update(row, PENDING_PREVIOUS[row['state']], now)

    def touch(self, repo, number, actor, now=None):
        """Operation reussie sans changement d'etat (ex. lecture) : renouvelle le bail."""
        now = _now(now)
        with self._immediate():
            row = self._get(repo, number)
            if row is None:
                raise UnknownIssue()
            if row['actor'] != actor or row['state'] in (RELEASED, HANDOFF):
                raise NotOwner()
            if self.expired(row, now):
                raise LeaseExpired()
            self.db.execute('UPDATE work_issues SET lease_until=?, updated_at=? WHERE repo=? AND number=? AND state=?',
                            (now + self.lease_seconds, now, repo, number, row['state']))
            return self._get(repo, number)

    # -- transitions systeme (Reprise) ----------------------------------------
    def mark_merged(self, repo, number, pull=None, now=None):
        now = _now(now)
        with self._immediate():
            row = self._get(repo, number)
            if row is None:
                raise UnknownIssue()
            return self._update(row, MERGED, now, fields={'pull': pull} if pull is not None else None)

    def release(self, repo, number, now=None):
        now = _now(now)
        with self._immediate():
            row = self._get(repo, number)
            if row is None:
                raise UnknownIssue()
            return self._update(row, RELEASED, now)

    def rows(self, states=None):
        """Lignes du registre (dicts), filtrees par etat si demande (lecture seule, #299 L6)."""
        query = 'SELECT %s FROM work_issues' % ', '.join(_ISSUE_COLUMNS)
        params = ()
        if states:
            query += ' WHERE state IN (%s)' % ', '.join('?' for _ in states)
            params = tuple(states)
        return [_row_dict(row) for row in self.db.execute(query + ' ORDER BY repo, number', params).fetchall()]

    def release_expired(self, repo, number, now=None):
        """Libere une seule issue si son bail est TOUJOURS expire (relu dans la transaction).

        Retour : la ligne liberee, ou None (bail renouvele entre-temps, deja liberee, inconnue).
        """
        now = _now(now)
        with self._immediate():
            row = self._get(repo, number)
            if row is None or row['state'] == RELEASED or not row['lease_until'] < now:
                return None
            return self._update(row, RELEASED, now)

    def gc(self, now=None):
        """Libere les issues dont le bail est expire (aucun appel depuis la duree du bail).

        Ne lit que `state` et `lease_until` : l'absence de commit ne libere jamais.
        """
        now = _now(now)
        released = []
        with self._immediate():
            rows = self.db.execute(
                'SELECT %s FROM work_issues WHERE state != ? AND lease_until < ?' % ', '.join(_ISSUE_COLUMNS),
                (RELEASED, now)).fetchall()
            for row in rows:
                self._update(_row_dict(row), RELEASED, now)
                released.append((row[0], row[1]))
        return released

    # -- idempotence ----------------------------------------------------------
    def begin_op(self, actor, key, op, args, repo=None, number=None, now=None):
        """Persiste la cle AVANT execution.

        Retour : {'status': 'new'} (a executer), ou l'etat enregistre
        {'status': 'pending'|'succeeded'|'failed'|'unknown', 'result': ...}.
        Meme cle avec un autre op ou d'autres arguments -> IdempotencyConflict.
        """
        if not isinstance(key, str) or not key or len(key) > 200:
            raise WorkError("Cle d'idempotence invalide : texte non vide de 200 caracteres au plus.")
        now = _now(now)
        digest = args_sha256(args)
        with self._immediate():
            row = self.db.execute('SELECT op, args_sha256, state, result_json FROM work_ops WHERE actor=? AND key=?',
                                  (actor, key)).fetchone()
            if row is None:
                cursor = self.db.execute(
                    'INSERT OR IGNORE INTO work_ops VALUES (?,?,?,?,?,?,?,?,?,?)',
                    (key, actor, repo, number, op, digest, 'pending', None, now, now))
                if cursor.rowcount != 1:
                    raise TransitionRefused()
                return {'status': 'new'}
        if row[0] != op or row[1] != digest:
            raise IdempotencyConflict()
        return {'status': row[2], 'result': json.loads(row[3]) if row[3] is not None else None}

    def finish_op(self, actor, key, state, result=None, now=None):
        """Enregistre l'issue d'une operation : pending -> succeeded|failed|unknown ; unknown -> succeeded|failed."""
        if state not in _OP_FINAL:
            raise WorkError("Etat d'operation invalide : succeeded, failed ou unknown attendu.")
        now = _now(now)
        encoded = json.dumps(result, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        with self._immediate():
            row = self.db.execute('SELECT state, result_json FROM work_ops WHERE actor=? AND key=?',
                                  (actor, key)).fetchone()
            if row is None:
                raise UnknownOperation()
            current = row[0]
            if current in ('succeeded', 'failed'):
                if current == state and row[1] == encoded:
                    return {'status': current, 'result': result}
                raise IdempotencyConflict('Operation deja terminee : son resultat ne peut plus changer.')
            if current == 'unknown' and state == 'unknown':
                raise TransitionRefused("Reconciliation attendue : enregistre succeeded ou failed avec preuve.")
            cursor = self.db.execute(
                'UPDATE work_ops SET state=?, result_json=?, updated_at=? WHERE actor=? AND key=? AND state=?',
                (state, encoded, now, actor, key, current))
            if cursor.rowcount != 1:
                raise TransitionRefused()
        return {'status': state, 'result': result}

    def op(self, actor, key):
        row = self.db.execute('SELECT op, args_sha256, state, result_json, repo, number FROM work_ops '
                              'WHERE actor=? AND key=?', (actor, key)).fetchone()
        if row is None:
            return None
        return {'op': row[0], 'args_sha256': row[1], 'state': row[2],
                'result': json.loads(row[3]) if row[3] is not None else None, 'repo': row[4], 'number': row[5]}


@contextmanager
def operation_lock(common_dir):
    """Verrou flock non bloquant dans le common-dir git ; occupe -> OperationBusy."""
    if not isinstance(common_dir, str) or not os.path.isabs(common_dir):
        raise WorkError('Dossier git commun invalide : chemin absolu attendu.')
    try:
        info = os.lstat(common_dir)
    except OSError:
        raise WorkError('Dossier git commun introuvable.') from None
    if not stat.S_ISDIR(info.st_mode):
        raise WorkError('Dossier git commun invalide : dossier reel attendu.')
    try:
        descriptor = os.open(os.path.join(common_dir, LOCK_NAME),
                             os.O_WRONLY | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise WorkError('Le verrou de travail ne doit pas etre un lien symbolique.') from None
        raise WorkError('Verrou de travail inaccessible.') from None
    with os.fdopen(descriptor, 'a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError) as exc:
            if isinstance(exc, BlockingIOError) or exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                raise OperationBusy() from None
            raise WorkError('Verrou de travail inaccessible.') from None
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
