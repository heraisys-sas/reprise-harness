"""Quick Apply daemon lifecycle and linked-app launch; never force-quit.

The Quick Apply server
(claude_desktop_quick) validates and routes the payload on its own, but
submitting into a conversation needs Claude Desktop running. This module
therefore exposes: launch (open the linked app if needed), stop (authenticated
shutdown of the Quick Apply daemon) and status. The daemon itself is a child of
Reprise.app (#564): this module only builds its arguments and private state;
start/startup refuse with managed_by_reprise. It never force-quits a running app.
"""
from app_paths import state_directory, state_location
import errno
import os
import plistlib
from pathlib import Path
import secrets
import subprocess

import engines
from claude_desktop import DEFAULT_SOCKET

# Application liée : copie ReClaude produite par desktop_patch (asar re-signé,
# injection relais #130) ; repli sur l'app Claude officielle si la copie manque.
APP = Path.home() / 'Applications' / 'ReClaude.app'
if not APP.exists():
    APP = Path('/Applications/Claude.app')


def app_version():
    try:
        return str(plistlib.loads((APP / 'Contents/Info.plist').read_bytes())['CFBundleShortVersionString'])
    except (OSError, KeyError, ValueError):
        return None


def _ere_escape(text):
    """Escape POSIX ERE metacharacters for pgrep -fl."""
    specials = set(r'\.^$*+?{}[]|()')
    return ''.join('\\' + ch if ch in specials else ch for ch in text)


def _app_executable(app=None):
    """Retourne (chemin_probe, exact) pour l'exécutable principal du bundle."""
    bundle = Path(app or APP)
    try:
        plist = plistlib.loads((bundle / 'Contents' / 'Info.plist').read_bytes())
        executable = plist.get('CFBundleExecutable')
    except (OSError, KeyError, ValueError, plistlib.InvalidFileException):
        executable = None
    if isinstance(executable, str):
        executable = executable.strip()
        if executable and '/' not in executable and executable not in ('.', '..'):
            return str(bundle / 'Contents' / 'MacOS' / executable), True
    return str(bundle / 'Contents' / 'MacOS') + '/', False


def app_state():
    """Cherche l'exécutable principal du bundle ; exclut helpers et chrome-native-host."""
    probe, exact = _app_executable()
    try:
        result = subprocess.run(
            ['/usr/bin/pgrep', '-fl', _ere_escape(probe)],
            capture_output=True, text=True, timeout=2)
        if result.returncode == 1:
            return 'absent'
        if result.returncode != 0:
            return 'unknown'
        for line in result.stdout.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) != 2 or not parts[0].isdigit():
                continue
            command = parts[1]
            if (command == probe or command.startswith(probe + ' ')) if exact else command.startswith(probe):
                return 'running'
        return 'absent'
    except (OSError, subprocess.TimeoutExpired):
        return 'unknown'


def app_running():
    """Compatibility boolean for display; launch decisions use app_state()."""
    return app_state() == 'running'


def socket_state(socket_path=None):
    """A successful connection proves liveness; only absence/refusal proves stopped."""
    import socket
    if socket_path is None:
        socket_path = DEFAULT_SOCKET
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(1)
    try:
        sock.connect(str(socket_path))
        return 'running'
    except OSError as error:
        return 'stopped' if error.errno in (errno.ENOENT, errno.ECONNREFUSED) else 'unknown'
    finally:
        sock.close()


def server_running(socket_path=None):
    return socket_state(socket_path) == 'running'


def status():
    return {'app': APP.name, 'app_version': app_version(), 'app_running': app_running(),
            'server_running': server_running(), 'socket': str(DEFAULT_SOCKET)}


def launch():
    """Open the linked app if not already running. Never force-quits."""
    observed = app_state()
    if observed == 'running':
        return {'ok': True, 'launched': False, 'reason': 'Application liée déjà en cours.'}
    if observed != 'absent':
        return {'ok': False, 'launched': False, 'status': 'unknown',
                'reason': 'État de l’application inconnu ; aucune ouverture tentée.'}
    try:
        subprocess.run(['/usr/bin/open', '-a', str(APP)], check=True, timeout=10)
        return {'ok': True, 'launched': True, 'reason': 'Application liée ouverte.'}
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        return {'ok': False, 'launched': False, 'reason': f'Ouverture impossible : {error}'}


def start(socket=None, state=None):
    """Action Démarrer des Connexions : refusée, Reprise.app est le seul père (#564)."""
    return daemon_start(socket=socket, state=state)


def stop():
    return daemon_stop()


# --- Quick Apply daemon (claude-desktopd) ------------------------------------
DAEMON_NAME = 'reprise-quick-apply'
DEFAULT_STATE = state_location(Path(__file__).parent, 'quick-state')


def daemon_pid(state=None):
    """A PID file cannot authenticate ownership; no verified PID is available."""
    return None


MANAGED_REASON = ('claude-desktopd est un processus enfant de Reprise.app (décision opérateur 16/12, #564) : '
                  'ouvrez Reprise ou utilisez « Démarrer claude-desktopd » dans ses réglages ; '
                  'aucun processus détaché n’est lancé.')


def daemon_start(socket=None, state=None, project_root=None):
    """Plus de lancement détaché (#564) : seul Reprise.app lance claude-desktopd."""
    return {'ok': False, 'started': False, 'status': 'managed_by_reprise',
            'running': server_running(socket or DEFAULT_SOCKET), 'reason': MANAGED_REASON}


def daemon_argv(socket=None, state=None, project_root=None):
    """Arguments de claude_desktop_quick servi au premier plan sous Reprise (#564)."""
    state = str(Path(state or DEFAULT_STATE).expanduser().absolute())
    socket = str(Path(socket or DEFAULT_SOCKET).expanduser().absolute())
    if project_root is None:
        try:
            import claude_integration
            installed = claude_integration.inspect(Path(__file__).parent)
            if installed.get('managed'):
                project_root = installed.get('project')
        except (OSError, ValueError, KeyError):
            pass
    return ['--socket', socket, '--state', state] + (['--project-root', str(project_root)] if project_root else [])


def prepare_supervised(state=None):
    """Prépare l'état d'un claude-desktopd enfant de Reprise : dossier 0700 et jeton d'arrêt.

    Le jeton (hex, vérifié par SHA-256 dans _shutdown) garde l'arrêt authentifié
    de daemon_stop ; il est réécrit à chaque lancement, comme avant #564.
    """
    state = Path(state or DEFAULT_STATE).expanduser().absolute()
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    token_path = state / 'quick-apply-shutdown.token'
    tmp = token_path.with_suffix('.tmp')
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, secrets.token_hex(32).encode())
    finally:
        os.close(fd)
    tmp.rename(token_path)
    # Marqueur « enfant de Reprise » : daemon_stop refuse d'arrêter ce daemon par la CLI,
    # sinon son superviseur le relancerait aussitôt (arrêt depuis Reprise seulement).
    parent = os.environ.get('REPRISE_PARENT_PID', '').strip()
    marker = state / SUPERVISED_MARKER
    if parent.isdigit():
        marker.write_text(parent)
    else:
        marker.unlink(missing_ok=True)
    return token_path


SUPERVISED_MARKER = 'quick-apply.supervised'


def supervising_reprise(state=None):
    """Pid de Reprise.app si le daemon est son enfant et qu'elle vit encore, sinon None."""
    marker = Path(state or DEFAULT_STATE).expanduser() / SUPERVISED_MARKER
    try:
        pid = int(marker.read_text().strip())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return None
    return pid


def daemon_stop(state=None):
    """Authenticated shutdown; report stopped only after the socket refuses connections.

    A lost shutdown reply is indeterminate: never resend the token or kill a PID.
    The daemon consumes the token after successful authentication.
    """
    import time

    state = state or str(DEFAULT_STATE)
    if supervising_reprise(state) is not None and socket_state() == 'running':
        return {'ok': False, 'stopped': False, 'status': 'managed_by_reprise',
                'reason': 'claude-desktopd est un enfant de Reprise.app (#564) : l’arrêter depuis Reprise '
                          '(Intégrations › Quick Apply), sinon elle le relance aussitôt.'}
    token_path = Path(state) / 'quick-apply-shutdown.token'
    try:
        fd = os.open(str(token_path), os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        try:
            stored_token = os.read(fd, 4096).decode().strip()
        finally:
            os.close(fd)
    except (OSError, UnicodeError):
        observed = socket_state()
        if observed == 'stopped':
            return {'ok': True, 'stopped': False, 'status': 'stopped',
                    'reason': 'Socket absent ou sans écoute ; aucun arrêt effectué.'}
        return {'ok': False, 'stopped': False, 'status': 'unsupported',
                'reason': 'Jeton d’arrêt privé inaccessible ; aucun arrêt effectué.'}

    if len(stored_token) != 64 or any(char not in '0123456789abcdef' for char in stored_token):
        return {'ok': False, 'stopped': False, 'status': 'unauthenticated',
                'reason': 'Jeton d’arrêt invalide ; aucune commande envoyée.'}

    from claude_desktop_rpc import Client
    # Client requires (program, values); its socket is validated by engines.socket_path.
    try:
        client = Client('claude-desktop', {'socket': str(DEFAULT_SOCKET)}, timeout=3)
    except (OSError, ValueError):
        return {'ok': False, 'stopped': False, 'status': 'unavailable',
                'reason': 'Endpoint Quick Apply inaccessible ; aucun arrêt envoyé.'}
    try:
        try:
            response = client.call('shutdown', {'token': stored_token})
        except Exception:
            # The request may have reached the daemon even if the response was lost.
            return {'ok': False, 'stopped': False, 'status': 'indeterminate',
                    'reason': 'Accusé d’arrêt absent ou invalide ; vérifier le socket sans réémettre.'}
    finally:
        client.close()

    if not isinstance(response, dict):
        return {'ok': False, 'stopped': False, 'status': 'indeterminate',
                'reason': 'Accusé d’arrêt invalide ; fermeture non confirmée.'}
    if not response.get('ok'):
        status = 'unauthenticated' if response.get('status') == 'unauthenticated' else 'unsupported'
        return {'ok': False, 'stopped': False, 'status': status,
                'reason': 'Arrêt refusé par le daemon ; aucun arrêt confirmé.'}

    deadline = time.monotonic() + 10
    while True:
        observed = socket_state()  # opens a fresh UNIX socket for each probe
        if observed == 'stopped':
            return {'ok': True, 'stopped': True, 'status': 'stopped',
                    'reason': 'Daemon Quick Apply arrêté et socket fermé.'}
        if time.monotonic() >= deadline:
            return {'ok': False, 'stopped': False, 'status': 'indeterminate',
                    'reason': 'Arrêt accepté mais fermeture du socket non confirmée.'}
        time.sleep(0.2)


def daemon_status(state=None):
    observed = socket_state()
    running = observed == 'running'
    result = {
        'daemon': DAEMON_NAME,
        'running': running,
        'pid': None,
        'state': observed,
        'app_running': app_running(),
        'app_version': app_version(),
        'socket': str(DEFAULT_SOCKET),
        'listening': running,
    }
    # Add CDP status if server is running
    if running:
        try:
            from claude_desktop_rpc import Client
            client = Client('claude-desktop', {'socket': str(DEFAULT_SOCKET)}, timeout=3)
            try:
                cdp_resp = client.call('cdp/status', {})
                if isinstance(cdp_resp, dict):
                    result['cdp'] = cdp_resp
            except Exception:
                pass  # cdp/status not available on older daemons
            finally:
                client.close()
        except Exception:
            pass  # cannot connect
    return result


def daemon_startup(state=None):
    """Démarrage à l'ouverture : fait par Reprise.app elle-même (#564), jamais par ce module."""
    observed = socket_state()
    linked_app_state = app_state()
    return {'status': 'managed_by_reprise', 'daemon_ready': observed == 'running',
            'app_running': linked_app_state == 'running', 'app_state': linked_app_state,
            'relay_ready': None, 'socket': str(DEFAULT_SOCKET), 'message': MANAGED_REASON}
