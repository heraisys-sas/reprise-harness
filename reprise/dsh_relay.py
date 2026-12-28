"""Relais d'une mission DSH en micro-VM (#313) : la seule sortie de la VM.

La VM n'a pas de réseau. Une socket Unix privée la relie à ce serveur, qui tourne sur le
Mac dans le processus de la mission et garde la clé du modèle en mémoire. Il transmet :

- POST /v1/chat/completions vers la seule adresse configurée, pour le seul modèle configuré ;
- la lecture Git (git-upload-pack) des seuls dépôts GitHub publics configurés, sans jeton.

Le reste reçoit 403. Le corps JSON est relu puis réécrit : ce qui est contrôlé est exactement
ce qui part. Un champ inconnu est retiré et noté, pas refusé ; une image distante ou un outil
exécuté par le fournisseur est refusé, car il ferait sortir une requête hors du relais.
Le journal garde destinations, tailles et statuts ; jamais un corps, un en-tête ou la clé.
"""
import http.server
import json
import os
from pathlib import Path
import re
import socketserver
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

MAX_CHAT_BODY = 32 * 1024 * 1024
MAX_GIT_BODY = 4 * 1024 * 1024
MAX_ERROR_BODY = 64 * 1024
MAX_JOURNAL_BYTES = 16 * 1024 * 1024
MAX_PARALLEL = 8
_LOOPBACK_HOSTS = frozenset(('localhost', '127.0.0.1', '::1'))
READ_TIMEOUT = 60
UPSTREAM_TIMEOUT = 300
GITHUB = 'https://github.com'
CHAT_PATH = '/v1/chat/completions'
CHAT_FIELDS = frozenset((
    'model', 'messages', 'stream', 'stream_options', 'tools', 'tool_choice', 'parallel_tool_calls',
    'max_tokens', 'max_completion_tokens', 'reasoning_effort', 'temperature', 'top_p', 'stop', 'seed',
    'response_format', 'frequency_penalty', 'presence_penalty'))
GIT_PATH = re.compile(r'/git/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/(info/refs\?service=git-upload-pack|git-upload-pack)')
GIT_HEADERS = ('content-type', 'accept', 'git-protocol', 'content-encoding')


class Refused(ValueError):
    """Requête hors de la liste permise : 403, motif au journal."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # une redirection contournerait la liste des destinations


def clean_chat(data, model):
    """(corps réécrit, champs retirés) ; Refused si la demande sort du modèle permis."""
    try:
        asked = json.loads(data)
    except (ValueError, RecursionError):
        raise Refused('JSON illisible') from None
    if not isinstance(asked, dict) or asked.get('model') != model:
        raise Refused('modèle hors liste')
    messages, tools = asked.get('messages'), asked.get('tools') or []
    if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        raise Refused('messages illisibles')
    for message in messages:
        content = message.get('content')
        for part in content if isinstance(content, list) else ():
            kind = part.get('type') if isinstance(part, dict) else None
            image = part.get('image_url') if kind == 'image_url' else None
            url = image.get('url') if isinstance(image, dict) else image
            if kind != 'text' and not (isinstance(url, str) and url.startswith('data:')):
                raise Refused('contenu distant ou inconnu')
    if not isinstance(tools, list) or not all(isinstance(t, dict) and t.get('type') == 'function' for t in tools):
        raise Refused('outil exécuté par le fournisseur')
    kept = {key: value for key, value in asked.items() if key in CHAT_FIELDS}
    return json.dumps(kept, ensure_ascii=False).encode('utf-8', 'surrogatepass'), sorted(set(asked) - CHAT_FIELDS)


def read_body(stream, headers, limit):
    """Corps borné ; longueur ambiguë, négative ou illisible refusée."""
    lengths, coding = headers.get_all('content-length') or [], headers.get_all('transfer-encoding') or []
    if coding:
        if lengths or [c.strip().lower() for c in coding] != ['chunked']:
            raise Refused('longueur ambiguë')
        data = bytearray()
        while True:
            line = stream.readline(1024)
            size = line.split(b';')[0].strip()
            if not line.endswith(b'\n') or not re.fullmatch(rb'[0-9A-Fa-f]{1,8}', size):
                raise Refused('morceau illisible')
            count = int(size, 16)
            if len(data) + count > limit:
                raise Refused('corps trop grand')
            if not count:
                return bytes(data)  # la connexion est fermée ensuite : fin de message ignorée
            chunk = stream.read(count)
            if len(chunk) != count or stream.readline(3) not in (b'\r\n', b'\n'):
                raise Refused('morceau illisible')
            data += chunk
    if not lengths:
        return b''
    if len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,12}', lengths[0].strip()):
        raise Refused('longueur ambiguë')
    if int(lengths[0]) > limit:
        raise Refused('corps trop grand')
    data = stream.read(int(lengths[0]))
    if len(data) != int(lengths[0]):
        raise Refused('corps incomplet')
    return data


class Handler(http.server.BaseHTTPRequestHandler):
    timeout = READ_TIMEOUT

    def log_message(self, *args):
        pass

    def deny(self, reason, status=403):
        self.server.note(refus=reason, methode=self.command, chemin=self.path[:200])
        self.send_response(status)
        self.send_header('content-length', '0')
        self.end_headers()

    def forward(self, url, data, headers):
        if not self.server.note(vers=url, methode=self.command, octets=len(data or b'')):
            raise Refused('journal saturé')
        try:
            answer = self.server.opener(urllib.request.Request(url, data=data, headers=headers), timeout=UPSTREAM_TIMEOUT)
        except urllib.error.HTTPError as error:
            answer = error
        except OSError as error:
            return self.deny('destination injoignable (%s)' % type(error).__name__, 502)
        with answer:
            self.server.note(statut=answer.status)
            self.send_response(answer.status)
            self.send_header('content-type', answer.headers.get('content-type') or 'application/octet-stream')
            if (delay := answer.headers.get('retry-after') or '').isdigit():
                self.send_header('retry-after', delay)
            self.end_headers()
            if answer.status >= 400:  # un message d'erreur peut citer la clé envoyée
                self.wfile.write(answer.read(MAX_ERROR_BODY).replace(self.server.key.encode(), b'***'))
                return
            while chunk := answer.read1(65536):
                self.wfile.write(chunk)
                self.wfile.flush()

    def route(self):
        if self.server._journal_capped:
            raise Refused('journal saturé')
        if self.command == 'POST' and self.path == CHAT_PATH:
            data, dropped = clean_chat(read_body(self.rfile, self.headers, MAX_CHAT_BODY), self.server.model)
            if dropped:
                self.server.note(champs_retires=[name[:40] for name in dropped[:20]])
            return self.forward(self.server.chat_url, data, {
                'content-type': 'application/json', 'authorization': 'Bearer ' + self.server.key})
        asked = GIT_PATH.fullmatch(self.path)
        if asked and asked[1] in self.server.repos and self.command == ('GET' if '?' in asked[2] else 'POST'):
            data = read_body(self.rfile, self.headers, MAX_GIT_BODY)
            headers = {name: self.headers[name] for name in GIT_HEADERS if self.headers.get(name)}
            return self.forward('%s/%s.git/%s' % (GITHUB, asked[1], asked[2]),
                                data if self.command == 'POST' else None, headers | {'user-agent': 'git/2'})
        raise Refused('hors liste')

    def handle_one(self):
        self.close_connection = True
        if not self.server.slots.acquire(timeout=READ_TIMEOUT):
            return self.deny('trop de requêtes simultanées', 503)
        try:
            self.route()
        except Refused as error:
            self.deny(str(error))
        except OSError:
            pass  # la VM a coupé, ou un délai est passé
        finally:
            self.server.slots.release()

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = do_CONNECT = handle_one


class Relay(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    """Serveur d'une seule mission ; à utiliser avec `with`."""
    daemon_threads = True
    block_on_close = False

    def __init__(self, socket_path, *, base_url, model, key, repos=(), journal, opener=None):
        parts = urllib.parse.urlsplit(base_url)
        if not parts.hostname or (
            parts.scheme != 'https'
            and not (parts.scheme == 'http' and parts.hostname in _LOOPBACK_HOSTS)
        ):
            raise ValueError('base_url doit utiliser https:// (ou http:// loopback)')
        self.chat_url, self.model, self.key = base_url.rstrip('/') + '/chat/completions', model, key
        self.repos, self.journal = frozenset(repos), Path(journal)
        self.opener = opener or urllib.request.build_opener(NoRedirect).open
        self.slots, self.lock = threading.BoundedSemaphore(MAX_PARALLEL), threading.Lock()
        self.counts = {'transmises': 0, 'refusees': 0}
        self._journal_capped = False
        self.socket_path = Path(socket_path)
        super().__init__(str(socket_path), Handler)

    def server_bind(self):
        super().server_bind()
        os.chmod(self.server_address, 0o600)

    def get_request(self):
        client, _ = self.socket.accept()
        return client, ('vm', 0)

    def handle_error(self, request, client_address):
        self.note(erreur='requête interrompue')

    def note(self, **event):
        line = json.dumps({'t': time.strftime('%Y-%m-%dT%H:%M:%S%z'), **event}, ensure_ascii=False) + '\n'
        with self.lock:
            self.counts['transmises'] += 'vers' in event
            self.counts['refusees'] += 'refus' in event
            if self._journal_capped:
                return False
            fd = os.open(self.journal, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0), 0o600)
            if os.fstat(fd).st_size >= MAX_JOURNAL_BYTES:
                marker = json.dumps({'t': time.strftime('%Y-%m-%dT%H:%M:%S%z'), 'erreur': 'journal_capped'},
                                    ensure_ascii=False) + '\n'
                with os.fdopen(fd, 'a', encoding='utf-8') as log:
                    log.write(marker)
                self._journal_capped = True
                return False
            with os.fdopen(fd, 'a', encoding='utf-8') as log:
                log.write(line)
            return True

    def __enter__(self):
        threading.Thread(target=self.serve_forever, kwargs={'poll_interval': .1}, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.shutdown()
        self.server_close()
        self.socket_path.unlink(missing_ok=True)
