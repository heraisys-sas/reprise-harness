"""Durable admission receipts. No transaction spans an external call."""
import delegation_notifications
import hashlib
import json
import os
import sqlite3
import subprocess
import time
import uuid
from pathlib import Path


class ContinuationRequiresSha256(ValueError):
    """A page offset beyond 0 was requested without the result_sha256 of the first page."""


def _read_text_bounded(path, limit=4096):
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        return handle.read(limit)


def _root_git_context(root):
    """Best-effort read-only (branch, short_sha) from .git/HEAD without subprocesses."""
    try:
        root_path = Path(root)
        dot_git = root_path / ".git"
        if dot_git.is_file():
            raw = _read_text_bounded(dot_git).strip()
            if not raw.startswith("gitdir:"):
                return None
            git_dir = Path(raw[len("gitdir:"):].strip())
            if not git_dir.is_absolute():
                git_dir = root_path / git_dir
            git_dir = git_dir.resolve(strict=True)
        elif dot_git.is_dir():
            git_dir = dot_git
        else:
            return None
        common_dir = git_dir
        commondir_file = git_dir / "commondir"
        if commondir_file.is_file():
            common_raw = _read_text_bounded(commondir_file).strip()
            if common_raw:
                candidate = Path(common_raw)
                if not candidate.is_absolute():
                    candidate = git_dir / candidate
                common_dir = candidate.resolve(strict=True)
        head = _read_text_bounded(git_dir / "HEAD").strip()
        if not head:
            return None
        if head.startswith("ref:"):
            ref = head[4:].strip()
            if not ref:
                return None
            branch = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
            sha = None
            for base in (git_dir, common_dir):
                base_resolved = base.resolve()
                ref_path = (base_resolved / ref).resolve()
                if not ref_path.is_relative_to(base_resolved):
                    continue
                if ref_path.is_file():
                    sha = _read_text_bounded(ref_path).strip()
                    if sha:
                        break
            if not sha:
                packed = common_dir / "packed-refs"
                if packed.is_file():
                    with packed.open("r", encoding="utf-8", errors="replace") as handle:
                        for line in handle:
                            line = line.strip()
                            if not line or line.startswith("#") or line.startswith("^"):
                                continue
                            parts = line.split(" ", 1)
                            if len(parts) == 2 and parts[1] == ref:
                                sha = parts[0]
                                break
            short_sha = sha[:7] if sha else "unborn"
            return (branch, short_sha)
        return ("detached", head[:7])
    except OSError:
        return None


def folder_files(folder):
    """#682 : fichiers réguliers suivis par git sous ce dossier, chemins relatifs à lui, triés."""
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    try:
        listed = subprocess.run(['git', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null',
                                 'ls-files', '-z'], cwd=str(folder), env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=60, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    folder = Path(folder).resolve()
    names = sorted(set(filter(None, os.fsdecode(listed).split('\0'))))
    return [name for name in names if not (folder / name).is_symlink() and (folder / name).is_file()
            and (folder / name).resolve().is_relative_to(folder)]


def _folder_sha256(folder):
    """Une empreinte par dossier : la liste d'entrées reste bornée, tout changement d'un fichier suivi se voit."""
    names = folder_files(folder)
    if not names:
        raise ValueError("Folder without any git-tracked file in paths: list its files instead")
    total = hashlib.sha256()
    for name in names:
        content = hashlib.sha256()
        with (folder / name).open("rb") as source:
            for chunk in iter(lambda: source.read(65536), b""):
                content.update(chunk)
        total.update(os.fsencode(name) + b"\0" + content.digest())
    return total.hexdigest()


def file_evidence(root, paths=None, file_paths=None):
    evidence = []
    root = Path(root).resolve(strict=True)
    for project_relative, names in ((True, paths or []), (False, file_paths or [])):
        if not isinstance(names, list) or len(names) > 30:
            raise ValueError("Bounded file path list required")
        for name in names:
            if not isinstance(name, str) or not name:
                raise ValueError("File path required")
            if project_relative and Path(name).is_absolute():
                raise ValueError("Project-relative path required")
            path = (root / name) if project_relative else Path(name)
            if project_relative:
                # Forme vérifiée avant résolution, détail des OSError masqué : un chemin
                # hors projet ne révèle ni son existence ni un chemin privé (#298).
                if not Path(os.path.normpath(path)).is_relative_to(root):
                    raise ValueError("Project-relative path required")
                try:
                    path = path.resolve(strict=True)
                except OSError:
                    # Diagnostic lisible (#339) : cite project_root résolu, branche et commit
                    # sans exposer les détails OSError ou cibles hors projet.
                    git_ctx = _root_git_context(root)
                    branch, commit = git_ctx if git_ctx else ("unknown", "unknown")
                    raise ValueError(
                        "Project file not found (project_root=%s, branch=%s, commit=%s)"
                        % (root, branch, commit)
                    ) from None
            else:
                path = path.resolve(strict=True)
            if project_relative and not path.is_relative_to(root):
                raise ValueError("Project-relative path required")
            if path.is_dir():
                evidence.append({"path": str(path), "sha256": _folder_sha256(path)})
                continue
            if not path.is_file():
                raise ValueError("Regular file or folder required")
            if path.stat().st_size > 31457280:
                raise ValueError("File larger than 30 MB: %s" % path.name)
            fingerprint = hashlib.sha256()
            with path.open("rb") as source:
                remaining = 31457281
                while remaining:
                    chunk = source.read(min(65536, remaining))
                    if not chunk:
                        break
                    fingerprint.update(chunk)
                    remaining -= len(chunk)
                if remaining == 0:
                    raise ValueError("File grew beyond 30 MB")
            evidence.append({"path": str(path), "sha256": fingerprint.hexdigest()})
    return evidence


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def _guarded_snapshot(value):
    """Detach the JSON value before any transaction wait or policy check."""
    return json.loads(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                 separators=(',', ':'), allow_nan=False))


class GuardedHandoff:
    """Private in-memory handoff, not a capability or an authentication boundary.

    File evidence contains hashes, not immutable copies of file contents. The
    future dispatcher must use this exact snapshot and revalidate file inputs.
    """
    __slots__ = ('__snapshot',)

    def __init__(self, snapshot):
        object.__setattr__(self, '_GuardedHandoff__snapshot', snapshot)

    def __setattr__(self, name, value):
        raise AttributeError('Handoff is immutable')

    def __repr__(self):
        return '<GuardedHandoff redacted>'

    @property
    def snapshot_json(self):
        """Canonical immutable bytes for the trusted future dispatcher."""
        return self.__snapshot


def validate_key(key):
    if not isinstance(key, str) or not key.strip() or len(key) > 128:
        raise ValueError('Persist a nonempty request_key (at most 128 characters) before sending')


# Statuses that prove no input was delivered (or that a result exists), so an equivalent
# delegation may be requested again under a new key. blocked_owner and blocked_session are only
# emitted before the turn is submitted ("no turn submitted"); blocked_permission is not listed
# because it also covers a human approval requested mid-turn. Anything else stays uncertain.
# `interrupted` is terminal but the work was not achieved: recorded, never finished.
# return_channel_unavailable / admissibility_refused : portes de expert_mcp._call, toujours
# avant tout envoi (#296) ; un refus prouvé avant envoi n'est jamais incertain.
# admitted (#288) : admission asynchrone prouvée (tâche enfilée, inbox écrite) ;
# la réponse se lit par wait_result, jamais par un re-dispatch.
# dispatch_refused (#308) : refus du holder ChatGPT avant la frontière
# irréversible (attempted false) ; rien n'est parti, next_action 'redelegate'.
# no_admissible_route (#827) : refus avant envoi lorsque la chaîne automatique
# ne trouve aucun backend admissible (dispatched False).
RECORDED_STATUSES = ('finished', 'interrupted', 'quota_blocked', 'blocked_auth', 'billing_unverified',
                     'engine_unavailable', 'busy', 'blocked_owner', 'blocked_session',
                     'return_channel_unavailable', 'admissibility_refused', 'admitted',
                     'dispatch_refused', 'no_admissible_route')
# A submitted native turn whose outcome is not captured yet. Not recorded: no acknowledgement,
# no collection, and no equivalent redispatch before reconciliation.
RUNNING_STATUSES = ('running', 'awaiting_approval')
# Native reconciliation phases. `finished` and `interrupted` are terminal; `owner_unavailable`
# keeps the uncertainty instead of inventing a result.
PHASES = ('starting', 'active', 'awaiting_approval', 'finished', 'interrupted',
          'owner_unavailable', 'unknown', 'oversized_capture')
NEXT_ACTIONS = {'starting': 'reconcile', 'active': 'reconcile', 'awaiting_approval': 'reconcile',
                'finished': 'collect', 'interrupted': 'collect', 'owner_unavailable': 'collect',
                'unknown': 'reconcile', 'oversized_capture': 'collect'}
TURN_FIELDS = ('thread_id', 'turn_id', 'phase', 'work_completed', 'terminal_evidence',
               'pending_method', 'owner', 'started_at', 'deadline_at', 'last_event_at',
               'last_event', 'event_count', 'context')
RECEIPT_FORMAT = 'receipt-json-v1'
LOOKUP_PROPERTIES = {
    'request_key': {'type': 'string', 'minLength': 1, 'maxLength': 128, 'pattern': r'\S'},
    'acknowledge': {'type': 'boolean'},
}
PAGE_PROPERTIES = {
    'offset': {'type': 'integer', 'minimum': 0, 'default': 0},
    'max_chars': {'type': 'integer', 'minimum': 1, 'maximum': 6000, 'default': 6000},
    'result_sha256': {'type': 'string', 'minLength': 64, 'maxLength': 64,
                      'pattern': '^[0-9a-fA-F]{64}$'},
}
LOOKUP_SCHEMA = {
    'type': 'object',
    'oneOf': [
        {'properties': LOOKUP_PROPERTIES | {'view': {'const': 'full', 'default': 'full'}},
         'additionalProperties': False,
         'anyOf': [{'properties': {'acknowledge': {'const': False}}},
                   {'required': ['request_key']}]},
        {'properties': LOOKUP_PROPERTIES | {'view': {'const': 'receipt'}},
         'required': ['view', 'request_key'], 'additionalProperties': False},
        {'properties': LOOKUP_PROPERTIES | PAGE_PROPERTIES | {
            'view': {'const': 'page'}, 'acknowledge': {'const': False}},
         'required': ['view', 'request_key'], 'additionalProperties': False,
         'anyOf': [{'properties': {'offset': {'const': 0}}},
                   {'required': ['result_sha256']}]},
    ],
}


def json_integer(value):
    return type(value) is int or type(value) is float and value.is_integer()


def validate_lookup(args):
    if not isinstance(args, dict) or args.keys() - (
            LOOKUP_PROPERTIES.keys() | PAGE_PROPERTIES.keys() | {'view'}):
        raise ValueError('Invalid lookup arguments')
    view = args.get('view', 'full')
    if view not in ('full', 'receipt', 'page'):
        raise ValueError('Invalid receipt view')
    if 'request_key' in args:
        validate_key(args['request_key'])
    acknowledge = args.get('acknowledge', False)
    if type(acknowledge) is not bool:
        raise ValueError('acknowledge must be a JSON boolean (true/false), received '
                         + type(acknowledge).__name__)
    if (view != 'full' or args.get('acknowledge')) and 'request_key' not in args:
        raise ValueError('A request_key is required')
    if view != 'page':
        if args.keys() & PAGE_PROPERTIES.keys():
            raise ValueError('Pagination arguments require page view')
        return view
    if args.get('acknowledge', False):
        raise ValueError('Pages cannot acknowledge a receipt')
    offset, maximum = args.get('offset', 0), args.get('max_chars', 6000)
    if not json_integer(offset) or offset < 0:
        raise ValueError('Nonnegative integer offset required')
    if not json_integer(maximum) or not 1 <= maximum <= 6000:
        raise ValueError('Integer max_chars from 1 to 6000 required')
    expected = args.get('result_sha256')
    if 'result_sha256' in args and (
            not isinstance(expected, str) or len(expected) != 64
            or any(c not in '0123456789abcdefABCDEF' for c in expected)):
        raise ValueError('SHA-256 must contain 64 hexadecimal characters')
    if offset and expected is None:
        raise ContinuationRequiresSha256('Continuation requires result_sha256: repeat the call with the result_sha256 returned by the first page or receipt')
    return view


def next_action(state, phase):
    if state == 'recorded':
        return 'collect'
    return NEXT_ACTIONS.get(phase, 'reconcile')


def resumable_cut(result):
    """Tour dsh arrêté au délai dont la session peut être poursuivie."""
    return (result.get('status') == 'timed_out' and result.get('backend') == 'dsh'
            and result.get('resumable') is True and bool(result.get('thread_id')))


def receipt_view(receipt):
    result = receipt.get('result')
    text = None if result is None else json.dumps(
        result, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    manifest = {name: receipt.get(name) for name in
                ('status', 'request_key', 'state', 'attempt_id', 'phase', 'next_action',
                 'turn_completed', 'terminal_evidence', 'thread_id', 'turn_id')}
    manifest.update(
        acknowledged=bool(receipt.get('acknowledged', False)),
        available=text is not None, format=RECEIPT_FORMAT,
        total_length=None if text is None else len(text),
        result_sha256=None if text is None else hashlib.sha256(text.encode('utf-8')).hexdigest())
    return manifest, text


class Store:
    def __init__(self, db, scope, now=None):
        self.db, self.scope = db, scope
        self.now = now or time.time
        self.active_key = None
        with db:
            db.execute('''CREATE TABLE IF NOT EXISTS delegation_requests(
                scope TEXT, request_key TEXT, identity TEXT NOT NULL, signature TEXT NOT NULL,
                parent TEXT, root TEXT NOT NULL, depth INTEGER NOT NULL, attempt TEXT NOT NULL,
                state TEXT NOT NULL, result TEXT, acknowledged INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(scope,request_key))''')
            db.execute('''CREATE TABLE IF NOT EXISTS delegation_turns(
                scope TEXT, request_key TEXT, attempt TEXT NOT NULL, thread_id TEXT, turn_id TEXT,
                phase TEXT NOT NULL, work_completed INTEGER NOT NULL DEFAULT 0,
                terminal_evidence TEXT, pending_method TEXT, owner TEXT, started_at REAL,
                deadline_at REAL, last_event_at REAL, last_event TEXT,
                event_count INTEGER NOT NULL DEFAULT 0, events TEXT NOT NULL DEFAULT '[]',
                updated_at REAL, context TEXT, PRIMARY KEY(scope,request_key))''')
            # Migrations additives tolérantes à la course inter-connexions (#525) :
            # une autre connexion peut poser la colonne entre notre PRAGMA et notre
            # ALTER ; « duplicate column name » est alors une réussite, pas une erreur.
            def _add_column(table, column, decl):
                try:
                    db.execute(f'ALTER TABLE {table} ADD COLUMN {column} {decl}')
                except sqlite3.OperationalError as error:
                    if 'duplicate column name' not in str(error):
                        raise
                    present = {row[1] for row in db.execute(f'PRAGMA table_info({table})')}
                    if column not in present:
                        raise
            if 'context' not in {row[1] for row in db.execute('PRAGMA table_info(delegation_turns)')}:
                _add_column('delegation_turns', 'context', 'TEXT')
            if 'admitted_owner' not in {row[1] for row in db.execute('PRAGMA table_info(delegation_requests)')}:
                # Issue #265 : propriétaire vivant de l'admission ; NULL = ligne héritée.
                _add_column('delegation_requests', 'admitted_owner', 'TEXT')
            delegation_notifications.install(db)
            self._reconcile_awaiting_human_locked()

    def reconcile_awaiting_human(self):
        """One-shot, idempotent backfill (issue #53): receipts persisted before the
        awaiting_human state existed are reclassified from indeterminate; replay changes nothing."""
        self._require_fresh_write_transaction()
        with self.db:
            self._reconcile_awaiting_human_locked()

    def _reconcile_awaiting_human_locked(self):
        """Backfill lui-même ; l'appelant possède la transaction (Store.__init__ ou wrapper gardé)."""
        self.db.execute("UPDATE delegation_requests SET state='awaiting_human'"
                        " WHERE state='indeterminate' AND json_extract(result,'$.status')='blocked_permission'")

    def lookup(self, args):
        view = validate_lookup(args)
        receipt = self._lookup({k: v for k, v in args.items() if k in LOOKUP_PROPERTIES})
        if view == 'full':
            return receipt
        manifest, text = receipt_view(self._enrich(receipt))
        if view == 'receipt' or text is None:
            return manifest
        expected = args.get('result_sha256')
        if expected is not None and expected.lower() != manifest['result_sha256']:
            return dict(manifest, status='result_changed')
        offset = int(args.get('offset', 0))
        if offset > len(text):
            return dict(manifest, status='invalid_offset')
        fragment = text[offset:offset + int(args.get('max_chars', 6000))]
        end = offset + len(fragment)
        return dict(manifest, offset=offset, text=fragment, returned_length=len(fragment),
                    has_more=end < len(text), next_offset=end if end < len(text) else None,
                    next_call={'request_key': args['request_key'], 'view': 'page', 'offset': end,
                               'result_sha256': manifest['result_sha256']} if end < len(text) else None)

    def _lookup(self, args):
        if not isinstance(args, dict) or args.keys() - {'request_key', 'acknowledge'}:
            raise ValueError('Invalid lookup arguments')
        key = args.get('request_key')
        if key is None:
            if args.get('acknowledge'):
                raise ValueError('Acknowledgement requires a request_key')
            # Issue #22 : thread_id (tour natif, sinon résultat persisté) et
            # backend permettent de choisir la session à poursuivre via
            # reprise_followup sans lire expert_threads.
            rows = self.db.execute('''SELECT r.request_key,r.state,r.parent,r.acknowledged,
                    COALESCE(t.thread_id, json_extract(r.result,'$.thread_id')),
                    json_extract(r.result,'$.backend')
                FROM delegation_requests r LEFT JOIN delegation_turns t
                  ON t.scope=r.scope AND t.request_key=r.request_key
                WHERE r.scope=? ORDER BY r.rowid DESC LIMIT 100''', (self.scope,)).fetchall()
            return {'status': 'finished', 'requests': [dict(zip(('request_key', 'state', 'parent_request_key', 'acknowledged',
                                                                 'thread_id', 'backend'), row)) for row in rows], 'limit': 100}
        validate_key(key)
        if args.get('acknowledge'):
            # Mutating a receipt is an explicit write, not a read-only lookup.
            # Never commit the caller's transaction as a side effect of ack.
            self._require_fresh_write_transaction()
            with self.db:
                return self._lookup_key(key, acknowledge=True)
        # A read does not own a transaction and must not commit/rollback one.
        return self._lookup_key(key, acknowledge=False)

    def _lookup_key(self, key, *, acknowledge):
        row = self.db.execute('SELECT state,result,attempt,acknowledged FROM delegation_requests WHERE scope=? AND request_key=?', (self.scope, key)).fetchone()
        if not row:
            return {'status': 'not_found', 'request_key': key}
        if acknowledge:
            if row[0] == 'awaiting_human':
                # Only the documented human-pending state can be reconciled.
                self.db.execute("UPDATE delegation_requests SET state='recorded', acknowledged=1 WHERE scope=? AND request_key=?", (self.scope, key))
                state = 'recorded'
            elif row[0] != 'recorded':
                # #374 : nommer l'état réel et l'action permise, pas une erreur d'appel.
                permitted = ('reconcile' if row[0] == 'indeterminate'
                             else 'wait_result' if row[0] in ('running', 'pending') else 'none')
                raise ValueError(f'cannot_acknowledge: state={row[0]}, permitted={permitted}')
            else:
                self.db.execute('UPDATE delegation_requests SET acknowledged=1 WHERE scope=? AND request_key=?', (self.scope, key))
                state = row[0]
        else:
            state = row[0]
        return {'status': 'finished', 'request_key': key, 'state': state, 'attempt_id': row[2],
                'acknowledged': bool(row[3] or acknowledge),
                'result': json.loads(row[1]) if row[1] else None}

    def _enrich(self, receipt):
        """Add the reconciliation fields to compact views only; full receipts stay unchanged."""
        key = receipt.get('request_key')
        if not key or 'state' not in receipt:
            return receipt
        native = self.phase(key)
        if native:
            receipt.update(phase=native['phase'], native=native,
                           thread_id=native['thread_id'], turn_id=native['turn_id'],
                           turn_completed=native['turn_completed'],
                           terminal_evidence=native['terminal_evidence'],
                           next_action=next_action(receipt['state'], native['phase']))
        else:
            receipt['next_action'] = next_action(receipt['state'], None)
        result = receipt.get('result')
        # Issue #308: a recorded pre-send refusal is not something to collect.
        if (receipt['state'] == 'recorded' and isinstance(result, dict)
                and result.get('status') == 'dispatch_refused'
                and isinstance(result.get('next_action'), str)):
            receipt['next_action'] = result['next_action']
        return receipt

    def _events(self, key):
        row = self.db.execute('SELECT events FROM delegation_turns WHERE scope=? AND request_key=?', (self.scope, key)).fetchone()
        try:
            events = json.loads(row[0]) if row else []
        except (TypeError, ValueError):
            events = []
        return events if isinstance(events, list) else []

    def _count(self, key):
        row = self.db.execute('SELECT event_count FROM delegation_turns WHERE scope=? AND request_key=?', (self.scope, key)).fetchone()
        return int(row[0]) if row and row[0] is not None else 0

    def phase(self, key):
        # The read-only collector also supports databases predating native-turn storage.
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='delegation_turns'").fetchone():
            return None
        columns = {row[1] for row in self.db.execute('PRAGMA table_info(delegation_turns)')}
        fields = [field if field in columns else 'NULL AS ' + field for field in TURN_FIELDS]
        row = self.db.execute(
            'SELECT ' + ','.join(fields) + ' FROM delegation_turns WHERE scope=? AND request_key=?',
            (self.scope, key)).fetchone()
        if not row:
            return None
        native = dict(zip(TURN_FIELDS, row))
        # La colonne garde son ancien nom ; la valeur dit que le tour est terminé, pas que le travail est livré.
        native['turn_completed'] = bool(native.pop('work_completed'))
        native['context'] = json.loads(native.get('context') or '{}')
        return native

    def attach(self, key, event):
        """Persist the native thread and turn identity before any client wait can expire."""
        validate_key(key)
        if not isinstance(event, dict) or event.get('phase') not in PHASES:
            raise ValueError('Invalid turn event')
        stamp = float(self.now())
        self._require_fresh_write_transaction()
        with self.db:
            row = self.db.execute('SELECT attempt FROM delegation_requests WHERE scope=? AND request_key=?', (self.scope, key)).fetchone()
            if not row:
                raise ValueError('Persist the request before attaching a native turn')
            events = (self._events(key) + [{'phase': event['phase'],
                                            'thread_id': event.get('thread_id'),
                                            'turn_id': event.get('turn_id'),
                                            'last_event': event.get('last_event'), 'at': stamp}])[-20:]
            count = self._count(key) + 1
            self.db.execute(
                '''INSERT INTO delegation_turns(scope,request_key,attempt,thread_id,turn_id,phase,
                   work_completed,terminal_evidence,pending_method,owner,started_at,deadline_at,
                   last_event_at,last_event,event_count,events,updated_at,context)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(scope,request_key) DO UPDATE SET
                     thread_id=COALESCE(excluded.thread_id,delegation_turns.thread_id),
                     turn_id=COALESCE(excluded.turn_id,delegation_turns.turn_id),
                     phase=excluded.phase, work_completed=excluded.work_completed,
                     terminal_evidence=COALESCE(excluded.terminal_evidence,delegation_turns.terminal_evidence),
                     pending_method=excluded.pending_method,
                     owner=COALESCE(excluded.owner,delegation_turns.owner),
                     started_at=COALESCE(delegation_turns.started_at,excluded.started_at),
                     deadline_at=COALESCE(delegation_turns.deadline_at,excluded.deadline_at),
                     last_event_at=excluded.last_event_at, last_event=excluded.last_event,
                     event_count=excluded.event_count, events=excluded.events,
                     updated_at=excluded.updated_at,
                     context=COALESCE(delegation_turns.context,excluded.context)''',
                (self.scope, key, row[0], event.get('thread_id'), event.get('turn_id'),
                 event['phase'], int(bool(event.get('turn_completed'))),
                 event.get('terminal_evidence'), event.get('pending_method'),
                 event.get('owner'), event.get('started_at'), event.get('deadline_at'),
                 stamp, event.get('last_event') or event['phase'], count,
                 json.dumps(events, ensure_ascii=False), stamp,
                 json.dumps(event['context'], ensure_ascii=False) if event.get('context') is not None else None))
            if event['phase'] == 'active':
                self.db.execute(
                    "UPDATE delegation_requests SET state='running' WHERE scope=? AND request_key=? AND state='indeterminate'",
                    (self.scope, key))

    def set_phase(self, key, phase, **fields):
        """Record a reconciled native state without inventing a delivered result."""
        if phase not in PHASES:
            raise ValueError('Unknown native phase')
        stamp = float(self.now())
        self._require_fresh_write_transaction()
        with self.db:
            if not self.db.execute('SELECT 1 FROM delegation_turns WHERE scope=? AND request_key=?',
                                   (self.scope, key)).fetchone():
                raise ValueError('No native turn is persisted for this request')
            assignments, values = ['phase=?', 'updated_at=?'], [phase, stamp]
            if 'turn_completed' in fields:
                assignments.append('work_completed=?')
                values.append(int(bool(fields['turn_completed'])))
            for name in ('terminal_evidence', 'pending_method', 'owner', 'deadline_at'):
                if name in fields:
                    assignments.append(name + '=?')
                    values.append(fields[name])
            last_event = fields.get('last_event', 'reconciled:' + phase)
            events = (self._events(key) + [{'phase': phase, 'last_event': last_event, 'at': stamp}])[-20:]
            count = self._count(key) + 1
            assignments += ['events=?', 'event_count=?', 'last_event=?', 'last_event_at=?']
            values += [json.dumps(events, ensure_ascii=False), count, last_event, stamp]
            values += [self.scope, key]
            self.db.execute('UPDATE delegation_turns SET ' + ', '.join(assignments) + ' WHERE scope=? AND request_key=?', values)

    def _require_fresh_write_transaction(self):
        """The caller must not own a transaction spanning a durable admission.

        Python's Connection context manager commits on exit even when the
        transaction was opened by another caller. Refuse before entering that
        context: never implicitly commit/rollback someone else's work.
        """
        if self.db.in_transaction:
            raise sqlite3.OperationalError(
                'Active caller transaction prevents independent delegation write; no mutation recorded')

    def claim(self, key, owner, stale_after=120.0, alive=None):
        """Return owned, held or taken_over. A takeover is recorded, never redispatch."""
        alive = alive or owner_alive
        stamp = float(self.now())
        self._require_fresh_write_transaction()
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.db.execute('SELECT owner,updated_at,phase FROM delegation_turns WHERE scope=? AND request_key=?', (self.scope, key)).fetchone()
            if not row:
                return 'unknown'
            if row[0] in (None, owner):
                self.db.execute('UPDATE delegation_turns SET owner=?, updated_at=? WHERE scope=? AND request_key=?', (owner, stamp, self.scope, key))
                return 'owned'
            if self.now() - (row[1] or 0) <= stale_after and alive(row[0]):
                return 'held'
            events = (self._events(key) + [{'phase': row[2], 'takeover_from': row[0],
                                            'owner': owner, 'at': stamp}])[-20:]
            self.db.execute('UPDATE delegation_turns SET owner=?, updated_at=?, events=?, event_count=? WHERE scope=? AND request_key=?',
                            (owner, stamp, json.dumps(events, ensure_ascii=False), len(events), self.scope, key))
            return 'taken_over'

    def release(self, key, owner):
        self._require_fresh_write_transaction()
        with self.db:
            self.db.execute('UPDATE delegation_turns SET owner=NULL WHERE scope=? AND request_key=? AND owner=?',
                            (self.scope, key, owner))

    def begin(self, key, payload, parent=None, owner=None):
        validate_key(key)
        if parent is not None:
            validate_key(parent)
        self._require_fresh_write_transaction()
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            result = self._begin_locked(key, payload, parent)
            if result is None and owner is not None:
                self.db.execute('UPDATE delegation_requests SET admitted_owner=? WHERE scope=? AND request_key=?',
                                (owner, self.scope, key))
        if result is None:
            self.active_key = key
        return result

    def release_undispatched(self, key, evidence, alive=None):
        """Issue #265 : sortie documentée d'une admission `indeterminate` sans envoi.

        L'appelant (pont) a établi que la route ne persiste son tour natif
        qu'AVANT l'envoi (Codex : on_turn « starting » précède turn/start).
        Ici, dans une seule transaction : la ligne est encore `indeterminate`,
        aucun tour n'est persisté, et l'admetteur ne peut plus envoyer
        (propriétaire mort) — ou, ligne héritée sans propriétaire, l'appelant
        fournit un refus pré-envoi journalisé. Jamais par âge.
        """
        alive = alive or owner_alive
        self._require_fresh_write_transaction()
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.db.execute('SELECT state,attempt,admitted_owner FROM delegation_requests WHERE scope=? AND request_key=?',
                                  (self.scope, key)).fetchone()
            if row is None:
                raise ValueError('Unknown request_key')
            if row[0] != 'indeterminate':
                raise ValueError('Only an indeterminate admission can be released')
            if self.db.execute('SELECT 1 FROM delegation_turns WHERE scope=? AND request_key=?',
                               (self.scope, key)).fetchone():
                raise ValueError('A native turn is persisted; reconcile it instead')
            if row[2] is not None:
                if alive(row[2]):
                    raise ValueError('The admitting owner is still alive; it may still dispatch')
                proof = 'admitting_owner_dead'
            elif evidence.get('pre_dispatch_refusal'):
                proof = 'legacy_pre_dispatch_refusal'
            else:
                raise ValueError('Legacy admission without owner or pre-dispatch refusal evidence')
            result = {'status': 'not_dispatched', 'request_key': key, 'attempt_id': row[1],
                      'turn_completed': False, 'proof': proof, 'evidence': evidence,
                      'reason': 'No native turn was ever started; the admission is released, '
                                'an equivalent request may be admitted again.'}
            self.db.execute("UPDATE delegation_requests SET state='recorded',result=? WHERE scope=? AND request_key=?",
                            (json.dumps(result, ensure_ascii=False), self.scope, key))
            self._record_notifications(key, 'recorded', result)
        return result

    def _begin_locked(self, key, payload, parent=None):
        """Shared historical admission rules; caller owns transaction."""
        validate_key(key)
        if parent is not None:
            validate_key(parent)
        identity = digest({'payload': payload, 'parent': parent})
        # Session IDs differ on a handoff; they must not conceal an equivalent delegation.
        semantic = {k: v for k, v in payload.items() if k not in ('tool', 'thread_id', 'wait_seconds', 'inactivity_seconds',
                                                                  'execution_seconds', 'stop_on_deadline')}
        if (payload.get('backend') == 'foundation-models' and isinstance(semantic.get('manifest'), dict)
                and semantic['manifest'].get('adapter') == 'native-foundation-explain'):
            # Per-job identities bind admission, but must not conceal an equivalent
            # local request whose previous execution still needs reconciliation.
            semantic['manifest'] = {k:v for k,v in semantic['manifest'].items()
                                    if k not in ('job_id', 'request_key', 'consent_id')}
        semantic.setdefault('backend', 'codex')
        semantic.setdefault('kind', 'review' if payload.get('tool') == 'codex_review' else 'expertise')
        semantic.setdefault('level', 'standard')
        signature = digest(semantic)
        row = self.db.execute('SELECT identity,state,result,attempt FROM delegation_requests WHERE scope=? AND request_key=?', (self.scope, key)).fetchone()
        if row:
            if row[0] != identity:
                raise ValueError('request_key already bound to another immutable request')
            stored = json.loads(row[2]) if row[2] else {'status': 'indeterminate', 'request_key': key, 'attempt_id': row[3], 'reason': 'Attempt may have executed; reconcile without redispatch.'}
            native = self.phase(key)
            if native:
                stored = dict(stored, phase=native['phase'], native=native,
                              turn_completed=native['turn_completed'],
                              terminal_evidence=native['terminal_evidence'])
            return stored
        root, depth, ancestor = key, 0, parent
        while ancestor is not None:
            row = self.db.execute('SELECT signature,parent,root,depth,state FROM delegation_requests WHERE scope=? AND request_key=?', (self.scope, ancestor)).fetchone()
            if not row:
                raise ValueError('Parent must be an existing request in this project scope')
            if row[4] in ('indeterminate', 'awaiting_human') + RUNNING_STATUSES:
                return {'status': 'indeterminate', 'request_key': ancestor, 'reason': 'Ancestor attempt remains uncertain; reconcile before delegating.'}
            if row[0] == signature:
                return {'status': 'cycle_blocked', 'ancestor_request_key': ancestor, 'reason': 'Equivalent delegation in persistent ancestry; no dispatch.'}
            if ancestor == parent:
                root, depth = row[2], row[3] + 1
                # Bound recursive delegation and traversal; independent roots remain unlimited.
                if depth > 8:
                    return {'status': 'lineage_blocked', 'reason': 'Maximum delegation depth is eight.'}
            ancestor = row[1]
        uncertain = self.db.execute(
            "SELECT request_key FROM delegation_requests WHERE scope=? AND signature=? AND state IN ('indeterminate','running','awaiting_human')",
            (self.scope, signature)).fetchone()
        if uncertain:
            return {'status': 'indeterminate', 'request_key': uncertain[0], 'reason': 'Equivalent attempt remains uncertain; no new execution.'}
        attempt = str(uuid.uuid4())
        self.db.execute('INSERT INTO delegation_requests(scope,request_key,identity,signature,parent,root,depth,attempt,state) VALUES (?,?,?,?,?,?,?,?,?)',
                        (self.scope, key, identity, signature, parent, root, depth, attempt, 'indeterminate'))

    def _require_authority_transaction(self):
        """Require the context-manager mode that commits an explicit BEGIN."""
        if type(self.db) is not sqlite3.Connection:
            raise ValueError('Guarded authority requires a native SQLite connection')
        legacy = getattr(sqlite3, 'LEGACY_TRANSACTION_CONTROL', -1)
        if (getattr(self.db, 'autocommit', legacy) != legacy or self.db.isolation_level is None):
            raise ValueError('Guarded authority requires legacy SQLite transaction control')
        if self.db.in_transaction:
            raise ValueError('Guarded authority requires a fresh transaction')

    def _confirm_authority_commit(self):
        if self.db.in_transaction:
            self.db.rollback()
            raise RuntimeError('Guarded authority transaction did not commit')

    def setup_guarded_authority(self):
        """Explicit internal setup; caller must protect this API and its database."""
        self._require_authority_transaction()
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self.db.execute('''CREATE TABLE IF NOT EXISTS guarded_grants(
                scope TEXT NOT NULL, grant_id TEXT NOT NULL, binding TEXT NOT NULL,
                max_requests INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0,
                revoked INTEGER NOT NULL DEFAULT 0, payload_identity TEXT,
                PRIMARY KEY(scope, grant_id))''')
            if 'payload_identity' not in {row[1] for row in self.db.execute('PRAGMA table_info(guarded_grants)')}:
                self.db.execute('ALTER TABLE guarded_grants ADD COLUMN payload_identity TEXT')
            self.db.execute('''CREATE TABLE IF NOT EXISTS guarded_admissions(
                scope TEXT NOT NULL, request_key TEXT NOT NULL, grant_id TEXT NOT NULL,
                job_id TEXT NOT NULL, identity TEXT NOT NULL,
                PRIMARY KEY(scope, request_key))''')
            # Existing duplicate missions fail setup; never choose or erase history.
            self.db.execute('CREATE UNIQUE INDEX IF NOT EXISTS guarded_one_request_per_job ON guarded_admissions(scope, job_id)')
            indexes = {row[1]: row for row in self.db.execute('PRAGMA index_list(guarded_admissions)')}
            index = indexes.get('guarded_one_request_per_job')
            columns = [row[2] for row in self.db.execute('PRAGMA index_info(guarded_one_request_per_job)')]
            if not index or index[2] != 1 or index[4] != 0 or columns != ['scope', 'job_id']:
                raise ValueError('Invalid guarded mission uniqueness index')
        self._confirm_authority_commit()

    def create_guarded_grant(self, grant_id, binding, max_requests, *, payload, parent=None):
        """Trusted host only. This stores policy; it does not authenticate the host."""
        self._require_authority_transaction()
        validate_key(grant_id)
        binding = _guarded_snapshot(binding)
        payload = _guarded_snapshot(payload)
        fields = {'project_id', 'work_id', 'job_id', 'request_key', 'project_root', 'socket', 'backend', 'mode', 'workspace_write'}
        if not isinstance(binding, dict) or set(binding) != fields:
            raise ValueError('Exact grant binding required')
        for field in fields - {'workspace_write'}:
            value = binding[field]
            maximum = 4096 if field in ('project_root', 'socket') else 128
            if not isinstance(value, str) or not value.strip() or len(value.encode('utf-8')) > maximum:
                raise ValueError('Invalid grant field: ' + field)
        if type(binding['workspace_write']) is not bool:
            raise ValueError('Explicit workspace grant required')
        if binding['project_root'] != self.scope or binding['mode'] not in ('expertise', 'implementation'):
            raise ValueError('Scope or mode mismatch')
        if binding['mode'] == 'implementation' and (binding['backend'] != 'codex' or not binding['workspace_write']):
            raise ValueError('Implementation requires Codex workspace grant')
        if type(max_requests) is not int or not 1 <= max_requests <= 100:
            raise ValueError('Bounded admission budget required')
        if not isinstance(payload, dict):
            raise ValueError('Full payload required')
        if parent is not None:
            validate_key(parent)
        if payload.get('backend', 'codex') != binding['backend'] or payload.get('mode', 'expertise') != binding['mode']:
            raise ValueError('Payload route or mode mismatch')
        identity = digest({'payload': payload, 'parent': parent})
        encoded = json.dumps(binding, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self.db.execute('INSERT INTO guarded_grants(scope,grant_id,binding,max_requests,payload_identity) VALUES (?,?,?,?,?)',
                            (self.scope, grant_id, encoded, max_requests, identity))
        self._confirm_authority_commit()

    def revoke_guarded_grant(self, grant_id):
        self._require_authority_transaction()
        validate_key(grant_id)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            cursor = self.db.execute('UPDATE guarded_grants SET revoked=1 WHERE scope=? AND grant_id=?',
                                     (self.scope, grant_id))
            if cursor.rowcount != 1:
                raise ValueError('Unknown grant')
        self._confirm_authority_commit()

    def guarded_begin(self, grant_id, binding, job_id, key, payload, parent=None):
        """Historical internal admission interface, never returns a handoff."""
        return self._guarded_begin(grant_id, binding, job_id, key, payload, parent, handoff=False)

    def guarded_handoff(self, grant_id, binding, job_id, key, payload, parent=None):
        """Return a private snapshot only after a new admission commits.

        Replays and blocked lineage produce None. This does not execute a turn;
        future dispatch must use these exact bytes, not the mutable inputs. File
        evidence is hashes only and must be revalidated at use time.
        """
        return self._guarded_begin(grant_id, binding, job_id, key, payload, parent, handoff=True)

    def _guarded_begin(self, grant_id, binding, job_id, key, payload, parent, *, handoff):
        self._require_authority_transaction()
        validate_key(grant_id); validate_key(job_id); validate_key(key)
        if parent is not None:
            validate_key(parent)
        if not isinstance(binding, dict) or not isinstance(payload, dict):
            raise ValueError('Explicit binding and payload required')
        binding = _guarded_snapshot(binding)
        payload = _guarded_snapshot(payload)
        identity = digest({'payload': payload, 'parent': parent})
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            grant = self.db.execute('SELECT binding,max_requests,used,revoked,payload_identity FROM guarded_grants WHERE scope=? AND grant_id=?',
                                    (self.scope, grant_id)).fetchone()
            encoded = json.dumps(binding, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
            if not grant or grant[0] != encoded or binding.get('project_root') != self.scope:
                raise ValueError('Unknown or mismatched grant')
            if binding.get('job_id') != job_id or binding.get('request_key') != key:
                raise ValueError('Job or request key differs from grant')
            if grant[4] is None or grant[4] != identity:
                raise ValueError('Payload or parent differs from grant')
            if payload.get('backend', 'codex') != binding.get('backend') or payload.get('mode', 'expertise') != binding.get('mode'):
                raise ValueError('Payload route or mode mismatch')
            old = self.db.execute('SELECT grant_id,job_id,identity FROM guarded_admissions WHERE scope=? AND request_key=?',
                                  (self.scope, key)).fetchone()
            if old:
                if old != (grant_id, job_id, identity):
                    raise ValueError('Request binding conflict')
                if not self.db.execute('SELECT 1 FROM delegation_requests WHERE scope=? AND request_key=?', (self.scope, key)).fetchone():
                    raise ValueError('Admission receipt missing')
                existing = self._begin_locked(key, payload, parent)
                return None if handoff else existing
            # Existing direct callers cannot be silently attributed to this grant.
            if self.db.execute('SELECT 1 FROM delegation_requests WHERE scope=? AND request_key=?', (self.scope, key)).fetchone():
                raise ValueError('Request already belongs to another admission')
            if self.db.execute('SELECT 1 FROM guarded_admissions WHERE scope=? AND job_id=?', (self.scope, job_id)).fetchone():
                raise ValueError('Job already bound to another request')
            if grant[3] or grant[2] >= grant[1]:
                raise ValueError('Grant revoked or local budget exhausted')
            result = self._begin_locked(key, payload, parent)
            if result is not None:
                return None if handoff else result
            self.db.execute('UPDATE guarded_grants SET used=used+1 WHERE scope=? AND grant_id=?', (self.scope, grant_id))
            self.db.execute('INSERT INTO guarded_admissions VALUES (?,?,?,?,?)', (self.scope, key, grant_id, job_id, identity))
            row = self.db.execute('''SELECT r.identity,a.identity,a.grant_id,a.job_id,g.payload_identity
                FROM delegation_requests r JOIN guarded_admissions a ON a.scope=r.scope AND a.request_key=r.request_key
                JOIN guarded_grants g ON g.scope=a.scope AND g.grant_id=a.grant_id
                WHERE r.scope=? AND r.request_key=?''', (self.scope, key)).fetchone()
            if row != (identity, identity, grant_id, job_id, identity):
                raise ValueError('Admission identity mismatch')
            snapshot = json.dumps({'binding':binding,'grant_id':grant_id,'job_id':job_id,
                                   'request_key':key,'payload':payload,'parent':parent},
                                  sort_keys=True, ensure_ascii=False, separators=(',', ':'),
                                  allow_nan=False).encode('utf-8') if handoff else None
        self._confirm_authority_commit()
        if handoff:
            committed = self.db.execute('''SELECT r.identity,r.state,a.identity,a.grant_id,a.job_id,g.payload_identity,g.used
                FROM delegation_requests r JOIN guarded_admissions a ON a.scope=r.scope AND a.request_key=r.request_key
                JOIN guarded_grants g ON g.scope=a.scope AND g.grant_id=a.grant_id
                WHERE r.scope=? AND r.request_key=?''', (self.scope, key)).fetchone()
            if (committed is None or committed[:6] != (identity, 'indeterminate', identity, grant_id, job_id, identity)
                    or type(committed[6]) is not int or committed[6] < 1):
                raise RuntimeError('Committed guarded admission not verified')
        self.active_key = key
        if handoff:
            return GuardedHandoff(snapshot)

    def guarded_receipt(self, grant_id, binding, job_id, key, payload_identity):
        """Read an attributable receipt, never admit, acknowledge or redispatch."""
        encoded = json.dumps(binding, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        row = self.db.execute("""SELECT a.grant_id,a.job_id,a.identity,g.binding,g.payload_identity,r.identity
            FROM guarded_admissions a JOIN guarded_grants g ON a.scope=g.scope AND a.grant_id=g.grant_id
            JOIN delegation_requests r ON r.scope=a.scope AND r.request_key=a.request_key
            WHERE a.scope=? AND a.request_key=?""", (self.scope, key)).fetchone()
        if row != (grant_id, job_id, payload_identity, encoded, payload_identity, payload_identity):
            raise ValueError('Guarded receipt identity mismatch')
        return {'grant_id': grant_id, 'job_id': job_id, 'payload_identity': payload_identity,
                'receipt': self.lookup({'request_key': key})}

    def finish(self, key, result):
        self._require_fresh_write_transaction()
        result = dict(result, request_key=key)
        if result.get('status') == 'admitted' and result.get('dispatch') == 'async_subprocess':
            # #646 : runner local encore actif ; bloque toute redélégation équivalente.
            state = 'running'
        elif result.get('status') in RECORDED_STATUSES:
            state = 'recorded'
        elif (result.get('status') == 'apple_input_invalid'
              and result.get('backend') == 'foundation-models'
              and result.get('process_started') is False):
            # The adapter rejected its input before spawning anything.
            state = 'recorded'
        elif (result.get('status') == 'apple_process_failed'
              and result.get('backend') == 'foundation-models'
              and result.get('process_reaped') is True):
            # Only a reaped tool-free local process is terminal; inference may have run.
            state = 'recorded'
        elif resumable_cut(result):
            # Groupe tué et session connue : l'issue est certaine, reprise_followup peut continuer.
            state = 'recorded'
        elif result.get('status') in RUNNING_STATUSES:
            state = 'running'
        elif result.get('status') == 'blocked_permission':
            # Human approval requested mid-turn: reconcilable, but only by an
            # acknowledgement that attests the observed native state.
            state = 'awaiting_human'
        else:
            state = 'indeterminate'
        with self.db:
            self.db.execute('UPDATE delegation_requests SET state=?,result=? WHERE scope=? AND request_key=?',
                            (state, json.dumps(result, ensure_ascii=False), self.scope, key))
            existing = self.phase(key)
            if existing:
                phase = result.get('phase')
                if phase not in PHASES:
                    phase = existing['phase']
                assignments, values = ['phase=?', 'updated_at=?'], [phase, float(self.now())]
                if 'turn_completed' in result:
                    assignments.append('work_completed=?')
                    values.append(int(bool(result['turn_completed'])))
                if result.get('terminal_evidence') is not None:
                    assignments.append('terminal_evidence=?')
                    values.append(result['terminal_evidence'])
                if result.get('pending_request'):
                    assignments.append('pending_method=?')
                    values.append((result['pending_request'] or {}).get('method'))
                values += [self.scope, key]
                self.db.execute('UPDATE delegation_turns SET ' + ', '.join(assignments) + ' WHERE scope=? AND request_key=?', values)
            self._record_notifications(key, state, result)
        return result

    def _notification_kinds(self, state, result):
        """Kinds to emit for a finished receipt update. A `recorded` state is
        terminal but only status `finished` proves a success (interrupted,
        quota_blocked, timeout... never do); uncertain or human-blocked states
        still deserve attention without claiming a termination."""
        if state == 'recorded':
            kinds = ['turn_terminal']
            # Une admission (#288) se signale comme l'ancienne admission
            # « finished » : pas d'attention requise, wait_result suit.
            if result.get('status') not in ('finished', 'admitted'):
                kinds.append('attention_required')
            return kinds
        if state in ('indeterminate', 'awaiting_human'):
            return ['attention_required']
        return []

    def _record_notifications(self, key, state, result):
        """Emit notification events INSIDE the caller's active transaction
        (#237): receipt and signal commit or roll back together. Event ids are
        deterministic (kind, key, result digest) so an idempotent re-finish
        deduplicates instead of waking consumers twice."""
        result_sha256 = digest(result)
        turn = self.db.execute('SELECT attempt, thread_id, turn_id FROM delegation_turns WHERE scope=? AND request_key=?',
                               (self.scope, key)).fetchone()
        for kind in self._notification_kinds(state, result):
            delegation_notifications.record_event(
                self.db, self.scope, key, kind, now=self.now(),
                event_id=f'{kind}:{key}:{result_sha256[:32]}',
                attempt_id=turn[0] if turn else None,
                thread_id=turn[1] if turn else None,
                turn_id=turn[2] if turn else None,
                receipt_revision=RECEIPT_FORMAT,
                result_sha256=result_sha256,
                terminal_evidence=result.get('terminal_evidence'),
                turn_completed=result.get('turn_completed'),
                receipt_ref=f'delegation_requests:{self.scope}:{key}')


def owner_alive(owner):
    """Best-effort local ownership probe; unknown formats are treated as dead."""
    if not isinstance(owner, str) or ':' not in owner:
        return False
    try:
        os.kill(int(owner.rsplit(':', 1)[-1]), 0)
        return True
    except (OSError, ValueError):
        return False
