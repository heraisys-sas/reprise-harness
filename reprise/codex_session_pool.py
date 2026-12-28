"""Bounded, project-isolated pool of warm Codex app-server proxy connections (#781).

Reuses only clean, initialized, live RPC connections whose socket, binary and
project root match exactly. Auth and quota are never cached (G1): callers must
still run account/read, account/rateLimits/read and MCP isolation checks before
each turn. Uncertain, awaiting-approval, detached, dirty or expired clients are
always closed instead of returned to the pool.
"""
from collections import deque
from pathlib import Path
import threading
import time

from codex_rpc import Client

DEFAULT_MAX_IDLE_PER_KEY = 4
DEFAULT_MAX_IDLE_SECONDS = 300.0
DEFAULT_MAX_TURNS = 64


def _pool_key(program, values, root):
    raw_sock = values.get('socket') if isinstance(values, dict) else None
    sock = str(Path(raw_sock).expanduser().resolve()) if isinstance(raw_sock, str) and raw_sock.strip() else ''
    resolved_root = str(Path(root).resolve())
    return (str(program), sock, resolved_root)


def _client_healthy(client):
    process = getattr(client, 'process', None)
    if process is not None and process.poll() is not None:
        return False
    buf = getattr(client, 'buffer', None)
    if buf:
        return False
    notes = getattr(client, 'notifications', None)
    if notes:
        return False
    return True


def _safe_close(client):
    try:
        client.close()
    except (OSError, ValueError, RuntimeError):
        pass


class _Entry:
    __slots__ = ('client', 'initialized', 'created_at', 'last_used_at', 'turns_served')

    def __init__(self, client, initialized, created_at, last_used_at, turns_served):
        self.client = client
        self.initialized = initialized
        self.created_at = created_at
        self.last_used_at = last_used_at
        self.turns_served = turns_served


class SessionPool:
    """Thread-safe idle pool keyed by (program, socket, resolved_root)."""

    def __init__(self, *, max_idle_per_key=DEFAULT_MAX_IDLE_PER_KEY,
                 max_idle_seconds=DEFAULT_MAX_IDLE_SECONDS,
                 max_turns=DEFAULT_MAX_TURNS, clock=None):
        if type(max_idle_per_key) is not int or max_idle_per_key < 1:
            raise ValueError('max_idle_per_key must be a positive integer')
        if max_idle_seconds <= 0:
            raise ValueError('max_idle_seconds must be positive')
        if type(max_turns) is not int or max_turns < 1:
            raise ValueError('max_turns must be a positive integer')
        self.max_idle_per_key = max_idle_per_key
        self.max_idle_seconds = float(max_idle_seconds)
        self.max_turns = max_turns
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._idle = {}
        self._active = {}
        self._hits = 0
        self._misses = 0
        self._evicted = 0
        self._discarded = 0
        self._closed = False

    def _evict_expired_locked(self, now):
        to_close = []
        for key in list(self._idle):
            queue = self._idle[key]
            kept = deque()
            while queue:
                entry = queue.popleft()
                if now - entry.last_used_at >= self.max_idle_seconds or not _client_healthy(entry.client):
                    to_close.append(entry.client)
                    self._evicted += 1
                else:
                    kept.append(entry)
            if kept:
                self._idle[key] = kept
            else:
                self._idle.pop(key, None)
        return to_close

    def drain_expired(self):
        with self._lock:
            to_close = self._evict_expired_locked(self._clock())
        for client in to_close:
            _safe_close(client)
        return len(to_close)

    def acquire(self, program, values, root, *, factory=None, start_daemon=True):
        """Return (key, client, reused). Always opens a fresh client on miss."""
        key = _pool_key(program, values, root)
        now = self._clock()
        to_close = []
        reused_entry = None
        with self._lock:
            if self._closed:
                raise RuntimeError('Session pool is closed')
            to_close.extend(self._evict_expired_locked(now))
            queue = self._idle.get(key)
            while queue:
                entry = queue.pop()  # LIFO: keep hottest connection warm
                if entry.turns_served < self.max_turns and _client_healthy(entry.client):
                    reused_entry = entry
                    break
                to_close.append(entry.client)
                self._discarded += 1
            if queue is not None and not queue:
                self._idle.pop(key, None)
            if reused_entry is not None:
                self._hits += 1
                self._active[id(reused_entry.client)] = (key, reused_entry)
            else:
                self._misses += 1
        for client in to_close:
            _safe_close(client)
        if reused_entry is not None:
            return key, reused_entry.client, True
        client_factory = factory or Client
        client = client_factory(program, values, start_daemon=start_daemon)
        entry = _Entry(client, False, now, now, 0)
        with self._lock:
            if self._closed:
                _safe_close(client)
                raise RuntimeError('Session pool is closed')
            self._active[id(client)] = (key, entry)
        return key, client, False

    def mark_initialized(self, client):
        with self._lock:
            record = self._active.get(id(client))
            if record is not None:
                record[1].initialized = True

    def is_initialized(self, client):
        with self._lock:
            record = self._active.get(id(client))
            return bool(record is not None and record[1].initialized)

    def release(self, key, client, *, reusable):
        """Return client to pool if clean and under caps; close it otherwise."""
        now = self._clock()
        to_close = []
        with self._lock:
            record = self._active.pop(id(client), None)
            entry = record[1] if record is not None else _Entry(client, False, now, now, 0)
            entry.turns_served += 1
            entry.last_used_at = now
            keep = (
                not self._closed
                and bool(reusable)
                and entry.initialized
                and entry.turns_served < self.max_turns
                and _client_healthy(client)
            )
            if not keep:
                self._discarded += 1
                to_close.append(client)
            else:
                queue = self._idle.setdefault(key, deque())
                while len(queue) >= self.max_idle_per_key:
                    oldest = queue.popleft()
                    self._evicted += 1
                    to_close.append(oldest.client)
                queue.append(entry)
        for victim in to_close:
            _safe_close(victim)
        return keep

    def close_all(self):
        """Close every idle connection and prevent new acquisitions."""
        to_close = []
        with self._lock:
            self._closed = True
            for queue in self._idle.values():
                while queue:
                    to_close.append(queue.popleft().client)
            self._idle.clear()
        for client in to_close:
            _safe_close(client)
        return len(to_close)

    def stats(self):
        with self._lock:
            idle_count = sum(len(q) for q in self._idle.values())
            active_count = len(self._active)
            return {
                'idle': idle_count,
                'active': active_count,
                'hits': self._hits,
                'misses': self._misses,
                'evicted': self._evicted,
                'discarded': self._discarded,
                'max_idle_per_key': self.max_idle_per_key,
                'max_idle_seconds': self.max_idle_seconds,
                'max_turns': self.max_turns,
            }
