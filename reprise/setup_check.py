"""`reprise setup check` (#322) : état de premier déploiement, en lecture seule.

Agrège les contrôles existants sans les dupliquer : dsh_expert.preflight, dsh_profile.verify,
autoclaw_expert.preflight, chatgpt_desktop_pipe.inspect, apple_expert.configured,
engines.executable/socket_path et les manifestes gérés (harness_integration,
claude_code_integration, claude_integration, codex_config_update).

Aucun effet de bord : aucun harness lancé (ni `claude auth status`, ni
`claude mcp get`, ni `codex app-server proxy`), aucune inférence, aucune
écriture, aucune base SQLite ouverte, aucun secret lu (jetons et identifiants :
présence seulement ; configs clients tierces non lues). Seule interaction :
`connect()` puis `close()` sur les sockets codexd et Quick Apply (règle du
dépôt : un fichier de socket orphelin n'est pas un service actif).

Une ligne par couple (harness, sens) : {id, role (route|client|base), state
(ok|todo|blocked|absent), reason, next_action}. Absent n'est pas une erreur.
"""
import argparse
import json
import os
from pathlib import Path
import socket
import sys

import antigravity_integration
import apple_expert
import autoclaw_expert
import chatgpt_desktop_pipe
import claude_code_integration
import claude_integration
import memory_integration
import codex_config_update
import desktop_patch
import dsh_expert
import dsh_profile
import dsh_vm
import engines
import gh_integration
import harness_integration
import metaai_reprise_build
import runtime_paths
from app_paths import state_location
from state_install import initialized

STATES = ('ok', 'todo', 'blocked', 'absent')
WORKER_ACTOR = 'claude-code-worker'
METAAI_PLIST = 'Library/LaunchAgents/app.reprise.metaaid.plist'  # LABEL de metaai-install.py
METAAI_CONNECTION = 'Library/Application Support/Reprise/connections/metaai.json'
CLAUDE_APP = '/Applications/Claude.app'
RUNBOOK = 'docs/runbooks/FIRST-DEPLOYMENT.md'


def item(ident, role, state, reason, next_action=None):
    assert state in STATES
    return {'id': ident, 'role': role, 'state': state, 'reason': reason, 'next_action': next_action}


def context(root, state=None, home=None):
    """Chemins observés ; un test remplace n'importe quelle clé par un faux."""
    home = Path(home).expanduser() if home else Path.home()
    state = Path(state).expanduser() if state else state_location(root)
    return {'root': Path(root), 'home': home, 'state': state,
            'dsh_home': home / '.dsh' if os.environ.get('DSH_HOME') is None else dsh_expert.dsh_home(),
            'dsh_program': dsh_expert.DEFAULT_PROGRAM, 'dsh_profile': dsh_expert.DEFAULT_PROFILE,
            'autoclaw_program': autoclaw_expert.DEFAULT_PROGRAM,
            'autoclaw_home': home / '.reprise' / 'autoclaw-zcode',
            'codex_program': engines.executable('codex-cli'), 'codex_socket': engines.SOCKET,
            'claude_program': engines.executable('claude'), 'claude_app': Path(CLAUDE_APP),
            'quick_socket': home / runtime_paths.QUICK_APPLY_SOCKET_REL,
            'run_dir': home / runtime_paths.RUN_DIR_REL, 'legacy': runtime_paths.legacy_paths(home),
            'reclaude_app': home / 'Applications' / 'ReClaude.app',  # desktop_patch.COPY_APP sous ce home
            'chatgpt_profiles': chatgpt_desktop_pipe.DEFAULT_PROFILE_ROOT, 'chatgpt_binary': None,
            'antigravity_app': Path(antigravity_integration.DEFAULT_APP),
            'agy_program': antigravity_integration.surface_status(home, env={})['agy_program'],
            'metaai_app': metaai_reprise_build.SRC_APP, 'metaai_copy': metaai_reprise_build.DST_APP,
            'metaai_plist': home / METAAI_PLIST, 'metaai_connection': home / METAAI_CONNECTION,
            'fm_configured': apple_expert.configured}


def alive(path):
    """connect()/close() seulement : aucun octet envoyé."""
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(0.5)
    try:
        client.connect(str(path))
        return True
    except OSError:
        return False
    finally:
        client.close()


def dsh_clients(ctx):
    """Manifestes d'intégration des profils DSH clients (lecture seule)."""
    home = Path(ctx['dsh_home'])
    if not (home / 'profiles').is_dir():
        return {}
    found = {}
    for profile in harness_integration.inspect(home)['profiles']:
        if profile.lower() == ctx['dsh_profile'].lower():
            continue  # profil de route, jamais client (cycle refusé par harness_integration)
        try:
            _, _, managed = harness_integration.context(home, profile)
            found[profile] = (harness_integration.manifest(managed) or {},
                              harness_integration.inspect(home, profile).get('pending_plan') is not None)
        except Exception as error:  # noqa: BLE001 - manifeste atypique : ligne blocked, jamais d'arrêt
            found[profile] = ({'error': str(error) or type(error).__name__}, False)
    return found


def _installed(clients, key):
    return [p for p, (m, _) in clients.items() if m.get('status') == 'installed' and m.get(key)]


def _plan(ctx, extra=''):
    return ('reprise harness-integration-plan --home %s --profile desktop --project <workspace> --action install%s'
            ' > plan.json && reprise harness-integration-apply < plan.json' % (ctx['dsh_home'], extra))


MIGRATION_RUNBOOK = 'docs/runbooks/RUN-SOCKETS-MIGRATION.md'


def _legacy_manifest_socket(entry, home):
    """Vrai si une entrée gérée passe encore l'ancien socket Quick Apply (#323)."""
    args = (entry or {}).get('args') or []
    return any(runtime_paths.is_legacy_socket(arg, home) for arg in args if isinstance(arg, str))


def _base_run_sockets(ctx):
    """#323 : dossier ~/.reprise/run, anciens sockets, patch ReClaude et copie ReMetaAI périmés."""
    rows = []
    run_dir = Path(ctx['run_dir'])
    if os.path.lexists(run_dir):
        try:
            info = os.lstat(run_dir)
            unsafe = (not os.path.isdir(run_dir) or os.path.islink(run_dir) or info.st_uid != os.getuid()
                      or info.st_mode & 0o077)
        except OSError:
            unsafe = True
        if unsafe:
            rows.append(item('run-dir', 'base', 'blocked', '%s refusé (lien, propriétaire ou mode ≠ 0700) : '
                             'aucun démon n’y créera son socket.' % run_dir, 'chmod 700 %s  (voir %s)' % (run_dir, MIGRATION_RUNBOOK)))
    legacy = ctx['legacy']
    for key in runtime_paths.LEGACY_SOCKET_KEYS:
        path = Path(legacy[key])
        if not os.path.lexists(path):
            continue
        if alive(path):
            rows.append(item('legacy-socket', 'base', 'todo', 'Un ancien démon tient encore %s (avant #323).' % path,
                             'Arrêter le démon, installer le nouveau bundle, puis relancer (voir %s)' % MIGRATION_RUNBOOK))
        else:
            rows.append(item('legacy-socket', 'base', 'todo', 'Socket orphelin à l’ancien emplacement : %s.' % path,
                             'rm %s' % path))
    app = Path(ctx['reclaude_app'])
    asar = app / 'Contents' / 'Resources' / 'app.asar'
    if asar.is_file():
        raw, tree, header_size, _ = desktop_patch.read_asar_raw(asar.read_bytes())
        chunk_entry = desktop_patch._chunk_entry(tree)
        # Compatibilité entre signatures _chunk_entry : dict (entrée) ou tuple (chemin, entrée) (#329).
        if isinstance(chunk_entry, tuple):
            _, chunk_entry = chunk_entry
        chunk = desktop_patch._chunk_text(raw, header_size, chunk_entry)
        if desktop_patch.stale_marker(chunk):
            rows.append(item('reclaude-patch', 'base', 'todo', 'Patch ReClaude périmé (ancien chemin de socket) : '
                             'le relais ne joindra pas claude-desktopd.',
                             'Quitter ReClaude, puis desktop_patch.restore() et desktop_patch.patch() (voir %s)'
                             % MIGRATION_RUNBOOK))
    sparkle = Path(ctx['metaai_copy']) / metaai_reprise_build.SPARKLE_REL
    if sparkle.is_file():
        data = sparkle.read_bytes()
        if b'.reprise/Sparkle-real' in data and runtime_paths.METAAI_TRIGGER_SOCKET_REL.encode() not in data:
            rows.append(item('remetaai-copy', 'base', 'todo', 'Copie ReMetaAI compilée avec l’ancien socket.',
                             'reprise metaai-integration-plan > plan.json && reprise metaai-integration-apply < plan.json'))
    connection = Path(ctx['metaai_connection'])
    if connection.is_file():
        try:
            ui_socket = json.loads(connection.read_text(encoding='utf-8')).get('ui_socket')
        except (OSError, ValueError, AttributeError):
            ui_socket = None
        if runtime_paths.is_legacy_socket(ui_socket, ctx['home']):
            rows.append(item('metaai-connection', 'base', 'todo', 'ui_socket périmé dans %s (metaaid le remplace '
                             'au démarrage).' % connection,
                             'Remplacer ui_socket par "~/%s" dans %s' % (runtime_paths.METAAI_TRIGGER_SOCKET_REL, connection)))
    return rows


def _route_codex(ctx, clients):
    rows = []
    # Codex : codexd, enfant de Reprise.app (#545).
    if not ctx['codex_program']:
        rows.append(item('codex', 'route', 'absent', 'Aucun exécutable codex (PATH, ChatGPT.app, Codex.app).',
                         'Installer Codex CLI ou l’app ChatGPT/Codex.'))
    else:
        try:
            ok = alive(engines.socket_path({'socket': str(ctx['codex_socket'])}))
        except engines.Unavailable:
            ok = False
        rows.append(item('codex', 'route', 'ok' if ok else 'todo',
                         'codexd joignable (connect).' if ok else
                         'codexd injoignable ou socket orphelin ; Reprise le lance à son ouverture.',
                         None if ok else 'Ouvrir Reprise (ou Intégrations › Codex › « Démarrer codexd »), puis : reprise server-check'))
    return rows


def _route_claude_desktop(ctx, clients):
    rows = []
    # Claude Desktop : dispatch Quick Apply (claude-desktopd) ; retour via le connecteur MCP (client).
    if not Path(ctx['claude_app']).exists():
        rows.append(item('claude-desktop', 'route', 'absent', 'Claude.app absent.', None))
    else:
        ok = alive(ctx['quick_socket'])
        rows.append(item('claude-desktop', 'route', 'ok' if ok else 'todo',
                         'Socket Quick Apply joignable.' if ok else 'claude-desktopd arrêté ou socket orphelin.',
                         None if ok else 'Ouvrir Reprise (ou Intégrations › Quick Apply › « Démarrer claude-desktopd ») (#564)'))
    return rows


def _route_claude_code(ctx, clients):
    rows = []
    # Claude Code (expertise) et worker (implementation).
    if not ctx['claude_program']:
        rows.append(item('claude-code', 'route', 'absent', 'CLI claude introuvable.', None))
        rows.append(item('claude-code-worker', 'route', 'absent', 'CLI claude introuvable.', None))
    else:
        configured = _installed(clients, 'claude_program')
        rows.append(item('claude-code', 'route', 'ok' if configured else 'todo',
                         ('Backend configuré (profil %s) ; connexion native non vérifiée ici.' % ', '.join(configured))
                         if configured else 'CLI présent, backend non configuré dans un client DSH.',
                         'claude auth status (opérateur)' if configured else
                         _plan(ctx, ' --claude-program %s --claude-included-quota-confirmed' % ctx['claude_program'])))
        writers = _installed(clients, 'claude_workspace_write')
        # Le plugin Antigravity porte le même droit et lit le même jeton worker.
        antigravity = antigravity_integration.metadata(antigravity_integration.paths(ctx['home'])['managed']) or {}
        by_antigravity = bool(antigravity.get('status') == 'installed' and antigravity.get('claude_program')
                              and antigravity.get('claude_workspace_write'))
        if not writers and not by_antigravity:
            rows.append(item('claude-code-worker', 'route', 'todo', 'Écriture (mode implementation) non accordée.',
                             _plan(ctx, ' --claude-program %s --claude-included-quota-confirmed '
                                        '--claude-code-workspace-write' % ctx['claude_program'])))
        else:
            token = (gh_integration.token_path(Path(clients[writers[0]][0]['state']).absolute().parent, WORKER_ACTOR)
                     if writers else antigravity_integration.worker_token_path(ctx['home']))
            present = token.is_file()  # présence seulement, jamais lu
            rows.append(item('claude-code-worker', 'route', 'ok' if present else 'todo',
                             'Jeton worker présent.' if present else 'Jeton worker absent : implementation refusée.',
                             None if present else 'reprise gh actors issue --actor %s --harness %s --out %s  (terminal TTY)'
                             % (WORKER_ACTOR, WORKER_ACTOR, token)))
    return rows


def _route_chatgpt(ctx, clients):
    rows = []
    # ChatGPT Desktop : holder CDP sur profil dédié.
    observed = chatgpt_desktop_pipe.inspect(ctx['chatgpt_binary'], ctx['chatgpt_profiles'], 'dedicated')
    if not observed['binary_present']:
        rows.append(item('chatgpt', 'route', 'absent', 'ChatGPT.app (ou clone ReChatGPT) absent.', None))
    else:
        rows.append(item('chatgpt', 'route', 'ok' if observed['profile_present'] else 'todo',
                         'Profil CDP dédié présent ; transport non vérifié sans dispatch.' if observed['profile_present']
                         else 'Profil CDP dédié absent (créé au premier lancement du holder, enfant de Reprise).',
                         None if observed['profile_present'] else 'reprise chatgpt-holder-start'))
    return rows


def _route_metaai(ctx, clients):
    rows = []
    # Meta AI : copie ReMetaAI + LaunchAgent metaaid + connexion Reprise.
    if not Path(ctx['metaai_app']).exists():
        rows.append(item('metaai', 'route', 'absent', 'Meta AI.app absent.', None))
    else:
        missing = [name for name, key in (('copie ReMetaAI', 'metaai_copy'), ('LaunchAgent metaaid', 'metaai_plist'),
                                          ('connexion metaai.json', 'metaai_connection')) if not Path(ctx[key]).exists()]
        action = None
        if 'copie ReMetaAI' in missing:
            action = 'reprise metaai-integration-plan > plan.json && reprise metaai-integration-apply < plan.json'
        elif missing:
            action = 'python3 reprise/metaai-install.py && launchctl bootstrap gui/$(id -u) ~/%s' % METAAI_PLIST
        rows.append(item('metaai', 'route', 'todo' if missing else 'ok',
                         ('Manquant : ' + ', '.join(missing)) if missing else
                         'Copie, LaunchAgent et connexion présents ; partage bridge_root non vérifiable ici.', action))
    return rows


def _route_dsh(ctx, clients):
    rows = []
    # DeepSeek Harness (#320) : profil reprise-dsh préparé par reprise dsh-profile-plan/apply
    # (#380) ; dsh_profile.verify (lecture seule) contrôle le bloc llm-pi-ai attendu.
    program = ctx['dsh_program']
    if not Path(program).is_file():
        rows.append(item('dsh', 'route', 'absent', 'DeepSeek Harness.app absent.', None))
    else:
        refused = dsh_expert.preflight(program, ctx['dsh_profile'], ctx['dsh_home'])
        checked = (dsh_profile.verify(ctx['dsh_home']) if ctx['dsh_profile'] == dsh_profile.PROFILE
                   else {'ok': True})
        if refused and refused['status'] == 'engine_unavailable' and checked.get('status') == 'not-headless':
            rows.append(item('dsh', 'route', 'blocked', checked['reason'], None))
        elif refused and checked.get('status') != 'absent':
            rows.append(item('dsh', 'route', 'todo', refused['reason'], refused.get('operator_action')))
        elif not checked['ok']:
            state = 'todo' if checked.get('next_action') else 'blocked'
            reason = checked['reason']
            if checked.get('status') in ('missing-block', 'drift') and 'llm-pi-ai' in reason:
                reason += ' Sans llm-pi-ai conforme, seules les routes deepseek-official sont connues (voir %s).' % RUNBOOK
            rows.append(item('dsh', 'route', state, reason, checked.get('next_action')))
        elif not _installed(clients, 'dsh_program'):
            rows.append(item('dsh', 'route', 'todo', 'Profil prêt ; aucun client DSH ne passe --dsh-program.',
                             _plan(ctx)))
        else:
            rows.append(item('dsh', 'route', 'ok', 'Profil prêt et route déclarée ; non vérifié en réel.', None))
    return rows


def _route_dsh_vm(ctx, clients):
    """#861 : lecture seule (dsh_vm.status), sans mission ni build ; états mappés fidèlement."""
    # Chemins derives du home observe (comme les autres sondes) ; jamais la vraie config du test.
    config_root = Path(ctx['home']) / 'Library/Application Support/Reprise/dsh-vm'
    try:
        state, config_path = dsh_vm.resolve_paths(config_root=config_root)
    except SystemExit as error:
        return [item('dsh-vm', 'route', 'todo', str(error), None)]
    result = dsh_vm.status(state, config_path)
    provider = result['route']['provider']
    model = result['route']['model']
    detail = '%s · %s (facturation %s) ; route opérateur uniquement, hors routage automatique.' % (provider, model, result['billing'])
    if result['status'] == 'ready':
        return [item('dsh-vm', 'route', 'ok', 'Route micro-VM prête : %s' % detail, None)]
    if result['status'] == 'incomplete':
        return [item('dsh-vm', 'route', 'todo', 'Micro-VM incomplète : %s' % ' '.join(result['missing']),
                     result['missing'][0] if result['missing'] else None)]
    return [item('dsh-vm', 'route', 'absent', 'Route micro-VM désactivée (%s). Activer par {"enabled": true}.' % detail,
                 str(config_path))]

def _route_autoclaw(ctx, clients):
    rows = []
    # AutoClaw v2 (#321) : zcode headless, connexion opérateur unique.
    found = autoclaw_expert.paths(ctx['autoclaw_program'])
    if not Path(found['app']).exists():
        rows.append(item('autoclaw', 'route', 'absent', 'AutoClaw2.app absent.', None))
    else:
        refused, _ = autoclaw_expert.preflight(str(ctx['autoclaw_program']), str(ctx['autoclaw_home']), '/')
        if refused:
            # Un refus sans geste opérateur (version non épinglée, bundle incomplet, .env) est bloquant.
            rows.append(item('autoclaw', 'route', 'todo' if refused.get('operator_action') else 'blocked', refused['reason'],
                             refused.get('operator_action')))
        elif not _installed(clients, 'autoclaw_program'):
            rows.append(item('autoclaw', 'route', 'todo', 'Connexion zcode présente ; aucun client ne passe '
                             '--autoclaw-program.', _plan(ctx)))
        else:
            rows.append(item('autoclaw', 'route', 'ok', 'Connexion présente et route déclarée ; non vérifié en réel.', None))
    return rows


def _route_ironclaw(ctx, clients):
    rows = []
    # IronClaw (distant, facultatif).
    endpoint = Path(ctx['state']) / 'ironclaw-endpoint.json'
    rows.append(item('ironclaw', 'route', 'ok' if endpoint.is_file() else 'absent',
                     'Point d’acceptation configuré ; connexion non vérifiée.' if endpoint.is_file()
                     else 'Aucun point IronClaw configuré (facultatif, coût distant).',
                     'reprise ironclaw-probe' if endpoint.is_file() else None))
    return rows


def _route_autoclaw_app(ctx, clients):
    import autoclaw_app
    visit = autoclaw_app.last_visit()
    return [item('autoclaw-app', 'route', 'ok' if visit else 'absent',
                 "Dernier passage de l'app AutoClaw : %s." % visit if visit
                 else "App AutoClaw non branchée (facultatif, utilise son crédit).",
                 None if visit else 'reprise autoclaw-app setup')]


def _route_remote_ssh(ctx, clients):
    import remote_agent
    names = remote_agent.machines()
    return [item('remote-ssh', 'route', 'ok' if names else 'absent',
                 'Machines configurées : %s ; connexion non vérifiée.' % ', '.join(names) if names
                 else 'Aucune machine distante configurée (facultatif).', None)]


def _route_foundation_models(ctx, clients):
    rows = []
    fm = ctx['fm_configured']()
    rows.append(item('foundation-models', 'route', 'ok' if fm else 'absent',
                     '/usr/bin/fm présent ; disponibilité du modèle non vérifiée.' if fm else '/usr/bin/fm absent (macOS 27+).',
                     'fm available --model system' if fm else None))
    return rows


def _route_antigravity_app(ctx, clients):
    app_target = ctx.get('antigravity_app')
    if not (app_target and Path(app_target).is_dir() and (Path(app_target) / 'Contents').is_dir()):
        return [item('antigravity-app', 'route', 'absent', 'Antigravity.app absent.', None)]
    return [item('antigravity-app', 'route', 'ok',
                 'Antigravity.app (OAuth) détecté ; facturation unknown jusqu’à preuve quota (GetUserStatus).',
                 None)]


def _route_antigravity_cli(ctx, clients):
    agy = ctx.get('agy_program')
    if not (agy and Path(agy).is_file()):
        return [item('antigravity-cli', 'route', 'absent', 'CLI agy absent.', None)]
    surface = antigravity_integration.surface_status(ctx['home'], app_path=ctx.get('antigravity_app'), agy_path=agy)
    if not surface['ai_studio_key_configured']:
        return [item('antigravity-cli', 'route', 'todo',
                     'CLI agy présent (Gratuit · Non privé) mais clé Google AI Studio GEMINI_API_KEY absente.',
                     'Enregistrer la clé dans Reprise (carte Antigravity ou reprise agy-key-save, #552).')]
    return [item('antigravity-cli', 'route', 'ok',
                 'CLI agy + GEMINI_API_KEY présents (Gratuit · Non privé, home isolé).', None)]


ROUTES = (('codex', _route_codex), ('claude-desktop', _route_claude_desktop), ('claude-code', _route_claude_code),
          ('chatgpt', _route_chatgpt), ('metaai', _route_metaai), ('dsh', _route_dsh), ('autoclaw', _route_autoclaw),
          ('dsh-vm', _route_dsh_vm),
          ('ironclaw', _route_ironclaw), ('remote-ssh', _route_remote_ssh), ('autoclaw-app', _route_autoclaw_app), ('foundation-models', _route_foundation_models),
          ('antigravity-app', _route_antigravity_app), ('antigravity-cli', _route_antigravity_cli))


def _legacy_memory(managed):
    """#324 : manifeste géré portant encore une sélection mémoire active."""
    try:
        return memory_integration.active(managed)
    except ValueError:
        return False  # Manifeste mal formé : signalé par inspect/verify, pas ici.


def _client_dsh(ctx, clients):
    rows = []
    if not Path(ctx['dsh_program']).is_file() and not clients:
        rows.append(item('dsh', 'client', 'absent', 'DeepSeek Harness absent.', None))
    elif not clients:
        rows.append(item('dsh', 'client', 'todo', 'Aucun profil client DSH (cordis.patch.yml).',
                         'Ouvrir DeepSeek Harness une fois (profil desktop), puis : ' + _plan(ctx)))
    for profile, (managed, pending) in sorted(clients.items()):
        ident = 'dsh:' + profile
        if 'error' in managed:
            rows.append(item(ident, 'client', 'blocked', managed['error'], None))
        elif pending:
            rows.append(item(ident, 'client', 'blocked', 'Opération partielle conservée ; la reprendre avant toute autre.',
                             'reprise harness-integration-inspect --home %s --profile %s' % (ctx['dsh_home'], profile)))
        elif managed.get('status') == 'installed' and runtime_paths.is_legacy_socket(managed.get('desktop_socket'),
                                                                                 ctx['home']):
            rows.append(item(ident, 'client', 'todo', 'Intégration gérée sur l’ancien socket Quick Apply (#323) : '
                             'dérive à réappliquer.', _plan(ctx).replace('--profile desktop', '--profile ' + profile)))
        elif _legacy_memory(managed):
            rows.append(item(ident, 'client', 'todo', 'Connecteur reprise-memory hérité (#324) : dérive retirée par '
                             'le prochain plan ; données mémoire conservées.',
                             _plan(ctx).replace('--profile desktop', '--profile ' + profile)))
        elif managed.get('status') == 'installed':
            rows.append(item(ident, 'client', 'ok', 'Intégration gérée installée (projet %s).' % managed.get('project'),
                             'reprise harness-integration-verify --home %s --profile %s' % (ctx['dsh_home'], profile)))
        else:
            rows.append(item(ident, 'client', 'todo', 'Profil sans intégration Reprise gérée.',
                             _plan(ctx).replace('--profile desktop', '--profile ' + profile)))
    return rows


def _client_claude_code(ctx, clients):
    rows = []
    if not ctx['claude_program']:
        rows.append(item('claude-code', 'client', 'absent', 'CLI claude introuvable.', None))
    else:
        managed = claude_code_integration.metadata(claude_code_integration.paths(ctx['home'])[1]) or {}
        installed = managed.get('status') == 'installed'  # un retrait conserve workspace
        if installed and _legacy_manifest_socket(managed.get('entry'), ctx['home']):
            rows.append(item('claude-code', 'client', 'todo',
                             'Entrée MCP gérée sur l’ancien socket Quick Apply (#323) : dérive à réappliquer.',
                             'reprise claude-code-integration-plan --workspace %s > plan.json && '
                             'reprise claude-code-integration-apply < plan.json' % managed.get('workspace')))
            return rows
        rows.append(item('claude-code', 'client', 'ok' if installed else 'todo',
                         'Entrée MCP gérée (workspace %s) ; état claude mcp non lu ici.' % managed.get('workspace')
                         if installed else 'Aucune entrée MCP reprise-harness gérée.',
                         'reprise claude-code-integration-verify --workspace %s' % managed.get('workspace') if installed else
                         'reprise claude-code-integration-plan --workspace <workspace> > plan.json && '
                         'reprise claude-code-integration-apply < plan.json'))
    return rows


def _client_claude_desktop(ctx, clients):
    rows = []
    if not Path(ctx['claude_app']).exists():
        rows.append(item('claude-desktop', 'client', 'absent', 'Claude.app absent.', None))
    else:
        managed = claude_integration.metadata(claude_integration.paths(ctx['home'])[2]) or {}
        installed = managed.get('status') == 'installed'  # un retrait conserve project
        if _legacy_memory(managed):
            rows.append(item('claude-desktop', 'client', 'todo',
                             'Connecteur reprise-memory hérité (#324) : dérive retirée par le prochain plan ; '
                             'données mémoire conservées.',
                             'reprise claude-integration-plan --project %s --action install > plan.json && '
                             'reprise claude-integration-apply < plan.json' % managed.get('project')))
            return rows
        rows.append(item('claude-desktop', 'client', 'ok' if installed else 'todo',
                         'Connecteur reprise-harness géré (projet %s).' % managed.get('project') if installed
                         else 'Connecteur MCP reprise-harness non géré (retour get_task/submit_result).',
                         'reprise claude-integration-verify' if installed else
                         'reprise claude-integration-plan --project <workspace> --action install > plan.json && '
                         'reprise claude-integration-apply < plan.json'))
    return rows


def _client_codex(ctx, clients):
    rows = []
    if not ctx['codex_program']:
        rows.append(item('codex', 'client', 'absent', 'Aucun exécutable codex.', None))
    else:
        base = Path(ctx['state']).absolute().parent / 'integration-releases'
        managed = codex_config_update.read_manifest(codex_config_update.manifest_path(base)) or {}
        installed = managed.get('status') == 'installed'
        rows.append(item('codex', 'client', 'ok' if installed else 'todo',
                         'Entrées MCP Codex gérées : %s.' % ', '.join(sorted(managed.get('entries', {}))) if installed
                         else 'Aucune entrée MCP Codex gérée (manifeste absent).',
                         'reprise codex-integration-inspect' if installed else
                         'reprise codex-integration-plan --entry reprise-harness > plan.json && '
                         'reprise codex-integration-apply < plan.json'))
    return rows


def _client_antigravity(ctx, clients):
    rows = []
    app_target = ctx.get('antigravity_app')
    agy_target = ctx.get('agy_program')
    app_ok = bool(app_target and Path(app_target).is_dir() and (Path(app_target) / 'Contents').is_dir())
    agy_ok = bool(agy_target and Path(agy_target).is_file())
    managed = antigravity_integration.metadata(antigravity_integration.paths(ctx['home'])['managed']) or {}
    installed = managed.get('status') == 'installed'
    if not app_ok and not agy_ok and not installed:
        rows.append(item('antigravity', 'client', 'absent', 'Antigravity.app et CLI agy absents.', None))
    elif installed and managed.get('format') == 1:
        # #542 : l'ancienne installation (entrée plugins.json hors workspace) est ignorée par agy.
        # 'blocked' : affiché comme problème (Réseau des agents), pas « Configuré ».
        rows.append(item('antigravity', 'client', 'blocked',
                         'Ancienne installation Antigravity ignorée par agy (#542) : replanifier pour migrer '
                         'le plugin vers ~/.gemini/config/plugins.',
                         'reprise antigravity-integration-plan > plan.json && '
                         'reprise antigravity-integration-apply < plan.json'))
    elif installed:
        suffix = ' ; CLI agy présent (Gratuit · Non privé).' if agy_ok else '.'
        rows.append(item('antigravity', 'client', 'ok',
                         'Plugin Antigravity géré installé dans ~/.gemini/config/plugins' + suffix,
                         'reprise antigravity-integration-verify'))
    else:
        surface = 'Antigravity.app + CLI agy' if (app_ok and agy_ok) else ('Antigravity.app' if app_ok else 'CLI agy')
        rows.append(item('antigravity', 'client', 'todo',
                         '%s détecté sans plugin Reprise géré.' % surface,
                         'reprise antigravity-integration-plan --project-root <workspace> > plan.json && '
                         'reprise antigravity-integration-apply < plan.json'))
    return rows


def _base_policy_shadow(ctx):
    """#325 : moteur de politique (ombre). Charge et stratifie policy/routing.dl et
    lit le drapeau ; aucune base ouverte, seul le journal est observé par stat()."""
    import policy_shadow
    status = policy_shadow.status_line()
    journal = Path(ctx['state']) / policy_shadow.JOURNAL_NAME
    size = journal.stat().st_size if journal.is_file() else 0
    if not status['enabled']:
        return [item('policy-shadow', 'base', 'absent',
                     'Moteur de politique (ombre) désactivé par %s ; aucune décision n’en dépend.' % policy_shadow.ENV_SWITCH,
                     None)]
    return [item('policy-shadow', 'base', 'ok',
                 'Moteur de politique (ombre) : %d règles chargées et stratifiées (%s) ; observe sans décider ; '
                 'journal %d octets.' % (status['rules'], ', '.join(status['labels']), size),
                 'reprise policy shadow-report')]


CLIENTS = (('dsh', _client_dsh),
           ('claude-code', _client_claude_code),
           ('claude-desktop', _client_claude_desktop),
           ('codex', _client_codex),
           ('antigravity', _client_antigravity))


def guarded(ident, role, probe):
    """Une sonde en échec devient une ligne blocked, jamais une exception."""
    try:
        return probe()
    except Exception as error:  # noqa: BLE001 - rapport de diagnostic, jamais d'arrêt
        return [item(ident, role, 'blocked', 'Contrôle impossible : %s' % (str(error) or type(error).__name__), None)]


def check(ctx):
    state = Path(ctx['state'])
    ready = initialized(state) or (state / 'tasks.sqlite').is_file()
    rows = [item('reprise-state', 'base', 'ok' if ready else 'todo',
                 ('État Reprise prêt : %s' % state) if ready else ('État Reprise non initialisé : %s' % state),
                 None if ready else 'reprise state-init --target %s  (ou state-import)' % state)]
    clients = {}
    try:
        clients = dsh_clients(ctx)
    except Exception as error:  # noqa: BLE001
        rows.append(item('dsh', 'client', 'blocked', 'Contrôle impossible : %s' % (str(error) or type(error).__name__), None))
    for ident, probe in ROUTES:
        rows += guarded(ident, 'route', lambda probe=probe: probe(ctx, clients))
    for ident, probe in CLIENTS:
        rows += guarded(ident, 'client', lambda probe=probe: probe(ctx, clients))
    rows += guarded('run-sockets', 'base', lambda: _base_run_sockets(ctx))
    rows += guarded('policy-shadow', 'base', lambda: _base_policy_shadow(ctx))
    return {'status': 'checked', 'state': str(state), 'side_effects': 'none (connect() on sockets only)',
            'inference_executed': False, 'items': rows,
            'summary': {name: sum(1 for row in rows if row['state'] == name) for name in STATES}}


def render(result):
    lines = ['Reprise — premier déploiement (lecture seule) ; état : %s' % result['state']]
    for row in result['items']:
        lines.append('[%-7s] %-6s %-20s %s' % (row['state'], row['role'], row['id'], row['reason']))
        if row['next_action']:
            lines.append('%38s→ %s' % ('', row['next_action']))
    lines.append('Résumé : ' + ', '.join('%s=%d' % pair for pair in result['summary'].items()))
    lines.append('Procédure : ' + RUNBOOK)
    return '\n'.join(lines)


def main(root, argv=None):
    parser = argparse.ArgumentParser(prog='reprise setup', description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='command', required=True)
    command = sub.add_parser('check', help='État de chaque harness, sans effet de bord')
    command.add_argument('--json', action='store_true')
    command.add_argument('--state', help='Dossier d’état Reprise à lire (défaut : emplacement standard)')
    args = parser.parse_args(argv)
    result = check(context(root, args.state))
    print(json.dumps(result, ensure_ascii=False) if args.json else render(result))
    return 0


if __name__ == '__main__':
    sys.exit(main(Path(__file__).resolve().parent, sys.argv[1:]))
