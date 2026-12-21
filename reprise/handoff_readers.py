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
import sqlite3
import subprocess

import handoff_checkpoint as hc

HARNESSES = ('dsh', 'antigravity')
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
# Lecteur Antigravity (#341 lot 3 : lecture seule transcript.jsonl + métadonnées)

ANTIGRAVITY_REPRISE_TOOLS = frozenset((
    'reprise_delegate', 'reprise_followup', 'reprise_backends', 'reprise_experts_list',
    'reprise_requests', 'reprise_reconcile', 'reprise_verify', 'reprise_handoff_checkpoint',
    'reprise_quotas', 'reprise_resume', 'reprise_history', 'reprise_health',
    'wait_result', 'codex_review', 'codex_followup',
))
_USER_REQUEST_RE = re.compile(r'<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>', re.DOTALL)
_CONTEXT_SUMMARY_RE = re.compile(r'<CONTEXT_SUMMARY>\s*(.*?)\s*</CONTEXT_SUMMARY>', re.DOTALL)
_WORKSPACE_LINE_RE = re.compile(r'^(?:-\s+|Command Working Directory:\s*)(/[^\n]+)$', re.MULTILINE)


def antigravity_sessions_dirs(sessions_dir=None, home=None):
    """Répertoires brain Antigravity (App et CLI), injectables en test."""
    if sessions_dir is not None:
        return [Path(p) for p in sessions_dir] if isinstance(sessions_dir, (list, tuple)) else [Path(sessions_dir)]
    explicit = os.environ.get('ANTIGRAVITY_BRAIN_DIR')
    if explicit:
        return [Path(p) for p in explicit.split(os.pathsep) if p]
    gemini_dir = os.environ.get('ANTIGRAVITY_GEMINI_DIR')
    if gemini_dir:
        return [Path(gemini_dir) / 'brain']
    base = Path(home).expanduser() if home else Path.home()
    return [
        base / '.gemini/antigravity/brain',
        base / '.gemini/antigravity-cli/brain',
    ]


def _antigravity_transcript_of(session_dir):
    for rel in ('.system_generated/logs/transcript.jsonl', 'transcript.jsonl'):
        candidate = session_dir / rel
        if candidate.is_file():
            return candidate
    return None


def _antigravity_summary_db_lookup(brain_root, session_id):
    db_path = brain_root.parent / 'conversation_summaries.db'
    if not db_path.is_file():
        return {}
    conn = None
    try:
        conn = sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True)
        row = conn.execute(
            'SELECT workspace_uris, parent_conversation_id, last_user_input_time, last_modified_time '
            'FROM conversation_summaries WHERE conversation_id=?',
            (session_id,),
        ).fetchone()
    except sqlite3.Error:
        return {}
    finally:
        if conn is not None:
            conn.close()
    if not row:
        return {}
    workspaces = []
    try:
        parsed = json.loads(row[0] or '[]')
        if isinstance(parsed, list):
            for uri in parsed:
                if isinstance(uri, str) and uri.startswith('file://'):
                    workspaces.append(uri[7:])
                elif isinstance(uri, str) and uri.startswith('/'):
                    workspaces.append(uri)
    except ValueError:
        pass
    return {
        'cwd': workspaces[0] if workspaces else None,
        'parentSession': row[1] or None,
        'ts': row[2] or row[3] or None,
    }


def _parse_iso_epoch(value):
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(('Z', 'z')):
        text = text[:-1] + '+00:00'
    try:
        import datetime as dt
        return dt.datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def _antigravity_first_step_meta(log):
    size = log.stat().st_size
    if size > MAX_PLAIN:
        raise ReaderError('session_too_large', 'Journal Antigravity trop volumineux.')
    first_created = None
    cwd = None
    parent = None
    with open(log, encoding='utf-8', errors='replace') as fh:
        for _ in range(5):
            line = fh.readline()
            if not line:
                break
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if not isinstance(item, dict):
                continue
            if first_created is None:
                first_created = _parse_iso_epoch(item.get('createdAt') or item.get('created_at'))
            if isinstance(item.get('cwd'), str) and os.path.isabs(item['cwd']):
                cwd = item['cwd']
            if isinstance(item.get('parentSession'), str) and item['parentSession']:
                parent = item['parentSession']
            content = item.get('content')
            if isinstance(content, str) and cwd is None:
                m = _WORKSPACE_LINE_RE.search(content)
                if m:
                    cwd = m.group(1).strip()
            if cwd is not None and first_created is not None:
                break
    return {'cwd': cwd, 'createdAt': first_created, 'parentSession': parent}


def locate_antigravity(sessions_dirs, session_id):
    """Chemin transcript.jsonl Antigravity par son identifiant ; ReaderError sinon."""
    validate_session_id(session_id)
    roots = [sessions_dirs] if isinstance(sessions_dirs, (str, Path)) else list(sessions_dirs)
    existing = []
    for entry in roots:
        p = Path(entry)
        if p.is_dir():
            existing.append(p.resolve())
    if not existing:
        raise ReaderError('sessions_unavailable', 'Répertoire des sessions Antigravity introuvable.')
    for root in existing:
        candidate = root / session_id
        if not candidate.is_dir():
            continue
        log = _antigravity_transcript_of(candidate)
        if log is not None and _inside(log, root):
            return log
        if log is not None:
            raise ReaderError('out_of_scope', 'Journal hors du répertoire des sessions.')
    raise ReaderError('session_not_found', 'Session Antigravity introuvable : ' + session_id)


def _antigravity_brain_root(log):
    if log.parent.name == 'logs' and log.parent.parent.name == '.system_generated':
        return log.parent.parent.parent.parent, log.parent.parent.parent.name
    return log.parent.parent, log.parent.name


def read_antigravity_header(log):
    brain_root, sid = _antigravity_brain_root(log)
    session_dir = brain_root / sid
    meta = {'type': 'session', 'id': sid, 'cwd': None, 'createdAt': None, 'parentSession': None}
    sidecar = session_dir / 'session.json'
    if sidecar.is_file() and _inside(sidecar, brain_root.resolve()):
        try:
            loaded = json.loads(sidecar.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            loaded = {}
        if isinstance(loaded, dict):
            if isinstance(loaded.get('id'), str) and loaded['id']:
                meta['id'] = loaded['id']
            if isinstance(loaded.get('cwd'), str):
                meta['cwd'] = loaded['cwd']
            elif isinstance(loaded.get('workspace'), str):
                meta['cwd'] = loaded['workspace']
            meta['createdAt'] = _parse_iso_epoch(loaded.get('createdAt'))
            if isinstance(loaded.get('parentSession'), str) and loaded['parentSession']:
                meta['parentSession'] = loaded['parentSession']
    if meta['cwd'] is None:
        db_info = _antigravity_summary_db_lookup(brain_root, sid)
        meta['cwd'] = db_info.get('cwd') or meta['cwd']
        meta['parentSession'] = db_info.get('parentSession') or meta['parentSession']
        if meta['createdAt'] is None:
            meta['createdAt'] = _parse_iso_epoch(db_info.get('ts'))
    step_meta = _antigravity_first_step_meta(log)
    if meta['cwd'] is None:
        meta['cwd'] = step_meta['cwd']
    if meta['createdAt'] is None:
        meta['createdAt'] = step_meta['createdAt'] or log.stat().st_mtime
    if meta['parentSession'] is None:
        meta['parentSession'] = step_meta['parentSession']
    return meta


def antigravity_candidates(sessions_dirs):
    """Transcripts Antigravity candidats triés du plus récent au plus ancien."""
    roots = [sessions_dirs] if isinstance(sessions_dirs, (str, Path)) else list(sessions_dirs)
    out = []
    for entry in roots:
        p = Path(entry)
        if not p.is_dir():
            continue
        root = p.resolve()
        for session in root.iterdir():
            if not session.is_dir() or not SESSION_ID.fullmatch(session.name):
                continue
            log = _antigravity_transcript_of(session)
            if log is not None and _inside(log, root):
                out.append(log)
    if not out and not any(Path(r).is_dir() for r in roots):
        raise ReaderError('sessions_unavailable', 'Répertoire des sessions Antigravity introuvable.')
    return sorted(out, key=lambda p: (p.stat().st_mtime, str(p)), reverse=True)


def _is_reprise_antigravity_tool(name):
    return isinstance(name, str) and (name.startswith(hc.REPRISE_TOOL_PREFIX) or name in ANTIGRAVITY_REPRISE_TOOLS)


def _extract_antigravity_user_text(raw):
    m = _USER_REQUEST_RE.search(raw)
    return m.group(1).strip() if m else raw.strip()


def _strip_checkpoints(text):
    spans = hc.find_checkpoints(text)
    if not spans:
        return text
    out, cursor = [], 0
    for _, start, end in spans:
        out.append(text[cursor:start])
        cursor = end
    out.append(text[cursor:])
    return ''.join(out)


def normalize_antigravity(raw_entries, *, reprise_origin=None, assistant_chars=ASSISTANT_CHARS):
    """Entrées transcript.jsonl Antigravity -> (événements neutres, résumé natif ou None, compteurs)."""
    events, summary = [], None
    stats = {'operator': 0, 'assistant': 0, 'receipt': 0, 'excluded_tool': 0,
             'reinjected_checkpoints': 0, 'native_compactions': 0, 'pruned_duplicates': 0}
    first_operator = True
    seq_cursor = 0
    for idx, item in enumerate(raw_entries):
        step = item.get('step_index')
        seq = step if isinstance(step, int) else idx
        kind = item.get('type')
        source = item.get('source') or ''
        ts = item.get('created_at') or item.get('createdAt')
        content = item.get('content')
        if kind == 'USER_INPUT' and isinstance(content, str):
            ctx_match = _CONTEXT_SUMMARY_RE.search(content)
            if ctx_match:
                ctx_text = ctx_match.group(1)
                blocks = [ctx_text[s:e] for _, s, e in hc.find_checkpoints(ctx_text)]
                if blocks:
                    seq_cursor += 1
                    events.append({'seq': max(seq, seq_cursor), 'role': 'operator',
                                   'text': '\n'.join(blocks), 'ts': ts if isinstance(ts, str) else None})
                    stats['reinjected_checkpoints'] += len(blocks)
                remainder = _strip_checkpoints(ctx_text).strip()
                if remainder:
                    stats['native_compactions'] += 1
                    summary = {'seq': seq, 'chars': len(remainder), 'text': remainder, 'compaction_id': None}
            else:
                text = _extract_antigravity_user_text(content)
                blocks = [text[s:e] for _, s, e in hc.find_checkpoints(text)]
                if blocks:
                    seq_cursor += 1
                    events.append({'seq': max(seq, seq_cursor), 'role': 'operator',
                                   'text': '\n'.join(blocks), 'ts': ts if isinstance(ts, str) else None})
                    stats['reinjected_checkpoints'] += len(blocks)
                clean = _strip_checkpoints(text).strip()
                if clean and source in ('USER_EXPLICIT', '', 'user'):
                    seq_cursor += 1
                    ev = {'seq': max(seq, seq_cursor), 'role': 'operator', 'text': clean,
                          'ts': ts if isinstance(ts, str) else None}
                    if first_operator and reprise_origin is not None:
                        ev['origin'] = ORIGIN_REPRISE_HARNESS
                        rk = reprise_origin.get('request_key')
                        via = 'request_key:' + rk if isinstance(rk, str) else 'antigravity_routes'
                        ev['via'] = via if _VIA.fullmatch(via) else 'antigravity_routes'
                    first_operator = False
                    events.append(ev)
                    stats['operator'] += 1
        elif kind == 'PLANNER_RESPONSE':
            if isinstance(content, str) and content.strip():
                seq_cursor += 1
                events.append({'seq': max(seq, seq_cursor), 'role': 'assistant',
                               'text': content.strip()[:assistant_chars],
                               'ts': ts if isinstance(ts, str) else None})
                stats['assistant'] += 1
            calls = item.get('tool_calls') or []
            if isinstance(calls, list):
                for call in calls:
                    if not isinstance(call, dict):
                        continue
                    name = call.get('name') or ''
                    if _is_reprise_antigravity_tool(name):
                        seq_cursor += 1
                        args_txt = json.dumps(call.get('args', {}), ensure_ascii=False)
                        events.append({'seq': max(seq, seq_cursor), 'role': 'receipt', 'tool': name,
                                       'text': (name + ' ' + args_txt)[:RECEIPT_CHARS],
                                       'ts': ts if isinstance(ts, str) else None})
                        stats['receipt'] += 1
                    else:
                        stats['excluded_tool'] += 1
        elif kind in ('COMPACTION_SUMMARY', 'COMPACTION') and isinstance(content, str) and content.strip():
            stats['native_compactions'] += 1
            summary = {'seq': seq, 'chars': len(content.strip()), 'text': content.strip(), 'compaction_id': None}
    for ev in events:
        if ev.get('ts') is None:
            ev.pop('ts', None)
    return events, summary, stats


def _load_antigravity_entries(log):
    size = log.stat().st_size
    if size > MAX_PLAIN:
        raise ReaderError('session_too_large', 'Journal Antigravity trop volumineux.')
    entries, invalid = [], 0
    with open(log, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except ValueError:
                invalid += 1
                continue
            if not isinstance(item, dict):
                invalid += 1
                continue
            entries.append(item)
    return entries, invalid


# --------------------------------------------------------------------------
# Interface commune

def read_session(harness, session_ref, *, sessions_dir=None, reprise_origin=None, node=None):
    """{'header', 'events', 'native_summary', 'stats', 'log'} d'une session identifiée."""
    if harness not in HARNESSES:
        raise ReaderError('unsupported_harness', 'Harness non pris en charge : %r' % (harness,))
    if harness == 'antigravity':
        dirs = antigravity_sessions_dirs(sessions_dir)
        log = locate_antigravity(dirs, session_ref)
        header = read_antigravity_header(log)
        raw, invalid = _load_antigravity_entries(log)
        events, summary, stats = normalize_antigravity(raw, reprise_origin=reprise_origin)
        stats['invalid_lines'] = invalid
        stats['raw_events'] = len(raw)
        return {'header': header, 'events': events, 'native_summary': summary, 'stats': stats, 'log': log}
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
