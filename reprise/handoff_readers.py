"""Lecteurs de journaux de session pour le checkpoint de passage (#335, lot 2).

Interface commune (prévue pour les lecteurs du lot 5) :
    read_events(harness, session_ref, **options) -> list[event]
où event suit l'entrée neutre de handoff_checkpoint :
{seq, role: operator|assistant|tool|receipt, text, tool?, ts?, origin?, via?}.

Lot 2 : DSH seulement. Lecture seule de ~/.dsh/sessions (chemin injectable) ;
rien d'autre sous ~/.dsh n'est lu (ni accounts/*, ni .credentials*, ni .env, ni
.gateway-token). Un journal compressé (zstd multi-trames) est décodé par le
helper dsh-session-read.cjs exécuté par le node embarqué de DSH ; un journal
.jsonl en clair est lu directement. Aucun réseau, aucun modèle, aucune écriture.

Normalisation (couche dialogue du spike #328, experiments/metta-memory/dsh_corpus.py) :
- operator : user/message dont data.source.kind == 'user' seulement (les messages
  agent-instructions, runtime-context, time-context, skill-*, tool-jobs ne le sont jamais) ;
- assistant : texte des assistant/message, borné ;
- receipt : tool/call mcp__reprise_* et le tool/result qui lui répond ; les autres
  sorties d'outils (bash, read…) sont exclues ;
- compaction native : le message de remplacement (source.kind compact-checkpoint)
  n'entre jamais comme tour ; seuls les blocs <reprise-checkpoint> qu'il contient
  sont rendus (fusionnés par handoff_checkpoint). Le dernier compaction/summary
  natif est gardé à part, comme référence, sans réinjection verbatim.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import handoff_checkpoint as hc

HARNESSES = ('dsh',)
SESSION_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}')
LOG_NAMES = re.compile(r'session[\w.-]*\.jsonl(?:\.zstd)?')
BUNDLED_NODE = '/Applications/DeepSeek Harness.app/Contents/Resources/runtime/primary-runtime/dependencies/node/bin/node'
HELPER = Path(__file__).with_name('dsh-session-read.cjs')
MAX_COMPRESSED = 32 * 1024 * 1024
MAX_PLAIN = 64 * 1024 * 1024
READ_TIMEOUT = 30
HEADER_TIMEOUT = 5
MAX_HEADER_PROBES = 200
ASSISTANT_CHARS = 1500
RECEIPT_CHARS = 4000            # borne de lecture ; handoff_checkpoint retient ensuite receipt_chars
NATIVE_SUMMARY_MAX_CHARS = 32000
ORIGIN_REPRISE_HARNESS = 'harness:reprise'
_VIA = re.compile(r'[A-Za-z0-9][\w.:/-]{0,159}')


class ReaderError(Exception):
    """Refus explicite du lecteur ; code stable dans .code."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def dsh_sessions_dir():
    configured = os.environ.get('DSH_HOME')
    return (Path(configured) if configured else Path.home() / '.dsh') / 'sessions'


def node_program(node=None):
    if node:
        return node
    if os.path.isfile(BUNDLED_NODE) and os.access(BUNDLED_NODE, os.X_OK):
        return BUNDLED_NODE
    return shutil.which('node')


def validate_session_id(value, field='session_id'):
    if not isinstance(value, str) or not SESSION_ID.fullmatch(value) or '..' in value:
        raise ReaderError('invalid_arguments', field + ' invalide')
    return value


# --------------------------------------------------------------------------
# Localisation (jamais hors du répertoire des sessions)

def _root(sessions_dir):
    root = Path(sessions_dir)
    if not root.is_dir():
        raise ReaderError('sessions_unavailable', 'Répertoire des sessions DSH introuvable.')
    return root.resolve()


def _log_of(session_dir):
    try:
        logs = [p for p in session_dir.iterdir() if LOG_NAMES.fullmatch(p.name) and p.is_file()]
    except OSError:
        return None
    if not logs:
        return None
    return max(logs, key=lambda p: (p.stat().st_mtime, p.name))


def _inside(path, root):
    try:
        return path.resolve(strict=True).is_relative_to(root)
    except (OSError, RuntimeError):
        return False


def locate(sessions_dir, session_id):
    """Chemin du journal d'une session par son identifiant ; ReaderError sinon."""
    validate_session_id(session_id)
    root = _root(sessions_dir)
    for project in sorted(root.iterdir()):
        candidate = project / session_id
        if not candidate.is_dir():
            continue
        log = _log_of(candidate)
        if log is not None and _inside(log, root):
            return log
        if log is not None:
            raise ReaderError('out_of_scope', 'Journal hors du répertoire des sessions.')
    raise ReaderError('session_not_found', 'Session DSH introuvable : ' + session_id)


def _encoded(path):
    return re.sub(r'[^A-Za-z0-9]', '-', str(path)).strip('-')


def candidates(sessions_dir, cwd_forms):
    """Journaux des dossiers de projet dont le nom encode l'un des chemins donnés,
    du plus récent au plus ancien (mtime). Le nom n'est qu'un préfiltre : l'en-tête
    (cwd) reste l'autorité, vérifiée par l'appelant."""
    root = _root(sessions_dir)
    wanted = {_encoded(p) for p in cwd_forms if p}
    out = []
    for project in root.iterdir():
        if not project.is_dir() or project.name.strip('-') not in wanted:
            continue
        for session in project.iterdir():
            if not session.is_dir() or not SESSION_ID.fullmatch(session.name):
                continue
            log = _log_of(session)
            if log is not None and _inside(log, root):
                out.append(log)
    return sorted(out, key=lambda p: (p.stat().st_mtime, str(p)), reverse=True)


# --------------------------------------------------------------------------
# Décodage

def _run_helper(log, header_only, node):
    program = node_program(node)
    if not program:
        raise ReaderError('reader_unavailable', 'Décodeur zstd indisponible (node de DSH introuvable).')
    argv = [program, str(HELPER)] + (['--header'] if header_only else []) + [str(log)]
    try:
        out = subprocess.run(argv, capture_output=True, timeout=HEADER_TIMEOUT if header_only else READ_TIMEOUT,
                             env={'PATH': '/usr/bin:/bin'}, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        raise ReaderError('reader_unavailable', 'Décodage du journal impossible.')
    if out.returncode == 3:
        raise ReaderError('session_too_large', 'Journal DSH trop volumineux.')
    if out.returncode != 0:
        raise ReaderError('reader_unavailable', 'Décodage du journal impossible.')
    return out.stdout.decode('utf-8', 'replace')


def _raw(log, header_only=False, node=None):
    size = log.stat().st_size
    if log.name.endswith('.zstd'):
        if size > MAX_COMPRESSED:
            raise ReaderError('session_too_large', 'Journal DSH trop volumineux.')
        return _run_helper(log, header_only, node)
    if size > MAX_PLAIN:
        raise ReaderError('session_too_large', 'Journal DSH trop volumineux.')
    with open(log, encoding='utf-8', errors='replace') as fh:
        return fh.readline() if header_only else fh.read()


def read_header(log, node=None):
    try:
        header = json.loads(_raw(log, True, node).strip() or 'null')
    except ValueError:
        raise ReaderError('invalid_session', 'En-tête de session illisible.')
    if not isinstance(header, dict) or header.get('type') != 'session':
        raise ReaderError('invalid_session', 'En-tête de session absent.')
    return header


def load(log, node=None):
    """(header, [événements DSH bruts]) ; lignes invalides ignorées et comptées."""
    header, events, invalid = None, [], 0
    for line in _raw(log, False, node).splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            invalid += 1
            continue
        if not isinstance(item, dict):
            invalid += 1
        elif 'seq' in item:
            events.append(item)
        elif header is None and item.get('type') == 'session':
            header = item
    if header is None:
        raise ReaderError('invalid_session', 'En-tête de session absent.')
    return header, events, invalid


# --------------------------------------------------------------------------
# Normalisation

def _blocks_text(blocks):
    if not isinstance(blocks, list):
        return ''
    return ''.join(b.get('text', '') for b in blocks
                   if isinstance(b, dict) and b.get('type') == 'text' and isinstance(b.get('text'), str))


def _ts(item):
    return str(item['time']) if isinstance(item.get('time'), (int, float)) else None


def normalize(raw_events, *, reprise_origin=None, assistant_chars=ASSISTANT_CHARS):
    """Événements DSH bruts -> (événements neutres, résumé natif ou None, compteurs).

    reprise_origin : {'request_key': str|None} si la session a été créée par Reprise ;
    son premier tour opérateur est alors marqué origin=harness:reprise."""
    events, reprise_calls, summary = [], {}, None
    stats = {'operator': 0, 'assistant': 0, 'receipt': 0, 'excluded_tool': 0, 'reinjected_checkpoints': 0,
             'native_compactions': 0, 'pruned_duplicates': 0}
    first_operator = True
    ordered = sorted((e for e in raw_events if isinstance(e.get('seq'), int)), key=lambda e: e['seq'])
    seqs = {e['seq'] for e in ordered}
    for item in ordered:
        kind, data, seq = item.get('type'), item.get('data') or {}, item['seq']
        if not isinstance(data, dict):
            continue
        if kind == 'user/message':
            source = data.get('source') if isinstance(data.get('source'), dict) else {}
            text = _blocks_text(data.get('content'))
            if source.get('kind') == 'user':
                ev = {'seq': seq, 'role': 'operator', 'text': text, 'ts': _ts(item)}
                if first_operator and reprise_origin is not None:
                    ev['origin'] = ORIGIN_REPRISE_HARNESS
                    rk = reprise_origin.get('request_key')
                    via = 'request_key:' + rk if isinstance(rk, str) else 'dsh_expert_routes'
                    ev['via'] = via if _VIA.fullmatch(via) else 'dsh_expert_routes'
                first_operator = False
                events.append(ev)
                stats['operator'] += 1
            elif source.get('kind') == 'compact-checkpoint':
                blocks = [text[s:e] for _, s, e in hc.find_checkpoints(text)]
                if blocks:   # seuls les checkpoints Reprise réinjectés ; jamais le résumé natif
                    events.append({'seq': seq, 'role': 'operator', 'text': '\n'.join(blocks), 'ts': _ts(item)})
                    stats['reinjected_checkpoints'] += len(blocks)
        elif kind == 'assistant/message':
            text = _blocks_text((data.get('message') or {}).get('content')).strip()
            if text:
                events.append({'seq': seq, 'role': 'assistant', 'text': text[:assistant_chars], 'ts': _ts(item)})
                stats['assistant'] += 1
        elif kind == 'tool/call':
            name = data.get('name') if isinstance(data.get('name'), str) else ''
            if name.startswith(hc.REPRISE_TOOL_PREFIX):
                reprise_calls[data.get('callId')] = name
                args = data.get('arguments') if isinstance(data.get('arguments'), str) else ''
                events.append({'seq': seq, 'role': 'receipt', 'tool': name,
                               'text': (name + ' ' + args)[:RECEIPT_CHARS], 'ts': _ts(item)})
                stats['receipt'] += 1
            else:
                stats['excluded_tool'] += 1
        elif kind == 'tool/result':
            sources = item.get('sourceEventSeqs')
            if (isinstance(item.get('surfaceOp'), dict) and isinstance(sources, list) and sources
                    and all(s in seqs for s in sources)):
                # compaction/prune : résultat élagué re-matérialisé ; l'original reste dans le journal.
                stats['pruned_duplicates'] += 1
                continue
            message = data.get('message') if isinstance(data.get('message'), dict) else {}
            name = reprise_calls.get(message.get('toolCallId'))
            if name and message.get('toolCallId') is not None:
                events.append({'seq': seq, 'role': 'receipt', 'tool': name,
                               'text': _blocks_text(message.get('content'))[:RECEIPT_CHARS], 'ts': _ts(item)})
                stats['receipt'] += 1
            else:
                stats['excluded_tool'] += 1
        elif kind == 'compaction/summary':
            stats['native_compactions'] += 1
            text = _blocks_text(data.get('summary'))
            summary = {'seq': seq, 'chars': len(text), 'text': text,
                       'compaction_id': data.get('compactionId') if isinstance(data.get('compactionId'), str) else None}
    for ev in events:
        if ev.get('ts') is None:
            ev.pop('ts', None)
    return events, summary, stats


# --------------------------------------------------------------------------
# Interface commune

def read_session(harness, session_ref, *, sessions_dir=None, reprise_origin=None, node=None):
    """{'header', 'events', 'native_summary', 'stats', 'log'} d'une session identifiée."""
    if harness not in HARNESSES:
        raise ReaderError('unsupported_harness', 'Harness non pris en charge : %r' % (harness,))
    log = locate(sessions_dir or dsh_sessions_dir(), session_ref)
    header, raw, invalid = load(log, node)
    if header.get('id') not in (None, session_ref):
        raise ReaderError('invalid_session', 'Identité de session incohérente avec son dossier.')
    events, summary, stats = normalize(raw, reprise_origin=reprise_origin)
    stats['invalid_lines'] = invalid
    stats['raw_events'] = len(raw)
    return {'header': header, 'events': events, 'native_summary': summary, 'stats': stats, 'log': log}


def read_events(harness, session_ref, **options):
    """Interface des lecteurs : événements neutres d'une session (lot 5 : autres harness)."""
    return read_session(harness, session_ref, **options)['events']
