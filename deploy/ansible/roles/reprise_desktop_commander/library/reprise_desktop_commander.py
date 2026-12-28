#!/usr/bin/python
"""Module Ansible : connecteur Desktop Commander de Claude Desktop, en micro-VM Apple `container` (#313).

Écrit dans la configuration de Claude Desktop l'entrée du modèle
docs/templates/reprise-desktop-commander-container.json, après avoir vérifié que
sa commande démarre. Ne redémarre jamais Claude Desktop, ne renomme et ne retire
aucune autre entrée. Un prérequis absent donne `skipped` et sa raison.
"""
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time

from ansible.module_utils.basic import AnsibleModule

NAME = 'reprise-desktop-commander-container'
TEMPLATE = 'docs/templates/%s.json' % NAME
PLACEHOLDER = '/CHEMIN/DU/WORKSPACE'
IMAGE = 'mcp/desktop-commander'
CONTAINER = '/usr/local/bin/container'


def render(source_dir, workspace):
    """Entrée du modèle, avec le dossier choisi."""
    entry = json.loads((Path(source_dir) / TEMPLATE).read_text(encoding='utf-8'))['mcpServers'][NAME]
    return dict(entry, args=[arg.replace(PLACEHOLDER, workspace) for arg in entry['args']])


def equivalent(servers, workspace):
    """Nom d'une autre entrée Desktop Commander qui monte déjà ce dossier, sinon None."""
    for name, entry in servers.items():
        args = [arg for arg in (entry.get('args') if isinstance(entry, dict) else None) or [] if isinstance(arg, str)]
        mounted = any(part in ('source=' + workspace, 'src=' + workspace) for arg in args for part in arg.split(','))
        if name != NAME and mounted and any(IMAGE in arg for arg in args):
            return name
    return None


def prepare(image, run=subprocess.run):
    """Service démarré et image présente ; téléchargement de l'image seulement si elle manque."""
    quiet = {'stdin': subprocess.DEVNULL, 'capture_output': True, 'text': True}
    if run([CONTAINER, 'system', 'status'], timeout=30, **quiet).returncode:
        run([CONTAINER, 'system', 'start', '--disable-kernel-install'], timeout=120, check=True, **quiet)
    if run([CONTAINER, 'image', 'inspect', image], timeout=30, **quiet).returncode:
        run([CONTAINER, 'image', 'pull', '--progress', 'none', '--platform', 'linux/arm64', image],
            timeout=1800, check=True, **quiet)


def probe(entry, timeout=60):
    """La commande répond à `initialize` ; aucun outil n'est appelé."""
    request = {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
        'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'reprise-deploy', 'version': '1'}}}
    process = subprocess.Popen([entry['command'], *entry['args']], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        process.stdin.write(json.dumps(request).encode() + b'\n')
        process.stdin.flush()
        data, deadline = b'', time.monotonic() + timeout
        while b'\n' not in data:
            ready, _, _ = select.select([process.stdout], [], [], max(0, deadline - time.monotonic()))
            chunk = os.read(process.stdout.fileno(), 65536) if ready else b''
            if not chunk:
                raise ValueError('Desktop Commander ne répond pas en micro-VM ; configuration inchangée.')
            data += chunk
        return json.loads(data.split(b'\n', 1)[0])['result']['serverInfo']
    finally:
        process.terminate()
        try:
            process.wait(20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        process.stdin.close()
        process.stdout.close()


def install(source_dir, workspace='', replace=False, check=False, home=None, prepare=prepare, probe=probe):
    sys.dont_write_bytecode = True
    helpers = str(Path(source_dir) / 'reprise')
    if helpers not in sys.path:
        sys.path.insert(0, helpers)
    import claude_integration as claude

    def result(status, message, changed=False, **extra):
        return dict(extra, status=status, message=message, changed=changed)

    home, config, managed = claude.paths(home or Path.home())
    if not config.exists():
        return result('skipped', 'Claude Desktop n’est pas configuré sur ce Mac.')
    if not os.access(CONTAINER, os.X_OK):
        return result('skipped', 'Apple container absent ; voir docs/runbooks/PREREQUISITES.md.')
    workspace = workspace or (claude.metadata(managed) or {}).get('gh_workspace') or ''
    if not workspace:
        return result('skipped', 'Aucun dossier choisi : passer -e reprise_desktop_commander_workspace=<dossier>.')
    workspace = str(Path(workspace).expanduser().resolve(strict=True))
    if not Path(workspace).is_dir() or ',' in workspace:
        raise ValueError('Dossier existant et sans virgule requis.')
    entry = render(source_dir, workspace)
    servers = claude.read_config(config).get('mcpServers', {})
    if servers.get(NAME) == entry:
        return result('present', 'Connecteur déjà en place.', workspace=workspace)
    if NAME in servers and not replace:
        return result('kept', 'Entrée différente conservée ; -e reprise_desktop_commander_replace=true pour la remplacer.')
    other = equivalent(servers, workspace)
    if other:
        return result('kept', 'Le connecteur « %s » monte déjà ce dossier ; rien ajouté.' % other)
    if check:
        return result('planned', 'Connecteur à installer.', changed=True, workspace=workspace)
    prepare(entry['args'][-1])
    server = probe(entry)
    with claude.locked(managed, home):
        before = claude.file_hash(config)
        value = claude.read_config(config)
        if value.get('mcpServers', {}) != servers:
            raise ValueError('Configuration modifiée pendant l’installation ; relancer.')
        backup = managed / 'backups' / ('desktop-commander-%d' % time.time_ns())
        claude.safe_path(backup, home)
        backup.mkdir(parents=True, mode=0o700)
        saved = backup / 'config.json'
        saved.write_bytes(config.read_bytes())
        saved.chmod(0o600)
        if claude.file_hash(config) != before:
            raise ValueError('Configuration modifiée pendant l’installation ; relancer.')
        claude.atomic(config, claude.encoded(dict(value, mcpServers=dict(servers, **{NAME: entry}))))
    return result('installed', 'Connecteur installé ; il sera actif au prochain redémarrage de Claude Desktop.',
                  changed=True, workspace=workspace, backup=str(saved), server=server)


def main():
    module = AnsibleModule(argument_spec={
        'source_dir': {'type': 'str', 'required': True},
        'workspace': {'type': 'str', 'default': ''},
        'replace': {'type': 'bool', 'default': False},
    }, supports_check_mode=True)
    params = module.params
    try:
        outcome = install(params['source_dir'], params['workspace'], params['replace'], module.check_mode)
    except Exception as error:
        module.fail_json(msg='Échec du connecteur Desktop Commander : %s' % error)
    module.exit_json(**outcome)


if __name__ == '__main__':
    main()
