"""codexd : app-server Codex lancé et possédé par Reprise (#545, décision opérateur 15/12).

Reprise.app est le père de codexd : à son ouverture (réglage « Démarrer codexd à l'ouverture
de Reprise », actif par défaut), elle lance
`codex app-server --listen unix://~/.reprise/run/codex-app-server.sock` comme processus enfant,
le relance s'il s'arrête et l'arrête quand Reprise se ferme. Codex publie à ce chemin un lien
vers son socket privé (`socket_path` vérifie lien, dossier et propriétaire).

Une sollicitation Codex (délégation, suivi, reprise) qui trouve le socket absent appelle
`request_start()` : Reprise est ouverte (`open -g`), jamais de démon lancé hors d'elle, puis
le socket est attendu. ChatGPT Desktop garde son propre app-server stdio (#397).
"""
import socket
import subprocess
import time
from pathlib import Path

import engines
import runtime_paths
from engines import Unavailable

BUNDLE_ID = 'local.reprise.native'
READY_TIMEOUT = 30.0


def default_socket():
    return runtime_paths.CODEX_APP_SERVER_SOCKET


def health(path=None, timeout=2.0):
    """'running', 'stopped' ou 'indeterminate', par connect() seul sur le socket."""
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(timeout)
    try:
        client.connect(str(path or default_socket()))
        return 'running'
    except socket.timeout:
        return 'indeterminate'
    except OSError:
        return 'stopped'
    finally:
        client.close()


def is_default_socket(values):
    """Vrai si la configuration vise le socket de codexd tenu par Reprise."""
    configured = (values or {}).get('socket')
    if configured is None:
        return True
    try:
        return Path(configured).expanduser().absolute() == default_socket().absolute()
    except (TypeError, ValueError):
        return False


def request_start(*, opener=subprocess.run, probe=health, sleep=time.sleep,
                  ready_timeout=READY_TIMEOUT, clock=time.monotonic):
    """Ouvre Reprise (père de codexd) et attend le socket ; lève Unavailable sinon."""
    if probe() == 'running':
        return {'ok': True, 'state': 'running', 'opened': False}
    try:
        done = opener(['/usr/bin/open', '-g', '-b', BUNDLE_ID], stdin=subprocess.DEVNULL,
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Unavailable('engine_unavailable',
                          f'codexd arrêté ; ouverture de Reprise impossible ({type(error).__name__}).') from error
    if done.returncode:
        raise Unavailable('engine_unavailable', 'codexd arrêté ; Reprise introuvable (open -b ' + BUNDLE_ID + ').')
    deadline = clock() + ready_timeout
    state = probe()
    while state != 'running' and clock() < deadline:
        sleep(0.5)
        state = probe()
    if state != 'running':
        raise Unavailable('engine_unavailable',
                          "codexd ne répond pas après l'ouverture de Reprise ; vérifier le réglage "
                          "« Démarrer codexd à l'ouverture de Reprise » (Intégrations › Codex).")
    return {'ok': True, 'state': 'running', 'opened': True}


def ensure_for(values):
    """Sollicitation Codex (délégation, reprise) : socket par défaut absent → request_start().

    Un socket configuré ailleurs n'est jamais remplacé ; la simple lecture (liste des modèles,
    sondes de quota, Santé) n'appelle pas cette fonction et n'ouvre donc jamais Reprise.
    """
    try:
        engines.socket_path(values)
        return {'ok': True, 'state': 'running', 'opened': False}
    except Unavailable:
        if not is_default_socket(values):
            raise
    return request_start()
