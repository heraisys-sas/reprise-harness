"""Service Apple `container` démarré à l'ouverture de Reprise et avant usage (#313) : `reprise container-service-startup`.

launchd possède ce service, partagé avec les autres clients (connecteur de Claude Desktop, Terminal) :
Reprise le démarre s'il est arrêté, et ne l'arrête jamais. Un échec est rapporté, il ne bloque rien.
"""
import json
import os
import shutil
import subprocess
import time

import claude_worker
import filesystem_guards
import runtime_paths

DEFAULT_PROGRAM = '/usr/local/bin/container'   # paquet officiel ; absent du PATH d'une app lancée par le Finder
START_TIMEOUT = 240   # le premier démarrage installe le noyau par défaut (environ 1 min)
RETRY_AFTER = 120   # après un échec, les appels automatiques n'attendent pas un nouvel essai (#823)


def failure_file():
    return runtime_paths.RUN_DIR / 'container-start-failure.json'


def recent_failure():
    """Message du dernier démarrage échoué s'il a moins de RETRY_AFTER secondes, sinon None."""
    try:
        saved = json.loads(failure_file().read_text(encoding='utf-8'))
        age, message = time.time() - saved['at'], saved['message']
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return message if isinstance(message, str) and 0 <= age < RETRY_AFTER else None


def remember(message):
    """Garde l'échec pour les autres processus, ou l'efface (None) ; un disque refusé ne bloque rien."""
    try:
        if message is None:
            failure_file().unlink(missing_ok=True)
        else:
            runtime_paths.ensure_run_dir(failure_file().parent)
            filesystem_guards.atomic_write_0600(
                failure_file(), json.dumps({'at': time.time(), 'message': message}, ensure_ascii=False).encode())
    except (OSError, runtime_paths.RunDirError):
        pass


def startup():
    """État après démarrage éventuel : already_running, started, absent ou failed, avec un message.

    Essaie toujours (ouverture de Reprise, bouton de la page Services), même après un échec récent.
    """
    env = {key: os.environ[key] for key in ('HOME', 'PATH', 'TMPDIR', 'LANG') if key in os.environ}
    program = shutil.which('container') or DEFAULT_PROGRAM
    if not os.access(program, os.X_OK):
        return {'status': 'absent', 'message': 'Outil container non installé : les missions et tests isolés en '
                                               'micro-VM sont indisponibles.'}
    if claude_worker.container_program(env):
        remember(None)
        return {'status': 'already_running', 'message': 'Le service était déjà actif.'}
    try:
        # Réponse explicite sur le noyau : sans terminal, la question de la CLI ferait échouer le démarrage.
        done = subprocess.run([program, 'system', 'start', '--enable-kernel-install'], env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, errors='replace',
                              timeout=START_TIMEOUT)
        detail = (done.stderr.strip() or done.stdout.strip())[-500:]
    except subprocess.TimeoutExpired:
        detail = 'Pas de réponse après %d s.' % START_TIMEOUT
    except OSError as error:
        detail = str(error)
    # L'état observé fait foi, pas le code de sortie de `start`.
    if claude_worker.container_program(env):
        remember(None)
        return {'status': 'started', 'message': 'Service démarré par Reprise.'}
    message = 'Démarrage non confirmé. Dans Terminal : container system start. ' + (detail or 'Aucun détail fourni.')
    remember(message)
    return {'status': 'failed', 'message': message}


def ready(env):
    """(CLI container au service actif, démarré au besoin, '') ou (None, raison) : il peut s'arrêter après l'ouverture."""
    program = claude_worker.container_program(env)
    if program:
        remember(None)   # un état actif observé périme l'échec, même si un autre a démarré le service
        return program, ''
    failure = recent_failure()
    if failure:
        return None, 'Échec il y a moins de %d min, pas de nouvel essai. %s' % (RETRY_AFTER // 60, failure)
    result = startup()
    program = claude_worker.container_program(env) if result['status'] in ('started', 'already_running') else None
    return program, '' if program else result['message']


def main():
    print(json.dumps(startup(), ensure_ascii=False))
    return 0
