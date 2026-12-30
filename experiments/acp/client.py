"""Client ACP v1 minimal du prototype #688 : Reprise ouvre une session, la suit et l'arrête.

Le même code pilote tous les agents ; seule la commande de lancement change (agents.py).
Le journal ne reçoit que l'identifiant, le type et l'état de chaque action (G2) : titres,
commandes, chemins et résultats restent en mémoire. Rien n'est jamais renvoyé après une
coupure : une action sans fin prouvée reste `indeterminate`.
"""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'mcp-inverse'))
from journal import IDENT, Journal  # noqa: E402

STATES = {'completed': 'finished', 'failed': 'failed'}
FREE_KINDS = ('account',)  # abonnement connecté ; tout autre type peut être facturé à l'usage (G1)


class AgentGone(Exception):
    """L'agent s'est arrêté avant de répondre : issue incertaine, aucun rejeu."""


class AgentTimeout(Exception):
    """L'agent tourne encore mais n'a pas répondu à temps : à ne pas confondre avec un arrêt."""


class AgentError(Exception):
    """L'agent a répondu par une erreur ; seul son code est gardé."""


def safe_id(value):
    value = str(value)
    return value if IDENT.fullmatch(value) else hashlib.sha256(value.encode()).hexdigest()[:32]


AGENT_DEFAULT_AUTH = {'agy': os.environ.get('REPRISE_ACP_AGY_AUTH', 'gemini-api-key')}
AGENT_ALLOWED_AUTH = {
    'agy': frozenset(('gemini-api-key', 'oauth-personal')),
}
# Liste autorisée explicite par agent (#809/#13, G1) : jamais d'acceptation aveugle d'une voie annoncée.


class Agent:
    turn_timeout = 300  # secondes par tour

    def __init__(self, name, command, env, cwd, journal, work_id, decide):
        """decide(action) -> bool : autorise ou refuse une action soumise par l'agent."""
        self.name, self.decide, self.work_id = name, decide, work_id
        self.journal = Journal(journal)
        self.actions, self.refused = {}, set()  # contenu en mémoire seulement
        self.permissions, self.text, self.auth = 0, '', None
        self.session, self.stopping = None, False
        self.count, self.replies, self.gone = 0, {}, False
        self.wake, self.out_lock = threading.Condition(), threading.Lock()
        self.process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, start_new_session=True)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        threading.Thread(target=self._watch, daemon=True).start()

    # Transport

    def _write(self, message):
        payload = (json.dumps(dict(message, jsonrpc='2.0')) + '\n').encode()
        with self.out_lock:
            stdin = self.process.stdin
            if stdin is None or stdin.closed:
                return  # agent déjà parti ou close() passé : rien à écrire, _watch fait foi
            try:
                stdin.write(payload)
                stdin.flush()
            except (BrokenPipeError, ValueError):
                pass  # stdin fermé entre le contrôle et l'écriture ; la fin est traitée dans _watch

    def request(self, method, params, timeout=60):
        with self.wake:
            self.count += 1
            ident = self.count
        self._write({'id': ident, 'method': method, 'params': params})
        with self.wake:
            self.wake.wait_for(lambda: ident in self.replies or self.gone, timeout)
            reply, gone = self.replies.pop(ident, None), self.gone
        if reply is None:
            raise AgentGone(method) if gone else AgentTimeout(f'{method} : sans réponse après {timeout} s')
        if 'error' in reply:
            raise AgentError(f'{method} : code {reply["error"].get("code")}')
        return reply.get('result') or {}

    def _read(self):
        for raw in self.process.stdout:
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            if 'method' not in message:
                with self.wake:
                    self.replies[message.get('id')] = message
                    self.wake.notify_all()
            elif 'id' in message:
                self._answer(message)
            else:
                self._notice(message['method'], message.get('params') or {})

    def _watch(self):
        """La fin du processus fait foi : une commande orpheline peut garder sa sortie ouverte."""
        self.process.wait()
        self.reader.join(1)  # derniers messages déjà écrits
        with self.wake:
            self.gone = True
            self.wake.notify_all()

    # Messages de l'agent

    def _notice(self, method, params):
        if method == '_auth/status_update':  # extension commune aux deux adaptateurs
            self.auth = (params.get('authStatus') or {}).get('kind')
        elif method == 'session/update':
            update = params.get('update') or {}
            kind = update.get('sessionUpdate')
            if kind in ('tool_call', 'tool_call_update'):
                self._action(update)
            elif kind == 'agent_message_chunk':
                self.text += (update.get('content') or {}).get('text') or ''
        with self.wake:
            self.wake.notify_all()

    def _action(self, update):
        ident = str(update.get('toolCallId'))
        action = self.actions.get(ident)
        if action is None:
            action = self.actions[ident] = {'state': 'indeterminate', 'start': time.monotonic()}
            action.update({key: update[key] for key in ('kind', 'title', 'rawInput') if update.get(key)})
            self.journal.add(kind='open', call_id=safe_id(ident), tool_use_id=safe_id(ident), work_id=self.work_id,
                             server=self.name, session_id=self.session, tool=action.get('kind', 'other'), at=time.time())
        action.update({key: update[key] for key in ('kind', 'title', 'rawInput', 'status') if update.get(key)})
        if update.get('status') in STATES:
            state = STATES[update['status']]
            if state == 'failed':  # ACP n'a qu'un état d'échec : Reprise sait si elle a refusé ou arrêté
                state = 'refused' if ident in self.refused else 'cancelled' if self.stopping else state
            self._close(ident, state, 'agent_status')

    def _close(self, ident, state, reason):
        action = self.actions[ident]
        if action['state'] != 'indeterminate':
            return
        action['state'] = state
        self.journal.add(kind='close', call_id=safe_id(ident), work_id=self.work_id, state=state, reason=reason,
                         tool=action.get('kind', 'other'), duration_ms=(time.monotonic() - action['start']) * 1000)

    def _answer(self, message):
        if message['method'] != 'session/request_permission':
            # Aucun accès fichier ni terminal n'est annoncé : l'agent n'a pas à les demander.
            return self._write({'id': message['id'], 'error': {'code': -32601, 'message': 'Method not found'}})
        params = message.get('params') or {}
        call = params.get('toolCall') or {}
        if call.get('toolCallId'):
            self._action({key: value for key, value in call.items() if key != 'status'})
        self.permissions += 1
        ident = str(call.get('toolCallId'))
        allowed = not self.stopping and self.decide(dict(self.actions.get(ident) or {}, **call))
        wanted = 'allow_once' if allowed else 'reject_once'  # jamais « toujours » : l'accord ne dure pas
        option = next((row['optionId'] for row in params.get('options') or () if row.get('kind') == wanted), None)
        if not allowed:
            self.refused.add(ident)
        outcome = ({'outcome': 'selected', 'optionId': option} if option and not self.stopping
                   else {'outcome': 'cancelled'})
        self._write({'id': message['id'], 'result': {'outcome': outcome}})

    # Commandes de Reprise

    def initialize(self):
        found = self.request('initialize', {'protocolVersion': 1, 'clientCapabilities': {},
                                            'clientInfo': {'name': 'reprise-essai', 'version': '1'}})
        # Agent natif (agy) : authCapabilities déclare la voie ; sans elle, session/new
        # répond « Authentication required » (essai du 26/12). Liste autorisée explicite (#809/#13, G1).
        methods = ((found.get('agentCapabilities') or {}).get('auth') or {}).get('authenticationMethods') or []
        ids = [row.get('id') for row in methods if row.get('id')]
        allowed = AGENT_ALLOWED_AUTH.get(self.name)
        if len(ids) == 1:
            method_id = ids[0]
            if not allowed or method_id not in allowed:
                raise PermissionError(f'{self.name} : méthode d\'authentification « {method_id} » non autorisée (G1).')
        else:
            env_auth = os.environ.get('REPRISE_ACP_AGY_AUTH') if self.name == 'agy' else None
            method_id = env_auth if env_auth is not None else AGENT_DEFAULT_AUTH.get(self.name)
            if not method_id:
                return found
            if not allowed or method_id not in allowed:
                raise PermissionError(f'{self.name} : méthode d\'authentification « {method_id} » non autorisée (G1).')
            if ids and method_id not in ids:
                raise PermissionError(f'{self.name} : méthode d\'authentification « {method_id} » non annoncée (G1).')
        self.request('authenticate', {'methodId': method_id})
        self.auth = method_id
        return found

    def open(self, cwd, servers, mode, resume=None):
        """Ouvre ou reprend une session dans un mode qui soumet les actions ; servers = {nom: commande}."""
        params = {'cwd': str(cwd), 'mcpServers': [
            {'name': name, 'command': command[0], 'args': command[1:], 'env': []}
            for name, command in servers.items()]}
        if resume:
            params['sessionId'] = resume
        found = self.request('session/resume' if resume else 'session/new', params)
        self.session = resume or found['sessionId']
        # Le mode demandé n'est imposé que s'il figure parmi ceux de la session ; sinon
        # le mode courant de l'agent reste (le défaut de chaque agent est déjà « ask »).
        offered = {row.get('id') for row in (found.get('modes') or {}).get('availableModes') or ()}
        if mode not in offered:
            return
        self.request('session/set_mode', {'sessionId': self.session, 'modeId': mode})

    def check_free(self, allowed=FREE_KINDS, timeout=15):
        """G1 : refuse avant toute demande une connexion qui n'est pas un abonnement."""
        with self.wake:
            self.wake.wait_for(lambda: self.auth not in (None, 'none') or self.gone, timeout)
        if self.auth not in allowed:
            raise PermissionError(f'{self.name} : connexion « {self.auth or "inconnue"} », abonnement attendu (G1).')

    def prompt(self, text, timeout=None):
        """Un tour ; rend la raison d'arrêt."""
        self.stopping, self.text = False, ''
        return self.request('session/prompt', {'sessionId': self.session, 'prompt': [{'type': 'text', 'text': text}]},
                            timeout or self.turn_timeout).get('stopReason')

    def cancel(self):
        self.stopping = True
        self._write({'method': 'session/cancel', 'params': {'sessionId': self.session}})

    def settle_cancelled(self):
        """Après stopReason=cancelled, l'agent a confirmé l'arrêt des actions encore ouvertes."""
        for ident in list(self.actions):
            self._close(ident, 'cancelled', 'turn_cancelled')

    def wait_action(self, test, timeout=60):
        with self.wake:
            return self.wake.wait_for(lambda: any(test(row) for row in list(self.actions.values())) or self.gone,
                                      timeout) and not self.gone

    def children(self):
        """Processus lancés par l'agent : {pid: commande}."""
        return {pid: command for pid, command in descendants(self.process.pid).items() if pid != self.process.pid}

    def close(self):
        """Fin normale ; ce qui reste de l'arbre lancé par Reprise est arrêté."""
        started = self.children()
        try:
            self.process.stdin.close()
            self.process.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            self.process.kill()
            self.process.wait()
        stop(started)
        self.reader.join(2)
        if not self.reader.is_alive():
            self.process.stdout.close()


def processes():
    # Environnement restreint (sandbox sans ps) : arbre inconnu, relevé vide —
    # les fonctions appelantes traitent ce cas comme « rien à arrêter ».
    try:
        rows = subprocess.run(['ps', '-axo', 'pid=,ppid=,stat=,command='], capture_output=True, text=True).stdout
    except OSError:
        return {}
    found = {}
    for row in rows.splitlines():
        pid, parent, state, command = (row.split(None, 3) + [''])[:4]
        if not state.startswith('Z'):
            found[int(pid)] = (int(parent), command)
    return found


def descendants(root):
    table, found, queue = processes(), {}, [root]
    while queue:
        pid = queue.pop()
        if pid in table and pid not in found:
            found[pid] = table[pid][1]
            queue += [child for child, (parent, _) in table.items() if parent == pid]
    return found


def alive(started):
    """Parmi des processus relevés plus tôt, ceux qui tournent encore avec la même commande."""
    table = processes()
    return {pid: command for pid, command in started.items() if pid in table and table[pid][1] == command}


def stop(started):
    for pid in alive(started):
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
