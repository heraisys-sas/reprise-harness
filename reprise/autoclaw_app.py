"""File de demandes lue par l'app AutoClaw (#779) : backend `autoclaw-app`.

L'app n'a pas d'accès entrant documenté, mais elle accepte des outils MCP et des tâches planifiées.
C'est donc elle qui vient : une tâche planifiée prend une demande ici, puis rend sa réponse. Le modèle
et le crédit sont ceux de l'app ; Reprise n'appelle ni son service ni ses ports internes.

    reprise autoclaw-app setup     ce qu'il faut ajouter dans l'app
    reprise autoclaw-app status    demandes en attente et dernier passage
    reprise autoclaw-app mcp       serveur MCP (stdio) lancé par l'app

Une demande prise n'est jamais redonnée : son sort est incertain (docs/contracts/DELEGATION-PERSISTENCE.md).
"""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import sqlite3
import sys

from app_paths import VERSION
import filesystem_guards
import mcp_transport
from metaai_taskstore import TaskStore

BACKEND = 'autoclaw-app'
FOLDER = Path.home() / 'Library/Application Support/Reprise/autoclaw-app'
ANSWER_MAX = 2_000_000
SERVER_NAME = 'reprise'
PROMPT = ("Appelle l'outil reprise_next_request. S'il répond status=empty, arrête-toi tout de suite, sans autre action. "
          'Sinon, réponds à la demande reçue, puis envoie ta réponse complète avec reprise_submit_answer et le même '
          'request_id. Recommence tant que remaining est supérieur à 0.')
SETUP = "Ajouter Reprise dans l'app AutoClaw : reprise autoclaw-app setup"
TOOLS = [
    {'name': 'reprise_next_request',
     'description': 'Prend la plus ancienne demande en attente dans Reprise. status=empty : rien à faire, arrêter là.',
     'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}},
    {'name': 'reprise_submit_answer',
     'description': 'Rend la réponse complète à une demande prise avec reprise_next_request.',
     'inputSchema': {'type': 'object', 'required': ['request_id', 'answer'], 'additionalProperties': False,
                     'properties': {'request_id': {'type': 'string', 'maxLength': 128},
                                    'answer': {'type': 'string', 'minLength': 1, 'maxLength': ANSWER_MAX}}}},
]


def store():
    return TaskStore(FOLDER / 'tasks.sqlite')


def last_visit():
    """Dernier passage de l'app (ISO, UTC), ou None : le branchement n'a encore jamais servi."""
    try:
        stamp = (FOLDER / 'last-visit').stat().st_mtime
    except OSError:
        return None
    return dt.datetime.fromtimestamp(stamp, dt.timezone.utc).isoformat(timespec='seconds')


def enqueue(question, request_key):
    """Met une demande en attente ; la réponse arrive au prochain passage de l'app."""
    tasks = store()
    try:
        return tasks.enqueue('question', {'question': question, 'request_key': request_key})
    finally:
        tasks.close()


# --- Outils servis à l'app ---------------------------------------------------------

def next_request(tasks):
    filesystem_guards.atomic_write_0600(FOLDER / 'last-visit', b'')
    task = tasks.claim_next()
    if task is None:
        return {'status': 'empty', 'remaining': 0}
    return {'status': 'request', 'request_id': task['id'], 'question': json.loads(task['payload'])['question'],
            'remaining': len(tasks.list_tasks('pending'))}


def submit_answer(tasks, request_id, answer):
    if not isinstance(answer, str) or not answer.strip() or len(answer) > ANSWER_MAX:
        raise ValueError('answer : texte non vide, %d caractères au plus.' % ANSWER_MAX)
    task, result = tasks.get(request_id), {'reponse': answer}
    if task is None or task['status'] == 'pending':
        raise ValueError('request_id inconnu : reprendre celui rendu par reprise_next_request.')
    if task['status'] == 'answered' and json.loads(task['result']) != result:
        raise ValueError('Cette demande a déjà une autre réponse ; elle est conservée.')
    tasks.record_result(request_id, result, answer, BACKEND)
    return {'status': 'recorded', 'request_id': request_id, 'remaining': len(tasks.list_tasks('pending'))}


class Handler(mcp_transport.StdioHandler):
    ERRORS = (*mcp_transport.StdioHandler.ERRORS, sqlite3.Error)

    def __init__(self, tasks):
        self.tasks = tasks

    def answer(self, method, params):
        if method == 'initialize':
            return {'protocolVersion': mcp_transport.PROTOCOL_VERSION, 'capabilities': {'tools': {}},
                    'serverInfo': {'name': SERVER_NAME, 'version': VERSION}}
        if method == 'ping':
            return {}
        if method == 'tools/list':
            return {'tools': TOOLS}
        if method != 'tools/call':
            raise ValueError('Méthode MCP inconnue')
        args = params.get('arguments') or {}
        try:
            if params.get('name') == 'reprise_next_request' and not args:
                payload = next_request(self.tasks)
            elif params.get('name') == 'reprise_submit_answer' and set(args) == {'request_id', 'answer'}:
                payload = submit_answer(self.tasks, **args)
            else:
                raise ValueError('Outil ou arguments inconnus.')
        except ValueError as error:  # le modèle de l'app doit pouvoir lire la cause et corriger
            return {'content': [{'type': 'text', 'text': str(error)}], 'isError': True}
        return {'content': [{'type': 'text', 'text': json.dumps(payload, ensure_ascii=False)}], 'isError': False}

    def request(self, message, connection):
        params = message.get('params') or {}
        if not isinstance(params, dict):
            raise ValueError('params : objet attendu')
        connection.send({'jsonrpc': '2.0', 'id': message['id'], 'result': self.answer(message.get('method'), params)})

    def on_error(self, message, ident, exc, connection):
        connection.send({'jsonrpc': '2.0', 'id': ident, 'error': {'code': -32600, 'message': str(exc)[:300]}})


def serve():
    tasks = store()
    try:
        connection = mcp_transport.Connection(lambda text: print(text, end='', flush=True))
        mcp_transport.run_stdio_loop(sys.stdin.buffer, connection, Handler(tasks), mcp_transport.CLAUDE_MAX_LINE_BYTES)
    finally:
        tasks.close()
    return 0


# --- Opérateur ----------------------------------------------------------------------

def server_entry():
    """Entrée MCP ; lancée depuis Reprise.app, son chemin reste le même après une mise à jour."""
    return {'command': sys.executable, 'args': ['-E', '-s', '-B', str(Path(__file__).resolve()), 'mcp']}


def setup():
    entry = server_entry()
    return '\n'.join([
        "Dans l'app AutoClaw :", '',
        '1. Settings → Tools & connections → Extension tools (MCP) → Add tool',
        '   Type           : Local program',
        '   Name           : ' + SERVER_NAME,
        '   Launch command : ' + entry['command'],
        '   Arguments      : ' + ' '.join(entry['args']),
        '   État attendu   : Connected · %d tools' % len(TOOLS), '',
        '2. Une tâche planifiée avec ce texte, puis « Test run » pour un premier essai :', '', '   ' + PROMPT, '',
        "Si l'app demande un accord pour un outil Reprise, choisir « Always allow in this task » ; « Full access » est inutile.",
        "Chaque passage utilise le crédit de l'app, même sans demande en attente. Relever le coût de l'essai "
        "(« N credits used ») avant de choisir une fréquence."])


def status():
    if not (FOLDER / 'tasks.sqlite').exists():
        return {'status': 'absent', 'last_visit': None, 'help': SETUP}
    tasks = store()
    try:
        counts = {name: len(tasks.list_tasks(name)) for name in ('pending', 'dispatched', 'answered')}
    finally:
        tasks.close()
    visit = last_visit()
    return {'status': 'ready' if visit else 'absent', 'last_visit': visit, 'waiting': counts['pending'],
            'taken_without_answer': counts['dispatched'], 'answered': counts['answered'],
            **({} if visit else {'help': SETUP})}


def main(argv=None):
    parser = argparse.ArgumentParser(prog='reprise autoclaw-app', description="Demandes confiées à l'app AutoClaw (#779).")
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('setup', help="Affiche l'outil et la tâche planifiée à ajouter dans l'app (ne modifie rien)")
    sub.add_parser('status', help='Demandes en attente et dernier passage')
    sub.add_parser('mcp', help="Serveur MCP lancé par l'app")
    args = parser.parse_args(argv)
    os.umask(0o077)
    if args.command == 'mcp':
        return serve()
    print(setup() if args.command == 'setup' else json.dumps(status(), ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
