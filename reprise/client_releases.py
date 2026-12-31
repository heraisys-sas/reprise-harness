"""Clients MCP et releases actives (lecture seule, zéro secret exposé).

Réutilise `release_cleanup.IDENTITY` et la même règle `ctime` que `release_cleanup.py`
pour déterminer la dernière release sous `<support>/integration-releases`.
Aucune ligne de commande `ps` brute n'est restituée (G2) : seuls les champs bornés
(`pid`, `client`, `script`, `release`, `age_s`, chemin `.app` autorisé) sortent en JSON.

Compatible Python 3.9, stdlib uniquement hors `release_cleanup` et `app_paths`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys

from app_paths import state_directory
import release_cleanup

_MCP_RE = re.compile(
    r'/integration-releases/([0-9a-f]{64})/Contents/Resources/helpers/'
    r'(claude_mcp|expert_mcp|reprise_gh_mcp)\.py(?:\s|$)'
)
_ACTOR_RE = re.compile(r'--actor(?:=|\s+)([A-Za-z0-9._-]+)')
_CALLER_RE = re.compile(r'--caller-backend(?:=|\s+)([A-Za-z0-9._-]+)')
_APP_RE = re.compile(r'(/[^:\n]*?\.app)/Contents/')
_SERVICE_RUN_RE = re.compile(r'\breprise\s+service-run\s+([a-z0-9-]+)(?:\s|$)')
_METAAID_RE = re.compile(r'/metaaid/metaaid\.py(?:\s|$)')
_DISCLAIMER_RE = re.compile(r'/Contents/Helpers/disclaimer(?:\s|$)')

_ACTOR_TO_CLIENT = {
    'dsh': 'dsh',
    'dsh-desktop': 'dsh',
    'antigravity': 'antigravity',
    'claude-desktop': 'claude-desktop',
    'claude-code': 'claude-code',
    'codex': 'codex',
}

ALLOWED_APP_NAMES = frozenset((
    'DeepSeek Harness.app',
    'Antigravity.app',
    'ReClaude.app',
    'Claude.app',
    'ReChatGPT.app',
    'ChatGPT.app',
))

CLIENT_META = {
    'dsh': ('DeepSeek Harness', True),
    'antigravity': ('Antigravity', True),
    'claude-desktop': ('Claude Desktop / ReClaude', True),
    'claude-code': ('Claude Code (CLI)', False),
    'codex': ('Codex / ReChatGPT', True),
    'unknown': ('Autre client MCP', False),
}

ALLOWED_BUNDLE_IDS = {
    'dsh': frozenset(('com.deepseek.dsh',)),
    'antigravity': frozenset(('com.google.antigravity',)),
    'claude-desktop': frozenset(('com.anthropic.claudefordesktop.reprise', 'com.anthropic.claudefordesktop')),
    'codex': frozenset(('com.reprise.rechatgpt', 'com.openai.codex')),
}

_APP_TO_CLIENT = (
    ('DeepSeek Harness.app', 'dsh'),
    ('Antigravity.app', 'antigravity'),
    ('ReClaude.app', 'claude-desktop'),
    ('Claude.app', 'claude-desktop'),
    ('ReChatGPT.app', 'codex'),
    ('ChatGPT.app', 'codex'),
)


def _elapsed_seconds(value):
    days, _, clock = value.rpartition('-')
    seconds = 0
    for part in clock.split(':'):
        seconds = seconds * 60 + int(part)
    return int(days or 0) * 86400 + seconds


def list_processes(runner=subprocess.run):
    """[(pid, ppid, age_s, command)] ; lève ValueError si `ps` échoue."""
    done = runner(
        ['/bin/ps', '-axww', '-o', 'pid=,ppid=,etime=,command='],
        capture_output=True, text=True, errors='replace', timeout=15, env={'LC_ALL': 'C'},
    )
    rows = []
    for line in done.stdout.splitlines():
        parts = line.split(None, 3)
        if len(parts) != 4:
            continue
        try:
            pid, ppid, age = int(parts[0]), int(parts[1]), _elapsed_seconds(parts[2])
        except ValueError:
            continue
        rows.append((pid, ppid, age, parts[3]))
    if done.returncode or not rows:
        raise ValueError('Liste des processus indisponible.')
    return rows


def _outermost_allowed_app(command):
    # Prend la première app autorisée rencontrée (évite CodexCLI.app imbriquée dans ReChatGPT.app).
    for match in _APP_RE.finditer(command):
        candidate = match.group(1).strip()
        if Path(candidate).name in ALLOWED_APP_NAMES:
            return candidate
    return None


def _client_from_command(command):
    for name, client in _APP_TO_CLIENT:
        if ('/' + name + '/Contents/') in command:
            return client
    if '/claude.app/Contents/MacOS/claude' in command or re.search(r'(?:^|/)claude(?:\s|$)', command):
        return 'claude-code'
    if re.search(r'(?:^|/)codex(?:\s|$)', command):
        return 'codex'
    return None


def _default_app_roots():
    return (Path('/Applications').resolve(), (Path.home() / 'Applications').resolve())


def _read_bundle_id(app_path):
    plist_path = Path(app_path) / 'Contents' / 'Info.plist'
    try:
        with plist_path.open('rb') as handle:
            data = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    bundle_id = data.get('CFBundleIdentifier') if isinstance(data, dict) else None
    return bundle_id if isinstance(bundle_id, str) and bundle_id.strip() else None


def _validate_app_bundle(client_id, candidate, *, allowed_roots=None, bundle_reader=_read_bundle_id):
    """Valide qu'un bundle .app n'est pas un lien, vit sous /Applications ou ~/Applications et porte le bon CFBundleIdentifier."""
    allowed_ids = ALLOWED_BUNDLE_IDS.get(client_id)
    if not candidate or not allowed_ids:
        return None, None
    raw = Path(candidate)
    if raw.name not in ALLOWED_APP_NAMES or raw.is_symlink() or not raw.is_dir():
        return None, None
    try:
        resolved = raw.resolve(strict=True)
    except OSError:
        return None, None
    roots = allowed_roots if allowed_roots is not None else _default_app_roots()
    if resolved.parent not in roots or resolved.name not in ALLOWED_APP_NAMES:
        return None, None
    bundle_id = bundle_reader(resolved)
    if bundle_id not in allowed_ids:
        return None, None
    return str(resolved), bundle_id


def _resolve_client(pid, command, proc_map, *, allowed_roots=None, bundle_reader=_read_bundle_id):
    actor_match = _ACTOR_RE.search(command)
    caller_match = _CALLER_RE.search(command)
    explicit = None
    for match in (actor_match, caller_match):
        if match:
            mapped = _ACTOR_TO_CLIENT.get(match.group(1).lower())
            if mapped:
                explicit = mapped
                break

    inferred = None
    app_candidate = None
    # Remonter à partir du parent (ppid) : les flags --dsh-program / --antigravity-app
    # dans la ligne de commande du serveur MCP désignent des backends, pas l'appelant.
    current = proc_map[pid][0] if pid in proc_map else 0
    seen = set()
    for _ in range(10):
        if current <= 1 or current in seen or current not in proc_map:
            break
        seen.add(current)
        ppid, cmd = proc_map[current]
        if inferred is None:
            inferred = _client_from_command(cmd)
        if app_candidate is None:
            app_candidate = _outermost_allowed_app(cmd)
        if ppid <= 1 or ppid == current:
            break
        current = ppid

    client = explicit or inferred or 'unknown'
    app_path, bundle_id = None, None
    if app_candidate is not None and _client_from_command(app_candidate + '/Contents/') == client:
        app_path, bundle_id = _validate_app_bundle(
            client, app_candidate, allowed_roots=allowed_roots, bundle_reader=bundle_reader)
    if not CLIENT_META.get(client, ('', False))[1]:
        app_path, bundle_id = None, None
    return client, app_path, bundle_id


def latest_release_info(support):
    base = Path(support) / 'integration-releases'
    if base.is_symlink() or not base.is_dir():
        return None, 0
    releases = {
        p.name: p for p in base.iterdir()
        if p.is_dir() and not p.is_symlink() and release_cleanup.IDENTITY.fullmatch(p.name)
    }
    if not releases:
        return None, 0
    # Même règle ctime que release_cleanup._pass.
    latest = max(releases, key=lambda name: releases[name].stat().st_ctime)
    return latest, len(releases)


def inspect(root, state=None, *, proc_runner=list_processes, allowed_roots=None,
            bundle_reader=_read_bundle_id):
    """État lecture seule des clients MCP, services enfants et metaaid."""
    if state is None:
        state = state_directory(Path(root))
    support = Path(state).absolute().parent
    latest, disk_count = latest_release_info(support)
    rows = proc_runner()
    proc_map = {pid: (ppid, cmd) for pid, ppid, _, cmd in rows}

    grouped = {}
    child_services = []
    metaaid = None

    for pid, _, age, cmd in rows:
        if _DISCLAIMER_RE.search(cmd):
            continue
        service_match = _SERVICE_RUN_RE.search(cmd)
        if service_match:
            child_services.append({'name': service_match.group(1), 'pid': pid, 'age_s': age})
            continue
        if _METAAID_RE.search(cmd):
            metaaid = {'pid': pid, 'age_s': age, 'status': 'external'}
            continue
        mcp_match = _MCP_RE.search(cmd)
        if not mcp_match:
            continue
        release_id, script = mcp_match.group(1), mcp_match.group(2) + '.py'
        client_id, app_path, bundle_id = _resolve_client(
            pid, cmd, proc_map, allowed_roots=allowed_roots, bundle_reader=bundle_reader)
        bucket = grouped.setdefault(client_id, {
            'releases': set(),
            'pids': [],
            'scripts': set(),
            'oldest_age_s': age,
            'app_path': None,
            'bundle_id': None,
        })
        bucket['releases'].add(release_id)
        bucket['pids'].append(pid)
        bucket['scripts'].add(script)
        bucket['oldest_age_s'] = max(bucket['oldest_age_s'], age)
        if app_path and bucket['app_path'] is None:
            bucket['app_path'] = app_path
            bucket['bundle_id'] = bundle_id

    clients = []
    stale_count = 0
    unknown_count = 0
    for client_id in sorted(grouped):
        bucket = grouped[client_id]
        releases = sorted(bucket['releases'])
        name, reloadable = CLIENT_META.get(client_id, (client_id, False))
        if latest is None:
            status = 'unknown'
        elif len(releases) > 1:
            status = 'mixed'
        elif releases[0] == latest:
            status = 'up_to_date'
        else:
            status = 'stale'
        if status in ('stale', 'mixed'):
            stale_count += 1
        elif status == 'unknown':
            unknown_count += 1
        app_path = bucket['app_path']
        bundle_id = bucket['bundle_id']
        clients.append({
            'id': client_id,
            'name': name,
            'status': status,
            'releases': releases,
            'releases_short': [r[:8] for r in releases],
            'process_count': len(bucket['pids']),
            'pids': sorted(bucket['pids']),
            'scripts': sorted(bucket['scripts']),
            'oldest_age_s': bucket['oldest_age_s'],
            'reloadable': bool(reloadable and app_path and bundle_id),
            'app_path': app_path,
            'bundle_id': bundle_id,
        })

    child_services.sort(key=lambda item: (item['name'], item['pid']))
    return {
        'status': 'ok',
        'latest_release': latest,
        'latest_short': latest[:8] if latest else None,
        'releases_on_disk': disk_count,
        'clients': clients,
        'stale_count': stale_count,
        'unknown_count': unknown_count,
        'child_services': child_services,
        'metaaid': metaaid,
        'side_effects': 'none',
    }


def main(root, argv=()):
    if argv:
        print(json.dumps({'status': 'refused', 'message': 'Usage: reprise client-releases'}, ensure_ascii=False))
        return 2
    try:
        payload = inspect(root)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({'status': 'failed', 'message': str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(payload, ensure_ascii=False))
    return 0
