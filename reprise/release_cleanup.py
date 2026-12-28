"""Suppression des anciennes releases d'intégration (`integration-releases/<empreinte>`).

Décision opérateur 26/12 : ne garder que la dernière. Une ancienne release encore utile est
gardée tant qu'elle sert, puis supprimée à un passage suivant :
- une configuration ou un manifeste la cite ;
- un processus l'exécute ;
- un client (DSH, Claude, Codex, Antigravity) est resté ouvert depuis qu'elle n'est plus citée :
  il a pu lire l'ancienne configuration et y relancer un pont.
Au moindre doute (configuration illisible, `ps` indisponible), rien n'est supprimé.
"""
import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time

import integration_kit

IDENTITY = re.compile(r'(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])')
REMOVING = '.removing-'
INTERVAL = 3600       # entre deux passages du tick
MIN_UNUSED = 3600     # marge pour un client non reconnu par CLIENT
ABANDONED = 86400     # copie de préparation laissée par une installation interrompue
BATCH = 10            # suppressions par passage : le tick reste court
CLIENT = re.compile(r'/(?:DeepSeek Harness|(?:Re)?Claude|(?:Re)?ChatGPT|Codex|Antigravity)[^/]*\.app/Contents/MacOS/'
                    r'|^(?:\S*/)?(?:node\s+(?:\S*/)?)?(?:claude|codex|agy|dsh)(?:\s|$)', re.I)


def _files(home, support):
    """Fichiers où Reprise, ou l'utilisateur, a pu écrire le chemin d'une release."""
    dsh = {home / '.dsh', Path(os.environ.get('DSH_HOME') or home / '.dsh').expanduser()}
    patterns = [(folder, pattern + suffix) for folder in dsh for pattern in ('*', 'profiles/*/*', 'profiles/*/.reprise/*')
                for suffix in ('.yml', '.yaml', '.json')]
    patterns += [(home, '.codex/*.toml'), (home, '.claude.json'), (home, '.claude/settings*.json'),
                 (home, '.gemini/*.json'), (home, '.gemini/config/*.json'), (home, '.gemini/config/plugins/**/*'),
                 (home, 'Library/LaunchAgents/*.plist'),
                 (home, 'Library/Application Support/*/claude_desktop_config.json')]
    patterns += [(root, pattern) for root in {support, home / 'Library/Application Support/Reprise'}
                 for pattern in ('*-integration/*.json', 'scheduler-service/*.json', 'dsh-vm/*.json')]
    return sorted({path for folder, pattern in patterns for path in folder.glob(pattern) if path.is_file()})


def _claude_servers(value):
    """~/.claude.json garde aussi un historique : seules ses entrées MCP comptent."""
    projects = value.get('projects')
    rows = [value, *(projects.values() if isinstance(projects, dict) else ())]
    return json.dumps([row.get('mcpServers') for row in rows if isinstance(row, dict)])


def referenced(home, support):
    """{empreinte: fichier qui la cite} ; lève OSError si une configuration est illisible."""
    found = {}
    for path in _files(home, support):
        text = path.read_bytes().decode('utf-8', 'replace')
        if path.suffix == '.json':
            try:
                value = json.loads(text)
            except ValueError:
                value = None
            # Un journal clos ou un manifeste d'intégration retirée n'est plus utilisé.
            if isinstance(value, dict) and value.get('status') in ('completed', 'removed'):
                continue
            if path.name == '.claude.json' and isinstance(value, dict):
                text = _claude_servers(value)
        # YAML coupe une longue chaîne par « \ » en fin de ligne, au milieu de l'empreinte.
        for name in IDENTITY.findall(re.sub(r'\\\r?\n[ \t]*', '', text)):
            found.setdefault(name, str(path))
    return found


def _elapsed(value):
    days, _, clock = value.rpartition('-')
    seconds = 0
    for part in clock.split(':'):
        seconds = seconds * 60 + int(part)
    return int(days or 0) * 86400 + seconds


def processes(runner=subprocess.run):
    """[(ancienneté en secondes, commande complète)] ; lève ValueError si `ps` ne répond pas."""
    done = runner(['/bin/ps', '-axww', '-o', 'etime=,command='], capture_output=True, text=True,
                  errors='replace', timeout=15, env={'LC_ALL': 'C'})
    rows = [line.split(None, 1) for line in done.stdout.splitlines() if line.strip()]
    if done.returncode or not rows:
        raise ValueError('Liste des processus indisponible.')
    return [(_elapsed(row[0]), row[1]) for row in rows if len(row) == 2]


def _read(path):
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _remove(path):
    """Renommer d'abord : une suppression interrompue ne laisse jamais une release incomplète à sa place."""
    if not path.name.startswith(REMOVING):
        target = path.with_name(REMOVING + path.name)
        mode = stat.S_IMODE(path.stat().st_mode)
        path.chmod(0o700)  # macOS refuse de renommer un dossier en lecture seule.
        try:
            path.rename(target)
        except OSError:
            path.chmod(mode)
            raise
        path = target
    integration_kit._restore_directory_writes(path)
    shutil.rmtree(path)


@contextmanager
def _lock(folder):
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (folder / 'lock').open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def _update_running(support):
    try:
        with (support / 'maintenance/updates/lock').open() as handle:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def run(state, home=None, *, apply=True, every=0, now=None, list_processes=processes):
    """Un passage. `every` : ne rien faire si le précédent est plus récent. Ne lève pas."""
    now = time.time() if now is None else now
    home, support = Path(home or Path.home()), Path(state).absolute().parent
    base, folder = support / 'integration-releases', support / 'maintenance/release-cleanup'
    if base.is_symlink() or not base.is_dir():
        return {'status': 'absent'}
    record = _read(folder / 'state.json')
    if every and 0 <= now - record.get('checked_at', 0) < every:
        return {'status': 'waiting'}
    try:
        if not apply:
            return _pass(base, folder, home, support, now, False, list_processes)
        with _lock(folder) as owned:
            if not owned or _update_running(support):
                return {'status': 'busy'}
            return _pass(base, folder, home, support, now, True, list_processes)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return {'status': 'kept', 'message': 'Rien supprimé, état incertain : %s: %s' % (type(error).__name__, error)}


def _pass(base, folder, home, support, now, apply, list_processes):
    record = _read(folder / 'state.json')
    entries = [p for p in base.iterdir() if p.is_dir() and not p.is_symlink()]
    releases = {p.name: p for p in entries if IDENTITY.fullmatch(p.name)}
    leftovers = [p for p in entries if p.name.startswith(REMOVING)
                 or p.name.startswith('.release-') and now - p.stat().st_mtime > ABANDONED]
    # Date de publication (ctime) : la mtime suit celle des fichiers copiés.
    latest = max(releases, key=lambda name: releases[name].stat().st_ctime, default=None)
    cited, running = referenced(home, support), list_processes()
    since_before = record.get('unused_since') or {}
    unused, kept, ready = {}, [], []
    for name in sorted(releases):
        if name == latest or name in cited:
            kept.append({'release': name, 'reason': 'dernière version' if name == latest else 'citée par ' + cited[name]})
            continue
        since = unused[name] = since_before.get(name, now)
        if any(name in command for _, command in running):
            kept.append({'release': name, 'reason': 'exécutée par un processus'})
        elif any(CLIENT.search(command) and now - age <= since + 2 for age, command in running):
            kept.append({'release': name, 'reason': 'client ouvert depuis avant la mise à jour'})
        elif now - since < MIN_UNUSED:
            kept.append({'release': name, 'reason': 'inutilisée depuis moins d’une heure'})
        else:
            ready.append(name)
    result = {'status': 'done' if apply else 'preview', 'kept': kept,
              'removed' if apply else 'removable': [], 'remaining': max(0, len(ready) - BATCH)}
    if not apply:
        result['removable'] = ready
        return result
    failed = []
    for path in leftovers + [releases[name] for name in ready[:BATCH]]:
        try:
            _remove(path)
        except OSError as error:
            failed.append({'release': path.name, 'error': str(error)})
            continue
        if path.name in unused:
            unused.pop(path.name)
            result['removed'].append(path.name)
    if failed:
        result['failed'] = failed
    history = (record.get('removed') or []) + [{'release': name, 'at': now} for name in result['removed']]
    integration_kit.atomic(folder / 'state.json', integration_kit.encoded({
        # Reste à supprimer : le tick suivant continue sans attendre l'intervalle.
        'format': 1, 'checked_at': 0 if result['remaining'] else now, 'unused_since': unused,
        'removed': history[-50:]}))
    return result


def main(state, argv):
    parser = argparse.ArgumentParser(prog='reprise release-cleanup', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--apply', action='store_true', help='Supprimer ; sans cette option, simple aperçu')
    args = parser.parse_args(argv)
    result = run(state, apply=args.apply)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['status'] in ('done', 'preview', 'absent') and not result.get('failed') else 1
