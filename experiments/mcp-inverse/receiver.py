"""Récepteur OpenTelemetry local du prototype #685 (OTLP http/json, 127.0.0.1 seulement).

Seul module qui connaît les noms de champs de Claude Code. Il garde les fins d'appel
d'outil et une liste blanche de champs ; tout le reste est jeté sans être écrit.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time

MAX_BODY = 16 * 1024 * 1024


def attributes(item):
    return {entry.get('key'): next(iter((entry.get('value') or {}).values()), None)
            for entry in item.get('attributes') or ()}


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def events(body):
    for resource in body.get('resourceLogs') or ():
        work_id = attributes(resource.get('resource') or {}).get('reprise.work_id')
        for scope in resource.get('scopeLogs') or ():
            for record in scope.get('logRecords') or ():
                row = attributes(record)
                if str(row.get('event.name', '')).rsplit('.', 1)[-1] != 'tool_result':
                    continue
                yield {'kind': 'event', 'work_id': work_id, 'tool_use_id': row.get('tool_use_id'),
                       'session_id': row.get('session.id'), 'tool': row.get('tool_name'),
                       'state': 'finished' if str(row.get('success')).lower() == 'true' else 'failed',
                       'at': (number(record.get('timeUnixNano')) or time.time() * 1e9) / 1e9,
                       'duration_ms': number(row.get('duration_ms')),
                       'bytes_in': number(row.get('tool_input_size_bytes')),
                       'bytes_out': number(row.get('tool_result_size_bytes'))}


def start(journal):
    """Démarre le récepteur sur un port libre ; rend le serveur."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            size = int(self.headers.get('Content-Length') or 0)
            code = 200
            if size > MAX_BODY:
                code = 413
            else:
                try:
                    for row in events(json.loads(self.rfile.read(size) or b'{}')):
                        journal.add(**row)
                except (ValueError, AttributeError, TypeError):
                    code = 400
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', '2')
            self.end_headers()
            self.wfile.write(b'{}')

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
