#!/usr/bin/env python3
"""Essai du MCP inversé (#685) : mesure les critères C1 à C8a de docs/specs/MCP-INVERSE.md.

    python3 experiments/mcp-inverse/essai.py              ouvre votre session Claude Code
    python3 experiments/mcp-inverse/essai.py --simulate   faux modèle local, sans compte ni quota

Sans option, une session Claude Code s'ouvre avec la demande déjà saisie ; la quitter
(/exit) affiche le rapport et l'enregistre, sans contenu, dans rapport-session.txt à côté
de ce script. Le reste se passe dans un dossier temporaire. Au premier
lancement, mcp-server-git est installé dans experiments/mcp-inverse/.venv.
"""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid

import journal
from probe import KEEP_ENV, SECRET, stream
import receiver

HERE = Path(__file__).resolve().parent
SERVER, TOOL, PACKAGE = 'git', 'git_status', 'mcp-server-git==2026.12.18'
MCP_TOOL = f'mcp__{SERVER}__{TOOL}'
SEQUENTIAL, PARALLEL = 14, 6


def git_server():
    """Commande de mcp-server-git ; l'installe une fois dans un environnement dédié."""
    program = HERE / '.venv' / 'bin' / 'mcp-server-git'
    if not program.is_file():
        # macOS fournit Python 3.9 : prendre un interpréteur plus récent s'il existe, dont celui de Reprise.
        names = [sys.executable, *(f'python3.{minor}' for minor in range(14, 9, -1)),
                 '/Applications/Reprise.app/Contents/Resources/runtime/bin/python3']
        python = next((path for path in map(shutil.which, names) if path and subprocess.run(
            [path, '-c', 'import sys, venv; sys.exit(sys.version_info < (3, 10))'],
            capture_output=True).returncode == 0), None)
        if not python:
            sys.exit('mcp-server-git demande Python 3.10 ou plus récent ; aucun trouvé.')
        print('Installation de mcp-server-git dans experiments/mcp-inverse/.venv…', file=sys.stderr)
        subprocess.run([python, '-m', 'venv', str(HERE / '.venv')], check=True)
        subprocess.run([str(HERE / '.venv' / 'bin' / 'pip'), 'install', '-q', '--disable-pip-version-check',
                        PACKAGE], check=True)
    return [str(program)]


def relay_command(path, work_id, server, timeout=60):
    return [sys.executable, str(HERE / 'relay.py'), '--journal', str(path), '--work-id', work_id,
            '--server', SERVER, '--tool', TOOL, '--timeout', str(timeout), '--', *server]


class Client:
    """Client MCP minimal, pour comparer appel direct et appel relayé."""

    def __init__(self, command):
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True)
        self.count = 0
        self.request('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                    'clientInfo': {'name': 'essai', 'version': '1'}})
        self.write({'jsonrpc': '2.0', 'method': 'notifications/initialized'})

    def write(self, message):
        self.process.stdin.write(json.dumps(message) + '\n')
        self.process.stdin.flush()

    def send(self, method, params):
        self.count += 1
        self.write({'jsonrpc': '2.0', 'id': self.count, 'method': method, 'params': params})

    def request(self, method, params):
        self.send(method, params)
        return json.loads(self.process.stdout.readline())

    def status(self, path):
        start = time.perf_counter()
        reply = self.request('tools/call', {'name': TOOL, 'arguments': {'repo_path': str(path)}})
        return reply, (time.perf_counter() - start) * 1000

    def close(self):
        self.process.stdin.close()
        self.process.wait(10)
        return self.process.stderr.read()


def direct_measures(folder, repo, server):
    """C1, C2, C4, et C7 sur l'erreur, sans agent."""
    path, work_id = folder / 'direct.jsonl', 'essai-direct'
    plain, relayed = Client(server), Client(relay_command(path, work_id, server))
    tools = [row['name'] for row in relayed.request('tools/list', {})['result']['tools']]
    plain.status(repo), relayed.status(repo)  # mise en route, hors mesure de durée
    pairs = []
    for turn in range(20):  # ordre alterné : le cache du système ne favorise aucune voie
        first, second = (plain, relayed) if turn % 2 else (relayed, plain)
        pair = {id(client): client.status(repo) for client in (first, second)}
        pairs.append((pair[id(plain)], pair[id(relayed)]))
    broken = [client.status(repo / 'absent')[0] for client in (plain, relayed)]
    same = sum(a[0]['result'] == b[0]['result'] for a, b in pairs)
    plain.close()
    noise = relayed.close()
    calls = journal.calls(journal.read(path))
    return {'outils': tools, 'identiques': same, 'erreur_identique': broken[0]['result'] == broken[1]['result'],
            'journal': sum(call['state'] == 'finished' and call['work_id'] == work_id for call in calls[1:21]),
            'entrees': len(calls), 'erreur_notee': calls[-1]['state'] == 'failed',
            'surcout_ms': statistics.median(b[1] for _, b in pairs) - statistics.median(a[1] for a, _ in pairs),
            'fuite': SECRET in path.read_text() or SECRET in noise}


def killed_relay(folder):
    """C6 : relais tué en plein appel ; le serveur ne doit avoir vu qu'un envoi."""
    path, seen = folder / 'coupe.jsonl', folder / 'recus.txt'
    client = Client(relay_command(path, 'essai-coupe', [sys.executable, str(HERE / 'slow_server.py'), str(seen)]))
    client.send('tools/call', {'name': TOOL, 'arguments': {}})
    deadline = time.time() + 5
    while not seen.exists() and time.time() < deadline:
        time.sleep(.02)
    client.process.kill()
    client.process.wait()
    time.sleep(.5)
    states = [call['state'] for call in journal.calls(journal.read(path))]
    return {'etats': states, 'envois': len(seen.read_text().splitlines())}


def steps(repo):
    """Tours joués par le faux modèle, les mêmes que ceux demandés à la vraie session."""
    status = lambda path: (MCP_TOOL, {'repo_path': str(path)})
    return ([[status(repo)]] * SEQUENTIAL + [[status(repo)] * PARALLEL] + [[status(repo / 'absent')]]
            + [[('Bash', {'command': 'echo essai', 'description': 'Essai'})]]
            + [[('Write', {'file_path': str(repo / 'essai.txt'), 'content': 'essai'})]])


def prompt(repo):
    return (f'Essai de mesure, à suivre exactement. 1) Appelle {MCP_TOOL} avec repo_path="{repo}" {SEQUENTIAL} fois, '
            f'un appel par message. 2) Puis {PARALLEL} fois en parallèle dans un seul message. 3) Puis une fois avec '
            f'repo_path="{repo / "absent"}" : l\'erreur est voulue, ne réessaie pas. 4) Lance « echo essai » avec Bash. '
            f'5) Crée {repo / "essai.txt"} avec le texte « essai ». Termine par « fini ».')


def fake_model_server(plan):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
            if 'count_tokens' in self.path:
                data, kind = '{"input_tokens":1}', 'application/json'
            else:
                turn = sum(1 for message in body.get('messages') or () if message.get('role') == 'assistant')
                main_loop = any(tool.get('name') == MCP_TOOL for tool in body.get('tools') or ())
                if main_loop and turn < len(plan):
                    blocks = [({'type': 'tool_use', 'id': f'toolu_{turn}_{index}', 'name': name, 'input': {}},
                               {'type': 'input_json_delta', 'partial_json': json.dumps(value)})
                              for index, (name, value) in enumerate(plan[turn])]
                    data = stream(blocks, 'tool_use', body.get('model', 'essai'))
                else:
                    data = stream([({'type': 'text', 'text': ''}, {'type': 'text_delta', 'text': 'fini'})],
                                  'end_turn', body.get('model', 'essai'))
                kind = 'text/event-stream'
            data = data.encode()
            self.send_response(200)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def session(folder, repo, server, simulate, details=False, listening=True):
    """Une session Claude Code complète, avec ou sans récepteur."""
    folder.mkdir()
    work_id = 'essai-' + uuid.uuid4().hex[:12]
    collector = receiver.start(journal.Journal(folder / 'evenements.jsonl'))
    endpoint = f'http://127.0.0.1:{collector.server_port}'
    if not listening:
        collector.shutdown()
        collector.server_close()
    env = {key: os.environ[key] for key in KEEP_ENV if key in os.environ}  # G1 : aucune clé API transmise
    env.update({'CLAUDE_CODE_ENABLE_TELEMETRY': '1', 'OTEL_LOGS_EXPORTER': 'otlp',
                'OTEL_EXPORTER_OTLP_PROTOCOL': 'http/json', 'OTEL_EXPORTER_OTLP_ENDPOINT': endpoint,
                'OTEL_LOGS_EXPORT_INTERVAL': '1000', 'OTEL_RESOURCE_ATTRIBUTES': f'reprise.work_id={work_id}',
                'OTEL_LOG_TOOL_DETAILS': '1' if details else '0', 'ENABLE_TOOL_SEARCH': 'false',
                'NO_PROXY': '127.0.0.1'})
    config = {'mcpServers': {SERVER: {'command': sys.executable,
                                      'args': relay_command(folder / 'relais.jsonl', work_id, server)[1:]}}}
    (folder / 'mcp.json').write_text(json.dumps(config))
    command = [shutil.which('claude'), prompt(repo), '--strict-mcp-config', '--mcp-config', str(folder / 'mcp.json'),
               '--allowedTools', MCP_TOOL, 'Bash(echo essai)', 'Write']
    if simulate:
        model = fake_model_server(steps(repo))
        env.update({'HOME': str(folder), 'ANTHROPIC_API_KEY': 'factice',
                    'ANTHROPIC_BASE_URL': f'http://127.0.0.1:{model.server_port}',
                    'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1'})
        command.insert(1, '-p')
        done = subprocess.run(command, cwd=repo, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=120)
        model.shutdown()
    else:
        done = subprocess.run(command, cwd=repo, env=env)
    time.sleep(1.5)
    if listening:
        collector.shutdown()
    return analyse(folder, Path(env['HOME']), done.returncode)


def transcript_tools(home, sessions):
    """Appels d'outils déjà présents dans les journaux natifs de Claude Code (noms et identifiants seulement)."""
    found = {}
    for name in sessions:
        for path in (home / '.claude' / 'projects').glob(f'*/{name}.jsonl'):
            for row in journal.read(path):
                content = (row.get('message') or {}).get('content') if isinstance(row, dict) else None
                for block in content if isinstance(content, list) else ():
                    if isinstance(block, dict) and block.get('type') == 'tool_use':
                        found[block['id']] = block['name']
    return found


def analyse(folder, home, code):
    relayed, events = (journal.read(folder / name) for name in ('relais.jsonl', 'evenements.jsonl'))
    calls = journal.calls(relayed)
    pairs = journal.match(calls, events, SERVER)
    how = [pairs[call['call_id']][0] for call in calls]
    wrong = sum(1 for call in calls for event in [pairs[call['call_id']][1]]
                if event and event['state'] != call['state'])
    overlap = sum(1 for call in calls if any(
        other is not call and other['at'] < call['at'] + call.get('duration_ms', 0) / 1000
        and call['at'] < other['at'] + other.get('duration_ms', 0) / 1000 for other in calls))
    native = transcript_tools(home, {row['session_id'] for row in events if row.get('session_id')})
    seen = {call.get('tool_use_id') for call in calls}
    return {'code_retour': code, 'appels': len(calls), 'etats': sorted({call['state'] for call in calls}),
            'par_identifiant': how.count('identifiant'), 'par_deduction': how.count('deduction'),
            'non_rapproches': how.count('non_rapproche'), 'etat_discordant': wrong, 'simultanes': overlap,
            'evenements': len(events), 'journal_natif': len(native),
            'invisibles_pour_le_relais': sorted(name for ident, name in native.items() if ident not in seen),
            'relayes_absents_du_journal_natif': len(seen - set(native)) if native else None,
            'fuite': any(SECRET in (folder / name).read_text() for name in ('relais.jsonl', 'evenements.jsonl')
                         if (folder / name).exists())}


def report(data):
    direct, cut, main_run = data['direct'], data['coupure'], data['session']
    wanted = SEQUENTIAL + PARALLEL + 1
    leaks = direct['fuite'] or any(run['fuite'] for run in (main_run, data.get('details'), data.get('sans_recepteur')) if run)
    matched = main_run['par_identifiant'] >= wanted - 1 and not main_run['etat_discordant']
    overlapped = main_run['simultanes'] >= PARALLEL  # un vrai modèle espace ses appels plus que leur durée
    checks = [
        ('C1', direct['identiques'] == 20 and direct['erreur_identique'], f'{direct["identiques"]}/20 résultats identiques, erreur identique'),
        ('C2', direct['journal'] == 20 and direct['entrees'] == 22, f'{direct["journal"]}/20 appels, une entrée chacun'),
        ('C3', matched if overlapped or not matched else 'partiel',
         f'{main_run["par_identifiant"]}/{main_run["appels"]} rapprochés par identifiant, {main_run["simultanes"]} simultanés, {main_run["etat_discordant"]} état discordant'),
        ('C4', direct['surcout_ms'] < 100, f'surcoût médian {direct["surcout_ms"]:.1f} ms'),
        ('C5', data.get('sans_recepteur') and data['sans_recepteur']['appels'] == wanted and 'indeterminate' not in data['sans_recepteur']['etats'],
         f'{data["sans_recepteur"]["appels"]}/{wanted} appels aboutis sans récepteur' if data.get('sans_recepteur') else 'non mesuré dans cette session'),
        ('C6', cut['etats'] == ['indeterminate'] and cut['envois'] == 1, f'état {cut["etats"]}, {cut["envois"]} envoi'),
        ('C7', not leaks, 'faux secret ' + ('RETROUVÉ' if leaks else 'absent') + ' : réussite, erreur' + (', détails OpenTelemetry' if data.get('details') else ''))]
    lines = [f'{name}  { {None: "non mesuré", True: "réussi", "partiel": "partiel"}.get(ok, "ÉCHEC")}  {text}' for name, ok, text in checks]
    lines.append(f'C8a {main_run["journal_natif"]} actions au journal natif de Claude Code ; invisibles pour le relais : '
                 + (', '.join(main_run['invisibles_pour_le_relais']) or 'aucune')
                 + f' ; relayées mais absentes du journal natif : {main_run["relayes_absents_du_journal_natif"]}')
    return '\n'.join(lines), all(ok is None or ok for _, ok, _ in checks)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--simulate', action='store_true')
    parser.add_argument('--json', action='store_true', help='rapport détaillé')
    options = parser.parse_args()
    if not shutil.which('claude'):
        sys.exit('Claude Code est introuvable : installer la commande « claude », puis relancer.')
    server = git_server()
    with tempfile.TemporaryDirectory(prefix='mcp-inverse-') as name:
        folder = Path(name).resolve()
        repo = folder / f'depot-{SECRET}'  # le faux secret figure dans l'argument de chaque appel
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        data = {'direct': direct_measures(folder, repo, server), 'coupure': killed_relay(folder),
                'session': session(folder / 'normal', repo, server, options.simulate)}
        if options.simulate:
            data['details'] = session(folder / 'details', repo, server, True, details=True)
            data['sans_recepteur'] = session(folder / 'sans', repo, server, True, listening=False)
    text, passed = report(data)
    details = json.dumps(data, ensure_ascii=False, indent=2)
    saved = HERE / f'rapport-{"simulation" if options.simulate else "session"}.txt'
    saved.write_text(f'{text}\n\n{details}\n', encoding='utf-8')
    print(details if options.json else text)
    print(f'Rapport enregistré : {saved}', file=sys.stderr)
    sys.exit(0 if passed else 1)


if __name__ == '__main__':
    main()
