"""Durable, bounded, G2-redacted incremental stream storage for delegations (#781).

Allows live display of assistant deltas and safe activity labels while a turn
runs — both inside MCP stdio (optional `notifications/message` push) and across
detached subprocesses (`dsh_jobs`) via cursor reads / bounded long-polling in
`reprise_stream`. Storage failures degrade silently so they never interrupt an
active turn or lose its terminal receipt.
"""
import json
import re
import sqlite3
import threading
import time

import secret_patterns
import sqlite_wal_kit

KINDS = ('delta', 'activity', 'status', 'final', 'error')
MAX_CHUNK_CHARS = 4000
MAX_STREAM_CHUNKS = 500
MAX_STREAM_BYTES = 512 * 1024
MAX_READ_LIMIT = 100
DEFAULT_READ_LIMIT = 50
MAX_WAIT_SECONDS = 30.0
SECRET_WINDOW_CHARS = 256
MAX_SECRET_HOLD_CHARS = MAX_CHUNK_CHARS * 4
TRUNCATED_MARKER = 'stream_truncated'
_TRAILING_WS_RE = re.compile(r'\s+$')
_TRAILING_SECRET_PREFIX_RE = re.compile(
    r'(?i)(?:bearer|authorization\s*:|api[_-]?key\s*[:=]|token\s*[:=]|secret\s*[:=]|password\s*[:=])\s+$'
)
_PEM_END_RE = re.compile(r'-----END [^\r\n-]{1,64}-----')
_PEM_BLOCK_RE = re.compile(
    r'-----BEGIN [^\r\n-]{1,64}-----.*?(?:-----END [^\r\n-]{1,64}-----|$)',
    re.DOTALL,
)


def install(db):
    db.execute('''CREATE TABLE IF NOT EXISTS delegation_stream_chunks(
        scope TEXT NOT NULL,
        request_key TEXT NOT NULL,
        seq INTEGER NOT NULL,
        kind TEXT NOT NULL,
        text TEXT NOT NULL,
        created_at REAL NOT NULL,
        PRIMARY KEY(scope, request_key, seq))''')


def redact_chunk(text):
    if not isinstance(text, str):
        text = str(text)
    text = _PEM_BLOCK_RE.sub(secret_patterns.REDACTED, text)
    return secret_patterns.redact(text)


def _split_text(text, max_chars=MAX_CHUNK_CHARS):
    if not text:
        return []
    return [text[off:off + max_chars] for off in range(0, len(text), max_chars)]


class StreamWriter:
    """Thread-safe append-only writer bounded by chunk count and UTF-8 bytes."""

    def __init__(self, db, scope, request_key, *, on_emit=None,
                 max_chunks=MAX_STREAM_CHUNKS, max_bytes=MAX_STREAM_BYTES, now_fn=None):
        self.db = db
        self.scope = str(scope)
        self.request_key = str(request_key)
        self._on_emit = on_emit
        self.max_chunks = max_chunks
        self.max_bytes = max_bytes
        self._now = now_fn or time.time
        self._lock = threading.Lock()
        self._seq = 0
        self._bytes = 0
        self._delta_buf = ''
        self._truncated = False
        self.degraded = False
        self._init_counters()

    def _init_counters(self):
        try:
            row = self.db.execute(
                'SELECT COALESCE(MAX(seq), 0), COALESCE(SUM(LENGTH(CAST(text AS BLOB))), 0) '
                'FROM delegation_stream_chunks WHERE scope=? AND request_key=?',
                (self.scope, self.request_key)).fetchone()
            if row:
                self._seq = int(row[0] or 0)
                self._bytes = int(row[1] or 0)
                if self._seq >= self.max_chunks or self._bytes >= self.max_bytes:
                    self._truncated = True
        except sqlite3.Error:
            self.degraded = True

    def _emit_events(self, emitted):
        for event in emitted:
            if self._on_emit is not None:
                try:
                    self._on_emit(event)
                except Exception:
                    pass

    def _truncate_secret_locked(self, emitted):
        stamp = float(self._now())
        if not self._truncated:
            self._truncated = True
            self._record_locked('delta', secret_patterns.REDACTED, stamp, emitted)
            self._record_locked('status', TRUNCATED_MARKER, stamp, emitted)
        self._delta_buf = ''

    def _flush_text_locked(self, kind, text, emitted, *, allow_truncated=False):
        safe = redact_chunk(text)
        for piece in _split_text(safe, MAX_CHUNK_CHARS):
            stamp = float(self._now())
            piece_bytes = len(piece.encode('utf-8'))
            if self._truncated and not allow_truncated and kind not in ('final', 'error'):
                return
            if (not allow_truncated and kind not in ('final', 'error')
                    and (self._seq >= self.max_chunks - 1 or self._bytes + piece_bytes > self.max_bytes)):
                if not self._truncated:
                    self._truncated = True
                    self._record_locked('status', TRUNCATED_MARKER, stamp, emitted)
                return
            self._record_locked(kind, piece, stamp, emitted)

    def _flush_delta_locked(self, emitted, *, final=False):
        if not self._delta_buf:
            return
        if final:
            combined = self._delta_buf
            self._delta_buf = ''
            self._flush_text_locked('delta', combined, emitted)
            return
        # Hold back incomplete tokens, secret-bearing headers, and unclosed PEM
        # blocks (G2) so a secret split across deltas or longer than 256 chars is
        # never flushed piecemeal; cap hold size by redacting and truncating.
        while self._delta_buf:
            combined = self._delta_buf
            begin_idx = combined.find('-----BEGIN')
            if begin_idx != -1:
                prefix = combined[:begin_idx]
                if prefix and _TRAILING_WS_RE.search(prefix) and not _TRAILING_SECRET_PREFIX_RE.search(prefix):
                    self._delta_buf = combined[begin_idx:]
                    self._flush_text_locked('delta', prefix, emitted)
                    continue
                end_match = _PEM_END_RE.search(combined, begin_idx)
                if end_match is not None:
                    end_pos = end_match.end()
                    self._delta_buf = combined[end_pos:]
                    self._flush_text_locked('delta', combined[:end_pos], emitted)
                    continue
                if len(combined) - begin_idx > MAX_SECRET_HOLD_CHARS:
                    self._truncate_secret_locked(emitted)
                return
            if _TRAILING_WS_RE.search(combined) and not _TRAILING_SECRET_PREFIX_RE.search(combined):
                self._delta_buf = ''
                self._flush_text_locked('delta', combined, emitted)
                return
            match = re.search(r'\s', combined[::-1])
            if match is not None:
                cut = len(combined) - match.start()
                head, tail = combined[:cut], combined[cut:]
                if head and not _TRAILING_SECRET_PREFIX_RE.search(head):
                    self._delta_buf = tail
                    self._flush_text_locked('delta', head, emitted)
                    return
                if len(combined) > MAX_SECRET_HOLD_CHARS:
                    self._truncate_secret_locked(emitted)
                return
            if len(combined) > MAX_SECRET_HOLD_CHARS:
                self._truncate_secret_locked(emitted)
            return

    def append(self, kind, text):
        if kind not in KINDS:
            raise ValueError('Unknown stream kind: %r' % (kind,))
        if not isinstance(text, str) or not text:
            return []
        emitted = []
        with self._lock:
            if kind == 'delta':
                self._delta_buf += text
                self._flush_delta_locked(emitted, final=False)
            else:
                self._flush_delta_locked(emitted, final=True)
                self._flush_text_locked(kind, text, emitted)
        self._emit_events(emitted)
        return emitted

    def _record_locked(self, kind, text, stamp, emitted):
        next_seq = self._seq + 1
        event = {
            'request_key': self.request_key,
            'seq': next_seq,
            'kind': kind,
            'text': text,
            'created_at': stamp,
        }
        if not self.degraded:
            try:
                with self.db:
                    self.db.execute(
                        'INSERT OR IGNORE INTO delegation_stream_chunks(scope, request_key, seq, kind, text, created_at) '
                        'VALUES (?,?,?,?,?,?)',
                        (self.scope, self.request_key, next_seq, kind, text, stamp))
            except sqlite3.Error:
                self.degraded = True
        self._seq = next_seq
        self._bytes += len(text.encode('utf-8'))
        emitted.append(event)

    def finish(self, status='finished', summary=None):
        emitted = []
        with self._lock:
            self._flush_delta_locked(emitted, final=True)
        self._emit_events(emitted)
        if isinstance(summary, str) and summary.strip():
            self.append('final', summary)
        else:
            terminal = str(status or 'finished')
            emitted_status = []
            with self._lock:
                self._flush_text_locked('status', terminal, emitted_status, allow_truncated=True)
            self._emit_events(emitted_status)


def _turn_done(db, scope, request_key):
    try:
        row = db.execute(
            'SELECT state FROM delegation_requests WHERE scope=? AND request_key=?',
            (scope, request_key)).fetchone()
    except sqlite3.Error:
        return None, False
    if row is None:
        return None, False
    return row[0], row[0] == 'recorded'


def read(db, scope, request_key, *, after_seq=0, limit=DEFAULT_READ_LIMIT):
    if type(after_seq) is not int or after_seq < 0:
        raise ValueError('after_seq must be a non-negative integer')
    if type(limit) is not int or not (1 <= limit <= MAX_READ_LIMIT):
        raise ValueError('limit must be an integer in [1, %d]' % MAX_READ_LIMIT)
    scope = str(scope)
    key = str(request_key)
    state, done = _turn_done(db, scope, key)
    try:
        rows = db.execute(
            'SELECT seq, kind, text, created_at FROM delegation_stream_chunks '
            'WHERE scope=? AND request_key=? AND seq>? ORDER BY seq LIMIT ?',
            (scope, key, after_seq, limit + 1)).fetchall()
        trunc_row = db.execute(
            "SELECT 1 FROM delegation_stream_chunks WHERE scope=? AND request_key=? AND kind='status' AND text=? LIMIT 1",
            (scope, key, TRUNCATED_MARKER)).fetchone()
    except sqlite3.OperationalError:
        rows, trunc_row = [], None
    if state is None and not rows:
        return {
            'status': 'not_found', 'request_key': key, 'chunks': [],
            'next_seq': after_seq, 'has_more': False, 'truncated': False, 'done': False,
        }
    has_more = len(rows) > limit
    page = rows[:limit]
    chunks = [{'seq': r[0], 'kind': r[1], 'text': r[2], 'created_at': r[3]} for r in page]
    next_seq = chunks[-1]['seq'] if chunks else after_seq
    return {
        'status': 'ok',
        'request_key': key,
        'state': state,
        'chunks': chunks,
        'next_seq': next_seq,
        'has_more': has_more,
        'truncated': bool(trunc_row is not None),
        'done': bool(done or any(c['kind'] == 'final' for c in chunks)),
    }


def wait_chunks(db_path, scope, request_key, *, after_seq=0, limit=DEFAULT_READ_LIMIT,
                wait_seconds=0.0, cancel=None):
    """Read-only WAL-safe cursor read with optional bounded long-polling."""
    if isinstance(wait_seconds, bool) or not isinstance(wait_seconds, (int, float)) or not (0.0 <= wait_seconds <= MAX_WAIT_SECONDS):
        raise ValueError('wait_seconds must be a finite number in [0, %d]' % int(MAX_WAIT_SECONDS))
    started = time.monotonic()
    deadline = started + float(wait_seconds)
    delay = 0.1
    while True:
        db = None
        try:
            db = sqlite_wal_kit.open_read_only(db_path, timeout=0, autocommit=True)
            data = read(db, scope, request_key, after_seq=after_seq, limit=limit)
        except sqlite3.Error:
            return {
                'status': 'storage_unavailable', 'request_key': str(request_key),
                'chunks': [], 'next_seq': after_seq, 'has_more': False, 'truncated': False, 'done': False,
            }
        finally:
            if db is not None:
                db.close()
        if data['status'] == 'not_found' or data['chunks'] or data['done'] or wait_seconds <= 0:
            return data
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return data
        step = min(delay, remaining)
        if cancel is not None:
            if cancel.wait(step):
                return data
        else:
            time.sleep(step)
        delay = min(delay * 2, 0.5)


def parse_jsonl_stream_event(line, backend):
    """Extract safe (kind, text) events from one stream-json line of a CLI backend."""
    try:
        event = json.loads(line)
    except (ValueError, TypeError):
        return []
    if not isinstance(event, dict):
        return []
    events = []
    kind = event.get('type')
    if backend == 'dsh':
        import dsh_expert
        label = dsh_expert.activity(event)
        if label:
            events.append(('activity', label))
        if kind in ('assistant', 'text', 'content_block_delta', 'message_delta'):
            delta = event.get('delta')
            text = (delta.get('text') if isinstance(delta, dict) else None) or event.get('text') or event.get('content')
            if isinstance(text, str) and text:
                events.append(('delta', text))
    elif backend == 'autoclaw':
        if kind in ('assistant', 'text', 'delta', 'content_block_delta'):
            delta = event.get('delta')
            text = (delta.get('text') if isinstance(delta, dict) else None) or event.get('text') or event.get('content')
            if isinstance(text, str) and text:
                events.append(('delta', text))
        elif kind == 'tool_call' and isinstance(event.get('name') or event.get('tool'), str):
            events.append(('activity', 'outil : ' + str(event.get('name') or event.get('tool'))[:40]))
    elif backend == 'antigravity-cli':
        if kind in ('text', 'delta', 'assistant', 'content_block_delta', 'message_delta'):
            delta = event.get('delta')
            text = (delta.get('text') if isinstance(delta, dict) else None) or event.get('text') or event.get('content')
            if isinstance(text, str) and text:
                events.append(('delta', text))
        elif kind == 'tool_call' and isinstance(event.get('name') or event.get('tool'), str):
            events.append(('activity', 'outil : ' + str(event.get('name') or event.get('tool'))[:40]))
    return events
