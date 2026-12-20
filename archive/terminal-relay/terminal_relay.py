"""Client du relais Terminal (#334) : PCC et actions shell déclarées via ~/.reprise/run/terminal-relay.sock.

Le relais (relay/terminal-relay.zsh) tourne dans Terminal.app, seul contexte où fm accepte PCC (#324).
Protocole : une ligne JSON par requête et par réponse, objet plat de chaînes (docs/runbooks/TERMINAL-RELAY.md).
Santé par connect() (#323). Rien n'est lancé à la connexion de session sans geste de l'opérateur.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shlex
import socket
import struct
import subprocess
import sys
import time

try:
    import runtime_paths
except ImportError:  # archivé (#600) : runtime_paths reste dans reprise/
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'reprise'))
    import runtime_paths

SOCKET = runtime_paths.RUN_DIR / 'terminal-relay.sock'  # constante retirée de runtime_paths (#600)
COMMAND = Path.home() / 'Library/Application Support/Reprise/terminal-relay.command'
CAPS = {'pcc.respond': 300, 'fm.quota': 30, 'script.run': 120}  # miroir des délais maximaux du relais
FM = '/usr/bin/fm'
MARGIN = 15  # lecture de la requête et mise en forme, au-delà du délai de l'action


class RelayError(RuntimeError):
    """Erreur du relais ; .response garde la réponse brute quand il y en a une."""
    def __init__(self, message, response=None):
        super().__init__(message)
        self.response = response or {}


class Unavailable(RelayError):
    """Relais absent, arrêté ou connexion coupée."""


class Timeout(RelayError):
    """Délai dépassé, côté client ou côté relais (l'action a été tuée)."""


class Refused(RelayError):
    """Requête refusée par les garde-fous du relais (.reason)."""


class ActionFailed(RelayError):
    """L'action a échoué ; .stderr reprend tel quel le message de fm (refus PCC compris)."""
    @property
    def stderr(self):
        return self.response.get('stderr', '')


def relay_script():
    here = Path(__file__).resolve().parent
    return next((p for p in (here / 'relay/terminal-relay.zsh', here / 'terminal-relay.zsh') if p.is_file()), None)


def held(path=SOCKET):
    """Vrai si un relais vivant tient le verrou (F_GETLK : simple lecture, aucune prise de verrou)."""
    try:
        fd = os.open(f'{path}.lock', os.O_RDONLY)
    except OSError:
        return False
    try:
        probe = struct.pack('qqihh', 0, 0, 0, fcntl.F_RDLCK, 0)  # struct flock de Darwin
        return struct.unpack('qqihh', fcntl.fcntl(fd, fcntl.F_GETLK, probe))[3] != fcntl.F_UNLCK
    finally:
        os.close(fd)


def _connect(s, path, deadline):
    """connect() ; zsocket écoute avec une file d'attente d'une place : refusé + verrou tenu = occupé, on réessaie."""
    while True:
        try:
            return s.connect(str(path))
        except ConnectionRefusedError:
            if not held(path) or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def health(path=SOCKET, timeout=1.0):
    """État par connect() (#323) : running, busy (file pleine, verrou tenu), stopped (orphelin) ou absent."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        try:
            s.connect(str(path))
            state = 'running'
        except FileNotFoundError:
            state = 'absent'
        except OSError:
            state = 'busy' if held(path) else 'stopped'
    return {'ok': state in ('running', 'busy'), 'state': state, 'socket': str(path)}


def call(action, *, path=SOCKET, timeout=None, **fields):
    """Une requête, une réponse. Retourne la réponse si status == ok, sinon lève une erreur typée."""
    request = {'action': action} | {k: str(v) for k, v in fields.items() if v is not None}
    if timeout:
        request['timeout'] = str(int(timeout))
    line = json.dumps(request, ensure_ascii=False, separators=(',', ':')).encode('utf-8', 'surrogatepass') + b'\n'
    wait = (int(timeout) if timeout else CAPS.get(action, 30)) + MARGIN
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(wait)
        try:
            _connect(s, path, time.monotonic() + wait)
            try:
                s.sendall(line)
            except (BrokenPipeError, ConnectionResetError) as e:
                # The relay may answer (e.g. too_large) and close before the whole request is
                # written: read that answer instead of hiding it behind "unreachable" (#423).
                interrupted = e
            else:
                interrupted = None
            try:
                data = s.makefile('rb').readline()
            except OSError:
                if interrupted is None:
                    raise
                data = b''
            if interrupted is not None and not data.endswith(b'\n'):
                raise interrupted
        except socket.timeout as e:
            raise Timeout(f'{action} : pas de réponse du relais dans le délai') from e
        except OSError as e:
            raise Unavailable(f'relais injoignable ({path}) : {e.strerror or e}') from e
    if not data.endswith(b'\n'):
        raise Unavailable('relais : connexion fermée sans réponse')
    try:
        response = json.loads(data.decode('utf-8', 'replace'))
    except ValueError as e:
        raise RelayError('relais : réponse illisible') from e
    status = response.get('status')
    if status == 'ok':
        return response
    error = {'refused': Refused, 'timeout': Timeout, 'failed': ActionFailed}.get(status, RelayError)
    detail = response.get('reason') or (response.get('stderr') or '').strip() or (
        'délai dépassé, action tuée' if status == 'timeout' else f"code {response.get('exit')}")
    raise error(f'{action} : {status} ({detail})', response)


def respond(instructions, text, *, schema_path=None, model='system', timeout=180, path=SOCKET):
    """Seule voie fm de Reprise : relais si PCC est demandé et le relais vivant ; sinon fm direct.

    Préférence d'autonomie (#324) : modèle local par défaut, PCC sur demande. Sans relais, PCC direct
    n'aboutit que lancé depuis Terminal.app (stderr laissé au terminal : fm refuse deux tubes).
    """
    if model == 'pcc' and health(path)['ok']:
        schema = Path(schema_path).read_text(encoding='utf-8') if schema_path else None
        return call('pcc.respond', path=path, timeout=timeout, model='pcc', instructions=instructions or None,
                    text=text, schema=schema)['output']
    cmd = [FM, 'respond', f'--model={model}', '--greedy', '--no-stream']
    cmd += [f'--schema={schema_path}'] if schema_path else []
    cmd += [f'--instructions={instructions}'] if instructions else []
    try:
        out = subprocess.run(cmd, input=text, stdout=subprocess.PIPE, stderr=None if model == 'pcc' else subprocess.PIPE,
                             text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise Timeout(f'fm {model} : délai de {timeout} s dépassé') from e
    if out.returncode:
        raise ActionFailed(f'fm {model} : code {out.returncode}', {'exit': out.returncode, 'stderr': out.stderr or ''})
    return out.stdout


def start(path=SOCKET, command=COMMAND, run=subprocess.run):
    """Ouvre le relais dans Terminal.app par un fichier .command (open -a Terminal), sauf s'il répond déjà."""
    if health(path)['ok']:
        return {'started': False, 'state': 'running', 'socket': str(path)}
    script = relay_script()
    if script is None:
        raise Unavailable('terminal-relay.zsh introuvable à côté de terminal_relay.py')
    body = ('#!/bin/zsh -f\n# Relais Terminal Reprise (#334), écrit par « reprise terminal-relay start ».\n'
            f'exec /bin/zsh -f {shlex.quote(str(script))} {shlex.quote(str(path))}\n')
    command = Path(command)
    command.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not command.is_file() or command.read_text(encoding='utf-8') != body:
        command.write_text(body, encoding='utf-8')
    command.chmod(0o700)
    run(['/usr/bin/open', '-a', 'Terminal', str(command)], check=True)
    return {'started': True, 'command': str(command), 'socket': str(path)}


def main(argv=None):
    parser = argparse.ArgumentParser(prog='reprise terminal-relay', description='Relais Terminal (#334).')
    parser.add_argument('--socket', default=str(SOCKET))
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('status', help='santé par connect()')
    sub.add_parser('start', help='ouvre le relais dans Terminal.app (fichier .command)')
    c = sub.add_parser('call', help='une action ; le texte est lu sur stdin')
    c.add_argument('action', choices=sorted(CAPS))
    c.add_argument('--model', choices=('pcc', 'system'))
    c.add_argument('--name', help='script déclaré (script.run)')
    c.add_argument('--instructions')
    c.add_argument('--schema', type=Path, help='fichier de schéma JSON (pcc.respond)')
    c.add_argument('--timeout', type=int)
    args = parser.parse_args(argv)
    if args.command == 'status':
        result = health(args.socket)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result['ok'] else 1
    if args.command == 'start':
        print(json.dumps(start(args.socket), ensure_ascii=False))
        return 0
    text = None if args.action == 'fm.quota' or sys.stdin.isatty() else sys.stdin.read()
    try:
        response = call(args.action, path=args.socket, timeout=args.timeout, model=args.model, name=args.name,
                        instructions=args.instructions, text=text,
                        schema=args.schema.read_text(encoding='utf-8') if args.schema else None)
    except RelayError as e:
        print(json.dumps(e.response or {'status': 'error', 'error': str(e)}, ensure_ascii=False))
        return {Unavailable: 1, Refused: 2, ActionFailed: 3, Timeout: 4}.get(type(e), 1)
    print(json.dumps(response, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
