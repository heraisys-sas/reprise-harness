"""Unified inter-harness memory store (D07 Phase 1, Option A: 0600 .noindex WAL + redaction + selective Vault)."""
from array import array
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import struct
import sys
import time
import unicodedata
import uuid
import weakref

import filesystem_guards
import secret_patterns

SCHEMA_COMPONENT = 'memory_store'
SCHEMA_VERSION = 1
VAULT_PURPOSE = 'orchestrator-memory-v1'
DIR_NAME = 'memory.noindex'
DB_NAME = 'memory.sqlite'

SCOPE_KINDS = ('user', 'project', 'work', 'harness')
ITEM_KINDS = ('fact', 'decision', 'constraint', 'checkpoint_summary', 'session_note', 'procedure')
AUTHORITATIVE_TRUST_LEVELS = ('operator_asserted', 'verified_receipt')
NON_AUTHORITATIVE_TRUST_LEVELS = ('compaction_observed', 'harness_asserted')
TRUST_LEVELS = AUTHORITATIVE_TRUST_LEVELS + NON_AUTHORITATIVE_TRUST_LEVELS
_TRUST_RANK = {
    'compaction_observed': 0,
    'harness_asserted': 1,
    'verified_receipt': 2,
    'operator_asserted': 3,
}
EDGE_RELS = ('supersedes', 'contradicts', 'derived_from', 'mentions_issue', 'relates_to', 'in_work')

RRF_K = 60
SEMANTIC_DEPTH = 5
SEMANTIC_Z = 1.5
SEMANTIC_WEIGHT = 0.5
SEMANTIC_MIN_CORPUS = 5
MAX_TITLE_CHARS = 512
MAX_BODY_CHARS = 64 * 1024
MAX_SUMMARY_CHARS = 8 * 1024
MAX_SOURCE_BYTES = 8 * 1024
MAX_DEPTH = 4
MAX_LIMIT = 200


class InsufficientTrust(ValueError):
    """Raised when an operation attempts to modify or elevate beyond allowed trust."""

_STOPWORDS = frozenset(
    'a au aux avec ce ces cet cette d dans de des du elle en est et il ils je l la le les '
    'leur leurs lui mais me meme mes mon n ne ni nos notre nous on ou par pas pour qu que qui '
    's sa sans se ses son sont sur ta te tes ton tu un une vos votre vous y '
    'an and are as at be by for from in is it of on or the to with'.split()
)
_FTS_TOKEN_RE = re.compile(r'[a-z0-9]+')

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    component TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    applied_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS scopes (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('user','project','work','harness')),
    subject_id TEXT,
    project_id TEXT,
    work_id TEXT,
    label TEXT,
    created_at REAL NOT NULL,
    UNIQUE(kind, subject_id, project_id, work_id)
);
CREATE TABLE IF NOT EXISTS memory_items (
    seq INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    scope_id TEXT NOT NULL REFERENCES scopes(id),
    kind TEXT NOT NULL CHECK(kind IN ('fact','decision','constraint','checkpoint_summary','session_note','procedure')),
    trust_level TEXT NOT NULL CHECK(trust_level IN ('operator_asserted','verified_receipt','compaction_observed','harness_asserted')),
    revision INTEGER NOT NULL DEFAULT 1,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    source_json TEXT NOT NULL,
    recorded_by_json TEXT NOT NULL,
    digest TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    expires_at REAL,
    deleted_at REAL
);
CREATE INDEX IF NOT EXISTS idx_memory_items_scope_deleted ON memory_items(scope_id, deleted_at);
CREATE INDEX IF NOT EXISTS idx_memory_items_scope_digest ON memory_items(scope_id, digest);
CREATE INDEX IF NOT EXISTS idx_memory_items_trust ON memory_items(trust_level);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    title, body, summary,
    content='memory_items',
    content_rowid='rowid',
    tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS memory_items_ai AFTER INSERT ON memory_items BEGIN
    INSERT INTO memory_fts(rowid, title, body, summary)
    VALUES (new.rowid, new.title, new.body, new.summary);
END;
CREATE TRIGGER IF NOT EXISTS memory_items_ad AFTER DELETE ON memory_items BEGIN
    INSERT INTO memory_fts(memory_fts, rowid, title, body, summary)
    VALUES ('delete', old.rowid, old.title, old.body, old.summary);
END;
CREATE TRIGGER IF NOT EXISTS memory_items_au AFTER UPDATE ON memory_items BEGIN
    INSERT INTO memory_fts(memory_fts, rowid, title, body, summary)
    VALUES ('delete', old.rowid, old.title, old.body, old.summary);
    INSERT INTO memory_fts(rowid, title, body, summary)
    VALUES (new.rowid, new.title, new.body, new.summary);
END;

CREATE TABLE IF NOT EXISTS memory_checkpoints (
    id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL REFERENCES scopes(id),
    work_id TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    harness TEXT NOT NULL,
    session_id TEXT,
    content_sha256 TEXT NOT NULL,
    payload_enc BLOB,
    summary TEXT NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE(scope_id, harness, content_sha256)
);
CREATE TABLE IF NOT EXISTS memory_edges (
    src_id TEXT NOT NULL REFERENCES memory_items(id),
    dst_id TEXT NOT NULL REFERENCES memory_items(id),
    rel TEXT NOT NULL CHECK(rel IN ('supersedes','contradicts','derived_from','mentions_issue','relates_to','in_work')),
    weight REAL NOT NULL DEFAULT 1.0,
    source_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    PRIMARY KEY(src_id, dst_id, rel)
);
CREATE INDEX IF NOT EXISTS idx_memory_edges_dst_rel ON memory_edges(dst_id, rel);
CREATE TABLE IF NOT EXISTS memory_chunks (
    chunk_id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES memory_items(id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    model TEXT NOT NULL,
    revision TEXT NOT NULL,
    dim INTEGER NOT NULL,
    vector BLOB NOT NULL,
    UNIQUE(item_id, chunk_index, model, revision)
);
CREATE TABLE IF NOT EXISTS memory_operations (
    scope_id TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    signature TEXT NOT NULL,
    result_json TEXT NOT NULL,
    intent_state TEXT NOT NULL CHECK(intent_state IN ('admitted','recorded')),
    created_at REAL NOT NULL,
    PRIMARY KEY(scope_id, operation_id)
);
"""


def _safe_close(conn):
    try:
        conn.close()
    except sqlite3.Error:
        pass


def _ensure_private_file(path):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError(f'Fichier mémoire non régulier ou propriétaire invalide : {path}')
        if info.st_mode & 0o077:
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def _fold(text):
    return ''.join(c for c in unicodedata.normalize('NFD', text.lower()) if not unicodedata.combining(c))


def _redact_text(value, limit=MAX_BODY_CHARS):
    if not isinstance(value, str):
        raise ValueError('Text string required')
    return secret_patterns.redact(value)[:limit]


def _redact_value(value):
    if isinstance(value, str):
        return secret_patterns.redact(value)
    if isinstance(value, dict):
        return {secret_patterns.redact(str(k)): _redact_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_value(v) for v in value]
    return value


def _redact_obj(obj, *, max_bytes=MAX_SOURCE_BYTES):
    raw = json.dumps(_redact_value(obj if obj is not None else {}), sort_keys=True, ensure_ascii=False)
    if max_bytes is not None and len(raw.encode('utf-8')) > max_bytes:
        raise ValueError(f'Serialized metadata exceeds {max_bytes} bytes')
    return raw


def _digest(kind, trust_level, title, body):
    return hashlib.sha256(f'{kind}\0{trust_level}\0{title}\0{body}'.encode('utf-8')).hexdigest()


def pack_vector(values):
    if not isinstance(values, (list, tuple)) or not values:
        raise ValueError('Non-empty vector required')
    return struct.pack(f'<{len(values)}f', *(float(v) for v in values))


def unpack_vector(blob):
    if not blob or len(blob) % 4 != 0:
        return []
    arr = array('f')
    arr.frombytes(blob)
    if sys.byteorder != 'little':
        arr.byteswap()
    return arr.tolist()


def _cosine(a, b):
    if not a or len(a) != len(b):
        return 0.0
    norm = math.sqrt(sum(v * v for v in a) * sum(v * v for v in b))
    return sum(x * y for x, y in zip(a, b)) / norm if norm else 0.0


def _fts_query(query):
    """Build a safe quoted FTS5 OR query immune to operator injection."""
    tokens = [t for t in _FTS_TOKEN_RE.findall(_fold(query)) if len(t) > 1 and t not in _STOPWORDS]
    if not tokens:
        tokens = [t for t in _FTS_TOKEN_RE.findall(_fold(query)) if t]
    seen = []
    for tok in tokens:
        if tok not in seen:
            seen.append(tok)
    return ' OR '.join(f'"{tok}"' for tok in seen[:24])


def has_sqlite_vec(conn):
    if not hasattr(conn, 'enable_load_extension'):
        return False
    try:
        conn.execute("SELECT vec_version()").fetchone()
        return True
    except sqlite3.Error:
        return False


def _validate_choice(value, allowed, name):
    if value not in allowed:
        raise ValueError(f'Invalid {name}: {value!r}')
    return value


def _scope_id(kind, subject_id, project_id, work_id):
    raw = f'reprise:scope:{kind}:{subject_id or ""}:{project_id or ""}:{work_id or ""}'
    return str(uuid.uuid5(uuid.NAMESPACE_URL, raw))


def _row_to_item(row):
    item = dict(row)
    item.pop('seq', None)
    item.pop('vector', None)
    item.pop('bm25_score', None)
    item['source'] = json.loads(item.pop('source_json'))
    item['recorded_by'] = json.loads(item.pop('recorded_by_json'))
    return item


def _default_seal(vault_root, data):
    import vault
    return vault.crypt(data, VAULT_PURPOSE, 'seal')


class MemoryStore:
    def __init__(self, state_dir, *, db_path=None):
        self.state_dir = Path(state_dir).expanduser().absolute()
        if db_path is not None:
            self.db_path = Path(db_path).expanduser().absolute()
            self.directory = self.db_path.parent
        else:
            self.directory = self.state_dir / DIR_NAME
            self.db_path = self.directory / DB_NAME
        if self.state_dir.is_symlink():
            raise ValueError(f'Dossier d’état symbolique refusé : {self.state_dir}')
        if not self.state_dir.exists():
            self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        filesystem_guards.ensure_dir_0700(self.directory)
        if self.db_path.is_symlink():
            raise ValueError(f'Base mémoire symbolique refusée : {self.db_path}')
        _ensure_private_file(self.db_path)
        try:
            self.db = sqlite3.connect(str(self.db_path), timeout=5.0)
            self.db.row_factory = sqlite3.Row
            self.db.execute('PRAGMA journal_mode=WAL')
            self.db.execute('PRAGMA busy_timeout=5000')
            self.db.execute('PRAGMA foreign_keys=ON')
            self.db.execute('PRAGMA synchronous=NORMAL')
            self.db.execute('PRAGMA temp_store=MEMORY')
            self.db.execute('PRAGMA secure_delete=ON')
            self._init_schema()
        except BaseException:
            if hasattr(self, 'db'):
                _safe_close(self.db)
            raise
        weakref.finalize(self, _safe_close, self.db)

    def _init_schema(self):
        self.db.executescript(_SCHEMA_SQL)
        row = self.db.execute(
            'SELECT version FROM schema_migrations WHERE component=?', (SCHEMA_COMPONENT,)
        ).fetchone()
        if row is None:
            self.db.execute(
                'INSERT INTO schema_migrations(component, version, applied_at) VALUES (?,?,?)',
                (SCHEMA_COMPONENT, SCHEMA_VERSION, time.time()))
        elif row['version'] > SCHEMA_VERSION:
            raise ValueError(f'Unsupported {SCHEMA_COMPONENT} schema version: {row["version"]} > {SCHEMA_VERSION}')
        self.db.commit()

    @contextlib.contextmanager
    def _tx(self):
        if self.db.in_transaction:
            self.db.commit()
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
        except BaseException:
            if self.db.in_transaction:
                self.db.rollback()
            raise
        else:
            if self.db.in_transaction:
                self.db.commit()

    def close(self):
        _safe_close(self.db)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def _ensure_scope_tx(self, kind, *, scope_id=None, subject_id=None, project_id=None, work_id=None, label=None):
        _validate_choice(kind, SCOPE_KINDS, 'scope kind')
        sid = scope_id or _scope_id(kind, subject_id, project_id, work_id)
        safe_label = _redact_text(label, limit=256) if label is not None else None
        row = self.db.execute(
            'SELECT id FROM scopes WHERE id=? OR (kind=? AND subject_id IS ? AND project_id IS ? AND work_id IS ?)',
            (sid, kind, subject_id, project_id, work_id)).fetchone()
        if row is not None:
            return row['id']
        self.db.execute(
            'INSERT INTO scopes(id, kind, subject_id, project_id, work_id, label, created_at) VALUES (?,?,?,?,?,?,?)',
            (sid, kind, subject_id, project_id, work_id, safe_label, time.time()))
        return sid

    def ensure_scope(self, kind, *, scope_id=None, subject_id=None, project_id=None, work_id=None, label=None):
        with self._tx():
            return self._ensure_scope_tx(kind, scope_id=scope_id, subject_id=subject_id,
                                         project_id=project_id, work_id=work_id, label=label)

    def _put_item_tx(self, scope_id, *, kind, trust_level, title, body, summary='',
                     source=None, recorded_by=None, item_id=None, operation_id=None,
                     expires_at=None, deduplicate=False):
        _validate_choice(kind, ITEM_KINDS, 'item kind')
        _validate_choice(trust_level, TRUST_LEVELS, 'trust_level')
        safe_title = _redact_text(title, limit=MAX_TITLE_CHARS).strip()
        safe_body = _redact_text(body, limit=MAX_BODY_CHARS)
        safe_summary = _redact_text(summary, limit=MAX_SUMMARY_CHARS)
        if not safe_title:
            raise ValueError('Title must be non-empty')
        source_json = _redact_obj(source)
        recorded_json = _redact_obj(recorded_by or {'trust': trust_level})
        digest = _digest(kind, trust_level, safe_title, safe_body)
        sig_payload = {'scope_id': scope_id, 'kind': kind, 'trust_level': trust_level,
                       'title': safe_title, 'body': safe_body, 'summary': safe_summary,
                       'source': source_json, 'expires_at': expires_at}
        signature = hashlib.sha256(json.dumps(sig_payload, sort_keys=True).encode('utf-8')).hexdigest()
        if operation_id is not None:
            op_row = self.db.execute(
                'SELECT signature, result_json FROM memory_operations WHERE scope_id=? AND operation_id=?',
                (scope_id, operation_id)).fetchone()
            if op_row is not None:
                if op_row['signature'] != signature:
                    raise ValueError('Operation ID reused with different content')
                return json.loads(op_row['result_json'])
        if deduplicate:
            existing = self.db.execute(
                'SELECT * FROM memory_items WHERE scope_id=? AND digest=? AND deleted_at IS NULL LIMIT 1',
                (scope_id, digest)).fetchone()
            if existing is not None:
                result = _row_to_item(existing)
                result['deduplicated'] = True
                if operation_id is not None:
                    self.db.execute(
                        'INSERT INTO memory_operations VALUES (?,?,?,?,?,?)',
                        (scope_id, operation_id, signature, json.dumps(result), 'recorded', time.time()))
                return result
        ident = item_id or str(uuid.uuid4())
        now = time.time()
        self.db.execute(
            'INSERT INTO memory_items(id, scope_id, kind, trust_level, revision, title, body, summary, '
            'source_json, recorded_by_json, digest, created_at, updated_at, expires_at, deleted_at) '
            'VALUES (?,?,?,?,1,?,?,?,?,?,?,?,?,?,NULL)',
            (ident, scope_id, kind, trust_level, safe_title, safe_body, safe_summary,
             source_json, recorded_json, digest, now, now, expires_at))
        row = self.db.execute('SELECT * FROM memory_items WHERE id=?', (ident,)).fetchone()
        result = _row_to_item(row)
        if operation_id is not None:
            self.db.execute(
                'INSERT INTO memory_operations VALUES (?,?,?,?,?,?)',
                (scope_id, operation_id, signature, json.dumps(result), 'recorded', now))
        return result

    def put_item(self, scope_id, *, kind, trust_level, title, body, summary='',
                 source=None, recorded_by=None, item_id=None, operation_id=None,
                 expires_at=None, deduplicate=False):
        with self._tx():
            return self._put_item_tx(
                scope_id, kind=kind, trust_level=trust_level, title=title, body=body,
                summary=summary, source=source, recorded_by=recorded_by, item_id=item_id,
                operation_id=operation_id, expires_at=expires_at, deduplicate=deduplicate)

    def get_item(self, item_id, *, include_deleted=False):
        sql = 'SELECT * FROM memory_items WHERE id=?'
        if not include_deleted:
            sql += ' AND deleted_at IS NULL'
        row = self.db.execute(sql, (item_id,)).fetchone()
        return _row_to_item(row) if row is not None else None

    def update_item(self, item_id, *, expected_revision, title=None, body=None,
                    summary=None, source=None, recorded_by=None, expires_at=...,
                    trust_level=None, forbid_current_trust=None):
        with self._tx():
            row = self.db.execute(
                'SELECT * FROM memory_items WHERE id=? AND deleted_at IS NULL', (item_id,)).fetchone()
            if row is None or row['revision'] != expected_revision:
                raise ValueError('Missing item or revision conflict')
            if forbid_current_trust and row['trust_level'] in forbid_current_trust:
                raise InsufficientTrust(f'Cannot modify item with trust_level={row["trust_level"]}')
            new_trust = row['trust_level']
            if trust_level is not None:
                _validate_choice(trust_level, TRUST_LEVELS, 'trust_level')
                if _TRUST_RANK[trust_level] > _TRUST_RANK[row['trust_level']]:
                    raise InsufficientTrust('Cannot elevate trust_level via update_item')
                new_trust = trust_level
            new_title = _redact_text(title, limit=MAX_TITLE_CHARS).strip() if title is not None else row['title']
            new_body = _redact_text(body, limit=MAX_BODY_CHARS) if body is not None else row['body']
            new_summary = _redact_text(summary, limit=MAX_SUMMARY_CHARS) if summary is not None else row['summary']
            new_source = _redact_obj(source) if source is not None else row['source_json']
            new_recorded = _redact_obj(recorded_by) if recorded_by is not None else row['recorded_by_json']
            new_expires = row['expires_at'] if expires_at is ... else expires_at
            if not new_title:
                raise ValueError('Title must be non-empty')
            new_digest = _digest(row['kind'], new_trust, new_title, new_body)
            cursor = self.db.execute(
                'UPDATE memory_items SET trust_level=?, title=?, body=?, summary=?, source_json=?, '
                'recorded_by_json=?, digest=?, expires_at=?, revision=revision+1, updated_at=? '
                'WHERE id=? AND revision=? AND deleted_at IS NULL',
                (new_trust, new_title, new_body, new_summary, new_source, new_recorded, new_digest,
                 new_expires, time.time(), item_id, expected_revision))
            if cursor.rowcount != 1:
                raise ValueError('Revision conflict')
            updated = self.db.execute('SELECT * FROM memory_items WHERE id=?', (item_id,)).fetchone()
        return _row_to_item(updated)

    def delete_item(self, item_id, *, expected_revision=None, purge=False):
        now = time.time()
        with self._tx():
            if purge:
                if expected_revision is not None:
                    row = self.db.execute(
                        'SELECT id FROM memory_items WHERE id=? AND revision=?',
                        (item_id, expected_revision)).fetchone()
                else:
                    row = self.db.execute('SELECT id FROM memory_items WHERE id=?', (item_id,)).fetchone()
                if row is None:
                    raise ValueError('Missing item or revision conflict')
                self.db.execute('DELETE FROM memory_edges WHERE src_id=? OR dst_id=?', (item_id, item_id))
                self.db.execute('DELETE FROM memory_chunks WHERE item_id=?', (item_id,))
                self.db.execute("DELETE FROM memory_operations WHERE json_extract(result_json, '$.id')=?", (item_id,))
                self.db.execute('DELETE FROM memory_items WHERE id=?', (item_id,))
                return {'id': item_id, 'deleted': True, 'purged': True, 'deleted_at': now}
            if expected_revision is not None:
                cursor = self.db.execute(
                    'UPDATE memory_items SET deleted_at=?, updated_at=? WHERE id=? AND revision=? AND deleted_at IS NULL',
                    (now, now, item_id, expected_revision))
            else:
                cursor = self.db.execute(
                    'UPDATE memory_items SET deleted_at=?, updated_at=? WHERE id=? AND deleted_at IS NULL',
                    (now, now, item_id))
            if cursor.rowcount != 1:
                raise ValueError('Missing item or revision conflict')
        return {'id': item_id, 'deleted': True, 'purged': False, 'deleted_at': now}

    def _add_edge_tx(self, src_id, dst_id, rel, *, weight=1.0, source=None, replace=True):
        _validate_choice(rel, EDGE_RELS, 'edge rel')
        source_json = _redact_obj(source)
        now = time.time()
        verb = 'INSERT OR REPLACE' if replace else 'INSERT OR IGNORE'
        cursor = self.db.execute(
            f'{verb} INTO memory_edges(src_id, dst_id, rel, weight, source_json, created_at) '
            'VALUES (?,?,?,?,?,?)',
            (src_id, dst_id, rel, float(weight), source_json, now))
        return {'src_id': src_id, 'dst_id': dst_id, 'rel': rel, 'weight': float(weight),
                'created': cursor.rowcount == 1}

    def add_edge(self, src_id, dst_id, rel, *, weight=1.0, source=None, replace=True):
        with self._tx():
            return self._add_edge_tx(src_id, dst_id, rel, weight=weight, source=source, replace=replace)

    def neighbors(self, item_id, *, max_depth=2, rels=None, include_deleted=False,
                  scope_ids=None, limit=MAX_LIMIT, now=None):
        if type(max_depth) is not int or not 1 <= max_depth <= MAX_DEPTH:
            raise ValueError(f'max_depth must be in [1, {MAX_DEPTH}]')
        if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
            raise ValueError(f'limit must be in [1, {MAX_LIMIT}]')
        if scope_ids is not None and not scope_ids:
            return []
        rel_clause = ''
        if rels:
            for r in rels:
                _validate_choice(r, EDGE_RELS, 'edge rel')
            placeholders = ','.join('?' for _ in rels)
            rel_clause = f' AND e.rel IN ({placeholders})'
        scope_join = ''
        scope_clause = ''
        if scope_ids is not None:
            sp = ','.join('?' for _ in scope_ids)
            scope_join = ' JOIN memory_items ni ON ni.id = e.dst_id'
            scope_clause = f' AND ni.scope_id IN ({sp})'
        now = time.time() if now is None else now
        deleted_clause = '' if include_deleted else ' AND m.deleted_at IS NULL AND (m.expires_at IS NULL OR m.expires_at > ?)'
        sql = f'''
            WITH RECURSIVE walk(id, rel, depth, path) AS (
                SELECT ?, NULL, 0, ?
                UNION ALL
                SELECT e.dst_id, e.rel, w.depth + 1, w.path || e.dst_id || '|'
                FROM walk w
                JOIN memory_edges e ON e.src_id = w.id{scope_join}
                WHERE w.depth < ? AND instr(w.path, '|' || e.dst_id || '|') = 0 {rel_clause}{scope_clause}
            )
            SELECT m.*, w.rel AS edge_rel, w.depth AS edge_depth
            FROM walk w
            JOIN memory_items m ON m.id = w.id
            WHERE w.depth > 0 {deleted_clause}
            ORDER BY w.depth, m.updated_at DESC
            LIMIT ?
        '''
        # Parameters ordered to match CTE and outer placeholder positions.
        ordered = [item_id, f'|{item_id}|', max_depth]
        if rels:
            ordered.extend(rels)
        if scope_ids is not None:
            ordered.extend(scope_ids)
        if not include_deleted:
            ordered.append(now)
        ordered.append(min(limit * 4, MAX_LIMIT * 4))
        rows = self.db.execute(sql, ordered).fetchall()
        out = []
        seen = set()
        for row in rows:
            if row['id'] in seen:
                continue
            seen.add(row['id'])
            item = _row_to_item(row)
            item['edge_rel'] = row['edge_rel']
            item['edge_depth'] = row['edge_depth']
            out.append(item)
            if len(out) >= limit:
                break
        return out

    def upsert_embeddings(self, item_id, embedding):
        if not isinstance(embedding, dict) or not embedding.get('chunks'):
            return 0
        model = str(embedding.get('model') or 'unknown')
        revision = str(embedding.get('revision') or '0')
        dim = int(embedding.get('dimension') or 0)
        chunks = embedding['chunks']
        if dim <= 0 or not all(isinstance(v, (list, tuple)) and len(v) == dim for v in chunks):
            raise ValueError('Embedding chunk dimensions mismatch')
        count = 0
        with self._tx():
            self.db.execute('DELETE FROM memory_chunks WHERE item_id=? AND model=? AND revision=?',
                            (item_id, model, revision))
            for idx, vec in enumerate(chunks):
                chunk_id = hashlib.sha256(f'{item_id}:{model}:{revision}:{idx}'.encode('utf-8')).hexdigest()
                self.db.execute(
                    'INSERT INTO memory_chunks(chunk_id, item_id, chunk_index, model, revision, dim, vector) '
                    'VALUES (?,?,?,?,?,?,?)',
                    (chunk_id, item_id, idx, model, revision, dim, pack_vector(vec)))
                count += 1
        return count

    def index_item_embeddings(self, item_ids=None, *, root=None, binary=None, max_batch=32):
        import private_search
        if item_ids:
            placeholders = ','.join('?' for _ in item_ids)
            rows = self.db.execute(
                f'SELECT id, title, body FROM memory_items WHERE id IN ({placeholders}) AND deleted_at IS NULL LIMIT ?',
                (*item_ids, int(max_batch))).fetchall()
        else:
            rows = self.db.execute(
                'SELECT m.id, m.title, m.body FROM memory_items m '
                'LEFT JOIN memory_chunks c ON c.item_id = m.id '
                'WHERE m.deleted_at IS NULL AND c.item_id IS NULL LIMIT ?',
                (int(max_batch),)).fetchall()
        if not rows:
            return {'indexed': 0, 'chunks': 0, 'available': True}
        texts = [f"{r['title']}\n{r['body']}" for r in rows]
        try:
            docs = private_search.embed_documents(root, texts, binary=binary)
        except Exception:
            return {'indexed': 0, 'chunks': 0, 'available': False}
        indexed = chunks = 0
        for row, emb in zip(rows, docs):
            if emb:
                n = self.upsert_embeddings(row['id'], emb)
                if n:
                    indexed += 1
                    chunks += n
        return {'indexed': indexed, 'chunks': chunks, 'available': indexed > 0}

    def search(self, query, *, scope_ids=None, kinds=None, trust_levels=None,
               authoritative_only=False, query_embedding=None, limit=10, now=None):
        if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
            raise ValueError(f'limit must be in [1, {MAX_LIMIT}]')
        now = time.time() if now is None else now
        where = ['m.deleted_at IS NULL', '(m.expires_at IS NULL OR m.expires_at > ?)']
        params = [now]
        if scope_ids:
            placeholders = ','.join('?' for _ in scope_ids)
            where.append(f'm.scope_id IN ({placeholders})')
            params.extend(scope_ids)
        if kinds:
            for k in kinds:
                _validate_choice(k, ITEM_KINDS, 'item kind')
            placeholders = ','.join('?' for _ in kinds)
            where.append(f'm.kind IN ({placeholders})')
            params.extend(kinds)
        effective_trust = list(AUTHORITATIVE_TRUST_LEVELS) if authoritative_only else (
            list(trust_levels) if trust_levels else None)
        if authoritative_only and trust_levels:
            effective_trust = [t for t in trust_levels if t in AUTHORITATIVE_TRUST_LEVELS]
            if not effective_trust:
                return []
        if effective_trust:
            for t in effective_trust:
                _validate_choice(t, TRUST_LEVELS, 'trust_level')
            placeholders = ','.join('?' for _ in effective_trust)
            where.append(f'm.trust_level IN ({placeholders})')
            params.extend(effective_trust)
        filter_sql = ' AND '.join(where)

        items_by_id = {}
        lexical_order = []
        fts_q = _fts_query(query) if isinstance(query, str) and query.strip() else ''
        if fts_q:
            lex_rows = self.db.execute(
                f'SELECT m.*, bm25(memory_fts) AS bm25_score FROM memory_fts '
                f'JOIN memory_items m ON m.rowid = memory_fts.rowid '
                f'WHERE memory_fts MATCH ? AND {filter_sql} '
                f'ORDER BY bm25_score LIMIT ?',
                [fts_q, *params, max(limit * 4, 40)]).fetchall()
            for r in lex_rows:
                items_by_id[r['id']] = r
                lexical_order.append(r['id'])

        semantic_order = []
        if isinstance(query_embedding, dict) and query_embedding.get('chunks'):
            q_model = str(query_embedding.get('model') or 'unknown')
            q_rev = str(query_embedding.get('revision') or '0')
            q_dim = int(query_embedding.get('dimension') or 0)
            q_vec = query_embedding['chunks'][0]
            if q_dim > 0 and len(q_vec) == q_dim:
                vec_rows = self.db.execute(
                    f'SELECT m.*, c.vector FROM memory_chunks c '
                    f'JOIN memory_items m ON m.id = c.item_id '
                    f'WHERE c.model=? AND c.revision=? AND c.dim=? AND {filter_sql}',
                    [q_model, q_rev, q_dim, *params]).fetchall()
                best = {}
                for r in vec_rows:
                    score = _cosine(q_vec, unpack_vector(r['vector']))
                    ident = r['id']
                    if ident not in best or score > best[ident]:
                        best[ident] = score
                        items_by_id[ident] = r
                comparable = list(best.values())
                if len(comparable) >= SEMANTIC_MIN_CORPUS:
                    mean = sum(comparable) / len(comparable)
                    std = math.sqrt(sum((s - mean) ** 2 for s in comparable) / len(comparable))
                    floor = mean + SEMANTIC_Z * std
                elif comparable:
                    floor = min(comparable)
                else:
                    floor = math.inf
                ranked = sorted(best.items(), key=lambda kv: -kv[1])
                semantic_order = [ident for ident, score in ranked if score >= floor][:SEMANTIC_DEPTH]

        fused = {}
        for order, weight in ((lexical_order, 1.0), (semantic_order, SEMANTIC_WEIGHT)):
            for pos, ident in enumerate(order):
                fused[ident] = fused.get(ident, 0.0) + weight / (RRF_K + pos + 1)
        lex_set, sem_set = set(lexical_order), set(semantic_order)
        results = []
        norm = (1.0 + SEMANTIC_WEIGHT) / (RRF_K + 1)
        for ident in sorted(fused, key=lambda k: -fused[k])[:limit]:
            item = _row_to_item(items_by_id[ident])
            item['score'] = round(fused[ident] / norm, 4)
            item['match'] = ('hybrid' if ident in lex_set and ident in sem_set
                             else ('semantic' if ident in sem_set else 'lexical'))
            results.append(item)
        return results

    def record_checkpoint_mirror(self, scope_id, *, checkpoint_id, work_id, version,
                                 harness, session_id, raw_payload, summary, seal_fn=None):
        """Redact payload and summary before hashing, sealing, and storing a checkpoint mirror."""
        safe_payload = (
            secret_patterns.redact(raw_payload)
            if isinstance(raw_payload, str)
            else _redact_obj(raw_payload, max_bytes=None)
        )
        safe_summary = _redact_text(summary, limit=240)
        content_sha = hashlib.sha256(safe_payload.encode('utf-8')).hexdigest()
        payload_enc = None
        if seal_fn is not None:
            try:
                payload_enc = seal_fn(safe_payload.encode('utf-8'))
            except Exception:
                payload_enc = None
        safe_harness = _redact_text(harness, limit=80)
        safe_session = _redact_text(session_id, limit=128) if session_id is not None else None
        with self._tx():
            self.db.execute(
                'INSERT OR IGNORE INTO memory_checkpoints(id, scope_id, work_id, version, harness, '
                'session_id, content_sha256, payload_enc, summary, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)',
                (checkpoint_id, scope_id, work_id, int(version), safe_harness, safe_session,
                 content_sha, payload_enc, safe_summary, time.time()))
        return {'checkpoint_id': checkpoint_id, 'content_sha256': content_sha, 'sealed': payload_enc is not None}

    def ingest_checkpoint(self, checkpoint_text, *, harness, scope_id=None,
                          project_id=None, work_id=None, session_id=None,
                          vault_root=None, seal_fn=None):
        """Parse and ingest a compaction checkpoint atomically as non-authoritative memory."""
        import handoff_checkpoint
        redacted = secret_patterns.redact(checkpoint_text or '')
        if not redacted.strip():
            raise ValueError('Empty checkpoint')
        parsed = handoff_checkpoint.parse(redacted)
        content_sha = hashlib.sha256(redacted.encode('utf-8')).hexdigest()
        facts = [secret_patterns.redact(str(f)) for f in (parsed.get('assistant_facts') or ()) if str(f).strip()]
        open_items = [secret_patterns.redact(str(o)) for o in (parsed.get('open_items') or ()) if str(o).strip()]
        safe_harness = _redact_text(str(harness), limit=80)
        safe_session = _redact_text(session_id, limit=128) if session_id is not None else None
        summary_lines = [f'Checkpoint {safe_harness} ({content_sha[:12]})']
        if facts:
            summary_lines.append(f'{len(facts)} faits observés')
        if open_items:
            summary_lines.append(f'{len(open_items)} points ouverts')
        summary = ' · '.join(summary_lines)
        payload_enc = None
        if seal_fn is not None:
            try:
                payload_enc = seal_fn(redacted.encode('utf-8'))
            except Exception:
                payload_enc = None
        elif vault_root is not None:
            try:
                payload_enc = _default_seal(vault_root, redacted.encode('utf-8'))
            except Exception:
                payload_enc = None
        with self._tx():
            sid = scope_id or self._ensure_scope_tx(
                'work' if work_id else ('project' if project_id else 'harness'),
                subject_id=safe_harness if not (project_id or work_id) else None,
                project_id=project_id,
                work_id=work_id,
                label=f'{safe_harness}:{project_id or work_id or "global"}')
            existing = self.db.execute(
                'SELECT id, version FROM memory_checkpoints WHERE scope_id=? AND harness=? AND content_sha256=?',
                (sid, safe_harness, content_sha)).fetchone()
            if existing is not None:
                return {'checkpoint_id': existing['id'], 'version': existing['version'],
                        'scope_id': sid, 'deduplicated': True, 'items_created': 0}
            cp_id = str(uuid.uuid4())
            latest = self.db.execute(
                'SELECT COALESCE(MAX(version), 0) FROM memory_checkpoints WHERE scope_id=? AND harness=?',
                (sid, safe_harness)).fetchone()[0]
            version = latest + 1
            self.db.execute(
                'INSERT INTO memory_checkpoints(id, scope_id, work_id, version, harness, session_id, '
                'content_sha256, payload_enc, summary, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)',
                (cp_id, sid, work_id, version, safe_harness, safe_session, content_sha, payload_enc, summary, time.time()))
            source = {'kind': 'compaction_checkpoint', 'harness': safe_harness, 'checkpoint_id': cp_id,
                      'content_sha256': content_sha, 'session_id': safe_session}
            recorded_by = {'harness_id': safe_harness, 'trust': 'compaction_observed'}
            cp_body = '\n'.join(facts + [f'[open] {o}' for o in open_items]) or summary
            cp_item = self._put_item_tx(
                sid, kind='checkpoint_summary', trust_level='compaction_observed',
                title=summary, body=cp_body, summary=summary,
                source=source, recorded_by=recorded_by, deduplicate=True)
            created = 1 if not cp_item.get('deduplicated') else 0
            for fact in facts[:50]:
                item = self._put_item_tx(
                    sid, kind='fact', trust_level='compaction_observed',
                    title=fact[:120], body=fact, summary=fact[:240],
                    source=source, recorded_by=recorded_by, deduplicate=True)
                if not item.get('deduplicated'):
                    created += 1
                self._add_edge_tx(item['id'], cp_item['id'], 'derived_from', source={'checkpoint_id': cp_id})
            for open_text in open_items[:20]:
                item = self._put_item_tx(
                    sid, kind='session_note', trust_level='compaction_observed',
                    title=f'Point ouvert : {open_text[:100]}', body=open_text, summary=open_text[:240],
                    source=source, recorded_by=recorded_by, deduplicate=True)
                if not item.get('deduplicated'):
                    created += 1
                self._add_edge_tx(item['id'], cp_item['id'], 'derived_from', source={'checkpoint_id': cp_id})
        return {'checkpoint_id': cp_id, 'checkpoint_item_id': cp_item['id'], 'version': version,
                'scope_id': sid, 'deduplicated': False, 'items_created': created,
                'sealed': payload_enc is not None}

    def stats(self):
        tables = ('scopes', 'memory_items', 'memory_checkpoints', 'memory_edges', 'memory_chunks', 'memory_operations')
        counts = {t: self.db.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in tables}
        by_trust = {row['trust_level']: row['n'] for row in self.db.execute(
            'SELECT trust_level, COUNT(*) AS n FROM memory_items WHERE deleted_at IS NULL GROUP BY trust_level')}
        mode = self.db.execute('PRAGMA journal_mode').fetchone()[0]
        size = self.db_path.stat().st_size if self.db_path.exists() else 0
        return {'counts': counts, 'by_trust': by_trust, 'journal_mode': mode,
                'db_bytes': size, 'sqlite_vec': has_sqlite_vec(self.db)}
