"""Mission DSH dans une micro-VM Apple `container` (#313), lancée par `reprise dsh-vm run`.

Route séparée et désactivée par défaut : rien ici n'est appelé par reprise_delegate, et la
route `dsh` habituelle (dsh_expert) ne change pas. Elle s'active par `{"enabled": true}` dans
la configuration de la route, gardée hors de tout projet (voir CONFIG_ROOT) ; les autres champs
ont un défaut (voir DEFAULTS).

La VM reçoit une copie neuve du dépôt, un dossier DSH neuf et la socket du relais
(dsh_relay). Elle n'a ni réseau, ni clé, ni autre fichier du Mac.

Clé : dsh_expert ne lit aucune clé, et cela reste vrai. Ici, le relais la lit en mémoire,
dans le Trousseau (`{"keychain": NOM}`), dans le magasin de DSH (`{"dsh_credential": NOM}`) ou dans
un fichier 0600 (`{"file": CHEMIN}`). Seul le Trousseau protège la clé au repos d'un DSH lancé hors
VM : le programme natif RelayKey est seul autorisé à la lire, et demande Touch ID à chaque mission.
Elle est ensuite en mémoire dans ce processus jusqu'à la fin de la mission.

Retour : un patch, jamais appliqué. La VM peut écrire dans le `.git` de sa copie, donc y
placer une configuration qui lance des programmes. Le patch est donc calculé avec un dépôt
de référence gardé hors de la VM, une fois la VM disparue.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse
import uuid

import backend_registry
import claude_worker
import container_service
import dsh_expert
import dsh_relay
import filesystem_guards
import runtime_paths
from app_paths import native_binary
from delegation_limits import QUESTION_MAX_CHARS

CONFIG_NAME = 'dsh-vm.json'
# Début du SHA-256 de Containerfile suivi de entry.js (deploy/dsh-vm).
IMAGE = 'reprise-dsh-vm:2bfc1a3975bf'
BUILD = 'container build -t %s -f deploy/dsh-vm/Containerfile deploy/dsh-vm' % IMAGE
# Missions et journaux : `<route>/state` sous ce dossier (choix opérateur 26/12, #313).
WORKSPACE_ROOT = Path.home() / 'Projets' / 'reprise-harness' / 'workspaces' / 'dsh-vm'
# Configuration `<route>.json` : elle fixe l'adresse qui reçoit la clé, donc jamais dans un projet,
# où un agent peut écrire. Même dossier privé que gh-policy.json.
CONFIG_ROOT = Path.home() / 'Library/Application Support/Reprise/dsh-vm'
DEFAULT_ROUTE = 'cyber'
ROUTE_PATTERN = re.compile(r'^[a-z0-9][a-z0-9_-]{0,63}$')


def resolve_paths(route=None, root=None, config_root=None):
    """(état, configuration). REPRISE_STATE prioritaire pour les deux ; route None = défaut."""
    name = DEFAULT_ROUTE if route is None else route
    if not isinstance(name, str) or not ROUTE_PATTERN.fullmatch(name):
        raise SystemExit(f'--route invalide : {name!r} ; attendu : 1-64 caractères parmi lettres minuscules, chiffres, tiret, souligné, sans commencer par un tiret')
    override = os.environ.get('REPRISE_STATE')
    if override:
        if route is not None:
            print('REPRISE_STATE posée : --route %s ignorée.' % route, file=sys.stderr)
        return Path(override), Path(override) / CONFIG_NAME
    base = (root or WORKSPACE_ROOT).resolve()
    lexical = base / name / 'state'
    if lexical.resolve() != lexical:
        raise SystemExit(f'--route {name!r} sort du workspace dsh-vm (lien symbolique ?)')
    return lexical, (config_root or CONFIG_ROOT) / (name + '.json')


DEFAULTS = {'enabled': False, 'provider': 'asi-cloud', 'model': 'asi1',
            'base_url': 'https://inference.asicloud.cudos.org/v1', 'key': {'dsh_credential': 'ASI_API_KEY'},
            'context_window': 108000, 'max_tokens': 16384, 'repos': []}
LIMITS = ('--cpus', '2', '--memory', '3G')
MAX_TIMEOUT = 3600
MAX_KEY = 4096
MAX_FILES = 500  # noms cités dans le reçu ; le patch les contient tous
REPO = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')
KEY_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,127}')
KEY_FORMS = 'key : {"keychain": NOM}, {"dsh_credential": NOM} ou {"file": CHEMIN} requis.'
KEY_TIMEOUT = 120
KEY_MESSAGES = {
    'missing': 'Clé absente du Trousseau. Au Terminal : reprise dsh-vm key-store NOM',
    'not_authorized': 'Clé du Trousseau illisible par cette version de Reprise. La redéposer au Terminal : reprise dsh-vm key-store NOM',
    'cancelled': 'Confirmation annulée ; rien n’a été lancé ni modifié.',
    'refused': 'Confirmation refusée par macOS ; rien n’a été lancé ni modifié.',
    'unavailable': 'Ni Touch ID ni mot de passe macOS disponibles pour confirmer.',
    'no_terminal': 'Saisie de la clé : à lancer dans le Terminal.',
    'invalid_key': 'Clé refusée : une seule ligne, sans espace ni accent.',
    'keychain_unavailable': 'Trousseau indisponible ou verrouillé.',
    'helper_absent': 'Programme RelayKey absent : reconstruire et installer Reprise.',
}


class Refused(ValueError):
    """Mission impossible en l'état ; le message dit quoi faire."""


def child_env():
    return {key: os.environ[key] for key in ('HOME', 'PATH', 'TMPDIR', 'LANG') if key in os.environ}


# --- Configuration et clé --------------------------------------------------------

def load_config(path):
    path = Path(path)
    try:
        given = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        given = {}
    except (OSError, ValueError):
        raise Refused('%s illisible.' % path) from None
    return check_config(given, path)


def check_config(given, path):
    """Configuration du modèle servi par le relais, complétée ; `path` est cité dans les refus."""
    if not isinstance(given, dict) or set(given) - set(DEFAULTS):
        raise Refused('%s : champs admis %s.' % (path, ', '.join(DEFAULTS)))
    config = DEFAULTS | given
    try:
        url = urllib.parse.urlsplit(config['base_url'])
        valid_url = (url.scheme == 'https' and url.hostname and url.username is None
                     and not url.query and not url.fragment)
    except (ValueError, TypeError, AttributeError):
        valid_url = False
    if not valid_url:
        raise Refused('base_url : adresse https sans identifiant requise.')
    dsh_expert.validate_route({'provider': config['provider'], 'model': config['model']})
    if not all(type(config[k]) is int and config[k] > 0 for k in ('context_window', 'max_tokens')):
        raise Refused('context_window et max_tokens : entiers positifs requis.')
    if not isinstance(config['repos'], list) or not all(isinstance(r, str) and REPO.fullmatch(r) for r in config['repos']):
        raise Refused('repos : liste de « propriétaire/dépôt » requise.')
    return config


def keychain(operation, name, *extra):
    """(code, clé) du programme RelayKey. La clé ne sort que pour `read`, après confirmation."""
    if not isinstance(name, str) or not KEY_NAME.fullmatch(name):
        raise Refused('Nom de clé : lettres, chiffres et « _ ».')
    binary = native_binary(Path(__file__).resolve().parent, 'RelayKey')
    if not binary.is_file():
        raise Refused(KEY_MESSAGES['helper_absent'])
    try:
        done = subprocess.run([str(binary), operation, name, *extra], env=child_env(), capture_output=True,
                              stdin=None if operation == 'store' else subprocess.DEVNULL,
                              timeout=None if operation == 'store' else KEY_TIMEOUT)
        if operation == 'read' and done.returncode == 0:
            return 'ready', done.stdout.decode('ascii')
        answer = json.loads(done.stderr)
    except subprocess.TimeoutExpired:
        raise Refused('Pas de confirmation en %d s ; rien n’a été lancé ni modifié.' % KEY_TIMEOUT) from None
    except (OSError, ValueError):
        raise Refused(KEY_MESSAGES['keychain_unavailable']) from None
    code = answer.get('code') if isinstance(answer, dict) else None
    if done.returncode or code in ('missing', 'not_authorized'):
        raise Refused(KEY_MESSAGES.get(code, KEY_MESSAGES['keychain_unavailable']).replace('NOM', name))
    return code, None


def check_key(source):
    """Refused si la clé manque ; n'ouvre jamais de demande de confirmation."""
    if isinstance(source, dict) and list(source) == ['keychain']:
        keychain('status', source['keychain'])
    else:
        read_key(source)


def read_key(source, home=None, project=''):
    """Clé en mémoire ; jamais affichée, copiée ni citée dans un message d'erreur."""
    if not isinstance(source, dict) or len(source) != 1:
        raise Refused(KEY_FORMS)
    kind, value = next(iter(source.items()))
    if kind == 'keychain':
        return keychain('read', value, project)[1]
    home = Path(home or dsh_expert.dsh_home())
    if kind == 'dsh_credential' and isinstance(value, str) and KEY_NAME.fullmatch(value):
        path, pattern = home / '.credentials.yaml', r'(?m)^\s+%s:[ \t]*["\']?([^"\'\s]+)["\']?[ \t]*$' % re.escape(value)
    elif kind == 'file' and isinstance(value, str) and os.path.isabs(value):
        path, pattern = Path(value), r'\A(\S+)\s*\Z'
        if Path(os.path.realpath(path)).is_relative_to(os.path.realpath(home)):
            raise Refused('Fichier de clé dans le dossier DSH : la route habituelle pourrait la lire.')
    else:
        raise Refused(KEY_FORMS)
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), encoding='utf-8') as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise Refused('%s : fichier à vous, en 0600, requis.' % path)
            found = re.search(pattern, file.read(1024 * 1024))
    except (OSError, UnicodeError):
        raise Refused('%s illisible.' % path) from None
    if not found or len(found[1]) > MAX_KEY or not found[1].isascii():
        raise Refused('Clé absente de %s.' % path)
    return found[1]


# --- Copie du dépôt et patch -------------------------------------------------------

def git(*args, env=None, **options):
    """Git sans configuration personnelle ni système."""
    clean = child_env() | {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_TERMINAL_PROMPT': '0'}
    done = subprocess.run(['git', *map(str, args)], env=clean | (env or {}),
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=300, **options)
    if done.returncode:
        raise Refused('git %s : %s' % (args[0], done.stderr.decode('utf-8', 'replace').strip()[-500:]))
    return done.stdout


def prepare_copy(project, mission, repos):
    """Référence hors VM (base.git) et copie de travail (work) sans objet partagé ; commit de départ."""
    top = git('-C', project, 'rev-parse', '--show-toplevel').decode().rstrip('\n')
    base, work = mission / 'base.git', mission / 'work'
    quiet = ('-c', 'core.logAllRefUpdates=false')
    # --no-local : un clone local copierait tous les objets, dont les autres branches, les stash
    # et les commits effacés. Seul le contenu du dernier commit passe.
    git(*quiet, 'clone', '-q', '--bare', '--no-local', '--depth', '1', '--single-branch', '--no-tags', '--template=', top, base)
    git(*quiet, 'clone', '-q', '--no-hardlinks', '--template=', base, work)
    try:
        origin = git('-C', top, 'remote', 'get-url', 'origin').decode().strip()
    except Refused:
        origin = ''
    # L'adresse d'origine peut porter un identifiant : seule une adresse reconstruite entre dans la VM.
    named = re.search(r'github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$', origin)
    if named and named[1] in repos:
        git('-C', work, 'remote', 'set-url', 'origin', 'https://github.com/%s.git' % named[1])
    else:
        git('-C', work, 'remote', 'remove', 'origin')
    commit = git('--git-dir', base, 'rev-parse', 'HEAD').decode().strip()
    if commit != git('-C', top, 'rev-parse', 'HEAD').decode().strip():
        raise Refused('La copie ne part pas du dernier commit du projet ; relancer.')
    return commit


def nested_repositories(work):
    """Dossiers de la copie, hors racine, qui portent leur propre .git : jamais ouverts par le Git du Mac."""
    found = []
    for folder, folders, files in os.walk(work):
        if folder != str(work) and any(name.lower() == '.git' for name in folders + files):
            found.append(os.path.relpath(folder, work))
            folders[:] = []
        folders[:] = [name for name in folders if name.lower() != '.git']
    return sorted(found)


def extract_patch(mission, commit):
    """Écrit changes.patch depuis la référence de confiance ; {files, patch, ...}."""
    base, work, target = mission / 'base.git', mission / 'work', mission / 'changes.patch'
    nested = nested_repositories(work)
    trusted = ('--git-dir', base, '--work-tree', work, '-c', 'core.bare=false', '-c', 'core.fsmonitor=false',
               '-c', 'core.hooksPath=' + os.devnull, '-c', 'core.quotePath=false')
    with tempfile.TemporaryDirectory(dir=mission) as folder:
        env = {'GIT_INDEX_FILE': os.path.join(folder, 'index'), 'GIT_ATTR_NOSYSTEM': '1'}
        git(*trusted, 'read-tree', commit, env=env)
        git(*trusted, 'add', '-A', '--', '.', *[':(exclude,top,literal)' + path for path in nested], env=env, cwd=work)
        diff = (*trusted, 'diff', '--cached', '--no-ext-diff', '--no-textconv', '--ignore-submodules=all')
        names = git(*diff, '--name-only', '-z', commit, env=env, cwd=work)
        patch = git(*diff, '--binary', commit, env=env, cwd=work)
    files = [name.decode('utf-8', 'replace') for name in names.split(b'\0') if name]
    result = {'files': files[:MAX_FILES], 'patch': None}
    if len(files) > MAX_FILES:
        result['files_total'] = len(files)
    if files:
        filesystem_guards.atomic_write_0600(target, patch)
        result['patch'] = str(target)
    if nested:
        result['ignored_nested_repositories'] = nested
    return result


# --- VM ----------------------------------------------------------------------------

def write_home(home, config):
    """Dossier DSH neuf : un profil sans web ni gestion de plugins, et le relais pour seul fournisseur."""
    profile = home / 'profiles' / 'mission'
    profile.mkdir(parents=True)
    quoted = json.dumps
    lines = ['- id: agent-default-model', '  config:', '    provider: ' + quoted(config['provider']),
             '    model: ' + quoted(config['model'])]
    for row in ('tool-web', 'web-fetch-http', *dsh_expert.DEEPSEEK_SEARCH_ROWS, 'plugin-manager',
                dsh_expert.TITLE_ROW):
        lines += ['- id: ' + row, '  disabled: true']
    lines += ['- id: llm-pi-ai', '  config:', '    providers:', '      %s:' % quoted(config['provider']),
              '        api: openai-completions', '        baseURL: http://127.0.0.1:8900/v1',
              '        apiKeyEnv: REPRISE_VM_KEY',
              '        models: [{id: %s, contextWindow: %d, maxTokens: %d}]'
              % (quoted(config['model']), config['context_window'], config['max_tokens']),
              '        compat: {supportsUsageInStreaming: true, supportsStore: false, supportsDeveloperRole: false}']
    (profile / 'cordis.patch.yml').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    (profile / 'cordis.yml').write_text('[]\n', encoding='utf-8')
    (profile / 'package.json').write_text(json.dumps({
        'name': 'dsh-profile-mission', 'private': True, 'dependencies': {},
        'dsh': {'profile': {'bundles': ['@deepseek-ai/dsh-base', dsh_expert.HEADLESS_BUNDLE]}}}), encoding='utf-8')
    (home / 'gitconfig').write_text(
        '[url "http://127.0.0.1:8900/git/"]\n\tinsteadOf = https://github.com/\n'
        '[safe]\n\tdirectory = *\n[user]\n\tname = DSH\n\temail = dsh@localhost\n', encoding='utf-8')


def vm_command(program, name, mission, socket_path):
    return [program, 'run', '--rm', '-i', '--init', '--name', name, '--label', 'local.reprise=dsh-vm',
            '--network', 'none', '--progress', 'none', '--read-only', '--tmpfs', '/tmp', *LIMITS,
            '--mount', 'type=bind,source=%s,target=/work' % (mission / 'work'),
            '--mount', 'type=bind,source=%s,target=/dshhome' % (mission / 'home'),
            '--volume', '%s:/run/relay.sock' % socket_path, '-w', '/work',
            '--env', 'HOME=/tmp', '--env', 'DSH_HOME=/dshhome', '--env', 'GIT_CONFIG_GLOBAL=/dshhome/gitconfig',
            '--env', 'DSH_TELEMETRY_MODE=DISABLED', '--env', 'REPRISE_VM_KEY=relais', IMAGE,
            'dsh', '--profile', 'mission', '--json', '--permission-mode', 'workspace-write',
            '--approval-policy', 'never', '-']


def remove_vm(program, name, attempts=10, pause=1):
    """Arrête puis supprime cette seule VM ; vrai si deux lectures de suite ne la trouvent plus."""
    absent = 0
    for _ in range(attempts):
        try:
            listed = subprocess.run([program, 'list', '--all', '--quiet'], env=child_env(), capture_output=True,
                                    text=True, timeout=30)
            if listed.returncode:
                absent = 0
            elif name in listed.stdout.split():
                absent = 0
                subprocess.run([program, 'delete', '--force', name], env=child_env(), capture_output=True, timeout=30)
            else:
                absent += 1
                if absent == 2:
                    return True
        except (OSError, subprocess.SubprocessError):
            absent = 0
        time.sleep(pause)
    return False


def image_ready(program):
    try:
        return subprocess.run([program, 'image', 'inspect', IMAGE], env=child_env(), capture_output=True,
                              timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def status(state, config_path, cause=''):
    """Lecture seule : ce qui manque pour lancer une mission ; cause : échec de démarrage du service, s'il est connu."""
    config = load_config(config_path)
    program = claude_worker.container_program(child_env())
    missing = []
    if config['enabled'] is not True:
        missing.append('Route désactivée. Pour l’activer : écrire {"enabled": true} dans %s.' % config_path)
        old = Path(state) / CONFIG_NAME
        if old != Path(config_path) and old.is_file() and not Path(config_path).exists():
            missing.append('%s n’est plus lu. Après relecture, le copier vers %s.' % (old, config_path))
    if not program:
        missing.append('Service container arrêté ou absent' + ('. ' + cause if cause else ' : container system start.'))
    elif not image_ready(program):
        missing.append('Image absente. Depuis la racine du dépôt : ' + BUILD)
    try:
        check_key(config['key'])
    except Refused as error:
        missing.append(str(error))
    return {'status': 'disabled' if config['enabled'] is not True else 'incomplete' if missing else 'ready',
            'route': {'provider': config['provider'], 'model': config['model']},
            'billing': backend_registry.route_billing('dsh', config['provider'], config['model']),
            'repos': config['repos'], 'image': IMAGE, 'missing': missing}


def run(state, config_path, project, question, timeout=dsh_expert.DEFAULT_TIMEOUT):
    """Une mission ; reçu avec réponse, patch à relire, journal du relais et preuve d'arrêt de la VM."""
    if not isinstance(question, str) or not question.strip() or len(question) > QUESTION_MAX_CHARS:
        raise Refused('Mission requise sur stdin, %d caractères au plus.' % QUESTION_MAX_CHARS)
    if not 0 < timeout <= MAX_TIMEOUT:
        raise Refused('Délai : de 1 à %d secondes.' % MAX_TIMEOUT)
    cause = container_service.ready(child_env())[1] if load_config(config_path)['enabled'] is True else ''
    ready = status(state, config_path, cause)
    if ready['status'] != 'ready':
        return ready
    config, program = load_config(config_path), claude_worker.container_program(child_env())
    if not program:
        raise Refused('Service container arrêté.')
    project = Path(project).resolve(strict=True)
    key = read_key(config['key'], project=project.name)  # avant tout travail : un refus ne laisse rien
    ident = uuid.uuid4().hex[:12]
    missions = Path(state).resolve() / 'dsh-vm'
    missions.mkdir(parents=True, exist_ok=True, mode=0o700)
    mission, name = missions / ident, 'reprise-dsh-' + ident
    if ',' in str(mission) or ':' in str(mission):
        raise Refused('Dossier d’état avec « , » ou « : » : montage impossible.')
    mission.mkdir(mode=0o700)
    commit = prepare_copy(project, mission, config['repos'])
    write_home(mission / 'home', config)
    receipt = {'status': 'failed', 'mission': str(mission), 'base_commit': commit, 'route': ready['route'],
               'billing': ready['billing'], 'untrusted': ['response', 'partial_response', 'error', 'files', 'patch'],
               'note': 'Seul le dernier commit est copié, sans historique ni changement non validé. Relire le patch avant de l’appliquer.'}
    folder = Path(tempfile.mkdtemp(prefix='vm-', dir=runtime_paths.ensure_run_dir()))
    journal = mission / 'relay.jsonl'
    receipt['journal'] = str(journal)
    try:
        address = runtime_paths.check_socket_path(folder / 'r.sock')
        with dsh_relay.Relay(address, base_url=config['base_url'], model=config['model'], key=key,
                             repos=config['repos'], journal=journal) as relay:
            try:
                code, stdout, stderr = dsh_expert.run(vm_command(program, name, mission, address), mission,
                                                      child_env(), question, timeout)
                events, invalid = dsh_expert.parse_events(stdout)
                receipt |= dsh_expert.outcome(code, events, invalid, None, stderr)
            except dsh_expert.TurnTimeout as error:
                receipt |= dsh_expert.cut_short(error.stdout, None) | {
                    'status': 'timed_out', 'reason': 'Délai de %g s atteint ; VM arrêtée.' % timeout}
            except OverflowError:
                receipt['reason'] = 'Sortie de dsh trop grande ; VM arrêtée.'
            except KeyboardInterrupt:
                receipt |= {'status': 'interrupted', 'reason': 'Mission interrompue ; VM arrêtée.'}
            finally:
                receipt['vm_removed'] = remove_vm(program, name)
            receipt['relay'] = dict(relay.counts)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    receipt['resumable'] = False  # pas de suite de conversation dans cette version
    if not receipt['vm_removed']:
        return receipt | {'status': 'needs_review', 'reason': 'VM %s encore présente ou état inconnu : patch non calculé. '
                          'Vérifier avec container list --all.' % name}
    try:
        receipt |= extract_patch(mission, commit)
    except (Refused, OSError, subprocess.SubprocessError) as error:
        receipt |= {'status': 'needs_review', 'reason': 'Patch non calculé : %s' % error}
    return receipt


def main(root, argv=None):
    parser = argparse.ArgumentParser(prog='reprise dsh-vm', description='Mission DSH en micro-VM (#313), désactivée par défaut.')
    sub = parser.add_subparsers(dest='command', required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--route', default=None, help='Route micro-VM : sous-dossier de %s (défaut : %s)' % (WORKSPACE_ROOT, DEFAULT_ROUTE))
    sub.add_parser('status', parents=[common], help='Ce qui manque pour lancer une mission (lecture seule)')
    command = sub.add_parser('run', parents=[common], help='Lance la mission lue sur stdin et rend un patch à relire')
    command.add_argument('--project', default='.', help='Dépôt Git à copier ; défaut : dossier courant')
    command.add_argument('--timeout', type=int, default=dsh_expert.DEFAULT_TIMEOUT)
    for name, text in (('key-store', 'Dépose une clé dans le Trousseau (saisie invisible, au Terminal)'),
                       ('key-delete', 'Supprime une clé du Trousseau')):
        sub.add_parser(name, parents=[common], help=text).add_argument('name', metavar='NOM')
    args = parser.parse_args(argv)
    os.umask(0o077)
    state, config_path = resolve_paths(args.route)
    signal.signal(signal.SIGTERM, signal.default_int_handler)  # même nettoyage qu'un Ctrl-C
    try:
        if args.command == 'status':
            result = status(state, config_path)
        elif args.command == 'run':
            result = run(state, config_path, args.project, sys.stdin.read(), args.timeout)
        else:
            result = {'status': keychain(args.command.removeprefix('key-'), args.name)[0], 'key': {'keychain': args.name}}
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        result = {'status': 'refused', 'reason': str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['status'] in ('ready', 'finished', 'stored', 'deleted') or args.command == 'status' and result['status'] != 'refused' else 1
