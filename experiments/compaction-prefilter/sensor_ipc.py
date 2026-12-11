"""Adaptateur IPC hors sandbox pour capteurs sémantiques (#408).

Protocole JSON-newline sur socket Unix privé (`~/.reprise/run/semantic-sensor.sock`
ou chemin borné < 104 octets). Pur stdlib + `secret_patterns` / `runtime_paths` :
- `SensorClient` masque systématiquement les secrets (`secret_patterns.redact`) avant
  envoi, borne les lots (`MAX_BATCH = 64`, `MAX_TEXT_CHARS = 4096`), applique un
  timeout court et garantit un repli fail-open (`sensor_status = 'fallback_core'`).
- `SensorServer` expose un backend d'embeddings (par exemple le binaire Swift
  compilé de `reprise/swift/Embedding.swift`) sans état de politique ni écriture
  dans les bases de Reprise.
"""
import json
import math
import os
from pathlib import Path
import socket
import socketserver
import stat
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
REPRISE_DIR = ROOT / 'reprise'
if str(REPRISE_DIR) not in sys.path:
    sys.path.insert(0, str(REPRISE_DIR))

import runtime_paths  # noqa: E402
import secret_patterns  # noqa: E402

SENSOR_SOCKET_NAME = 'semantic-sensor.sock'
DEFAULT_SENSOR_SOCKET = runtime_paths.RUN_DIR / SENSOR_SOCKET_NAME
MAX_BATCH = 64
MAX_TEXT_CHARS = 4096
MAX_LINE_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT_S = 1.5


def default_socket_path(home=None):
    return runtime_paths.run_dir(home) / SENSOR_SOCKET_NAME


def cosine(vec_a, vec_b):
    """Cosinus entre deux vecteurs (0.0 si dimension invalide ou norme nulle)."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    na = math.sqrt(sum(a * a for a in vec_a))
    nb = math.sqrt(sum(b * b for b in vec_b))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return max(-1.0, min(1.0, dot / (na * nb)))


def _mean_pool_chunks(entry):
    chunks = entry.get('chunks') if isinstance(entry, dict) else None
    if not isinstance(chunks, list) or not chunks:
        return None
    dim = len(chunks[0]) if isinstance(chunks[0], list) else 0
    if dim <= 0:
        return None
    acc = [0.0] * dim
    count = 0
    for ch in chunks:
        if not isinstance(ch, list) or len(ch) != dim:
            continue
        for i, val in enumerate(ch):
            acc[i] += float(val)
        count += 1
    if count == 0:
        return None
    mean = [v / count for v in acc]
    norm = math.sqrt(sum(v * v for v in mean))
    if norm > 0.0:
        mean = [v / norm for v in mean]
    return mean


class EmbeddingBinaryBackend:
    """Adaptateur appelant le binaire `Embedding` compilé depuis `reprise/swift/Embedding.swift`."""

    def __init__(self, binary_path, timeout_s=10.0):
        self.binary_path = str(binary_path)
        self.timeout_s = float(timeout_s)

    def embed(self, texts):
        proc = subprocess.run(
            [self.binary_path],
            input=json.dumps(list(texts), ensure_ascii=False),
            capture_output=True,
            text=True,
            timeout=self.timeout_s,
        )
        if proc.returncode != 0:
            raise RuntimeError(f'embedding_rc_{proc.returncode}')
        data = json.loads(proc.stdout or '[]')
        if not isinstance(data, list) or len(data) != len(texts):
            raise ValueError('embedding_shape_mismatch')
        vectors = []
        meta = {}
        for row in data:
            vec = _mean_pool_chunks(row)
            if vec is None:
                raise RuntimeError('embedding_unavailable')
            if not meta and isinstance(row, dict):
                meta = {
                    'model': row.get('model'),
                    'revision': row.get('revision'),
                    'dimension': row.get('dimension'),
                    'max_tokens': row.get('max_tokens'),
                }
            vectors.append(vec)
        return vectors, meta


class _UnixSensorHandler(socketserver.StreamRequestHandler):
    def handle(self):
        raw = self.rfile.readline(MAX_LINE_BYTES + 1)
        if not raw or len(raw) > MAX_LINE_BYTES:
            self._reply({'ok': False, 'reason': 'payload_too_large_or_empty'})
            return
        try:
            req = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._reply({'ok': False, 'reason': 'invalid_json'})
            return
        if not isinstance(req, dict):
            self._reply({'ok': False, 'reason': 'invalid_request'})
            return
        op = req.get('op')
        if op == 'ping':
            self._reply({'ok': True, 'op': 'ping'})
            return
        if op != 'embed':
            self._reply({'ok': False, 'reason': 'unsupported_op'})
            return
        texts = req.get('texts')
        if not isinstance(texts, list) or len(texts) > MAX_BATCH:
            self._reply({'ok': False, 'reason': 'invalid_batch'})
            return
        sanitized = []
        for item in texts:
            if not isinstance(item, str):
                self._reply({'ok': False, 'reason': 'non_string_item'})
                return
            sanitized.append(secret_patterns.redact(item)[:MAX_TEXT_CHARS])
        try:
            res = self.server.backend.embed(sanitized)
            if isinstance(res, tuple) and len(res) == 2:
                vectors, meta = res
            else:
                vectors, meta = res, {}
            self._reply({'ok': True, 'embeddings': vectors, 'meta': meta})
        except Exception as exc:
            self._reply({'ok': False, 'reason': str(exc)[:120] or 'backend_error'})

    def _reply(self, payload):
        line = (json.dumps(payload, ensure_ascii=False) + '\n').encode('utf-8')
        try:
            self.wfile.write(line)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            # Le client a déjà expiré son timeout ou fermé sa socket : ignorer proprement.
            pass


class _ThreadedUnixStreamServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


class SensorServer:
    """Serveur IPC éphémère ou démon hors sandbox sur socket Unix `0600`."""

    def __init__(self, socket_path, backend):
        self.socket_path = runtime_paths.check_socket_path(Path(socket_path).expanduser())
        self.backend = backend
        self._server = None
        self._thread = None

    def start(self):
        runtime_paths.ensure_run_dir(self.socket_path.parent)
        try:
            info = os.lstat(self.socket_path)
        except FileNotFoundError:
            info = None
        if info is not None:
            if stat.S_ISLNK(info.st_mode):
                raise runtime_paths.RunDirError(f'{self.socket_path} est un lien symbolique ; refusé.')
            if stat.S_ISDIR(info.st_mode):
                raise runtime_paths.RunDirError(f'{self.socket_path} est un dossier ; refusé.')
            os.unlink(self.socket_path)

        prev_umask = os.umask(0o077)
        try:
            self._server = _ThreadedUnixStreamServer(str(self.socket_path), _UnixSensorHandler)
            self._server.backend = self.backend
            os.chmod(self.socket_path, 0o600)
        finally:
            os.umask(prev_umask)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        try:
            info = os.lstat(self.socket_path)
            if not stat.S_ISLNK(info.st_mode) and not stat.S_ISDIR(info.st_mode):
                os.unlink(self.socket_path)
        except FileNotFoundError:
            pass

    def __enter__(self):
        return self.start()

    def __exit__(self, *_exc):
        self.stop()


class SensorClient:
    """Client IPC strictement borné et fail-open pour le cœur sandboxé."""

    def __init__(self, socket_path=None, timeout_s=DEFAULT_TIMEOUT_S, max_batch=MAX_BATCH):
        self.socket_path = Path(socket_path or DEFAULT_SENSOR_SOCKET).expanduser()
        self.timeout_s = float(timeout_s)
        self.max_batch = min(int(max_batch), MAX_BATCH)

    def _request(self, payload):
        t0 = time.perf_counter()
        deadline = time.monotonic() + max(self.timeout_s, 0.0)
        try:
            runtime_paths.check_socket_path(self.socket_path)
            info = os.lstat(self.socket_path)
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISSOCK(info.st_mode):
                return None, 'invalid_socket_type', (time.perf_counter() - t0) * 1000.0
            if info.st_uid != os.getuid():
                return None, 'socket_wrong_owner', (time.perf_counter() - t0) * 1000.0
        except OSError as exc:
            return None, f'socket_unavailable:{type(exc).__name__}', (time.perf_counter() - t0) * 1000.0
        except runtime_paths.RunDirError:
            return None, 'socket_path_too_long', (time.perf_counter() - t0) * 1000.0

        sock = None
        buf = bytearray()
        try:
            if self.timeout_s <= 0:
                return None, 'invalid_timeout', (time.perf_counter() - t0) * 1000.0
            wire = (json.dumps(payload, ensure_ascii=False) + '\n').encode('utf-8', errors='replace')
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(self.timeout_s)
            sock.connect(str(self.socket_path))
            sock.sendall(wire)
            while b'\n' not in buf:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None, 'timeout', (time.perf_counter() - t0) * 1000.0
                sock.settimeout(remaining)
                chunk = sock.recv(65536)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > MAX_LINE_BYTES:
                    return None, 'response_too_large', (time.perf_counter() - t0) * 1000.0
        except TimeoutError:
            return None, 'timeout', (time.perf_counter() - t0) * 1000.0
        except OSError as exc:
            return None, f'ipc_error:{type(exc).__name__}', (time.perf_counter() - t0) * 1000.0
        except (ValueError, TypeError) as exc:
            return None, f'encode_error:{type(exc).__name__}', (time.perf_counter() - t0) * 1000.0
        finally:
            if sock is not None:
                sock.close()

        dt_ms = (time.perf_counter() - t0) * 1000.0
        if not buf:
            return None, 'empty_response', dt_ms
        try:
            line = bytes(buf).splitlines()[0].decode('utf-8')
            resp = json.loads(line)
        except (UnicodeDecodeError, json.JSONDecodeError, IndexError):
            return None, 'invalid_json', dt_ms
        if not isinstance(resp, dict):
            return None, 'invalid_response_shape', dt_ms
        return resp, None, dt_ms

    def ping(self):
        resp, err, dt_ms = self._request({'op': 'ping'})
        if err is not None or not resp.get('ok'):
            return {'ok': False, 'sensor_status': 'fallback_core', 'reason': err or resp.get('reason', 'ping_failed'), 'latency_ms': round(dt_ms, 3)}
        return {'ok': True, 'sensor_status': 'ok', 'latency_ms': round(dt_ms, 3)}

    def embed(self, texts):
        """Retourne les vecteurs d'embeddings ou un repli fail-open sans lever d'exception."""
        if not isinstance(texts, (list, tuple)):
            return {'ok': False, 'sensor_status': 'fallback_core', 'reason': 'invalid_texts_type', 'embeddings': None, 'latency_ms': 0.0}
        if not texts:
            return {'ok': True, 'sensor_status': 'ok', 'embeddings': [], 'meta': {}, 'latency_ms': 0.0}
        if len(texts) > self.max_batch:
            return {'ok': False, 'sensor_status': 'fallback_core', 'reason': 'batch_limit_exceeded', 'embeddings': None, 'latency_ms': 0.0}

        # Toujours masquer les secrets AVANT tout transit IPC hors sandbox.
        redacted = [secret_patterns.redact(str(t))[:MAX_TEXT_CHARS] for t in texts]
        resp, err, dt_ms = self._request({'op': 'embed', 'texts': redacted})
        if err is not None:
            return {'ok': False, 'sensor_status': 'fallback_core', 'reason': err, 'embeddings': None, 'latency_ms': round(dt_ms, 3)}
        if not resp.get('ok'):
            return {'ok': False, 'sensor_status': 'fallback_core', 'reason': resp.get('reason', 'backend_refused'), 'embeddings': None, 'latency_ms': round(dt_ms, 3)}
        vectors = resp.get('embeddings')
        if not isinstance(vectors, list) or len(vectors) != len(redacted):
            return {'ok': False, 'sensor_status': 'fallback_core', 'reason': 'embedding_count_mismatch', 'embeddings': None, 'latency_ms': round(dt_ms, 3)}
        for vec in vectors:
            if not isinstance(vec, list) or not vec or not all(
                isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
                for x in vec
            ):
                return {'ok': False, 'sensor_status': 'fallback_core', 'reason': 'invalid_embedding_vector', 'embeddings': None, 'latency_ms': round(dt_ms, 3)}
        return {
            'ok': True,
            'sensor_status': 'ok',
            'embeddings': vectors,
            'meta': resp.get('meta') or {},
            'latency_ms': round(dt_ms, 3),
        }
