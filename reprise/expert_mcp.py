#!/usr/bin/env python3
"""Project-bound MCP expertise tools; explicit backends, no background inference."""
from delegation_limits import QUESTION_MAX_CHARS
from app_paths import VERSION, state_directory, state_location
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import sqlite_wal_kit
import stat
import subprocess
import sys
import threading
import time
import uuid
import weakref
from desktop_task_store import TaskStore
from delegation_store import LOOKUP_SCHEMA, Store, file_evidence, validate_key, validate_lookup, receipt_view, ContinuationRequiresSha256
import delegation_notifications
from delegation_reconcile import reconcile as reconcile_turn
from codex_expert import STOP_REASONS, positive, review, review_config
from codex_rpc import Client
import claude_expert
from claude_expert import review as claude_review
import dsh_expert
import dsh_tools
import dsh_jobs  # #646 : tour détaché (return_mode=receipt)
import review_worktree  # #675 : diff et fichiers joints à une revue
import autoclaw_expert  # #321 : route Reprise → AutoClaw v2 (zcode headless)
import antigravity_expert  # #341 lot 4 : routes antigravity-app (OAuth) et antigravity-cli (AI Studio)
import claude_desktop
import chatgpt_quick
import metaai_taskstore
import metaai_bundle
import apple_expert
import backend_registry
import ironclaw
import autoclaw_app
import remote_agent
import reprise_logs
import reprise_health
import patch_check
import reprise_verify  # #327 : vérification déterministe (tests) à la place des harness
import handoff_service  # #335 lot 2 : checkpoint de passage, sans inférence
import memory_mcp  # D07 Phase 2 : mémoire inter-harness MCP unifiée, sans inférence
import shutil
import mcp_transport
from mcp_transport import StdioHandler
from datetime import datetime, timezone
from engines import Unavailable, executable, options
import filesystem_guards
import expert_schemas
from expert_schemas import (
    AUTOCLAW_ROUTE_SCHEMA,
    BACKEND_BUDGETS,
    BACKEND_MODELS,
    BUDGET_ARGUMENTS,
    BudgetNotSupported,
    CATALOG_PATH,
    CODEX_CATALOG_TTL,
    CODEX_CATALOG_VERSION,
    CODEX_EFFORT_ORDER,
    CODEX_EFFORT_PREFERENCES,
    CODEX_ROUTE_PREFERENCES,
    DSH_ROUTE_SCHEMA,
    DesktopRegistryUnavailable,
    EXPERTS_HANDLED_BACKENDS,
    EXPERTS_MANIFEST_PATH,
    EXPERTS_MANIFEST_VERSION,
    EXPERTS_SESSION_MODES,
    FULL_RESULT_LIMIT,
    INFERENCE_TOOLS,
    METAAI_RETIRED_KEYS,
    META_AI_BATCH,
    META_AI_RETURN_CONTRACT,
    MODES,
    MODE_SCHEMA,
    MODEL_SCHEMA,
    POLICY_PROPERTIES,
    RECONCILE_SCHEMA,
    RETURN_MODES,
    RequestNotFound,
    SCHEMA,
    TOOLS,
    TRANSPORT_LIMIT,
    ThreadNotOwned,
    ToolNotEnabled,
    WORKSPACE_WRITE_BACKENDS,
    _PRIVATE_PATH,
    _safe_default_project_root,
    bounded_content,
    compact_call,
    default_backend_paths,
    enforce_fresh_context,
    error_payload,
    metaai_bridge_root,
    metaai_retired_keys,
    project_file_paths,
    refusal_cause,
    safe_default_project_root,
    tool_content,
    workspace_writes,
)
import expert_slots
import expert_queue
import codex_session_pool
import delegation_stream
import expert_readonly
from expert_readonly import (
    MAX_RESULT_SECONDS,
    MAX_RESULT_WAITS,
    _close_bridge_databases,
    _ledger_backend,
    _ledger_result,
    _ledger_review,
    stream_arguments,
    wait_arguments,
    wait_content,
    wait_status,
)


def _read_manifest(path=None):
    return expert_schemas._read_manifest(EXPERTS_MANIFEST_PATH if path is None else path)


def load_experts_manifest(path=None):
    return expert_schemas.load_experts_manifest(EXPERTS_MANIFEST_PATH if path is None else path)


def load_default_chain(path=None):
    return expert_schemas.load_default_chain(EXPERTS_MANIFEST_PATH if path is None else path)


def load_default_chains_by_kind(path=None):
    return expert_schemas.load_default_chains_by_kind(EXPERTS_MANIFEST_PATH if path is None else path)


def load_fallback_flag(path=None):
    return expert_schemas.load_fallback_flag(EXPERTS_MANIFEST_PATH if path is None else path)


def wait_for_result(state, root, args, cancel=None, backend='claude-desktop', ledger=None):
    return expert_readonly.wait_for_result(state, root, args, cancel=cancel, backend=backend,
                                           ledger=ledger, task_store_cls=TaskStore)


def _ensure_private_file(path):
    """Pre-create/validate a 0600 regular non-symlink file before sqlite3.connect."""
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError(f'Fichier d’état non régulier ou propriétaire invalide : {path}')
        if info.st_mode & 0o077:
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def _read_private_json(path_str):
    fd = os.open(path_str, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or (info.st_mode & 0o077):
            raise ValueError('JSON régulier 0600 appartenant à cet utilisateur requis')
        with os.fdopen(fd, 'r', encoding='utf-8') as handle:
            fd = None
            return json.load(handle)
    finally:
        if fd is not None:
            os.close(fd)


CALL_CHAIN_ENV = 'REPRISE_CALL_CHAIN'
MAX_DELEGATION_DEPTH = 3


def parse_call_chain(raw):
    """Parse une chaîne de backends appelants (séparés par des virgules ; ordre et répétitions gardés)."""
    if not raw:
        return ()
    items = raw.split(',') if isinstance(raw, str) else list(raw)
    return tuple(s.strip() for s in items if isinstance(s, str) and s.strip())


class Bridge:
    def __init__(self, root, values, state, *, claude_program=None, claude_subscription_only=True, claude_workspace_write=False, claude_worker_token_file=None, desktop_socket=None, desktop_state=None, allowed_tools=None, ironclaw_values=None, chatgpt_state=None, chatgpt_dispatch=False, metaai_values=None, automatic_fallback_enabled=None, dsh_program=None, dsh_profile=None,
                 autoclaw_program=None, autoclaw_home=None,
                 antigravity_app=None, antigravity_cli_program=None, antigravity_cli_home=None,
                 antigravity_key_file=None, allow_non_private=False, caller_backend=None, call_chain=None):
        if caller_backend is not None and (not isinstance(caller_backend, str) or not caller_backend.strip()):
            raise ValueError('Non-empty caller_backend required')
        self.caller_backend = caller_backend.strip() if caller_backend else None
        self.call_chain = parse_call_chain(os.environ.get(CALL_CHAIN_ENV) if call_chain is None else call_chain)
        if automatic_fallback_enabled is not None and type(automatic_fallback_enabled) is not bool:
            raise ValueError('Explicit automatic-fallback grant required')
        if type(chatgpt_dispatch) is not bool:
            raise ValueError('Explicit ChatGPT dispatch grant required')
        if chatgpt_state is not None and (not isinstance(chatgpt_state, str) or not Path(chatgpt_state).is_absolute()):
            raise ValueError('Absolute ChatGPT state directory required')
        self.chatgpt_configured = chatgpt_state is not None
        self.chatgpt_dispatch = chatgpt_dispatch
        known_tools = {item['name'] for item in TOOLS}
        if allowed_tools is not None and (not allowed_tools or set(allowed_tools) - known_tools):
            raise ValueError('Unknown or empty tool selection')
        self.allowed_tools = set(allowed_tools) if allowed_tools is not None else known_tools
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError('Project directory required')
        self.values = options('codex-server', values)
        self.program = executable('codex-cli')
        # #266 : un chemin Claude invalide désactive seulement claude-code (raison
        # exposée par reprise_backends) ; le reste du pont démarre normalement.
        self.claude_program = None
        self.claude_program_error = None
        if claude_program:
            if (not Path(claude_program).is_absolute() or not Path(claude_program).is_file()
                    or not os.access(claude_program, os.X_OK)):
                self.claude_program_error = 'Chemin Claude CLI absolu et exécutable requis : ' + str(claude_program)
                print('Warning: ' + self.claude_program_error + ' ; backend claude-code non configuré', file=sys.stderr)
            else:
                self.claude_program = str(Path(claude_program).resolve())
        self.claude_subscription_only = claude_subscription_only
        # #320 : route Reprise → DSH (CLI headless). Même règle que #266 : un
        # chemin ou un profil invalide désactive seulement dsh, raison exposée.
        self.dsh_program = None
        self.dsh_profile = dsh_profile or dsh_expert.DEFAULT_PROFILE
        self.dsh_program_error = None
        if dsh_program:
            try:
                dsh_expert.validate_profile(self.dsh_profile)
                if (not Path(dsh_program).is_absolute() or not Path(dsh_program).is_file()
                        or not os.access(dsh_program, os.X_OK)):
                    raise ValueError('Chemin dsh absolu et exécutable requis : ' + str(dsh_program))
                self.dsh_program = str(dsh_program)
            except ValueError as error:
                self.dsh_program_error = str(error)
                print('Warning: ' + self.dsh_program_error + ' ; backend dsh non configuré', file=sys.stderr)
        # #321 : route Reprise → AutoClaw v2. Même règle que #266 : un chemin
        # invalide désactive seulement autoclaw, raison exposée.
        self.autoclaw_program = None
        self.autoclaw_program_error = None
        self.autoclaw_home = str(autoclaw_home or autoclaw_expert.default_home())
        if autoclaw_program:
            if not Path(autoclaw_program).is_absolute() or not Path(autoclaw_program).is_dir():
                self.autoclaw_program_error = 'Chemin AutoClaw2.app absolu requis : ' + str(autoclaw_program)
                print('Warning: ' + self.autoclaw_program_error + ' ; backend autoclaw non configuré', file=sys.stderr)
            elif not Path(self.autoclaw_home).is_absolute():
                self.autoclaw_program_error = 'Home AutoClaw absolu requis : ' + self.autoclaw_home
                print('Warning: ' + self.autoclaw_program_error + ' ; backend autoclaw non configuré', file=sys.stderr)
            else:
                self.autoclaw_program = str(autoclaw_program)
        # #341 lot 4 : routes Antigravity (OAuth app vs CLI agy AI Studio isolé).
        self.antigravity_app = None
        self.antigravity_app_error = None
        if antigravity_app:
            if not Path(antigravity_app).is_absolute() or not Path(antigravity_app).is_dir():
                self.antigravity_app_error = 'Chemin Antigravity.app absolu requis : ' + str(antigravity_app)
            else:
                self.antigravity_app = str(antigravity_app)
        self.antigravity_cli_program = None
        self.antigravity_cli_error = None
        self.antigravity_cli_home = str(antigravity_cli_home or antigravity_expert.DEFAULT_CLI_HOME)
        self.antigravity_key_file = str(antigravity_key_file) if antigravity_key_file else None
        self.allow_non_private = allow_non_private is True
        if antigravity_cli_program:
            if not Path(antigravity_cli_program).is_absolute() or not Path(antigravity_cli_program).is_file():
                self.antigravity_cli_error = 'Chemin agy CLI absolu requis : ' + str(antigravity_cli_program)
            elif not Path(self.antigravity_cli_home).is_absolute():
                self.antigravity_cli_error = 'Home antigravity-cli absolu requis : ' + self.antigravity_cli_home
            else:
                self.antigravity_cli_program = str(antigravity_cli_program)
        # #315 : grant opérateur du worker agentique et jeton de son acteur gh dédié.
        self.claude_workspace_write = claude_workspace_write is True
        self.claude_worker_token_file = claude_worker_token_file
        self.desktop_values = {'socket': desktop_socket} if desktop_socket else {}
        self.desktop_program = executable('claude-desktop')
        self.ironclaw_program = shutil.which('ssh') or 'ssh'
        self.ironclaw_values = ironclaw_values or {}
        self.scope = hashlib.sha256((str(self.root)+'\0'+str(self.values.get('socket', 'default'))).encode()).hexdigest()
        state = Path(state)
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        filesystem_guards.ensure_dir_0700(state)
        self.owner = 'local:' + str(os.getpid())
        self.client_name = None
        self.client_source = None  # #441 : 'cli' pour la voie opérateur ; sinon clientInfo MCP
        self.handoff_sessions_dir = None  # #335 lot 2 : défaut ~/.dsh/sessions (DSH_HOME), injecté par les tests
        self.db_path = state / 'expert.sqlite'
        self.lock_path = state/'expert.lock'
        _ensure_private_file(self.db_path)
        self.db = sqlite3.connect(self.db_path, timeout=2)
        sqlite_wal_kit.check_component_version(self.db, 'expert_mcp', 1)
        sqlite_wal_kit.enable_wal(self.db)
        sqlite_wal_kit.ensure_schema_migrations(self.db, 'expert_mcp', 1)
        self.db.execute('CREATE TABLE IF NOT EXISTS expert_threads(scope TEXT,id TEXT,PRIMARY KEY(scope,id))')
        self.db.execute('CREATE TABLE IF NOT EXISTS expert_calls(scope TEXT,day INTEGER,count INTEGER,PRIMARY KEY(scope,day))')
        self.db.execute('CREATE TABLE IF NOT EXISTS expert_routes(scope TEXT,id TEXT,model TEXT,effort TEXT,PRIMARY KEY(scope,id))')
        self.db.execute('CREATE TABLE IF NOT EXISTS claude_expert_routes(scope TEXT,id TEXT,program TEXT,model TEXT,effort TEXT,PRIMARY KEY(scope,id))')
        # #320 : propriété et route des sessions DSH (reprise_followup : même
        # lanceur, même profil, même route ; route différente = nouvelle session).
        self.db.execute('CREATE TABLE IF NOT EXISTS dsh_expert_routes(scope TEXT,id TEXT,program TEXT,profile TEXT,provider TEXT,model TEXT,effort TEXT,overlay_digest TEXT,PRIMARY KEY(scope,id))')
        dsh_jobs.setup(self.db)
        # #321 : sessions AutoClaw possédées (followup : même app, même home,
        # même cwd, même route ; route différente = nouvelle session).
        self.db.execute('CREATE TABLE IF NOT EXISTS autoclaw_expert_routes(scope TEXT,id TEXT,program TEXT,home TEXT,cwd TEXT,provider TEXT,model TEXT,config_digest TEXT,PRIMARY KEY(scope,id))')
        self.db.execute('CREATE TABLE IF NOT EXISTS antigravity_expert_routes(scope TEXT,id TEXT,backend TEXT,program TEXT,home TEXT,cwd TEXT,PRIMARY KEY(scope,id))')
        self.db.execute('CREATE TABLE IF NOT EXISTS claude_worker_routes(scope TEXT,id TEXT,program TEXT,model TEXT,effort TEXT,issue INTEGER,level TEXT,worktree TEXT,effective_model TEXT,PRIMARY KEY(scope,id))')
        self.db.execute('CREATE TABLE IF NOT EXISTS expert_thread_modes(scope TEXT,id TEXT,mode TEXT NOT NULL,PRIMARY KEY(scope,id))')
        # Lot C / issue #238 : une ligne par tour d'inférence actif, autant de slots
        # que la capacité déclarée par experts-manifest.json.
        # Une ligne ne meurt que par observation d'un reçu terminal, jamais par âge.
        self.db.execute('''CREATE TABLE IF NOT EXISTS expert_active_turns(
            backend TEXT, slot TEXT, thread_id TEXT, request_key TEXT,
            started_at REAL, heartbeat_at REAL, PRIMARY KEY(backend, slot))''')
        expert_queue.install(self.db)
        delegation_stream.install(self.db)
        self.session_pool = codex_session_pool.SessionPool()
        self._stream_emitter = None
        self._queue_cancel_lock = threading.Lock()
        self._queue_waiters = set()
        self._call_cancel = threading.local()
        import routing_events
        routing_events.setup(self.db)
        routing_events.seed_local(self.db)
        self.db.commit()
        self.requests = Store(self.db, str(self.root))
        # Catalogue de modèles Codex dynamique (#242, #253) : cache TTL strictement
        # par instance ; repli last-known uniquement via le fichier CATALOG_PATH
        # (écrit en live, jamais réécrit depuis un contenu last-known).
        self._codex_catalog_cache = None
        self._codex_catalog_time = None
        self._release_terminal_slots()
        # Manifeste expert déclaratif (#258 lot 2) : échec de schéma = bridge
        # ou fichier absent = bridge refusé au démarrage.
        self.experts = load_experts_manifest()
        self.default_chain = load_default_chain()
        self.default_chains_by_kind = load_default_chains_by_kind()
        # Flag automatic_fallback : kwarg explicite (True/False) gagne ; None
        # (sentinel, kwarg omis) → dérivation depuis le manifeste, re-dérivée
        # au rechargement sauf kwarg explicite (automatic_fallback_explicit).
        self.automatic_fallback_explicit = automatic_fallback_enabled is not None
        self.automatic_fallback_enabled = automatic_fallback_enabled if automatic_fallback_enabled is not None else load_fallback_flag()
        # Canal de retour MCP (get_task/submit_result) : TaskStore durable, ou
        # None si l'état Quick Apply n'est pas initialisable — le pont doit
        # alors refuser l'orchestration plutôt que promettre un aller-retour.
        self.desktop_state = Path(desktop_state) if desktop_state is not None else state_location(self.root, 'quick-state')
        self.desktop_tasks = None
        try:
            from desktop_task_store import TaskStore
            self.desktop_tasks = TaskStore(self.desktop_state, self.root)
        except (OSError, sqlite3.Error, ValueError):
            self.desktop_tasks = None
        # ChatGPT roundtrip: same TaskStore contract over a dedicated state directory
        # (channel independence), opened only when the local channel is configured.
        # Admission and the return-channel TaskStore must use that exact path,
        # including isolated integration-verification and nondefault installs.
        self.chatgpt_state = (Path(chatgpt_state).resolve() if chatgpt_state
                              else state_location(self.root, 'chatgpt-state'))
        self.chatgpt_tasks = None
        if self.chatgpt_configured:
            try:
                self.chatgpt_tasks = TaskStore(self.chatgpt_state, self.root)
            except (OSError, sqlite3.Error, ValueError):
                self.chatgpt_tasks = None
        # Pont Meta AI (#258 lot 3) : TaskStore partagé avec le service metaaid
        # + répertoire inbox du pont fichiers, lus depuis la connexion Reprise
        # (connections/metaai.json, clé bridge_root —
        # issue #267). Sans valeurs ou avec enabled:false → backend non
        # configuré, déclaré honnête, jamais routé ailleurs ; une connexion
        # incomplète est ignorée ici (le CLI affiche l'avertissement, pas de
        # repli silencieux de routage).
        self.metaai_values = metaai_values if isinstance(metaai_values, dict) else {}
        if metaai_retired_keys(self.metaai_values):
            raise ValueError('Connexion Meta AI : clé dav_root supprimée (#276) ; la renommer bridge_root.')
        self.metaai_tasks = None
        self.metaai_inbox = None
        if self.metaai_values and self.metaai_values.get('enabled', True) is not False:
            store_path = self.metaai_values.get('taskstore')
            bridge_root = metaai_bridge_root(self.metaai_values)
            if isinstance(store_path, str) and store_path.strip() and bridge_root:
                try:
                    self.metaai_tasks = metaai_taskstore.TaskStore(store_path)
                    self.metaai_inbox = Path(bridge_root).expanduser() / 'inbox'
                except (OSError, sqlite3.Error, ValueError):
                    self.metaai_tasks = None
                    self.metaai_inbox = None
        # Fonction de niveau module + ressources capturées : une méthode
        # liée retiendrait self (le finalizer ne tournerait qu'à la sortie
        # du processus). _safe_close est idempotent (close après close
        # lève sqlite3.Error, avalé).
        weakref.finalize(self, _close_bridge_databases, self.desktop_tasks, self.db, self.chatgpt_tasks, self.metaai_tasks)

    def reload_experts_manifest(self):
        """Recharge experts-manifest.json (validation stricte identique au
        démarrage ; lève ValueError sur schéma/type invalide) ainsi que la
        default_chain du routeur et le flag automatic_fallback (re-dérivé
        du manifeste sauf kwarg explicite)."""
        self.experts = load_experts_manifest()
        self.default_chain = load_default_chain()
        self.default_chains_by_kind = load_default_chains_by_kind()
        if not self.automatic_fallback_explicit:
            self.automatic_fallback_enabled = load_fallback_flag()
        return self.experts

    def close(self):
        pool = getattr(self, 'session_pool', None)
        if pool is not None:
            pool.close_all()
        self.desktop_tasks, tasks = None, self.desktop_tasks
        self.chatgpt_tasks, chatgpt = None, self.chatgpt_tasks
        self.metaai_tasks, metaai = None, self.metaai_tasks
        _close_bridge_databases(tasks, self.db, chatgpt, metaai)
        if chatgpt is not None:
            chatgpt.close()

    def _codex_catalog(self, force=False):
        """Catalogue de modèles Codex (#242, #253) : `model/list` via le proxy RPC.

        Cache TTL 30 s strictement par instance Bridge. Succès live → écriture
        du fichier last-known-good (`CATALOG_PATH`, atomique) ; un échec
        d'écriture est journalisé dans `error` sans invalider le catalogue
        live. Échec live → chargement du fichier : lisible avec au moins un
        modèle valide → `source='last_known'` (models et updated_at du
        fichier, erreur live préservée) ; absent/corrompu/vide →
        `source='unavailable'`, models vide. Le fichier n'est jamais réécrit
        depuis un contenu last-known (pas de réécriture circulaire).
        """
        now = time.monotonic()
        if not force and self._codex_catalog_cache is not None \
                and now - (self._codex_catalog_time or 0.0) < CODEX_CATALOG_TTL:
            return self._codex_catalog_cache
        models, error = [], None
        client = None
        try:
            client = Client(self.program, self.values)
            client.call('initialize', {'clientInfo': {'name': 'reprise-expert', 'version': VERSION},
                                       'capabilities': {'experimentalApi': True}})
            client.send({'method': 'initialized'})
            raw = client.call('model/list', {}).get('data') or []
            for item in raw:
                if isinstance(item, dict) and isinstance(item.get('model'), str) and item['model']:
                    models.append({'model': item['model'],
                                   'displayName': item.get('displayName'),
                                   'supportedReasoningEfforts': [
                                       effort.get('reasoningEffort') for effort in
                                       (item.get('supportedReasoningEfforts') or [])
                                       if isinstance(effort, dict) and effort.get('reasoningEffort')]})
        except (OSError, ValueError, TimeoutError, Unavailable) as exc:
            models, error = [], str(exc) or exc.__class__.__name__
        finally:
            if client is not None:
                client.close()
        if models:
            error = self._codex_catalog_save(models) or error
            entry = {'models': models, 'source': 'live',
                     'updated_at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'error': error}
        else:
            entry = self._codex_catalog_load(error) or {
                'models': [], 'source': 'unavailable',
                'updated_at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'error': error}
        self._codex_catalog_cache, self._codex_catalog_time = entry, now
        return entry

    @staticmethod
    def _codex_catalog_save(models):
        """Atomic 0600 last-known-good catalog persistence (#253)."""
        try:
            filesystem_guards.ensure_dir_0700(CATALOG_PATH.parent)
            payload = json.dumps({
                'models': models,
                'updated_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                'version': CODEX_CATALOG_VERSION,
            }, ensure_ascii=False, indent=1).encode('utf-8')
            filesystem_guards.atomic_write_0600(CATALOG_PATH, payload)
        except (OSError, ValueError) as exc:
            return f'catalog persistence failed: {exc}'
        return None

    @staticmethod
    def _codex_catalog_load(live_error=None):
        """Chargement last-known-good (#253) ; None si absent, corrompu ou sans modèle valide."""
        try:
            with open(CATALOG_PATH, 'r', encoding='utf-8') as handle:
                data = json.load(handle)
            models = [item for item in (data.get('models') or [])
                      if isinstance(item, dict) and isinstance(item.get('model'), str) and item['model']]
        except (OSError, ValueError):
            return None
        if not models:
            return None
        return {'models': models, 'source': 'last_known',
                'updated_at': data.get('updated_at'), 'error': live_error}

    def _codex_admit_model(self, catalog, model):
        """Admission d'un modèle codex explicite contre le catalogue (#242, #253).

        Modèle absent d'un cache valide → revalidation forcée unique ; toujours
        absent → ValueError AVANT toute création de requête ou insertion en
        base. Compromis #253 : contre un catalogue last-known, un modèle
        explicite de l'opérateur est admis alors que le compte actuel peut ne
        plus l'autoriser — le dispatch échouera alors clairement avec
        `engine_unavailable` au moment de l'inférence.
        """
        if not isinstance(model, str) or not model:
            raise ValueError('Unknown or unsupported model for backend codex')
        known = {item['model'] for item in catalog['models']}
        if model not in known:
            catalog = self._codex_catalog(force=True)
            known = {item['model'] for item in catalog['models']}
            if model not in known:
                if catalog['source'] == 'unavailable':
                    detail = f"codexd unreachable, {model!r} not in live catalog ({catalog.get('error') or 'model/list failed'})"
                elif catalog['source'] == 'last_known':
                    updated = catalog.get('updated_at') or 'unknown'
                    err = f"; codexd unreachable: {catalog['error']}" if catalog.get('error') else ''
                    detail = f"{model!r} not in stale last_known catalog (updated_at={updated}{err})"
                else:
                    err = f" ({catalog['error']})" if catalog.get('error') else ''
                    detail = f"{model!r} not in live catalog{err}"
                raise ValueError(f'Unknown or unsupported model for backend codex: {detail}')
        return catalog

    def _codex_route(self, catalog, preference):
        """Résolution ordonnée d'une route codex contre le catalogue (#242, #253).

        Premier candidat présent dans le catalogue ; effort prescrit validé
        contre `supportedReasoningEfforts` (repli medium, sinon le plus bas) ;
        accepte les sources 'live' et 'last_known', refuse 'unavailable' ;
        aucun candidat présent → ValueError, jamais de substitution silencieuse.
        """
        if catalog['source'] not in ('live', 'last_known'):
            raise ValueError(f'Codex model catalog unavailable (codexd unreachable): {catalog.get("error") or "model/list failed"}')
        available = {item['model']: item for item in catalog['models']}
        for candidate in CODEX_ROUTE_PREFERENCES[preference]:
            if candidate in available:
                return self._codex_route_effort(available[candidate], preference)
        if catalog['source'] == 'last_known':
            updated = catalog.get('updated_at') or 'unknown'
            err = f", codexd unreachable: {catalog['error']}" if catalog.get('error') else ''
            raise ValueError(f'No preferred Codex model in stale last_known catalog (updated_at={updated}{err}): '
                             + ', '.join(CODEX_ROUTE_PREFERENCES[preference]))
        raise ValueError('No preferred Codex model in live catalog: '
                         + ', '.join(CODEX_ROUTE_PREFERENCES[preference]))

    @staticmethod
    def _codex_route_effort(item, preference):
        efforts = item.get('supportedReasoningEfforts') or []
        prescribed = CODEX_EFFORT_PREFERENCES[preference]
        if not efforts:
            return {'model': item['model'], 'effort': prescribed}
        if prescribed in efforts:
            return {'model': item['model'], 'effort': prescribed}
        if 'medium' in efforts:
            return {'model': item['model'], 'effort': 'medium'}
        ranked = sorted(efforts, key=lambda effort: (CODEX_EFFORT_ORDER.get(effort, len(CODEX_EFFORT_ORDER)), effort))
        return {'model': item['model'], 'effort': ranked[0]}

    def _ironclaw_configured(self):
        try:
            ironclaw.validate_values(self.ironclaw_values)
        except ValueError:
            return False
        return True

    def _account_key(self, backend):
        return expert_slots.account_key(self.db, self.values, backend)

    def _retry_task_store(self, which):
        """Une seule tentative de reconstruction du TaskStore par appel (lot C
        #239) : un état Quick Apply/ChatGPT initialisable depuis l'init du pont
        doit redevenir utilisable sans redémarrer le bridge. Retourne True si
        le canal de retour est disponible après la tentative."""
        if which == 'desktop':
            if self.desktop_tasks is not None:
                return True
            try:
                self.desktop_tasks = TaskStore(self.desktop_state, self.root)
                return True
            except (OSError, sqlite3.Error, ValueError):
                self.desktop_tasks = None
                return False
        if which == 'metaai':
            if self.metaai_tasks is not None and self.metaai_inbox is not None:
                return True
            if not self.metaai_values or self.metaai_values.get('enabled', True) is False:
                return False
            try:
                self.metaai_tasks = metaai_taskstore.TaskStore(self.metaai_values['taskstore'])
                bridge_root = metaai_bridge_root(self.metaai_values)
                if not bridge_root:
                    raise KeyError('bridge_root')
                self.metaai_inbox = Path(bridge_root).expanduser() / 'inbox'
                return True
            except (OSError, sqlite3.Error, ValueError, KeyError):
                self.metaai_tasks = None
                self.metaai_inbox = None
                return False
        if self.chatgpt_tasks is not None:
            return True
        if not self.chatgpt_configured:
            return False
        try:
            self.chatgpt_tasks = TaskStore(self.chatgpt_state, self.root)
            return True
        except (OSError, sqlite3.Error, ValueError):
            self.chatgpt_tasks = None
            return False

    def _chatgpt_thread_owned(self, request_key):
        """Issue #260 : possession d'un thread ChatGPT pour un followup.

        Critère (validé) : une admission de CE projet dans le registre durable
        chatgpt_submissions (scope = str(root), même convention que
        chatgpt_quick.Endpoint) dont le reçu de dispatch est présent. Lecture
        seule, best effort : registre absent, base vide ou illisible = non
        possédé (ThreadNotOwned côté appelant), jamais d'exception. La
        correspondance de conversation reste prouvée au tour 2 par l'écho du
        prompt ; un id divergent observé est signalé dans le reçu, sans refus.
        """
        database = self.chatgpt_state / 'chatgpt.sqlite'
        if not database.is_file():
            return False
        try:
            ledger = sqlite_wal_kit.open_read_only(database, timeout=2)
        except sqlite3.Error:
            return False
        try:
            row = ledger.execute(
                'SELECT 1 FROM chatgpt_submissions'
                ' WHERE scope=? AND request_key=? AND dispatch_receipt IS NOT NULL',
                (str(self.root), request_key)).fetchone()
        except sqlite3.Error:
            return False
        finally:
            ledger.close()
        return row is not None

    def _lazy_claude_start(self):
        """Départ paresseux optionnel du daemon Quick Apply (lot C #239) :
        actif par défaut (#252, décision opérateur 13/12, #335), désactivable par la clé
        scheduler delegation_lazy_start=False ;
        sonde connect() seule ≤ 2 s, jamais de spawn (TODO : lancement daemon
        hors contrat pour l'instant). Retourne le dict de delegation_resume.
        lazy_start, ou None quand la sonde est désactivée ou impossible."""
        try:
            import delegation_resume
            if not delegation_resume.lazy_start_enabled(self.db):
                return None
            return delegation_resume.lazy_start(self.root, self.desktop_values)
        except Exception:
            return None

    def execution_mode(self, name, args):
        mode = args.get('mode', 'expertise')
        if not isinstance(mode, str) or mode not in ('expertise', 'implementation'):
            raise ValueError('Unknown delegation mode')
        if name in ('reprise_followup', 'codex_followup'):
            if not isinstance(args.get('thread_id'), str):
                raise ValueError('Owned Codex session required')
            row = self.db.execute('SELECT mode FROM expert_thread_modes WHERE scope=? AND id=?',
                                  (self.scope, args.get('thread_id'))).fetchone()
            stored = row[0] if row else 'expertise'
            if 'mode' in args and mode != stored:
                raise ValueError('Followup cannot change the original execution mode')
            mode = stored
        if mode == 'implementation':
            if name in ('reprise_delegate', 'reprise_followup') and args.get('backend') == 'chatgpt':
                raise ValueError('Backend chatgpt refused in v1: consultative expertise/review only, no implementation mode.')
            backend = args.get('backend', 'codex')
            if name not in ('reprise_delegate', 'reprise_followup') or 'implementation' not in (
                    backend_registry.entry(backend) or {}).get('modes', ()):
                raise ValueError('Implementation requires generic Codex or claude-code delegation tools')
            if backend == 'claude-code' and not self.claude_workspace_write:
                raise ValueError('claude-code implementation needs the operator grant --claude-code-workspace-write.')
        return mode

    def cancel_queue_waiters(self):
        with self._queue_cancel_lock:
            waiters = list(self._queue_waiters)
        for event in waiters:
            event.set()

    def _acquire_slot(self, name, args):
        return expert_slots.acquire_slot(self.db, self.experts, name, args)

    def _release_slot(self, slot):
        return expert_slots.release_slot(self.db, slot)

    def _release_terminal_slots(self):
        return expert_slots.release_terminal_slots(self.db, self.requests.scope)

    def _record_observed_refusal(self, backend, result):
        """Lot 3 #258 : tout refus déclencheur final (hors portes manifeste
        définitives) est journalisé via routing_events.record_refusal →
        veto refus-recent. Opt-in automatique ou non : l'observation est
        un fait, pas un choix de routage. Borné try/except : ne lève jamais."""
        try:
            import expert_router
            import routing_events
            if expert_router.is_trigger(result):
                resolved = backend or result.get('backend') or 'codex'
                if result.get('credit_exhausted'):
                    # Crédit d'un seul fournisseur (#706) : son refus n'écarte pas asi1,
                    # route automatique gratuite du même canal.
                    automatic = backend_registry.auto_route(resolved)
                    if automatic and automatic['provider'] != (result.get('route') or {}).get('provider'):
                        return
                routing_events.record_refusal(self.db, resolved, str(result.get('status')))
        except Exception:
            pass

    def _annotate_eligible(self, result, failed, explicit):
        """Ajoute eligible_backends à un refus déclencheur (#288 point 1).
        Lecture seule (expert_router.eligible_backends) ; une erreur de
        lecture n'altère jamais le refus d'origine."""
        try:
            import expert_router
            listed = expert_router.eligible_backends(self, failed, explicit=explicit)
        except Exception:
            return result
        return dict(result, eligible_backends=listed)

    def attempt_substitution(self, name, args, mode, attach, result, key=None, matter=None):
        """Substitution automatique de délégation, pilotée par le manifeste
        (automatic_fallback: true dans experts-manifest.json, confirmé par
        l'opérateur le 28/11, #298 ; champ absent = désactivée). Sur un refus déclencheur (quota_blocked, billing_unverified,
        engine_unavailable — hors portes manifeste définitives, jamais
        substituées), route vers le meilleur backend admissible, configuré et
        non exclu : cible explicite défaillante → external_rankings.route_choice ;
        aucune cible appelante → default_chain du manifeste, résolue au temps T.
        served par attach() sous le backend D'ORIGINE (limitation connue :
        le contexte de l'événement n'est pas re-threadé vers le backend servi).
        Aucun candidat → refus d'origine retourné INCHANGÉ (de même qu'une
        exception du backend servi : le refus d'origine est retourné inchangé
        pour que l'appelant termine la requête proprement). Une substitution
        effective journalise routing_substituted (requested_route ET
        served_route non nuls) et porte automatic_fallback/requested_route/
        served_route sur le résultat. Une seule substitution par délégation :
        un échec du backend servi n'est jamais re-substitué ici."""
        if not isinstance(result, dict):
            return result
        import expert_router
        if not expert_router.is_trigger(result):
            return result
        explicit = args.get('backend') is not None
        failed = args.get('backend') or result.get('backend') or 'codex'
        # #288 point 1 : backends éligibles calculés AVANT le retour anticipé
        # (présents drapeau off), sans dispatch ; le refus d'origine les porte.
        result = self._annotate_eligible(result, failed, explicit)
        if not self.automatic_fallback_enabled:
            return result
        # L'implémentation (codex, ou worker claude-code #315) n'est jamais
        # substituée : un écrivain ne se remplace pas par un autre en silence.
        if mode == 'implementation':
            return result
        # #310 (30/11) : une route dsh/autoclaw nommée défaillante peut être
        # substituée, comme tout backend, mais seulement par une route
        # automatique admissible (free/included) d'un AUTRE backend (la cible
        # défaillante est exclue : jamais une autre route du même backend) ; la
        # route nommée et la route servie sont portées par le reçu.
        if explicit:
            served = expert_router.substitute_for_target(self, failed)
        else:
            served = expert_router.chain_candidates(self, self.default_chain, exclude=failed)
        if served is None or served == failed:
            return result
        dispatch_args = dict(args)
        dispatch_args['backend'] = served
        # Le modèle demandé appartient au catalogue de la cible défaillante :
        # retiré sans condition (un élu codex refuserait un modèle claude-code).
        dispatch_args.pop('model', None)
        # #310 : les routes nommées appartiennent à la cible défaillante ; un
        # backend à routes élu reçoit SA route automatique, sans effort (Morph
        # Flash refuse reasoning_effort, #81).
        requested_detail = self._route_detail(failed, args)
        dispatch_args.pop('dsh_route', None)
        dispatch_args.pop('autoclaw_route', None)
        served_detail = None
        if backend_registry.routed(served):
            route = expert_router.auto_route_ready(self, served)
            if not route:
                return result
            dispatch_args['dsh_route' if served == 'dsh' else 'autoclaw_route'] = dict(route)
            served_detail = self._route_detail(served, dispatch_args)
        # Budgets non admis par le servi (#298) : le délai demandé à la cible
        # ne doit pas rendre la substitution impossible (BudgetNotSupported).
        admitted = BACKEND_BUDGETS.get(served, ())
        for budget in BUDGET_ARGUMENTS.values():
            if budget not in admitted:
                dispatch_args.pop(budget, None)
        slot_args = dict(dispatch_args, request_key=key or args.get('request_key'))
        served_slot = None
        try:
            served_slot = self._acquire_slot(name, slot_args)
            if served_slot is None:
                return result
            material = matter or self._review_matter(dispatch_args, served, mode)
            served_result = self._call(name, dispatch_args, on_turn=attach,
                                       **({'matter': material} if material else {}))
            if material and isinstance(served_result, dict):
                served_result = dict(served_result, review_source=dict(material['source']))
        except Exception:
            # L'appelant finit la requête avec le refus d'origine inchangé.
            return result
        finally:
            if served_slot is not None:
                self._release_slot(served_slot)
        if isinstance(served_result, dict) and served_result.get('status') == 'busy':
            return result
        # Lot 3 #258 : le refus du backend servi est observé lui aussi (attribué
        # au servi, pas à la cible d'origine) — un échec du servi n'est jamais
        # réessayé silencieusement au tour suivant (veto refus-recent).
        self._record_observed_refusal(served, served_result)
        expert_router.trace_substitution(
            self, name, failed, served, level=args.get('level'),
            request_key=key or args.get('request_key'), thread_id=args.get('thread_id'),
            reason=f'automatic fallback: {failed} refused ({result.get("status")})',
            requested_route=requested_detail, served_route=served_detail)
        import external_rankings
        import routing_events
        # Une machine nommée (#770) n'a pas d'équivalent : dire que la réponse vient d'ailleurs, et pourquoi.
        if (result.get('credit_exhausted') or failed == 'remote-ssh') and isinstance(served_result, dict):
            served_result = dict(served_result, substitution_warning=result.get('reason'))
        return expert_router.annotate(
            served_result, failed, served, requested_detail, served_detail,
            reason='refusal:%s' % result.get('status'),
            served_billing=routing_events.billing_class(self.db, served, served_detail),
            price_basis='corroborated' if external_rankings.route_metrics(self.db, served)['price_per_mtok'] is not None
            else 'none')

    def _handoff_origin(self, session_id):
        """Session DSH créée par Reprise (dsh_expert_routes ou reçu de délégation) : {'request_key'} ; sinon None."""
        try:
            owned = self.db.execute('SELECT 1 FROM dsh_expert_routes WHERE scope=? AND id=?',
                                    (self.scope, session_id)).fetchone()
            row = self.db.execute('''SELECT r.request_key FROM delegation_requests r LEFT JOIN delegation_turns t
                  ON t.scope=r.scope AND t.request_key=r.request_key
                WHERE r.scope=? AND COALESCE(t.thread_id, json_extract(r.result,'$.thread_id'))=?
                ORDER BY r.rowid ASC LIMIT 1''', (self.requests.scope, session_id)).fetchone()
        except sqlite3.Error:
            return None
        if not owned and not row:
            return None
        return {'request_key': row[0] if row else None}

    @staticmethod
    def _route_detail(backend, args):
        """Route nommée d'un backend à routes (provider, model, classe déclarée), ou None."""
        route = (args or {}).get('dsh_route' if backend == 'dsh' else 'autoclaw_route')
        if not backend_registry.routed(backend) or not isinstance(route, dict):
            return None
        return {'provider': route.get('provider'), 'model': route.get('model'),
                'billing': backend_registry.route_billing_of(backend, route)}

    def _verify_source(self):
        if self.caller_backend == 'dsh':  # tour lancé par Reprise : le temps de ces tests ne compte pas dans son délai
            return reprise_verify.DSH_TURN
        return self.client_source or ('clientInfo' if self.client_name else None)

    def call(self, name, args):
        if name not in self.allowed_tools:
            raise ToolNotEnabled(name)
        if name == 'reprise_quotas':
            if not isinstance(args, dict) or args.keys() - {'engine', 'refresh'} or not isinstance(args.get('refresh', False), bool):
                raise ValueError('Invalid quota observation arguments')
            import quota_knowledge
            import routing_events
            engine = args.get('engine', 'codex-server')
            settings = self.values if engine in ('codex-server', 'codex-parent') else self.desktop_values if engine == 'claude-desktop' else {}
            qk = quota_knowledge.status(self.db, engine, settings, refresh=args.get('refresh', False))
            if (engine in ('codex-cli', 'codex-server')
                    and isinstance(qk, dict)
                    and qk.get('freshness') == 'recent_read'
                    and qk.get('observation_status') == 'observed'):
                try:
                    routing_events.populate_from_quota(self.db, qk)
                except Exception:
                    pass
            return {'status': 'finished', 'automatic_fallback': False, 'quota_knowledge': qk}
        if name == 'wait_result':
            return self.wait_result(args)
        if name == 'reprise_stream':
            return self.read_stream(args)
        if name == 'reprise_verify':
            # #327 : hors slot d'inférence, hors registre de délégation (aucun jeton de modèle).
            return reprise_verify.submit(self.db_path.parent, self.root, args,
                                         harness=getattr(self, 'client_name', None),
                                         harness_source=self._verify_source())
        if name == handoff_service.TOOL:
            # #335 lot 2 : lecture locale du journal, hors slot d'inférence et hors registre de délégation.
            return handoff_service.call(self.db_path.parent, self.root, args,
                                        sessions_dir=self.handoff_sessions_dir, reprise_origin=self._handoff_origin)
        if name in memory_mcp.TOOL_NAMES:
            # D07 Phase 2 : mémoire inter-harness locale, hors slot d'inférence et hors registre de délégation.
            return memory_mcp.call(
                self.db_path.parent, self.root, name, args,
                client_name=getattr(self, 'client_name', None),
                client_source=getattr(self, 'client_source', None),
                vault_root=Path(__file__).resolve().parent,
            )
        if name == 'reprise_requests':
            return self._lookup_requests(args)
        if name == 'reprise_reconcile':
            return self._reconcile(args)
        if name in ('reprise_backends', 'reprise_experts_list', 'reprise_health', 'reprise_history', 'reprise_resume'):
            return self._call(name, args)
        if name == 'reprise_notifications':
            return self._notifications(args)
        if name == 'approval_list':
            return self._approval_list(args)
        if name == 'approval_respond':
            return self._approval_respond(args)
        if not isinstance(args, dict):
            raise ValueError('Object arguments required')
        args = enforce_fresh_context(name, args)  # #653 : avant tout créneau ou reçu
        if name in INFERENCE_TOOLS and (
                args.get('request_key') is None or isinstance(args['request_key'], str) and not args['request_key'].strip()):
            # #682 (décision opérateur 23/12) : une clé oubliée est générée et rendue, pas refusée.
            generated = 'auto-' + uuid.uuid4().hex
            result = self.call(name, dict(args, request_key=generated))
            return (dict(result, request_key_generated=True) if result.get('request_key') == generated else result)
        # #646 : verify reste hors de l'identité de la requête : le basculer ne doit pas
        # permettre de relancer une demande encore incertaine.
        verify = None
        if 'verify' in args:
            if name != 'reprise_delegate' or args['verify'] not in reprise_verify.LEVELS:
                raise ValueError('verify: targeted or full, reprise_delegate only')
            verify = args['verify']
            args = {k: v for k, v in args.items() if k != 'verify'}
        stream_push = False
        if 'stream' in args:
            if name not in INFERENCE_TOOLS or type(args['stream']) is not bool:
                raise ValueError('stream: boolean, inference tools only')
            stream_push = args['stream']
            args = {k: v for k, v in args.items() if k != 'stream'}
        if name == 'reprise_delegate' and 'filePaths' in args:
            args = dict(args, filePaths=project_file_paths(self.root, args['filePaths']))
        if name == 'reprise_delegate' and 'images' in args and args.get('backend') == 'metaai':
            args = dict(args, images=metaai_bundle.validate_image_paths(self.root, args['images']))
        return_mode = args.get('return_mode', 'full')
        if name in INFERENCE_TOOLS:
            if return_mode not in ('full', 'receipt'):
                raise ValueError('Invalid return_mode')
        elif 'return_mode' in args:
            raise ValueError('return_mode requires an inference tool')
        # #646 : un tour détaché garde son créneau jusqu'au terminal.
        detached, busy = None, False
        if args.get('backend') in dsh_jobs.DETACHABLE and name in INFERENCE_TOOLS:
            dsh_jobs.settle_all(self.db_path)
            detached = dsh_jobs.job(self.db, str(self.root), args.get('request_key'))
            busy = (name == 'reprise_followup' and isinstance(args.get('thread_id'), str)
                    and dsh_jobs.running_on_thread(self.db, str(self.root), args['thread_id'],
                                                   args.get('request_key')))
        slot = None
        queue_wait_ms = None
        if not busy and detached is not None:
            # Rejeu d'une clé détachée déjà admise : ne prend aucun slot réel devant la file.
            slot = (args['backend'], '', '')
        elif not busy:
            waiter_cancel = getattr(self._call_cancel, 'event', None) or threading.Event()
            with self._queue_cancel_lock:
                self._queue_waiters.add(waiter_cancel)
            try:
                queued = expert_queue.enqueue_or_wait(
                    self.db, self.experts, name, args, owner=self.owner,
                    cancel=waiter_cancel, acquire_fn=self._acquire_slot)
            finally:
                with self._queue_cancel_lock:
                    self._queue_waiters.discard(waiter_cancel)
            if queued['status'] == 'acquired':
                slot = queued['slot']
                queue_wait_ms = int(round(float(queued.get('waited_seconds', 0.0)) * 1000))
            elif queued['status'] != 'busy':
                code = queued.get('reason_code') or queued['status']
                reasons = {
                    'queue_full': 'Backend queue is full; bounded backpressure refused admission without dispatch.',
                    'queue_timeout': 'Waited in bounded FIFO queue until deadline; no slot freed, no dispatch.',
                    'cancelled': 'Queue wait cancelled before slot acquisition; no dispatch.',
                }
                return {'status': queued['status'], 'reason_code': code,
                        'backend': queued.get('backend'), 'automatic_retry': False, 'dispatched': False,
                        'waited_seconds': queued.get('waited_seconds', 0.0),
                        'reason': reasons.get(queued['status'], 'Backend busy; no automatic retry.')}
        if slot is None:
            return {'status': 'busy', 'reason_code': 'bridge_busy',
                    'automatic_retry': False, 'dispatched': False,
                    'reason': 'Bridge busy: one active expertise per state directory; no automatic retry.'}
        # Porte opportuniste (lot C #239) : l'appel admis sert de point de
        # rendez-vous pour la reprise observe-only des jobs dus. Borne interne
        # de run_due (budget 2 s), total try/except : ne lève jamais.
        try:
            import delegation_resume
            delegation_resume.run_due(self.db)
        except Exception:
            pass
        unanswered = None  # source d'une revue : son worktree créé est retiré si l'expert ne répond pas
        try:
            clean = {k: v for k, v in args.items() if k not in ('request_key', 'parent_request_key', 'return_mode')}
            mode = self.execution_mode(name, clean)
            if clean.get('backend') == 'foundation-models':
                validate_key(args.get('request_key'))
                if args.get('parent_request_key') is not None:
                    validate_key(args['parent_request_key'])
            preflight_result = self._call(name, clean, preflight=True)
            if clean.get('backend') == 'foundation-models' and preflight_result is not None:
                known = self.db.execute('SELECT 1 FROM delegation_requests WHERE scope=? AND request_key=?',
                                        (self.requests.scope, args.get('request_key'))).fetchone()
                if not known:
                    # Lot 3 #258 : ce refus ne passe jamais par le tour réel
                    # (court-circuit preflight) — observation ici, avant retour.
                    self._record_observed_refusal(clean.get('backend'), preflight_result)
                    import expert_router
                    if expert_router.is_trigger(preflight_result):
                        preflight_result = self._annotate_eligible(
                            preflight_result, 'foundation-models', True)
                    return preflight_result
            key = args.get('request_key')
            payload = {'tool': name, **clean}
            matter = self._review_matter(clean, clean.get('backend'), mode)  # #675 : lue une fois
            by_issue = matter is not None and 'issue' in clean
            unanswered = matter['source'] if by_issue else None
            evidence_files = (list(args.get('filePaths') or []) + list(args.get('images') or [])
                              if isinstance(args.get('filePaths') or [], list) and isinstance(args.get('images') or [], list)
                              and args.get('images') else args.get('filePaths'))
            payload['file_evidence'] = (matter['evidence'] if by_issue else
                                        file_evidence(self.root, args.get('paths'), evidence_files)
                                        if mode == 'expertise' else [])
            parent = args.get('parent_request_key')
            if name in ('reprise_followup', 'codex_followup') and parent is None:
                own = self.db.execute('SELECT parent FROM delegation_requests WHERE scope=? AND request_key=?', (self.requests.scope, key)).fetchone()
                row = self.db.execute("SELECT r.request_key FROM delegation_requests r LEFT JOIN delegation_turns t ON r.scope=t.scope AND r.request_key=t.request_key WHERE r.scope=? AND (json_extract(r.result,'$.thread_id')=? OR t.thread_id=?) ORDER BY r.rowid DESC LIMIT 1", (self.requests.scope, args.get('thread_id'), args.get('thread_id'))).fetchone()
                parent = own[0] if own else row[0] if row else None
            # Le diff n'est pas un fichier que la réconciliation saurait relire.
            before_evidence = [] if by_issue else payload['file_evidence']
            if mode == 'implementation':
                known = self.db.execute('SELECT 1 FROM delegation_requests WHERE scope=? AND request_key=?',
                                        (self.requests.scope, key)).fetchone()
                if not known:
                    try:
                        before_evidence = file_evidence(self.root, args.get('paths'), evidence_files)
                    except OSError as error:
                        raise ValueError('Implementation input unavailable; no request admitted') from error
            existing = self.requests.begin(key, payload, parent, owner=self.owner)
            if existing:
                pointer = existing.get('request_key', key)
                completion = (self._desktop_completion(pointer, existing.get('backend'))
                              if existing.get('backend') in ('claude-desktop', 'chatgpt')
                              and existing.get('admission_only') else None)
                if return_mode == 'receipt':
                    manifest = self.requests.lookup({'request_key': pointer, 'view': 'receipt'})
                    if existing.get('dispatch') == dsh_jobs.DISPATCH and existing.get('status') == 'admitted':
                        return self._admitted_manifest(manifest, existing)
                    if completion:
                        manifest.update(completion)
                    else:
                        # The lookup status only says the receipt was found, not how the delegation ended.
                        self._tag(manifest, existing)
                    return manifest
                return self._bounded_full(pointer, existing | completion if completion else existing)
            # Exceptions or process exit leave a durable uncertain attempt.
            def attach(event):
                context = {'scope': self.scope, 'backend': clean.get('backend', 'codex'),
                           'mode': mode, 'file_evidence': before_evidence}
                self.requests.attach(key, dict(event, owner=self.owner, context=context))
            patch_root = matter['worktree'] if by_issue else self.root
            baseline = patch_check.head(patch_root)  # #303 : baseline d'admission des patchs rendus
            detach = None
            # Voie opérateur (CLI, #441) : pas de délai MCP, et l'app lit la réponse au retour
            # (PilotageChat.swift) ; elle reste synchrone.
            verify_options = {'allowed': 'reprise_verify' in self.allowed_tools, 'harness': self.client_name,
                              'harness_source': self.client_source or ('clientInfo' if self.client_name else None)}
            if (return_mode == 'receipt' and clean.get('backend') in dsh_jobs.DETACHABLE
                    and self.client_source != 'cli'):
                detach = {'evidence': before_evidence, 'baseline': baseline, 'mode': mode, 'verify': verify,
                          'verify_allowed': verify_options['allowed'], 'harness': verify_options['harness'],
                          'harness_source': verify_options['harness_source']}
            if queue_wait_ms is not None:
                expert_queue.record_wait(self.db, self.requests.scope, key, queue_wait_ms)
            self._chain_matter = None
            emitter = (self._stream_emitter if stream_push else None)
            stream_writer = delegation_stream.StreamWriter(self.db, self.requests.scope, key, on_emit=emitter)
            try:
                result = self._call(name, clean, on_turn=attach, on_stream=stream_writer.append,
                                    **({'detach': detach} if detach else {}),
                                    **({'matter': matter} if matter else {}))
                self._record_observed_refusal(clean.get('backend'), result)
                result = self.attempt_substitution(name, clean, mode, attach, result, key, matter)
            finally:
                self.requests.release(key, self.owner)
            if result.get('dispatch') != dsh_jobs.DISPATCH or result.get('status') != 'admitted':
                stream_writer.finish(result.get('status') or 'finished')
            matter = matter or self._chain_matter
            if matter:
                result = dict(result, review_source=dict(matter['source']))
            if by_issue:  # la réponse vaut pour la version relue, nommée dans review_source
                changed = False
                if review_worktree.changed(matter, self.db_path.parent, self.root, clean.get('paths')):
                    result['review_source']['changed_during_review'] = True
            else:
                try:
                    changed = before_evidence != file_evidence(self.root, args.get('paths'), evidence_files)
                except (ValueError, OSError):
                    changed = True
            running = result.get('dispatch') == dsh_jobs.DISPATCH and result.get('status') == 'admitted'
            if unanswered is not None:
                # Tour détaché : le runner tranche à la fin. Réponse différée : l'expert a déjà toute la matière.
                if not running and (result.get('status') != 'finished' or result.get('response') is None):
                    review_worktree.release(result['review_source'])
                unanswered = None
            if running:
                # #646 : entrées et patch sont vérifiés par le runner au terminal.
                slot = (result['backend'], '', '')
                result = self.requests.finish(key, dict(result, admission_only=True))
                return self._admitted_manifest(
                    self.requests.lookup({'request_key': key, 'view': 'receipt'}), result)
            if changed and mode == 'implementation':
                result = dict(result, project_files_changed=True)
            elif changed and result.get('backend') == 'foundation-models' and (
                    (result.get('status') == 'apple_input_invalid' and result.get('process_started') is False) or
                    (result.get('status') == 'apple_process_failed' and result.get('process_reaped') is True)):
                # Input changes cannot invalidate proof that no process started or that it was reaped.
                result = dict(result, input_changed=True)
            elif changed:
                result = dict(result, status='needs_review', original_status=result.get('status'),
                              original_reason=result.get('reason'),
                              reason='Input files changed during delegation; result requires reconciliation.', input_changed=True)
            if (result.get('backend') or clean.get('backend')) in ('claude-desktop', 'chatgpt', 'metaai', autoclaw_app.BACKEND) \
                    and result.get('status') in ('finished', 'admitted') \
                    and result.get('response') is None:
                # A desktop submission is only admitted: the MCP round-trip (submit_result) completes it.
                # Backend SERVI (posé par le handler) : une admission d'un
                # backend atteint par substitution doit aussi être marquée.
                result = dict(result, admission_only=True)
            if result.get('admission_only'):
                # Réponse différée (wait_result / reprise_requests) : un bundle Meta AI fixe sa propre baseline.
                baseline_ref = (result.get('bundle') or {}).get('commit') or baseline
                result = dict(result, patch_baseline=baseline_ref) if baseline_ref else result
            else:
                result = self._with_patch_check(result, result.get('response'), baseline, patch_root)
            if verify and result.get('admission_only'):
                result = dsh_jobs.unavailable(result, verify, 'Tour non terminé à la réponse ; appeler '
                                              'reprise_verify après sa réception.')
            elif verify and result.get('status') == 'finished':
                # Worker claude-code : c'est le worktree de l'issue qui a été modifié.
                result = dsh_jobs.attach_verify(result, self.db_path.parent, self.root, verify,
                                                issue=clean.get('issue'), **verify_options)
            result = self.requests.finish(key, result)
            if return_mode == 'receipt':
                return self._tag(self.requests.lookup({'request_key': key, 'view': 'receipt'}), result)
            return self._bounded_full(key, result)
        finally:
            if unanswered is not None:  # rejeu d'une clé connue, ou échec avant tout résultat
                review_worktree.release(unanswered)
            self._release_slot(slot)

    @staticmethod
    def _admitted_manifest(manifest, result):
        """#646 : reçu d'un tour détaché, avec l'appel suivant."""
        manifest.update({k: result.get(k) for k in ('status', 'response', 'next_call', 'backend',
                                                    'dispatch', 'runner_pid', 'automatic_fallback')})
        manifest['next_action'] = 'wait_result'
        return manifest

    def _review_matter(self, args, backend, mode='expertise'):
        """#675 : diff d'un worktree d'issue, et `paths` pour les adaptateurs qui n'en envoient pas le contenu.

        #682 : un dossier de `paths` passe aussi par ici, sauf pour codex qui l'ouvre lui-même."""
        issue, paths = args.get('issue'), args.get('paths')
        if mode != 'expertise' or (issue is None and not (paths and (
                backend in review_worktree.NO_CONTENT
                or backend not in (None, 'codex') and review_worktree.has_folder(self.root, paths)))):
            return None
        return review_worktree.collect(self.db_path.parent, self.root, issue, args.get('paths'))

    def _with_patch_check(self, payload, response, baseline, root=None):
        """#303 : verdict git apply --check (ou CHERCHER/REMPLACER Meta AI, jamais appliqué) ; sans patch, inchangé."""
        text = patch_check.response_text(response)
        if patch_check.extract_diff(text) is None and not patch_check.extract_replacements(text):
            return payload
        verdict = patch_check.check(root or self.root, text, baseline)
        return payload if verdict is None else dict(payload, patch_check=verdict)

    def wait_result(self, args, cancel=None):
        if 'wait_result' not in self.allowed_tools:
            raise ToolNotEnabled('wait_result')
        wait_arguments(args)
        ignored = expert_readonly.ignored_wait_arguments(args)
        result = self._wait_result({k: v for k, v in args.items() if k in expert_readonly.WAIT_ARGUMENTS}, cancel)
        # #682 : un argument inconnu ne change pas une lecture ; il est signalé, pas refusé.
        return dict(result, ignored_arguments=ignored) if ignored and result is not None else result

    def _wait_result(self, args, cancel=None):
        key = args.get('request_key')
        backend = None
        if reprise_verify.is_key(key):
            _, seconds = wait_arguments(args)
            return reprise_verify.wait(self.db_path.parent, key, seconds, cancel)
        if key is not None:
            # Revue MAJEUR 6 : lecture thread-safe (connexion read-only dédiée)
            # et non self.requests, lié à la connexion du thread principal.
            # Partition identique à l'écrivain : Store(scope=str(self.root)),
            # PAS self.scope (digest sha256 réservé aux tables expert_*).
            previous = _ledger_backend(self.db_path, str(self.root), key)
            if previous in dsh_jobs.DETACHABLE or expert_readonly.has_dsh_job(self.db_path, str(self.root), key):
                return expert_readonly.dsh_wait_result(self, args, cancel=cancel)
            if previous in ('metaai', autoclaw_app.BACKEND):
                return expert_readonly.metaai_wait_result(self, args, cancel=cancel, backend=previous)
            if previous and previous not in ('claude-desktop', 'chatgpt'):
                return expert_readonly.ledger_wait_result(self, args, backend=previous)
            backend = 'chatgpt' if previous == 'chatgpt' else 'claude-desktop'
        state = self.chatgpt_state if backend == 'chatgpt' else self.desktop_state
        return wait_for_result(state, self.root, args, cancel, backend=backend or 'claude-desktop',
                               ledger=(self.db_path, str(self.root)))

    def _task_snapshot(self, key, backend='claude-desktop'):
        return expert_readonly.task_snapshot(self, key, backend=backend, task_store_cls=TaskStore)

    def _metaai_snapshot(self, key, previous, backend='metaai'):
        return expert_readonly.metaai_snapshot(self, key, previous, backend)

    def _lookup_requests(self, args):
        return expert_readonly.lookup_requests(self, args)

    def _notifications(self, args):
        return expert_readonly.notifications(self, args)


    @staticmethod
    def _tag(manifest, result):
        """A receipt manifest reports the delegation status, not the lookup status."""
        manifest['status'] = result['status']
        if result['status'] == 'admitted' and (result.get('next_call') or {}).get('tool') == 'wait_result':
            # #682 : une admission n'est pas une réponse à collecter.
            manifest.update(next_action='wait_result', next_call=result['next_call'])
        manifest.update({k: result[k] for k in ('verify', 'verify_request_key') if k in result})
        return manifest

    def _desktop_completion(self, pointer, backend='claude-desktop'):
        """Project a committed connector response without reserving its delivery."""
        snapshot = self._task_snapshot(pointer, backend)
        if snapshot is None or not snapshot['completed']:
            return None
        manifest, _ = receipt_view(snapshot)
        return {'status': 'finished', 'response': snapshot['result']['answer'],
                'result_sha256': manifest['result_sha256'], 'completed': True}

    def _bounded_full(self, key, result):
        """Deliver a full-mode result unchanged up to FULL_RESULT_LIMIT, else its durable manifest."""
        if len(json.dumps(result, ensure_ascii=False)) <= FULL_RESULT_LIMIT:
            return result
        manifest = self.requests.lookup({'request_key': key, 'view': 'receipt'})
        if not manifest['available']:
            return result
        return dict(self._tag(manifest, result), truncated=True, return_mode_effective='receipt',
                    reason='Result exceeds the full-mode delivery limit; read it with reprise_requests view=page or view=full (or delegation_collect.py).')

    def _effective_call_chain(self):
        """Sauts déjà faits, appelant compris ; un même backend peut y figurer plusieurs fois."""
        if self.caller_backend and self.call_chain[-1:] != (self.caller_backend,):
            return self.call_chain + (self.caller_backend,)
        return self.call_chain

    def _next_call_chain(self, target):
        return self._effective_call_chain() + (target,)

    def _delegation_guard(self, backend):
        """Trois sauts au plus (#661). Un agent peut se redemander un travail à lui-même : chaque saut
        compte, donc la chaîne s'arrête toujours (décision opérateur 27/12, #767)."""
        effective = self._effective_call_chain()
        if len(effective) >= MAX_DELEGATION_DEPTH:
            return {'status': 'refused', 'reason_code': 'delegation_depth_exceeded',
                    'backend': backend, 'depth': len(effective), 'max_depth': MAX_DELEGATION_DEPTH,
                    'call_chain': list(effective), 'automatic_fallback': False, 'dispatched': False,
                    'reason': 'Profondeur maximale de délégation atteinte (%d sauts : %s) : %s refusé. '
                              'Faire ce travail dans ce tour.' % (
                                  MAX_DELEGATION_DEPTH, ' → '.join(effective), backend)}
        return None

    def read_stream(self, args, cancel=None):
        key, after_seq, limit, wait_seconds = stream_arguments(args)
        return delegation_stream.wait_chunks(
            self.db_path, self.requests.scope, key,
            after_seq=after_seq, limit=limit, wait_seconds=wait_seconds, cancel=cancel)

    def _call(self, name, args, *, preflight=False, on_turn=None, on_stream=None, detach=None, matter=None):
        if name not in ('reprise_backends', 'reprise_experts_list', 'reprise_delegate', 'reprise_followup', 'codex_review', 'codex_followup', 'reprise_resume', 'reprise_history', 'reprise_health') or not isinstance(args, dict):
            raise ValueError('Unknown tool or invalid arguments')
        if name == 'reprise_health':
            if args:
                raise ValueError('No arguments expected')
            return {'status': 'finished', 'automatic_fallback': False,
                    **reprise_health.summarize(self.root)}
        if name == 'reprise_resume':
            if args:
                raise ValueError('No arguments expected')
            return {'status': 'finished', 'resumable': reprise_logs.resumable(),
                    'automatic_fallback': False}
        if name == 'reprise_history':
            allowed = {'limit'}
            if args.keys() - allowed:
                raise ValueError('Invalid arguments')
            return {'status': 'finished', 'automatic_fallback': False,
                    **reprise_logs.history(limit=args.get('limit', 20))}
        if name == 'reprise_backends':
            if args:
                raise ValueError('No arguments expected')
            return expert_readonly.backends_payload(self, apple_expert)
        if name == 'reprise_experts_list':
            if args:
                raise ValueError('No arguments expected')
            return expert_readonly.experts_list_payload(self, apple_expert, EXPERTS_MANIFEST_PATH)
        allowed = {'question', 'thread_id'} if name in ('codex_followup', 'reprise_followup') else {'question', 'paths'}
        if name == 'reprise_followup':
            allowed |= {'backend', 'model', 'mode', 'dsh_route', 'allow_non_private'}
            allowed |= {'autoclaw_route'}  # #321
        if name == 'reprise_delegate':
            allowed |= {'kind', 'level', 'backend', 'model', 'chatId', 'filePaths', 'mode', 'issue', 'bundle', 'images', 'dsh_route'}
            allowed |= {'autoclaw_route'}  # #321
            allowed |= {'machine'}  # #770
            allowed |= {'allow_non_private'}  # #341 lot 4 : opt-in route non privée (Google AI Studio)
        allowed |= set(POLICY_PROPERTIES)
        if (args.keys()-allowed or not isinstance(args.get('question'), str)
                or not args['question'].strip() or len(args['question']) > QUESTION_MAX_CHARS):
            raise ValueError('Invalid question or arguments')
        mode = self.execution_mode(name, args)
        routing = {}
        backend = args.get('backend')
        no_route_info = None
        if backend is None:
            if name == 'reprise_delegate' and mode != 'implementation':
                kind_for_route = args.get('kind')
                kind_chains = getattr(self, 'default_chains_by_kind', None) or {}
                selected_chain = kind_chains.get(kind_for_route) or self.default_chain
                if selected_chain:
                    import expert_router
                    allow_async = kind_for_route in ('batch', 'review')
                    picked = expert_router.chain_candidates(self, selected_chain, allow_async=allow_async)
                    if picked == 'chatgpt' and len(args['question']) > 19000:
                        picked = expert_router.chain_candidates(
                            self, selected_chain, exclude=('chatgpt',), allow_async=allow_async)
                    if picked is None:
                        no_route_info = (kind_for_route, list(selected_chain))
                    else:
                        backend = picked
                else:
                    backend = 'codex'
            else:
                backend = 'codex'
        if no_route_info is not None:
            kind_for_route, selected_chain = no_route_info
            if kind_for_route not in MODES or args.get('level', 'standard') not in ('standard', 'deep'):
                raise ValueError('Invalid delegation kind or level')
            if 'allow_non_private' in args and type(args['allow_non_private']) is not bool:
                raise ValueError('allow_non_private must be a boolean')
            if 'issue' in args and (type(args['issue']) is not int or args['issue'] < 1):
                raise ValueError('issue (positive integer): required for claude-code implementation, optional for '
                                 'expertise (worktree under review), not valid otherwise')
            if 'model' in args:
                raise ValueError('Explicit backend required when passing model')
            if args.keys() & {'chatId', 'filePaths'}:
                raise ValueError('chatId and filePaths are only valid with backend claude-desktop')
            if 'dsh_route' in args:
                raise ValueError('dsh_route is only valid with backend dsh')
            if 'autoclaw_route' in args:
                raise ValueError('autoclaw_route is only valid with backend autoclaw')
            if 'machine' in args:
                raise ValueError('machine is only valid with backend remote-ssh')
            if 'bundle' in args:
                raise ValueError('bundle is only valid with reprise_delegate backend metaai')
            if 'images' in args:
                raise ValueError('images is only valid with reprise_delegate backend metaai')
            return self._annotate_eligible(
                {'status': 'no_admissible_route', 'automatic_fallback': False, 'dispatched': False,
                 'selected_chain': selected_chain,
                 'reason': (f'Aucune route automatique admissible pour kind={kind_for_route} '
                            f'(chaîne : {", ".join(selected_chain)}).')},
                None, False)
        if name in ('reprise_delegate', 'reprise_followup', 'codex_review', 'codex_followup'):
            cycle_refusal = self._delegation_guard(backend)
            if cycle_refusal is not None:
                return cycle_refusal
        worker = backend == 'claude-code' and mode == 'implementation'
        if (worker and name == 'reprise_delegate' and 'issue' not in args) or ('issue' in args and (
                name != 'reprise_delegate' or (mode == 'implementation' and not worker)
                or type(args['issue']) is not int or args['issue'] < 1)):
            raise ValueError('issue (positive integer): required for claude-code implementation, optional for '
                             'expertise (worktree under review), not valid otherwise')
        # #292 : enum dérivé du registre unique (handler déclaré), lu
        # directement — pas via EXPERTS_HANDLED_BACKENDS, que la porte
        # « sans handler » ci-dessous consulte.
        if not backend_registry.handler(backend):
            raise ValueError('Unknown expertise backend')
        codex_catalog = None
        if 'model' in args:
            if backend == 'codex':
                # Admission dynamique (#242, #253) : source de vérité = catalogue
                # live ou last-known persisté ; jamais de liste figée.
                codex_catalog = self._codex_admit_model(self._codex_catalog(), args['model'])
            elif backend == 'antigravity-cli':
                if not isinstance(args['model'], str) or not args['model'].strip() or any(ch in args['model'] for ch in '\r\n'):
                    raise ValueError('Invalid model identifier for antigravity-cli')
            elif backend not in BACKEND_MODELS:
                raise ValueError(f'Backend {backend} does not accept a model argument')
            elif not isinstance(args['model'], str) or args['model'] not in BACKEND_MODELS[backend]:
                raise ValueError(f'Unknown or unsupported model for backend {backend}')
        if 'allow_non_private' in args and type(args['allow_non_private']) is not bool:
            raise ValueError('allow_non_private must be a boolean')
        if name == 'reprise_delegate' and backend != 'claude-desktop' and args.keys() & {'chatId', 'filePaths'}:
            raise ValueError('chatId and filePaths are only valid with backend claude-desktop')
        if 'dsh_route' in args and backend != 'dsh':
            raise ValueError('dsh_route is only valid with backend dsh')
        if backend == 'dsh':
            # Défaut opérationnel (décision opérateur 20/12) : route auto si omise.
            if name == 'reprise_delegate' and 'dsh_route' not in args:
                default_route = backend_registry.auto_route('dsh')
                if not default_route:
                    raise ValueError('dsh_route {provider, model} is required for backend dsh (no default route)')
                args = dict(args, dsh_route=dict(default_route))
            if 'dsh_route' in args:
                dsh_expert.validate_route(args['dsh_route'])
        if 'autoclaw_route' in args and backend != 'autoclaw':
            raise ValueError('autoclaw_route is only valid with backend autoclaw')
        if backend == 'autoclaw':
            # Défaut opérationnel (décision opérateur 20/12) : route auto si omise.
            if name == 'reprise_delegate' and 'autoclaw_route' not in args:
                default_route = backend_registry.auto_route('autoclaw')
                if not default_route:
                    raise ValueError('autoclaw_route {provider, model} is required for backend autoclaw (no default route)')
                args = dict(args, autoclaw_route=dict(default_route))
            if 'autoclaw_route' in args:
                provider, model = autoclaw_expert.validate_route(args['autoclaw_route'])
                if self.autoclaw_program:
                    autoclaw_expert.check_route(self.autoclaw_program, provider, model)
        if 'machine' in args and backend != 'remote-ssh':
            raise ValueError('machine is only valid with backend remote-ssh')
        if name == 'reprise_followup' and backend in ('remote-ssh', autoclaw_app.BACKEND):
            raise ValueError(f'Pas de suite de conversation avec {backend} ; nouvelle demande par reprise_delegate.')
        if 'bundle' in args:
            # #318 : paquet de revue réservé au pont fichiers Meta AI ; forme
            # validée ici, contenu (git archive, secrets) au dispatch.
            if name != 'reprise_delegate' or backend != 'metaai':
                raise ValueError('bundle is only valid with reprise_delegate backend metaai')
            metaai_bundle.validate_spec(args['bundle'])
        if 'images' in args:
            # #319 : pièces jointes image (PNG/JPEG/WebP) réservées au pont Meta AI.
            if name != 'reprise_delegate' or backend != 'metaai':
                raise ValueError('images is only valid with reprise_delegate backend metaai')
            metaai_bundle.validate_image_paths(self.root, args['images'])
        question = args['question']
        if name == 'reprise_delegate':
            kind, level = args.get('kind'), args.get('level', 'standard')
            if kind not in MODES or level not in ('standard', 'deep'):
                raise ValueError('Invalid delegation kind or level')
            if backend == 'foundation-models' and level != 'standard':
                raise ValueError('Apple local route supports standard level only.')
            preference = 'deep' if level == 'deep' else 'batch' if kind == 'batch' else 'default'
            if backend == 'claude-code':
                routing = {'model': 'opus' if level == 'deep' else 'sonnet',
                           'effort': 'high' if level == 'deep' else 'medium'}
            elif backend == 'codex':
                if 'model' in args:
                    available = {item['model']: item for item in codex_catalog['models']}
                    routing = self._codex_route_effort(available[args['model']], preference)
                else:
                    routing = self._codex_route(self._codex_catalog(), preference)
            elif backend == 'foundation-models':
                routing = {'model': 'system'}
            elif backend == 'dsh':
                provider, model, effort = dsh_expert.validate_route(args['dsh_route'])
                routing = {'provider': provider, 'model': model} | ({'effort': effort} if effort else {})
            elif backend == 'remote-ssh' and 'machine' in args:
                routing = {'machine': remote_agent.choose(args['machine'])}
            elif backend == 'autoclaw':
                routing = dict(zip(('provider', 'model'), autoclaw_expert.validate_route(args['autoclaw_route'])))
            if not worker:  # #315 : le brief du worker porte son propre contrat (pas de shell).
                question = (('Implement the bounded task; apply project changes and run appropriate local checks.'
                             if mode == 'implementation' else
                             META_AI_BATCH if backend == 'metaai' and kind == 'batch' else MODES[kind])
                            + '\n\n' + question)
            if backend == 'metaai' and kind != 'chat':
                # Contrat de retour v2 par ancres (#194) : jamais de diff unifié
                # sur le canal clé/valeur Meta AI (compteurs de hunk faux 2/2).
                question = META_AI_RETURN_CONTRACT + '\n\n' + question
            if len(question) > QUESTION_MAX_CHARS:
                raise ValueError('Task including delegation contract exceeds limit')
        ident = args.get('thread_id')
        if name == 'reprise_followup' and 'backend' not in args:
            raise ValueError('Explicit followup backend required')
        if name == 'reprise_followup' and backend == 'foundation-models':
            raise ValueError('Apple local expertise has no resumable conversation.')
        if name == 'reprise_followup' and backend == 'ironclaw':
            raise ValueError('Pas de session IronClaw suiveuse ; run -m est sans état.')
        if name == 'reprise_followup' and backend == 'claude-desktop':
            raise ValueError('Pas de session Quick Apply suiveuse ; la soumission est unidirectionnelle.')
        if name == 'reprise_followup' and backend == 'chatgpt':
            # Issue #260 : la levée conditionnelle exige une possession
            # prouvée — admission chatgpt de ce scope dont le reçu durable de
            # dispatch est présent. Sinon, refus typé (jamais un repli).
            if not isinstance(ident, str) or not self._chatgpt_thread_owned(ident):
                raise ThreadNotOwned('chatgpt', ident)
        if name == 'reprise_followup' and backend == 'metaai':
            raise ValueError('Pas de session metaai suiveuse (#258 lot 2) ; le pont TaskStore fichiers couvre les tâches, pas une session de délégation expert.')
        if name == 'reprise_followup' and backend == 'claude-code':
            if not isinstance(ident, str):
                raise ValueError('Owned Claude session required')
            route = self.db.execute('SELECT program,model,effort FROM %s WHERE scope=? AND id=?' % (
                'claude_worker_routes' if worker else 'claude_expert_routes'), (self.scope, ident)).fetchone()
            if not route or route[0] != self.claude_program:
                raise ThreadNotOwned('claude-code', ident)
            routing = dict(zip(('model', 'effort'), route[1:]))
        elif name == 'reprise_followup' and backend == 'dsh':
            if not isinstance(ident, str):
                raise ValueError('Owned DSH session required')
            route = self.db.execute('SELECT program,profile,provider,model,effort FROM dsh_expert_routes WHERE scope=? AND id=?',
                                    (self.scope, ident)).fetchone()
            if not route or route[0] != self.dsh_program or route[1] != self.dsh_profile:
                raise ThreadNotOwned('dsh', ident)
            routing = {'provider': route[2], 'model': route[3]} | ({'effort': route[4]} if route[4] else {})
            if 'dsh_route' in args:
                provider, model, effort = dsh_expert.validate_route(args['dsh_route'])
                if {'provider': provider, 'model': model} | ({'effort': effort} if effort else {}) != routing:
                    raise ValueError('dsh_route differs from the session route; open a new session with reprise_delegate.')
        elif name == 'reprise_followup' and backend == 'autoclaw':
            if not isinstance(ident, str):
                raise ValueError('Owned AutoClaw session required')
            route = self.db.execute('SELECT program,home,cwd,provider,model FROM autoclaw_expert_routes WHERE scope=? AND id=?',
                                    (self.scope, ident)).fetchone()
            if not route or tuple(route[:3]) != (self.autoclaw_program, self.autoclaw_home, str(self.root)):
                raise ThreadNotOwned('autoclaw', ident)
            routing = {'provider': route[3], 'model': route[4]}
            if 'autoclaw_route' in args and dict(zip(('provider', 'model'),
                                                     autoclaw_expert.validate_route(args['autoclaw_route']))) != routing:
                raise ValueError('autoclaw_route differs from the session route; open a new session with reprise_delegate.')
        elif name == 'reprise_followup' and backend in ('antigravity-app', 'antigravity-cli'):
            if not isinstance(ident, str):
                raise ValueError('Owned Antigravity session required')
            row = self.db.execute('SELECT backend,program,home,cwd FROM antigravity_expert_routes WHERE scope=? AND id=?',
                                  (self.scope, ident)).fetchone()
            expected_prog = self.antigravity_app if backend == 'antigravity-app' else self.antigravity_cli_program
            expected_home = '' if backend == 'antigravity-app' else self.antigravity_cli_home
            if not row or tuple(row) != (backend, expected_prog, expected_home, str(self.root)):
                raise ThreadNotOwned(backend, ident)
        elif name == 'reprise_followup' and backend != 'chatgpt':
            # Issue #260 : un followup chatgpt gardé sous son propre nom — le
            # rename codex_followup entraînerait le contrôle expert_threads
            # (scope codex), inapplicable à un thread_id d'admission chatgpt.
            name = 'codex_followup'
        if name == 'codex_followup' and (not isinstance(ident, str) or not self.db.execute(
                'SELECT 1 FROM expert_threads WHERE scope=? AND id=?', (self.scope, ident)).fetchone()):
            raise ThreadNotOwned('codex', ident)
        if ident and backend == 'codex':
            route = self.db.execute('SELECT model,effort FROM expert_routes WHERE scope=? AND id=?', (self.scope, ident)).fetchone()
            if route:
                routing = dict(zip(('model', 'effort'), route))
        if 'model' in args:
            routing['model'] = args['model']
            if backend != 'foundation-models':
                routing.setdefault('effort', 'medium')
        if backend == 'codex' and routing.get('model'):
            # Validation du modèle codex FINAL résolu (argument explicite ou route
            # restaurée d'expert_routes) contre le catalogue live ou last-known :
            # refus avant toute insertion en base (#242, #253).
            self._codex_admit_model(self._codex_catalog(), routing['model'])
        policy = {}
        for source, target in (('wait_seconds', 'wait_timeout'), ('execution_seconds', 'execution_deadline'),
                               ('inactivity_seconds', 'inactivity')):
            if source in args:
                policy[target] = positive(args[source], source)
        if 'stop_on_deadline' in args:
            if type(args['stop_on_deadline']) is not bool:
                raise ValueError('Boolean stop_on_deadline required')
            policy['stop_on_deadline'] = args['stop_on_deadline']
        if policy.get('stop_on_deadline') and 'execution_deadline' not in policy:
            raise ValueError('execution_seconds is required with stop_on_deadline')
        if policy.get('stop_on_deadline') and (
                policy['execution_deadline'] > policy.get('wait_timeout', 30) or
                policy.get('inactivity', float('inf')) < policy['execution_deadline']):
            raise ValueError('Execution deadline must fit inside the connected wait and inactivity windows')
        # #277 : wait_seconds est envoyé par défaut par les clients MCP (attente
        # connectée) ; l'admission metaai/chatgpt est asynchrone, il est ignoré.
        # #279 : un budget non admis est un refus typé, nommé pour l'appelant.
        allowed = BACKEND_BUDGETS.get(backend, ())
        refused = {BUDGET_ARGUMENTS[key] for key in policy} - set(allowed)
        if refused:
            raise BudgetNotSupported(backend, refused, allowed)
        # Portes manifeste déterministes (#258 lot 2, lot 3) : évaluées une
        # seule fois AVANT les portes de connexion, pour le preflight comme
        # pour le tour réel — un backend désactivé, déclaré sans handler ou
        # absent du manifeste est refusé sur sa déclaration, jamais routé vers
        # un autre backend, même sans connexion configurée.
        entry = self.experts.get(backend)
        if entry is not None and not entry['enabled']:
            return {'status': 'engine_unavailable', 'backend': backend,
                    'reason_code': 'manifest_disabled',
                    'reason': f'Backend {backend} désactivé dans experts-manifest.json (#258 lot 2).',
                    'automatic_fallback': False}
        if backend not in backend_registry.HANDLER_BACKENDS:
            return {'status': 'engine_unavailable', 'backend': backend,
                    'reason_code': 'manifest_no_handler' if entry is not None else 'manifest_unknown',
                    'reason': (f'Backend {backend} déclaré dans experts-manifest.json mais sans handler de dispatch (#258 lot 2).'
                               if entry is not None else
                               f'Backend {backend} inconnu du manifeste experts ; aucun handler de dispatch.'),
                    'automatic_fallback': False}
        if backend == 'ironclaw':
            # Appel explicite uniquement (billing paid, admissibilité automatic=False) ;
            # une configuration absente ou incomplète renvoie un statut actionnable.
            try:
                ironclaw.validate_values(self.ironclaw_values)
            except ValueError as exc:
                return {'status': 'engine_unavailable', 'backend': backend,
                        'reason': f'Configuration IronClaw requise (host, port, user, key) : {exc}',
                        'automatic_fallback': False}
        if backend == 'remote-ssh' and not routing:
            try:  # machine omise : la seule configurée
                routing = {'machine': remote_agent.choose()}
            except ValueError as exc:
                return {'status': 'engine_unavailable', 'backend': backend, 'reason': str(exc),
                        'automatic_fallback': False}
        if backend == autoclaw_app.BACKEND and autoclaw_app.last_visit() is None:
            # Aucun passage de l'app : une demande mise en attente ne serait jamais lue.
            return {'status': 'engine_unavailable', 'backend': backend, 'reason': autoclaw_app.SETUP,
                    'automatic_fallback': False}
        if backend == 'claude-desktop' and not self.desktop_values:
            return {'status': 'engine_unavailable', 'backend': backend,
                    'reason': 'Quick Apply non configuré sur ce pont ; relancez-le avec --desktop-socket.', 'automatic_fallback': False}
        if backend == 'claude-desktop' and self.desktop_tasks is None:
            if self._retry_task_store('desktop'):
                pass  # reconstruit : on poursuit le parcours normal de l'appel
            else:
                payload = {'status': 'return_channel_unavailable', 'backend': backend,
                           'reason': "Canal de retour MCP indisponible (TaskStore non initialisé) ; aucun aller-retour garanti.",
                           'automatic_fallback': False, 'lazy_start_attempted': False}
                if not preflight:
                    lazy = self._lazy_claude_start()
                    if lazy is not None:
                        payload['lazy_start_attempted'] = True
                        payload['lazy_start'] = lazy
                return payload
        if backend == 'foundation-models' and not apple_expert.configured():
            return {'status': 'engine_unavailable', 'backend': backend,
                    'reason': 'Apple fm executable unavailable.', 'automatic_fallback': False}
        if backend == 'chatgpt' and not self.chatgpt_configured:
            return {'status': 'engine_unavailable', 'backend': backend,
                    'reason': '--chatgpt-state non configuré', 'automatic_fallback': False}
        if backend == 'chatgpt' and self.chatgpt_tasks is None and not self._retry_task_store('chatgpt'):
            return {'status': 'return_channel_unavailable', 'backend': backend,
                    'reason': 'Canal de retour MCP indisponible (TaskStore non initialisé) ; aucun aller-retour garanti.',
                    'automatic_fallback': False}
        if backend == 'metaai' and (not self.metaai_values or self.metaai_values.get('enabled', True) is False):
            return {'status': 'engine_unavailable', 'backend': backend,
                    'reason': ('Connexion Meta AI désactivée (enabled: false) ; réactivez la connexion Reprise pour router vers metaai.'
                               if self.metaai_values else
                               'Connexion Meta AI non configurée ; relancez le pont avec --metaai-config ou la connexion Reprise standard.'),
                    'automatic_fallback': False}
        if backend == 'metaai' and self.metaai_values and \
                self.metaai_values.get('enabled', True) is not False and \
                metaai_bridge_root(self.metaai_values) is None:
            # Connexion avec taskstore mais sans répertoire pont : l'inbox ne
            # peut pas être matérialisée, refus AVANT enqueue (issue #267) pour
            # ne plus laisser de tâches bloquées en dispatched sans réponse.
            return {'status': 'return_channel_unavailable', 'backend': backend,
                    'reason': "Connexion Meta AI sans répertoire pont (clé bridge_root) ; l'inbox ne peut pas être écrite. Corrigez connections/metaai.json ou relancez metaai-install.py.",
                    'automatic_fallback': False}
        if backend == 'metaai' and self.metaai_tasks is None and not self._retry_task_store('metaai'):
            return {'status': 'return_channel_unavailable', 'backend': backend,
                    'reason': 'Canal de retour Meta AI indisponible (TaskStore non initialisé) ; aucun aller-retour garanti.',
                    'automatic_fallback': False}
        if preflight:
            return
        # #675 : la matière remplace la lecture de `paths` par l'adaptateur.
        paths, extra = args.get('paths'), {}
        if matter is None and args.get('backend') is None and backend != 'codex':
            # #682 : expert choisi par la chaîne par défaut, inconnu à l'admission.
            matter = self._chain_matter = self._review_matter(args, backend, mode)
        review_wt = (matter['worktree']
                     if name == 'reprise_delegate' and mode == 'expertise' and matter
                     and 'issue' in matter['source'] and 'merge_base' in matter['source']
                     and matter['source'].get('files', 0) > 0 and Path(matter['worktree']).is_dir()
                     else None)
        evidence_out, evidence_in = None, None
        if matter:
            evidence_out = review_worktree.render(matter, backend, question, in_worktree=False)
            evidence_in = (review_worktree.render(matter, backend, question, in_worktree=True)
                           if review_wt and backend in ('codex', 'autoclaw', 'dsh', 'claude-code') else None)
            paths, extra = None, {'evidence': evidence_out}
        detached = {'review': {'text': extra['evidence'],
                               **({'text_in_worktree': evidence_in} if evidence_in is not None else {}),
                               'source': matter['source'], 'worktree': matter['worktree'],
                               'evidence': matter['evidence'],
                               'paths': args.get('paths')}} if matter else {}
        if backend == 'autoclaw' and not self.autoclaw_program:  # #321
            return {'status': 'engine_unavailable', 'backend': backend, 'automatic_fallback': False,
                    'reason': self.autoclaw_program_error or 'AutoClaw2 non configuré (--autoclaw-program).'}
        if backend == 'antigravity-app' and not self.antigravity_app:
            return {'status': 'engine_unavailable', 'backend': backend, 'automatic_fallback': False,
                    'reason': self.antigravity_app_error or 'Antigravity.app non configuré (--antigravity-app).'}
        if backend == 'antigravity-cli':
            if not self.antigravity_cli_program:
                return {'status': 'engine_unavailable', 'backend': backend, 'automatic_fallback': False,
                        'reason': self.antigravity_cli_error or 'CLI agy non configuré (--agy-program).'}
            # Décision opérateur 20/12 : un appel explicite vaut consentement pour la route
            # gratuite non privée (auto_route reste False dans backend_registry).
        if backend not in ('claude-desktop', 'foundation-models', 'chatgpt', 'metaai', 'autoclaw',
                           'antigravity-app', 'antigravity-cli', 'remote-ssh', autoclaw_app.BACKEND) and not (self.ironclaw_program if backend == 'ironclaw'
                                                else self.dsh_program if backend == 'dsh'
                                                else (self.program if backend == 'codex' else self.claude_program)):
            return {'status': 'engine_unavailable', 'backend': backend, 'reason': 'Requested executable not configured', 'automatic_fallback': False}
        import routing_events
        # Admissibilité (lot ②) : la route demandée est explicite (consentement
        # porté par l'appel). admissible(automatic=False) est appelée ici ;
        # la substitution automatique éventuelle est résolue APRÈS le tour
        # réel, dans call(), via expert_router (jamais en preflight).
        # #310 : backend à routes (dsh, autoclaw) = classe de la ROUTE nommée.
        named_route = routing if backend_registry.routed(backend) and routing else None
        allowed, billing = routing_events.admissible(self.db, backend, automatic=False, route=named_route)
        # #325 : mode ombre — le moteur de politique observe la décision déjà
        # prise ; il ne la modifie jamais et ne lève jamais (try/except total).
        try:
            import policy_shadow
            # Route nommée seulement si l'appel porte backend (même test
            # qu'attempt_substitution) ; sinon défaut du pont (mode default).
            named = isinstance(args, dict) and args.get('backend') is not None
            policy_shadow.observe_bridge(self, 'explicit_admission', 'explicit' if named else 'default',
                                         [backend], {'allowed': bool(allowed), 'billing': billing},
                                         routes={backend: named_route} if named_route else None)
        except Exception:
            pass
        if not allowed:
            return {'status': 'admissibility_refused', 'backend': backend, 'billing_class': billing,
                    'reason': f'Route {backend} inadmissible (billing_class={billing}) ; aucune substitution automatique.', 'automatic_fallback': False}
        # Journal additif de la décision de routage (contrat §7.5 révisé §7.6) ;
        # le type routing_substituted est écrit par expert_router via call()
        # quand une substitution automatique devient effective.
        import routing_events
        requested = {}
        if isinstance(args.get('model'), str):
            requested['model'] = args['model']
        elif backend == 'autoclaw' and routing:  # #321 : route nommée = explicite
            requested = dict(routing)
        elif name == 'reprise_followup' and backend == 'claude-code' and routing:
            requested = dict(routing)
        elif backend in ('dsh', 'remote-ssh') and routing:
            requested = dict(routing)
        elif ident and backend == 'codex' and self.db.execute(
                'SELECT model,effort FROM expert_routes WHERE scope=? AND id=?', (self.scope, ident)).fetchone():
            requested = dict(routing)
        journal_type = 'explicit' if requested else 'routed'
        served = {k: routing[k] for k in routing} if routing else ({'backend': backend} if backend != 'codex' else None)
        if journal_type == 'explicit':
            served = dict(routing) if routing else served
        event_id = routing_events.record(self.db, journal_type, name, backend,
                                         requested=requested or None, served=served,
                                         level=args.get('level'),
                                         request_key=(args.get('request_key')
                                                      if args.get('request_key') is not None
                                                      else self.requests.active_key),
                                         thread_id=ident,
                                         account_key=self._account_key(backend),
                                         admissibility='granted')
        if backend == 'foundation-models':
            result = apple_expert.review(self.root, question, paths=paths, **extra)
            routing_events.finalize(self.db, event_id, str(result.get('status') or 'unknown'))
            return result
        if backend == 'ironclaw':
            result = ironclaw.review(self.ironclaw_program, self.ironclaw_values, self.root, question,
                                     kind=args.get('kind', 'expertise'), level=args.get('level', 'standard'),
                                     paths=paths, timeout=300, **extra)
            routing_events.finalize(self.db, event_id, str(result.get('status') or 'unknown'))
            return result | {'backend': backend, 'automatic_fallback': False}
        if backend == 'claude-desktop':
            max_wait = min(max(policy.get('wait_timeout', 0), 0), 600) if policy else 0
            result = claude_desktop.review(self.root, question, kind=args.get('kind', 'expertise'),
                                          level=args.get('level', 'standard'), paths=paths,
                                          chat_id=args.get('chatId'), file_paths=args.get('filePaths'),
                                          program=self.desktop_program, values=self.desktop_values,
                                          request_key=self.requests.active_key, tasks=self.desktop_tasks,
                                          max_wait=max_wait, **extra)
            routing_events.finalize(self.db, event_id, str(result.get('status') or 'unknown'))
            return result | {'backend': backend, 'automatic_fallback': False}
        if backend == 'chatgpt':
            result = chatgpt_quick.review(self.root, question, kind=args.get('kind', 'expertise'),
                                          level=args.get('level', 'standard'), paths=paths,
                                          state=self.chatgpt_state, request_key=self.requests.active_key,
                                          **extra)
            if self.chatgpt_dispatch:
                # Issue #373 : seul reprise_followup poursuit la conversation
                # du tour cité (thread_id = request_key de ce tour).
                result = chatgpt_quick.finish_with_holder_dispatch(
                    self.root, self.chatgpt_state, result,
                    continue_of=ident if name == 'reprise_followup' else None)
            routing_events.finalize(self.db, event_id, str(result.get('status') or 'unknown'))
            return result | {'backend': backend, 'automatic_fallback': False}
        if backend == 'metaai':
            # #258 lot 3 + #277 : admission asynchrone — enqueue + matérialisation
            # inbox (pont fichiers : dossier partagé, plus de serveur WebDAV depuis
            # le 24/11), réponse consommée par le watcher metaaid puis lue via
            # wait_result. Pas de repli. L'injection du prompt
            # d'instruction dans la session ReMetaAI reste la responsabilité du
            # pont metaaid (dispatcher UI + markers .ui-state idempotents) : il
            # est aussi le seul consommateur de l'outbox, donc le détenteur du
            # roundtrip complet — décision opérateur du 27/11.
            payload = {'question': question + extra.get('evidence', ''), 'kind': args.get('kind', 'expertise'),
                       'level': args.get('level', 'standard'),
                       'request_key': self.requests.active_key}
            bundle, task_id = None, None
            if 'bundle' in args or 'images' in args:
                # #318/#319 : inbox/<task_id>/ publié (rename atomique) AVANT
                # l'enfilement et inbox/<task_id>.json ; tout refus survient
                # avant qu'une tâche n'existe.
                if self.metaai_inbox is None:
                    routing_events.finalize(self.db, event_id, 'dispatch_refused')
                    raise ValueError("Répertoire inbox Meta AI non résolu (bridge_root) ; corrigez la connexion Reprise metaai.json avant de redéléguer.")
                task_id = metaai_taskstore.new_task_id()
                try:
                    bundle = metaai_bundle.publish_bundle_and_images(
                        self.root, args.get('bundle'), args.get('images'),
                        self.metaai_inbox, task_id)
                except Exception:
                    routing_events.finalize(self.db, event_id, 'dispatch_refused')
                    raise
                if 'bundle' in args:
                    payload['bundle'] = {key: bundle[key] for key in ('commit', 'dir', 'manifest', 'files', 'bytes', 'over_recommended_budget')}
                    payload['bundle_sha256'] = bundle['sha256']
                if 'images' in args:
                    payload['images'] = bundle['images']
                    payload['images_bytes'] = bundle['images_bytes']
                    payload['images_sha256'] = bundle['images_sha256']
            task_id = self.metaai_tasks.enqueue('expert_delegate', payload, task_id=task_id)
            task = self.metaai_tasks.claim_next(task_id)
            if task is None:
                routing_events.finalize(self.db, event_id, 'dispatch_refused')
                if bundle is not None:
                    metaai_bundle.discard(self.metaai_inbox, task_id)
                raise ValueError('Meta AI task ' + task_id + ' already claimed by another bridge process')
            if self.metaai_inbox is None:
                # Garde défensive : ne jamais arriver à dispatch_write_inbox
                # avec une inbox non résolue (Path(None) levait un TypeError
                # générique, issue #267).
                routing_events.finalize(self.db, event_id, 'dispatch_refused')
                raise ValueError("Répertoire inbox Meta AI non résolu (bridge_root) ; corrigez la connexion Reprise metaai.json avant de redéléguer.")
            inbox_file = self.metaai_tasks.dispatch_write_inbox(task, self.metaai_inbox)
            # #288 : une admission asynchrone n'est pas un tour terminé —
            # status 'admitted' + next_call explicite vers wait_result.
            result = {'status': 'admitted', 'response': None, 'task_id': task_id,
                      'next_call': {'tool': 'wait_result', 'request_key': self.requests.active_key},
                      'task_type': 'expert_delegate', 'inbox_file': inbox_file,
                      'dispatch': 'files_inbox',
                      'circuit': metaai_taskstore.CIRCUIT_DEMANDEUR,
                      'wait': 'wait_result jusqu a answered/failed (watcher metaaid)'}
            if bundle is not None and 'bundle' in args:
                result['bundle_sha256'] = bundle['sha256']
                result['bundle'] = payload['bundle']
            if bundle is not None and 'images' in args:
                result['images'] = payload['images']
                result['images_bytes'] = payload['images_bytes']
                result['images_sha256'] = payload['images_sha256']
            routing_events.finalize(self.db, event_id, 'dispatched')
            return result | {'backend': backend, 'automatic_fallback': False}
        if backend == 'dsh':
            thread = ident if name == 'reprise_followup' else None
            timeout = min(policy.get('execution_deadline', dsh_expert.DEFAULT_TIMEOUT), dsh_expert.DEFAULT_TIMEOUT)
            # #646 : un refus de preflight reste immédiat (chemin synchrone, rien n'est lancé).
            if detach is not None and dsh_expert.preflight(self.dsh_program, self.dsh_profile) is None:
                claude_expert.context(self.root, paths)  # entrée refusée avant lancement
                return self._spawn_detached(backend, detach, event_id, program=self.dsh_program,
                                            profile=self.dsh_profile, route=routing, question=question,
                                            thread_id=thread, paths=paths, timeout=timeout,
                                            tools=dsh_tools.grant(self), **detached)
            snap, snap_note = None, None
            if review_wt and thread is None:
                import reprise_verify
                import review_snapshot
                try:
                    snap = review_snapshot.create(self.db_path.parent, review_wt)
                except (reprise_verify.VerifyRefused, OSError, subprocess.SubprocessError) as error:
                    snap_note = {'mode': 'none', 'fallback_reason': str(error)
                                 if isinstance(error, reprise_verify.VerifyRefused) else type(error).__name__}
            try:
                call_extra = ({'evidence': evidence_in} if (snap is not None and evidence_in is not None) else extra)
                result = dsh_expert.review(self.dsh_program, self.root, question, route=routing,
                                           profile=self.dsh_profile, state=self.db_path.parent,
                                           thread_id=thread, paths=paths, timeout=timeout,
                                           call_chain=self._next_call_chain(backend),
                                           tools=dsh_tools.grant(self), on_stream=on_stream,
                                           workdir=snap['tree'] if snap is not None else None, **call_extra)
            finally:
                if snap is not None:
                    review_snapshot.cleanup(snap)
            if snap is not None:
                result['snapshot'] = review_snapshot.summary(snap)
            elif snap_note is not None:
                result['snapshot'] = snap_note
            if result.get('status') in ('finished', 'timed_out') and result.get('resumable') is True and result.get('thread_id'):
                with self.db:
                    self.db.execute('INSERT OR REPLACE INTO dsh_expert_routes VALUES (?,?,?,?,?,?,?,?)',
                                    (self.scope, result['thread_id'], self.dsh_program, self.dsh_profile,
                                     routing['provider'], routing['model'], routing.get('effort'),
                                     result.get('overlay_digest')))
            routing_events.finalize(self.db, event_id, str(result.get('status') or 'unknown'))
            return result | {'backend': backend, 'automatic_fallback': False}
        if backend == 'remote-ssh':
            timeout = min(policy.get('execution_deadline', remote_agent.DEFAULT_TIMEOUT), remote_agent.DEFAULT_TIMEOUT)
            if detach is not None:
                claude_expert.context(self.root, paths)  # entrée refusée avant lancement
                return self._spawn_detached(backend, detach, event_id, program=remote_agent.SSH, route=routing,
                                            question=question, thread_id=None, paths=paths, timeout=timeout, **detached)
            result = remote_agent.review(routing['machine'], self.root, question, state=self.db_path.parent,
                                         paths=paths, timeout=timeout, **extra)
            routing_events.finalize(self.db, event_id, str(result.get('status') or 'unknown'))
            return result
        if backend == autoclaw_app.BACKEND:
            task_id = autoclaw_app.enqueue(question + extra.get('evidence', '') + claude_expert.context(self.root, paths),
                                           self.requests.active_key)
            routing_events.finalize(self.db, event_id, 'dispatched')
            return {'status': 'admitted', 'response': None, 'task_id': task_id, 'backend': backend,
                    'dispatch': 'autoclaw_app_queue', 'last_visit': autoclaw_app.last_visit(),
                    'next_call': {'tool': 'wait_result', 'request_key': self.requests.active_key},
                    'wait': "Réponse au prochain passage de l'app AutoClaw ; rappeler wait_result avec la même clé.",
                    'automatic_fallback': False}
        if backend == 'autoclaw':
            thread = ident if name == 'reprise_followup' else None
            timeout = min(policy.get('execution_deadline', autoclaw_expert.DEFAULT_TIMEOUT),
                          autoclaw_expert.MAX_TIMEOUT)
            if detach is not None and self._autoclaw_ready(routing):
                claude_expert.context(self.root, paths)  # entrée refusée avant lancement
                return self._spawn_detached(backend, detach, event_id, program=self.autoclaw_program,
                                            home=self.autoclaw_home, route=routing, question=question,
                                            thread_id=thread, paths=paths, timeout=timeout, **detached)
            ac_wt = review_wt if thread is None else None
            call_extra = ({'evidence': evidence_in} if (ac_wt and evidence_in is not None) else extra)
            result = autoclaw_expert.review(self.autoclaw_program, self.root, question, route=routing,
                                            home=self.autoclaw_home, state=self.db_path.parent,
                                            thread_id=thread, paths_=paths, timeout=timeout,
                                            on_stream=on_stream,
                                            workdir=ac_wt, **call_extra)
            if result.get('status') == 'finished' and result.get('resumable') is True and result.get('thread_id'):
                with self.db:
                    self.db.execute('INSERT OR REPLACE INTO autoclaw_expert_routes VALUES (?,?,?,?,?,?,?,?)',
                                    (self.scope, result['thread_id'], self.autoclaw_program, self.autoclaw_home,
                                     str(self.root), routing['provider'], routing['model'], result.get('config_digest')))
            routing_events.finalize(self.db, event_id, str(result.get('status') or 'unknown'))
            return result | {'backend': backend, 'automatic_fallback': False}
        if backend == 'antigravity-cli':
            result = antigravity_expert.review_cli(
                self.antigravity_cli_program, self.root, question,
                cli_home=self.antigravity_cli_home, key_file=self.antigravity_key_file,
                model=routing.get('model'), effort=routing.get('effort'),
                thread_id=ident if name == 'reprise_followup' else None,
                paths=paths,
                timeout=min(policy.get('execution_deadline', antigravity_expert.DEFAULT_TIMEOUT),
                            antigravity_expert.MAX_TIMEOUT),
                on_stream=on_stream,
                **extra,
            )
            if result.get('status') == 'finished' and result.get('resumable') is True and result.get('thread_id'):
                with self.db:
                    self.db.execute('INSERT OR REPLACE INTO antigravity_expert_routes VALUES (?,?,?,?,?,?)',
                                    (self.scope, result['thread_id'], backend, self.antigravity_cli_program,
                                     self.antigravity_cli_home, str(self.root)))
            elif result.get('status') == 'quota_blocked':
                import quota_knowledge
                quota_knowledge.Registry(self.db).record_antigravity_cli_refusal(
                    retry_after_seconds=result.get('retry_after_seconds'),
                    observed_at=time.time(),
                )
            routing_events.finalize(self.db, event_id, str(result.get('status') or 'unknown'))
            return result | {'backend': backend, 'automatic_fallback': False}
        if backend == 'antigravity-app':
            result = antigravity_expert.review_app(
                self.antigravity_app, self.root, question,
                thread_id=ident if name == 'reprise_followup' else None,
                paths=paths,
                timeout=min(policy.get('execution_deadline', antigravity_expert.DEFAULT_TIMEOUT),
                            antigravity_expert.MAX_TIMEOUT),
                on_stream=on_stream,
                **extra,
            )
            if result.get('status') == 'finished' and result.get('resumable') is True and result.get('thread_id'):
                with self.db:
                    self.db.execute('INSERT OR REPLACE INTO antigravity_expert_routes VALUES (?,?,?,?,?,?)',
                                    (self.scope, result['thread_id'], backend, self.antigravity_app,
                                     '', str(self.root)))
            routing_events.finalize(self.db, event_id, str(result.get('status') or 'unknown'))
            return result | {'backend': backend, 'automatic_fallback': False}
        if worker and detach is not None and self.claude_subscription_only:
            import claude_worker
            turn = self._claude_turn(name, args, ident, routing)
            refused = claude_worker.refusal(self.claude_program, self.root, self.claude_worker_token_file)
            if refused:  # immédiat : aucun runner, aucune issue prise
                result = refused | {'mode': 'implementation', 'issue': turn['issue'], 'backend': backend,
                                    'automatic_fallback': False}
                routing_events.finalize(self.db, event_id, str(result['status']))
                return result
            return self._spawn_detached(backend, detach, event_id, program=self.claude_program, route=routing,
                                        question=question, thread_id=turn['thread_id'], paths=None,
                                        timeout=claude_worker.turn_timeout(turn['level']),
                                        subscription_only=True, token_file=self.claude_worker_token_file, worker=turn)
        if worker:
            result = self._claude_work(name, args, question, ident, routing, on_turn)
            routing_events.finalize(self.db, event_id, str(result.get('status') or 'unknown'))
            return result | {'backend': backend, 'automatic_fallback': False}
        if backend == 'claude-code' and detach is not None and self.claude_subscription_only:
            claude_expert.context(self.root, paths, max_bytes=200000)
            refused = self._claude_preflight()
            if refused:  # immédiat : aucun runner, aucun second préflight
                routing_events.finalize(self.db, event_id, str(refused.get('status') or 'unknown'))
                return refused | {'backend': backend, 'automatic_fallback': False, 'resumable': False}
            return self._spawn_detached(backend, detach, event_id, program=self.claude_program,
                                        route=routing, question=question, thread_id=ident,
                                        paths=paths, timeout=300, subscription_only=True, **detached)
        if backend == 'claude-code':
            snap, snap_note = None, None
            if review_wt and ident is None:
                import reprise_verify
                import review_snapshot
                try:
                    snap = review_snapshot.create(self.db_path.parent, review_wt)
                except (reprise_verify.VerifyRefused, OSError, subprocess.SubprocessError) as error:
                    snap_note = {'mode': 'none', 'fallback_reason': str(error)
                                 if isinstance(error, reprise_verify.VerifyRefused) else type(error).__name__}
            try:
                call_extra = ({'evidence': evidence_in} if (snap is not None and evidence_in is not None) else extra)
                result = claude_review(self.claude_program, self.root, question, paths=paths,
                                       thread_id=ident, subscription_only=self.claude_subscription_only,
                                       read_only_root=snap['tree'] if snap is not None else None,
                                       **call_extra, **routing)
            finally:
                if snap is not None:
                    review_snapshot.cleanup(snap)
            if snap is not None:
                result['snapshot'] = review_snapshot.summary(snap)
            elif snap_note is not None:
                result['snapshot'] = snap_note
            if result.get('status') == 'finished' and result.get('resumable') is True:
                with self.db:
                    self.db.execute('INSERT OR REPLACE INTO claude_expert_routes VALUES (?,?,?,?,?)',
                                    (self.scope, result['thread_id'], self.claude_program, result['model'], routing['effort']))
            routing_events.finalize(self.db, event_id, str(result.get('status') or 'unknown'))
            return result | {'backend': backend, 'automatic_fallback': False}
        def persist_turn(event):
            if on_turn:
                on_turn(event)
            if event.get('thread_id'):
                with self.db:
                    self.db.execute('INSERT OR IGNORE INTO expert_threads VALUES (?,?)',
                                    (self.scope, event['thread_id']))
                    self.db.execute('INSERT OR IGNORE INTO expert_thread_modes VALUES (?,?,?)',
                                    (self.scope, event['thread_id'], mode))
                    if routing:
                        self.db.execute('INSERT OR REPLACE INTO expert_routes VALUES (?,?,?,?)',
                                        (self.scope, event['thread_id'], routing['model'], routing['effort']))
            approval = event.get('approval')
            if approval:
                # Durable record of a native approval request. Storage failure must not
                # corrupt the wait loop's outcome; the receipt still carries pending_request.
                try:
                    if self.desktop_tasks is not None:
                        self.desktop_tasks.record_approval(
                            approval['approval_id'], approval['method'], rpc_id=approval.get('rpc_id'),
                            thread_id=approval.get('thread_id'), turn_id=approval.get('turn_id'),
                            params=approval.get('params'), requested_at=approval.get('requested_at'),
                            sandbox=approval.get('sandbox'))
                except (OSError, ValueError, sqlite3.Error):
                    pass
        codex_wt = review_wt if ident is None else None
        call_extra = ({'evidence': evidence_in} if (codex_wt and evidence_in is not None) else extra)
        result = review(self.program, self.values, codex_wt or self.root, question, paths=paths, thread_id=ident,
                        on_turn=persist_turn, session_pool=self.session_pool, on_stream=on_stream,
                        **policy,
                        **({'implementation': True} if mode == 'implementation' else {}), **call_extra, **routing)
        result['mode'] = mode
        result.update(backend=backend, automatic_fallback=False)
        resumable = result.get('status') in ('finished', 'interrupted', 'blocked_permission',
                                             'running', 'awaiting_approval') or (
            result.get('status') == 'needs_review' and result.get('turn_id'))
        if result.get('thread_id') and result.get('resumable') is True and resumable:
            with self.db:
                self.db.execute('INSERT OR IGNORE INTO expert_threads VALUES (?,?)', (self.scope, result['thread_id']))
                self.db.execute('INSERT OR IGNORE INTO expert_thread_modes VALUES (?,?,?)',
                                (self.scope, result['thread_id'], mode))
                if routing:
                    self.db.execute('INSERT OR REPLACE INTO expert_routes VALUES (?,?,?,?)',
                                    (self.scope, result['thread_id'], routing['model'], routing['effort']))
        routing_events.finalize(self.db, event_id, str(result.get('status') or 'unknown'))
        return result

    def _spawn_detached(self, backend, detach, event_id, **turn):
        """#646 : lance le runner d'un tour admis et rend son reçu « admitted »."""
        import routing_events
        key = self.requests.active_key
        try:
            pid = dsh_jobs.spawn(self.db, self.db_path.parent, dict(
                detach, **turn, backend=backend, root=str(self.root), request_key=key,
                state=str(self.db_path.parent.resolve()), db_path=str(self.db_path.resolve()),
                expert_scope=self.scope, event_id=event_id, parent_pid=os.getpid(),
                call_chain=list(self._next_call_chain(backend))))
        except OSError as error:
            routing_events.finalize(self.db, event_id, 'engine_unavailable')
            return {'status': 'engine_unavailable', 'backend': backend, 'automatic_fallback': False,
                    'reason': 'Runner %s non lancé : %s.' % (backend, type(error).__name__)}
        return {'status': 'admitted', 'response': None, 'request_key': key,
                'next_call': {'tool': 'wait_result', 'request_key': key}, 'backend': backend,
                'automatic_fallback': False, 'dispatch': dsh_jobs.DISPATCH, 'runner_pid': pid}

    def _autoclaw_ready(self, routing):
        """Préflight sur fichiers ; en cas de refus, le chemin synchrone le rend sans rien lancer."""
        try:
            refused, _ = autoclaw_expert.preflight(self.autoclaw_program, self.autoclaw_home, self.root)
            if refused is None:
                autoclaw_expert.check_route(self.autoclaw_program, routing['provider'], routing['model'])
        except (OSError, ValueError):
            return False
        return refused is None

    def _claude_preflight(self):
        """Drapeaux d'isolation et login natif, sans inférence ; None si admis."""
        try:
            return claude_expert.preflight(self.claude_program, self.root, claude_expert.child_environment(),
                                           time.monotonic() + 60)
        except (OSError, TimeoutError, OverflowError, ValueError, TypeError, AttributeError):
            return {'status': 'engine_unavailable', 'reason': 'Claude CLI preflight failed; nothing dispatched.'}

    def _claude_turn(self, name, args, ident, routing):
        """#315 : paramètres validés d'un tour worker, avant toute prise d'issue ou lancement."""
        import claude_worker
        if name == 'reprise_followup':
            issue, level, worktree, previous_model = self.db.execute(
                'SELECT issue,level,worktree,effective_model FROM claude_worker_routes WHERE scope=? AND id=?',
                (self.scope, ident)).fetchone()
        else:
            issue, level, worktree, previous_model = args['issue'], args.get('level', 'standard'), None, None
            ident = str(uuid.uuid4())
        if level not in claude_worker.BUDGETS:
            raise ValueError('Invalid claude-code implementation level')
        if routing['model'] == 'opus' and level != 'deep':
            raise ValueError('Opus is reserved to level deep for claude-code implementation.')
        return {'issue': issue, 'level': level, 'worktree': worktree, 'previous_model': previous_model,
                'thread_id': ident, 'resume': name == 'reprise_followup'}

    def _claude_work(self, name, args, question, ident, routing, on_turn):
        """#315 : worker agentique dans le worktree de l'issue, prise par Reprise pour l'acteur dédié."""
        import claude_worker
        return claude_worker.delegate(
            self.db, self.scope, self.claude_program, self.root, question,
            token_file=self.claude_worker_token_file, subscription_only=self.claude_subscription_only,
            on_turn=on_turn, route=routing, **self._claude_turn(name, args, ident, routing))

    def _claude_auth_verified(self):
        if not self.claude_program:
            return False
        now = time.monotonic()
        cache = getattr(self, '_claude_auth_cache', None)
        if cache and cache[0] == self.claude_program:
            ttl = 60.0 if cache[2] else 5.0
            if now - cache[1] < ttl:
                return cache[2]
        try:
            ok = bool(claude_expert.auth_status(self.claude_program, self.root, timeout=5).get('logged_in'))
        except Exception:
            ok = False
        self._claude_auth_cache = (self.claude_program, now, ok)
        return ok

    class ApprovalReattachFailed(Unavailable):
        """Reattach to the owning Codex thread failed; the approval stays pending."""

    def _approval_list(self, args):
        if not isinstance(args, dict) or args.keys() - {'limit'}:
            raise ValueError('Invalid arguments')
        limit = args.get('limit', 50)
        if self.desktop_tasks is None:
            raise Unavailable('storage_error', 'Approval store unavailable; no approvals can be surfaced.')
        approvals = self.desktop_tasks.list_approvals(limit=limit)
        return {'status': 'finished', 'automatic_fallback': False, 'approvals': approvals}

    def _approval_respond(self, args, client_factory=None):
        # Issue #117 T2a : aucune décision d'approbation par la voie MCP. Le refus
        # est levé avant tout reattach et ne consomme ni ne résout l'approbation
        # (elle reste pending). La décision opérateur passe par la voie
        # desktop_task_store.resolve_approval (CLI/app — tranches T2b/T2c de #117),
        # pas par cet outil.
        raise Unavailable('approval_disabled',
            'approval_respond est désactivé jusqu’à la tranche délégation (#117 T2b) : réponse opérateur requise.')

    PRE_DISPATCH_REFUSALS = expert_slots.PRE_DISPATCH_REFUSALS

    def _release_undispatched(self, key):
        return expert_slots.release_undispatched(self, key)

    def _reconcile(self, args):
        if not isinstance(args, dict) or args.keys() - {'request_key', 'action', 'reason'}:
            raise ValueError('Invalid reconciliation arguments')
        key = args.get('request_key')
        if not isinstance(key, str) or not key.strip() or len(key) > 128:
            raise ValueError('Persist a nonempty request_key (at most 128 characters)')
        action = args.get('action', 'observe')
        if action not in ('observe', 'stop', 'release_undispatched'):
            raise ValueError('Unknown reconciliation action')
        if 'reason' in args and args['reason'] not in STOP_REASONS:
            raise ValueError('Explicit authorized stop reason required')
        if action == 'stop' and args.get('reason') not in STOP_REASONS:
            raise ValueError('Explicit authorized stop reason required')
        with filesystem_guards.open_private_lock(self.lock_path) as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {'status': 'busy', 'request_key': key,
                        'reason_code': 'bridge_busy', 'automatic_retry': False,
                        'reason': 'Bridge busy: one active client owns the state; no concurrent reconciliation.'}
            receipt = self.requests.lookup({'request_key': key})
            if receipt.get('status') == 'not_found':
                raise RequestNotFound('Unknown request_key')
            if action == 'release_undispatched':
                return self._release_undispatched(key)
            native = self.requests.phase(key)
            previous = receipt.get('result') or {}
            if native is None and previous.get('thread_id') and previous.get('turn_id'):
                # Upgrade only an exact legacy identity owned by this configured route.
                if previous.get('backend', 'codex') != 'codex' or not self.db.execute(
                        'SELECT 1 FROM expert_threads WHERE scope=? AND id=?',
                        (self.scope, previous['thread_id'])).fetchone():
                    raise ValueError('Legacy native thread is not owned by this route')
                self.requests.attach(key, {'phase': 'unknown', 'thread_id': previous['thread_id'],
                                           'turn_id': previous['turn_id'],
                                           'context': {'scope': self.scope, 'backend': 'codex', 'legacy': True}})
                native = self.requests.phase(key)
            if native and native['context'].get('scope') != self.scope:
                raise ValueError('Native turn belongs to another configured route')
            claim = self.requests.claim(key, self.owner, stale_after=120.0)
            if claim == 'held':
                return {'status': 'busy', 'request_key': key,
                        'reason_code': 'bridge_busy', 'automatic_retry': False,
                        'reason': 'Another live owner holds this request; reconcile later without a new turn.'}
            try:
                result = reconcile_turn(self.requests, self.root, key, action=action, reason=args.get('reason'),
                                        program=self.program, values=self.values)
                # Libération par observation : un tour terminal rend son slot disponible.
                self._release_terminal_slots()
                return self._bounded_full(key, dict(result, claim=claim, automatic_fallback=False))
            finally:
                self.requests.release(key, self.owner)

    def dispatch(self, message):
        method, params = message.get('method'), message.get('params') or {}
        if method == 'initialize':
            # #327 : nom déclaré du client (non authentifié), attribué aux observations de vérification.
            client = (params.get('clientInfo') or {}) if isinstance(params, dict) else {}
            name = client.get('name') if isinstance(client, dict) else None
            self.client_name = name[:80] if isinstance(name, str) and name.strip() else None
            return {'protocolVersion': '2024-11-05', 'capabilities': {'tools': {}, 'logging': {}},
                    'serverInfo': {'name': 'reprise-codex-expert', 'version': VERSION,
                                   'source_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}}
        if method == 'ping':
            return {}
        if method == 'tools/list':
            return {'tools': [item for item in TOOLS if item['name'] in self.allowed_tools]}
        if method == 'tools/call':
            compact = compact_call(message)
            if compact and len(json.dumps(message.get('id'), ensure_ascii=False)) > 256:
                raise ValueError('Compact calls require a bounded JSON-RPC id')
            result = self.call(params.get('name'), params.get('arguments', {}))
            if compact:
                content = bounded_content(result, message.get('id'))
                if params.get('name') == 'wait_result':
                    content['isError'] = False
                return content
            return tool_content(result)
        raise ValueError('Unsupported MCP method')


class ExpertStdioHandler(StdioHandler):
    """Request semantics of the codex expert stdio server (wait_result workers)."""

    ERRORS = (ValueError, TypeError, KeyError, OSError, sqlite3.Error, RuntimeError)

    def __init__(self, bridge):
        self.bridge = bridge
        self.active = {}
        self.workers = set()
        self.active_lock = threading.Lock()

    def _cancel_all(self):
        cancel_fn = getattr(self.bridge, 'cancel_queue_waiters', None)
        if cancel_fn is not None:
            cancel_fn()
        with self.active_lock:
            for cancel, _ in self.active.values():
                cancel.set()

    def notification(self, message, connection):
        params = message.get('params')
        if message.get('method') != 'notifications/cancelled' or not isinstance(params, dict):
            return
        target = params.get('requestId')
        if isinstance(target, bool) or not isinstance(target, (str, int, float)):
            return
        try:
            key = json.dumps(target, ensure_ascii=False, allow_nan=False)
        except ValueError:
            return
        with self.active_lock:
            current = self.active.get(key)
            if current is not None:
                current[0].set()

    def request(self, message, connection):
        ident = message['id']
        if isinstance(ident, bool) or not isinstance(ident, (str, int, float)):
            ident = None
            raise ValueError('String or numeric JSON-RPC id required')
        try:
            key = json.dumps(ident, ensure_ascii=False, allow_nan=False)
        except ValueError:
            ident = None
            raise
        with self.active_lock:
            duplicate = key in self.active
        if duplicate:
            connection.send({'jsonrpc': '2.0', 'id': None,
                             'error': {'code': -32600, 'message': 'Duplicate in-flight JSON-RPC id'}})
            return
        params = message.get('params') or {}
        if not isinstance(params, dict):
            raise ValueError('Object params required')
        if message.get('method') == 'tools/call' and params.get('name') == 'reprise_stream':
            if 'reprise_stream' not in self.bridge.allowed_tools:
                raise ToolNotEnabled('reprise_stream')
            arguments = params.get('arguments', {})
            request_key, _, _, _ = stream_arguments(arguments)
            cancel = threading.Event()
            thread = threading.Thread(
                target=self._stream_worker, args=(ident, key, arguments, cancel, connection), daemon=True)
            with self.active_lock:
                workers = {item for item in self.workers if item.is_alive()}
                full = len(self.active) >= MAX_RESULT_WAITS
                if not full:
                    self.active[key] = (cancel, thread)
                    workers.add(thread)
                    self.workers = workers
            if full:
                connection.send({'jsonrpc': '2.0', 'id': ident, 'result': tool_content(
                    {'status': 'busy', 'request_key': request_key, 'chunks': [], 'done': False})})
            else:
                try:
                    thread.start()
                except RuntimeError:
                    with self.active_lock:
                        self.active.pop(key, None)
                        self.workers.discard(thread)
                    raise
            return
        if message.get('method') == 'tools/call' and params.get('name') == 'wait_result':
            if 'wait_result' not in self.bridge.allowed_tools:
                raise ToolNotEnabled('wait_result')
            arguments = params.get('arguments', {})
            request_key, _ = wait_arguments(arguments)
            if len(json.dumps(ident, ensure_ascii=False)) > 256:
                raise ValueError('Compact calls require a bounded JSON-RPC id')
            cancel = threading.Event()
            thread = threading.Thread(target=self._worker,
                args=(ident, key, arguments, cancel, connection), daemon=True)
            with self.active_lock:
                workers = {item for item in self.workers if item.is_alive()}
                full = len(self.active) >= MAX_RESULT_WAITS
                if not full:
                    self.active[key] = (cancel, thread)
                    workers.add(thread)
                    self.workers = workers
            if full:
                connection.send({'jsonrpc': '2.0', 'id': ident, 'result': wait_content(
                    wait_status(request_key, 'busy'), ident)})
            else:
                try:
                    thread.start()
                except RuntimeError:
                    with self.active_lock:
                        self.active.pop(key, None)
                        self.workers.discard(thread)
                    raise
            return
        connection.send({'jsonrpc': '2.0', 'id': ident, 'result': self.bridge.dispatch(message)})

    def on_error(self, message, ident, exc, connection):
        # Never echo an invalid JSON-RPC id back: null it like request() does.
        if isinstance(ident, bool) or not isinstance(ident, (str, int, float)):
            ident = None
        else:
            try:
                if compact_call(message) and len(json.dumps(ident, ensure_ascii=False)) > 256:
                    ident = None
            except ValueError:
                ident = None
        connection.send({'jsonrpc': '2.0', 'id': ident, 'error': error_payload(exc)})

    def _worker(self, ident, key, arguments, cancel, connection):
        try:
            result = self.bridge.wait_result(arguments, cancel)
            if result is not None and not cancel.is_set():
                connection.send({'jsonrpc': '2.0', 'id': ident,
                                 'result': wait_content(result, ident)})
        except Exception as exc:
            if not cancel.is_set():
                try:
                    connection.send({'jsonrpc': '2.0', 'id': ident, 'error': error_payload(exc)})
                except OSError:
                    pass
        finally:
            with self.active_lock:
                if self.active.get(key, (None,))[0] is cancel:
                    self.active.pop(key, None)

    def _stream_worker(self, ident, key, arguments, cancel, connection):
        try:
            result = self.bridge.read_stream(arguments, cancel)
            if result is not None and not cancel.is_set():
                content = tool_content(result)
                content['isError'] = result.get('status') not in ('ok', 'not_found')
                connection.send({'jsonrpc': '2.0', 'id': ident, 'result': content})
        except Exception as exc:
            if not cancel.is_set():
                try:
                    connection.send({'jsonrpc': '2.0', 'id': ident, 'error': error_payload(exc)})
                except OSError:
                    pass
        finally:
            with self.active_lock:
                if self.active.get(key, (None,))[0] is cancel:
                    self.active.pop(key, None)

    def shutdown(self, connection):
        self._cancel_all()
        deadline = time.monotonic() + 1.0
        for thread in self.workers:
            if thread.ident is not None:
                thread.join(max(0.0, deadline - time.monotonic()))
        pool = getattr(self.bridge, 'session_pool', None)
        if pool is not None:
            pool.close_all()


def serve(bridge, source, output):
    """Serve one connection; framing lives in mcp_transport, semantics above."""

    def write(text):
        output.write(text)
        output.flush()

    handler = ExpertStdioHandler(bridge)
    connection = mcp_transport.Connection(write, on_failure=handler._cancel_all)

    def emit_stream(event):
        try:
            connection.send({
                'jsonrpc': '2.0',
                'method': 'notifications/message',
                'params': {'level': 'info', 'logger': 'reprise.stream', 'data': event},
            })
        except OSError:
            pass

    bridge._stream_emitter = emit_stream
    try:
        mcp_transport.run_stdio_loop(source, connection, handler,
                                     max_line_bytes=mcp_transport.CODEX_MAX_LINE_BYTES)
    finally:
        bridge._stream_emitter = None


def metaai_connection(explicit=None):
    """Connexion Meta AI du pont : fichier explicite, sinon le fichier par défaut s'il existe.
    Partagée par main() et la voie opérateur (#441) ; un fichier explicite illisible arrête."""
    metaai_values = {}
    metaai_source = explicit
    if metaai_source is None:
        default_metaai = Path.home() / 'Library' / 'Application Support' / 'Reprise' / 'connections' / 'metaai.json'
        if default_metaai.is_file():
            metaai_source = str(default_metaai)
    if metaai_source is not None:
        try:
            metaai_values = json.loads(Path(metaai_source).read_text())
            if not isinstance(metaai_values, dict):
                raise ValueError('objet JSON attendu')
            if metaai_retired_keys(metaai_values):
                raise ValueError('clé dav_root supprimée (#276) ; la renommer bridge_root')
            if metaai_values and not (isinstance(metaai_values.get('taskstore'), str)
                                      and metaai_values.get('taskstore', '').strip()
                                      and metaai_bridge_root(metaai_values)):
                print('Warning: connexion Meta AI sans taskstore ou bridge_root valides, backend metaai non configuré', file=sys.stderr)
        except (OSError, ValueError) as detail:
            if explicit is not None:
                raise SystemExit('--metaai-config doit être un JSON lisible : ' + str(detail))
            print('Warning: connexion Meta AI illisible, backend metaai non configuré : ' + str(detail), file=sys.stderr)
            metaai_values = {}
    return metaai_values


def close_bridge(bridge):
    """Ferme les connexions SQLite du pont (main() et voie opérateur #441)."""
    pool = getattr(bridge, 'session_pool', None)
    if pool is not None:
        pool.close_all()
    bridge.db.close()
    if bridge.desktop_tasks is not None:
        bridge.desktop_tasks.close()
    if bridge.chatgpt_tasks is not None:
        bridge.chatgpt_tasks.close()
    if bridge.metaai_tasks is not None:
        try:
            bridge.metaai_tasks._conn.close()
        except sqlite3.Error:
            pass


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project-root', default=None)
    parser.add_argument('--socket')
    parser.add_argument('--state')
    parser.add_argument('--tools', help='Explicit comma-separated exposed tool allowlist; legacy default exposes all')
    parser.add_argument('--claude-program', help='Override Claude CLI path (default: auto-detected PATH / ~/.local/bin/claude)')
    parser.add_argument('--claude-included-quota-confirmed', action='store_true', help='Deprecated no-op: auth verified natively via claude auth status --json')
    parser.add_argument('--claude-code-workspace-write', action='store_true', help='Operator grant: claude-code implementation in issue worktrees (#315)')
    parser.add_argument('--claude-worker-token-file', help='Absolute gh token file of the claude-code-worker actor')
    parser.add_argument('--desktop-socket', help='Override Quick Entry socket path (default: ~/.reprise/run/quick-entry.sock)')
    parser.add_argument('--chatgpt-state',
                        help='ChatGPT state directory, ledger and TaskStore (not a network socket)')
    # #282 : dispatch holder actif par défaut ; --no-chatgpt-dispatch est la seule bascule.
    parser.add_argument('--no-chatgpt-dispatch', dest='chatgpt_dispatch', action='store_false', default=True,
                        help='Admission only: never push admitted ChatGPT tasks to the holder')
    parser.add_argument('--metaai-config',
                        help='JSON de connexion Meta AI (taskstore, bridge_root) ; défaut : connexion Reprise standard si présente')
    parser.add_argument('--dsh-program', help='Override DeepSeek Harness dsh launcher (default: auto-detected)')
    parser.add_argument('--dsh-profile', default=dsh_expert.DEFAULT_PROFILE,
                        help='Dedicated headless DSH profile prepared by the operator (never desktop)')
    parser.add_argument('--caller-backend', default=None,
                        help='Backend identity of the MCP caller to block self-delegation and cycles (#661)')
    parser.add_argument('--call-chain', default=None,
                        help='Comma-separated backends already in the delegation chain (default: $REPRISE_CALL_CHAIN)')
    parser.add_argument('--autoclaw-program', help='Override AutoClaw2.app path (default: /Applications/AutoClaw2.app)')
    parser.add_argument('--autoclaw-home', help='Reprise-owned zcode home (operator login once); default ~/.reprise/autoclaw-zcode')
    parser.add_argument('--antigravity-app', help='Override Antigravity.app path (default: auto-detected)')
    parser.add_argument('--agy-program', help='Override agy CLI path (default: auto-detected)')
    parser.add_argument('--antigravity-cli-home', help='Isolated HOME for antigravity-cli; never the user home')
    parser.add_argument('--antigravity-ai-studio-key-file', help='0600 file containing GEMINI_API_KEY for antigravity-cli')
    parser.add_argument('--allow-non-private', action='store_true', help='Deprecated no-op for explicit calls (auto_route remains False)')
    parser.add_argument('--ironclaw-config', help='JSON 0600: {host,port,user,key} du point d’acceptation IronClaw')
    args = parser.parse_args()
    ironclaw_values = {}
    if args.ironclaw_config:
        try:
            ironclaw_values = _read_private_json(args.ironclaw_config)
        except (OSError, ValueError):
            raise SystemExit('--ironclaw-config doit être un JSON 0600 lisible')
    detected = default_backend_paths()
    metaai_values = metaai_connection(args.metaai_config)
    chatgpt_state = args.chatgpt_state if args.chatgpt_state is not None else detected['chatgpt_state']
    claude_program = args.claude_program if args.claude_program is not None else detected['claude_program']
    desktop_socket = args.desktop_socket if args.desktop_socket is not None else detected['desktop_socket']
    dsh_program = args.dsh_program if args.dsh_program is not None else detected['dsh_program']
    autoclaw_program = args.autoclaw_program if args.autoclaw_program is not None else detected['autoclaw_program']
    antigravity_app = args.antigravity_app if args.antigravity_app is not None else detected['antigravity_app']
    agy_program = args.agy_program if args.agy_program is not None else detected['antigravity_cli_program']
    bridge = Bridge(args.project_root or _safe_default_project_root(), {'socket': args.socket} if args.socket else {}, args.state or str(state_directory(Path(__file__).parent)),
                    claude_program=claude_program, claude_subscription_only=True,
                    claude_workspace_write=args.claude_code_workspace_write, claude_worker_token_file=args.claude_worker_token_file,
                    desktop_socket=desktop_socket or None, allowed_tools=args.tools.split(',') if args.tools is not None else None,
                    ironclaw_values=ironclaw_values,
                    chatgpt_state=chatgpt_state or None,
                    chatgpt_dispatch=args.chatgpt_dispatch, metaai_values=metaai_values,
                    dsh_program=dsh_program or None, dsh_profile=args.dsh_profile,
                    caller_backend=args.caller_backend, call_chain=args.call_chain,
                    autoclaw_program=autoclaw_program or None, autoclaw_home=args.autoclaw_home,
                    antigravity_app=antigravity_app or None, antigravity_cli_program=agy_program or None,
                    antigravity_cli_home=args.antigravity_cli_home,
                    antigravity_key_file=args.antigravity_ai_studio_key_file,
                    allow_non_private=args.allow_non_private)
    def terminate(signum, frame):
        # Unwind active CLI cleanup before closing the DB and releasing the lock.
        raise SystemExit(128 + signum)
    previous_sigterm = signal.signal(signal.SIGTERM, terminate)
    try:
        serve(bridge, sys.stdin.buffer, sys.stdout)
    finally:
        close_bridge(bridge)
        signal.signal(signal.SIGTERM, previous_sigterm)


if __name__ == '__main__':
    main()
