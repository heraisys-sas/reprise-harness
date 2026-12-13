"""Outil MCP reprise_handoff_checkpoint (#335, lot 2) : checkpoint de passage d'une
session de harness, sans inférence.

Contrat : docs/contracts/HANDOFF-CHECKPOINT-CONTRACT.md (section « Outil MCP »).

- Hors slot d'inférence, hors registre de délégation : aucun appel réseau ni modèle.
- Portée : seules les sessions du projet de l'appelant (cwd ou racine Git identique,
  comparés après realpath) ; sinon refus explicite out_of_scope.
- Pièces jointes (collés externalisés, résumé natif borné) : stockées dans l'état
  privé de Reprise (<state>/handoff-attachments/<portée>/<sha256>), dossiers 0700,
  fichiers 0600, partitionnées par projet ; rétention 30 jours et plafond de taille,
  purge à chaque appel. Rien n'est écrit hors de cet état.
- Aucun secret : le texte est masqué par handoff_checkpoint.redact avant stockage.
"""
import hashlib
import os
from pathlib import Path
import re
import secrets
import time

import handoff_checkpoint as hc
import handoff_readers as readers

TOOL = 'reprise_handoff_checkpoint'
# Mesures du lot 1 (banc #328) : 40 000 -> 80/84, 32 000 -> 75/84, 24 000 -> 68/84 ;
# identifiants intacts dans tous les cas. 40 000 caractères ≈ 10 000 jetons.
DEFAULT_MAX_CHARS = 40000
MIN_MAX_CHARS = 2000
MAX_MAX_CHARS = 200000
MAX_PAGE_CHARS = 200000
STORE_DIR = 'handoff-attachments'
RETENTION_SECONDS = 30 * 86400
STORE_MAX_BYTES = 64 * 1024 * 1024
ATTACHMENT_MAX_BYTES = 8 * 1024 * 1024
TMP_PREFIX = '.tmp-'
TMP_MAX_AGE = 3600
ARGS = frozenset(('harness', 'session_id', 'before_session_id', 'max_chars', 'attachment', 'offset', 'limit'))
_SHA256 = re.compile(r'[0-9a-f]{64}')

SCHEMA = {'type': 'object', 'properties': {
    'harness': {'type': 'string', 'minLength': 1, 'maxLength': 32,
                'description': 'Harness whose local session log is read (dsh or antigravity; others: unsupported_harness).'},
    'session_id': {'type': 'string', 'minLength': 1, 'maxLength': 128,
                   'description': 'Explicit session; default: most recent session whose cwd is this project.'},
    'before_session_id': {'type': 'string', 'minLength': 1, 'maxLength': 128,
                          'description': 'Relay: most recent project session created before this one.'},
    'max_chars': {'type': 'integer', 'minimum': MIN_MAX_CHARS, 'maximum': MAX_MAX_CHARS, 'default': DEFAULT_MAX_CHARS},
    'attachment': {'type': 'string', 'pattern': '^[0-9a-f]{64}$',
                   'description': 'sha256 of a stored attachment: returns its full (redacted) text instead of a checkpoint.'},
    'offset': {'type': 'integer', 'minimum': 0, 'default': 0, 'description': 'attachment only: start offset.'},
    'limit': {'type': 'integer', 'minimum': 1, 'maximum': MAX_PAGE_CHARS, 'default': MAX_PAGE_CHARS,
              'description': 'attachment only: page length.'}},
    'additionalProperties': False}
DESCRIPTION = ('Build a deterministic handoff checkpoint (operator turns verbatim, identifiers, reprise receipts) '
               'from a local harness session log of THIS project, without inference, network or model. '
               'Supports dsh and antigravity; sessions of other projects are refused (out_of_scope). Long pasted texts are '
               'stored in Reprise private state and listed by sha256: call again with attachment=<sha256> to read one.')


def refused(reason, message):
    return {'status': 'refused', 'reason': reason, 'message': message, 'inference_executed': False}


# --------------------------------------------------------------------------
# Portée : même projet que l'appelant

def git_root(path):
    """Plus proche ancêtre (realpath) contenant .git, ou None."""
    current = Path(os.path.realpath(path))
    for candidate in (current, *current.parents):
        if (candidate / '.git').exists():
            return candidate
    return None


def same_project(caller_root, session_cwd):
    if not isinstance(session_cwd, str) or not os.path.isabs(session_cwd):
        return False
    caller = Path(os.path.realpath(caller_root))
    target = Path(os.path.realpath(session_cwd))
    if caller == target:
        return True
    caller_git, target_git = git_root(caller), git_root(target)
    return caller_git is not None and caller_git == target_git


def scope_id(caller_root):
    return hashlib.sha256(os.path.realpath(caller_root).encode('utf-8')).hexdigest()[:24]


# --------------------------------------------------------------------------
# Stockage des pièces jointes (état privé)

def _private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def store_root(state):
    return Path(state) / STORE_DIR


def store_put(state, caller_root, text):
    """Écrit le texte sous son sha256 (0600, écriture atomique) ; rend (sha256, stored)."""
    data = text.encode('utf-8')
    sha = hashlib.sha256(data).hexdigest()
    if len(data) > ATTACHMENT_MAX_BYTES:
        return sha, False
    folder = _private_dir(store_root(state))
    folder = _private_dir(folder / scope_id(caller_root))
    target = folder / sha
    if target.is_file():
        os.utime(target)          # rafraîchit la rétention
        return sha, True
    tmp = folder / ('%s%s-%d-%s' % (TMP_PREFIX, sha[:16], os.getpid(), secrets.token_hex(6)))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'wb') as fh:
            fd = None
            fh.write(data)
        os.replace(tmp, target)
    finally:
        if fd is not None:
            os.close(fd)
        if tmp.exists():
            tmp.unlink()
    return sha, True


def store_get(state, caller_root, sha):
    """Texte d'une pièce jointe de CE projet (empreinte revérifiée), ou None."""
    if not isinstance(sha, str) or not _SHA256.fullmatch(sha):
        return None
    target = store_root(state) / scope_id(caller_root) / sha
    try:
        data = target.read_bytes()
    except OSError:
        return None
    if hashlib.sha256(data).hexdigest() != sha:
        return None
    return data.decode('utf-8')


def purge(state, *, now=None, max_age=RETENTION_SECONDS, max_bytes=STORE_MAX_BYTES):
    """Retire les pièces jointes expirées, puis les plus anciennes au-delà du plafond."""
    base = store_root(state)
    if not base.is_dir():
        return {'expired': 0, 'evicted': 0, 'bytes': 0}
    now = time.time() if now is None else now
    files, expired = [], 0
    for folder in base.iterdir():
        if not folder.is_dir() or folder.is_symlink():
            continue
        for item in folder.iterdir():
            try:
                st = item.lstat()
            except OSError:
                continue
            if not item.is_file() or item.is_symlink():
                continue
            limit = TMP_MAX_AGE if item.name.startswith(TMP_PREFIX) else max_age
            if now - st.st_mtime > limit:
                item.unlink(missing_ok=True)
                expired += 1
            elif not item.name.startswith(TMP_PREFIX):
                files.append((st.st_mtime, item.name, item, st.st_size))
    files.sort()
    total, evicted = sum(f[3] for f in files), 0
    while files and total > max_bytes:
        _, _, item, size = files.pop(0)
        item.unlink(missing_ok=True)
        total -= size
        evicted += 1
    return {'expired': expired, 'evicted': evicted, 'bytes': total}


# --------------------------------------------------------------------------
# Sélection de session

def _cwd_forms(caller_root):
    forms = {str(caller_root), os.path.realpath(caller_root)}
    root = git_root(caller_root)
    if root is not None:
        forms.add(str(root))
    return forms


def select_session(sessions_dir, caller_root, *, harness='dsh', session_id=None, before_session_id=None, node=None):
    """(session_id, header, mode). mode : explicit | latest | before."""
    locate_fn = readers.locate_antigravity if harness == 'antigravity' else readers.locate
    header_fn = (lambda log, _node=None: readers.read_antigravity_header(log)) if harness == 'antigravity' else readers.read_header
    candidates_fn = (lambda s, _forms: readers.antigravity_candidates(s)) if harness == 'antigravity' else readers.candidates
    if session_id is not None:
        log = locate_fn(sessions_dir, session_id)
        header = header_fn(log, node)
        if not same_project(caller_root, header.get('cwd')):
            raise readers.ReaderError('out_of_scope', 'Session hors du projet de l’appelant.')
        return session_id, header, 'explicit'
    before = None
    if before_session_id is not None:
        anchor = header_fn(locate_fn(sessions_dir, before_session_id), node)
        if not same_project(caller_root, anchor.get('cwd')):
            raise readers.ReaderError('out_of_scope', 'Session de relais hors du projet de l’appelant.')
        before = anchor.get('createdAt') if isinstance(anchor.get('createdAt'), (int, float)) else None
        if before is None:
            raise readers.ReaderError('invalid_session', 'Date de création de la session de relais absente.')
    probes = 0
    best = None
    for log in candidates_fn(sessions_dir, _cwd_forms(caller_root)):
        if probes >= readers.MAX_HEADER_PROBES:
            break
        probes += 1
        try:
            header = header_fn(log, node)
        except readers.ReaderError as error:
            if error.code == 'reader_unavailable':
                raise
            continue
        sid = header.get('id')
        folder_sid = readers._antigravity_brain_root(log)[1] if harness == 'antigravity' else log.parent.name
        if (not isinstance(sid, str) or sid != folder_sid or sid == before_session_id
                or header.get('origin') == 'subagent' or header.get('parentSession')
                or not same_project(caller_root, header.get('cwd'))):
            continue
        if before is None:
            return sid, header, 'latest'
        created = header.get('createdAt')
        if isinstance(created, (int, float)) and created < before and (best is None or created > best[2]):
            best = (sid, header, created)
    if best is not None:
        return best[0], best[1], 'before'
    raise readers.ReaderError('session_not_found', 'Aucune session %s de ce projet.' % harness.upper())


# --------------------------------------------------------------------------
# Appel de l'outil

def _int_arg(args, name, default, low, high):
    value = args.get(name, default)
    if type(value) is not int or not low <= value <= high:
        raise readers.ReaderError('invalid_arguments', '%s : entier entre %d et %d' % (name, low, high))
    return value


def _attachment(state, caller_root, args):
    if set(args) - {'attachment', 'offset', 'limit', 'harness'}:
        return refused('invalid_arguments', 'attachment ne se combine qu’avec offset et limit.')
    sha = args['attachment']
    if not isinstance(sha, str) or not _SHA256.fullmatch(sha):
        return refused('invalid_arguments', 'attachment : sha256 hexadécimal (64 caractères).')
    try:
        offset = _int_arg(args, 'offset', 0, 0, 1 << 40)
        limit = _int_arg(args, 'limit', MAX_PAGE_CHARS, 1, MAX_PAGE_CHARS)
    except readers.ReaderError as error:
        return refused(error.code, str(error))
    text = store_get(state, caller_root, sha)
    if text is None:
        return refused('attachment_not_found', 'Pièce jointe inconnue, expirée ou d’un autre projet.')
    page = text[offset:offset + limit]
    end = offset + len(page)
    return {'status': 'finished', 'inference_executed': False,
            'attachment': {'sha256': sha, 'total_length': len(text), 'offset': offset, 'returned_length': len(page),
                           'has_more': end < len(text), 'next_offset': end if end < len(text) else None,
                           'text': page}}


def _format_version(checkpoint):
    """Version effectivement émise (v1 tant que le contenu y tient, voir handoff_checkpoint._version)."""
    match = re.match(re.escape(hc.OPEN_TAG) + r' v=(\d+)', checkpoint)
    return int(match.group(1)) if match else None


def call(state, caller_root, args, *, sessions_dir=None, reprise_origin=None, node=None, now=None):
    """reprise_handoff_checkpoint. reprise_origin(session_id) -> {'request_key'} | None
    signale une session DSH créée par Reprise (dsh_expert_routes / reçus de délégation)."""
    if not isinstance(args, dict):
        return refused('invalid_arguments', 'Arguments objet requis.')
    unknown = set(args) - ARGS
    if unknown:
        return refused('invalid_arguments', 'Arguments inconnus : ' + ', '.join(sorted(map(str, unknown))))
    purge(state, now=now)
    if 'attachment' in args:
        return _attachment(state, caller_root, args)
    harness = args.get('harness')
    if not isinstance(harness, str) or not harness:
        return refused('invalid_arguments', 'harness requis (dsh).')
    if harness not in readers.HARNESSES:
        return refused('unsupported_harness', 'Harness non pris en charge à ce lot : ' + harness[:32])
    if 'offset' in args or 'limit' in args:
        return refused('invalid_arguments', 'offset et limit ne valent que pour attachment.')
    if 'session_id' in args and 'before_session_id' in args:
        return refused('invalid_arguments', 'session_id et before_session_id sont exclusifs.')
    try:
        max_chars = _int_arg(args, 'max_chars', DEFAULT_MAX_CHARS, MIN_MAX_CHARS, MAX_MAX_CHARS)
        for field in ('session_id', 'before_session_id'):
            if field in args:
                readers.validate_session_id(args[field], field)
        sessions = sessions_dir or (readers.antigravity_sessions_dirs() if harness == 'antigravity' else readers.dsh_sessions_dir())
        sid, header, mode = select_session(sessions, caller_root, harness=harness,
                                           session_id=args.get('session_id'),
                                           before_session_id=args.get('before_session_id'), node=node)
        origin = reprise_origin(sid) if reprise_origin else None
        session = readers.read_session(harness, sid, sessions_dir=sessions, reprise_origin=origin, node=node)
    except readers.ReaderError as error:
        return refused(error.code, str(error))
    if not same_project(caller_root, session['header'].get('cwd')):   # revérifié sur l'en-tête lu
        return refused('out_of_scope', 'Session hors du projet de l’appelant.')
    detailed = hc.build_detailed(session['events'], source=harness + ':' + sid, max_chars=max_chars)
    checkpoint = detailed['checkpoint']
    parsed = hc.parse(checkpoint)
    attachments = []
    for sha, text in detailed['attachments'].items():
        stored_sha, stored = store_put(state, caller_root, text)
        attachments.append({'sha256': stored_sha, 'kind': 'paste', 'chars': len(text), 'retrievable': stored})
    native = None
    summary = session['native_summary']
    if summary is not None:
        text = hc.redact(summary['text'])
        native = {'seq': summary['seq'], 'chars': len(text), 'sha256': hashlib.sha256(text.encode()).hexdigest(),
                  'compaction_id': summary['compaction_id'], 'injected': False,
                  'retrievable': False, 'bounded': len(text) <= readers.NATIVE_SUMMARY_MAX_CHARS}
        if native['bounded'] and text.strip():
            native['sha256'], native['retrievable'] = store_put(state, caller_root, text)
            attachments.append({'sha256': native['sha256'], 'kind': 'native_summary', 'chars': len(text),
                                'retrievable': native['retrievable']})
    stats = session['stats']
    return {'status': 'finished', 'inference_executed': False, 'harness': harness, 'session_id': sid,
            'selection': mode, 'format_version': _format_version(checkpoint), 'checkpoint': checkpoint,
            'chars': len(checkpoint), 'max_chars': max_chars, 'over_budget': bool(parsed.get('over_budget')),
            'truncated': parsed.get('truncated') or {},
            'provenance': ({'origin': readers.ORIGIN_REPRISE_HARNESS, 'request_key': origin.get('request_key')}
                           if origin is not None else None),
            'native_summary': native, 'attachments': attachments,
            'counts': {k: stats[k] for k in ('operator', 'assistant', 'receipt', 'excluded_tool',
                                             'reinjected_checkpoints', 'native_compactions', 'pruned_duplicates',
                                             'invalid_lines')}}
