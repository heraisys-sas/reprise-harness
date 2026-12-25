"""Service Apple `container` démarré à l'ouverture de Reprise et avant usage (#313) : `reprise container-service-startup`.

launchd possède ce service, partagé avec les autres clients (connecteur de Claude Desktop, Terminal) :
Reprise le démarre s'il est arrêté, et ne l'arrête jamais. Un échec est rapporté, il ne bloque rien.
"""
import json
import os
import shutil
import subprocess

import claude_worker

DEFAULT_PROGRAM = '/usr/local/bin/container'   # paquet officiel ; absent du PATH d'une app lancée par le Finder
START_TIMEOUT = 240   # le premier démarrage installe le noyau par défaut (environ 1 min)


def startup():
    """État après démarrage éventuel : already_running, started, absent ou failed, avec un message."""
    env = {key: os.environ[key] for key in ('HOME', 'PATH', 'TMPDIR', 'LANG') if key in os.environ}
    program = shutil.which('container') or DEFAULT_PROGRAM
    if not os.access(program, os.X_OK):
        return {'status': 'absent', 'message': 'Outil container non installé : les missions et tests isolés en '
                                               'micro-VM sont indisponibles.'}
    if claude_worker.container_program(env):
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
        return {'status': 'started', 'message': 'Service démarré par Reprise.'}
    return {'status': 'failed', 'message': 'Démarrage non confirmé. Dans Terminal : container system start. '
                                           + (detail or 'Aucun détail fourni.')}


def ready_program(env):
    """CLI container au service actif, démarré au besoin, sinon None : il peut s'arrêter après l'ouverture de Reprise."""
    return claude_worker.container_program(env) or (
        claude_worker.container_program(env) if startup()['status'] in ('started', 'already_running') else None)


def main():
    print(json.dumps(startup(), ensure_ascii=False))
    return 0
