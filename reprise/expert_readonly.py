"""Read-only observation, wait_result and listing helpers extracted from expert_mcp."""
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import threading
import time

import antigravity_expert
import autoclaw_expert
import backend_registry
import chatgpt_quick
import delegation_notifications
from delegation_store import receipt_view, resumable_cut, validate_key, validate_lookup
from desktop_task_store import TaskStore
import dsh_expert
import dsh_jobs
from expert_schemas import (
    BACKEND_MODELS,
    DesktopRegistryUnavailable,
    FULL_RESULT_LIMIT,
    MODES,
    TRANSPORT_LIMIT,
    bounded_content,
    tool_content,
    workspace_writes,
)
import autoclaw_app
import remote_agent
import reprise_verify
import review_worktree

MAX_RESULT_WAITS = 16
DEFAULT_WAIT_SECONDS = 150  # reste sous les timeouts clients MCP de 180 s
MAX_RESULT_SECONDS = 600


def stream_arguments(args):
    import delegation_stream
    if not isinstance(args, dict):
        raise ValueError('reprise_stream expects an object: request_key (required)')
    unknown = args.keys() - {'request_key', 'after_seq', 'limit', 'wait_seconds'}
    if unknown:
        raise ValueError('Unknown reprise_stream arguments: ' + ', '.join(sorted(unknown)))
    validate_key(args.get('request_key'))
    after_seq = args.get('after_seq', 0)
    limit = args.get('limit', delegation_stream.DEFAULT_READ_LIMIT)
    wait_seconds = args.get('wait_seconds', 0.0)
    if type(after_seq) is not int or after_seq < 0:
        raise ValueError('after_seq must be a non-negative integer')
    if type(limit) is not int or not (1 <= limit <= delegation_stream.MAX_READ_LIMIT):
        raise ValueError('limit must be an integer in [1, %d]' % delegation_stream.MAX_READ_LIMIT)
    if (isinstance(wait_seconds, bool) or not isinstance(wait_seconds, (int, float))
            or not (0.0 <= wait_seconds <= delegation_stream.MAX_WAIT_SECONDS)):
        raise ValueError('wait_seconds must be a finite number in [0, %d]' % int(delegation_stream.MAX_WAIT_SECONDS))
    return args['request_key'], after_seq, limit, float(wait_seconds)


def _close_bridge_databases(desktop_tasks, db, chatgpt_tasks=None, metaai_tasks=None):
    """Module-level finalizer helper (must not capture self)."""
    if desktop_tasks is not None:
        TaskStore._safe_close(desktop_tasks.db)
    if chatgpt_tasks is not None:
        TaskStore._safe_close(chatgpt_tasks.db)
    if metaai_tasks is not None:
        try:
            metaai_tasks._conn.close()
        except sqlite3.Error:
            pass
    TaskStore._safe_close(db)


WAIT_ARGUMENTS = ('request_key', 'wait_seconds')


def ignored_wait_arguments(args):
    """#682 : noms (bornés, jamais les valeurs) des arguments que wait_result n'utilise pas."""
    return [str(name)[:40] for name in sorted(args.keys() - set(WAIT_ARGUMENTS))[:10]]


def wait_arguments(args):
    if not isinstance(args, dict):
        raise ValueError('wait_result expects an object: request_key (required), wait_seconds (optional)')
    if 'request_key' not in args:
        raise ValueError('wait_result requires request_key; wait_seconds is optional. Received: '
                         + (', '.join(ignored_wait_arguments(args) + [k for k in args if k in WAIT_ARGUMENTS])
                            or 'no argument'))
    validate_key(args.get('request_key'))
    seconds = args.get('wait_seconds', DEFAULT_WAIT_SECONDS)
    if (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
            or not 0 < seconds <= MAX_RESULT_SECONDS):
        raise ValueError('wait_seconds must be a finite number in (0, 600]')
    return args['request_key'], float(seconds)


def _ledger_result(db_path, scope, key):
    import sqlite_wal_kit
    validate_key(key)
    try:
        db = sqlite_wal_kit.open_read_only(db_path, timeout=0, autocommit=True)
    except sqlite3.Error:
        return None
    try:
        row = db.execute('SELECT result FROM delegation_requests WHERE scope=? AND request_key=?',
                         (scope, key)).fetchone()
    except sqlite3.Error:
        return None
    finally:
        db.close()
    if not row or not row[0]:
        return None
    try:
        result = json.loads(row[0])
    except ValueError:
        return None
    return result if isinstance(result, dict) else None


def _ledger_backend(db_path, scope, key):
    backend = (_ledger_result(db_path, scope, key) or {}).get('backend')
    return backend if isinstance(backend, str) else None


def _ledger_review(ledger, key):
    if ledger is None:
        return None
    result = _ledger_result(ledger[0], ledger[1], key)
    if not result:
        return None
    if result.get('status') == 'needs_review':
        reason = result.get('reason')
        return 'needs_review', {
            'state': 'needs_review', 'next_action': 'reprise_requests',
            'reason': reason if isinstance(reason, str) else 'needs_review',
            'output_complete': result.get('output_complete') is True,
        }
    response = result.get('response')
    if (result.get('status') == 'finished' and result.get('admission_only') is False
            and isinstance(response, str) and response):
        manifest, _ = receipt_view({'result': result})
        return 'finished', {
            'state': 'recorded', 'next_action': 'reprise_requests',
            'total_length': manifest['total_length'],
            'result_sha256': manifest['result_sha256'],
            'output_complete': result.get('output_complete') is True,
        }
    return None


def wait_status(key, status, backend='claude-desktop', **fields):
    return {'status': status, 'request_key': key, 'backend': backend,
            'completed': status == 'finished', 'idle': status != 'finished',
            'next_action': 'get_result' if status == 'finished' else 'reconcile',
            **fields}


def wait_for_result(state, root, args, cancel=None, backend='claude-desktop', ledger=None, task_store_cls=TaskStore):
    key, seconds = wait_arguments(args)
    ledger = ledger if backend == 'chatgpt' else None
    cancel = cancel if cancel is not None else threading.Event()
    started = time.monotonic()
    deadline = started + seconds
    delay = 0.25
    reader = None
    try:
        if cancel.is_set():
            return None
        review = _ledger_review(ledger, key)
        if review is not None:
            return wait_status(key, review[0], backend=backend, **review[1])
        reader = task_store_cls.open_reader(state, root)
        while not cancel.is_set():
            review = _ledger_review(ledger, key)
            if review is not None:
                return wait_status(key, review[0], backend=backend, **review[1])
            snapshot = reader.observe_result(key)
            if snapshot is None:
                return wait_status(key, 'not_found', backend=backend)
            if snapshot['completed']:
                manifest, _ = receipt_view(snapshot)
                return wait_status(key, 'finished', backend=backend, state='recorded',
                                   result_sha256=manifest['result_sha256'])
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return wait_status(key, 'timeout', backend=backend, state='pending',
                                   waited_seconds=time.monotonic() - started)
            cancel.wait(min(delay, remaining))
            delay = min(1.0, delay * 2)
        return None
    except (sqlite3.Error, OSError) as exc:
        raise DesktopRegistryUnavailable('Desktop registry unavailable') from exc
    finally:
        if reader is not None:
            reader.close()


def wait_content(result, ident):
    content = bounded_content(result, ident)
    content['isError'] = False
    return content


def _deferred_task(bridge, backend, task_id):
    """Tâche d'une file à réponse différée ; None si absente, False si le canal est indisponible."""
    try:
        if backend == autoclaw_app.BACKEND:
            tasks = autoclaw_app.store()
            try:
                return tasks.get(task_id)
            finally:
                tasks.close()
        if bridge.metaai_tasks is None and not bridge._retry_task_store('metaai'):
            return False
        return bridge.metaai_tasks.get(task_id)
    except (sqlite3.Error, OSError):
        return None


def metaai_wait_result(bridge, args, cancel=None, backend='metaai'):
    key = args.get('request_key')
    validate_key(key)
    _, seconds = wait_arguments(args)
    cancel = cancel if cancel is not None else threading.Event()
    admission = _ledger_result(bridge.db_path, str(bridge.root), key) or {}
    task_id = admission.get('task_id')
    baseline = admission.get('patch_baseline')
    if not isinstance(task_id, str) or not task_id:
        return wait_status(key, 'not_found', backend=backend)
    started = time.monotonic()
    deadline = started + seconds
    delay = 0.25
    while not cancel.is_set():
        task = _deferred_task(bridge, backend, task_id)
        if task is False:
            return wait_status(key, 'timeout', backend=backend, state='channel_unavailable',
                               waited_seconds=time.monotonic() - started)
        if task is not None and task.get('status') in ('answered', 'failed'):
            try:
                result = json.loads(task['result']) if task.get('result') else {}
            except ValueError:
                result = {'raw': task.get('result')}
            text = json.dumps(result, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
            digest = hashlib.sha256(text.encode('utf-8')).hexdigest()
            task_status = task['status']
            out_status = 'finished' if task_status == 'answered' else 'failed'
            out_state = 'recorded' if task_status == 'answered' else 'failed'
            payload = bridge._with_patch_check(
                wait_status(key, out_status, backend=backend, state=out_state,
                            result_sha256=digest, task_id=task_id,
                            task_status=task_status, result=result),
                result, baseline)
            envelope = {'jsonrpc': '2.0', 'id': 'x' * 254, 'result': tool_content(payload)}
            if len(json.dumps(envelope, ensure_ascii=False)) <= TRANSPORT_LIMIT:
                return payload
            return wait_status(
                key, out_status, backend=backend, state=out_state,
                result_sha256=digest, task_id=task_id, task_status=task_status,
                total_length=len(text), truncated=True, next_action='reprise_requests',
                return_mode_effective='receipt',
                reason='Result exceeds transport limit; read with reprise_requests view=page or view=full.')
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return wait_status(key, 'timeout', backend=backend, state='pending',
                               waited_seconds=time.monotonic() - started,
                               **({'task_status': task['status'], 'last_visit': autoclaw_app.last_visit()}
                                  if task and backend == autoclaw_app.BACKEND else {}))
        cancel.wait(min(delay, remaining))
        delay = min(1.0, delay * 2)
    return None


def task_snapshot(bridge, key, backend='claude-desktop', task_store_cls=TaskStore):
    state = bridge.desktop_state if backend != 'chatgpt' else bridge.chatgpt_state
    reader = None
    try:
        reader = task_store_cls.open_reader(state, bridge.root)
        return reader.observe_result(key)
    except (sqlite3.Error, OSError) as exc:
        raise DesktopRegistryUnavailable('Desktop registry unavailable') from exc
    finally:
        if reader is not None:
            reader.close()


def _read_job(db_path, scope, key):
    import sqlite_wal_kit
    validate_key(key)
    try:
        db = sqlite_wal_kit.open_read_only(db_path, timeout=2, autocommit=True)
    except sqlite3.Error:
        return None
    try:
        return dsh_jobs.job(db, scope, key)
    except sqlite3.Error:
        return None
    finally:
        db.close()


def has_dsh_job(db_path, scope, key):
    return _read_job(db_path, scope, key) is not None


def _job_backend(db_path, scope, key):
    """Avant le reçu d'admission, seul le job nomme le backend."""
    return (_read_job(db_path, scope, key) or {}).get('backend') or 'dsh'


def dsh_wait_result(bridge, args, cancel=None):
    """#646 : attend le reçu terminal d'un tour détaché ; connexions propres (thread worker)."""
    key, seconds = wait_arguments(args)
    cancel = cancel if cancel is not None else threading.Event()
    started = time.monotonic()
    deadline = started + seconds
    delay = 0.25
    while not cancel.is_set():
        try:
            dsh_jobs.settle(bridge.db_path, str(bridge.root), key)
        except sqlite3.OperationalError:
            pass  # base occupée : nouvel essai au tour suivant
        result = _ledger_result(bridge.db_path, str(bridge.root), key)
        if result is not None and result.get('status') != 'admitted':
            return _dsh_terminal(key, result)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            backend = (result or {}).get('backend') or _job_backend(bridge.db_path, str(bridge.root), key)
            return wait_status(key, 'timeout', backend=backend, state='pending',
                               waited_seconds=time.monotonic() - started) | {'next_action': 'wait_result'}
        cancel.wait(min(delay, remaining))
        delay = min(1.0, delay * 2)
    return None


def _dsh_terminal(key, result):
    manifest, text = receipt_view({'result': result})
    status, backend = result.get('status'), result.get('backend') or 'dsh'
    cut = resumable_cut(result)
    state = ('indeterminate' if status in ('indeterminate', 'failed', 'timed_out', 'needs_review') and not cut
             else 'recorded')
    following = {'next_action': 'reprise_followup' if cut else 'reprise_requests'}
    common = {'result_sha256': manifest['result_sha256'], 'thread_id': result.get('thread_id'), 'state': state}
    common.update({k: result[k] for k in ('verify', 'verify_request_key') if k in result})
    if cut:
        common['resumable'] = True
    extra = {k: result[k] for k in ('response', 'partial_response', 'partial_truncated', 'resumable', 'reason',
                                    'error', 'patch_check', 'review_source') if k in result}
    if result.get('mode') == 'implementation':  # ce que l'appelant doit relire : worktree, fichiers, tests
        extra.update({k: result[k] for k in ('mode', 'issue', 'workdir', 'files', 'unsaved', 'tests', 'untrusted')
                      if k in result})
    payload = wait_status(key, status, backend=backend, **(common | extra)) | following
    envelope = {'jsonrpc': '2.0', 'id': 'x' * 254, 'result': tool_content(payload)}
    if len(json.dumps(envelope, ensure_ascii=False)) <= TRANSPORT_LIMIT:
        return payload
    return wait_status(key, status, backend=backend, **common) | following | {
        'total_length': len(text), 'truncated': True,
        'return_mode_effective': 'receipt',
        'reason': 'Result exceeds transport limit; read with reprise_requests view=page or view=full.'}


def metaai_snapshot(bridge, key, previous, backend='metaai'):
    task_id = previous.get('task_id')
    if not isinstance(task_id, str) or not task_id:
        return None
    task = _deferred_task(bridge, backend, task_id)
    if not task or task.get('status') not in ('answered', 'failed'):
        return None
    try:
        result_obj = json.loads(task['result']) if task.get('result') else {}
    except ValueError:
        result_obj = {'raw': task.get('result')}
    answered = task['status'] == 'answered'
    return {
        'status': 'finished' if answered else 'failed',
        'request_key': key,
        'state': 'recorded' if answered else 'failed',
        'next_action': 'collect',
        'completed': True,
        'task_id': task_id,
        'task_status': task['status'],
        'result': result_obj,
    }


def lookup_requests(bridge, args):
    view = validate_lookup(args)
    key = args.get('request_key')
    if key is None:
        return bridge.requests.lookup(args)
    db = getattr(bridge, 'db', None)
    detached = db is not None and dsh_jobs.job(db, str(bridge.root), key) is not None
    if detached:  # #646 : runner disparu clos avant lecture
        dsh_jobs.settle(bridge.db_path, str(bridge.root), key)
    historic = bridge.requests.lookup({'request_key': key})
    if detached and view == 'receipt' and historic.get('state') == 'running' \
            and not args.get('acknowledge', False):
        return bridge.requests.lookup(args) | {'next_action': 'wait_result',
                                               'next_call': {'tool': 'wait_result', 'request_key': key}}
    previous = historic.get('result') or {}
    backend = previous.get('backend')
    if backend not in ('claude-desktop', 'chatgpt', 'metaai', autoclaw_app.BACKEND) or not previous.get('admission_only'):
        return bridge.requests.lookup(args)
    if backend in ('metaai', autoclaw_app.BACKEND):
        snapshot = bridge._metaai_snapshot(key, previous, backend)
        if snapshot is None:
            if args.get('acknowledge', False):
                raise ValueError('cannot_acknowledge: state=running, permitted=wait_result')
            found = bridge.requests.lookup(args)
            if view == 'receipt' and previous.get('status') == 'admitted':  # #682
                found.update(next_action='wait_result', next_call={'tool': 'wait_result', 'request_key': key})
            return found
        if args.get('acknowledge', False):
            if snapshot['state'] != 'recorded':
                raise ValueError(f"cannot_acknowledge: state={snapshot['state']}, permitted=none")
            historic = bridge.requests.lookup({'request_key': key, 'acknowledge': True})
        snapshot['acknowledged'] = bool(historic.get('acknowledged', False))
        result_obj = snapshot['result']
        response = result_obj.get('reponse') if isinstance(result_obj, dict) else None
        patch_source = response if isinstance(response, str) else result_obj
        source = 'metaai_tasks' if backend == 'metaai' else 'autoclaw_app_tasks'
    else:
        snapshot = bridge._task_snapshot(key, backend)
        if snapshot is None or not snapshot['completed']:
            return bridge.requests.lookup(args)
        if args.get('acknowledge', False):
            raise ValueError('Acknowledge the result with get_result on its connector')
        response = snapshot['result'].get('answer')
        patch_source = response
        source = 'desktop_tasks' if backend == 'claude-desktop' else 'chatgpt_tasks'
    manifest, text = receipt_view(snapshot)
    provenance, _ = receipt_view(historic)
    extra = {'backend': backend, 'source': source,
             'delegation_receipt': provenance, 'completed': True,
             'next_action': 'get_result'}
    if backend in ('metaai', autoclaw_app.BACKEND):
        extra.update(task_id=snapshot['task_id'], task_status=snapshot['task_status'])
    if view in ('full', 'receipt'):
        extra = bridge._with_patch_check(extra, patch_source, previous.get('patch_baseline'))
    if view == 'full':
        payload = dict(snapshot, **extra, delegation_admission=historic)
        if isinstance(payload.get('result'), dict) and payload['result'].get('reponse') == response:
            payload['result'] = {k: v for k, v in payload['result'].items() if k != 'reponse'}
        payload['response'] = response
        return payload
    manifest.update(extra)
    if view == 'receipt':
        return manifest
    expected = args.get('result_sha256')
    if expected is not None and expected.lower() != manifest['result_sha256']:
        return dict(manifest, status='result_changed')
    offset, maximum = int(args.get('offset', 0)), int(args.get('max_chars', 6000))
    if offset > len(text):
        return dict(manifest, status='invalid_offset')
    fragment = text[offset:offset + maximum]
    end = offset + len(fragment)
    return dict(manifest, offset=offset, text=fragment,
                returned_length=len(fragment), has_more=end < len(text),
                next_offset=end if end < len(text) else None)


def notifications(bridge, args):
    if not isinstance(args, dict) or args.keys() - {'action', 'consumer_id', 'request_keys', 'event_ids', 'limit', 'timeout_ms'}:
        raise ValueError('Invalid notification arguments')
    action = args.get('action')
    if action not in ('read', 'wait', 'ack'):
        raise ValueError('Invalid notification action')
    if not isinstance(args.get('consumer_id'), str) or not args.get('consumer_id').strip():
        raise ValueError('Persist a nonempty consumer_id')
    request_keys = args.get('request_keys')
    if request_keys is not None and (
            not isinstance(request_keys, list) or not request_keys
            or len(request_keys) > delegation_notifications.MAX_BATCH
            or any(not isinstance(key, str) or not key.strip() or len(key) > 128 for key in request_keys)):
        raise ValueError('Bounded list of nonempty request_keys required')
    queue = delegation_notifications.Queue(bridge.db, bridge.requests.scope)
    if action == 'ack':
        return queue.ack(args.get('consumer_id'), args.get('event_ids'))
    if action == 'wait':
        timeout = args.get('timeout_ms')
        if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                                    or timeout < 0 or timeout > delegation_notifications.MAX_WAIT_SECONDS * 1000):
            raise ValueError('Bounded nonnegative timeout_ms required')
        return queue.wait(args.get('consumer_id'), timeout_ms=timeout, request_keys=request_keys)
    limit = args.get('limit')
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 1):
        raise ValueError('Positive integer limit required')
    return {'status': 'read', 'events': queue.read(args.get('consumer_id'), limit=limit, request_keys=request_keys)}


def ledger_wait_result(bridge, args, backend):
    """#820 : retourne l'état du registre pour un backend synchrone/non-Desktop (ex. codex)."""
    key, _ = wait_arguments(args)
    result = _ledger_result(bridge.db_path, str(bridge.root), key)
    if result is None:
        return wait_status(key, 'not_found', backend=backend)
    status = result.get('status') or 'recorded'
    resolved_backend = result.get('backend') or backend
    if status in ('running', 'admitted', 'awaiting_approval'):
        state = 'pending' if status == 'admitted' else status
        return wait_status(key, status, backend=resolved_backend, state=state, next_action='reprise_reconcile')
    return _dsh_terminal(key, dict(result, backend=resolved_backend))


def _clone_drift(root, ref='origin/dev', timeout=2):
    """#820 : dérive locale hors ligne du clone vis-à-vis de origin/dev (aucun fetch réseau)."""
    def _git(*cmd):
        done = subprocess.run(['git', '-C', str(root), *cmd], capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)
        return done.stdout.strip() if done.returncode == 0 else None
    try:
        branch = _git('rev-parse', '--abbrev-ref', 'HEAD')
        head = _git('rev-parse', '--short', 'HEAD')
        if not head:
            return None
        info = {'branch': branch, 'head': head, 'ref': ref}
        target = _git('rev-parse', '--short', ref)
        counts = _git('rev-list', '--left-right', '--count', f'HEAD...{ref}') if target else None
        if counts:
            parts = counts.split()
            if len(parts) == 2 and all(p.isdigit() for p in parts):
                ahead, behind = int(parts[0]), int(parts[1])
                info.update(ref_sha=target, ahead=ahead, behind=behind, drifted=behind > 0)
        return info
    except (OSError, subprocess.SubprocessError):
        return None


def backends_payload(bridge, apple_mod):
    catalog = bridge._codex_catalog()
    codex_entry = {
        'id': 'codex', 'configured': bool(bridge.program),
        'models': list(catalog['models']),
        'models_source': catalog['source'],
        'models_updated_at': catalog['updated_at'],
        'billing': 'ChatGPT quota',
        'modes': ['expertise', 'implementation'],
        'workspace_write_authorized': True,
        'implementation_scope': str(bridge.root),
        'kinds': list(MODES), 'levels': ['standard', 'deep'], 'writes': workspace_writes('codex'),
    }
    if catalog['error']:
        codex_entry['models_error'] = catalog['error']
    return {
        'status': 'finished', 'project_root': str(bridge.root),
        'workspace_git': _clone_drift(bridge.root),
        'automatic_fallback_enabled': bool(bridge.automatic_fallback_enabled),
        'verify': {'tool': 'reprise_verify', 'enabled': 'reprise_verify' in bridge.allowed_tools,
                   'levels': list(reprise_verify.LEVELS), 'result': 'wait_result',
                   'isolation': 'sandbox-exec', 'command_source': 'project registry'},
        # #675 : tout expert reçoit le diff d'un worktree d'issue et le contenu de paths.
        'review_material': {'issue': True, 'paths': True, 'max_bytes': {
            **{name: review_worktree.DEFAULT_BUDGET for name in backend_registry.HANDLER_BACKENDS}, **review_worktree.BUDGETS,
            'chatgpt': chatgpt_quick.chatgpt_desktop_pipe.MAX_PROMPT_CHARS - review_worktree.CHATGPT_RESERVE}},
        'result_transport': {
            'receipt': True, 'pagination': True, 'followup_receipt': True,
            'format': 'receipt-json-v1', 'transport_limit': TRANSPORT_LIMIT,
            'full_result_limit': FULL_RESULT_LIMIT},
        'streaming': _streaming_metadata(),
        'session_pool': bridge.session_pool.stats() if getattr(bridge, 'session_pool', None) is not None else None,
        'queues': _queue_metadata(bridge),
        'backends': [
            codex_entry,
            {'id': 'foundation-models', 'configured': apple_mod.configured(),
             'models': ['system'], 'availability': 'unknown', 'inference_verified': False,
             'billing': 'On-device model; no cloud API cost', 'on_device': True,
             'modes': ['expertise'], 'writes': workspace_writes('foundation-models'), 'resumable': False,
             'kinds': list(MODES), 'levels': ['standard'],
             'context': 'Explicit question and file snapshots only; no tools'},
            {'id': 'claude-code', 'configured': bool(bridge.claude_program),
             'models': list(BACKEND_MODELS['claude-code']),
             'executable_configured': bool(bridge.claude_program),
             'auth_verified': bridge._claude_auth_verified(),
             'billing': 'Claude subscription; native claude.ai auth verified without API keys (never auto-routed)',
             'quota_remaining': None, 'kinds': list(MODES), 'levels': ['standard', 'deep'],
             'writes': bool(bridge.claude_program and bridge.claude_workspace_write),
             'modes': ['expertise'] + (['implementation'] if bridge.claude_workspace_write else []),
             'context': 'Expertise: question and file snapshots, no tools. Implementation (issue required): '
                        'file tools in the issue worktree, reprise-gh save, no shell; Reprise runs targeted tests.'}
            | ({'reason': bridge.claude_program_error} if bridge.claude_program_error else {}),
            {'id': 'claude-desktop', 'configured': bool(bridge.desktop_values), 'models': [],
             'billing': 'Claude Desktop session; quota not reported',
             'kinds': list(MODES), 'levels': ['standard', 'deep'],
             'writes': workspace_writes('claude-desktop'),
             'task_return_supported': bridge.desktop_tasks is not None,
             'dispatch': 'dispatchOnQuickEntrySubmit (full turn, not a prefill)',
             'return_channel': 'MCP get_task/submit_result via durable TaskStore; completion only on validated submit_result',
             'context': 'Structured Quick Apply payload; images/files bounded; target chat routing'},
            {'id': 'ironclaw', 'configured': bridge._ironclaw_configured(), 'models': [],
             'reason': None if bridge._ironclaw_configured() else
             'Configuration IronClaw requise (--ironclaw-config : host, port, user, key).',
             'billing': 'Remote IronClaw runtime (paid) — moteur lu via ironclaw.engine()',
             'safety': backend_registry.safety('ironclaw'),
             'auto_route': False,
             'kinds': list(MODES), 'levels': ['standard', 'deep'],
             'writes': workspace_writes('ironclaw'),
             'context': 'Experimental CLI retained for audit; use explicit durable ironclaw-submit/poll/result commands.'},
            {'id': 'remote-ssh', 'configured': bool(remote_agent.machines()), 'models': [],
             'machines': remote_agent.machines(),
             'reason': None if remote_agent.machines() else 'Aucune machine configurée. '
             + remote_agent.HELP % remote_agent.CONFIG_ROOT,
             'billing': 'Class declared per machine sheet, returned as billing_class; explicit calls only',
             'auto_route': False, 'kinds': list(MODES), 'levels': ['standard', 'deep'],
             'writes': workspace_writes('remote-ssh'),
             'context': 'Agent of another machine over SSH: question, `paths` and diff on stdin, no project access, '
                        'no followup. `machine` names the sheet; the remote command comes from the sheet only.'},
            {'id': 'autoclaw-app', 'configured': autoclaw_app.last_visit() is not None, 'models': [],
             'reason': None if autoclaw_app.last_visit() else autoclaw_app.SETUP,
             'last_visit': autoclaw_app.last_visit(),
             'billing': 'Credit of the AutoClaw app account; not reported; explicit calls only',
             'auto_route': False, 'kinds': list(MODES), 'levels': ['standard', 'deep'],
             'writes': workspace_writes('autoclaw-app'), 'task_return_supported': True,
             'dispatch': 'queue read by the AutoClaw app itself, from its scheduled task',
             'return_channel': 'reprise_submit_answer, then wait_result',
             'context': 'Deferred answer: question, `paths` and diff wait for the next visit of the app. No project '
                        'access, no followup.'},
            {'id': 'chatgpt', 'configured': bridge.chatgpt_tasks is not None, 'models': [],
             'billing': 'Compte ChatGPT existant ; pas de fallback API payante',
             'kinds': ['expertise', 'review'], 'levels': ['standard', 'deep'],
             'writes': workspace_writes('chatgpt'), 'transport_verified': False, 'availability': 'unverified',
             'dispatch': 'holder_capture_sync', 'task_return_supported': False,
             'transport_limit': {'question_max_chars': chatgpt_quick.MAX_QUESTION_CHARS,
                                 'holder_prompt_max_chars': chatgpt_quick.chatgpt_desktop_pipe.MAX_PROMPT_CHARS,
                                 'reliable_insert_max_chars': None, 'measured': False,
                                 'todo': '#308 : borne d’insertion fiable non mesurée ; contenu markdown (tableaux, backticks) suspecté'},
             'context': 'Admission SQLite durable ; dispatch holder CDP profil dédié, retour = capture de réponse (WS fin de tour + lecture rendue ancrée)'},
            {'id': 'metaai', 'configured': bridge.metaai_tasks is not None, 'models': [],
             'billing': 'Meta AI session; quota not reported',
             'kinds': list(MODES), 'levels': ['standard', 'deep'],
             'writes': workspace_writes('metaai'),
             'task_return_supported': bridge.metaai_tasks is not None,
             'dispatch': 'enqueue + dispatch_write_inbox (pont fichiers, inbox JSON, outbox clé/valeur)',
             'return_channel': 'TaskStore Meta AI partagé ; answered via record_result du watcher metaaid',
             'availability': 'unverified',
             'context': 'Tâche asynchrone par pont fichiers (dossier partagé, plus de WebDAV depuis le 24/11 — issue #277) ; pas de session suiveuse (reprise_followup refusé). Réponse finale lue via wait_result.'},
            {'id': 'dsh', 'configured': bool(bridge.dsh_program), 'models': [],
             'profile': bridge.dsh_profile,
             'route_required': 'dsh_route {provider, model[, effort]} named on every explicit call; '
                               'automatic election serves only automatic_route (#310)',
             'automatic_route': backend_registry.auto_route('dsh'),
             'route_billing': backend_registry.route_billing_table('dsh'),
             'declared_effort_routes': sorted('%s/%s' % key for key, value in dsh_expert.DSH_ROUTES.items()
                                              if value['efforts']),
             'billing': 'per route (route_billing; undeclared route = unknown, admitted only when named)',
             'quota_remaining': None, 'auto_route': True, 'safety': backend_registry.safety('dsh'),
             'kinds': list(MODES), 'levels': ['standard', 'deep'], 'modes': ['expertise'],
             'writes': workspace_writes('dsh'),
             'context': 'DeepSeek Harness headless CLI, workspace-write permission preset and approval never; '
                        'profile web tools stay enabled; keys stay in the DSH store (never read by Reprise).'}
            | ({'reason': bridge.dsh_program_error} if bridge.dsh_program_error else
               {} if bridge.dsh_program else {'reason': 'Lanceur dsh non configuré (--dsh-program).'}),
            {'id': 'autoclaw', 'configured': bool(bridge.autoclaw_program), 'models': [],
             'program': bridge.autoclaw_program, 'home': bridge.autoclaw_home,
             'route_required': 'autoclaw_route {provider, model} named on every explicit call; *_auto refused; '
                               'automatic election serves only automatic_route (#310)',
             'automatic_route': backend_registry.auto_route('autoclaw'),
             'route_billing': backend_registry.route_billing_table('autoclaw'),
             'billing': 'per route (route_billing; undeclared route = unknown, admitted only when named)',
             'quota_remaining': None, 'auto_route': True, 'safety': backend_registry.safety('autoclaw'),
             'kinds': list(MODES), 'levels': ['standard', 'deep'], 'modes': ['expertise'],
             'writes': workspace_writes('autoclaw'),
             'pinned_version': {'app': autoclaw_expert.PINNED_APP_VERSION, 'zcode': autoclaw_expert.PINNED_ZCODE_VERSION},
             'context': 'AutoClaw v2 zcode headless (stream-json), --mode plan, write/shell/workflow tools disallowed; '
                        'web tools stay enabled; credentials stay in the Reprise AutoClaw home (never read by Reprise).'}
            | ({'reason': bridge.autoclaw_program_error} if bridge.autoclaw_program_error else
               {} if bridge.autoclaw_program else {'reason': 'AutoClaw2 non configuré (--autoclaw-program).'}),
            {'id': 'antigravity-app', 'configured': bool(bridge.antigravity_app), 'models': [],
             'app_path': bridge.antigravity_app,
             'billing': 'Antigravity.app OAuth (facturation unknown jusqu’à preuve quota GetUserStatus)',
             'privacy': backend_registry.privacy('antigravity-app'),
             'safety': backend_registry.safety('antigravity-app'),
             'kinds': list(MODES), 'levels': ['standard', 'deep'], 'modes': ['expertise'],
             'writes': workspace_writes('antigravity-app'),
             'context': 'Antigravity.app Google OAuth daemon + agentapi headless ; strictement séparé du CLI AI Studio.'}
            | ({'reason': bridge.antigravity_app_error} if bridge.antigravity_app_error else
               {} if bridge.antigravity_app else {'reason': 'Antigravity.app non configuré (--antigravity-app).'}),
            {'id': 'antigravity-cli', 'configured': bool(bridge.antigravity_cli_program),
             'models': [antigravity_expert.DEFAULT_CLI_MODEL],
             'default_route': {'model': antigravity_expert.DEFAULT_CLI_MODEL,
                               'effort': antigravity_expert.DEFAULT_CLI_EFFORT},
             'program': bridge.antigravity_cli_program, 'home': bridge.antigravity_cli_home,
             'billing': 'free (Google AI Studio GEMINI_API_KEY ; quota indépendant d’Antigravity.app)',
             'privacy': backend_registry.privacy('antigravity-cli'),
             'privacy_label': 'Gratuit · Non privé',
             'auto_route': False,
             'acp_supported': antigravity_expert.probe_acp(bridge.antigravity_cli_program)['acp_supported']
             if bridge.antigravity_cli_program else False,
             'safety': backend_registry.safety('antigravity-cli'),
             'kinds': list(MODES), 'levels': ['standard', 'deep'], 'modes': ['expertise'],
             'writes': workspace_writes('antigravity-cli'),
             'context': 'CLI agy headless isolé (HOME dédié : ni OAuth ni plugins globaux hérités) ; écrit et exécute dans '
                        'le seul dossier du projet (bac à sable, .git en lecture seule) ; non privé par défaut.'}
            | ({'reason': bridge.antigravity_cli_error} if bridge.antigravity_cli_error else
               {} if bridge.antigravity_cli_program else {'reason': 'CLI agy non configuré (--agy-program).'}),
        ],
        'automatic_fallback': False,
    }


def experts_list_payload(bridge, apple_mod, manifest_path):
    measured = {
        'codex': bool(bridge.program),
        'ironclaw': bridge._ironclaw_configured(),
        'remote-ssh': bool(remote_agent.machines()),
        'autoclaw-app': autoclaw_app.last_visit() is not None,
        'claude-code': bool(bridge.claude_program),
        'claude-desktop': bool(bridge.desktop_values),
        'foundation-models': apple_mod.configured(),
        'chatgpt': bridge.chatgpt_tasks is not None,
        'metaai': bridge.metaai_tasks is not None,
        'dsh': bool(bridge.dsh_program),
        'autoclaw': bool(bridge.autoclaw_program),
        'antigravity-app': bool(bridge.antigravity_app),
        'antigravity-cli': bool(bridge.antigravity_cli_program),
    }
    listed = [{
        'id': backend, 'enabled': entry['enabled'], 'capacity': entry['capacity'],
        'queue_depth': entry.get('queue_depth', 0),
        'queue_wait_seconds': entry.get('queue_wait_seconds', 30.0),
        'resumable': entry['resumable'], 'session': entry['session'],
        'handler': backend in backend_registry.HANDLER_BACKENDS,
        'safety': backend_registry.safety(backend),
        'measured_available': measured.get(backend, False),
        'availability': 'available' if measured.get(backend, False) else 'unavailable',
    } for backend, entry in bridge.experts.items()]
    return {
        'status': 'finished', 'automatic_fallback': False,
        'manifest_path': str(manifest_path),
        'manifest_loaded': bool(bridge.experts), 'backends': listed,
    }


def _streaming_metadata():
    import delegation_stream
    return {
        'tool': 'reprise_stream',
        'notifications': True,
        'max_chunk_chars': delegation_stream.MAX_CHUNK_CHARS,
        'max_stream_chunks': delegation_stream.MAX_STREAM_CHUNKS,
        'max_wait_seconds': int(delegation_stream.MAX_WAIT_SECONDS),
    }


def _queue_metadata(bridge):
    import expert_queue
    return expert_queue.snapshot(bridge.db, bridge.experts)
