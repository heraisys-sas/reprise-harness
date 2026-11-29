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
from harness_integration import (atomic, bundle_info, digest, encoded, file_hash,
                                 release_check, stage_release)

CONNECTOR_NAME = 'reprise-harness'
SCOPE = 'local'
# Label printed by 'claude mcp get' for the local scope (Claude Code 2.1.x).
LOCAL_SCOPE_LABEL = 'Local config (private to you in this project)'
# 'claude mcp get' for an absent name (Claude Code 2.1.332, W7s): 'No MCP server named "<name>". ...'.
NOT_FOUND = 'No MCP server named "%s"' % CONNECTOR_NAME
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
            raise ValueError('Binaire claude introuvable dans PATH ; passer --claude-program.')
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
           if not k.startswith(('PYTHON', 'DYLD_')) and k not in ('AGENT_RESUME_STATE', 'CLAUDECODE')}
    env['HOME'] = str(home)
    return env


def _cli(program, home, workspace, *args):
    # argv list, never a shell; cwd selects the Claude Code project of the local scope.
    return subprocess.run([program, 'mcp', *args], cwd=str(workspace), env=_env(home),
                          capture_output=True, text=True, timeout=CLI_TIMEOUT)


def observe(program, home, workspace):
    """Parse 'claude mcp get <name>' (no -s option exists on get)."""
    result = _cli(program, home, workspace, 'get', CONNECTOR_NAME)
    text = (result.stdout or '') + (result.stderr or '')
    if NOT_FOUND in text and '  Scope:' not in (result.stdout or ''):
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


def desired_entry(release, home, project_root):
    helpers = release / 'Contents/Resources/helpers'
    # No --state/--chatgpt-state: the release is a bundle, app_paths resolves
    # Application Support. No --chatgpt-dispatch (default since #282). No
    # --tools: every tool, wait_result included, stays exposed.
    args = ['-E', '-s', '-B', str(helpers / 'expert_mcp.py'), '--project-root', str(project_root),
            '--socket', str(home / '.codex/app-server-control/app-server-control.sock'),
            '--desktop-socket', str(home / '.claude-desktop/quick-entry.sock')]
    metaai = home / 'Library/Application Support/Reprise/connections/metaai.json'
    # An explicit but missing --metaai-config stops expert_mcp at startup.
    if metaai.is_file():
        args += ['--metaai-config', str(metaai)]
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


def desired(root, home, workspace, project_root=None, program=None, action='install', adopt_existing=False):
    if action not in ('install', 'remove') or type(adopt_existing) is not bool:
        raise ValueError('Action ou option invalide.')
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
        return home, managed, workspace, program, observed, operations, manifest, None
    if program is None and old and old.get('workspace') == str(workspace):
        program = old.get('program')
    program = resolve_program(program, home)
    project_root = _workspace(project_root if project_root is not None else
                              (old or {}).get('project_root') if old and old.get('workspace') == str(workspace) else workspace)
    helpers, runtime, identity, release = _release(root, home)
    entry = desired_entry(release, home, project_root)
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
    return home, managed, workspace, program, observed, operations, manifest, (helpers, runtime, release)


def plan(root, home, workspace, project_root=None, program=None, action='install', adopt_existing=False):
    """Side-effect free: only 'claude mcp get' (health check) and local reads."""
    home, managed, workspace, program, observed, operations, manifest, staged = desired(
        root, home, workspace, project_root, program, action, adopt_existing)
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
    public['fingerprint'] = digest(encoded(public).encode())
    return public


def completed(root, public):
    """Resume support: the plan's target is already in place (no further change)."""
    current = plan(root, public['home'], public['workspace'],
                   public['project_root'] if public['action'] == 'install' else None,
                   public['program'], public['action'], False)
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
                public['program'], public['action'], public['adopt_existing'])
        if plan(*args) != public:
            raise ValueError('Entrée, manifeste ou bundle modifié ; refaire le plan.')
        if not public['changed']:
            return {'status': 'completed', 'changed': False, 'client_loaded': 'unknown'}
        _, _, workspace, program, observed, operations, manifest, staged = desired(*args)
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
    sub.add_parser('claude-code-integration-apply')
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if args.command.endswith('-inspect'):
            result = inspect(root, args.home, args.workspace, args.claude_program)
        elif args.command.endswith('-plan'):
            result = {'status': 'planned', 'plan': plan(root, args.home, args.workspace, args.project_root,
                                                        args.claude_program, args.action, args.adopt_existing)}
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
