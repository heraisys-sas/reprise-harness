"""Agent installé sur une autre machine, joint par SSH (#770) : backend `remote-ssh`.

Une fiche JSON par machine, dans CONFIG_ROOT, hors de tout projet : un agent peut écrire dans un
projet, et la fiche fixe la commande lancée et l'adresse jointe. La demande passe sur l'entrée
standard ; le modèle demandeur ne choisit que le nom de la fiche (`machine`).

    {"host": "192.0.2.10", "user": "agent"}                       DSH installé là-bas, avec sa clé
    {"host": …, "user": …, "command": "mon-agent -", "output": "text"}   tout autre agent
    {…, "relay": {}}                                              DSH sans clé sur la machine

`relay` : le relais de dsh-vm (dsh_relay) tourne sur le Mac pendant le tour, garde la clé du modèle
en mémoire et n'est joignable de la machine que par la connexion SSH (127.0.0.1:8900 là-bas).

SSH : ni configuration personnelle, ni agent SSH, ni nouvel essai ; clé d'hôte connue d'avance.
Un tour coupé ferme la connexion ; l'agent distant peut finir seul, sauf si sa commande est bornée.
"""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

import backend_registry
import claude_expert
import container_service
import dsh_expert
import dsh_relay
import dsh_vm
import filesystem_guards
import runtime_paths
from delegation_limits import QUESTION_MAX_CHARS
from dsh_vm import Refused, child_env

BACKEND = 'remote-ssh'
CONFIG_ROOT = Path.home() / 'Library/Application Support/Reprise/remote-agents'
SSH = '/usr/bin/ssh'
NAME = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')
HOST = re.compile(r'[A-Za-z0-9][A-Za-z0-9.:-]{0,252}')
USER = re.compile(r'[A-Za-z_][A-Za-z0-9_.-]{0,63}')
DSH_COMMAND = 'dsh --profile headless --json --permission-mode workspace-write --approval-policy never -'
DEFAULTS = {'port': 22, 'identity_file': '~/.ssh/id_ed25519', 'known_hosts': '~/.ssh/known_hosts',
            'command': DSH_COMMAND, 'output': 'dsh', 'billing': 'unknown', 'relay': None, 'container': None}
OUTPUTS = ('dsh', 'text')
DEFAULT_TIMEOUT = dsh_expert.DEFAULT_TIMEOUT
RELAY_PORT = 8900  # adresse attendue par le profil de dsh_vm.write_home
SSH_FAILED = 255
HELP = 'Créer une fiche {"host": …, "user": …} dans %s, ou lancer : reprise remote-agent container'


# --- Fiches ------------------------------------------------------------------------

def sheet_path(name):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError('machine : lettres minuscules, chiffres, « - » et « _ » (64 au plus).')
    return CONFIG_ROOT / (name + '.json')


def machines():
    """Noms des fiches présentes, sans les ouvrir."""
    return sorted(path.stem for path in CONFIG_ROOT.glob('*.json') if NAME.fullmatch(path.stem))


def choose(name=None):
    """Machine nommée, ou la seule configurée ; ValueError qui nomme les choix sinon."""
    known = machines()
    if name is None and len(known) == 1:
        return known[0]
    if name is None:
        raise ValueError('machine requise ; fiches présentes : %s.' % ', '.join(known) if known
                         else 'Aucune machine configurée. ' + HELP % CONFIG_ROOT)
    sheet_path(name)
    if name not in known:
        raise ValueError('Machine %s sans fiche ; fiches présentes : %s. ' % (name, ', '.join(known) or 'aucune')
                         + HELP % CONFIG_ROOT)
    return name


def load(name):
    """Fiche validée et complétée ; Refused nomme le champ à corriger."""
    path = sheet_path(name)
    try:
        if path.stat().st_mode & 0o022:
            raise Refused('%s : fichier modifiable par un autre compte ; chmod 600.' % path)
        given = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise error if isinstance(error, Refused) else Refused('%s illisible.' % path) from None
    if not isinstance(given, dict) or set(given) - set(DEFAULTS) - {'host', 'user'}:
        raise Refused('%s : champs admis host, user, %s.' % (path, ', '.join(DEFAULTS)))
    sheet = DEFAULTS | given
    checks = {
        'host': isinstance(sheet.get('host'), str) and HOST.fullmatch(sheet['host']),
        'user': isinstance(sheet.get('user'), str) and USER.fullmatch(sheet['user']),
        'port': type(sheet['port']) is int and 0 < sheet['port'] < 65536,
        'command': isinstance(sheet['command'], str) and sheet['command'].strip() and '\0' not in sheet['command'],
        'output': sheet['output'] in OUTPUTS,
        'billing': sheet['billing'] in backend_registry.BILLING_CLASSES,
        'container': sheet['container'] is None or isinstance(sheet['container'], str) and NAME.fullmatch(sheet['container']),
    }
    for field in ('identity_file', 'known_hosts'):
        value = sheet[field]
        checks[field] = isinstance(value, str) and '\n' not in value and Path(value).expanduser().is_absolute()
        if checks[field]:
            sheet[field] = str(Path(value).expanduser())
    wrong = [field for field, valid in checks.items() if not valid]
    if wrong:
        raise Refused('%s : valeur invalide ou absente pour %s.' % (path, ', '.join(wrong)))
    if sheet['relay'] is not None:
        sheet['relay'] = dsh_vm.check_config(sheet['relay'], path)
        # La clé est celle du Mac : sa classe est celle de la route, pas une déclaration de la fiche.
        sheet['billing'] = backend_registry.route_billing('dsh', sheet['relay']['provider'], sheet['relay']['model'])
    return sheet


# --- Un tour -----------------------------------------------------------------------

def ssh_command(sheet, relay_socket=None, program=None):
    """`program` : outil container ; la connexion passe alors par lui, sans port ni réseau local (#770)."""
    options = ['BatchMode=yes', 'IdentitiesOnly=yes', 'IdentityAgent=none', 'ForwardAgent=no',
               'StrictHostKeyChecking=yes', 'UpdateHostKeys=no', 'ConnectTimeout=10', 'ConnectionAttempts=5',
               'ServerAliveInterval=30', 'UserKnownHostsFile="%s"' % sheet['known_hosts']]
    if program:
        options.append('ProxyCommand=%s exec --interactive %s /usr/sbin/sshd -i'
                       % (shlex.quote(program).replace('%', '%%'), sheet['container']))
    forward = []
    if relay_socket:
        options.append('ExitOnForwardFailure=yes')
        forward = ['-R', '127.0.0.1:%d:%s' % (RELAY_PORT, relay_socket)]
    return [SSH, '-F', '/dev/null', '-T', *[part for option in options for part in ('-o', option)], *forward,
            '-i', sheet['identity_file'], '-p', str(sheet['port']), '-l', sheet['user'], '--', sheet['host'],
            sheet['command']]


@contextlib.contextmanager
def relay(sheet, journal):
    """Socket du relais pendant le tour, ou None ; la clé du modèle ne quitte pas ce processus."""
    config = sheet['relay']
    if config is None:
        yield None
        return
    key = dsh_vm.read_key(config['key'])
    folder = Path(tempfile.mkdtemp(prefix='ra-', dir=runtime_paths.ensure_run_dir()))
    try:
        address = runtime_paths.check_socket_path(folder / 'r.sock')
        with dsh_relay.Relay(address, base_url=config['base_url'], model=config['model'], key=key,
                             repos=config['repos'], journal=journal):
            yield str(address)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def ssh_failure(stderr):
    """Refus de la connexion elle-même : dit quoi corriger."""
    lowered = stderr.lower()
    if 'host key verification failed' in lowered or 'host key is known' in lowered:
        return {'status': 'blocked_auth', 'reason': 'Clé d’hôte inconnue ou changée : la vérifier, puis l’ajouter au '
                                                   'fichier known_hosts de la fiche.'}
    if 'permission denied' in lowered:
        return {'status': 'blocked_auth', 'reason': 'Clé SSH refusée par la machine.'}
    if 'forwarding failed' in lowered:
        return {'status': 'engine_unavailable', 'reason': 'Port %d occupé ou interdit sur la machine : relais du modèle '
                                                         'impossible.' % RELAY_PORT}
    return {'status': 'engine_unavailable', 'reason': 'Machine injoignable par SSH, ou connexion coupée.'}


def text_outcome(code, stdout, stderr):
    receipt = {'exit_code': code}
    if code:
        return receipt | {'status': 'failed', 'error': stderr[-dsh_expert.STDERR_TAIL:],
                          'reason': 'La commande distante a échoué (code %d) ; aucune relance automatique.' % code}
    if not stdout.strip():
        return receipt | {'status': 'needs_review', 'reason': 'Commande terminée sans réponse.'}
    return receipt | {'status': 'finished', 'response': stdout.strip()}


def review(name, root, question, *, state, paths=None, timeout=DEFAULT_TIMEOUT, evidence=''):
    """Une demande, sans suite de conversation ; aucun repli, aucune relance."""
    root = Path(root).resolve(strict=True)
    if not root.is_dir() or not isinstance(question, str) or not question.strip() or len(question) > QUESTION_MAX_CHARS:
        raise ValueError('Project directory and bounded question required')
    prompt = question + evidence + claude_expert.context(root, paths)
    result = {'status': 'needs_review', 'backend': BACKEND, 'machine': name, 'resumable': False,
              'project_root': str(root), 'quota_remaining': None, 'automatic_fallback': False}
    try:
        sheet = load(name)
        result['billing'] = result['billing_class'] = sheet['billing']
        if sheet['relay']:
            result['route'] = {key: sheet['relay'][key] for key in ('provider', 'model')}
        program = start_container(sheet['container']) if sheet['container'] else None
        journal = Path(state) / 'remote-agent-relay.jsonl'
        with relay(sheet, journal) as address:
            code, stdout, stderr = dsh_expert.run(ssh_command(sheet, address, program), root, child_env(), prompt,
                                                  timeout, receipt=result)
    except Refused as error:
        return result | {'status': 'engine_unavailable', 'reason': str(error)}
    except dsh_expert.TurnTimeout as error:
        kept = dsh_expert.cut_short(error.stdout, None) if sheet['output'] == 'dsh' else {}
        return result | kept | {'status': 'timed_out', 'resumable': False, 'reason':
                                'Délai de %g s atteint ; connexion fermée. L’agent distant peut encore tourner ; '
                                'aucune relance automatique.' % timeout}
    except OverflowError:
        return result | {'reason': 'Réponse distante trop grande ; connexion fermée.'}
    except (OSError, UnicodeError, subprocess.SubprocessError) as error:
        return result | {'status': 'engine_unavailable', 'reason': 'Lancement impossible (%s).' % type(error).__name__}
    if code == SSH_FAILED:
        return result | ssh_failure(stderr) | {'exit_code': code, 'error': stderr[-dsh_expert.STDERR_TAIL:]}
    if sheet['output'] == 'text':
        return result | text_outcome(code, stdout, stderr)
    return result | dsh_expert.outcome(code, *dsh_expert.parse_events(stdout), None, stderr) | {'resumable': False}


# --- Container local -----------------------------------------------------------------

CONTAINER_NAME = 'local'
LABEL = 'local.reprise=remote-agent'
CONTAINERFILE = '''# DSH joint par SSH, sans clé de modèle : reprise/remote_agent.py (#770).
FROM docker.io/library/node@sha256:94e2ee3f505eff24c7ce2b866a6df9285f9652c42c9beefd1070ec3effc13e1f
RUN apt-get update && apt-get install -y --no-install-recommends openssh-server && rm -rf /var/lib/apt/lists/*
RUN npm install -g @deepseek-ai/dsh@0.4.0-rc.1 && dsh --version
COPY --chown=node:node home /home/node/dsh
COPY sshd_config /etc/ssh/sshd_config
RUN mkdir -p /run/sshd && usermod -p '*' node && touch /etc/ssh/authorized_keys
CMD ["sleep", "infinity"]
'''
SSHD_CONFIG = '''HostKey /etc/ssh/ssh_host_ed25519_key
AuthorizedKeysFile /etc/ssh/authorized_keys
AllowUsers node
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
AllowAgentForwarding no
AllowTcpForwarding remote
PermitListen 127.0.0.1:%d
X11Forwarding no
PrintMotd no
''' % RELAY_PORT
CONTAINER_COMMAND = ('d=$(mktemp -d) && cd "$d" && DSH_HOME=/home/node/dsh REPRISE_VM_KEY=relais '
                     'DSH_TELEMETRY_MODE=DISABLED timeout -k 10 %d dsh --profile mission --json '
                     '--permission-mode workspace-write --approval-policy never -; '
                     's=$?; cd /; rm -rf "$d"; exit $s' % DEFAULT_TIMEOUT)


def container(program, *args, timeout=60, **options):
    done = subprocess.run([program, *args], env=child_env(), capture_output=True, text=True, errors='replace',
                          timeout=timeout, **({} if 'input' in options else {'stdin': subprocess.DEVNULL}), **options)
    if done.returncode:
        raise Refused('container %s : %s' % (args[0], (done.stderr.strip() or done.stdout.strip())[-500:]))
    return done.stdout


def container_program():
    program = container_service.ready_program(child_env())
    if not program:
        raise Refused('Service container arrêté ou absent : container system start.')
    return program


def start_container(name):
    """Démarre au besoin le container d'une fiche, jamais créé ici ; rend l'outil container."""
    program = container_program()
    if name in container(program, 'list', '--quiet').split():
        return program
    if name not in container(program, 'list', '--all', '--quiet').split():
        raise Refused('Container %s absent. Lancer : reprise remote-agent remove, puis reprise remote-agent container' % name)
    container(program, 'start', name)
    return program


def write_context(folder):
    """Dossier de construction de l'image ; rend son étiquette, tirée du contenu."""
    (folder / 'Containerfile').write_text(CONTAINERFILE, encoding='utf-8')
    (folder / 'sshd_config').write_text(SSHD_CONFIG, encoding='utf-8')
    dsh_vm.write_home(folder / 'home', dsh_vm.DEFAULTS)
    digest = hashlib.sha256()
    for path in sorted(path for path in folder.rglob('*') if path.is_file()):
        digest.update(b'%s\0%s\0' % (str(path.relative_to(folder)).encode(), path.read_bytes()))
    return 'reprise-remote-dsh:' + digest.hexdigest()[:12]


def build_image(program):
    with tempfile.TemporaryDirectory() as folder:
        image = write_context(Path(folder))
        found = subprocess.run([program, 'image', 'inspect', image], env=child_env(), capture_output=True, timeout=30)
        if found.returncode:
            print('Construction de l’image %s (quelques minutes, une seule fois)…' % image, file=sys.stderr)
            container(program, 'build', '-t', image, '-f', os.path.join(folder, 'Containerfile'), folder, timeout=1800)
    return image


def container_up():
    """Container local prêt et sa fiche ; relancée, la commande démarre seulement l'existant."""
    path, name = sheet_path(CONTAINER_NAME), 'reprise-remote-' + CONTAINER_NAME
    if path.exists():
        if load(CONTAINER_NAME)['container'] != name:
            raise Refused('%s décrit déjà une autre machine ; rien n’a été modifié.' % path)
        start_container(name)
        return {'status': 'ready', 'machine': CONTAINER_NAME, 'sheet': str(path), 'created': False}
    program = container_program()
    if name in container(program, 'list', '--all', '--quiet').split():
        raise Refused('Container %s présent sans fiche. Lancer d’abord : reprise remote-agent remove' % name)
    image = build_image(program)
    CONFIG_ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    key, hosts = path.with_suffix('.key'), path.with_suffix('.known_hosts')
    if not key.exists():
        subprocess.run(['/usr/bin/ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', name, '-f', str(key)],
                       check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    container(program, 'run', '--detach', '--init', '--name', name, '--label', LABEL, *dsh_vm.LIMITS, image,
              timeout=180)
    try:
        # La clé d'hôte est lue par l'outil container, pas par le réseau : elle est sûre dès le premier tour.
        container(program, 'exec', '--interactive', name, 'sh', '-c', 'cat > /etc/ssh/authorized_keys',
                  input=Path(str(key) + '.pub').read_text(encoding='utf-8'))
        host_key = container(program, 'exec', name, 'cat', '/etc/ssh/ssh_host_ed25519_key.pub').split()
        if len(host_key) < 2 or host_key[0] != 'ssh-ed25519':
            raise Refused('Clé d’hôte du container illisible.')
        filesystem_guards.atomic_write_0600(hosts, ('%s %s %s\n' % (name, *host_key[:2])).encode())
        filesystem_guards.atomic_write_0600(path, (json.dumps({
            'host': name, 'user': 'node', 'identity_file': str(key), 'known_hosts': str(hosts),
            'command': CONTAINER_COMMAND, 'relay': {}, 'container': name}, ensure_ascii=False, indent=2) + '\n').encode())
    except BaseException:
        dsh_vm.remove_vm(program, name)  # sans fiche, ce container neuf ne servirait à rien
        raise
    return {'status': 'ready', 'machine': CONTAINER_NAME, 'sheet': str(path), 'created': True}


def container_remove():
    """Supprime le container créé par container_up, sa fiche et sa clé SSH ; rien d'autre."""
    path, name = sheet_path(CONTAINER_NAME), 'reprise-remote-' + CONTAINER_NAME
    if path.exists() and load(CONTAINER_NAME)['container'] != name:
        raise Refused('%s décrit une autre machine ; rien n’a été supprimé.' % path)
    if not dsh_vm.remove_vm(container_program(), name):
        raise Refused('Container %s encore présent ; fiche conservée.' % name)
    for leftover in (path, path.with_suffix('.known_hosts'), path.with_suffix('.key'), path.with_suffix('.key.pub')):
        leftover.unlink(missing_ok=True)
    return {'status': 'removed', 'machine': CONTAINER_NAME}


def status():
    """Fiches présentes et ce qui empêche de les lire ; aucune connexion."""
    rows = []
    for name in machines():
        try:
            sheet = load(name)
            rows.append({'machine': name, 'valid': True, 'host': sheet['host'], 'port': sheet['port'],
                         'billing': sheet['billing'], 'container': sheet['container'],
                         'model_key': 'relais du Mac' if sheet['relay'] else 'sur la machine'})
        except (Refused, ValueError) as error:
            rows.append({'machine': name, 'valid': False, 'reason': str(error)})
    return {'status': 'ready' if any(row['valid'] for row in rows) else 'absent', 'machines': rows,
            **({} if rows else {'help': HELP % CONFIG_ROOT})}


def main(argv=None):
    parser = argparse.ArgumentParser(prog='reprise remote-agent', description='Agents joints par SSH (#770).')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('status', help='Machines configurées (lecture seule, aucune connexion)')
    sub.add_parser('container', help='Prépare un container local avec DSH et ASI1, et sa fiche « %s »' % CONTAINER_NAME)
    sub.add_parser('remove', help='Supprime ce container, sa fiche et sa clé SSH')
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        result = {'status': status, 'container': container_up, 'remove': container_remove}[args.command]()
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        result = {'status': 'refused', 'reason': str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result['status'] == 'refused' else 0
