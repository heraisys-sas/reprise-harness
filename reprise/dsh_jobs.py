"""#646 : tour détaché (dsh, autoclaw, claude-code) pour return_mode="receipt".

Le pont admet puis lance ce module en runner (session propre, payload 0600 lu puis
supprimé, aucun prompt sur argv). Le runner exécute la revue du backend, écrit
dsh_jobs puis clôt le reçu durable par Store.finish (même contrat que les autres
backends). Un runner disparu sans résultat est clos « indeterminate » par settle(),
jamais relancé. Le module et la table gardent le nom « dsh » (aucune migration).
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
import reprise_verify

DISPATCH = 'async_subprocess'
DETACHABLE = ('dsh', 'autoclaw', 'claude-code', 'remote-ssh')
JOB_DIR = 'dsh-jobs'
# Marge au-delà du délai du tour (contexte, empreintes, écritures) : passé ce point
# le runner est tenu pour perdu même si son PID répond (réutilisation de PID).
GRACE_SECONDS = 120
ADMISSION_WAIT = 30
# Claude et AutoClaw reconstruisent l'environnement de leur CLI ; le runner n'a besoin que de ceci.
RUNNER_ENV = ('HOME', 'USER', 'LOGNAME', 'PATH', 'TMPDIR', 'LANG', 'LC_ALL', 'SSL_CERT_FILE', 'SSL_CERT_DIR')
SCHEMA = '''CREATE TABLE IF NOT EXISTS dsh_jobs(
    scope TEXT, request_key TEXT, status TEXT NOT NULL, pid INTEGER,
    started_at REAL, deadline_at REAL, finished_at REAL, result_json TEXT,
    thread_id TEXT, overlay_digest TEXT, event_id INTEGER, expert_scope TEXT,
    backend TEXT, PRIMARY KEY(scope,request_key))'''


def _columns(db):
    return {row[1] for row in db.execute('PRAGMA table_info(dsh_jobs)')}


def setup(db):
    db.execute(SCHEMA)
    if 'backend' not in _columns(db):  # ajout seul ; NULL = ligne antérieure, donc dsh
        try:
            db.execute('ALTER TABLE dsh_jobs ADD COLUMN backend TEXT')
        except sqlite3.OperationalError:
            if 'backend' not in _columns(db):  # sinon posée par un pont concurrent
                raise
    import delegation_stream
    delegation_stream.install(db)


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


def unavailable(result, level, reason):
    return dict(result, verify={'status': 'unavailable', 'level': level, 'reason': reason})


def attach_verify(result, state, root, level, *, allowed=True, issue=None, harness=None, harness_source=None):
    """Option verify de reprise_delegate : commande déclarée du projet (reprise_verify), jamais
    fournie par le modèle. Ne lève pas : le résultat du tour, déjà exécuté, est toujours rendu."""
    try:
        if not allowed:
            return unavailable(result, level, 'Outil reprise_verify non exposé par cette intégration.')
        args = {'level': level} if issue is None else {'level': level, 'issue': issue}
        answer = reprise_verify.submit(state, root, args, harness=harness, harness_source=harness_source)
        key = answer.get('request_key')
        if key is None:
            return unavailable(result, level, answer.get('reason') or str(answer.get('status')))
        verify = {'status': answer['status'], 'level': level, 'request_key': key}
        verdict = answer.get('verdict')
        if verdict:  # résumé borné : le verdict complet se lit par wait_result
            compact = {name: verdict[name] for name in
                       ('status', 'level', 'partial', 'cached', 'imputation', 'preexisting_failures', 'reason')
                       if verdict.get(name) is not None}
            for name in ('regressions', 'failed_tests'):
                if verdict.get(name):
                    compact[name] = [str(test)[:160] for test in verdict[name][:5]]
            verify['verdict'] = compact
        else:
            verify['next_call'] = {'tool': 'wait_result', 'request_key': key}
        return dict(result, verify=verify, verify_request_key=key)
    except reprise_verify.VerifyRefused as error:
        return unavailable(result, level, reprise_verify.redact(str(error))[:200])
    except Exception as error:  # type seul : ni chemin privé ni secret
        return unavailable(result, level, 'Vérification impossible (%s).' % type(error).__name__)


def _runner_environment(payload):
    chain = payload.get('call_chain')
    if payload.get('backend', 'dsh') == 'dsh':
        import dsh_expert
        return dsh_expert.child_environment(call_chain=chain)
    env = {key: os.environ[key] for key in RUNNER_ENV if key in os.environ}
    if chain:
        env['REPRISE_CALL_CHAIN'] = ','.join(chain)  # #661 : la chaîne suit le runner
    return env


def spawn(db, state, payload):
    """Enregistre le job et lance le runner ; retourne son PID. OSError : rien n'a été lancé."""
    folder = Path(state) / JOB_DIR
    filesystem_guards.refuse_symlink_chain(folder, stop_at=Path(state))
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / (uuid.uuid4().hex + '.json')
    scope, key, now = payload['root'], payload['request_key'], time.time()
    filesystem_guards.atomic_write_0600(path, json.dumps(payload, ensure_ascii=False).encode('utf-8'))
    extra = 0
    if payload.get('backend', 'dsh') == 'dsh':
        import dsh_expert
        extra = dsh_expert.MAX_VERIFY_WAIT  # attente des tests, hors délai du tour
    try:
        with db:
            db.execute('INSERT OR REPLACE INTO dsh_jobs(scope,request_key,status,started_at,deadline_at,'
                       'thread_id,event_id,expert_scope,backend) VALUES (?,?,?,?,?,?,?,?,?)',
                       (scope, key, 'running', now, now + payload['timeout'] + extra + GRACE_SECONDS,
                        payload['thread_id'], payload['event_id'], payload['expert_scope'],
                        payload.get('backend', 'dsh')))
        process = subprocess.Popen(
            [sys.executable, '-E', '-s', '-B', str(Path(__file__).resolve()), str(path)],
            cwd=scope, env=_runner_environment(payload), stdin=subprocess.DEVNULL,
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
    result, backend = json.loads(row['result_json']), row['backend'] or 'dsh'
    import routing_events
    if row['event_id'] is not None:
        routing_events.finalize(db, row['event_id'], str(result.get('status') or 'unknown'))
    try:  # observation d'un refus (veto refus-recent) ; jamais de repli ici
        import expert_router
        if expert_router.is_trigger(result):
            routing_events.record_refusal(db, backend, str(result.get('status')))
    except Exception:
        pass
    with db:
        db.execute('DELETE FROM expert_active_turns WHERE backend=? AND request_key=?', (backend, key))
    Store(db, scope).finish(key, result)


def settle(db_path, scope, key):
    """Clôt un job dont le runner ne publiera plus : mort sans résultat, ou mort avant publication."""
    db = _connect(db_path)
    try:
        row = _job(db, scope, key)
        if row is None or _alive(row):
            return
        if row['status'] == 'running':
            backend = row['backend'] or 'dsh'
            lost = {'status': 'indeterminate', 'backend': backend, 'automatic_fallback': False,
                    'resumable': False, 'dispatch': DISPATCH, 'runner_lost': True,
                    'reason': 'Runner %s disparu sans résultat terminal ; le tour a pu être exécuté. '
                              'Aucune relance automatique.' % backend}
            source = ((_receipt(db, scope, key) or (None, None))[1] or {}).get('review_source') or {}
            if 'worktree_created' in source:
                import review_worktree
                review_worktree.release(source)
                lost['review_source'] = source
            with db:  # compare-and-set : un résultat écrit entre-temps gagne
                db.execute("UPDATE dsh_jobs SET status='lost',result_json=?,finished_at=?"
                           " WHERE scope=? AND request_key=? AND status='running'",
                           (json.dumps(lost, ensure_ascii=False), time.time(), scope, key))
        _publish(db, scope, key)
    finally:
        db.close()


def settle_all(db_path):
    """Avant une admission détachable : libère les créneaux des runners disparus.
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


def run_turn(db, payload, *, on_stream=None, on_turn=None):
    """Exécute le tour et mémorise sa session : seul chemin des backends DETACHABLE, que le pont
    attende la réponse ou que le runner détaché la publie."""
    backend = payload.get('backend', 'dsh')
    root, question, thread_id = payload['root'], payload['question'], payload['thread_id']
    program, route = payload['program'], payload['route']
    extra = {'evidence': payload['review']['text']} if payload.get('review') else {}
    if payload.get('worker'):  # #315 : implémentation ; le runner tient le verrou du worktree
        import claude_worker
        return claude_worker.delegate(db, payload['expert_scope'], program, root, question, route=route,
                                      token_file=payload['token_file'],
                                      subscription_only=payload['subscription_only'], on_turn=on_turn,
                                      **payload['worker'])
    review_info = payload.get('review') or {}
    snap, snap_note = None, None
    review_src = review_info.get('source') or {}
    review_wt = (review_info.get('worktree')
                 if 'issue' in review_src and 'merge_base' in review_src and review_src.get('files', 0) > 0
                 else None)
    has_review_wt = bool(review_wt and thread_id is None and Path(review_wt).is_dir())
    if backend in ('claude-code', 'dsh') and has_review_wt:
        import reprise_verify
        import review_snapshot
        try:
            snap = review_snapshot.create(payload['state'], review_wt)
        except (reprise_verify.VerifyRefused, OSError, subprocess.SubprocessError) as error:
            snap_note = {'mode': 'none', 'fallback_reason': str(error) if isinstance(error, reprise_verify.VerifyRefused)
                         else type(error).__name__}
    try:
        def _evidence(in_wt):
            if not review_info:
                return extra
            text = review_info.get('text_in_worktree') if in_wt else None
            return {'evidence': text if text is not None else review_info['text']}
        if backend == 'claude-code':
            import claude_expert
            ro_root = snap['tree'] if snap is not None else None
            result = claude_expert.review(program, root, question, paths=payload['paths'], thread_id=thread_id,
                                          subscription_only=payload['subscription_only'],
                                          timeout=payload['timeout'], read_only_root=ro_root,
                                          **_evidence(snap is not None), **route)
        elif backend == 'autoclaw':
            import autoclaw_expert
            use_wt = has_review_wt
            result = autoclaw_expert.review(program, root, question, route=route, home=payload['home'],
                                            state=payload['state'], thread_id=thread_id,
                                            paths_=payload['paths'], timeout=payload['timeout'],
                                            on_stream=on_stream,
                                            workdir=review_wt if use_wt else None, **_evidence(use_wt))
        elif backend == 'remote-ssh':
            import remote_agent
            result = remote_agent.review(route['machine'], root, question, state=payload['state'],
                                         paths=payload['paths'], timeout=payload['timeout'], **extra)
        elif backend == 'dsh':
            import dsh_expert
            result = dsh_expert.review(program, root, question, route=route, profile=payload['profile'],
                                       state=payload['state'], thread_id=thread_id, paths=payload['paths'],
                                       timeout=payload['timeout'], call_chain=payload.get('call_chain'),
                                       tools=payload.get('tools'), on_stream=on_stream,
                                       workdir=snap['tree'] if snap is not None else None,
                                       **_evidence(snap is not None))
        else:
            raise ValueError('Backend non détachable')
    finally:
        if snap is not None:
            import review_snapshot
            review_snapshot.cleanup(snap)
    if snap is not None:
        result['snapshot'] = review_snapshot.summary(snap)
    elif snap_note is not None:
        result['snapshot'] = snap_note
    # Un tour dsh coupé au délai garde sa session : sa route est mémorisée pour reprise_followup.
    kept = ('finished', 'timed_out') if backend == 'dsh' else ('finished',)
    if result.get('status') in kept and result.get('resumable') is True and result.get('thread_id'):
        owner = (payload['expert_scope'], result['thread_id'], program)
        if backend == 'claude-code':
            table, row = 'claude_expert_routes', owner + (result['model'], route['effort'])
        elif backend == 'autoclaw':
            table, row = 'autoclaw_expert_routes', owner + (
                payload['home'], root, route['provider'], route['model'], result.get('config_digest'))
        else:
            table, row = 'dsh_expert_routes', owner + (
                payload['profile'], route['provider'], route['model'], route.get('effort'),
                result.get('overlay_digest'))
        with db:
            db.execute('INSERT OR REPLACE INTO %s VALUES (%s)' % (table, ','.join('?' * len(row))), row)
    return result


def _execute(db, payload):
    """Le tour, avec les garanties du chemin synchrone (route possédée, entrées, patch)."""
    import patch_check
    root, review = payload['root'], payload.get('review')
    writer = None
    if not payload.get('worker'):
        import delegation_stream
        writer = delegation_stream.StreamWriter(db, root, payload['request_key'])
    result = run_turn(db, payload, on_stream=writer.append if writer else None)
    if writer:
        writer.finish(result.get('status') or 'finished')
    if review and 'issue' in review['source']:  # #675 : la réponse vaut pour la version relue, nommée dans review_source
        import review_worktree
        source = review['source']
        if review_worktree.changed(review, payload['state'], root, review['paths']):
            source = dict(source, changed_during_review=True)
        result, root, changed = dict(result, review_source=source), review['worktree'], False
    else:
        try:
            changed = payload['evidence'] != file_evidence(root, review['paths'] if review else payload['paths'])
        except (ValueError, OSError):
            changed = True
        if review:  # #682 : dossiers de `paths`, sans issue
            result = dict(result, review_source=review['source'])
    if changed and payload['mode'] == 'implementation':
        result = dict(result, project_files_changed=True)
    elif changed:
        result = dict(result, status='needs_review', original_status=result.get('status'),
                      original_reason=result.get('reason'), input_changed=True,
                      reason='Input files changed during delegation; result requires reconciliation.')
    verdict = patch_check.check(root, patch_check.response_text(result.get('response')), payload['baseline'])
    if verdict is not None:
        result = dict(result, patch_check=verdict)
    return result


def _store_result(db, scope, key, result):
    """Persiste le résultat du job, jeton loopback masqué."""
    encoded = json.dumps(result, ensure_ascii=False)
    import checkpoint_completions
    token = os.environ.get(checkpoint_completions.TOKEN_ENV)
    if token:
        encoded = encoded.replace(token, '<redacted>')
    with db:
        db.execute("UPDATE dsh_jobs SET status='done',result_json=?,finished_at=?,thread_id=?,"
                   'overlay_digest=? WHERE scope=? AND request_key=?',
                   (encoded, time.time(), result.get('thread_id'), result.get('overlay_digest'), scope, key))


def _terminate(signum, frame):
    raise SystemExit(128 + signum)  # déroule les finally : le groupe du CLI est tué


def main(argv):
    path = Path(argv[0])
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    finally:
        path.unlink(missing_ok=True)
    signal.signal(signal.SIGTERM, _terminate)
    scope, key, backend = payload['root'], payload['request_key'], payload.get('backend', 'dsh')
    db = _connect(payload['db_path'])
    try:
        with db:
            db.execute('UPDATE dsh_jobs SET pid=? WHERE scope=? AND request_key=?', (os.getpid(), scope, key))
        try:
            result = _execute(db, payload)
        except BaseException as error:  # type seul : ni trace ni prompt persistés
            result = {'status': 'needs_review', 'resumable': False,
                      'reason': 'Runner %s interrompu (%s) ; aucune relance automatique.'
                                % (backend, type(error).__name__)}
        source = (payload.get('review') or {}).get('source') or {}
        if result.get('status') != 'finished' and 'issue' in source:
            import review_worktree
            result.setdefault('review_source', dict(source))
            review_worktree.release(result['review_source'])
        result = dict(result, backend=backend, automatic_fallback=False, dispatch=DISPATCH, request_key=key)
        level = payload.get('verify')
        if level and result.get('status') == 'finished':
            # Le tour payé est d'abord persisté : une vérification interrompue ne le perd pas.
            _store_result(db, scope, key, unavailable(result, level, 'Runner interrompu pendant la vérification.'))
            result = attach_verify(result, payload['state'], scope, level, allowed=payload['verify_allowed'],
                                   issue=(payload.get('worker') or
                                          (payload.get('review') or {}).get('source') or {}).get('issue'),
                                   harness=payload.get('harness'), harness_source=payload.get('harness_source'))
        _store_result(db, scope, key, result)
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
