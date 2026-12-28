"""Sessions Claude Code lancées hors de Reprise (#690) : signalement seul, lecture seule.

Compare les journaux locaux de Claude Code (~/.claude/projects) au registre de
délégations (STATE/expert.sqlite). Une session est signalée si elle a été ouverte
par `claude -p` et qu'aucune délégation de Reprise ne la connaît.

- `claude -p` se reconnaît au champ `entrypoint: sdk-cli` du journal (vérifié avec
  Claude Code 2.1.357, y compris lancé depuis une autre session). Un terminal, un
  éditeur ou une application portent une autre valeur : jamais signalés. C'est
  l'ouverture qui compte, pas une reprise ultérieure par `--resume`.
- Le journal ne dit pas qui a lancé la commande : un `claude -p` tapé par
  l'opérateur, ou par l'un de ses scripts, est donc signalé aussi.
- Registre absent ou illisible : `sessions` vaut None (inconnu), personne n'est accusé.
- Métadonnées seules (G2) : identifiant, dossier, dates ; ni titre ni contenu.
"""
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import time

import sqlite_wal_kit

HEADLESS = 'sdk-cli'
MAX_AGE = 7 * 86400
MAX_FILES = 500
HEAD_BYTES = 1024 * 1024    # l'entrypoint figure dès le premier message
SETTLE_SECONDS = 15 * 60    # une délégation en cours n'a pas encore rendu son identifiant
AUTOREVIEW_PREFIX = 'reprise-autoreview-claude-'  # reprise_gh_autoreview : dossier jetable, hors registre
ROUTE_TABLES = ('claude_expert_routes', 'claude_worker_routes', 'expert_threads')


def _epoch(value):
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (AttributeError, TypeError, ValueError):
        return None


def read_head(path):
    """Métadonnées du premier message de la session, ou None si le début du journal n'en porte pas."""
    with open(path, 'rb') as stream:
        while stream.tell() < HEAD_BYTES:
            line = stream.readline(HEAD_BYTES)
            if not line:
                return None
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and isinstance(event.get('entrypoint'), str):
                cwd = event.get('cwd')
                return {'entrypoint': event['entrypoint'], 'cwd': cwd if isinstance(cwd, str) else '',
                        'started': _epoch(event.get('timestamp'))}
    return None


def registry(state):
    """(identifiants connus, tours détachés sans identifiant) ; None si le registre manque ou ne se lit pas."""
    try:
        with sqlite_wal_kit.connect_ro_wal_safe(Path(state) / 'expert.sqlite', timeout=2.0) as db:
            if db is None:
                return None
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'delegation_requests' not in tables:
                return None
            known, unresolved = set(), []
            for (raw,) in db.execute('SELECT result FROM delegation_requests WHERE result IS NOT NULL'):
                known.update(_identifiers(raw))
            if 'delegation_turns' in tables:
                known.update(row[0] for row in db.execute('SELECT thread_id FROM delegation_turns'))
            for table in ROUTE_TABLES:
                if table in tables:
                    known.update(row[0] for row in db.execute('SELECT id FROM %s' % table))
            if 'dsh_jobs' in tables and 'backend' in {row[1] for row in db.execute('PRAGMA table_info(dsh_jobs)')}:
                for scope, thread, raw, start, end in db.execute(
                        'SELECT scope,thread_id,result_json,started_at,deadline_at FROM dsh_jobs'
                        " WHERE backend='claude-code'"):
                    found = _identifiers(raw) | ({thread} if thread else set())
                    known.update(found)
                    if not found and start is not None and end is not None:
                        unresolved.append((scope, start, end))
            return known, unresolved
    except (OSError, sqlite3.Error, ValueError):
        return None


def _identifiers(raw):
    try:
        result = json.loads(raw)
    except (TypeError, ValueError):
        return set()
    if not isinstance(result, dict):
        return set()
    return {result[key] for key in ('thread_id', 'session_id') if isinstance(result.get(key), str)}


def _matches_lost_turn(head, unresolved):
    """Runner disparu avant de rendre l'identifiant : même dossier, même créneau, donc pas d'accusation."""
    return head['started'] is not None and any(
        start <= head['started'] <= end and os.path.realpath(scope) == os.path.realpath(head['cwd'])
        for scope, start, end in unresolved)


def scan(state, home=None, now=None):
    now = time.time() if now is None else now
    out = {'sessions': None, 'error': None, 'window_days': MAX_AGE // 86400}
    projects = Path(home or Path.home() / '.claude') / 'projects'
    known = registry(state)
    if known is None:
        return dict(out, error='Registre de délégations absent ou illisible : comparaison impossible.')
    known, unresolved = known
    recent, unreadable = [], 0
    for path in projects.glob('*/*.jsonl'):
        try:
            modified = path.stat().st_mtime
        except OSError:
            unreadable += 1
            continue
        if now - modified <= MAX_AGE:
            recent.append((modified, path))
    recent.sort(key=lambda item: item[0], reverse=True)
    errors = []
    if len(recent) > MAX_FILES:
        errors.append('Seules les %d sessions les plus récentes ont été comparées.' % MAX_FILES)
    sessions = []
    for modified, path in recent[:MAX_FILES]:
        if path.stem in known or now - modified < SETTLE_SECONDS:
            continue
        try:
            head = read_head(path)
        except OSError:
            unreadable += 1
            continue
        if (head is None or head['entrypoint'] != HEADLESS
                or Path(head['cwd']).name.startswith(AUTOREVIEW_PREFIX) or _matches_lost_turn(head, unresolved)):
            continue
        sessions.append({'id': path.stem, 'cwd': head['cwd'], 'started': head['started'], 'updated': modified,
                         'provider': 'Claude Code', 'label': 'Hors Reprise'})
    if unreadable:
        errors.append('%d journal(aux) Claude Code illisible(s).' % unreadable)
    return dict(out, sessions=sessions, error=' '.join(errors) or None)
