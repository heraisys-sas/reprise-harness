#!/usr/bin/env python3
"""Sonde Q3/Q4 de docs/specs/MCP-INVERSE.md (#685) : quel identifiant partagent
l'appel MCP reçu par un relais et l'événement OpenTelemetry de Claude Code ?

    python3 experiments/mcp-inverse/probe.py              vraie session Claude Code connectée
    python3 experiments/mcp-inverse/probe.py --simulate   faux modèle local, sans compte ni réseau

Ce n'est pas le prototype : aucun relais, aucun serveur tiers. La sonde ouvre sur
127.0.0.1 un serveur MCP HTTP et un récepteur OTLP, lance un serveur MCP stdio,
puis demande à Claude Code cinq appels, dont des appels parallèles et une erreur.
Le rapport ne contient que des identifiants et des comptes.
G1 : aucune clé API n'est transmise à Claude Code. Bibliothèque standard seulement.
"""
import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

SECRET = 'FAUX-SECRET-685'  # valeur factice, cherchée ensuite dans la télémétrie
KEEP_ENV = ('PATH', 'HOME', 'USER', 'LOGNAME', 'TMPDIR', 'LANG', 'LC_ALL', 'SHELL', 'TERM')
TOOL = {'name': 'sonde', 'description': 'Sonde de test sans effet.',
        'inputSchema': {'type': 'object', 'properties': {'label': {'type': 'string'}},
                        'required': ['label']},
        'annotations': {'readOnlyHint': True}}
CALLS = (('http', 'h1'), ('http', 'h2'), ('stdio', 's1'), ('stdio', 's2'), ('http', 'erreur-' + SECRET))
PROMPT = ('Dans un seul message, lance en parallèle exactement ces cinq appels, une fois chacun, '
          'puis réponds « fini » sans réessayer : ' + ' ; '.join(
              f'outil mcp__sonde_{kind}__sonde avec label="{label}"' for kind, label in CALLS))


def answer(message, record):
    """Réponse MCP minimale ; note ce qui pourrait servir d'identifiant."""
    method, params = message.get('method'), message.get('params') or {}
    if method == 'initialize':
        result = {'protocolVersion': params.get('protocolVersion', '2025-06-18'),
                  'capabilities': {'tools': {}}, 'serverInfo': {'name': 'sonde', 'version': '1'}}
    elif method == 'tools/list':
        result = {'tools': [TOOL]}
    elif method == 'tools/call':
        label, start = params.get('arguments', {}).get('label', ''), time.time()
        time.sleep(1)  # rend le parallélisme visible
        record(label=label, meta=params.get('_meta') or {}, start=start, end=time.time())
        failed = label.startswith('erreur')
        result = {'content': [{'type': 'text', 'text': f'Échec : {label}' if failed else 'ok'}],
                  'isError': failed}
    elif method == 'ping':
        result = {}
    else:
        return {'jsonrpc': '2.0', 'id': message['id'],
                'error': {'code': -32601, 'message': 'Method not found'}}
    return {'jsonrpc': '2.0', 'id': message['id'], 'result': result}


def stdio_server(path):
    lock = threading.Lock()

    def handle(message):
        def record(**row):
            with lock, open(path, 'a', encoding='utf-8') as out:
                out.write(json.dumps(dict(row, kind='stdio', traceparent=os.environ.get('TRACEPARENT'))) + '\n')
        reply = json.dumps(answer(message, record))
        with lock:
            print(reply, flush=True)

    threads = []
    for line in sys.stdin:
        message = json.loads(line)
        if 'id' in message and 'method' in message:
            threads.append(threading.Thread(target=handle, args=(message,)))
            threads[-1].start()
    for thread in threads:
        thread.join()


def stream(blocks, stop, model):
    """Réponse SSE du faux modèle ; blocks = paires (bloc, delta)."""
    usage = {'input_tokens': 1, 'output_tokens': 1}
    events = [{'type': 'message_start', 'message': {
        'id': 'msg_' + uuid.uuid4().hex, 'type': 'message', 'role': 'assistant', 'content': [],
        'model': model, 'stop_reason': None, 'stop_sequence': None, 'usage': usage}}]
    for index, (block, delta) in enumerate(blocks):
        events += [{'type': 'content_block_start', 'index': index, 'content_block': block},
                   {'type': 'content_block_delta', 'index': index, 'delta': delta},
                   {'type': 'content_block_stop', 'index': index}]
    events += [{'type': 'message_delta', 'delta': {'stop_reason': stop, 'stop_sequence': None}, 'usage': usage},
               {'type': 'message_stop'}]
    return ''.join(f'event: {event["type"]}\ndata: {json.dumps(event)}\n\n' for event in events)


def fake_model(body):
    """Flux SSE d'un faux modèle : les cinq appels, puis « fini »."""
    tools = {tool.get('name') for tool in body.get('tools') or ()}
    done = 'tool_result' in json.dumps(body.get('messages'))
    if 'mcp__sonde_http__sonde' in tools and not done:
        blocks = [({'type': 'tool_use', 'id': f'toolu_sonde_{index}', 'input': {},
                    'name': f'mcp__sonde_{kind}__sonde'},
                   {'type': 'input_json_delta', 'partial_json': json.dumps({'label': label})})
                  for index, (kind, label) in enumerate(CALLS)]
        stop = 'tool_use'
    else:
        blocks, stop = [({'type': 'text', 'text': ''}, {'type': 'text_delta', 'text': 'fini'})], 'end_turn'
    return stream(blocks, stop, body.get('model', 'sonde'))


def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, text='', kind='application/json'):
            data = text.encode()
            self.send_response(code)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self.reply(405)

        do_DELETE = do_HEAD = do_GET

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            body = json.loads(raw or b'{}')
            if self.path.startswith('/otlp/'):
                state['otlp'].append((self.path.rsplit('/', 1)[1], body))
                return self.reply(200, '{}')
            if self.path.startswith('/modele/v1/messages'):
                if 'count_tokens' in self.path:
                    return self.reply(200, '{"input_tokens":1}')
                return self.reply(200, fake_model(body), 'text/event-stream')
            if self.path == '/mcp':
                if 'id' not in body:
                    return self.reply(202)
                header = self.headers.get('traceparent')
                return self.reply(200, json.dumps(answer(body, lambda **row: state['calls'].append(
                    dict(row, kind='http', traceparent=header)))))
            self.reply(404)
    return Handler


def attributes(item):
    return {entry['key']: next(iter(entry.get('value', {}).values()), None)
            for entry in item.get('attributes') or ()}


def telemetry(batches):
    """Événements et spans utiles, à plat."""
    events, spans = [], {}
    for _, body in batches:
        for resource in body.get('resourceLogs') or ():
            for scope in resource.get('scopeLogs') or ():
                events += [dict(attributes(row), _trace=row.get('traceId'), _span=row.get('spanId'),
                                _resource=attributes(resource.get('resource') or {}))
                           for row in scope.get('logRecords') or ()]
        for resource in body.get('resourceSpans') or ():
            for scope in resource.get('scopeSpans') or ():
                for row in scope.get('spans') or ():
                    spans[row['spanId']] = dict(name=row['name'], parent=row.get('parentSpanId'), **attributes(row))
    return events, spans


def tool_use_of(traceparent, spans):
    """Remonte du span transmis au relais jusqu'au tool_use_id de l'appel."""
    span, path = (traceparent or '--').split('-')[2], []
    while span in spans:
        path.append(spans[span]['name'])
        if spans[span].get('tool_use_id'):
            return spans[span]['tool_use_id'], path
        span = spans[span].get('parent')
    return None, path


def claude(program, home, port, simulate, traces):
    env = {key: os.environ[key] for key in KEEP_ENV if key in os.environ}
    base = f'http://127.0.0.1:{port}'
    env.update({'CLAUDE_CODE_ENABLE_TELEMETRY': '1', 'OTEL_LOGS_EXPORTER': 'otlp',
                'OTEL_EXPORTER_OTLP_PROTOCOL': 'http/json', 'OTEL_EXPORTER_OTLP_ENDPOINT': base + '/otlp',
                'OTEL_LOGS_EXPORT_INTERVAL': '500', 'OTEL_RESOURCE_ATTRIBUTES': 'reprise.work_id=sonde-685',
                'ENABLE_TOOL_SEARCH': 'false', 'NO_PROXY': '127.0.0.1'})
    if traces:
        env.update({'CLAUDE_CODE_ENHANCED_TELEMETRY_BETA': '1', 'OTEL_TRACES_EXPORTER': 'otlp',
                    'OTEL_TRACES_EXPORT_INTERVAL': '500'})
    if simulate:
        env.update({'HOME': str(home), 'ANTHROPIC_BASE_URL': base + '/modele', 'ANTHROPIC_API_KEY': 'factice',
                    'CLAUDE_CODE_PROPAGATE_TRACEPARENT': '1', 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1'})
    servers = {'sonde_http': {'type': 'http', 'url': base + '/mcp'},
               'sonde_stdio': {'command': sys.executable, 'args': [str(Path(__file__).resolve()), '--stdio',
                                                                   str(home / 'stdio.jsonl')]}}
    return subprocess.run(
        [program, '-p', PROMPT, '--strict-mcp-config', '--mcp-config', json.dumps({'mcpServers': servers}),
         '--allowedTools', 'mcp__sonde_http__sonde', 'mcp__sonde_stdio__sonde'],
        cwd=home, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=240)


def run(program, simulate, traces, keep=None):
    state = {'calls': [], 'otlp': []}
    server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(state))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory(prefix='sonde-685-') as folder:
        home = Path(folder)
        done = claude(program, home, server.server_port, simulate, traces)
        time.sleep(1.5)
        server.shutdown()
        path = home / 'stdio.jsonl'
        calls = state['calls'] + [json.loads(line) for line in (path.read_text().splitlines() if path.exists() else ())]
    if keep:
        Path(keep).write_text(json.dumps({'calls': calls, 'otlp': state['otlp']}, indent=1))
    events, spans = telemetry(state['otlp'])
    results = [row for row in events if row.get('event.name', '').endswith('tool_result')]
    rows = []
    for call in sorted(calls, key=lambda row: row['label']):
        via, path = tool_use_of(call['traceparent'], spans)
        meta = next((value for key, value in call['meta'].items() if 'tooluseid' in key.lower().replace('_', '')), None)
        rows.append({'transport': call['kind'], 'label': call['label'].split('-')[0],
                     'traceparent': bool(call['traceparent']), 'meta': sorted(call['meta']),
                     'tool_use_id_meta': meta, 'tool_use_id_trace': via, 'spans': path,
                     'evenement': sum(1 for row in results if row.get('tool_use_id') in {meta, via} - {None})})
    overlap = sum(1 for i, a in enumerate(calls) for b in calls[i + 1:] if a['start'] < b['end'] and b['start'] < a['end'])
    leaks = sorted({f'{row.get("event.name")}.{key}' for row in events for key, value in row.items() if SECRET in str(value)}
                   | {f'span {row["name"]}.{key}' for row in spans.values() for key, value in row.items() if SECRET in str(value)})
    return {'traces': traces, 'code_retour': done.returncode, 'appels': rows, 'paires_simultanees': overlap,
            'evenements_tool_result': len(results), 'champs_tool_result': sorted({key for row in results for key in row}),
            'work_id_porte': bool(results) and all(row['_resource'].get('reprise.work_id') == 'sonde-685' for row in results),
            'faux_secret_dans_la_telemetrie': leaks,
            'erreur': (done.stderr or done.stdout)[-400:] if done.returncode or not calls else None}


def passed(row):
    """Chaque appel attendu est rapproché d'un seul événement, sans fuite."""
    return (not row['erreur'] and len(row['appels']) == len(CALLS) and not row['faux_secret_dans_la_telemetrie']
            and all(call['tool_use_id_meta'] and call['evenement'] == 1 for call in row['appels']))


def summary(row):
    calls = row['appels']
    count = lambda kind, field: f'{sum(1 for c in calls if c["transport"] == kind and c[field])}/{sum(1 for c in calls if c["transport"] == kind)}'
    lines = [f'\nTraces bêta {"activées" if row["traces"] else "coupées"} : ' + ('RÉUSSI' if passed(row) else 'À EXAMINER'),
             f'  Appels reçus                      {len(calls)}/{len(CALLS)}, {row["paires_simultanees"]} paires simultanées',
             f'  tool_use_id transmis dans _meta   HTTP {count("http", "tool_use_id_meta")}, stdio {count("stdio", "tool_use_id_meta")}',
             f'  traceparent transmis              HTTP {count("http", "traceparent")}, stdio {count("stdio", "traceparent")}',
             f'  Appels liés à un seul événement   {sum(1 for c in calls if c["evenement"] == 1)}/{len(calls)}',
             f'  work_id porté par les événements  {"oui" if row["work_id_porte"] else "non"}',
             f'  Faux secret dans la télémétrie    {", ".join(row["faux_secret_dans_la_telemetrie"]) or "non"}']
    return '\n'.join(lines + ([f'  Erreur : {row["erreur"]}'] if row['erreur'] else []))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--simulate', action='store_true')
    parser.add_argument('--json', action='store_true', help='rapport détaillé')
    parser.add_argument('--keep', help=argparse.SUPPRESS)
    parser.add_argument('--stdio', help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.stdio:
        return stdio_server(options.stdio)
    program = shutil.which('claude')
    if not program:
        sys.exit('Claude Code est introuvable : installer la commande « claude », puis relancer.')
    version = subprocess.run([program, '--version'], capture_output=True, text=True).stdout.strip()
    modes = (True, False) if options.simulate else (True,)
    report = [run(program, options.simulate, traces, options.keep) for traces in modes]
    if options.json:
        print(json.dumps({'claude': version, 'simulation': options.simulate, 'essais': report},
                         ensure_ascii=False, indent=2))
    else:
        print(f'Claude Code {version}, ' + ('faux modèle local' if options.simulate else 'vraie session'))
        for row in report:
            print(summary(row))
    sys.exit(0 if all(passed(row) for row in report) else 1)


if __name__ == '__main__':
    main()
