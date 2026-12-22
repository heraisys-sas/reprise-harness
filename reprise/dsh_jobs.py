"""#646 : tour DSH détaché pour return_mode="receipt".

Le pont admet puis lance ce module en runner (session propre, payload 0600 lu puis
supprimé, aucun prompt sur argv). Le runner exécute dsh_expert.review, écrit
dsh_jobs puis clôt le reçu durable par Store.finish (même contrat que les autres
backends). Un runner disparu sans résultat est clos « indeterminate » par settle(),
jamais relancé.
"""
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid

from delegation_store import Store, file_evidence
import filesystem_guards

DISPATCH = 'async_subprocess'
JOB_DIR = 'dsh-jobs'
DEFAULT_TIMEOUT = 300  # borne haute du tour, comme le chemin synchrone
# Marge au-delà du délai du tour (contexte, empreintes, écritures) : passé ce point
# le runner est tenu pour perdu même si son PID répond (réutilisation de PID).
GRACE_SECONDS = 120
ADMISSION_WAIT = 30
SCHEMA = '''CREATE TABLE IF NOT EXISTS dsh_jobs(
    scope TEXT, request_key TEXT, status TEXT NOT NULL, pid INTEGER,
    started_at REAL, deadline_at REAL, finished_at REAL, result_json TEXT,
    thread_id TEXT, overlay_digest TEXT, event_id INTEGER, expert_scope TEXT,
    PRIMARY KEY(scope,request_key))'''


def setup(db):
    db.execute(SCHEMA)


def _connect(db_path):
    """Connexion propre à l'appelant (runner, worker wait_result), jamais celle du pont."""
    db = sqlite3.connect(db_path, timeout=30)
    db.execute('PRAGMA busy_timeout=30000')
    return db


def _job(db, scope, key):
    cursor = db.execute('SELECT * FROM dsh_jobs WHERE scope=? AND request_key=?', (scope, key))
    row = cursor.fetchone()
    return dict(zip([column[0] for column in cursor.description], row)) if row else None


def _receipt(db, scope, key):
    """(state, result|None) du reçu de délégation, ou None."""
    row = db.execute('SELECT state,result FROM delegation_requests WHERE scope=? AND request_key=?',
                     (scope, key)).fetchone()
    return (row[0], json.loads(row[1]) if row[1] else None) if row else None


def job(db, scope, key):
    return _job(db, scope, key) if isinstance(key, str) else None


def running_on_thread(db, scope, thread_id, key):
    """Un autre tour détaché occupe-t-il déjà cette session ?"""
    return db.execute("SELECT 1 FROM dsh_jobs WHERE scope=? AND thread_id=? AND status='running'"
                      ' AND request_key IS NOT ?', (scope, thread_id, key)).fetchone() is not None


def spawn(db, state, payload):
    """Enregistre le job et lance le runner ; retourne son PID. OSError : rien n'a été lancé."""
    import dsh_expert
    folder = Path(state) / JOB_DIR
    filesystem_guards.refuse_symlink_chain(folder, stop_at=Path(state))
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / (uuid.uuid4().hex + '.json')
    scope, key, now = payload['root'], payload['request_key'], time.time()
    filesystem_guards.atomic_write_0600(path, json.dumps(payload, ensure_ascii=False).encode('utf-8'))
    try:
        with db:
            db.execute('INSERT OR REPLACE INTO dsh_jobs(scope,request_key,status,started_at,deadline_at,'
                       'thread_id,event_id,expert_scope) VALUES (?,?,?,?,?,?,?,?)',
                       (scope, key, 'running', now, now + payload['timeout'] + GRACE_SECONDS,
                        payload['thread_id'], payload['event_id'], payload['expert_scope']))
        process = subprocess.Popen(
            [sys.executable, '-E', '-s', '-B', str(Path(__file__).resolve()), str(path)],
            cwd=scope, env=dsh_expert.child_environment(call_chain=payload.get('call_chain')), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except BaseException:
        path.unlink(missing_ok=True)
        with db:
            db.execute('DELETE FROM dsh_jobs WHERE scope=? AND request_key=?', (scope, key))
        raise
    # Récolte : un zombie répondrait à kill(pid, 0) et paraîtrait vivant.
    threading.Thread(target=process.wait, daemon=True).start()
    with db:
        db.execute('UPDATE dsh_jobs SET pid=? WHERE scope=? AND request_key=?', (process.pid, scope, key))
    return process.pid


def _alive(row):
    if time.time() >= row['deadline_at']:
        return False
    if row['pid'] is None:
        return True
    try:
        os.kill(row['pid'], 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass  # incertain : la borne deadline_at tranche
    return True


def _publish(db, scope, key):
    """Clôt le reçu depuis le résultat du job. Rejouable ; le reçu terminal est écrit en dernier."""
    row, receipt = _job(db, scope, key), _receipt(db, scope, key)
    if row is None or receipt is None or row['result_json'] is None:
        return
    if receipt[1] is not None and receipt[1].get('status') != 'admitted':
        return
    result = json.loads(row['result_json'])
    import routing_events
    if row['event_id'] is not None:
        routing_events.finalize(db, row['event_id'], str(result.get('status') or 'unknown'))
    try:  # observation d'un refus (veto refus-recent) ; jamais de repli ici
        import expert_router
        if expert_router.is_trigger(result):
            routing_events.record_refusal(db, 'dsh', str(result.get('status')))
    except Exception:
        pass
    with db:
        db.execute("DELETE FROM expert_active_turns WHERE backend='dsh' AND request_key=?", (key,))
    Store(db, scope).finish(key, result)


def settle(db_path, scope, key):
    """Clôt un job dont le runner ne publiera plus : mort sans résultat, ou mort avant publication."""
    db = _connect(db_path)
    try:
        row = _job(db, scope, key)
        if row is None or _alive(row):
            return
        if row['status'] == 'running':
            lost = {'status': 'indeterminate', 'backend': 'dsh', 'automatic_fallback': False,
                    'resumable': False, 'dispatch': DISPATCH, 'runner_lost': True,
                    'reason': 'Runner dsh disparu sans résultat terminal ; le tour a pu être exécuté. '
                              'Aucune relance automatique.'}
            with db:  # compare-and-set : un résultat écrit entre-temps gagne
                db.execute("UPDATE dsh_jobs SET status='lost',result_json=?,finished_at=?"
                           " WHERE scope=? AND request_key=? AND status='running'",
                           (json.dumps(lost, ensure_ascii=False), time.time(), scope, key))
        _publish(db, scope, key)
    finally:
        db.close()


def settle_all(db_path):
    """Avant une admission dsh : libère les créneaux des runners disparus.
    Tous projets confondus : le créneau est commun au dossier d'état."""
    db = _connect(db_path)
    try:
        jobs = db.execute(
            'SELECT j.scope,j.request_key FROM dsh_jobs j JOIN delegation_requests r'
            ' ON r.scope=j.scope AND r.request_key=j.request_key'
            " WHERE r.state='running' OR r.result IS NULL").fetchall()
    finally:
        db.close()
    for scope, key in jobs:
        settle(db_path, scope, key)


def _execute(db, payload):
    """Le tour, avec les garanties du chemin synchrone (route possédée, entrées, patch)."""
    import dsh_expert
    import patch_check
    root, route = payload['root'], payload['route']
    result = dsh_expert.review(payload['program'], root, payload['question'], route=route,
                               profile=payload['profile'], state=payload['state'],
                               thread_id=payload['thread_id'], paths=payload['paths'],
                               timeout=payload['timeout'], call_chain=payload.get('call_chain'))
    if result.get('status') == 'finished' and result.get('resumable') is True and result.get('thread_id'):
        with db:
            db.execute('INSERT OR REPLACE INTO dsh_expert_routes VALUES (?,?,?,?,?,?,?,?)',
                       (payload['expert_scope'], result['thread_id'], payload['program'], payload['profile'],
                        route['provider'], route['model'], route.get('effort'), result.get('overlay_digest')))
    try:
        changed = payload['evidence'] != file_evidence(root, payload['paths'])
    except (ValueError, OSError):
        changed = True
    if changed and payload['mode'] == 'implementation':
        result = dict(result, project_files_changed=True)
    elif changed:
        result = dict(result, status='needs_review', original_status=result.get('status'),
                      original_reason=result.get('reason'), input_changed=True,
                      reason='Input files changed during delegation; result requires reconciliation.')
    text = patch_check.response_text(result.get('response'))
    if patch_check.extract_diff(text) is not None:
        result = dict(result, patch_check=patch_check.check(root, text, payload['baseline']))
    return result


def _terminate(signum, frame):
    raise SystemExit(128 + signum)  # déroule les finally : le groupe dsh est tué


def main(argv):
    path = Path(argv[0])
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    finally:
        path.unlink(missing_ok=True)
    signal.signal(signal.SIGTERM, _terminate)
    scope, key = payload['root'], payload['request_key']
    db = _connect(payload['db_path'])
    try:
        with db:
            db.execute('UPDATE dsh_jobs SET pid=? WHERE scope=? AND request_key=?', (os.getpid(), scope, key))
        try:
            result = _execute(db, payload)
        except BaseException as error:  # type seul : ni trace ni prompt persistés
            result = {'status': 'needs_review', 'resumable': False,
                      'reason': 'Runner dsh interrompu (%s) ; aucune relance automatique.' % type(error).__name__}
        result = dict(result, backend='dsh', automatic_fallback=False, dispatch=DISPATCH, request_key=key)
        encoded = json.dumps(result, ensure_ascii=False)
        import checkpoint_completions
        token = os.environ.get(checkpoint_completions.TOKEN_ENV)
        if token:
            encoded = encoded.replace(token, '<redacted>')
        with db:
            db.execute("UPDATE dsh_jobs SET status='done',result_json=?,finished_at=?,thread_id=?,"
                       'overlay_digest=? WHERE scope=? AND request_key=?',
                       (encoded, time.time(), result.get('thread_id'), result.get('overlay_digest'), scope, key))
        # Le pont écrit le reçu « admitted » après le lancement : le laisser passer
        # avant le terminal, sauf s'il est mort.
        deadline = time.monotonic() + ADMISSION_WAIT
        while time.monotonic() < deadline and os.getppid() == payload['parent_pid']:
            receipt = _receipt(db, scope, key)
            if receipt is None or receipt[1] is not None:
                break
            time.sleep(0.05)
        _publish(db, scope, key)
    finally:
        db.close()


if __name__ == '__main__':
    main(sys.argv[1:])
