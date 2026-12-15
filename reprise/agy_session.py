"""Sessions agy sur clé Google AI Studio, sans OAuth ni chemin de workspace global (#552).

- La clé vit dans un fichier 0600 géré par Reprise (hors dépôt, hors ~/.zshrc) ;
  elle n'est injectée que dans l'environnement du processus agy lancé par Reprise.
- Les réglages de session sont propres à chaque projet Reprise :
  ~/.reprise/settings/agy/<id du projet>.json, liste blanche de clés, sans clé ni
  chemin, passés à agy par --settings (réglages de session, jamais enregistrés).
- ~/.gemini/antigravity-cli/settings.json et ~/.zshrc ne sont jamais écrits
  (décision opérateur 15/12, #552).
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile

import runtime_paths

HARNESS = 'agy'
KEY_NAME = 'gemini-api-key.key'
DEFAULT_SETTINGS_NAME = '_default'
# « gemini » = fournisseur clé AI Studio (GEMINI_API_KEY) ; OAuth exclu (#552).
PROVIDER = 'gemini'
DEFAULT_MODEL = 'Gemini 4 Hydrogen (Medium)'  # route par défaut (décision opérateur 15/12, #540)
ALLOWED_KEYS = ('model', 'modelProvider')


def support_dir(home=None):
    if home is not None:
        return Path(home) / 'Library/Application Support/Reprise'
    return Path(os.environ.get('REPRISE_SUPPORT') or Path.home() / 'Library/Application Support/Reprise')


def key_path(home=None):
    return support_dir(home) / 'credentials' / KEY_NAME


def settings_dir(home=None):
    return runtime_paths.harness_settings_dir(HARNESS, home)


def launch_dir(home=None):
    # Lanceurs .command régénérés à chaque ouverture (chemins du bundle courant).
    return settings_dir(home) / 'launch'


def _private_dir(path):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError('Dossier symbolique refusé : ' + str(path))
    path.chmod(0o700)


def _atomic(path, text, mode=0o600):
    _private_dir(path.parent)
    if path.is_symlink():
        raise ValueError('Fichier symbolique refusé : ' + str(path))
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name + '-')
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as writer:
            writer.write(text)
        os.chmod(temp, mode)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def fingerprint(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()[:12]


def save_key(value, path=None):
    """Écrit la clé (0600, sauvegarde .bak) ; retourne l'empreinte, jamais la valeur."""
    if not isinstance(value, str) or not value.strip() or any(c.isspace() for c in value.strip()):
        raise ValueError('Clé Google AI Studio vide ou invalide.')
    path = Path(path or key_path())
    if path.is_file():
        shutil.copy2(path, str(path) + '.bak')
        os.chmod(str(path) + '.bak', 0o600)
    _atomic(path, value.strip() + '\n')
    return {'saved': True, 'fingerprint': fingerprint(value.strip()), 'path': str(path)}


def read_key(path=None, home=None):
    """Clé du fichier géré (0600 exigé) ; None si absent."""
    path = Path(path or key_path(home))
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file():
        raise ValueError('Fichier clé Google AI Studio symbolique ou invalide.')
    if path.stat().st_mode & 0o077:
        raise ValueError('Permissions du fichier clé Google AI Studio trop ouvertes (0600 requis).')
    value = path.read_text(encoding='utf-8').strip()
    if not value:
        raise ValueError('Fichier clé Google AI Studio vide.')
    return value


def key_status(path=None):
    try:
        value = read_key(path)
    except ValueError as exc:
        return {'configured': False, 'source': 'file', 'message': str(exc)}
    if value:
        return {'configured': True, 'source': 'file', 'fingerprint': fingerprint(value)}
    if os.environ.get('GEMINI_API_KEY', '').strip():
        return {'configured': True, 'source': 'environment',
                'message': 'Clé lue dans l’environnement (ex. ~/.zshrc) : l’enregistrer dans Reprise.'}
    return {'configured': False, 'source': None}


def _within(child, parent):
    try:
        Path(child).resolve().relative_to(Path(parent).resolve())
        return True
    except (ValueError, OSError):
        return False


def project_for(path, projects):
    """Projet Reprise dont un dossier (racine, dépôt source, workspaces) contient path ;
    le dossier le plus profond l'emporte."""
    best, depth = None, -1
    for project in projects:
        roots = [project.get('root_path'), project.get('source_repository'),
                 *((project.get('workspaces') or {}).values())]
        for root in roots:
            if isinstance(root, str) and root and _within(path, root):
                size = len(Path(root).resolve().parts)
                if size > depth:
                    best, depth = project, size
    return best


def _settings_id(project):
    ident = (project or {}).get('id') or DEFAULT_SETTINGS_NAME
    if not all(c.isalnum() or c in '-_' for c in ident):
        raise ValueError('Identifiant de projet inattendu.')
    return ident


def settings_path(project, home=None):
    return settings_dir(home) / (_settings_id(project) + '.json')


def session_settings(project, home=None, model=None):
    """Réglages du projet (liste blanche), créés au besoin ; modelProvider imposé à gemini."""
    path = settings_path(project, home)
    doc = {}
    if path.is_file() and not path.is_symlink():
        try:
            loaded = json.loads(path.read_text(encoding='utf-8'))
        except ValueError:
            loaded = {}
        if isinstance(loaded, dict):
            doc = {k: v for k, v in loaded.items() if k in ALLOWED_KEYS and isinstance(v, str) and v.strip()}
    if model is not None:
        if not isinstance(model, str) or not model.strip():
            raise ValueError('Modèle agy invalide.')
        doc['model'] = model.strip()
    doc.setdefault('model', DEFAULT_MODEL)
    doc['modelProvider'] = PROVIDER
    text = json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + '\n'
    if not path.is_file() or path.read_text(encoding='utf-8') != text:
        _atomic(path, text)
    return path, doc


def _projects(root):
    from app_paths import state_location
    from project_registry import ProjectRegistry
    state = state_location(Path(root))
    try:
        with ProjectRegistry(state, read_only=True) as registry:
            return registry.list()
    except (FileNotFoundError, ValueError):
        return []


def _agy_program():
    import antigravity_expert
    program = antigravity_expert.default_agy_program()
    if not program:
        raise ValueError('CLI agy introuvable (~/.local/bin/agy ou PATH).')
    return program


def resolve(root, cwd, project_id=None, home=None, model=None):
    projects = _projects(root)
    if project_id:
        project = next((p for p in projects if p.get('id') == project_id), None)
        if project is None:
            raise ValueError('Projet Reprise inconnu : ' + project_id)
    else:
        project = project_for(cwd, projects)
    path, doc = session_settings(project, home, model)
    return project, path, doc


def launch_env(key, env=None):
    child = dict(os.environ if env is None else env)
    child['GEMINI_API_KEY'] = key
    child.pop('AUTH_MODE_GEMINI_API_KEY', None)
    return child


def run(root, cwd, project_id=None, extra=(), model=None):
    """Remplace le processus courant par agy (session interactive ou non)."""
    key = read_key()
    if not key:
        raise ValueError('Clé Google AI Studio absente : l’enregistrer (carte Antigravity ou reprise agy-key-save).')
    project, path, _ = resolve(root, cwd, project_id, model=model)
    program = _agy_program()
    argv = [program, '--settings', str(path), *extra]
    os.execve(program, argv, launch_env(key))


def launcher(root, project_root, home=None):
    """Script .command (hors dépôt) qui ouvre agy dans le projet via le Terminal."""
    folder = Path(project_root).expanduser().resolve(strict=True)
    if not folder.is_dir():
        raise ValueError('Dossier de projet introuvable.')
    project, path, doc = resolve(root, folder, home=home)
    script = launch_dir(home) / (_settings_id(project) + '.command')
    cli = Path(root) / 'reprise'
    body = ('#!/bin/zsh\n# Généré par Reprise (#552) : agy sur clé Google AI Studio, réglages du projet.\n'
            'cd %s || exit 1\nexec %s -B %s agy\n') % (shlex.quote(str(folder)), shlex.quote(sys.executable),
                                                      shlex.quote(str(cli)))
    _atomic(script, body, mode=0o700)
    return {'status': 'ready', 'path': str(script), 'settings_path': str(path), 'settings': doc,
            'project_id': (project or {}).get('id'), 'project_name': (project or {}).get('name')}


def main(root, argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    command = argv[0] if argv else ''
    if command == 'agy':
        rest = argv[1:]
        extra = []
        if '--' in rest:
            index = rest.index('--')
            rest, extra = rest[:index], rest[index + 1:]
        parser = argparse.ArgumentParser(prog='reprise agy', description='Lance agy (clé AI Studio, réglages du projet).')
        parser.add_argument('--project', help='Identifiant du projet Reprise ; défaut : déduit du dossier courant')
        parser.add_argument('--model', help='Modèle à mémoriser pour ce projet (libellé agy)')
        args = parser.parse_args(rest)
        try:
            run(root, Path.cwd(), args.project, extra, args.model)
        except (ValueError, OSError) as exc:
            print('reprise agy : ' + str(exc), file=sys.stderr)
            return 1
        return 0
    parser = argparse.ArgumentParser(prog='reprise ' + command)
    if command == 'agy-launcher':
        parser.add_argument('--root', required=True)
    elif command == 'agy-settings':
        parser.add_argument('--root', default=str(Path.cwd()))
        parser.add_argument('--model')
    args = parser.parse_args(argv[1:])
    try:
        if command == 'agy-key-save':
            payload = json.load(sys.stdin)
            result = save_key(payload.get('key') if isinstance(payload, dict) else None)
        elif command == 'agy-key-status':
            result = key_status()
        elif command == 'agy-launcher':
            result = launcher(root, args.root)
        elif command == 'agy-settings':
            project, path, doc = resolve(root, Path(args.root), model=args.model)
            result = {'status': 'ok', 'settings_path': str(path), 'settings': doc,
                      'project_id': (project or {}).get('id')}
        else:
            raise ValueError('Commande agy inconnue.')
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({'status': 'refused', 'saved': False, 'message': str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0
