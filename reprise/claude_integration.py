"""Managed Claude Desktop MCP configuration, without starting or reloading Desktop."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

import gh_integration
import memory_integration
from app_paths import state_location
import runtime_paths
from harness_integration import (atomic, bundle_info, digest, encoded, file_hash,
                                 release_check, stage_release)


def paths(home):
    home = Path(home).expanduser().absolute()
    if home.is_symlink():
        raise ValueError('Dossier utilisateur symbolique refusé.')
    home = home.resolve(strict=True)
    config = home / 'Library/Application Support/Claude/claude_desktop_config.json'
    managed = home / 'Library/Application Support/Reprise/claude-integration'
    for target in (config, managed / 'managed.json', managed / 'lock'):
        safe_path(target, home)
    return home, config, managed


def safe_path(target, home):
    if '..' in target.parts or not target.is_relative_to(home):
        raise ValueError('Destination hors du dossier utilisateur.')
    for candidate in (target, *target.parents):
        if candidate == home.parent:
            break
        if candidate.is_symlink():
            raise ValueError('Destination symbolique refusée.')


def read_config(config):
    file_hash(config)
    value = json.loads(config.read_text()) if config.exists() else {}
    if not isinstance(value, dict) or not isinstance(value.get('mcpServers', {}), dict):
        raise ValueError('Configuration Claude incompatible ; aucune réécriture.')
    return value


def metadata(managed):
    target = managed / 'managed.json'
    file_hash(target)
    if not target.exists():
        return None
    value = json.loads(target.read_text())
    if not isinstance(value, dict) or value.get('format') != 1:
        raise ValueError('Manifeste Claude incompatible.')
    return value


def entry_hash(entry):
    return digest(encoded(entry).encode())


CONNECTOR_NAME = 'reprise-harness'
AUTHORIZATION_NOTICE = 'Dans Claude, autorisez les outils du connecteur reprise-harness pour recevoir les tâches, rendre les résultats et déléguer. Reprise ne peut pas accorder ces autorisations à votre place.'


def inspect(root, home=None):
    home, config, managed = paths(home or Path.home())
    value, old = read_config(config), metadata(managed)
    servers = value.get('mcpServers', {})
    entry = servers.get(CONNECTOR_NAME)
    return {'status': 'inspected', 'home': str(home), 'config_exists': config.exists(),
            'connector_name': CONNECTOR_NAME if entry is not None else None,
            'configuration_written': entry is not None,
            'managed': bool(old and entry is not None and old.get('entry_sha256') == entry_hash(entry)),
            'project': old.get('project') if old else None,
            'memory': memory_integration.selected(old),
            'gh': gh_integration.selected(old),
            'retired_options': retired_options(entry),
            'client_loaded': 'unknown', 'message': 'Inspection locale ; aucun client chargé ni redémarré.'}


# #252 : await_task et claim_next sont toujours exposés. Une entrée ou un
# manifeste installés avant portent encore ces options : un nouveau plan les
# retire, et verify refuse l'entrée tant qu'elle n'a pas été réinstallée.
RETIRED_OPTIONS = ('--enable-await', '--enable-queue')
RETIRED_MANIFEST_KEYS = ('enable_await', 'enable_queue')


def retired_options(entry):
    args = entry.get('args') if isinstance(entry, dict) else None
    return [arg for arg in RETIRED_OPTIONS if isinstance(args, list) and arg in args]


GH_ACTOR = 'claude-desktop'


def desired(root, home, project, replace_probe, action='install', memory_access=None, memory_project_id=None, memory_scope_id=None, gh_access=None):
    home, config, managed = paths(home)
    project = Path(project).expanduser().resolve(strict=True)
    if not project.is_dir() or type(replace_probe) is not bool:
        raise ValueError('Projet existant et options valides requises.')
    original = read_config(config)
    old = metadata(managed)
    if old:
        old = {key: value for key, value in old.items() if key not in RETIRED_MANIFEST_KEYS}
    memory = memory_integration.selected(old, memory_access, memory_project_id, memory_scope_id, action=action)
    memory_managed = memory['access'] != 'off' or 'memory' in (old or {}) or memory_project_id is not None or memory_scope_id is not None
    gh_managed = gh_integration.managed(old, gh_access)
    gh = gh_integration.selected(old, gh_access, action=action, actor=GH_ACTOR)
    servers = dict(original.get('mcpServers', {}))
    gh_existing = servers.get(gh_integration.CONNECTOR)
    if gh_integration.CONNECTOR in servers and (not old or not old.get('gh_entry_sha256') or entry_hash(gh_existing) != old['gh_entry_sha256']):
        raise ValueError('Entrée reprise-gh personnalisée ou non gérée ; aucun écrasement.')
    memory_existing = servers.get(memory_integration.CONNECTOR)
    if memory_integration.CONNECTOR in servers and (not old or not old.get('memory_entry_sha256') or entry_hash(memory_existing) != old['memory_entry_sha256']):
        raise ValueError('Entrée reprise-memory personnalisée ou non gérée ; aucun écrasement.')
    existing = servers.get(CONNECTOR_NAME)
    if existing is not None and (not old or old.get('entry_sha256') != entry_hash(existing)):
        raise ValueError('Entrée reprise-harness personnalisée ou non gérée ; aucun écrasement.')
    if action not in ('install', 'remove'):
        raise ValueError('Action invalide.')
    if action == 'remove':
        if not old or old.get('status') not in ('installed', 'removed'):
            raise ValueError('Aucune intégration Claude gérée à retirer.')
        if old.get('project') != str(project):
            raise ValueError('Projet sélectionné différent du connecteur géré.')
        servers.pop(CONNECTOR_NAME, None)
        servers.pop(memory_integration.CONNECTOR, None)
        servers.pop(gh_integration.CONNECTOR, None)
        manifest = dict(old, status='removed', entry_sha256=None)
        if memory_managed:
            manifest.update(memory=memory, memory_entry_sha256=None)
        if gh_managed:
            manifest.update(gh=gh, gh_entry_sha256=None)
        return home, config, managed, dict(original, mcpServers=servers), manifest, None, None
    replaced_probe = (old or {}).get('replaced_probe')
    probe = servers.get('reprise_quick_probe')
    if probe is not None and replace_probe:
        args = probe.get('args') if isinstance(probe, dict) else None
        script_args = list(args) if isinstance(args, list) else []
        while script_args and script_args[0] in ('-E', '-s', '-B'):
            script_args.pop(0)
        if (len(script_args) != 3 or not all(isinstance(arg, str) for arg in script_args)
                or Path(script_args[0]).name != 'desktop_job_probe.py' or not Path(script_args[0]).is_absolute()
                or script_args[1] != '--state' or not Path(script_args[2]).is_absolute()):
            raise ValueError('Ancien probe non reconnu ; aucun retrait.')
        replaced_probe = {'entry_sha256': entry_hash(probe), 'original_config_sha256': file_hash(config),
                          'recovery': 'Private config.json backup; never automatically restored.'}
        del servers['reprise_quick_probe']
    helpers, runtime, identity = bundle_info(root)
    if not (helpers / 'claude_mcp.py').is_file():
        raise ValueError('Connecteur unifié absent du bundle ; reconstruire Reprise.')
    main_state = state_location(root).absolute()
    memory_integration.validate_binding(main_state, memory, project, 'claude')
    if memory['access'] != 'off' and not (helpers / 'reprise_memory_mcp.py').is_file():
        raise ValueError('Reconstruire le bundle avec le connecteur mémoire.')
    gh, _ = gh_integration.fallback(_gh_dir(main_state, gh), gh, gh_access, GH_ACTOR)
    if gh['access'] != 'off':
        gh_integration.state_dir(main_state)
        if not (helpers / 'reprise_gh_mcp.py').is_file():
            raise ValueError('Reconstruire le bundle avec le connecteur gh.')
    quick_state = state_location(root, 'quick-state').absolute()
    chatgpt_state = state_location(root, 'chatgpt-state').absolute()
    release = main_state.parent / 'integration-releases' / identity
    program = release / 'Contents/Resources/runtime/bin/python3'
    args = ['-E', '-s', '-B', str(release / 'Contents/Resources/helpers/claude_mcp.py'),
            '--project-root', str(project), '--state', str(quick_state), '--expert-state', str(main_state),
            '--socket', str(home / '.codex/app-server-control/app-server-control.sock'),
            '--chatgpt-state', str(chatgpt_state)]
    entry = {'command': str(program), 'args': args}
    servers[CONNECTOR_NAME] = entry
    memory_entry = memory_integration.entry(release, main_state, memory, 'claude-desktop')
    if memory_entry is None:
        servers.pop(memory_integration.CONNECTOR, None)
    else:
        servers[memory_integration.CONNECTOR] = memory_entry
    gh_entry = gh_integration.entry(release, main_state.parent, gh, GH_ACTOR)
    if gh_entry is None:
        servers.pop(gh_integration.CONNECTOR, None)
    else:
        servers[gh_integration.CONNECTOR] = gh_entry
    configured = dict(original, mcpServers=servers)
    manifest = {'format': 1, 'status': 'installed', 'connector_name': CONNECTOR_NAME, 'project': str(project),
                'state': str(main_state), 'quick_state': str(quick_state),
                'entry_sha256': entry_hash(entry), 'release': str(release), 'release_identity': identity}
    if memory_managed:
        manifest.update(memory=memory, memory_entry_sha256=entry_hash(memory_entry) if memory_entry else None)
    if gh_managed:
        manifest.update(gh=gh, gh_entry_sha256=entry_hash(gh_entry) if gh_entry else None)
    if replaced_probe is not None:
        manifest['replaced_probe'] = replaced_probe
    return home, config, managed, configured, manifest, helpers, runtime


def _gh_dir(state, gh):
    if gh['access'] != 'off':
        return gh_integration.state_dir(state)
    try:
        return gh_integration.state_dir(state)
    except ValueError:
        return None  # Aucun jeton n'a pu être émis hors de l'emplacement standard.


def plan(root, home, project, replace_probe=False, action='install', memory_access=None, memory_project_id=None, memory_scope_id=None, gh_access=None):
    old = metadata(paths(home)[2])
    home, config, managed, configured, manifest, _, _ = desired(root, home, project, replace_probe, action, memory_access, memory_project_id, memory_scope_id, gh_access)
    changes = []
    for target, value in ((config, configured), (managed / 'managed.json', manifest)):
        before, after = file_hash(target), digest(encoded(value).encode())
        if before != after:
            changes.append({'path': str(target), 'before_sha256': before, 'after_sha256': after})
    public = {'format': 1, 'action': action, 'home': str(home), 'project': manifest['project'], 'replace_probe': replace_probe,
              'config_sha256': file_hash(config), 'manifest_sha256': file_hash(managed / 'managed.json'),
              'release': manifest['release'], 'release_identity': manifest['release_identity'], 'changes': changes}
    if 'memory' in manifest:
        public['memory'] = manifest['memory']
    if 'gh' in manifest:
        # Hors de `changes`, couvert par l'empreinte ; chemin et token_id seulement.
        public['gh'] = {'access': manifest['gh']['access'], 'actor': GH_ACTOR, 'requested': gh_access}
        previous = gh_integration.selected(old)
        if action == 'install' and gh_access is None and previous['access'] == 'write' and manifest['gh']['access'] == 'read':
            public['gh']['reason'] = 'token_' + gh_integration.observe(_gh_dir(manifest['state'], manifest['gh']), GH_ACTOR)['auth']
        public['gh_token'] = gh_integration.token_plan(_gh_dir(manifest['state'], manifest['gh']), manifest['gh'], gh_access, GH_ACTOR)
    public['fingerprint'] = digest(encoded(public).encode())
    return public


@contextmanager
def locked(managed, home):
    safe_path(managed / 'lock', home)
    managed.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(managed / 'lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Une installation Claude est déjà active.')
        yield


def apply(root, public):
    if not isinstance(public, dict) or public.get('format') != 1:
        raise ValueError('Plan incompatible.')
    unsigned = {key: value for key, value in public.items() if key != 'fingerprint'}
    if digest(encoded(unsigned).encode()) != public.get('fingerprint'):
        raise ValueError('Plan modifié ; refaire la prévisualisation.')
    home, config, managed = paths(public['home'])
    with locked(managed, home):
        gh_requested = (public.get('gh') or {}).get('requested')
        if plan(root, home, public['project'], public['replace_probe'], public['action'], public.get('memory', {}).get('access'), public.get('memory', {}).get('project_id'), public.get('memory', {}).get('scope_id'), gh_requested) != public:
            raise ValueError('Configuration ou bundle modifié ; refaire le plan.')
        token = public.get('gh_token')
        token_action = (token or {}).get('action')
        gh_dir = gh_integration.state_dir(state_location(root).absolute()) if token_action in ('issue', 'revoke') else None
        if gh_dir is not None and token['path'] != str(gh_integration.token_path(gh_dir, GH_ACTOR)):
            raise ValueError('Chemin de jeton gh inattendu.')
        if not public['changes']:
            if token_action not in ('issue', 'revoke'):
                return {'status': 'completed', 'changed': False, 'client_loaded': 'unknown'}
            gh_integration.before_publication(token, gh_dir, GH_ACTOR)
            gh_integration.after_publication(token, gh_dir, GH_ACTOR)
            return {'status': 'completed', 'changed': True, 'client_loaded': 'unknown', 'message': 'Jeton gh traité ; configuration identique.'}
        _, _, _, configured, manifest, helpers, runtime = desired(root, home, public['project'], public['replace_probe'], public['action'], public.get('memory', {}).get('access'), public.get('memory', {}).get('project_id'), public.get('memory', {}).get('scope_id'), gh_requested)
        if public['action'] == 'install':
            stage_release(helpers, runtime, Path(public['release']))
            release_check(Path(public['release']))
        backup = managed / 'backups' / str(uuid.uuid4())
        safe_path(backup, home)
        backup.mkdir(parents=True, mode=0o700)
        before = {}
        for name, target in (('config.json', config), ('managed.json', managed / 'managed.json')):
            safe_path(target, home)
            before[target] = target.read_bytes() if target.exists() else None
            if before[target] is not None:
                saved = backup / name
                saved.write_bytes(before[target])
                saved.chmod(0o600)
        after_config = digest(encoded(configured).encode())
        after_manifest = digest(encoded(manifest).encode())
        wrote_config = False
        try:
            if public['action'] == 'install':
                memory_integration.validate_binding(manifest['state'],
                    manifest.get('memory', {'access': 'off', 'project_id': None}), manifest['project'], 'claude')
            # Recheck both files after release staging and backup I/O.
            if file_hash(config) != public['config_sha256'] or file_hash(managed / 'managed.json') != public['manifest_sha256']:
                raise ValueError('Modification concurrente avant publication ; aucune réécriture.')
            # Révocation avant tout retrait ou réécriture de l'entrée gh.
            if gh_dir is not None:
                gh_integration.before_publication(token, gh_dir, GH_ACTOR)
            wrote_config = True
            atomic(config, encoded(configured))
            if file_hash(config) != after_config or file_hash(managed / 'managed.json') != public['manifest_sha256']:
                raise ValueError('Modification concurrente après publication ; réconcilier les sauvegardes.')
            atomic(managed / 'managed.json', encoded(manifest))
            if file_hash(config) != after_config or file_hash(managed / 'managed.json') != after_manifest:
                raise ValueError('Publication modifiée ; sauvegardes conservées.')
        except BaseException:
            # Restore only our exact publication, never a concurrent user edit.
            target = managed / 'managed.json'
            if file_hash(target) == after_manifest:
                if before[target] is None:
                    target.unlink()
                else:
                    atomic(target, before[target].decode('utf-8'))
            if wrote_config and file_hash(config) == after_config:
                old_config = before[config]
                if old_config is None:
                    config.unlink()
                else:
                    atomic(config, old_config.decode('utf-8'))
            raise
        # Hors du rollback : un échec d'émission laisse la configuration publiée en lecture seule.
        if gh_dir is not None:
            gh_integration.after_publication(token, gh_dir, GH_ACTOR)
    return {'status': 'completed', 'changed': True, 'backup': str(backup), 'client_loaded': 'unknown',
            'authorization_notice': AUTHORIZATION_NOTICE,
            'message': 'Connecteur reprise-harness configuré. ' + AUTHORIZATION_NOTICE}


def verify(root, home=None, project=None):
    home, config, managed = paths(home or Path.home())
    old = metadata(managed)
    servers = read_config(config).get('mcpServers', {})
    entry = servers.get(CONNECTOR_NAME)
    if not old or old.get('status') != 'installed' or entry is None:
        raise ValueError('Connecteur géré absent ou modifié.')
    if project is not None and str(Path(project).expanduser().resolve(strict=True)) != old.get('project'):
        raise ValueError('Le workspace sélectionné ne correspond pas au projet du connecteur installé.')
    if old.get('connector_name') != CONNECTOR_NAME:
        raise ValueError('Manifeste sans le nom de connecteur reprise-harness ; refaire claude-integration-plan puis apply.')
    args = entry.get('args') if isinstance(entry, dict) else None
    if not isinstance(args, list) or retired_options(entry):
        raise ValueError('Connecteur installé avant #252 ; refaire claude-integration-plan puis apply.')
    if entry_hash(entry) != old.get('entry_sha256'):
        raise ValueError('Connecteur géré absent ou modifié.')
    memory = memory_integration.selected(old)
    memory_integration.validate_binding(old['state'], memory, old['project'], 'claude')
    expected_memory = memory_integration.entry(old['release'], old['state'], memory, 'claude-desktop')
    configured_memory = servers.get(memory_integration.CONNECTOR)
    if configured_memory != expected_memory or (configured_memory is not None and entry_hash(configured_memory) != old.get('memory_entry_sha256')):
        raise ValueError('Connecteur mémoire absent, personnalisé ou hors périmètre.')
    gh = gh_integration.selected(old)
    gh_dir = Path(old['state']).absolute().parent
    expected_gh = gh_integration.entry(old['release'], gh_dir, gh, GH_ACTOR)
    configured_gh = servers.get(gh_integration.CONNECTOR)
    if configured_gh != expected_gh or (configured_gh is not None and entry_hash(configured_gh) != old.get('gh_entry_sha256')):
        raise ValueError('Connecteur gh absent, personnalisé ou hors périmètre.')
    selected_state = state_location(root).resolve()
    release = Path(old['release'])
    if (old.get('state') != str(selected_state) or release.parent.resolve() != (selected_state.parent / 'integration-releases').resolve()
            or release.name != old.get('release_identity') or len(release.name) != 64
            or any(c not in '0123456789abcdef' for c in release.name) or release.is_symlink() or release.parent.is_symlink()):
        raise ValueError('Release hors de l’installation sélectionnée.')
    release_check(release)
    command = [str(release / 'Contents/Resources/runtime/bin/python3'), '-E', '-s', '-B',
               str(release / 'Contents/Resources/helpers/claude_mcp.py'), '--project-root', old['project']]
    requests = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},
                {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {}}]
    with tempfile.TemporaryDirectory(prefix='reprise-claude-check-') as temporary:
        command += ['--state', str(Path(temporary) / 'quick'), '--expert-state', str(Path(temporary) / 'expert'),
                    '--socket', str(home / '.codex/app-server-control/app-server-control.sock'),
                    '--chatgpt-state', str(Path(temporary) / 'chatgpt-state')]
        env = {k: v for k, v in os.environ.items() if not k.startswith(('PYTHON', 'DYLD_')) and k != 'AGENT_RESUME_STATE'}
        response = subprocess.run(command, input='\n'.join(json.dumps(r) for r in requests) + '\n',
                                  capture_output=True, text=True, timeout=20, env=env, check=True)
    messages = [json.loads(line) for line in response.stdout.splitlines()]
    info = next(m['result']['serverInfo'] for m in messages if m.get('id') == 1)
    tools = next(m['result']['tools'] for m in messages if m.get('id') == 2)
    names = sorted(tool['name'] for tool in tools)
    if not {'get_task', 'submit_result', 'await_task', 'claim_next', 'reprise_backends', 'reprise_requests', 'reprise_delegate', 'reprise_followup'}.issubset(names):
        raise ValueError('Outils du connecteur unifié incomplets.')
    daemon = {'binding': 'unknown', 'dispatch_supported': 'unknown', 'capabilities_observed': False}
    client = None
    try:
        from claude_desktop_rpc import Client
        client = Client(None, {'socket': str(home / runtime_paths.QUICK_APPLY_SOCKET_REL)}, timeout=2)
        initialized = client.call('initialize', {})
        daemon['version'] = initialized.get('serverInfo', {}).get('version', 'unknown')
        observed = client.call('quick_entry/capabilities', {})
        matches = (observed.get('project_root') == old['project'] and
                   observed.get('state_sha256') == hashlib.sha256(str(Path(old['quick_state']).resolve()).encode()).hexdigest())
        daemon.update(binding='matched' if matches else 'mismatch',
                      dispatch_supported=observed.get('dispatch_supported', 'unknown'),
                      capabilities_observed=True)
    except (OSError, ValueError, TimeoutError):
        pass
    finally:
        if client:
            client.close()
    memory_probe = memory_integration.probe(expected_memory, memory)
    extra = {'gh': gh_integration.probe(expected_gh, gh, gh_dir, GH_ACTOR)} if 'gh' in old else {}
    return {'status': 'verified', 'memory': memory_probe, **extra, 'daemon': daemon, 'bridge_tools': names, 'bridge_version': info['version'],
            'client_loaded': 'unknown', 'inference_executed': False,
            'next_step': 'Recharger Claude lorsque son travail le permet et démarrer le claude-desktopd de cette release ; vérifier le rattachement projet/état.',
            'message': 'Release vérifié par initialize/tools/list ; chargement par Claude Desktop non observé.'}


def main(root, argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('claude-integration-inspect', 'claude-integration-plan', 'claude-integration-verify'):
        command = sub.add_parser(name)
        command.add_argument('--home', default=str(Path.home()))
        if name == 'claude-integration-verify':
            command.add_argument('--project')
        if name == 'claude-integration-plan':
            command.add_argument('--project', required=True)
            command.add_argument('--replace-probe', action='store_true')
            command.add_argument('--action', choices=('install', 'remove'), default='install')
            command.add_argument('--memory-access', choices=('off', 'read', 'write'), default=None)
            command.add_argument('--memory-project-id')
            command.add_argument('--memory-scope-id', help='Scope v2 préexistant explicitement sélectionné')
            command.add_argument('--gh-access', choices=gh_integration.ACCESS, default=None,
                                 help='Service gh : off (défaut), read, write (jeton émis à l’apply)')
    sub.add_parser('claude-integration-apply')
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if args.command.endswith('-inspect'):
            result = inspect(root, args.home)
        elif args.command.endswith('-plan'):
            result = {'status': 'planned', 'plan': plan(root, args.home, args.project, args.replace_probe, args.action, args.memory_access, args.memory_project_id, args.memory_scope_id, args.gh_access)}
        elif args.command.endswith('-apply'):
            result = apply(root, json.loads(sys.stdin.read(1024 * 1024))['plan'])
        else:
            result = verify(root, args.home, project=args.project)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, StopIteration):
        # Configurations can contain credentials; never echo parser errors or subprocess stderr.
        print(json.dumps({'status': 'refused', 'message': 'Installation refusée ; inspecter la configuration, les préconditions et les sauvegardes.'}))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0
