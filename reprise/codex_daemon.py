"""codexd : app-server Codex lancé et possédé par Reprise (#545, décision opérateur 15/12).

Reprise.app est le père de codexd : à son ouverture (réglage « Démarrer codexd à l'ouverture
de Reprise », actif par défaut), elle lance
`codex app-server --listen unix://~/.reprise/run/codex-app-server.sock` comme processus enfant,
le relance s'il s'arrête et l'arrête quand Reprise se ferme. Codex publie à ce chemin un lien
vers son socket privé (`socket_path` vérifie lien, dossier et propriétaire).

Une sollicitation Codex (délégation, suivi, reprise) qui trouve le socket absent appelle
`request_start()` : Reprise est ouverte (`open -g`), jamais de démon lancé hors d'elle, puis
le socket est attendu. ChatGPT Desktop garde son propre app-server stdio (#397).

Garde-fou d'orphelin (#564 lot 4, décision opérateur 17/12) : Reprise ne lance plus le binaire
Codex directement mais l'intermédiaire `reprise service-run codexd` (`serve_supervised`), qui
arme parent_guard et lance `codex app-server` comme son propre enfant. Reprise meurt → le
garde-fou arrête codex puis sort ; codex meurt → l'intermédiaire sort et Reprise relance
l'ensemble ; SIGTERM de Reprise → arrêt de codex (SIGTERM, puis SIGKILL après STOP_GRACE).
codexd devient petit-enfant de Reprise, comme ReChatGPT sous le holder ChatGPT.
"""
import os
import signal
import socket
import subprocess
import time
from pathlib import Path

import engines
import runtime_paths
from engines import Unavailable

BUNDLE_ID = 'local.reprise.native'
READY_TIMEOUT = 30.0
# Binaire codex de ChatGPT Desktop (CodexDaemon.swift l'avait en dur avant #564 lot 4).
CANDIDATES = ('/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex',)
# Compte ChatGPT seulement, jamais d'API : ces variables ne passent pas à codexd.
# REPRISE_PARENT_PID non plus : un « reprise tick » lancé depuis un tour Codex armerait sinon
# le garde-fou sur le pid de Reprise, qui n'est pas son père, et sortirait aussitôt.
STRIPPED_ENV = ('OPENAI_API_KEY', 'OPENAI_BASE_URL', 'REPRISE_PARENT_PID')
# Codes réservés au dialogue avec ChildService (73 : tenu ailleurs, 78 : programme absent) :
# une sortie de codex avec l'un d'eux est un échec ordinaire.
RESERVED_EXITS = (73, 78)
STOP_GRACE = 3.0        # SIGTERM → SIGKILL pour codex ; Reprise attend davantage (stopGrace 6 s)
UNAVAILABLE_EXIT = 78   # programme absent (ChildService : cli_absent, sans relance)
_child = None           # enfant codex de l'intermédiaire, pour le garde-fou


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


def program(candidates=None):
    """Premier binaire codex exécutable, ou None."""
    for candidate in CANDIDATES if candidates is None else candidates:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def codexd_argv(binary, path=None):
    return [binary, 'app-server', '--listen', 'unix://' + str(path or default_socket())]


def _stop(child, grace=STOP_GRACE, clock=time.monotonic, sleep=time.sleep):
    """SIGTERM puis SIGKILL après grace ; ne lève jamais (sortie du garde-fou)."""
    if child is None:
        return
    try:
        if child.poll() is not None:
            return
        child.terminate()
        deadline = clock() + grace
        while child.poll() is None and clock() < deadline:
            sleep(0.05)
        if child.poll() is None:
            child.kill()
            child.wait(timeout=1)
    except (OSError, subprocess.TimeoutExpired):
        pass


def guard_exit():
    """Reprise est morte (parent_guard) : arrêter codex, puis sortir sans attendre."""
    import parent_guard
    _stop(_child)
    os._exit(parent_guard.EXIT_CODE)


def serve_supervised(*, candidates=None, environ=None, popen=subprocess.Popen,
                     install_signal=signal.signal, setpgid=os.setpgid, clock=time.monotonic,
                     grace=STOP_GRACE):
    """`reprise service-run codexd` : codex app-server comme enfant, au premier plan.

    Retourne le code de sortie du service (UNAVAILABLE_EXIT si codex est absent). Le
    processus devient chef de son groupe : Reprise, si elle doit forcer l'arrêt (SIGKILL),
    vise le groupe entier et n'abandonne pas codex.
    """
    global _child
    binary = program(candidates)
    if binary is None:
        return UNAVAILABLE_EXIT
    try:
        setpgid(0, 0)
    except OSError:
        pass
    env = dict(os.environ if environ is None else environ)
    for key in STRIPPED_ENV:
        env.pop(key, None)
    child = popen(codexd_argv(binary), env=env, stdin=subprocess.DEVNULL)
    _child = child
    stop_at = []

    def on_term(signum, frame):
        if not stop_at:
            stop_at.append(clock() + grace)
            try:
                child.terminate()
            except OSError:
                pass

    previous = {sig: install_signal(sig, on_term) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        while True:
            try:
                code = child.wait(timeout=0.2)
                if stop_at:
                    return 0
                return 1 if code in RESERVED_EXITS else code
            except subprocess.TimeoutExpired:
                if stop_at and clock() >= stop_at[0]:
                    child.kill()
    finally:
        _stop(child, grace=grace, clock=clock)
        for sig, handler in previous.items():
            try:
                install_signal(sig, handler)
            except (TypeError, ValueError):
                pass
        _child = None
