#!/usr/bin/env python3
"""Relais MCP stdio du prototype #685 : serveur pour l'agent, client du serveur tiers.

    relay.py --journal F --work-id W --server NOM --tool git_status -- commande du serveur

Les messages passent tels quels, octet pour octet. Deux exceptions : la liste des
outils est réduite à l'outil relayé, et un autre outil reçoit une erreur. L'ouverture
d'un appel est écrite avant l'envoi. Rien n'est jamais rejoué. Un journal en panne
n'arrête pas les appels : le relais avertit sur stderr, sans contenu.
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time
import uuid

from journal import Journal

KEEP_ENV = ('PATH', 'HOME', 'USER', 'LOGNAME', 'TMPDIR', 'LANG', 'LC_ALL')
# Claude Code, puis Codex ; clés non documentées : leur absence est prévue (journal.match)
TOOL_USE_KEYS = ('claudecode/toolUseId', 'callId')


class Relay:
    def __init__(self, options):
        self.options = options
        self.pending, self.lists = {}, set()
        self.lock, self.out_lock = threading.Lock(), threading.Lock()
        try:
            self.journal = Journal(options.journal)
        except OSError:
            self.journal = None
            self.warn('journal_unavailable')
        self.child = subprocess.Popen(
            options.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={key: os.environ[key] for key in KEEP_ENV if key in os.environ})

    def warn(self, code):
        print(f'reprise-relay: {code}', file=sys.stderr, flush=True)

    def note(self, **row):
        if self.journal is None:
            return
        try:
            self.journal.add(work_id=self.options.work_id, server=self.options.server, **row)
        except OSError:
            self.warn('journal_write_failed')

    def to_agent(self, raw):
        with self.out_lock:
            try:
                sys.stdout.buffer.write(raw)
                sys.stdout.buffer.flush()
            except OSError:
                self.warn('agent_gone')

    def error(self, ident, text):
        self.to_agent((json.dumps({'jsonrpc': '2.0', 'id': ident, 'error': {'code': -32000, 'message': text}},
                                  ensure_ascii=False) + '\n').encode())

    def close(self, key, state, reason, size=0):
        """Clôt un appel ; une réponse tardive remplace un état indeterminate."""
        with self.lock:
            call = self.pending.get(key)
            if call is None:
                return None
            if state != 'indeterminate':
                del self.pending[key]
            elif reason == 'timeout':
                call['answered'] = True
        self.note(kind='close', call_id=call['call_id'], state=state, reason=reason,
                  duration_ms=(time.monotonic() - call['start']) * 1000, bytes_out=size)
        return call

    def expire(self, key):
        call = self.close(key, 'indeterminate', 'timeout')
        if call:
            self.error(json.loads(key), 'Délai dépassé : issue incertaine, appel non rejoué par Reprise.')

    def from_agent(self, raw):
        try:
            message = json.loads(raw)
        except ValueError:
            message = {}
        method = message.get('method') if isinstance(message, dict) else None
        key = json.dumps(message['id']) if method and 'id' in message else None
        if method == 'tools/list' and key:
            with self.lock:
                self.lists.add(key)
        elif method == 'tools/call' and key:
            params = message.get('params') or {}
            meta = params.get('_meta') or {}
            if params.get('name') != self.options.tool:
                return self.error(message['id'], 'Outil non relayé par ce prototype.')
            call = {'call_id': uuid.uuid4().hex, 'start': time.monotonic(), 'answered': False}
            self.note(kind='open', call_id=call['call_id'], tool=self.options.tool, at=time.time(),
                      tool_use_id=next((meta[name] for name in TOOL_USE_KEYS if meta.get(name)), None),
                      bytes_in=len(json.dumps(params.get('arguments') or {}).encode()))
            with self.lock:
                self.pending[key] = call
            call['timer'] = threading.Timer(self.options.timeout, self.expire, (key,))
            call['timer'].daemon = True
            call['timer'].start()
        try:
            self.child.stdin.write(raw)
            self.child.stdin.flush()
        except OSError:
            pass  # la fin du serveur est traitée une seule fois, dans from_server

    def from_server(self):
        for raw in self.child.stdout:
            try:
                message = json.loads(raw)
            except ValueError:
                self.warn('invalid_server_line')
                continue
            if isinstance(message, dict) and 'id' in message and 'method' not in message:
                key = json.dumps(message['id'])
                with self.lock:
                    listed = key in self.lists
                    self.lists.discard(key)
                if listed and isinstance(message.get('result'), dict):
                    tools = message['result'].get('tools') or []
                    message['result']['tools'] = [row for row in tools if row.get('name') == self.options.tool]
                    raw = (json.dumps(message, ensure_ascii=False) + '\n').encode()
                failed = 'error' in message or (message.get('result') or {}).get('isError') is True
                call = self.close(key, 'failed' if failed else 'finished',
                                  'server_error' if failed else 'result', len(raw))
                if call:
                    call['timer'].cancel()
                    if call['answered']:
                        continue  # l'agent a déjà reçu « issue incertaine »
            self.to_agent(raw)
        with self.lock:
            waiting = list(self.pending)
        for key in waiting:
            call = self.close(key, 'indeterminate', 'server_gone')
            if call and not call['answered']:
                call['timer'].cancel()
                self.error(json.loads(key), 'Serveur MCP arrêté : issue incertaine, appel non rejoué par Reprise.')

    def run(self):
        reader = threading.Thread(target=self.from_server, daemon=True)
        reader.start()
        for raw in sys.stdin.buffer:
            self.from_agent(raw)
        self.child.stdin.close()
        try:
            self.child.wait(5)
        except subprocess.TimeoutExpired:
            self.child.kill()
        reader.join(5)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ('--journal', '--work-id', '--server', '--tool'):
        parser.add_argument(name, required=True)
    parser.add_argument('--timeout', type=float, default=60)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    options = parser.parse_args()
    options.command = options.command[1:] if options.command[:1] == ['--'] else options.command
    Relay(options).run()


if __name__ == '__main__':
    main()
