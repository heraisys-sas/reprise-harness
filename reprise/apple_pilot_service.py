"""Opt-in JSONL host for the experimental local Apple pilot; no implicit inference."""
import argparse
import copy
import json
import queue
import sys
import threading
import time
from pathlib import Path

import identifiers
import apple_pilot
import apple_pilot_transport
import coordinator_recall
import coordinator_jobs
import coordinator_candidate
import coordinator_local
import orchestrator_memory
import orchestrator_memory_service

MAX_LINE = 65536
MAX_REQUESTS = 1000


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


def _uuid(value):
    return identifiers.canonical_uuid(value, 'invalid UUID')


class _Backend:
    def __init__(self, backend):
        self.backend = backend
        self.cleanup_unconfirmed = False

    def respond(self, messages, tools, deadline, cancelled):
        try:
            return self.backend.respond(messages, tools, deadline, cancelled)
        except apple_pilot_transport.TransportError as exc:
            if exc.code == 'cleanup_unconfirmed':
                self.cleanup_unconfirmed = True
            raise


class Service:
    """Single scoped session; the writer callback must be thread-safe."""
    def __init__(self, state, emit, *, memory_factory=orchestrator_memory.Memory,
                 backend_factory=apple_pilot_transport.LocalFM, jobs_factory=coordinator_jobs.Jobs, local_factory=coordinator_local.LocalExecution):
        self.state = Path(state)
        if not self.state.is_absolute():
            raise ValueError('absolute state path required')
        self.emit = emit
        self.memory_factory = memory_factory
        self.backend_factory = backend_factory
        self.jobs_factory = jobs_factory
        self.local_factory = local_factory
        self.local_plans = {}
        self.local_runs = {}
        self.lock = threading.Lock()
        self.ids = set()
        self.pilot = None
        self.worker = None
        self.cancel_event = None
        self.poisoned = False
        self.memory_project = None
        self.memory_service = None
        self.memory_worker = None
        self.memory_closing = False
        self.job_worker = None
        self.job_emitters = set()
        self.job_closing = False
        self.consent_binding = None

    def _reply(self, ident, status, **values):
        self.emit({'id': ident, 'status': status, **values})

    def handle(self, request):
        if not isinstance(request, dict):
            raise ValueError('invalid request')
        ident = _uuid(request.get('id'))
        with self.lock:
            if ident in self.ids or len(self.ids) >= MAX_REQUESTS:
                raise ValueError('duplicate id or request limit')
            self.ids.add(ident)
        op = request.get('op')
        keys = {
            'catalog': {'id', 'op'},
            'list_checkpoints': {'id', 'op', 'enabled', 'project_id', 'work_id'},
            'open': {'id', 'op', 'enabled', 'project_id', 'work_id', 'checkpoint_id', 'skill'},
            'turn': {'id', 'op', 'text'},
            'cancel': {'id', 'op'},
            'close': {'id', 'op'},
            'memory_bind': {'id', 'op', 'enabled', 'project_id'},
            'memory_call': {'id', 'op', 'request'},
            'job_candidate_extract': {'id', 'op', 'enabled', 'project_id', 'operation_id', 'work_id', 'run_id', 'expected_response_sha256'},
            'job_candidate_import': {'id', 'op', 'enabled', 'project_id', 'operation_id', 'work_id',
                'source_operation_id', 'source_run_id', 'expected_response_sha256', 'expected_candidate_sha256',
                'import_id', 'expected_revision', 'expected_proposal_sha256', 'operator_confirmed'},
            'job_clarification_review': {'id', 'op', 'enabled', 'project_id', 'operation_id', 'question_id',
                'action', 'reason', 'resolution_id', 'expected_revision'},
            'job_clarify': {'id', 'op', 'enabled', 'project_id', 'operation_id', 'question_id',
                'answer', 'resolved', 'resolution_id', 'expected_revision'},
            'job_consent_context': {'id', 'op', 'enabled', 'project_id', 'work_id'},
            'job_authorize_local': {'id', 'op', 'enabled', 'project_id', 'work_id', 'operation_id',
                'authorization_id', 'expected_revision', 'expected_proposal_sha256', 'expected_context_sha256'},
            'job_local_plan': {'id', 'op', 'enabled', 'project_id', 'operation_id', 'max_seconds'},
            'job_local_start': {'id', 'op', 'enabled', 'project_id', 'operation_id', 'run_id', 'expected_revision', 'expected_manifest_sha256'},
            'job_local_stop': {'id', 'op', 'enabled', 'project_id', 'operation_id', 'run_id'},
            'job_authorize': {'id', 'op', 'enabled', 'project_id', 'work_id', 'operation_id',
                'authorization_id', 'expected_revision', 'expected_proposal_sha256', 'expected_context_sha256'},
            'job_prepare': {'id', 'op', 'enabled', 'project_id', 'operation_id', 'proposal'},
            'memory_unified_search': {'id', 'op', 'enabled', 'project_id', 'query', 'authoritative_only', 'limit'},
            'job_memory_search': {'id', 'op', 'enabled', 'project_id', 'operation_id', 'work_id', 'query', 'project_offset', 'work_offset'},
            'job_memory_fact': {'id', 'op', 'enabled', 'project_id', 'operation_id', 'work_id', 'fact_ref'},
            'job_memory_preview_v2': {'id', 'op', 'enabled', 'project_id', 'operation_id', 'work_id', 'fact_refs'},
            'job_memory_attach_v2': {'id', 'op', 'enabled', 'project_id', 'operation_id', 'work_id', 'fact_refs',
                'snapshot_sha256', 'selection_id', 'expected_revision', 'operator_confirmed'},
            'job_memory_preview': {'id', 'op', 'enabled', 'project_id', 'operation_id', 'work_id', 'fact_ids'},
            'job_memory_attach': {'id', 'op', 'enabled', 'project_id', 'operation_id', 'work_id', 'fact_ids',
                'snapshot_sha256', 'selection_id', 'expected_revision', 'operator_confirmed'},
            'job_list': {'id', 'op', 'enabled', 'project_id', 'work_id', 'limit', 'offset'},
            'job_recover': {'id', 'op', 'enabled', 'project_id', 'operation_id'},
            'job_revise': {'id', 'op', 'enabled', 'project_id', 'operation_id', 'proposal', 'expected_revision'},
        }
        if op not in keys or set(request) != keys[op]:
            self._reply(ident, 'invalid_request')
            return
        try:
            self._dispatch(ident, op, request)
        except Exception:
            self._reply(ident, 'error')

    def _dispatch(self, ident, op, request):
        if op == 'memory_unified_search':
            if request.get('enabled') is not True:
                self._reply(ident, 'not_enabled')
                return
            try:
                project = _uuid(request['project_id'])
                query = orchestrator_memory._text(request['query'], limit=1024)
                authoritative_only = request['authoritative_only']
                limit = request['limit']
                if type(authoritative_only) is not bool or type(limit) is not int or not 1 <= limit <= 50:
                    raise ValueError('Invalid unified search arguments')
            except ValueError:
                self._reply(ident, 'invalid_request')
                return
            try:
                import memory_mcp
                import memory_store
                exists = memory_mcp.project_exists(self.state, project)
                if exists is None:
                    self._reply(ident, 'memory_unavailable')
                    return
                if exists is False:
                    self._reply(ident, 'invalid_memory_request')
                    return
                if not memory_mcp._db_exists(self.state):
                    self.emit({'id': ident, 'status': 'finished', 'items': [], 'count': 0})
                    return
                with memory_store.MemoryStore(self.state) as store:
                    scope_ids = memory_mcp.project_scope_ids(store, project)
                    if not scope_ids:
                        self.emit({'id': ident, 'status': 'finished', 'items': [], 'count': 0})
                        return
                    items = store.search(
                        query, scope_ids=scope_ids, authoritative_only=authoritative_only, limit=limit)
                bounded = []
                for item in items:
                    body = item.get('body') or ''
                    copy_item = dict(item, body=body[:2048], body_truncated=len(body) > 2048)
                    bounded.append(copy_item)
                self.emit({'id': ident, 'status': 'finished', 'items': bounded, 'count': len(bounded)})
            except Exception:
                self._reply(ident, 'memory_unavailable')
            return
        if op in ('job_memory_search', 'job_memory_fact', 'job_memory_preview_v2', 'job_memory_attach_v2', 'job_candidate_extract', 'job_candidate_import', 'job_clarify', 'job_clarification_review', 'job_prepare', 'job_memory_preview', 'job_memory_attach', 'job_list', 'job_recover', 'job_revise', 'job_consent_context', 'job_authorize', 'job_authorize_local', 'job_local_plan', 'job_local_start', 'job_local_stop'):
            if request.get('enabled') is not True:
                self._reply(ident, 'not_enabled')
                return
            project = _uuid(request['project_id'])
            operation = _uuid(request['operation_id']) if op not in ('job_consent_context', 'job_list') else None
            if op == 'job_revise' and (type(request['expected_revision']) is not int or request['expected_revision'] < 0):
                self._reply(ident, 'invalid_request')
                return
            if op in ('job_prepare', 'job_revise') and not isinstance(request.get('proposal'), dict):
                self._reply(ident, 'invalid_request')
                return
            with self.lock:
                if self.job_closing:
                    status = 'job_closing'
                elif self.job_worker is not None:
                    status = 'job_busy'
                else:
                    worker = threading.Thread(target=self._job_call,
                        args=(ident, op, project, operation, copy.deepcopy(request)), daemon=True)
                    self.job_worker = worker
                    status = None
            if status:
                self._reply(ident, status)
            else:
                worker.start()
            return
        if op == 'catalog':
            self._reply(ident, 'finished', skills=apple_pilot.catalog(), experimental=True)
            return
        if op == 'memory_bind':
            if request['enabled'] is not True:
                self._reply(ident, 'not_enabled')
                return
            project = _uuid(request['project_id'])
            with self.lock:
                if self.memory_closing:
                    status = 'memory_closing'
                elif self.memory_worker is not None:
                    status = 'memory_busy'
                elif self.pilot is not None and self.pilot.project_id != project:
                    status = 'scope_mismatch'
                else:
                    self.memory_service = orchestrator_memory_service.MemoryService(
                        self.state, project, memory_factory=self.memory_factory)
                    self.memory_project = project
                    status = 'bound'
            self._reply(ident, status)
            return
        if op == 'memory_call':
            if not isinstance(request['request'], dict):
                self._reply(ident, 'invalid_request')
                return
            with self.lock:
                if self.memory_closing:
                    status = 'memory_closing'
                elif self.memory_service is None:
                    status = 'not_bound'
                elif self.memory_worker is not None:
                    status = 'memory_busy'
                else:
                    worker = threading.Thread(target=self._memory_call,
                        args=(ident, self.memory_service, copy.deepcopy(request['request'])), daemon=True)
                    self.memory_worker = worker
                    status = None
            if status:
                self._reply(ident, status)
            else:
                worker.start()
            return
        if op in ('cancel', 'close'):
            with self.lock:
                running = self.worker is not None
                if self.cancel_event:
                    self.cancel_event.set()
                if self.pilot:
                    self.pilot.cancel()
                if op == 'close' and self.pilot:
                    self.pilot.close()
                    self.pilot = None
                poisoned = self.poisoned
            self._reply(ident, 'cleanup_unconfirmed' if poisoned else ('cancelling' if running else ('closed' if op == 'close' else 'idle')))
            return
        with self.lock:
            busy = self.worker is not None
            poisoned = self.poisoned
            has_session = self.pilot is not None
        if poisoned:
            self._reply(ident, 'cleanup_unconfirmed')
            return
        if busy:
            self._reply(ident, 'busy')
            return
        if op in ('open', 'list_checkpoints'):
            if request['enabled'] is not True:
                self._reply(ident, 'not_enabled')
                return
            project_id = _uuid(request['project_id'])
            work_id = _uuid(request['work_id'])
            if op == 'open' and self.memory_project is not None and self.memory_project != project_id:
                self._reply(ident, 'scope_mismatch')
                return
            if op == 'open' and request['skill'] not in apple_pilot.SKILLS:
                self._reply(ident, 'invalid_request')
                return
            if op == 'open' and has_session:
                self._reply(ident, 'session_open')
                return
            memory = self.memory_factory(self.state)
            if op == 'list_checkpoints':
                checkpoints = memory.list_checkpoints(project_id, work_id, limit=50, offset=0)
                self._reply(ident, 'finished', checkpoints=checkpoints)
                return
            checkpoint_id = request['checkpoint_id']
            if checkpoint_id is not None:
                checkpoint_id = _uuid(checkpoint_id)
                row = memory.get_checkpoint(project_id, checkpoint_id)
                if not isinstance(row, dict) or row.get('id') != checkpoint_id or row.get('work_id') != work_id:
                    self._reply(ident, 'invalid_checkpoint')
                    return
            else:
                # Confirm registered project even if no checkpoint is selected.
                memory.list_checkpoints(project_id, work_id, limit=1, offset=0)
            event = threading.Event()
            backend = _Backend(self.backend_factory())
            pilot = apple_pilot.Pilot(backend=backend, memory=memory, project_id=project_id,
                                      work_id=work_id, checkpoint_id=checkpoint_id,
                                      skill=request['skill'], cancelled=event.is_set)
            with self.lock:
                self.pilot, self.cancel_event = pilot, event
            self._reply(ident, 'opened', experimental=True)
            return
        if op == 'turn':
            with self.lock:
                if not self.pilot:
                    self._reply(ident, 'not_open')
                    return
                event = self.cancel_event
                event.clear()
                pilot = self.pilot
                pilot.reset_cancel()
                worker = threading.Thread(target=self._turn, args=(ident, pilot, request['text']), daemon=True)
                self.worker = worker
            worker.start()
            return

    def _turn(self, ident, pilot, text):
        try:
            result = pilot.turn(text)
        except Exception:
            result = {'status': 'error'}
        if pilot.backend.cleanup_unconfirmed:
            result = {'status': 'cleanup_unconfirmed'}
            with self.lock:
                self.poisoned = True
        try:
            self.emit({'id': ident, **result})
        except OSError:
            pass  # The host detects the broken output channel.
        finally:
            with self.lock:
                self.worker = None

    def _memory_call(self, ident, memory_service, request):
        try:
            result = memory_service.handle(request)
        except Exception:
            result = {'status': 'memory_unavailable'}
            if request.get('op') in orchestrator_memory_service.MUTATIONS:
                result['effect'] = 'indeterminate'
        try:
            self.emit({'id': ident, **result})
        except OSError:
            pass
        finally:
            with self.lock:
                self.memory_worker = None

    def _job_call(self, ident, op, project, operation, request):
        validation_only = op in ('job_prepare', 'job_revise')
        try:
            if validation_only:
                coordinator_jobs._proposal(request['proposal'])
                if op == 'job_revise' and (type(request['expected_revision']) is not int or request['expected_revision'] < 0):
                    raise ValueError('Invalid expected revision')
            validation_only = False
            jobs = self.jobs_factory(self.state)
            if op in ('job_candidate_extract', 'job_candidate_import'):
                source_operation = operation if op == 'job_candidate_extract' else _uuid(request['source_operation_id'])
                source_run = request['run_id'] if op == 'job_candidate_extract' else request['source_run_id']
                extracted = coordinator_candidate.extract(self.local_factory(jobs), project, source_operation,
                    _uuid(request['work_id']), _uuid(source_run), request['expected_response_sha256'])
                if op == 'job_candidate_extract':
                    response = {'status': 'finished', 'candidate': extracted}
                else:
                    if extracted['candidate_sha256'] != request['expected_candidate_sha256']:
                        raise ValueError('Candidate identity mismatch')
                    result = jobs.import_candidate(project, operation, extracted, import_id=request['import_id'],
                        work_id=request['work_id'], expected_revision=request['expected_revision'],
                        expected_proposal_sha256=request['expected_proposal_sha256'],
                        operator_confirmed=request['operator_confirmed'])
            elif op == 'job_clarification_review':
                result = jobs.review_clarification(project, operation, question_id=request['question_id'],
                    action=request['action'], reason=request['reason'], resolution_id=request['resolution_id'],
                    expected_revision=request['expected_revision'])
            elif op == 'job_clarify':
                result = jobs.clarify_candidate(project, operation, question_id=request['question_id'],
                    answer=request['answer'], resolved=request['resolved'], resolution_id=request['resolution_id'],
                    expected_revision=request['expected_revision'])
            elif op == 'job_consent_context':
                result = jobs.consent_context(project, _uuid(request['work_id']))
                with self.lock:
                    self.consent_binding = result
                response = {'status': 'finished', **result}
            elif op in ('job_authorize', 'job_authorize_local'):
                with self.lock:
                    binding = copy.deepcopy(self.consent_binding)
                if (not binding or binding['context']['project_id'] != project
                        or binding['context']['work_id'] != _uuid(request['work_id'])
                        or binding['context_sha256'] != request['expected_context_sha256']):
                    raise ValueError('Host context changed')
                result = jobs.consent(project, operation, authorization_id=request['authorization_id'],
                    expected_revision=request['expected_revision'],
                    expected_proposal_sha256=request['expected_proposal_sha256'],
                    expected_context_sha256=request['expected_context_sha256'], host_context=binding['context'],
                    **({'backend': 'foundation-models'} if op == 'job_authorize_local' else {}))
            elif op == 'job_local_plan':
                plan = self.local_factory(jobs).plan(project, operation, request['max_seconds'])
                with self.lock: self.local_plans[(project, operation)] = plan
                response = {'status': 'finished', 'local_plan': plan}
            elif op == 'job_local_start':
                run = _uuid(request['run_id'])
                existing = jobs.recover(project, operation)
                if existing and existing.get('local_execution'):
                    execution = existing['local_execution']
                    if execution['run_id'] != run or execution['manifest_sha256'] != request['expected_manifest_sha256']:
                        raise ValueError('Execution identity conflict')
                    with self.lock: active = self.local_runs.get((project, operation))
                    result = self.local_factory(jobs).recover(project, operation, active=bool(active and active[2].is_alive()))
                else:
                    with self.lock: plan = copy.deepcopy(self.local_plans.get((project, operation)))
                    if not plan or plan['manifest_sha256'] != request['expected_manifest_sha256']:
                        raise ValueError('Execution manifest mismatch')
                    # Re-read helper/context without invoking it; never accept a client-supplied manifest.
                    fresh = self.local_factory(jobs).plan(project, operation, plan['manifest']['max_seconds'])
                    if fresh != plan: raise ValueError('Execution manifest mismatch')
                    result, created = jobs.reserve_local(project, operation, run_id=run,
                        expected_revision=request['expected_revision'], manifest=plan['manifest'])
                    if created:
                        control = coordinator_local.Control()
                        thread = threading.Thread(target=self._local_run, args=(project, operation, run, control), daemon=True)
                        with self.lock:
                            # Registration and start are atomic with closing. A start
                            # already preparing may not escape shutdown's snapshot.
                            if self.job_closing:
                                result = jobs.local_update(project, operation, run, stop=True, stage='indeterminate')
                            else:
                                self.local_runs[(project, operation)] = (run, control, thread)
                                thread.start()
            elif op == 'job_local_stop':
                run = _uuid(request['run_id'])
                with self.lock: active = self.local_runs.get((project, operation))
                if active and active[0] == run and active[2].is_alive():
                    with active[1].lock:
                        result = jobs.local_update(project, operation, run, stop=True)
                        active[1].cancelled.set()
                else:
                    result = jobs.local_update(project, operation, run, stop=True)
                    result = self.local_factory(jobs).recover(project, operation)
            elif op == 'job_prepare':
                result = jobs.prepare_proposal(project, operation, request['proposal'])
            elif op == 'job_memory_attach_v2':
                result = coordinator_recall.attach_scoped(jobs, lambda: self.memory_factory(self.state), project, operation,
                    work=request['work_id'], fact_refs=request['fact_refs'], snapshot_sha256=request['snapshot_sha256'],
                    selection_id=request['selection_id'], expected_revision=request['expected_revision'],
                    operator_confirmed=request['operator_confirmed'])
            elif op in ('job_memory_search', 'job_memory_fact', 'job_memory_preview_v2'):
                work = _uuid(request['work_id'])
                jobs.consent_context(project, work)
                row = jobs.recover(project, operation)
                if row is None or row['status'] != 'preparation' or coordinator_local.analysis_request(row) is None:
                    raise ValueError('Explicit native analysis required')
                association, bound_work = jobs._work_association(row)
                if association == 'inconsistent' or (bound_work is not None and bound_work != work):
                    raise ValueError('Recall scope association conflict')
                memory = self.memory_factory(self.state)
                resolved = memory.recall_scopes(project, work)
                context = dict(resolved, operation_id=operation)
                if op == 'job_memory_search':
                    query = orchestrator_memory._text(request['query'], limit=1024)
                    sections = {}
                    for kind in ('project', 'work'):
                        offset = request[kind + '_offset']
                        memory._page(20, offset)
                        scope = ({'id': project, 'kind': 'project', 'subject_id': None,
                                  'project_id': project, 'work_id': None} if kind == 'project' else resolved['work_scope'])
                        rows = []
                        if scope is not None:
                            store = memory if kind == 'project' else orchestrator_memory.ScopedMemory(memory.state, scope['id'], crypt=memory.crypt)
                            if kind == 'work' and store.bound_scope != scope:
                                raise ValueError('Recall scope association conflict')
                            rows = store.search_facts(scope['id'], query, limit=21, offset=offset)
                        items = [{'id': fact['id'], 'revision': fact['revision'], 'scope': scope,
                                  'excerpt': fact['text'][:256], 'excerpt_truncated': len(fact['text']) > 256}
                                 for fact in rows[:20]]
                        sections[kind] = {'items': items, 'next_offset': offset + 20 if len(rows) > 20 and offset + 20 <= 10000 else None}
                    response = {'status': 'finished', 'recall_context': context, 'sections': sections}
                elif op == 'job_memory_fact':
                    snapshot = coordinator_recall.read_scoped_snapshot(memory, project, work, [request['fact_ref']])
                    response = {'status': 'finished', 'recall_context': context, 'fact': snapshot['facts'][0]}
                elif op == 'job_memory_preview_v2':
                    refs = coordinator_recall.qualified_references(request['fact_refs'])
                    if refs != request['fact_refs']:
                        raise ValueError('Noncanonical scoped memory selection')
                    snapshot = coordinator_recall.read_scoped_snapshot(memory, project, work, refs)
                    response = {'status': 'finished', 'recall_context': context, 'memory_preview': snapshot,
                                'snapshot_sha256': coordinator_candidate.digest(snapshot)}
            elif op == 'job_memory_preview':
                jobs.consent_context(project, _uuid(request['work_id']))
                row = jobs.recover(project, operation)
                if row is None or row['status'] != 'preparation' or coordinator_local.analysis_request(row) is None:
                    raise ValueError('Explicit native analysis required')
                snapshot = coordinator_recall.read_snapshot(self.memory_factory(self.state), project, request['work_id'], request['fact_ids'])
                response = {'status': 'finished', 'memory_preview': snapshot, 'snapshot_sha256': coordinator_candidate.digest(snapshot)}
            elif op == 'job_memory_attach':
                result = coordinator_recall.attach(jobs, lambda:self.memory_factory(self.state), project, operation,
                    work=request['work_id'], fact_ids=request['fact_ids'], snapshot_sha256=request['snapshot_sha256'],
                    selection_id=request['selection_id'], expected_revision=request['expected_revision'],
                    operator_confirmed=request['operator_confirmed'])
            elif op == 'job_list':
                result = jobs.browse(project, work_id=request['work_id'], limit=request['limit'], offset=request['offset'])
                response = {'status': 'finished', 'page': result}
            elif op == 'job_recover':
                result = jobs.recover(project, operation)
                if result and result.get('local_execution'):
                    with self.lock: active = self.local_runs.get((project, operation))
                    result = self.local_factory(jobs).recover(project, operation,
                        active=bool(active and active[2].is_alive()))
                if result is None:
                    response = {'status': 'not_found'}
                    result = None
                else:
                    response = {'status': 'finished', 'job': result}
            else:
                result = jobs.revise(project, operation, request['proposal'],
                                     expected_revision=request['expected_revision'])
            if op not in ('job_memory_search', 'job_memory_fact', 'job_memory_preview_v2', 'job_candidate_extract', 'job_consent_context', 'job_local_plan', 'job_list', 'job_memory_preview') and (op != 'job_recover' or result is not None):
                response = {'status': 'finished', 'job': result}
        except coordinator_jobs.WriteUncertainError:
            response = {'status': 'write_uncertain', 'effect': 'indeterminate'}
        except ValueError as exc:
            message = str(exc)
            if (op.startswith('job_memory_') and op.endswith('_v2')) or op in ('job_memory_search', 'job_memory_fact'):
                status = 'memory_scope_conflict' if message in ('Recall scope association conflict', 'Recall scope namespace collision') else 'invalid_memory_request'
            elif op in ('job_authorize', 'job_authorize_local', 'job_consent_context', 'job_local_plan', 'job_local_start', 'job_local_stop'):
                statuses = {'Revision conflict': 'revision_conflict', 'Mission locked': 'mission_locked',
                    'Authorization conflict': 'authorization_conflict', 'Clarification required': 'clarification_required',
                    'Host context changed': 'host_context_changed', 'Host context unavailable': 'host_context_unavailable',
                    'Proposal identity changed': 'proposal_identity_changed', 'Job not found': 'not_found'}
                status = statuses.get(message, 'invalid_authorization')
            elif op in ('job_candidate_extract', 'job_candidate_import') and message == 'Candidate source busy or unavailable':
                status = 'candidate_source_unavailable'
            elif 'Revision conflict' in message:
                status = 'revision_conflict'
            elif 'admitted' in message or 'Draft only' in message or message == 'Mission locked':
                status = 'mission_locked'
            elif 'not found' in message:
                status = 'not_found'
            else:
                status = 'invalid_proposal'
            response = {'status': status}
            if validation_only or op in ('job_memory_search', 'job_memory_fact', 'job_memory_preview_v2', 'job_memory_attach_v2', 'job_candidate_extract', 'job_candidate_import', 'job_clarify', 'job_clarification_review', 'job_memory_preview', 'job_memory_attach', 'job_authorize', 'job_authorize_local', 'job_consent_context', 'job_local_plan'):
                response['effect'] = 'not_admitted'
        except Exception:
            response = {'status': 'memory_unavailable' if op in ('job_memory_search', 'job_memory_fact', 'job_memory_preview_v2') else 'job_unavailable'}
        # Release admission before publishing the terminal reply: a client may
        # submit its next step as soon as it receives that reply. Keep the
        # emitting thread tracked separately so shutdown still waits for it.
        current = threading.current_thread()
        with self.lock:
            if self.job_worker is current:
                self.job_worker = None
            self.job_emitters.add(current)
        try:
            self.emit({'id': ident, **response})
        except OSError:
            pass
        finally:
            with self.lock:
                self.job_emitters.discard(current)

    def _local_run(self, project, operation, run, control):
        try:
            self.local_factory(self.jobs_factory(self.state)).run(project, operation, run, control)
        except Exception:
            # A failed owner is observable by recovery; never replace it with a new run.
            pass

    def shutdown(self, timeout=70):
        deadline = time.monotonic() + timeout
        with self.lock:
            self.memory_closing = True
            self.job_closing = True
            if self.cancel_event:
                self.cancel_event.set()
            if self.pilot:
                self.pilot.close()
                self.pilot = None
            worker = self.worker
            memory_worker = self.memory_worker
            job_worker = self.job_worker
            job_emitters = tuple(self.job_emitters)
            local_runs = list(self.local_runs.values())
        for _, control, _ in local_runs:
            with control.lock: control.cancelled.set()
        for pending in (worker, memory_worker, job_worker, *job_emitters, *(x[2] for x in local_runs)):
            if pending:
                pending.join(timeout=max(0, deadline - time.monotonic()))
        return (worker is None or not worker.is_alive()) and (
            memory_worker is None or not memory_worker.is_alive()) and (
            job_worker is None or not job_worker.is_alive()) and all(not x.is_alive() for x in job_emitters) and all(not x[2].is_alive() for x in local_runs) and not self.poisoned


def serve(input_stream, output_stream, state, *, memory_factory=orchestrator_memory.Memory,
          backend_factory=apple_pilot_transport.LocalFM):
    output_queue = queue.Queue(maxsize=64)
    output_failed = threading.Event()

    def write_output():
        try:
            while True:
                data = output_queue.get()
                if data is None:
                    return
                output_stream.write(data)
                output_stream.flush()
        except Exception:
            output_failed.set()

    writer = threading.Thread(target=write_output, daemon=True)
    writer.start()

    def emit(value):
        data = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8') + b'\n'
        if len(data) > 131072 or output_failed.is_set():
            output_failed.set()
            raise OSError('output unavailable')
        try:
            output_queue.put_nowait(data)
        except queue.Full:
            output_failed.set()
            raise OSError('output unavailable') from None

    service = Service(state, emit, memory_factory=memory_factory, backend_factory=backend_factory)
    try:
        while True:
            line = input_stream.readline(MAX_LINE + 1)
            if not line:
                break
            if len(line) > MAX_LINE or not line.endswith(b'\n'):
                emit({'id': None, 'status': 'invalid_frame'})
                break
            try:
                request = json.loads(line, object_pairs_hook=_unique)
                service.handle(request)
            except (ValueError, TypeError, UnicodeError, json.JSONDecodeError):
                emit({'id': None, 'status': 'invalid_request'})
    finally:
        stopped = service.shutdown()
    try:
        output_queue.put_nowait(None)
    except queue.Full:
        output_failed.set()
    writer.join(timeout=1)
    return 0 if stopped and not output_failed.is_set() and not writer.is_alive() else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', required=True, help='Répertoire d’état Reprise absolu et existant')
    args = parser.parse_args()
    if not Path(args.state).is_absolute() or not Path(args.state).is_dir():
        print('Répertoire d’état invalide.', file=sys.stderr)
        return 2
    try:
        return serve(sys.stdin.buffer, sys.stdout.buffer, args.state)
    except (OSError, ValueError):
        print('Erreur du service expérimental.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
