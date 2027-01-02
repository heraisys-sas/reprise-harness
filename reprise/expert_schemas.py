"""Schemas, exceptions, manifest loaders and formatting helpers for expert_mcp."""
from delegation_limits import QUESTION_MAX_CHARS
from app_paths import state_location
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from datetime import datetime, timezone

from delegation_store import LOOKUP_SCHEMA, validate_lookup
from codex_expert import STOP_REASONS
import dsh_expert
import autoclaw_expert
import antigravity_expert
import claude_desktop
import claude_expert
import metaai_bundle
import backend_registry
import reprise_verify
import handoff_service
import memory_mcp
from engines import Unavailable


class RequestNotFound(ValueError):
    """Exact request_key does not exist in this bridge scope."""


BUDGET_ARGUMENTS = {'wait_timeout': 'wait_seconds', 'execution_deadline': 'execution_seconds',
                    'inactivity': 'inactivity_seconds', 'stop_on_deadline': 'stop_on_deadline'}
BACKEND_BUDGETS = {
    'codex': ('wait_seconds', 'execution_seconds', 'inactivity_seconds', 'stop_on_deadline'),
    'claude-desktop': ('wait_seconds', 'stop_on_deadline'),
    'metaai': ('wait_seconds',),
    'dsh': ('wait_seconds', 'execution_seconds'),  # #646
    'claude-code': ('wait_seconds',),  # #646 : envoyé par défaut par les clients MCP, ignoré
    'chatgpt': ('wait_seconds',),
    'autoclaw': ('wait_seconds', 'execution_seconds'),
    'antigravity-app': ('wait_seconds', 'execution_seconds'),
    'antigravity-cli': ('wait_seconds', 'execution_seconds'),
    'remote-ssh': ('wait_seconds', 'execution_seconds'),
    'autoclaw-app': ('wait_seconds',),
}


class BudgetNotSupported(ValueError):
    """Budget refused for this backend."""

    def __init__(self, backend, budgets, allowed):
        self.backend, self.budgets, self.allowed = backend, sorted(budgets), list(allowed)
        accepted = ', '.join(self.allowed) if self.allowed else 'none'
        super().__init__(
            f'Budget not supported for backend {backend}: {", ".join(self.budgets)}. '
            f'Accepted budgets: {accepted}. Resubmit without them; nothing was admitted.')


class ToolNotEnabled(ValueError):
    """Tool absent from this integration's --tools selection."""

    def __init__(self, tool):
        self.tool = tool
        super().__init__(
            f'Tool {tool} is not exposed by this integration; add it to the integration tool list '
            '(--tools, integration plan) and reconnect the bridge. Nothing was dispatched.')


class DesktopRegistryUnavailable(RuntimeError):
    """The existing Desktop registry could not be read."""


_PRIVATE_PATH = re.compile(r'(?:~|(?<![\w.])/)[^\s\'"]*')


def refusal_cause(exc):
    if not isinstance(exc, ValueError):
        return None
    cause = _PRIVATE_PATH.sub('<path>', ' '.join(str(exc).split()))[:200]
    return cause or None


class ThreadNotOwned(ValueError):
    """Followup refused: bridge never created the requested thread."""

    def __init__(self, backend, thread_id):
        self.backend, self.thread_id = backend, thread_id
        super().__init__(
            f'Followup refused: this bridge does not own that {backend} thread (thread_id={thread_id}). '
            'To resume it, reissue the call with the parent_request_key recorded when the turn was '
            'emitted, or open a new session with reprise_delegate.')


METAAI_RETIRED_KEYS = ('dav_root',)


def metaai_retired_keys(values):
    return [key for key in METAAI_RETIRED_KEYS if key in values]


def metaai_bridge_root(values):
    value = values.get('bridge_root')
    return value if isinstance(value, str) and value.strip() else None


def error_payload(exc):
    from delegation_store import ContinuationRequiresSha256
    detail = f'{type(exc).__name__}: {exc}'[:200]
    kind, code = 'refused', -32602
    if isinstance(exc, DesktopRegistryUnavailable):
        return {'code': -32000, 'message': 'Desktop registry unavailable; no task created.',
                'data': {'kind': 'desktop_registry_unavailable'}}
    if isinstance(exc, RequestNotFound):
        return {'code': -32004, 'message': 'Request key not found in this bridge scope; no automatic retry.',
                'data': {'kind': 'not_found', 'error': detail}}
    if isinstance(exc, ContinuationRequiresSha256):
        return {'code': -32602, 'message': str(exc),
                'data': {'kind': 'continuation_requires_sha256',
                         'reason_code': 'continuation_requires_sha256', 'error': detail}}
    if isinstance(exc, ToolNotEnabled):
        return {'code': code, 'message': str(exc),
                'data': {'kind': 'tool_not_enabled', 'reason_code': 'tool_not_enabled', 'tool': exc.tool,
                         'action': 'add the tool to the integration tool list (--tools)', 'error': detail}}
    if isinstance(exc, ThreadNotOwned):
        return {'code': code,
                'message': str(exc),
                'data': {'kind': 'thread_not_owned', 'backend': exc.backend, 'thread_id': exc.thread_id,
                         'resume_with': 'parent_request_key',
                         'alternative': 'open a new session with reprise_delegate', 'error': detail}}
    if isinstance(exc, BudgetNotSupported):
        return {'code': code,
                'message': str(exc),
                'data': {'kind': 'budget_not_supported', 'backend': exc.backend, 'budgets': exc.budgets,
                         'allowed': exc.allowed, 'error': detail}}
    if isinstance(exc, Unavailable):
        kind, code = 'unavailable', -32000
    elif isinstance(exc, BlockingIOError):
        kind, code = 'busy', -32000
    elif isinstance(exc, sqlite3.OperationalError) and ('locked' in str(exc).lower() or 'busy' in str(exc).lower()):
        kind, code = 'busy', -32000
    elif isinstance(exc, sqlite3.Error):
        kind = 'storage_error'
    elif isinstance(exc, OSError):
        kind = 'storage_error'
    messages = {
        'busy': 'Bridge busy: one active request per state directory; no automatic retry.',
        'unavailable': 'Requested backend unavailable; no automatic fallback or retry.',
        'refused': 'Request refused or invalid; no automatic retry.',
        'storage_error': 'Bridge storage unavailable; no automatic retry.',
    }
    cause = refusal_cause(exc)
    return {'code': code, 'message': f'{messages[kind]} Cause: {cause}' if cause else messages[kind],
            'data': {'kind': kind, 'reason_code': 'bridge_busy' if kind == 'busy' else kind,
                     'human_reason': messages[kind], 'error': detail}}


# Deprecated (#253): retained for existing test imports only.
BACKEND_MODELS = {
    'codex': ('gpt-6.2-sol', 'gpt-6.1-sol', 'gpt-6-luna', 'gpt-6-astra', 'gpt-5.6-terra'),
    'claude-code': ('sonnet', 'opus'),
    'ironclaw': (),
    'claude-desktop': (),
    'chatgpt': (),
    'metaai': (),
    'foundation-models': ('system',),
}
WORKSPACE_WRITE_BACKENDS = backend_registry.WRITE_CAPABLE_BACKENDS


def workspace_writes(backend):
    return backend in WORKSPACE_WRITE_BACKENDS


RETURN_MODES = {'type': 'string', 'enum': ['full', 'receipt'], 'default': 'full'}
DSH_ROUTE_SCHEMA = {
    'type': 'object', 'additionalProperties': False, 'required': ['provider', 'model'],
    'description': 'backend dsh only (#320): explicit DeepSeek Harness route, required on explicit calls; billing class '
                   'per route (#310). A failed named route is never swapped for another dsh route. '
                   'effort only when the route declares it (Morph Flash refuses it).',
    'properties': {'provider': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                   'model': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                   'effort': {'type': 'string', 'enum': list(dsh_expert.EFFORTS)}}}
AUTOCLAW_ROUTE_SCHEMA = {
    'type': 'object', 'additionalProperties': False, 'required': ['provider', 'model'],
    'description': 'backend autoclaw only (#321): explicit zcode provider/model from the AutoClaw2 '
                   'builtin catalogue (e.g. account:zai-individual-coding-plan / GLM-5.3); '
                   'required on explicit calls, *_auto refused; billing class per route (#310); '
                   'a failed named route is never swapped for another autoclaw route.',
    'properties': {'provider': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                   'model': {'type': 'string', 'minLength': 1, 'maxLength': 128}}}

CODEX_ROUTE_PREFERENCES = {
    'deep': ('gpt-6-astra', 'gpt-5.6-terra', 'gpt-6.1-sol', 'gpt-6-luna', 'gpt-5.6-luna'),
    'batch': ('gpt-6-luna', 'gpt-5.6-luna', 'gpt-5.6-terra', 'gpt-6.1-sol'),
    'default': ('gpt-6.1-sol', 'gpt-6-luna', 'gpt-5.6-luna', 'gpt-5.6-terra'),
}
CODEX_CATALOG_TTL = 30.0
CODEX_CATALOG_VERSION = 1
CATALOG_PATH = Path.home() / 'Library/Application Support/Reprise/codex-models.json'
CODEX_EFFORT_PREFERENCES = {'deep': 'high', 'batch': 'medium', 'default': 'medium'}
CODEX_EFFORT_ORDER = {'minimal': 0, 'low': 1, 'medium': 2, 'high': 3, 'xhigh': 4}
INFERENCE_TOOLS = ('reprise_delegate', 'reprise_followup', 'codex_review', 'codex_followup')
EXPERTS_MANIFEST_VERSION = 1
EXPERTS_MANIFEST_PATH = Path(__file__).resolve().parent / 'experts-manifest.json'
EXPERTS_SESSION_MODES = ('stdio_thread', 'durable_taskstore', 'push_only', 'window_continuation')
EXPERTS_HANDLED_BACKENDS = backend_registry.HANDLER_BACKENDS


def _read_manifest(path=None):
    manifest_path = Path(path) if path is not None else EXPERTS_MANIFEST_PATH
    try:
        with open(manifest_path, encoding='utf-8') as handle:
            return json.load(handle)
    except FileNotFoundError:
        raise ValueError(f'experts-manifest.json absent ({manifest_path}) : bundle incomplet, reconstruire Reprise.') from None


def load_experts_manifest(path=None):
    document = _read_manifest(path)
    if not isinstance(document, dict) or document.get('schema_version') != EXPERTS_MANIFEST_VERSION:
        raise ValueError(f'experts manifest requires schema_version {EXPERTS_MANIFEST_VERSION}')
    backends = document.get('backends')
    if not isinstance(backends, dict) or not backends:
        raise ValueError('experts manifest requires a nonempty backends object')
    if 'automatic_fallback' in document and type(document['automatic_fallback']) is not bool:
        raise ValueError('automatic_fallback must be a boolean')
    validated = {}
    for backend, entry in backends.items():
        if not isinstance(backend, str) or not backend or not isinstance(entry, dict):
            raise ValueError(f'invalid manifest entry for backend {backend!r}')
        if not backend_registry.known(backend):
            raise ValueError(f'backend {backend!r} unknown to backend_registry')
        unknown = entry.keys() - {'enabled', 'capacity', 'resumable', 'session', 'queue_depth', 'queue_wait_seconds'}
        if unknown:
            raise ValueError(f'unknown manifest fields for {backend}: {sorted(unknown)}')
        capacity = entry.get('capacity', 1)
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
            raise ValueError(f'capacity must be a positive integer for {backend}')
        queue_depth = entry.get('queue_depth', 0)
        if isinstance(queue_depth, bool) or not isinstance(queue_depth, int) or queue_depth < 0:
            raise ValueError(f'queue_depth must be a non-negative integer for {backend}')
        queue_wait_seconds = entry.get('queue_wait_seconds', 30.0)
        if (isinstance(queue_wait_seconds, bool) or not isinstance(queue_wait_seconds, (int, float))
                or not (0 < queue_wait_seconds <= 300)):
            raise ValueError(f'queue_wait_seconds must be in (0, 300] for {backend}')
        session = entry.get('session')
        if session not in EXPERTS_SESSION_MODES:
            raise ValueError(f'session must be one of {EXPERTS_SESSION_MODES} for {backend}')
        validated[backend] = {
            'enabled': bool(entry.get('enabled', True)),
            'capacity': capacity,
            'resumable': bool(entry.get('resumable', False)),
            'session': session,
            'queue_depth': queue_depth,
            'queue_wait_seconds': float(queue_wait_seconds),
        }
    return validated


def load_default_chain(path=None):
    document = _read_manifest(path)
    chain = document.get('default_chain')
    if chain is None:
        return []
    if not isinstance(chain, list) or not chain or not all(isinstance(b, str) and b for b in chain):
        raise ValueError('default_chain must be a nonempty list of backend ids')
    if len(set(chain)) != len(chain):
        raise ValueError('default_chain must not repeat a backend')
    declared = set(document.get('backends') or {})
    unknown = [b for b in chain if b not in declared]
    if unknown:
        raise ValueError(f'default_chain references unknown backends: {unknown}')
    return list(chain)


DEFAULT_CHAIN_KINDS = ('batch', 'review', 'expertise', 'chat')


def load_default_chains_by_kind(path=None):
    """Chaînes de routage automatique par `kind` (décision opérateur 28/12, #827)."""
    document = _read_manifest(path)
    mapping = document.get('default_chains_by_kind')
    if mapping is None:
        return {}
    if not isinstance(mapping, dict):
        raise ValueError('default_chains_by_kind must be an object mapping kind to backend list')
    declared = set(document.get('backends') or {})
    result = {}
    for kind, chain in mapping.items():
        if kind not in DEFAULT_CHAIN_KINDS:
            raise ValueError(f'default_chains_by_kind contains unknown kind: {kind!r}')
        if not isinstance(chain, list) or not chain or not all(isinstance(b, str) and b for b in chain):
            raise ValueError(f'default_chains_by_kind[{kind}] must be a nonempty list of backend ids')
        if len(set(chain)) != len(chain):
            raise ValueError(f'default_chains_by_kind[{kind}] must not repeat a backend')
        unknown = [b for b in chain if b not in declared]
        if unknown:
            raise ValueError(f'default_chains_by_kind[{kind}] references unknown backends: {unknown}')
        result[kind] = list(chain)
    return result


FRESH_CONTEXT_TOOLS = ('reprise_delegate', 'reprise_followup')
FRESH_CONTEXT_SCHEMA = {
    'type': 'boolean', 'default': False,
    'description': 'Require a new session (#653): refused with reprise_followup, thread_id or chatId; '
                   'use reprise_delegate.'}


def enforce_fresh_context(name, args):
    """#653 : fresh_context=true interdit toute reprise de session.

    Retourne les arguments sans fresh_context : il ne doit pas entrer dans
    l'identité de la requête, sinon une demande encore incertaine serait relancée."""
    if name not in FRESH_CONTEXT_TOOLS or 'fresh_context' not in args:
        return args
    flag = args['fresh_context']
    if type(flag) is not bool:
        raise ValueError('fresh_context must be a boolean')
    if flag:
        if name == 'reprise_followup':
            raise ValueError('fresh_context=true forbids resuming a session; open a new one with reprise_delegate.')
        if args.get('thread_id') or args.get('chatId'):
            raise ValueError('fresh_context=true forbids reusing a thread_id or chatId.')
    return {key: value for key, value in args.items() if key != 'fresh_context'}


def load_fallback_flag(path=None):
    document = _read_manifest(path)
    flag = document.get('automatic_fallback')
    if flag is None:
        return False
    if type(flag) is not bool:
        raise ValueError('automatic_fallback must be a boolean')
    return flag


MODE_SCHEMA = {'type': 'string', 'enum': ['expertise', 'implementation'],
               'description': 'Implementation requires operator-enabled project workspace writes; followup preserves its original mode.'}
MODEL_SCHEMA = {'type': 'string',
                'description': 'Explicit model from reprise_backends.models; omitted preserves the default or thread route.'}
POLICY_PROPERTIES = {
    'wait_seconds': {'type': 'number', 'exclusiveMinimum': 0, 'default': 30,
                     'description': 'Client wait only; on expiry the native turn keeps running and the receipt stays running.'},
    'execution_seconds': {'type': 'number', 'exclusiveMinimum': 0,
                          'description': 'Explicitly authorized execution deadline; unused unless stop_on_deadline is true.'},
    'inactivity_seconds': {'type': 'number', 'exclusiveMinimum': 0,
                           'description': 'Diagnostic only: detach with inactivity evidence; never interrupts.'},
    'stop_on_deadline': {'type': 'boolean', 'default': False,
                         'description': 'Authorize turn/interrupt when execution_seconds is reached.'},
}
PATHS_SCHEMA = {'type': 'array', 'maxItems': 30, 'items': {'type': 'string'},
                'description': 'Files or folders whose content is given to the expert: relative to project_root '
                               '(reprise_backends), or to the issue worktree when issue is set. A folder means its '
                               'git-tracked files, within the expert budget; review_source names what was left out. '
                               'Most experts see no other file.'}
RECONCILE_SCHEMA = {
    'type': 'object', 'properties': {
        'request_key': {'type': 'string', 'minLength': 1, 'maxLength': 128, 'pattern': r'\S'},
        'action': {'type': 'string', 'enum': ['observe', 'stop', 'release_undispatched'], 'default': 'observe'},
        'reason': {'type': 'string', 'enum': list(STOP_REASONS)}},
    'required': ['request_key'], 'additionalProperties': False}
SCHEMA = {'type': 'object', 'properties': {
    'return_mode': RETURN_MODES,
    'question': {'type': 'string', 'maxLength': QUESTION_MAX_CHARS},
    'request_key': {'type': 'string', 'maxLength': 128,
                    'description': 'Recommended: your own unique key, saved before the call, so that a lost reply can be '
                                   'recovered without a duplicate. Omitted: generated and returned '
                                   '(request_key_generated: true); after a lost reply, look it up with '
                                   'reprise_requests before resending.'},
    'parent_request_key': {'type': 'string', 'maxLength': 128}},
    'required': ['question'], 'additionalProperties': False}
TOOLS = [
    {'name': 'wait_result', 'description': 'Observe an existing delegated response (claude-desktop, chatgpt, metaai; dsh, autoclaw, claude-code with return_mode=receipt) or a reprise_verify verdict without dispatch. Blocking call for a background job; timeout requires same-key reconciliation, not native Codex reconciliation.',
     'inputSchema': {'type': 'object', 'properties': {
         'request_key': {'type': 'string', 'minLength': 1, 'maxLength': 128, 'pattern': r'\S'},
         'wait_seconds': {'type': 'number', 'exclusiveMinimum': 0, 'maximum': 600, 'default': 150,
                          'description': 'Default 150 s to stay under 180 s MCP client timeouts; chain wait_result if still pending.'}},
         'required': ['request_key'], 'additionalProperties': False}},
    {'name': 'reprise_stream', 'description': 'Read incremental, redacted live output chunks for a running or finished delegation by cursor (after_seq), with optional bounded long-polling. Read-only; never dispatches inference or consumes a slot.',
     'inputSchema': {'type': 'object', 'properties': {
         'request_key': {'type': 'string', 'minLength': 1, 'maxLength': 128, 'pattern': r'\S'},
         'after_seq': {'type': 'integer', 'minimum': 0, 'default': 0},
         'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100, 'default': 50},
         'wait_seconds': {'type': 'number', 'minimum': 0, 'maximum': 30, 'default': 0}},
         'required': ['request_key'], 'additionalProperties': False}},
    {'name': 'reprise_quotas', 'description': 'Observe quota knowledge by explicit engine/route, account and pool. Cached by default; refresh reads native metadata only. Unknown is not zero. Never resumes/routes inference.',
     'inputSchema': {'type': 'object', 'properties': {'engine': {'type': 'string', 'enum': ['codex-cli', 'codex-server', 'codex-parent', 'claude-code', 'claude-desktop', 'harness-cli']}, 'refresh': {'type': 'boolean'}}, 'additionalProperties': False}},
    {'name': 'reprise_requests', 'description': 'Recover durable requests/results by caller-persisted request_key, or list requests after a lost acknowledgement. Never dispatches inference.',
     'inputSchema': LOOKUP_SCHEMA},
    {'name': 'reprise_reconcile', 'description': 'Reconcile a persisted request with its native turn: observe active, finished, interrupted, awaiting approval or unavailable owner, and capture a late result. Never starts a new turn. action="stop" is the only interruption path and requires an explicit authorized reason.',
     'inputSchema': RECONCILE_SCHEMA},
    {'name': 'reprise_delegate', 'description': 'Delegate expertise, review or a bounded batch. Codex mode implementation applies project edits only when the integration grants workspace writes. Default Codex: standard Sol, deep Astra, standard batch Luna. Explicit claude-code when configured: Sonnet/medium or Opus/high (deep); expertise has no tools. For any backend, give files with paths and a branch under review with issue; implementation (operator grant, issue required) works in the issue worktree taken by Reprise and records through reprise_issue_save; it can last 20 to 45 min, so pass return_mode=receipt and chain wait_result. A dsh turn can last 15 min: same advice; if cut (timed_out, resumable), continue its thread_id with reprise_followup. Returns text/patches to verify. Never silently switches backend or billing. Continue via reprise_followup.',
     'inputSchema': SCHEMA | {'properties': SCHEMA['properties'] | POLICY_PROPERTIES | {
         'return_mode': {'type': 'string', 'enum': ['full', 'receipt'], 'default': 'full'},
         'verify': {'type': 'string', 'enum': list(reprise_verify.LEVELS),
                    'description': 'After a finished turn, run the project-declared test command (reprise_verify) and '
                                   'attach verify/verify_request_key; read an admitted verdict with wait_result. '
                                   'Omitted: no verification. Not part of the request identity: ignored on replay.'},
         'mode': MODE_SCHEMA,
         'kind': {'type': 'string', 'enum': ['expertise', 'review', 'batch', 'chat']},
         'level': {'type': 'string', 'enum': ['standard', 'deep']},
         'model': MODEL_SCHEMA,
         'backend': {'type': 'string', 'enum': ['codex', 'ironclaw', 'claude-code', 'claude-desktop', 'foundation-models', 'chatgpt', 'metaai', 'dsh']},
         'dsh_route': DSH_ROUTE_SCHEMA,
         'machine': {'type': 'string', 'maxLength': 64,
                     'description': 'backend remote-ssh only (#770): name of the operator machine sheet; may be '
                                    'omitted when a single machine is configured. Names: reprise_backends.'},
         'paths': PATHS_SCHEMA,
         'chatId': {'type': 'string'},
         'issue': {'type': 'integer', 'minimum': 1,
                   'description': 'Expertise/review, any backend: Reprise attaches the diff of the worktree '
                                  '<workspace>/issues/<n> (uncommitted changes included) and reads paths there; do not '
                                  'paste the diff. review_source in the result names the version reviewed and anything '
                                  'left out. No worktree yet (framing review): Reprise creates it, or reviews the '
                                  'question alone; never create it yourself. claude-code implementation (required): issue taken by Reprise for the worker.'},
         'filePaths': {'type': 'array', 'maxItems': 10, 'items': {'type': 'string'},
                       'description': 'claude-desktop attachments: project files only (relative to the project root, or absolute under it).'},
         'images': {'type': 'array', 'minItems': 1, 'maxItems': metaai_bundle.MAX_IMAGES,
                    'items': {'type': 'string', 'minLength': 1, 'maxLength': 1024},
                    'description': 'metaai only (#319): PNG/JPEG/WebP image attachments (<= 10 MiB each, 20 MiB total), project files only (relative to project_root, or absolute under it), copied into inbox/<task_id>/images/ and attached via ReMetaAI; receipt carries images_sha256.'},
         'bundle': {'type': 'object', 'additionalProperties': False, 'required': ['commit', 'paths'],
                    'description': 'metaai only (#318): review bundle built by git archive of tracked files at commit into inbox/<task_id>/ with MANIFEST.txt; receipt carries bundle_sha256.',
                    'properties': {'commit': {'type': 'string', 'pattern': '^(?:[0-9a-f]{40}|[0-9a-f]{64})$'},
                                   'paths': {'type': 'array', 'minItems': 1, 'maxItems': metaai_bundle.MAX_PATHS,
                                             'items': {'type': 'string', 'minLength': 1, 'maxLength': 1024}}}}},
         'required': ['question', 'kind']}},
    {'name': 'reprise_verify', 'description': 'Run the project-declared test command (registry; never a model-supplied command) on a project worktree, sandboxed (sandbox-exec, no external network), bounded and cached by tree hash. level targeted (default; tests selected from changed files, escalates to full when unsure) or full (before merge). Returns a cached verdict or admitted + request_key: read the compact verdict with wait_result. status known_failures: every failing test already fails on the base branch, no regression; failed: read regressions first. Prefer this over running the test suite yourself; if it is refused or unavailable, run the tests yourself and say so.',
     'inputSchema': {'type': 'object', 'properties': {
         'project': {'type': 'string', 'minLength': 1, 'maxLength': 200, 'description': 'Registry project name or id; default: the project of this bridge root.'},
         'worktree': {'type': 'string', 'minLength': 1, 'maxLength': 4096, 'description': 'Absolute path of the Git worktree to test: project root/workspace, <workspace>/issues/<n>, or any worktree linked to the project repository.'},
         'issue': {'type': 'integer', 'minimum': 1, 'description': 'Issue worktree <workspace>/issues/<n> of this bridge.'},
         'level': {'type': 'string', 'enum': list(reprise_verify.LEVELS), 'default': 'targeted'}},
         'additionalProperties': False}},
    {'name': handoff_service.TOOL, 'description': handoff_service.DESCRIPTION, 'inputSchema': handoff_service.SCHEMA},
    {'name': 'reprise_backends', 'description': 'List configured delegation capabilities without inference. Availability is not a price or quota guarantee.',
     'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}},
    {'name': 'reprise_experts_list', 'description': 'List expert backends from the declarative manifest (declaration) side by side with measured availability (handlers, programs, TaskStores). Declaration is not availability; read-only, no inference.',
     'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}},
    {'name': 'reprise_notifications', 'description': 'Read, wait for or acknowledge durable delegation notifications (lot C, issue #237). read/wait never consume and never mark; ack is idempotent per (event_id, consumer_id); after a wait, events are re-read (at-least-once). No redispatch logic here: redispatching is decided by the caller, never by this tool.',
     'inputSchema': {'type': 'object', 'properties': {
         'action': {'type': 'string', 'enum': ['read', 'wait', 'ack']},
         'consumer_id': {'type': 'string', 'minLength': 1, 'maxLength': 128},
         'request_keys': {'type': 'array', 'maxItems': 100, 'items': {'type': 'string', 'minLength': 1, 'maxLength': 128}},
         'event_ids': {'type': 'array', 'maxItems': 100, 'items': {'type': 'string', 'minLength': 1}},
         'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100},
         'timeout_ms': {'type': 'number', 'minimum': 0, 'maximum': 600000}},
         'required': ['action', 'consumer_id'], 'additionalProperties': False}},
    {'name': 'codex_review', 'description': 'Ask Codex for a read-only project review. Uses ChatGPT quota. No automatic retries or approval. Returns its answer and session ID.',
     'inputSchema': SCHEMA | {'properties': SCHEMA['properties'] | POLICY_PROPERTIES | {'paths': PATHS_SCHEMA}}},
    {'name': 'codex_followup', 'description': 'Continue a review created by this project bridge; preserves its Codex conversation.',
     'inputSchema': SCHEMA | {'properties': SCHEMA['properties'] | POLICY_PROPERTIES | {'thread_id': {'type': 'string'}}, 'required': ['question', 'thread_id']}},
    {'name': 'reprise_followup', 'description': 'Continue an owned project session and inherit its execution mode. Omitted model preserves the thread route; explicit model overrides it, preserving effort. No fallback.',
     'inputSchema': SCHEMA | {'properties': SCHEMA['properties'] | POLICY_PROPERTIES | {
         'model': MODEL_SCHEMA, 'mode': MODE_SCHEMA,
         'thread_id': {'type': 'string'}, 'backend': {'type': 'string', 'enum': ['codex', 'ironclaw', 'claude-code', 'claude-desktop', 'foundation-models', 'chatgpt', 'metaai', 'dsh']},
         'dsh_route': DSH_ROUTE_SCHEMA},
         'required': ['question', 'thread_id', 'backend']}},
    {'name': 'reprise_resume', 'description': 'List interrupted tasks reconstructed from local logs that can be retried (quota, guard or missing dispatch). Read-only; no automatic retry.',
     'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}},
    {'name': 'reprise_health', 'description': 'Post-update health: versions, whether supervised servers need relaunch, whether watched log signatures are still present, human-required actions, plus an on-device Foundation Models explanation. Read-only.',
     'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}},
    {'name': 'reprise_history', 'description': 'Explain recent harness work and its Reprise interactions from local logs (Quick Entry submissions + MCP calls). Read-only.',
     'inputSchema': {'type': 'object', 'properties': {'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}}, 'additionalProperties': False}},
    {'name': 'approval_list', 'description': 'List native Codex approval requests waiting for a human decision. Read-only; never decides, never resumes anything.',
     'inputSchema': {'type': 'object', 'properties': {'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}}, 'additionalProperties': False}},
    {'name': 'approval_respond', 'description': 'Disabled since #117 T2a: operator decision is required. Returns a typed refusal and the approval request stays pending. Will be replaced by a token-gated delegation path in #117 T2b.',
     'inputSchema': {'type': 'object', 'properties': {'approval_id': {'type': 'string', 'maxLength': 128},
                     'decision': {'type': 'string', 'enum': ['approved', 'denied']}},
                     'required': ['approval_id', 'decision'], 'additionalProperties': False}},
    *memory_mcp.TOOLS,
]
for _tool in TOOLS:
    if _tool['name'] in INFERENCE_TOOLS:
        _tool['inputSchema']['properties']['stream'] = {
            'type': 'boolean', 'default': False,
            'description': 'Opt-in MCP notifications/message push for live redacted chunks (#781); chunks are always stored for reprise_stream.',
        }
    if _tool['name'] in ('reprise_delegate', 'reprise_followup'):
        _tool['inputSchema']['properties']['backend']['enum'].extend(['autoclaw', 'antigravity-app', 'antigravity-cli'])
        if _tool['name'] == 'reprise_delegate':  # #770, #779 : pas de suite de conversation
            _tool['inputSchema']['properties']['backend']['enum'].extend(['remote-ssh', 'autoclaw-app'])
        _tool['inputSchema']['properties']['autoclaw_route'] = AUTOCLAW_ROUTE_SCHEMA
        _tool['inputSchema']['properties']['fresh_context'] = FRESH_CONTEXT_SCHEMA
    if _tool['name'] == 'reprise_delegate':
        _tool['inputSchema']['properties']['allow_non_private'] = {
            'type': 'boolean',
            'description': 'Explicit opt-in required for non-private backends (e.g. antigravity-cli free Google AI Studio).',
        }

MODES = {
    'chat': "Réponds directement à la demande, sans élargir le sujet. Commence par la réponse et reste bref, sauf si un développement est demandé. Vérifie l'état actuel (Git, GitHub) avant de citer un ancien commentaire ; dis ce que tu n'as pas vérifié.",
    'expertise': 'Answer the request as asked, in its language. Distinguish what you verified from what you assume.',
    'review': 'Review for correctness, security and maintainability. Return only actionable findings with severity, file references, evidence and verification steps; say when no finding is established.',
    'batch': 'Produce the requested bounded batch of code, tests or transformations as text or unified patches. Do not apply changes. Preserve existing contracts; include deterministic validation commands and report any unfinished items.',
}
# Meta AI : pas de « unified patches » dans la consigne, que son contrat de retour interdit (#194).
META_AI_BATCH = MODES['batch'].replace('as text or unified patches', 'as text')
META_AI_RETURN_CONTRACT = (
    'CONTRAT DE RETOUR : si ta réponse ne propose aucun changement de fichier, ignore ce '
    'contrat et réponds normalement. Sinon, donne chaque changement uniquement par blocs\n'
    'FICHIER: <chemin relatif du dépôt>\n'
    'CHERCHER (ligne exacte, unique dans le fichier):\n'
    '<copie exacte des lignes actuelles à remplacer>\n'
    'REMPLACER PAR:\n'
    '<texte complet de remplacement, copiable tel quel>\n'
    'Une fonction touchée = la fonction entière réécrite en CHERCHER/REMPLACER. '
    'NE JAMAIS écrire de diff unifié (compteurs de hunk faux). Ne paraphrase pas.')
TRANSPORT_LIMIT = 7000
FULL_RESULT_LIMIT = 48000


def compact_call(message):
    params = message.get('params') or {}
    if message.get('method') != 'tools/call' or not isinstance(params, dict):
        return False
    args = params.get('arguments', {})
    return isinstance(args, dict) and (
        params.get('name') == 'wait_result'
        or params.get('name') == 'reprise_requests' and args.get('view') in ('receipt', 'page')
        or params.get('name') in INFERENCE_TOOLS and args.get('return_mode') == 'receipt')


def tool_content(result):
    return {'content': [{'type': 'text', 'text': json.dumps(result, ensure_ascii=False)}],
            'isError': result.get('status') not in ('finished', 'admitted')}


def bounded_content(result, ident):
    result = dict(result)
    while True:
        content = tool_content(result)
        budget = dict(result, acknowledged=False) if 'acknowledged' in result else result
        envelope = {'jsonrpc': '2.0', 'id': 'x' * 254, 'result': tool_content(budget)}
        if len(json.dumps(envelope, ensure_ascii=False)) <= TRANSPORT_LIMIT:
            actual = {'jsonrpc': '2.0', 'id': ident, 'result': content}
            if len(json.dumps(actual, ensure_ascii=False)) > TRANSPORT_LIMIT:
                raise ValueError('Compact response exceeds transport limit')
            return content
        fragment = result.get('text')
        if not fragment:
            raise ValueError('Compact response exceeds transport limit')
        fragment = fragment[:len(fragment) // 2]
        end = result['offset'] + len(fragment)
        result.update(text=fragment, returned_length=len(fragment),
                      has_more=end < result['total_length'],
                      next_offset=end if end < result['total_length'] else None)
        if result['has_more'] and not fragment:
            raise ValueError('Transport limit prevents positive progress')


def project_file_paths(root, names):
    if not isinstance(names, list) or len(names) > 10:
        raise ValueError('filePaths : liste de 10 chemins au plus requise')
    root = Path(root).resolve(strict=True)
    refusal = 'filePaths : fichier du projet requis (chemin relatif à la racine, ou absolu sous elle) ; copiez le fichier dans le projet.'
    resolved = []
    for name in names:
        if not isinstance(name, str) or not name or '\0' in name:
            raise ValueError(refusal)
        candidate = Path(os.path.normpath(name if os.path.isabs(name) else os.path.join(root, name)))
        if not candidate.is_relative_to(root):
            raise ValueError(refusal)
        try:
            target = candidate.resolve(strict=True)
        except OSError:
            raise ValueError('filePaths : fichier introuvable dans le projet')
        if not target.is_relative_to(root):
            raise ValueError(refusal)
        if target.is_dir():
            raise ValueError('filePaths : un dossier ne se joint pas ; listez ses fichiers.')
        resolved.append(str(target))
    return resolved


def safe_default_project_root():
    cwd = Path(os.getcwd()).resolve()
    if cwd == Path('/') or cwd == Path.home().resolve():
        raise SystemExit('--project-root requis quand le répertoire courant est / ou $HOME (garde G2).')
    return str(cwd)


_safe_default_project_root = safe_default_project_root


def default_backend_paths(home=None):
    home = Path(home or Path.home())
    claude = claude_expert.default_program(home)
    dsh = dsh_expert.default_program()
    autoclaw = autoclaw_expert.DEFAULT_PROGRAM if autoclaw_expert.installed(autoclaw_expert.DEFAULT_PROGRAM) else None
    antigravity_app = '/Applications/Antigravity.app' if Path('/Applications/Antigravity.app').is_dir() else None
    agy_which = shutil.which('agy')
    agy_candidates = [home / '.local/bin/agy'] + ([Path(agy_which)] if agy_which else [])
    agy = next((str(p.resolve()) for p in agy_candidates if p.is_file() and os.access(p, os.X_OK)), None)
    try:
        desktop_sock = str(claude_desktop.DEFAULT_SOCKET) if claude_desktop.DEFAULT_SOCKET.is_socket() else None
    except OSError:
        desktop_sock = None
    return {
        'claude_program': claude,
        'dsh_program': dsh,
        'autoclaw_program': autoclaw,
        'desktop_socket': desktop_sock,
        'chatgpt_state': str(state_location(Path(__file__).parent, 'chatgpt-state').absolute()),
        'antigravity_app': antigravity_app,
        'antigravity_cli_program': agy,
    }
