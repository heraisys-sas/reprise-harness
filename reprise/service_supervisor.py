"""Supervision des services locaux Reprise (#338) : santé par connect(), relance au tick.

Deux services suivis : checkpoint-completions (TCP loopback 8778, pseudo-modèle #335) et
fm-serve (socket Unix, PCC servi par une fenêtre Terminal.app, #600, ex-relais #334). Depuis #564, checkpoint-completions est un processus
enfant de Reprise.app (décision opérateur 16/12) : ce module n'en donne que la santé, ses
arguments et son jeton ; le tick ne le démarre plus. fm-serve, hébergé par
Terminal.app (fm n'accepte PCC que là), garde son démarrage au tick. Le module ne tue jamais rien.
"""
import json
import os
import secrets
import socket
import sys
import time
from pathlib import Path

import desktop_mode
import runtime_paths
import fm_serve

PORT_CHECKPOINT = 8778
HOST_CHECKPOINT = '127.0.0.1'
TOKEN = Path.home() / '.reprise' / 'run' / 'checkpoint-completions.token'
# Pré-filtre et repli de compaction (#405–#407, #452), activés par décision opérateur 13/12 (#335).
# --local-narrow reste hors de la liste : son schéma ne garde que fait|incertain et n'a pas été
# mesuré sur corpus réel (choix d'agent, à valider).
CHECKPOINT_PREFILTER_ARGS = ('--prefilter', 'hybrid',            # #406 : ordre des morceaux AFM local
                             '--fact-ranker', 'density_quartiles',  # #452 : tri local (PCC garde spread)
                             '--instant-prefilter',              # #452 : faits sans LLM si aucun fait LLM
                             '--fallback-facts',                 # #407 : repli déterministe sans éviction
                             '--model-profile', 'asi1')          # #407 : budget adaptatif (81 000 car.)
BACKOFF = 300.0  # secondes sans nouvel essai après un échec de démarrage


def _tcp_health(port, host=HOST_CHECKPOINT, timeout=2.0):
    """Santé d'un service TCP loopback par connect() : running, stopped ou indeterminate."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return 'running'
    except socket.timeout:
        return 'indeterminate'
    except OSError:
        return 'stopped'


def _ensure_token(path=TOKEN):
    """Jeton local du serveur checkpoint : lu s'il existe, sinon généré (0600)."""
    path = Path(path)
    if path.is_file():
        token = path.read_text(encoding='utf-8').strip()
        if token:
            return token
    token = secrets.token_urlsafe(24)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, token.encode())
    finally:
        os.close(fd)
    return token


def checkpoint_args(port=PORT_CHECKPOINT, token_path=TOKEN):
    """Arguments de checkpoint_completions servi au premier plan sous Reprise.app (#564)."""
    return ['--host', HOST_CHECKPOINT, '--port', str(port),
            '--token-file', str(token_path),
            '--assistant-facts', 'auto',   # lot 4 : PCC si le relais répond, sinon AFM local
            '--turn-rank', 'system',       # #385 : AFM local classe les tours opérateur
            *CHECKPOINT_PREFILTER_ARGS]


def checkpoint_prepare(token_path=TOKEN):
    """Jeton local du serveur (0600) avant de servir ; retourne son chemin."""
    _ensure_token(token_path)
    return Path(token_path)


def checkpoint_start():
    """Plus de lancement détaché (#564) : Reprise.app lance checkpoint-completions."""
    return {'ok': False, 'status': 'managed_by_reprise',
            'reason': 'checkpoint-completions est un processus enfant de Reprise.app (#564) ; ouvrez Reprise.'}


def fm_serve_health():
    """Santé de fm serve : connect() puis /health (#600)."""
    return fm_serve.health()


def fm_serve_start():
    """Ouvre fm serve dans Terminal.app (fichier .command, en arrière-plan, fenêtre invisible).

    Un serveur joignable sans PCC (lancé hors Terminal) n'est pas relancé : ce serait un doublon."""
    result = fm_serve.start()
    return {'ok': result.get('state') == 'running',
            'reason': None if result.get('state') == 'running' else 'fm serve : %s' % result.get('state'),
            'detail': result}


SERVICES = (
    # #564 : santé seule ; Reprise.app est le père du service et le relance elle-même.
    {'name': 'checkpoint-completions',
     'health': lambda: {'ok': _tcp_health(PORT_CHECKPOINT) == 'running',
                        'state': _tcp_health(PORT_CHECKPOINT),
                        'socket': f'{HOST_CHECKPOINT}:{PORT_CHECKPOINT}'},
     'start': None,
     'managed_by': 'reprise-app'},
    {'name': 'fm-serve',
     'health': fm_serve_health,
     'start': fm_serve_start},
)


def _enabled(db):
    if db is None:
        return True
    import scheduler
    return scheduler.get(db, 'service_supervisor_enabled', None) is not False


def _read_state(db):
    import scheduler
    stored = scheduler.get(db, 'service_supervisor', None)
    if not isinstance(stored, dict):
        return {}
    # Compatibilité avec d'anciennes bases où tick écrivait l'enveloppe {'services': ...} (#338).
    if isinstance(stored.get('services'), dict):
        return stored['services']
    return stored


def supervise(db=None, now=None, start=True, services=None):
    """Sonde chaque service, démarre les arrêtés (sauf start=False), avec backoff.

    Ne lève jamais ; retourne {'enabled': bool, 'services': {nom: état}}.
    """
    now = time.time() if now is None else now
    if not _enabled(db):
        return {'enabled': False, 'services': {}}
    services = SERVICES if services is None else services
    persisted = _read_state(db) if db is not None else {}
    report = {}
    for service in services:
        name = service['name']
        previous = persisted.get(name) if isinstance(persisted.get(name), dict) else {}
        entry = {'state': 'stopped', 'checked_at': now, 'started_at': None,
                 'relaunches': previous.get('relaunches', 0),
                 'last_start_error': None,
                 'backoff_until': previous.get('backoff_until', 0)}
        try:
            health = service['health']() or {}
        except Exception as error:  # un sondage qui lève reste un service non confirmé
            health = {'ok': False, 'state': f'indeterminate ({type(error).__name__})'}
        entry['state'] = health.get('state', 'indeterminate' if not health.get('ok') else 'running')
        if not health.get('ok'):
            if service.get('start') is None:
                entry['managed_by'] = service.get('managed_by')   # #564 : jamais démarré ici
                report[name] = entry
                continue
            if not start or now < entry['backoff_until']:
                entry['last_start_error'] = previous.get('last_start_error')
                report[name] = entry
                continue
            try:
                result = service['start']() or {}
            except Exception as error:
                result = {'ok': False, 'reason': f'{type(error).__name__}: {error}'}
            if isinstance(result.get('detail'), dict):
                # #602 : résultat du masquage (autorisation « contrôler Terminal » refusée, etc.).
                entry['start_detail'] = {k: str(v)[:200] for k, v in result['detail'].items()}
            if result.get('ok'):
                entry['state'] = 'running'
                entry['started_at'] = now
                entry['relaunches'] = int(entry['relaunches']) + 1
            else:
                entry['last_start_error'] = str(result.get('reason') or result)[:200]
                entry['backoff_until'] = now + BACKOFF
        report[name] = entry
    if db is not None and start:
        import scheduler
        import sqlite3
        try:
            with db:
                scheduler.put(db, 'service_supervisor', report)
        except sqlite3.Error:
            pass
    return {'enabled': True, 'services': report}


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog='reprise service-supervisor',
                                     description='Supervision des services locaux (#338).')
    sub = parser.add_subparsers(dest='command', required=True)
    status = sub.add_parser('status', help='santé seule, aucun démarrage')
    status.add_argument('--json', action='store_true', default=True)
    run = sub.add_parser('run', help='sonde et démarre les services arrêtés')
    args = parser.parse_args(argv)
    import sqlite3
    from app_paths import state_directory
    db_path = state_directory(Path(__file__).parent) / 'tasks.sqlite'
    db = sqlite3.connect(db_path) if db_path.is_file() else None
    try:
        result = supervise(db, start=(args.command == 'run'))
    finally:
        if db is not None:
            db.close()
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get('enabled', True) else 1


if __name__ == '__main__':
    sys.exit(main())
