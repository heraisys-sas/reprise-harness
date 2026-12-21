"""Project-scoped MCP tools for the unified inter-harness MemoryStore (D07 Phase 2).

No inference, no network, no delegation slot. Every read/write is confined to
the caller's project scopes; writes are forced to `harness_asserted` (or
`compaction_observed` for checkpoints) to prevent Compaction Laundering.
"""
import math
import os
from pathlib import Path
import sqlite3
import stat
import time
import uuid

import identifiers
import memory_store

MEMORY_READ = ('reprise_memory_search', 'reprise_memory_get')
MEMORY_WRITE = ('reprise_memory_put', 'reprise_memory_link', 'reprise_memory_checkpoint')
MEMORY_ALL = MEMORY_READ + MEMORY_WRITE
PUT_KINDS = ('fact', 'decision', 'constraint', 'session_note', 'procedure')
MAX_QUERY_CHARS = 2048
MAX_CHECKPOINT_CHARS = 200000
MAX_EXPIRES_SECONDS = 365 * 86400
MAX_SEARCH_LIMIT = 50
MAX_WEIGHT = 10.0

TOOLS = [
    {
        'name': 'reprise_memory_search',
        'description': (
            'Search this project\'s unified inter-harness memory (FTS5 BM25, diacritic-folded, '
            'secret-redacted). Read-only, no inference. Use authoritative_only=true to exclude '
            'compaction_observed and harness_asserted entries.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'query': {'type': 'string', 'minLength': 1, 'maxLength': MAX_QUERY_CHARS},
                'kinds': {'type': 'array', 'maxItems': len(memory_store.ITEM_KINDS),
                          'items': {'type': 'string', 'enum': list(memory_store.ITEM_KINDS)}},
                'trust_levels': {'type': 'array', 'maxItems': len(memory_store.TRUST_LEVELS),
                                 'items': {'type': 'string', 'enum': list(memory_store.TRUST_LEVELS)}},
                'authoritative_only': {'type': 'boolean', 'default': False},
                'work_id': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'limit': {'type': 'integer', 'minimum': 1, 'maximum': MAX_SEARCH_LIMIT, 'default': 10},
            },
            'required': ['query'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'reprise_memory_get',
        'description': (
            'Fetch one memory item belonging to this project, optionally with bounded graph '
            'neighbors (anti-cycle recursive traversal). Read-only, no inference.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'item_id': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'include_neighbors': {'type': 'boolean', 'default': False},
                'max_depth': {'type': 'integer', 'minimum': 1, 'maximum': memory_store.MAX_DEPTH, 'default': 2},
                'rels': {'type': 'array', 'maxItems': len(memory_store.EDGE_RELS),
                         'items': {'type': 'string', 'enum': list(memory_store.EDGE_RELS)}},
            },
            'required': ['item_id'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'reprise_memory_put',
        'description': (
            'Create or update a secret-redacted memory item in this project. Server forces '
            'trust_level=harness_asserted and recorded_by attribution; authoritative items '
            '(operator_asserted, verified_receipt) cannot be modified via MCP.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'kind': {'type': 'string', 'enum': list(PUT_KINDS), 'default': 'fact'},
                'title': {'type': 'string', 'minLength': 1, 'maxLength': memory_store.MAX_TITLE_CHARS},
                'body': {'type': 'string', 'minLength': 1, 'maxLength': memory_store.MAX_BODY_CHARS},
                'summary': {'type': 'string', 'maxLength': memory_store.MAX_SUMMARY_CHARS, 'default': ''},
                'work_id': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'source': {'type': 'object'},
                'item_id': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'expected_revision': {'type': 'integer', 'minimum': 1},
                'operation_id': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'expires_in_seconds': {'type': 'number', 'exclusiveMinimum': 0, 'maximum': MAX_EXPIRES_SECONDS},
                'deduplicate': {'type': 'boolean', 'default': True},
            },
            'additionalProperties': False,
        },
    },
    {
        'name': 'reprise_memory_link',
        'description': (
            'Create a typed graph edge between two distinct memory items owned by this project. '
            'No inference.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'src_id': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'dst_id': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'rel': {'type': 'string', 'enum': list(memory_store.EDGE_RELS)},
                'weight': {'type': 'number', 'minimum': 0, 'maximum': MAX_WEIGHT, 'default': 1.0},
                'source': {'type': 'object'},
            },
            'required': ['src_id', 'dst_id', 'rel'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'reprise_memory_checkpoint',
        'description': (
            'Ingest a compaction checkpoint atomically into this project memory as '
            'non-authoritative (compaction_observed), secret-redacted data. No inference.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'checkpoint': {'type': 'string', 'minLength': 1, 'maxLength': MAX_CHECKPOINT_CHARS},
                'work_id': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'session_id': {'type': 'string', 'minLength': 1, 'maxLength': 128},
            },
            'required': ['checkpoint'],
            'additionalProperties': False,
        },
    },
]
TOOL_NAMES = frozenset(tool['name'] for tool in TOOLS)


_NOT_FOUND_MESSAGE = 'Item not found in project memory.'
_PROTECTED_RELS = frozenset(('supersedes', 'contradicts'))


class RegistryUnavailable(RuntimeError):
    """projects.sqlite exists (or is a symlink) but cannot be safely read."""


def refused(reason, message):
    return {'status': 'refused', 'reason': reason, 'message': message, 'inference_executed': False}


def _not_found():
    return refused('not_found', _NOT_FOUND_MESSAGE)


def _git_root(path):
    current = Path(os.path.realpath(path))
    for candidate in (current, *current.parents):
        if (candidate / '.git').exists():
            return str(candidate)
    return None


def _db_exists(state_dir):
    path = Path(state_dir) / memory_store.DIR_NAME / memory_store.DB_NAME
    return path.is_file() and not path.is_symlink()


def _open_registry_ro(state_dir):
    """Return ('absent', None), ('ok', conn), or ('error', reason)."""
    db_path = Path(state_dir) / 'projects.sqlite'
    try:
        info = os.lstat(db_path)
    except FileNotFoundError:
        return 'absent', None
    except OSError:
        return 'error', 'Project registry unavailable'
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        return 'error', 'Project registry invalid file or owner'
    try:
        conn = sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True, timeout=2)
        conn.execute('PRAGMA query_only=ON')
        return 'ok', conn
    except sqlite3.Error:
        return 'error', 'Project registry unreadable'


def project_exists(state_dir, project_id):
    """Return True if project_id exists, False if missing, None if registry absent; raises if unreadable."""
    status, conn = _open_registry_ro(state_dir)
    if status == 'absent':
        return None
    if status == 'error':
        raise RegistryUnavailable(conn)
    try:
        row = conn.execute('SELECT 1 FROM projects WHERE id=?', (project_id,)).fetchone()
        return row is not None
    except sqlite3.Error as exc:
        raise RegistryUnavailable('Project registry query failed') from exc
    finally:
        conn.close()


def resolve_project_id(state_dir, project_root):
    canonical = os.path.realpath(project_root)
    git_dir = _git_root(canonical)
    status, conn = _open_registry_ro(state_dir)
    if status == 'error':
        raise RegistryUnavailable(conn)
    if conn is not None:
        try:
            candidates = []
            for base in (canonical, git_dir):
                if not base:
                    continue
                cur = Path(base)
                for p in (cur, *cur.parents):
                    s = str(p)
                    if s not in candidates:
                        candidates.append(s)
            # Most-specific path first across all tables.
            queries = (
                'SELECT project_id FROM project_paths WHERE canonical_path=?',
                'SELECT id FROM projects WHERE root_path=?',
                'SELECT project_id FROM project_workspaces WHERE path=?',
            )
            for candidate in candidates:
                for query in queries:
                    try:
                        row = conn.execute(query, (candidate,)).fetchone()
                    except sqlite3.Error:
                        continue
                    if row and row[0]:
                        return str(row[0])
        finally:
            conn.close()
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f'reprise:project:{git_dir or canonical}'))


def project_scope_ids(store, project_id):
    rows = store.db.execute(
        'SELECT id FROM scopes WHERE project_id=? OR id=?', (project_id, project_id)).fetchall()
    return [row['id'] for row in rows]


def _check_keys(args, allowed):
    if not isinstance(args, dict):
        raise ValueError('Object arguments required')
    extra = set(args) - set(allowed)
    if extra:
        raise ValueError(f'Unknown arguments: {", ".join(sorted(extra))}')


def _opt_str(args, key, max_len, *, required=False, non_empty=True):
    if key not in args or args[key] is None:
        if required:
            raise ValueError(f'{key} is required')
        return None
    val = args[key]
    if not isinstance(val, str) or len(val) > max_len or (non_empty and not val.strip()):
        raise ValueError(f'Invalid {key}')
    return val


def _opt_bool(args, key, default=False):
    val = args.get(key, default)
    if type(val) is not bool:
        raise ValueError(f'{key} must be a boolean')
    return val


def _opt_int(args, key, minimum, maximum, *, default=None, required=False):
    if key not in args or args[key] is None:
        if required:
            raise ValueError(f'{key} is required')
        return default
    val = args[key]
    if type(val) is not int or not minimum <= val <= maximum:
        raise ValueError(f'{key} must be an integer in [{minimum}, {maximum}]')
    return val


def _opt_uuid(args, key):
    val = args.get(key)
    if val is None:
        return None
    return identifiers.canonical_uuid(val, f'{key} must be a canonical UUID')


def _opt_str_list(args, key, allowed):
    val = args.get(key)
    if val is None:
        return None
    if not isinstance(val, list) or len(val) > len(allowed):
        raise ValueError(f'Invalid {key}')
    out = []
    for entry in val:
        if not isinstance(entry, str) or entry not in allowed:
            raise ValueError(f'Invalid {key} entry: {entry!r}')
        out.append(entry)
    return out


def _opt_source(args):
    src = args.get('source')
    if src is None:
        return None
    if not isinstance(src, dict):
        raise ValueError('source must be an object')
    return src


def _opt_expires_at(args):
    if 'expires_in_seconds' not in args or args['expires_in_seconds'] is None:
        return None
    val = args['expires_in_seconds']
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        raise ValueError('expires_in_seconds must be a finite number')
    if not 0 < val <= MAX_EXPIRES_SECONDS:
        raise ValueError(f'expires_in_seconds must be in (0, {MAX_EXPIRES_SECONDS}]')
    return time.time() + float(val)


def _handle_search(state_dir, project_id, args):
    _check_keys(args, ('query', 'kinds', 'trust_levels', 'authoritative_only', 'work_id', 'limit'))
    query = _opt_str(args, 'query', MAX_QUERY_CHARS, required=True)
    kinds = _opt_str_list(args, 'kinds', memory_store.ITEM_KINDS)
    trust_levels = _opt_str_list(args, 'trust_levels', memory_store.TRUST_LEVELS)
    authoritative_only = _opt_bool(args, 'authoritative_only', False)
    work_id = _opt_uuid(args, 'work_id')
    limit = _opt_int(args, 'limit', 1, MAX_SEARCH_LIMIT, default=10)
    if not _db_exists(state_dir):
        return {'status': 'finished', 'project_id': project_id, 'items': [], 'count': 0, 'inference_executed': False}
    with memory_store.MemoryStore(state_dir) as store:
        if work_id is not None:
            rows = store.db.execute(
                'SELECT id FROM scopes WHERE project_id=? AND work_id=?', (project_id, work_id)).fetchall()
            scope_ids = [r['id'] for r in rows]
        else:
            scope_ids = project_scope_ids(store, project_id)
        if not scope_ids:
            return {'status': 'finished', 'project_id': project_id, 'items': [], 'count': 0, 'inference_executed': False}
        items = store.search(
            query, scope_ids=scope_ids, kinds=kinds, trust_levels=trust_levels,
            authoritative_only=authoritative_only, limit=limit)
    return {'status': 'finished', 'project_id': project_id, 'items': items, 'count': len(items), 'inference_executed': False}


def _handle_get(state_dir, project_id, args):
    _check_keys(args, ('item_id', 'include_neighbors', 'max_depth', 'rels'))
    item_id = _opt_str(args, 'item_id', 128, required=True)
    include_neighbors = _opt_bool(args, 'include_neighbors', False)
    max_depth = _opt_int(args, 'max_depth', 1, memory_store.MAX_DEPTH, default=2)
    rels = _opt_str_list(args, 'rels', memory_store.EDGE_RELS)
    if not _db_exists(state_dir):
        return _not_found()
    now = time.time()
    with memory_store.MemoryStore(state_dir) as store:
        scope_ids = set(project_scope_ids(store, project_id))
        item = store.get_item(item_id)
        if item is None or item['scope_id'] not in scope_ids:
            return _not_found()
        if item['expires_at'] is not None and item['expires_at'] <= now:
            return _not_found()
        result = {'status': 'finished', 'project_id': project_id, 'item': item, 'inference_executed': False}
        if include_neighbors:
            result['neighbors'] = store.neighbors(
                item_id, max_depth=max_depth, rels=rels, scope_ids=sorted(scope_ids), now=now)
        return result


def _handle_put(state_dir, project_id, args, client_name, client_source):
    _check_keys(args, ('kind', 'title', 'body', 'summary', 'work_id', 'source',
                       'item_id', 'expected_revision', 'operation_id', 'expires_in_seconds', 'deduplicate'))
    item_id = _opt_str(args, 'item_id', 128)
    expected_revision = _opt_int(args, 'expected_revision', 1, 1_000_000)
    is_update = item_id is not None
    if is_update:
        if expected_revision is None:
            raise ValueError('expected_revision is required when updating item_id')
        create_only = [k for k in ('kind', 'work_id', 'operation_id', 'deduplicate') if k in args]
        if create_only:
            raise ValueError(f'Create-only arguments rejected on update: {", ".join(create_only)}')
    kind = args.get('kind', 'fact')
    if not isinstance(kind, str) or kind not in PUT_KINDS:
        raise ValueError(f'Invalid kind: {kind!r}')
    title = _opt_str(args, 'title', memory_store.MAX_TITLE_CHARS, required=not is_update)
    body = _opt_str(args, 'body', memory_store.MAX_BODY_CHARS, required=not is_update)
    summary = _opt_str(args, 'summary', memory_store.MAX_SUMMARY_CHARS, non_empty=False)
    work_id = _opt_uuid(args, 'work_id')
    source = _opt_source(args)
    operation_id = _opt_str(args, 'operation_id', 128)
    expires_at = _opt_expires_at(args)
    deduplicate = _opt_bool(args, 'deduplicate', True)
    recorded_by = {
        'harness_id': (client_name or 'mcp')[:80],
        'client_source': (client_source or 'mcp')[:80],
        'trust': 'harness_asserted',
    }
    with memory_store.MemoryStore(state_dir) as store:
        if is_update:
            scope_ids = set(project_scope_ids(store, project_id))
            existing = store.get_item(item_id)
            if existing is None or existing['scope_id'] not in scope_ids:
                return _not_found()
            if existing['trust_level'] != 'harness_asserted':
                return refused(
                    'insufficient_trust',
                    'MCP harness can only modify harness_asserted items; create a new item and link it.',
                )
            try:
                updated = store.update_item(
                    item_id, expected_revision=expected_revision, title=title, body=body,
                    summary=summary, source=source, recorded_by=recorded_by,
                    expires_at=(... if 'expires_in_seconds' not in args else expires_at),
                    trust_level='harness_asserted',
                    forbid_current_trust=memory_store.AUTHORITATIVE_TRUST_LEVELS,
                )
            except memory_store.InsufficientTrust:
                return refused(
                    'insufficient_trust',
                    'MCP harness can only modify harness_asserted items; create a new item and link it.',
                )
            return {'status': 'finished', 'project_id': project_id, 'item': updated, 'inference_executed': False}
        if work_id is not None:
            sid = store.ensure_scope('work', project_id=project_id, work_id=work_id)
        else:
            sid = store.ensure_scope('project', scope_id=project_id, project_id=project_id)
        item = store.put_item(
            sid, kind=kind, trust_level='harness_asserted', title=title, body=body,
            summary=summary or '', source=source, recorded_by=recorded_by,
            operation_id=operation_id, expires_at=expires_at, deduplicate=deduplicate,
        )
        return {'status': 'finished', 'project_id': project_id, 'item': item, 'inference_executed': False}


def _handle_link(state_dir, project_id, args):
    _check_keys(args, ('src_id', 'dst_id', 'rel', 'weight', 'source'))
    src_id = _opt_str(args, 'src_id', 128, required=True)
    dst_id = _opt_str(args, 'dst_id', 128, required=True)
    if src_id == dst_id:
        raise ValueError('src_id and dst_id must differ')
    rel = args.get('rel')
    if not isinstance(rel, str) or rel not in memory_store.EDGE_RELS:
        raise ValueError(f'Invalid rel: {rel!r}')
    weight = args.get('weight', 1.0)
    if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not math.isfinite(weight):
        raise ValueError('weight must be a finite number')
    if not 0.0 <= float(weight) <= MAX_WEIGHT:
        raise ValueError(f'weight must be in [0, {MAX_WEIGHT}]')
    source = _opt_source(args)
    if not _db_exists(state_dir):
        return _not_found()
    with memory_store.MemoryStore(state_dir) as store:
        scope_ids = set(project_scope_ids(store, project_id))
        src = store.get_item(src_id)
        dst = store.get_item(dst_id)
        if src is None or dst is None or src['scope_id'] not in scope_ids or dst['scope_id'] not in scope_ids:
            return _not_found()
        if rel in _PROTECTED_RELS and dst['trust_level'] in memory_store.AUTHORITATIVE_TRUST_LEVELS:
            return refused(
                'insufficient_trust',
                f'MCP harness cannot attach {rel} pointing to authoritative memory.',
            )
        edge = store.add_edge(src_id, dst_id, rel, weight=float(weight), source=source, replace=False)
        if not edge.pop('created', True):
            return refused('edge_exists', 'Edge already exists and cannot be overwritten via MCP.')
    return {'status': 'finished', 'project_id': project_id, 'edge': edge, 'inference_executed': False}


def _handle_checkpoint(state_dir, project_id, args, client_name, vault_root):
    _check_keys(args, ('checkpoint', 'work_id', 'session_id'))
    checkpoint = _opt_str(args, 'checkpoint', MAX_CHECKPOINT_CHARS, required=True)
    work_id = _opt_uuid(args, 'work_id')
    session_id = _opt_str(args, 'session_id', 128)
    with memory_store.MemoryStore(state_dir) as store:
        ingested = store.ingest_checkpoint(
            checkpoint, harness=client_name or 'mcp', project_id=project_id,
            work_id=work_id, session_id=session_id, vault_root=vault_root,
        )
    return {'status': 'finished', 'project_id': project_id, 'checkpoint': ingested, 'inference_executed': False}


def call(state_dir, project_root, name, args, *, client_name=None, client_source=None, vault_root=None):
    if name not in TOOL_NAMES:
        raise ValueError(f'Unknown memory tool: {name!r}')
    try:
        project_id = resolve_project_id(state_dir, project_root)
    except RegistryUnavailable:
        return refused('memory_unavailable', 'Project registry is present but unreadable.')
    if name == 'reprise_memory_search':
        return _handle_search(state_dir, project_id, args)
    if name == 'reprise_memory_get':
        return _handle_get(state_dir, project_id, args)
    if name == 'reprise_memory_put':
        return _handle_put(state_dir, project_id, args, client_name, client_source)
    if name == 'reprise_memory_link':
        return _handle_link(state_dir, project_id, args)
    return _handle_checkpoint(state_dir, project_id, args, client_name, vault_root)
