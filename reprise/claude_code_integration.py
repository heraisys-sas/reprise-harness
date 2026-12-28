"""Managed Claude Code (CLI) MCP entry, mediated exclusively by the claude CLI.

Claude Code keeps its local-scope MCP servers in a monolithic user file that
Reprise does not own. This module never opens, parses or rewrites that file:
every read goes through 'claude mcp get', every write through
'claude mcp add-json ... -s local' or 'claude mcp remove ... -s local', one
entry at a time (#295). Reprise only keeps its own manifest (desired value,
origin, timestamp) under Application Support.
"""
import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

from app_paths import state_location
import runtime_paths
import gh_integration
from integration_kit import (atomic, bundle_info, digest, encoded, file_hash,
                             plans_match, release_check, stage_release)
import harness_integration

CONNECTOR_NAME = 'reprise-harness'
SCOPE = 'local'
# Label printed by 'claude mcp get' for the local scope (Claude Code 2.1.x).
LOCAL_SCOPE_LABEL = 'Local config (private to you in this project)'
# 'claude mcp get' for an absent name (Claude Code 2.1.332, W7s): 'No MCP server named "<name>". ...'.
NOT_FOUND = 'No MCP server named "%s"' % CONNECTOR_NAME
# #270 lot 4c : entrée reprise-gh gérée, même scope local, même médiation CLI.
GH = gh_integration.CONNECTOR
GH_ACTOR = 'claude-code'
REQUIRED_TOOLS = ('wait_result', 'reprise_delegate', 'reprise_followup', 'reprise_backends', 'reprise_requests')
CLI_TIMEOUT = 60
REFUSED = 'Intégration Claude Code refusée ; inspecter les préconditions (aucune écriture effectuée par Reprise).'


def paths(home):
    home = Path(home).expanduser().absolute()
    if home.is_symlink():
        raise ValueError('Dossier utilisateur symbolique refusé.')
    home = home.resolve(strict=True)
    managed = home / 'Library/Application Support/Reprise/claude-code-integration'
    for target in (managed / 'managed.json', managed / 'lock'):
        safe_path(target, home)
    return home, managed


def safe_path(target, home):
    if '..' in target.parts or not target.is_relative_to(home):
        raise ValueError('Destination hors du dossier utilisateur.')
    for candidate in (target, *target.parents):
        if candidate == home.parent:
            break
        if candidate.is_symlink():
            raise ValueError('Destination symbolique refusée.')


def metadata(managed):
    target = managed / 'managed.json'
    file_hash(target)
    if not target.exists():
        return None
    value = json.loads(target.read_text())
    if not isinstance(value, dict) or value.get('format') != 1:
        raise ValueError('Manifeste Claude Code incompatible.')
    return value


def _durable(manifest):
    return {k: v for k, v in (manifest or {}).items() if k != 'updated_at'}


# --- claude CLI -----------------------------------------------------------

def resolve_program(program, home):
    """Absolute, existing, executable claude binary; never assumed."""
    if program is None:
        found = shutil.which('claude', path=os.environ.get('PATH', ''))
        if not found:
            for candidate in (Path(home) / '.local/bin/claude',
                              Path('/opt/homebrew/bin/claude'),
                              Path('/usr/local/bin/claude')):
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    found = str(candidate)
                    break
        if not found:
            raise ValueError('Binaire claude introuvable (PATH, ~/.local/bin/claude, Homebrew) ; passer --claude-program.')
        program = os.path.abspath(found)
    if (not isinstance(program, str) or not program or '\n' in program or '\0' in program
            or not os.path.isabs(program) or os.path.normpath(program) != program):
        raise ValueError('Binaire claude : chemin absolu canonique requis.')
    try:
        target = Path(program).resolve(strict=True)
    except OSError:
        raise ValueError('Binaire claude introuvable : ' + program)
    if not target.is_file() or not os.access(target, os.X_OK):
        raise ValueError('Binaire claude non exécutable : ' + program)
    if target.stat().st_uid not in (os.getuid(), 0):
        raise ValueError('Binaire claude appartenant à un autre utilisateur refusé.')
    for item in {target, target.parent, Path(program).parent}:
        if item.stat().st_mode & 0o002:
            raise ValueError('Binaire claude ou dossier modifiable par tous refusé.')
    # The given path is kept (e.g. ~/.local/bin/claude follows CLI updates).
    return program


def _env(home):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('PYTHON', 'DYLD_')) and k not in ('REPRISE_STATE', 'CLAUDECODE')}
    env['HOME'] = str(home)
    return env


def _cli(program, home, workspace, *args):
    # argv list, never a shell; cwd selects the Claude Code project of the local scope.
    return subprocess.run([program, 'mcp', *args], cwd=str(workspace), env=_env(home),
                          capture_output=True, text=True, timeout=CLI_TIMEOUT)


def observe(program, home, workspace, name=CONNECTOR_NAME):
    """Parse 'claude mcp get <name>' (no -s option exists on get)."""
    result = _cli(program, home, workspace, 'get', name)
    text = (result.stdout or '') + (result.stderr or '')
    if 'No MCP server named "%s"' % name in text and '  Scope:' not in (result.stdout or ''):
        return {'present': False}
    if result.returncode != 0:
        raise ValueError('claude mcp get a échoué (code %s) ; aucune décision.' % result.returncode)
    fields, env_lines, in_env = {}, [], False
    for line in (result.stdout or '').splitlines():
        if in_env and line.startswith('    '):
            env_lines.append(line.strip())
            continue
        in_env = False
        stripped = line.strip()
        for key in ('Scope', 'Status', 'Issue', 'Type', 'Command', 'Args', 'URL', 'Timeout'):
            if stripped.startswith(key + ':'):
                fields[key.lower()] = stripped[len(key) + 1:].strip()
                break
        else:
            if stripped == 'Environment:':
                in_env = True
    if 'scope' not in fields:
        raise ValueError('Sortie claude mcp get non reconnue ; aucune décision.')
    status = fields.get('status', '')
    health = 'failed' if 'Failed' in status else 'connected' if 'Connected' in status else 'unknown'
    normalized = {'scope': fields['scope'], 'type': fields.get('type'), 'command': fields.get('command'),
                  'args': fields.get('args', ''), 'url': fields.get('url'), 'timeout': fields.get('timeout'),
                  # Environment values may be secrets: only their digest is kept.
                  'env_sha256': digest(encoded(sorted(env_lines)).encode())}
    return {'present': True, 'normalized': normalized, 'sha256': digest(encoded(normalized).encode()),
            'local': fields['scope'] == LOCAL_SCOPE_LABEL, 'health': health,
            'command_exists': bool(fields.get('command')) and os.access(fields['command'], os.X_OK),
            'raw': result.stdout}


def rendered(entry):
    """What 'claude mcp get' prints for an entry Reprise wrote."""
    return {'scope': LOCAL_SCOPE_LABEL, 'type': 'stdio', 'command': entry['command'],
            'args': ' '.join(entry['args']), 'url': None, 'timeout': None,
            'env_sha256': digest(encoded(sorted('%s=%s' % kv for kv in entry.get('env', {}).items())).encode())}


# --- desired value ----------------------------------------------------------

def _workspace(path):
    workspace = Path(path).expanduser().resolve(strict=True)
    if not workspace.is_dir():
        raise ValueError('Projet Claude Code existant requis.')
    return workspace


def installed_route_programs():
    """(dsh_program, autoclaw_program) installés, détectés comme l'intégration Harness (#320, #321, #376)."""
    dsh_path = harness_integration.DSH_PROGRAM
    dsh_program = str(dsh_path) if dsh_path.is_file() and os.access(dsh_path, os.X_OK) else None
    return dsh_program, harness_integration._installed_autoclaw()


# #511 : route gratuite et privée (OAuth Google). antigravity-cli (non privé) branché
# depuis #561 (décision opérateur 16/12) ; chaque appel exige allow_non_private.
ANTIGRAVITY_APP = Path('/Applications/Antigravity.app')


def installed_antigravity_app():
    """Chemin d'Antigravity.app s'il est installé, sinon None (#511)."""
    return str(ANTIGRAVITY_APP) if ANTIGRAVITY_APP.is_dir() else None


def installed_agy_program(home):
    """CLI agy installé (~/.local/bin/agy ou PATH), sinon None (#561)."""
    import antigravity_expert
    return antigravity_expert.default_agy_program(home)


def desired_entry(release, home, project_root, dsh_program=None, autoclaw_program=None, antigravity_app=None,
                  agy_program=None, caller_backend='claude-code'):
    helpers = release / 'Contents/Resources/helpers'
    # No --state/--chatgpt-state: the release is a bundle, app_paths resolves
    # Application Support. No --chatgpt-dispatch (default since #282). No
    # --tools: every tool, wait_result included, stays exposed.
    args = ['-E', '-s', '-B', str(helpers / 'expert_mcp.py'), '--project-root', str(project_root),
            '--socket', str(home / runtime_paths.CODEX_APP_SERVER_SOCKET_REL),
            '--desktop-socket', str(home / runtime_paths.QUICK_APPLY_SOCKET_REL)]
    if caller_backend:
        args += ['--caller-backend', str(caller_backend)]
    metaai = home / 'Library/Application Support/Reprise/connections/metaai.json'
    # An explicit but missing --metaai-config stops expert_mcp at startup.
    if metaai.is_file():
        args += ['--metaai-config', str(metaai)]
    # #376 : routes Reprise → DSH / AutoClaw, comme l'intégration Harness ; explicites
    # (antigravity_integration ajoute les siennes sur cette base).
    if dsh_program:
        args.extend(['--dsh-program', str(dsh_program)])
    if autoclaw_program:
        args.extend(['--autoclaw-program', str(autoclaw_program)])
    if antigravity_app:
        args.extend(['--antigravity-app', str(antigravity_app)])
    if agy_program:
        args.extend(['--agy-program', str(agy_program)])
    return {'type': 'stdio', 'command': str(release / 'Contents/Resources/runtime/bin/python3'),
            'args': args, 'env': {}}


def _release(root, home):
    helpers, runtime, identity = bundle_info(root)
    if not (helpers / 'expert_mcp.py').is_file():
        raise ValueError('expert_mcp.py absent du bundle ; reconstruire Reprise.')
    state = state_location(root).absolute()
    expected = home / 'Library/Application Support/Reprise/state'
    same = state.resolve() == expected.resolve() if expected.exists() else state == expected
    if not same:
        raise ValueError('État Reprise non standard : une entrée sans --state ne le résoudrait pas.')
    return helpers, runtime, identity, state.parent / 'integration-releases' / identity


def _decide(action, observed, old, entry, workspace, adopt_existing):
    if action == 'remove':
        if not old or old.get('status') not in ('installed', 'applying', 'removed'):
            raise ValueError('Aucune intégration Claude Code gérée à retirer.')
        if old.get('workspace') != str(workspace):
            raise ValueError('Projet différent de l’entrée gérée.')
        if not observed['present']:
            return []
        if not observed['local'] or observed['normalized'] != rendered(old['entry']):
            # Arbitrage #295 : une valeur modifiée par l'utilisateur est préservée.
            raise ValueError('Entrée reprise-harness modifiée ou hors scope local ; préservée, aucun retrait.')
        return ['remove']
    if not observed['present']:
        return ['add-json']
    if not observed['local']:
        raise ValueError('Entrée reprise-harness dans un autre scope ; aucun ajout local qui la masquerait.')
    managed = bool(old and old.get('status') in ('installed', 'applying') and old.get('workspace') == str(workspace)
                   and observed['normalized'] == rendered(old['entry']))
    if not managed and not adopt_existing:
        raise ValueError('Entrée reprise-harness locale non gérée ou personnalisée ; --adopt-existing requis pour la remplacer.')
    if observed['normalized'] == rendered(entry):
        return []
    return ['remove', 'add-json']


def _gh_dir(home, access):
    state = home / 'Library/Application Support/Reprise/state'
    if access != 'off':
        return gh_integration.state_dir(state)
    try:
        return gh_integration.state_dir(state)
    except ValueError:
        return None  # Aucun jeton n'a pu être émis hors de l'emplacement standard.


def gh_cli_entry(release, gh_dir, gh):
    entry = gh_integration.entry(release, gh_dir, gh, GH_ACTOR)
    return None if entry is None else {'type': 'stdio', 'command': entry['command'], 'args': entry['args'], 'env': {}}


def _decide_gh(action, observed, old, entry, workspace, adopt_existing):
    previous = (old or {}).get('gh_entry') if (old or {}).get('workspace') == str(workspace) else None
    if not observed['present']:
        return ['add-json'] if entry else []
    if not observed['local']:
        raise ValueError('Entrée reprise-gh dans un autre scope ; aucun ajout local qui la masquerait.')
    same = entry is not None and observed['normalized'] == rendered(entry)
    owned = previous is not None and observed['normalized'] == rendered(previous)
    if not owned and not same:
        if action == 'remove' or not adopt_existing:
            raise ValueError('Entrée reprise-gh locale non gérée ou personnalisée ; préservée (--adopt-existing requis pour la remplacer).')
    if entry is None:
        return ['remove']
    return [] if same else ['remove', 'add-json']


def _gh_desired(action, old, gh_access, home, program, workspace, release, adopt_existing):
    """Sélection gh, jeton (sans secret), entrée et opérations ; None si gh non géré."""
    if not gh_integration.managed(old, gh_access):
        return None
    gh = gh_integration.selected(old, gh_access, action=action, actor=GH_ACTOR)
    gh_dir = _gh_dir(home, gh['access'])
    gh, reason = gh_integration.fallback(gh_dir, gh, gh_access, GH_ACTOR) if action == 'install' else (gh, None)
    token = gh_integration.token_plan(gh_dir, gh, gh_access, GH_ACTOR)
    entry = gh_cli_entry(release, gh_dir, gh) if release is not None else None
    observed = observe(program, home, workspace, GH)
    operations = _decide_gh(action, observed, old, entry, workspace, adopt_existing)
    public = {'access': gh['access'], 'actor': GH_ACTOR, 'harness': gh_integration.harness_of(GH_ACTOR),
              'requested': gh_access}
    if reason:
        public['reason'] = reason
    return {'gh': gh, 'public': public, 'token': token, 'entry': entry, 'observed': observed,
            'operations': operations}


def desired(root, home, workspace, project_root=None, program=None, action='install', adopt_existing=False,
            gh_access=None):
    if action not in ('install', 'remove') or type(adopt_existing) is not bool:
        raise ValueError('Action ou option invalide.')
    if gh_access is not None and gh_access not in gh_integration.ACCESS:
        raise ValueError('Droit gh invalide.')
    home, managed = paths(home)
    workspace = _workspace(workspace)
    old = metadata(managed)
    if action == 'remove':
        if not old:
            raise ValueError('Aucune intégration Claude Code gérée à retirer.')
        program = resolve_program(program or old.get('program'), home)
        observed = observe(program, home, workspace)
        operations = _decide(action, observed, old, None, workspace, False)
        manifest = dict(_durable(old), status='removed', program=program)
        gh = _gh_desired(action, old, gh_access, home, program, workspace, None, False)
        if gh:
            manifest.update(gh=gh['gh'], gh_entry=None, gh_token_id=None)
        return home, managed, workspace, program, observed, operations, manifest, None, gh
    if program is None and old and old.get('workspace') == str(workspace):
        program = old.get('program')
    program = resolve_program(program, home)
    project_root = _workspace(project_root if project_root is not None else
                              (old or {}).get('project_root') if old and old.get('workspace') == str(workspace) else workspace)
    helpers, runtime, identity, release = _release(root, home)
    dsh_program, autoclaw_program = installed_route_programs()
    entry = desired_entry(release, home, project_root, dsh_program=dsh_program, autoclaw_program=autoclaw_program,
                          antigravity_app=installed_antigravity_app(), agy_program=installed_agy_program(home))
    observed = observe(program, home, workspace)
    operations = _decide(action, observed, old, entry, workspace, adopt_existing)
    manifest = {'format': 1, 'status': 'installed', 'origin': 'reprise-managed', 'connector_name': CONNECTOR_NAME,
                'scope': SCOPE, 'workspace': str(workspace), 'project_root': str(project_root), 'program': program,
                'entry': entry, 'entry_sha256': digest(encoded(entry).encode()),
                'release': str(release), 'release_identity': identity}
    if adopt_existing and observed['present'] and operations:
        manifest['adopted'] = {'observed_sha256': observed['sha256']}
    elif old and old.get('adopted') and old.get('workspace') == str(workspace):
        manifest['adopted'] = old['adopted']
    gh = _gh_desired(action, old if old and old.get('workspace') == str(workspace) else None,
                     gh_access, home, program, workspace, release, adopt_existing)
    if gh:
        if gh['gh']['access'] != 'off' and not (helpers / 'reprise_gh_mcp.py').is_file():
            raise ValueError('Reconstruire le bundle avec le connecteur gh.')
        manifest.update(gh=gh['gh'], gh_entry=gh['entry'],
                        # Connu au plan si réutilisé ; renseigné après émission.
                        gh_token_id=gh['token']['token_id'] if gh['token']['action'] == 'reuse' else None)
    return home, managed, workspace, program, observed, operations, manifest, (helpers, runtime, release), gh


def plan(root, home, workspace, project_root=None, program=None, action='install', adopt_existing=False,
         gh_access=None):
    """Side-effect free: only 'claude mcp get' (health check) and local reads."""
    home, managed, workspace, program, observed, operations, manifest, staged, gh = desired(
        root, home, workspace, project_root, program, action, adopt_existing, gh_access)
    release_present = staged is None or (staged[2] / 'release.json').is_file()
    manifest_change = _durable(metadata(managed)) != _durable(manifest)
    public = {'format': 1, 'action': action, 'home': str(home), 'workspace': str(workspace),
              'project_root': manifest.get('project_root'), 'program': program, 'scope': SCOPE,
              'connector_name': CONNECTOR_NAME, 'adopt_existing': adopt_existing,
              'release': manifest.get('release'), 'release_identity': manifest.get('release_identity'),
              'release_present': release_present, 'entry_sha256': manifest.get('entry_sha256') if action == 'install' else None,
              # Health status is live and excluded: only the configured value is fingerprinted.
              'observed': {'present': observed['present'], 'local': observed.get('local'),
                           'sha256': observed.get('sha256')},
              'manifest_sha256': file_hash(managed / 'managed.json'),
              'operations': operations, 'manifest_change': manifest_change,
              'changed': bool(operations) or manifest_change or (action == 'install' and not release_present)}
    if gh:
        public.update(gh=gh['public'], gh_token=gh['token'], gh_operations=gh['operations'],
                      gh_observed={'present': gh['observed']['present'], 'local': gh['observed'].get('local'),
                                   'sha256': gh['observed'].get('sha256')})
        public['changed'] = (public['changed'] or bool(gh['operations'])
                             or gh['token']['action'] in ('issue', 'revoke'))
    public['fingerprint'] = digest(encoded(public).encode())
    return public


def completed(root, public):
    """Resume support: the plan's target is already in place (no further change)."""
    current = plan(root, public['home'], public['workspace'],
                   public['project_root'] if public['action'] == 'install' else None,
                   public['program'], public['action'], False, _gh_replay(public))
    if current['changed']:
        return False
    old = metadata(paths(public['home'])[1]) or {}
    return public['action'] != 'install' or old.get('release_identity') == public['release_identity']


@contextmanager
def locked(managed, home):
    safe_path(managed / 'lock', home)
    managed.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(managed / 'lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Une intégration Claude Code est déjà active.')
        yield


def _write_manifest(managed, manifest):
    atomic(managed / 'managed.json', encoded(dict(manifest, updated_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))))


def _gh_replay(public):
    # Option demandée (pas l'effective) : le plan recalculé doit être identique.
    return (public.get('gh') or {}).get('requested')


def _run(program, home, workspace, *args):
    result = _cli(program, home, workspace, *args)
    if result.returncode != 0:
        raise ValueError('claude mcp %s a échoué (code %s).' % (args[0], result.returncode))


def apply(root, public):
    if not isinstance(public, dict) or public.get('format') != 1:
        raise ValueError('Plan incompatible.')
    unsigned = {k: v for k, v in public.items() if k != 'fingerprint'}
    if digest(encoded(unsigned).encode()) != public.get('fingerprint'):
        raise ValueError('Plan modifié ; refaire la prévisualisation.')
    home, managed = paths(public['home'])
    with locked(managed, home):
        args = (root, home, public['workspace'], public['project_root'] if public['action'] == 'install' else None,
                public['program'], public['action'], public['adopt_existing'], _gh_replay(public))
        current = plan(*args)
        if not plans_match(current, public):
            raise ValueError('Entrée, manifeste ou bundle modifié ; refaire le plan.')
        if not current['changed']:
            return {'status': 'completed', 'changed': False, 'client_loaded': 'unknown'}
        _, _, workspace, program, observed, operations, manifest, staged, gh = desired(*args)
        token = (gh or {}).get('token')
        gh_dir = None
        if token and token['action'] in ('issue', 'revoke'):
            gh_dir = _gh_dir(home, 'read')
            if token['path'] != str(gh_integration.token_path(gh_dir, GH_ACTOR)):
                raise ValueError('Chemin de jeton gh inattendu.')
        old = metadata(managed)
        previous_bytes = (managed / 'managed.json').read_bytes() if (managed / 'managed.json').exists() else None
        backup = None
        if observed['present']:
            # Private copy of what 'claude mcp get' printed, for manual recovery only.
            backup = managed / 'backups' / str(uuid.uuid4())
            safe_path(backup, home)
            backup.mkdir(parents=True, mode=0o700)
            (backup / 'mcp-get.txt').write_text(observed['raw'])
            (backup / 'mcp-get.txt').chmod(0o600)
        if public['action'] == 'install':
            helpers, runtime, release = staged
            stage_release(helpers, runtime, release)
            release_check(release)
            _write_manifest(managed, dict(manifest, status='applying'))
        previous_managed = (old or {}).get('entry') if observed['present'] and not public['adopt_existing'] else None
        done = []
        if gh_dir is not None:
            # write→read/off : révocation AVANT tout retrait ou réécriture de l'entrée gh.
            gh_integration.before_publication(token, gh_dir, GH_ACTOR)
        try:
            for operation in operations:
                if operation == 'remove':
                    _run(program, home, workspace, 'remove', CONNECTOR_NAME, '-s', SCOPE)
                else:
                    _run(program, home, workspace, 'add-json', CONNECTOR_NAME,
                         json.dumps(manifest['entry'], separators=(',', ':')), '-s', SCOPE)
                done.append(operation)
            after = observe(program, home, workspace)
            if public['action'] == 'install':
                if not after['present'] or not after['local'] or after['normalized'] != rendered(manifest['entry']):
                    raise ValueError('Entrée publiée différente de la valeur souhaitée.')
            elif after['present'] and after['local']:
                raise ValueError('Entrée toujours présente après retrait.')
            if gh:
                _publish_gh(program, home, workspace, gh, token, gh_dir, manifest)
            _write_manifest(managed, manifest)
        except BaseException:
            if public['action'] == 'install' and done == ['remove'] and previous_managed is not None:
                # Only a value Reprise itself wrote is ever re-added.
                restored = _cli(program, home, workspace, 'add-json', CONNECTOR_NAME,
                                json.dumps(previous_managed, separators=(',', ':')), '-s', SCOPE)
                if restored.returncode == 0:
                    if previous_bytes is None:
                        (managed / 'managed.json').unlink(missing_ok=True)
                    else:
                        atomic(managed / 'managed.json', previous_bytes.decode('utf-8'))
            raise
    install = public['action'] == 'install'
    health = after.get('health') if install else None
    result = {'status': 'completed', 'changed': True, 'operations': operations, 'client_loaded': 'unknown',
              'health': health, 'ok': health == 'connected' if install else True,
              'message': ('Entrée Claude Code reprise-harness inscrite via claude mcp ; '
                          + ('claude mcp get confirme Connected.' if health == 'connected' else
                             'claude mcp get ne confirme PAS Connected : lancer claude-code-integration-verify.'))
                         if install else 'Entrée Claude Code reprise-harness retirée via claude mcp.'}
    if backup:
        result['backup'] = str(backup)
    return result


def _publish_gh(program, home, workspace, gh, token, gh_dir, manifest):
    """Entrée reprise-gh via claude mcp, puis jeton (émission ou suppression du fichier)."""
    for operation in gh['operations']:
        if operation == 'remove':
            _run(program, home, workspace, 'remove', GH, '-s', SCOPE)
        else:
            _run(program, home, workspace, 'add-json', GH,
                 json.dumps(gh['entry'], separators=(',', ':')), '-s', SCOPE)
    after = observe(program, home, workspace, GH)
    if gh['entry'] is not None:
        if not after['present'] or not after['local'] or after['normalized'] != rendered(gh['entry']):
            raise ValueError('Entrée reprise-gh publiée différente de la valeur souhaitée.')
    elif after['present'] and after['local']:
        raise ValueError('Entrée reprise-gh toujours présente après retrait.')
    if gh_dir is None:
        return
    if token['action'] == 'issue':
        # Après publication ; un échec laisse le manifeste en « applying », jamais de réémission implicite.
        manifest['gh_token_id'] = gh_integration.issue(gh_dir, GH_ACTOR)
    else:
        gh_integration.after_publication(token, gh_dir, GH_ACTOR)


def gh_status(old, home, program=None, workspace=None, probe=False):
    """État gh géré sans secret : access, token_id, managed (et sonde si demandée)."""
    if not old or 'gh' not in old:
        return None
    gh = gh_integration.selected(old)
    result = {'gh_access': gh['access'], 'token_id': old.get('gh_token_id'), 'actor': GH_ACTOR}
    if program is not None and workspace is not None:
        observed = observe(program, home, workspace, GH)
        expected = old.get('gh_entry')
        result['managed'] = (observed['present'] and expected is not None and observed.get('local')
                             and observed['normalized'] == rendered(expected)) or (not observed['present'] and expected is None)
        result['present'] = observed['present']
    if probe and old.get('gh_entry') is not None:
        gh_dir = _gh_dir(home, gh['access'])
        entry = {k: old['gh_entry'][k] for k in ('command', 'args')}
        result['probe'] = gh_integration.probe(entry, gh, gh_dir, GH_ACTOR)
    elif gh['access'] == 'off':
        gh_dir = _gh_dir(home, 'off')
        result['residual_token_file'] = gh_dir is not None and gh_integration.token_path(gh_dir, GH_ACTOR).exists()
    return result


# --- verification -----------------------------------------------------------

def probe_tools(release, project_root, home):
    """Direct initialize/tools/list of the release with a temporary state."""
    command = [str(release / 'Contents/Resources/runtime/bin/python3'), '-E', '-s', '-B',
               str(release / 'Contents/Resources/helpers/expert_mcp.py'), '--project-root', str(project_root)]
    requests = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},
                {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {}}]
    with tempfile.TemporaryDirectory(prefix='reprise-claude-code-check-') as temporary:
        env = _env(home)
        response = subprocess.run(command + ['--state', str(Path(temporary) / 'state'),
                                             '--chatgpt-state', str(Path(temporary) / 'chatgpt-state')],
                                  input='\n'.join(json.dumps(r) for r in requests) + '\n',
                                  capture_output=True, text=True, timeout=20, env=env, check=True)
    messages = [json.loads(line) for line in response.stdout.splitlines() if line.strip()]
    tools = next(m['result']['tools'] for m in messages if m.get('id') == 2)
    return sorted(tool['name'] for tool in tools)


def freshness(project_root):
    """Advisory only (#288 point 4): never fetches, never corrects."""
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    def git(*args):
        return subprocess.run(['git', '--no-optional-locks', '-C', str(project_root), *args],
                              capture_output=True, text=True, timeout=15, env=env)
    warnings = []
    head = git('rev-parse', 'HEAD')
    if head.returncode != 0:
        return {'checked': False, 'warnings': ['project_root n’est pas un dépôt Git lisible.']}
    status = git('status', '--porcelain', '--untracked-files=normal')
    clean = status.returncode == 0 and not status.stdout.strip()
    if not clean:
        warnings.append('Arbre de project_root non propre : un expert délégué lirait un état non publié.')
    remote = git('for-each-ref', '--contains', head.stdout.strip(), '--format=%(refname)', 'refs/remotes/origin')
    on_origin = remote.returncode == 0 and bool(remote.stdout.strip())
    if not on_origin:
        warnings.append('HEAD de project_root inconnu des refs origin locales (relatif au dernier fetch).')
    return {'checked': True, 'head': head.stdout.strip(), 'clean': clean, 'on_origin': on_origin,
            'relative_to_last_fetch': True, 'warnings': warnings}


def verify(root, home=None, workspace=None, program=None):
    """Read-only diagnosis; returns findings and, when repairable, the repair plan."""
    home, managed = paths(home or Path.home())
    old = metadata(managed)
    if workspace is None:
        if not old:
            raise ValueError('Projet Claude Code requis (--workspace) sans manifeste géré.')
        workspace = old['workspace']
    workspace = _workspace(workspace)
    managed_here = bool(old and old.get('workspace') == str(workspace) and old.get('status') == 'installed')
    program = resolve_program(program or (old or {}).get('program'), home)
    observed = observe(program, home, workspace)
    findings = []
    if not observed['present']:
        findings.append('absent')
    else:
        if not observed['local']:
            findings.append('other_scope')
        if not observed['command_exists']:
            findings.append('command_missing')  # ENOENT au spawn : build/release purgé.
        if observed['health'] != 'connected':
            findings.append('not_connected')
        if managed_here and observed['normalized'] != rendered(old['entry']):
            findings.append('modified')
        if not managed_here:
            findings.append('unmanaged')
    result = {'status': 'verified', 'workspace': str(workspace), 'managed': managed_here,
              'present': observed['present'], 'health': observed.get('health'), 'findings': findings,
              'client_loaded': 'unknown', 'inference_executed': False}
    if managed_here:
        release = Path(old['release'])
        try:
            release_check(release)
        except (OSError, ValueError, KeyError):
            findings.append('release_invalid')
        else:
            if 'modified' not in findings and 'command_missing' not in findings:
                try:
                    tools = probe_tools(release, old['project_root'], home)
                    missing = sorted(set(REQUIRED_TOOLS) - set(tools))
                    result['tools'] = tools
                    if missing:
                        findings.append('tools_missing')
                        result['missing_tools'] = missing
                except (OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError):
                    findings.append('tools_unverified')
        result['release_identity'] = old['release_identity']
        result['project_root'] = old['project_root']
        result['freshness'] = freshness(old['project_root'])
        if 'gh' in old:
            try:
                status = gh_status(old, home, program, workspace, probe=True)
            except (OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError):
                status = {'gh_access': gh_integration.selected(old)['access'], 'token_id': old.get('gh_token_id'),
                          'actor': GH_ACTOR, 'unverified': True}
                findings.append('gh_unverified')
            else:
                if not status['managed']:
                    findings.append('gh_modified')
                probe = status.get('probe') or {}
                if probe.get('update_required'):
                    findings.append('gh_update_required')
                if probe.get('residual_token_file') or status.get('residual_token_file'):
                    findings.append('gh_residual_token')
                if old['gh']['access'] == 'write' and probe.get('token_id') != old.get('gh_token_id'):
                    findings.append('gh_token_mismatch')
            result['gh'] = status
    result['ok'] = managed_here and not findings
    if not result['ok']:
        adopt = observed['present'] and not managed_here or 'modified' in findings
        result['next_step'] = ('claude-code-integration-plan --workspace %s%s puis claude-code-integration-apply'
                               % (workspace, ' --adopt-existing' if adopt else ''))
        result['repair_plan'] = None
        if adopt:
            # Never hand out a ready-to-apply overwrite: consent stays an explicit operator flag.
            result['requires_consent'] = 'adopt_existing'
            return result
        try:
            result['repair_plan'] = plan(root, home, workspace, (old or {}).get('project_root') if managed_here else None,
                                         program, 'install', False)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            result['repair_plan'] = None
            result['repair_refused'] = str(error) if isinstance(error, ValueError) else REFUSED
    return result


def inspect(root, home=None, workspace=None, program=None):
    home, managed = paths(home or Path.home())
    old = metadata(managed)
    result = {'status': 'inspected', 'home': str(home), 'managed_manifest': old is not None,
              'manifest_status': (old or {}).get('status'), 'workspace': (old or {}).get('workspace'),
              'release_identity': (old or {}).get('release_identity'), 'updated_at': (old or {}).get('updated_at'),
              'client_loaded': 'unknown'}
    target = workspace or (old or {}).get('workspace')
    if target is not None:
        workspace = _workspace(target)
        observed = observe(resolve_program(program or (old or {}).get('program'), home), home, workspace)
        result.update(workspace=str(workspace), present=observed['present'], local=observed.get('local'),
                      health=observed.get('health'),
                      managed=bool(old and observed['present'] and old.get('workspace') == str(workspace)
                                   and observed['normalized'] == rendered(old['entry'])))
    if old and 'gh' in old:
        program = resolve_program(program or old.get('program'), home)
        result['gh'] = gh_status(old, home, program, _workspace(workspace or old['workspace']))
    return result


def main(root, argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('claude-code-integration-inspect', 'claude-code-integration-plan', 'claude-code-integration-verify'):
        command = sub.add_parser(name)
        command.add_argument('--home', default=str(Path.home()))
        command.add_argument('--workspace', required=name.endswith('-plan'),
                             help='Projet Claude Code (cwd des commandes claude mcp, clé du scope local)')
        command.add_argument('--claude-program', help='Chemin absolu du binaire claude ; défaut : PATH')
        if name.endswith('-plan'):
            command.add_argument('--project-root', help='Clone lu par l’expert ; défaut : --workspace')
            command.add_argument('--action', choices=('install', 'remove'), default='install')
            command.add_argument('--adopt-existing', action='store_true',
                                 help='Consentement explicite : remplacer une entrée locale non gérée')
            command.add_argument('--gh-access', choices=gh_integration.ACCESS, default=None,
                                 help='Entrée reprise-gh : off (défaut), read, write (jeton émis à l’apply) ; omis = choix conservé')
    sub.add_parser('claude-code-integration-apply')
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if args.command.endswith('-inspect'):
            result = inspect(root, args.home, args.workspace, args.claude_program)
        elif args.command.endswith('-plan'):
            result = {'status': 'planned', 'plan': plan(root, args.home, args.workspace, args.project_root,
                                                        args.claude_program, args.action, args.adopt_existing,
                                                        args.gh_access)}
        elif args.command.endswith('-apply'):
            result = apply(root, json.loads(sys.stdin.read(1024 * 1024))['plan'])
        else:
            result = verify(root, args.home, args.workspace, args.claude_program)
    except ValueError as error:
        # Messages are Reprise's own; CLI output and entry values are never echoed.
        print(json.dumps({'status': 'refused', 'message': str(error)}, ensure_ascii=False))
        return 1
    except (OSError, KeyError, TypeError, subprocess.SubprocessError, StopIteration):
        print(json.dumps({'status': 'refused', 'message': REFUSED}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get('ok', True) else 1
