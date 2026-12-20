"""fm serve (#600) : Private Cloud Compute servi à Reprise par un serveur tenu par Terminal.app.

`fm` n'accepte PCC que si son ascendance remonte à Terminal.app et que son stderr est le tty de
Terminal (#334, essais opérateur du 02/12). Le contrôle porte sur le serveur, pas sur ses clients :
un `fm serve --socket` lancé dans une fenêtre Terminal, stderr laissé au terminal, sert PCC à tout
processus de l'utilisateur, fenêtre réduite, invisible ou Terminal masqué (essais du 20/12, #600, #602). Ce module en
est le client (Chat Completions sur socket Unix, santé par /health) et le lanceur (fichier .command).
Il remplace le relais zsh/awk de #334, archivé dans archive/terminal-relay/.
"""
import argparse
import http.client
import json
import os
from pathlib import Path
import shlex
import socket
import stat
import subprocess
import sys
import time

import runtime_paths

SOCKET = runtime_paths.FM_SERVE_SOCKET
COMMAND = Path.home() / 'Library/Application Support/Reprise/fm-serve.command'
LOG = Path.home() / 'Library/Logs/reprise/fm-serve.log'
FM = '/usr/bin/fm'
WINDOW_TITLE = 'Reprise · fm serve'
MAX_BYTES = 1048576   # corps de requête borné, comme l'ancien relais
START_WAIT = 10.0     # attente du socket après l'ouverture de la fenêtre
WEDGE_HOLD = 900.0    # après un délai dépassé, PCC est mis de côté 15 min (#600)


class FmError(RuntimeError):
    """Erreur fm ; .response garde le détail structuré quand il y en a un (exit, stderr)."""
    def __init__(self, message, response=None):
        super().__init__(message)
        self.response = response or {}


class Unavailable(FmError):
    """fm serve absent, arrêté ou connexion coupée."""


class Timeout(FmError):
    """Délai dépassé."""


class Refused(FmError):
    """Requête refusée avant envoi (taille)."""


class ActionFailed(FmError):
    """fm a répondu par une erreur ; .stderr reprend son message (refus PCC compris)."""
    @property
    def stderr(self):
        return self.response.get('stderr', '')


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__('localhost', timeout=timeout)
        self._path = str(path)

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self._path)
        except BaseException:
            sock.close()
            raise
        self.sock = sock


def _request(method, route, body=None, *, path=SOCKET, timeout=10.0):
    """(code HTTP, objet JSON) ; lève Unavailable ou Timeout, jamais d'exception brute."""
    connection = _UnixConnection(path, timeout)
    try:
        headers = {'Content-Type': 'application/json'} if body is not None else {}
        connection.request(method, route, body=body, headers=headers)
        response = connection.getresponse()
        raw = response.read()
        status = response.status
    except socket.timeout as exc:
        raise Timeout('fm serve : pas de réponse dans le délai') from exc
    except OSError as exc:
        raise Unavailable('fm serve injoignable (%s) : %s' % (path, exc.strerror or exc)) from exc
    except http.client.HTTPException as exc:
        raise Unavailable('fm serve : réponse HTTP illisible (%s)' % type(exc).__name__) from exc
    finally:
        connection.close()
    try:
        data = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
    except ValueError:
        data = {}
    return status, data if isinstance(data, dict) else {}


def _wedge_marker(path):
    return Path(str(path) + '.wedged')


def _mark_wedged(path):
    """Note un délai dépassé : fm serve peut rester bloqué sur une génération que l'abandon du client
    n'annule pas, alors que /health répond toujours (essais du 20/12, #600)."""
    try:
        _wedge_marker(path).write_text('%d\n' % time.time(), encoding='utf-8')
    except OSError:
        pass


def _clear_wedged(path):
    try:
        _wedge_marker(path).unlink()
    except OSError:
        pass


def _wedged(path, now=None):
    try:
        age = (time.time() if now is None else now) - _wedge_marker(path).stat().st_mtime
    except OSError:
        return False
    return age < WEDGE_HOLD


def health(path=SOCKET, timeout=2.0):
    """État par connect() puis /health (#323).

    ok : serveur joignable et PCC disponible. state : running, pcc_unavailable (serveur hors du
    contexte Terminal), wedged (délai dépassé il y a moins de WEDGE_HOLD : le mode auto repasse au
    modèle local), stopped (socket orphelin ou réponse illisible) ou absent.
    """
    result = {'ok': False, 'state': 'absent', 'socket': str(path)}
    if not Path(path).exists():
        return result
    try:
        status, data = _request('GET', '/health', path=path, timeout=timeout)
    except FmError:
        return result | {'state': 'stopped'}
    models = {m.get('name'): m for m in data.get('models', []) if isinstance(m, dict)}
    pcc = models.get('pcc') or {}
    if status != 200 or not models:
        return result | {'state': 'stopped'}
    result.update(state='running' if pcc.get('available') is True else 'pcc_unavailable',
                  system=models.get('system', {}).get('available') is True)
    if result['state'] == 'running' and _wedged(path):
        result['state'] = 'wedged'
    result['ok'] = result['state'] == 'running'
    if pcc.get('available') is not True and pcc.get('reason'):
        result['pcc_reason'] = str(pcc['reason'])[:200]
    if isinstance(pcc.get('quota'), dict):
        result['quota'] = {k: v for k, v in pcc['quota'].items() if isinstance(v, bool)}
    return result


def complete(instructions, text, *, schema_path=None, model='pcc', timeout=180, path=SOCKET):
    """Une complétion non streamée par fm serve ; rend le texte de la réponse."""
    messages = ([{'role': 'system', 'content': instructions}] if instructions else []) + [{'role': 'user', 'content': text}]
    request = {'model': model, 'stream': False, 'temperature': 0, 'messages': messages}
    if schema_path:
        schema = json.loads(Path(schema_path).read_text(encoding='utf-8'))
        request['response_format'] = {'type': 'json_schema',
                                      'json_schema': {'name': str(schema.get('title') or 'schema'),
                                                      'schema': schema, 'strict': True}}
    body = json.dumps(request, ensure_ascii=False).encode('utf-8', 'surrogatepass')
    if len(body) > MAX_BYTES:
        raise Refused('fm serve : requête de %d octets, maximum %d' % (len(body), MAX_BYTES), {'reason': 'too_large'})
    try:
        status, data = _request('POST', '/v1/chat/completions', body, path=path, timeout=timeout)
    except Timeout:
        _mark_wedged(path)
        raise
    if status == 200:
        _clear_wedged(path)
    if status != 200:
        error = data.get('error') if isinstance(data.get('error'), dict) else {}
        message = str(error.get('message') or 'HTTP %d' % status)
        raise ActionFailed('fm serve %s : HTTP %d' % (model, status), {'exit': status, 'stderr': message})
    try:
        return data['choices'][0]['message']['content'] or ''
    except (KeyError, IndexError, TypeError) as exc:
        raise ActionFailed('fm serve %s : réponse sans contenu' % model, {'exit': status, 'stderr': ''}) from exc


def respond(instructions, text, *, schema_path=None, model='system', timeout=180, path=SOCKET):
    """Seule voie fm de Reprise : fm serve si PCC est demandé et disponible ; sinon fm direct.

    Préférence d'autonomie (#324) : modèle local par défaut, PCC sur demande. Sans fm serve, PCC
    direct n'aboutit que lancé depuis Terminal.app (stderr laissé au terminal : fm refuse deux tubes).
    """
    if model == 'pcc' and health(path)['ok']:
        return complete(instructions, text, schema_path=schema_path, model='pcc', timeout=timeout, path=path)
    cmd = [FM, 'respond', f'--model={model}', '--greedy', '--no-stream']
    cmd += [f'--schema={schema_path}'] if schema_path else []
    cmd += [f'--instructions={instructions}'] if instructions else []
    try:
        out = subprocess.run(cmd, input=text, stdout=subprocess.PIPE, stderr=None if model == 'pcc' else subprocess.PIPE,
                             text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise Timeout(f'fm {model} : délai de {timeout} s dépassé') from exc
    except OSError as exc:
        raise Unavailable(f'fm {model} : lancement impossible ({exc.strerror or exc})') from exc
    if out.returncode:
        raise ActionFailed(f'fm {model} : code {out.returncode}', {'exit': out.returncode, 'stderr': out.stderr or ''})
    return out.stdout


def _remove_stale_socket(path):
    """Retire un socket orphelin (connect() refusé) ; jamais un lien ni un fichier ordinaire."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        raise Unavailable('%s existe sans être un socket de l’utilisateur ; refusé.' % path)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(1.0)
        try:
            probe.connect(str(path))
            return False
        except OSError:
            pass
    os.unlink(path)
    return True


def command_body(path=SOCKET, log=LOG):
    """Script de la fenêtre : stdout vers le journal, stderr laissé au tty de Terminal (condition PCC)."""
    return ('#!/bin/zsh -f\n'
            '# fm serve Reprise (#600), écrit par « reprise fm-serve start ». Ne pas rediriger stderr :\n'
            '# fm n’accepte PCC que si son stderr est le terminal de Terminal.app.\n'
            'umask 077\n'
            "print -n -- $'\\e]0;%s\\a'\n"
            'mkdir -p -m 700 %s\n'
            'exec %s serve --socket %s >> %s\n') % (WINDOW_TITLE, shlex.quote(str(Path(log).parent)), FM,
                                                   shlex.quote(str(path)), shlex.quote(str(log)))


def _window(script, run):
    """Une commande AppleScript sur la fenêtre du serveur (autorisation « contrôler Terminal »).

    Rend (True, None) ou (False, motif) ; ne lève jamais."""
    try:
        done = run(['/usr/bin/osascript', '-e', 'tell application "Terminal" to ' + script],
                   capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, type(exc).__name__
    if done.returncode:
        return False, (done.stderr or '').strip()[:200] or 'code %d' % done.returncode
    return True, None


_TARGET = '(every window whose name contains "%s")' % WINDOW_TITLE


def hide(run=subprocess.run):
    """Rend la fenêtre du serveur invisible (ni écran ni Dock), sinon la réduit dans le Dock.

    Sans effet sur PCC : fenêtre invisible, PCC répond (essai du 20/12, #602). Un échec est rendu,
    jamais levé : la fenêtre reste alors visible et PCC fonctionne."""
    ok, reason = _window('set visible of %s to false' % _TARGET, run)
    if ok:
        return {'hidden': 'invisible'}
    ok, fallback = _window('set miniaturized of %s to true' % _TARGET, run)
    if ok:
        return {'hidden': 'minimized', 'reason': reason}
    return {'hidden': False, 'reason': fallback or reason}


def show(run=subprocess.run):
    """Remontre la fenêtre du serveur (reprise fm-serve show)."""
    ok, reason = _window('set visible of %s to true' % _TARGET, run)
    if ok:
        _window('set miniaturized of %s to false' % _TARGET, run)
        return {'shown': True}
    return {'shown': False, 'reason': reason}


def start(path=SOCKET, command=COMMAND, run=subprocess.run, conceal=True, wait=START_WAIT, sleep=time.sleep):
    """Ouvre fm serve dans Terminal.app (fichier .command, en arrière-plan, fenêtre invisible), sauf s'il répond déjà."""
    current = health(path)
    if current['state'] in ('running', 'pcc_unavailable', 'wedged'):
        return {'started': False, 'state': current['state'], 'socket': str(path)}
    runtime_paths.ensure_run_dir(Path(path).parent)
    _remove_stale_socket(path)
    body = command_body(path)
    command = Path(command)
    command.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if command.is_symlink():
        raise Unavailable('%s est un lien symbolique ; refusé.' % command)
    if not command.is_file() or command.read_text(encoding='utf-8') != body:
        command.write_text(body, encoding='utf-8')
    command.chmod(0o700)
    run(['/usr/bin/open', '-g', '-a', 'Terminal', str(command)], check=True)
    result = {'started': True, 'command': str(command), 'socket': str(path)}
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and not Path(path).exists():
        sleep(0.2)
    result['state'] = health(path)['state']
    if conceal and result['state'] != 'absent':
        result.update(hide(run))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(prog='reprise fm-serve', description='fm serve tenu par Terminal.app (#600).')
    parser.add_argument('--socket', default=str(SOCKET))
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('status', help='santé par connect() et /health')
    s = sub.add_parser('start', help='ouvre fm serve dans Terminal.app (fichier .command), fenêtre invisible')
    s.add_argument('--show', action='store_true', help='laisser la fenêtre visible')
    sub.add_parser('show', help='remontre la fenêtre du serveur')
    sub.add_parser('hide', help='rend la fenêtre du serveur invisible')
    r = sub.add_parser('respond', help='une complétion ; le texte est lu sur stdin')
    r.add_argument('--model', choices=('pcc', 'system'), default='pcc')
    r.add_argument('--instructions')
    r.add_argument('--schema', type=Path, help='fichier de schéma JSON')
    r.add_argument('--timeout', type=int, default=180)
    args = parser.parse_args(argv)
    if args.command == 'status':
        result = health(args.socket)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result['ok'] else 1
    if args.command in ('show', 'hide'):
        result = (show if args.command == 'show' else hide)()
        print(json.dumps(result, ensure_ascii=False))
        return 0 if (result.get('shown') or result.get('hidden')) else 1
    if args.command == 'start':
        try:
            print(json.dumps(start(args.socket, conceal=not args.show), ensure_ascii=False))
        except (FmError, runtime_paths.RunDirError, OSError, subprocess.CalledProcessError) as exc:
            print(json.dumps({'started': False, 'error': str(exc)}, ensure_ascii=False))
            return 1
        return 0
    text = '' if sys.stdin.isatty() else sys.stdin.read()
    try:
        output = respond(args.instructions, text, schema_path=args.schema, model=args.model,
                         timeout=args.timeout, path=args.socket)
    except FmError as exc:
        print(json.dumps({'status': 'error', 'error': str(exc)}, ensure_ascii=False))
        return {Unavailable: 1, Refused: 2, ActionFailed: 3, Timeout: 4}.get(type(exc), 1)
    print(json.dumps({'status': 'ok', 'model': args.model, 'output': output}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
