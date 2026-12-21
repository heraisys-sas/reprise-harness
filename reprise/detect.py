from app_paths import state_directory
from contextlib import closing
import datetime as dt
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time

# Ni Harness ni Claude Code ne journalisent d'échéance (Retry-After) pour une
# limite temporaire du fournisseur. Reprise retient donc une temporisation locale
# bornée, comptée depuis l'interruption pour rester identique d'un scan à l'autre :
# 300 s, soit un cycle du scheduler (POLL) et le milieu de la plage 60 s–10 min de
# l'issue #9. retry_source='local_backoff' la distingue d'une échéance fournisseur.
RATE_LIMIT_BACKOFF = 300

# Codex compresse ses anciens journaux en <rollout>.jsonl.zst alors que
# threads.rollout_path garde le .jsonl (#429) : décodage par le lecteur node
# existant (zlib.zstdDecompressSync, plafonds 32/64 Mio), jamais de devinette.
CODEX_DECODER = Path(__file__).with_name('dsh-session-read.cjs')
BUNDLED_NODE = Path('/Applications/DeepSeek Harness.app/Contents/Resources/runtime/primary-runtime/dependencies/node/bin/node')


def _node():
    return str(BUNDLED_NODE) if BUNDLED_NODE.is_file() else shutil.which('node')


def open_rollout(path, node=None):
    """(chemin réel, flux texte) d'un journal Codex, en clair ou compressé .zst."""
    plain = Path(path)
    try:
        return plain, plain.open(encoding='utf-8', errors='replace')
    except FileNotFoundError:
        packed = Path(str(plain) + '.zst')
        if not packed.exists():
            raise
    program = node or _node()
    if not program:
        raise OSError('Décodeur zstd indisponible (node introuvable)')
    try:
        out = subprocess.run([program, str(CODEX_DECODER), str(packed)], capture_output=True, timeout=30,
                             env={'PATH': '/usr/bin:/bin'}, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise OSError('Décodage du journal Codex trop long')
    if out.returncode:
        raise OSError('Décodage du journal Codex impossible : ' + out.stderr.decode('utf-8', 'replace')[:80])
    return packed, io.StringIO(out.stdout.decode('utf-8', 'replace'))


def rate_limited(label, interrupted_at):
    if not isinstance(interrupted_at, (int, float)):
        return {'state': 'rate_limited', 'label': label, 'retry_at': None}
    return {'state': 'rate_limited', 'label': f'{label} · nouvel essai local après {RATE_LIMIT_BACKOFF // 60} min',
            'retry_at': interrupted_at + RATE_LIMIT_BACKOFF, 'retry_source': 'local_backoff',
            'interrupted_at': interrupted_at}


def inspect(path, now=None, details=None):
    now = now or time.time()
    last = None
    rates = None
    measured_at = None
    last_stamp = None
    recognized = unknown = malformed = 0
    source, stream = open_rollout(path)
    with stream:
        for line in stream:
            try:
                record = json.loads(line)
            except ValueError:
                malformed += 1
                continue
            if not isinstance(record, dict):
                malformed += 1
                continue
            if record.get('type') != 'event_msg':
                if record.get('type') not in ('session_meta', 'turn_context', 'response_item', 'compacted',
                                              'token_usage_record', 'inter_agent_communication_metadata', 'world_state'):
                    unknown += 1
                continue
            payload = record.get('payload', {})
            if not isinstance(payload, dict):
                malformed += 1
                continue
            kind = payload.get('type')
            if kind in ('task_started', 'task_complete', 'turn_aborted', 'token_count',
                        'item_completed', 'thread_settings_applied', 'thread_goal_updated'):
                recognized += 1
            else:
                unknown += 1
            if kind in ('task_started', 'task_complete', 'turn_aborted'):
                last = payload
                last_stamp = record.get("timestamp")
            if kind == 'token_count' and payload.get('rate_limits'):
                rates = payload['rate_limits']
                measured_at = record.get('timestamp')
    if details is not None:
        details.update(coverage='unreadable' if malformed else 'unknown_format' if unknown or not recognized else 'recognized',
                       unknown_events=unknown, parse_errors=malformed)
        details.update(active=bool(last and last['type'] == 'task_started' and now - source.stat().st_mtime < 120), rates=rates, measured_at=measured_at)
    if last and last['type'] == 'task_complete' and isinstance(last.get('error'), dict):
        error = last['error']
        stamp = last.get('completed_at')
        if not isinstance(stamp, (int, float)) and last_stamp:
            stamp = dt.datetime.fromisoformat(last_stamp.replace('Z', '+00:00')).timestamp()
        if error.get('codex_error_info') == 'usage_limit_exceeded' and isinstance(stamp, (int, float)):
            resets = [(rates or {}).get(window) or {} for window in ('primary', 'secondary')]
            deadlines = [v['resets_at'] for v in resets if isinstance(v.get('resets_at'), (int, float)) and v.get('used_percent', 0) >= 100]
            return {'state': 'quota_confirmed', 'label': 'Quota atteint · reprise automatique',
                    'retry_at': max(deadlines) + 120 if deadlines else None,
                    'interrupted_at': stamp, 'turn_id': last.get('turn_id')}
        return {'state': 'failed', 'label': 'Exécution terminée avec une erreur', 'retry_at': None}
    if not last or last['type'] == 'task_complete':
        return None
    if last['type'] == 'turn_aborted':
        return {'state': 'stopped', 'label': 'Session interrompue', 'retry_at': None}
    started = last.get('started_at', now)
    if isinstance(started, str):
        started = dt.datetime.fromisoformat(started.replace('Z', '+00:00')).timestamp()
    if now - started < 900:
        return None
    resets = []
    for window in ('primary', 'secondary'):
        value = (rates or {}).get(window) or {}
        if value.get('used_percent', 0) >= 100 and value.get('resets_at', 0) > started:
            resets.append(value['resets_at'])
    if resets:
        return {'state': 'quota_candidate', 'label': 'Quota atteint · reprise à confirmer', 'retry_at': max(resets) + 120}
    return {'state': 'unfinished', 'label': 'Étape non clôturée · à vérifier', 'retry_at': None}


def codex_source(raw):
    if isinstance(raw, str):
        try:
            source = json.loads(raw)
        except ValueError:
            source = raw
    else:
        source = raw
    child = isinstance(source, dict) and 'subagent' in source
    parent = None
    if child and isinstance(source['subagent'], dict):
        spawn = source['subagent'].get('thread_spawn')
        if isinstance(spawn, dict):
            parent = spawn.get('parent_thread_id')
    return {'is_subagent': child, 'parent_session': parent,
            'automatic_resume_supported': isinstance(source, str) and source in ('cli', 'vscode', 'exec')}


def scan(home=None):
    home = Path(home or Path.home() / '.codex')
    state = home / 'state_5.sqlite'
    if not state.exists():
        return {'sessions': [], 'error': 'Les sessions Codex ne sont pas disponibles.'}
    result = []
    active = 0
    quota = None
    session_coverage = {}
    coverage = {'total': 0, 'recognized': 0, 'unknown_format': 0, 'unreadable': 0}
    try:
        with closing(sqlite3.connect(state.as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
            rows = db.execute('SELECT id,title,cwd,rollout_path,updated_at,source FROM threads WHERE archived=0 AND updated_at>? ORDER BY updated_at DESC LIMIT 100', (time.time() - 30 * 86400,)).fetchall()
        coverage['total'] = len(rows)
        for ident, title, cwd, path, updated, source in rows:
            try:
                details = {}
                status = inspect(path, details=details)
                active += int(details.get('active', False))
                stamp = details.get('measured_at')
                if details.get('rates') and stamp and (quota is None or stamp > quota['measured_at']):
                    quota = {'rates': details['rates'], 'measured_at': stamp, 'source': 'codex_rollout.token_count.rate_limits', 'evidence_scope': 'session', 'account_key': None, 'freshness': 'unverified'}
            except (OSError, ValueError, TypeError, AttributeError, KeyError):
                coverage['unreadable'] += 1
                session_coverage[ident] = 'unreadable'
                continue
            session_coverage[ident] = details.get('coverage', 'unknown_format')
            coverage[session_coverage[ident]] += 1
            if status:
                metadata = codex_source(source)
                if metadata['is_subagent'] and status['state'] == 'quota_confirmed':
                    status['label'] = 'Quota atteint · sous-agent géré par son parent'
                elif not metadata['automatic_resume_supported'] and status['state'] == 'quota_confirmed':
                    status['label'] = 'Quota atteint · mode de reprise à vérifier'
                result.append(dict(id=ident, title=title, cwd=cwd, updated=updated, **status, **metadata))
        degraded = coverage['unknown_format'] + coverage['unreadable']
        coverage['degraded'] = degraded
        return {'sessions': result, 'error': f'Couverture Codex dégradée : {degraded} journal(s) illisible(s) ou non reconnu(s).' if degraded else None,
                'active': None if degraded and not active else active, 'quota': quota, 'coverage': coverage,
                'session_coverage': session_coverage, 'scan_complete': True}
    except sqlite3.Error:
        return {'sessions': [], 'error': 'Le format des sessions Codex a changé ou est temporairement indisponible.'}


def harness_status(record, last=None, modified=None, now=None):
    now = now or time.time()
    if last and last.get('kind') == 'max-tokens':
        return {'state': 'output_limited', 'label': 'Limite de tokens de sortie · continuation Harness requise',
                'retry_at': None, 'interrupted_at': last.get('time', 0) / 1000 if isinstance(last.get('time'), (int, float)) else None,
                'interruption_seq': last.get('seq'), 'interruption_kind': 'max-tokens'}
    if last and last.get('kind') == 'aborted':
        return {'state': 'stopped', 'label': 'Session interrompue', 'retry_at': None}
    if last and last.get('kind') == 'error':
        code = last.get('code')
        if code in ('QUOTA', 'ACCOUNT_QUOTA'):
            return {'state': 'quota_candidate', 'label': 'Quota atteint · échéance indisponible', 'retry_at': None}
        if code == 'RATE_LIMIT':
            stamp = last.get('time')
            return rate_limited('Limite temporaire du fournisseur',
                                stamp / 1000 if isinstance(stamp, (int, float)) else modified)
        return {'state': 'failed', 'label': 'Exécution interrompue par une erreur', 'retry_at': None}
    rows = record.get('rows', {})
    boundary = rows.get('turnBoundary', {}).get('val', {})
    questions = rows.get('userQuestions', {}).get('val', {}).get('questions', {})
    if questions.get('active'):
        return {'state': 'needs_user', 'label': 'Réponse attendue', 'retry_at': None}
    if boundary.get('openTurnStartSeq') is not None and modified and now - modified >= 900:
        return {'state': 'unfinished', 'label': 'Étape non clôturée · à vérifier', 'retry_at': None}
    return None


def scan_harness(home=None):
    import shutil
    import subprocess
    home = Path(home or Path.home() / '.dsh')
    cache = home / 'storages/session_projcache/sessions'
    if not cache.is_dir():
        return {'sessions': [], 'error': 'Les sessions Harness ne sont pas disponibles.'}
    node = shutil.which('node')
    bundled = Path('/Applications/DeepSeek Harness.app/Contents/Resources/runtime/primary-runtime/dependencies/node/bin/node')
    if bundled.is_file():
        node = str(bundled)
    helper = Path(__file__).with_name('harness-events.cjs')
    logs = {}
    for path in (home / 'sessions').glob('*/*/session*.jsonl*'):
        if path.name.endswith(('.jsonl', '.jsonl.zstd')):
            previous = logs.get(path.parent.name)
            try:
                newer = (not previous) or path.stat().st_mtime > previous.stat().st_mtime
            except OSError:
                continue  # unreadable: skip, never re-probe
            if newer:
                logs[path.parent.name] = path
    archived = set()
    try:
        workspace = json.loads((home / 'storages/workspace.json').read_text())
        archived = set(workspace.get('global', {}).get('archivedSessionIds', []))
    except (OSError, ValueError):
        pass
    result = []
    unreadable = 0
    active = 0
    def _mtime(p):
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0
    for path in sorted(cache.glob('session-*.json'), key=_mtime, reverse=True)[:100]:
        try:
            if path.stem in archived or time.time() - path.stat().st_mtime > 30 * 86400:
                continue
        except OSError:
            unreadable += 1
            continue
        try:
            obj = json.loads(path.read_text())
            record = obj['record']
            last = None
            if node and path.stem in logs:
                output = subprocess.run([node, str(helper), str(logs[path.stem])], capture_output=True, text=True, timeout=5)
                if output.returncode == 0:
                    last = json.loads(output.stdout)
                else:
                    unreadable += 1
            elif path.stem in logs:
                unreadable += 1
            boundary = record.get('rows', {}).get('turnBoundary', {}).get('val', {})
            if boundary.get('openTurnStartSeq') is not None and time.time() - path.stat().st_mtime < 120 and (last is None or last.get('kind') == 'open'):
                active += 1
            status = harness_status(record, last, path.stat().st_mtime)
            if status:
                title = record.get('rows', {}).get('title', {}).get('val')
                result.append(dict(id=path.stem, title=title if isinstance(title, str) else 'Session Harness', cwd=record.get('identity', {}).get('cwd', ''), updated=path.stat().st_mtime, provider='Harness', **status))
        except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
            unreadable += 1
    return {'sessions': result, 'active': active, 'error': f'{unreadable} session(s) Harness n’ont pas pu être analysées complètement.' if unreadable else None}


def scan_all():
    import os
    from local_analysis import read_cache
    analysis = read_cache(state_directory(Path(__file__).parent))
    codex = scan()
    harness = scan_harness()
    claude = scan_claude()
    cowork = scan_cowork()
    autoclaw = scan_autoclaw()
    antigravity = scan_antigravity()
    agy_cli = scan_antigravity_cli()
    antigravity = {'sessions': antigravity['sessions'] + agy_cli['sessions'],
                   'active': None if antigravity['active'] is None and agy_cli['active'] is None
                   else (antigravity['active'] or 0) + (agy_cli['active'] or 0),
                   'error': ' '.join(e for e in (antigravity['error'], agy_cli['error']) if e) or None}
    for row in codex['sessions']:
        row['provider'] = 'Codex'
    errors = [r['error'] for r in (codex, harness, claude, cowork, autoclaw, antigravity) if r['error']]
    sessions = sorted(codex['sessions'] + harness['sessions'] + claude['sessions'] + autoclaw['sessions'] + antigravity['sessions'], key=lambda r: r['updated'], reverse=True)[:20]
    # Sujets on-device (#393) : joint subject/subject_source de l'index, jamais bloquant.
    try:
        from thread_subject import attach
        attach(state_directory(Path(__file__).parent), sessions)
    except Exception as exc:  # non bloquant, mais observable (type seul : aucun contenu privé)
        print('thread_subject attach failed: %s' % type(exc).__name__, file=sys.stderr)
    return {'sessions': sessions, 'error': ' '.join(errors) if errors else None, 'activity': {'Codex': codex.get('active'), 'Harness': harness.get('active'), 'Claude Code': claude.get('active'), 'Cowork': cowork.get('active'), 'AutoClaw': autoclaw.get('active'), 'Antigravity': antigravity.get('active')}, 'coverage': {'Codex': codex.get('coverage')}, 'codex_quota': codex.get('quota'), 'analysis': analysis}


# Antigravity (#480) : les refus quota 429 du language server sont rejoués dans le
# step_payload protobuf des conversations (~/.gemini/antigravity/conversations/*.db).
# Deux limites distinctes, chacune avec une échéance fournisseur « Resets in HhMmSs » :
# « Individual quota reached » (quota courte durée) et « 5-hour third-party usage
# limit reached » (fenêtre 5 h tierce, contournable par bascule Gemini). Le dernier
# timestamp d'un payload est un varint epoch seconds (field 1 du step proto).
AGY_QUOTA_PATTERNS = (
    # Palier gratuit AI Studio (clé agy, 19/12, #598) : 20 requêtes par jour et par modèle.
    (b'requests per day limit exceeded', "Quota gratuit AI Studio (requêtes par jour) · reprise à l'échéance annoncée"),
    (b'Individual quota reached', 'Quota Antigravity atteint · reprise à l\u2019échéance annoncée'),
    (b'5-hour third-party usage limit reached', 'Limite 5 h tierce Antigravity · reprise à l\u2019échéance (ou bascule Gemini)'),
)
AGY_RESETS_RE = re.compile(rb'Resets in (\d+)h(\d+)m(\d+)s')
# Google : « Please retry in 9h9m11s » ou RetryInfo « retryDelay: 32951s » (#598).
AGY_RETRY_IN_RE = re.compile(rb'Please retry in (?:(\d+)h)?(?:(\d+)m)?(?:(\d+)(?:\.\d+)?s)?')
AGY_RETRY_DELAY_RE = re.compile(rb'retryDelay\W{0,4}(\d+)s')
# Relance agy -r par Reprise (#598 lot 2) : délais après l'arrêt, au plus un par entrée et par 24 h.
AGY_RESUME_DELAYS = (600, 1800, 3600)
# agy CLI (#598) : même schéma sous ~/.gemini/antigravity-cli. Un modèle saturé
# (souvent gratuit) répond 503 UNAVAILABLE « high demand » sans échéance : le CLI
# retente seul (étapes « API error (attempt N) », ~5 min observées le 19/12) puis
# arrête le tour (« Agent execution terminated due to error »). step_type 14 =
# message utilisateur, 17 = message d'erreur ; status et error_details ne
# distinguent pas tentative et arrêt, d'où les marqueurs texte.
AGY_USER_STEP = 14
AGY_ERROR_STEP = 17
AGY_UNAVAILABLE_RE = re.compile(rb'Error 503\b|Status: UNAVAILABLE|experiencing high demand')
AGY_TERMINAL = b'Agent execution terminated due to error'
AGY_ATTEMPT_RE = re.compile(rb'API error \(attempt (\d+)\)')
# Au-delà, une série de tentatives sans arrêt ni suite n'est plus le backoff du CLI.
AGY_RETRY_ACTIVE = 600


def _varint(blob, index):
    value = shift = 0
    while index < len(blob):
        byte = blob[index]
        index += 1
        value |= (byte & 0x7f) << shift
        if not byte & 0x80:
            return value, index
        shift += 7
    return value, index


def _agy_step_timestamp(blob):
    """Dernier varint plausible en epoch seconds dans un step_payload protobuf."""
    for index in range(min(len(blob), 2000)):
        value, _ = _varint(blob, index)
        if 1_500_000_000 <= value < 2_000_000_000:
            return value
    return None


def agy_quota(blob, now=None):
    """(état, échéance epoch, libellé) si le payload porte un refus 429 Antigravity."""
    if not blob:
        return None
    now = now or time.time()
    # « Resets in » se compte depuis l'étape du refus, pas depuis le scan : sinon
    # un refus ancien paraît toujours à venir (#598).
    origin = _agy_step_timestamp(blob) or now
    for marker, label in AGY_QUOTA_PATTERNS:
        if marker in blob:
            match = AGY_RESETS_RE.search(blob)
            if match:
                hours, minutes, seconds = (int(part) for part in match.groups())
                return 'quota_confirmed', origin + hours * 3600 + minutes * 60 + seconds, label
            match = AGY_RETRY_IN_RE.search(blob)
            if match and any(match.groups()):
                hours, minutes, seconds = (int(part or 0) for part in match.groups())
                return 'quota_confirmed', origin + hours * 3600 + minutes * 60 + seconds, label
            match = AGY_RETRY_DELAY_RE.search(blob)
            if match:
                return 'quota_confirmed', origin + int(match.group(1)), label
            return 'quota_candidate', None, label + ' · échéance indisponible'
    return None


def agy_transient(steps):
    """Dernier épisode 503 d'une conversation, étapes du plus récent au plus ancien.

    steps : [(idx, step_type ou None, payload)]. Retourne (« terminal » ou
    « retrying », idx, timestamp, tentative) si la dernière étape pertinente est
    une erreur 503 ; None dès qu'un message utilisateur ou une étape de travail
    la suit (reprise manuelle ou conversation repartie)."""
    for idx, kind, payload in steps:
        payload = payload or b''
        if kind is not None and kind != AGY_ERROR_STEP:
            return None
        if not AGY_UNAVAILABLE_RE.search(payload):
            return None
        stamp = _agy_step_timestamp(payload)
        if AGY_TERMINAL in payload:
            return 'terminal', idx, stamp, None
        attempt = AGY_ATTEMPT_RE.search(payload)
        if attempt:
            return 'retrying', idx, stamp, int(attempt.group(1))
        return None
    return None


def agy_attached(base, conversation_id):
    """True si un client agy tient presence/<id>.lock (flock), None si inconnu.

    Le TUI agy garde ce verrou tant que la conversation est ouverte (vérifié le
    19/12, #598) ; un verrou partagé non bloquant aussitôt relâché le teste."""
    import fcntl
    path = Path(base) / 'presence' / (str(conversation_id) + '.lock')
    try:
        handle = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    except FileNotFoundError:
        return False
    except OSError:
        return None
    try:
        fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return None
    else:
        fcntl.flock(handle, fcntl.LOCK_UN)
        return False
    finally:
        os.close(handle)


def _agy_transient_entry(base, transient, source, attached, now):
    kind, idx, stamp, attempt = transient
    where = 'agy CLI' if source == 'antigravity-cli' else 'Antigravity'
    stamp = float(stamp) if stamp else base['updated']
    extra = {'interrupted_at': stamp, 'interrupted_step': idx}
    if kind == 'retrying' and now - stamp < AGY_RETRY_ACTIVE:
        return {**base, 'state': 'active', 'label': f'{where} : modèle saturé (503), nouvel essai automatique (tentative {attempt})',
                'retry_at': None}, True
    if kind == 'retrying' and attached is not False:
        return {**base, **extra, 'state': 'unfinished', 'retry_at': None,
                'label': f'{where} : tentatives 503 sans suite, session encore ouverte · à vérifier'}, False
    reason = 'tour arrêté' if kind == 'terminal' else 'tentatives interrompues'
    # Échéance : premier délai de la relance agy -r par Reprise (#598 lot 2), pas un backoff local générique.
    entry = {**base, 'state': 'rate_limited', 'label': f'{where} : modèle saturé (503 high demand), {reason}',
             'retry_at': stamp + AGY_RESUME_DELAYS[0], 'retry_source': 'local_backoff',
             'interrupted_at': stamp, 'interrupted_step': idx}
    if source != 'antigravity-cli':
        entry['label'] += ' · relancer depuis Antigravity'
    elif attached:
        entry['label'] += ' · session ouverte dans le Terminal : relancer depuis agy'
    else:
        entry['label'] += ' · relance automatique par Reprise (agy -r, au plus %d par 24 h)' % len(AGY_RESUME_DELAYS)
    return entry, False


def agy_session(summary, blob, now=None, transient=None, source='antigravity-app', attached=None, quota=None):
    """Classe une conversation Antigravity : 503 récent > refus 429 > silencieuse > active."""
    now = now or time.time()
    updated = _agy_step_timestamp(blob) if blob else None
    status = summary.get('status') or ''
    title = summary.get('title') or ('Sous-agent %s' % summary['agent_name'] if summary.get('agent_name') else 'Conversation Antigravity')
    cwd = ''
    try:
        uris = json.loads(summary.get('workspace_uris') or '[]')
        if uris and isinstance(uris[0], str) and uris[0].startswith('file://'):
            cwd = uris[0][7:]
    except ValueError:
        pass
    base = dict(id=summary.get('conversation_id', ''), title=title, cwd=cwd, provider='Antigravity',
                updated=float(updated) if updated else None, parent=summary.get('parent_conversation_id') or None,
                source=source, attached=attached)
    if not isinstance(base['updated'], float):
        base['updated'] = now
    if transient:
        return _agy_transient_entry(base, transient, source, attached, now)
    if quota is None and blob:
        quota = agy_quota(blob, now=now)
    if quota:
        state, retry_at, label = quota
        retry_source = 'provider' if retry_at is not None else 'unknown'
        return {**base, 'state': state, 'label': label, 'retry_at': retry_at, 'retry_source': retry_source,
                'interrupted_at': base['updated']}, False
    # statut IDLE sans refus récent : active si le dernier step est très récent, sinon rien à signaler
    if status.endswith('_IDLE') and now - base['updated'] < 120:
        return {**base, 'state': 'active', 'label': 'Activité récente', 'retry_at': None}, True
    return None, False


def _agy_steps(db):
    """Dernières étapes (idx, step_type, payload) ; step_type absent des anciens schémas."""
    try:
        return db.execute('SELECT idx, step_type, step_payload FROM steps ORDER BY idx DESC LIMIT 120').fetchall()
    except sqlite3.OperationalError as error:
        if 'step_type' not in str(error):
            raise
        return [(idx, None, payload) for idx, payload in
                db.execute('SELECT idx, step_payload FROM steps ORDER BY idx DESC LIMIT 120')]


def scan_antigravity_cli(home=None, now=None):
    """Conversations du CLI agy (~/.gemini/antigravity-cli, même schéma, #598)."""
    return scan_antigravity(home=home or Path.home() / '.gemini/antigravity-cli', now=now, source='antigravity-cli')


def scan_antigravity(home=None, now=None, source='antigravity-app'):
    """Lit les conversations Antigravity (lecture seule) : refus quota 429, 503 et activité."""
    base = Path(home or Path.home() / '.gemini/antigravity')
    summaries = base / 'conversation_summaries.db'
    if not summaries.is_file():
        return {'sessions': [], 'active': None, 'error': None}
    ref_now = now if now is not None else time.time()
    cutoff = ref_now - 30 * 86400
    try:
        with closing(sqlite3.connect(summaries.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            meta = {row[0]: dict(zip(('conversation_id', 'title', 'status', 'workspace_uris', 'agent_name', 'parent_conversation_id'), row))
                    for row in db.execute('SELECT conversation_id, title, status, workspace_uris, agent_name, parent_conversation_id FROM conversation_summaries')}
    except sqlite3.Error:
        return {'sessions': [], 'active': None, 'error': 'Index Antigravity illisible.'}
    candidates = []
    for path in (base / 'conversations').glob('*.db'):
        if path.stem not in meta:
            continue
        try:
            mtime = path.stat().st_mtime
            wal = path.with_name(path.name + '-wal')
            if wal.is_file():
                mtime = max(mtime, wal.stat().st_mtime)
        except OSError:
            continue
        if mtime >= cutoff:
            candidates.append((mtime, path))
    candidates.sort(key=lambda item: item[0], reverse=True)
    sessions = []
    active = 0
    unreadable = 0
    for _mtime, path in candidates[:100]:
        summary = meta[path.stem]
        blob = None
        found_quota = None
        try:
            with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                steps = _agy_steps(db)
        except sqlite3.Error:
            unreadable += 1
            continue
        for _, kind, payload in steps:
            if kind == AGY_USER_STEP:
                break
            if blob is None and payload:
                blob = payload
            if payload and (kind is None or kind == AGY_ERROR_STEP):
                found_quota = agy_quota(payload, now=now)
                if found_quota:
                    blob = payload
                    break
        transient = agy_transient(steps)
        attached = agy_attached(base, path.stem) if source == 'antigravity-cli' else None
        entry, is_active = agy_session(summary, blob, now=now, transient=transient,
                                       source=source, attached=attached, quota=found_quota or False)
        if entry:
            sessions.append(entry)
        active += 1 if is_active else 0
    return {'sessions': sessions, 'active': active,
            'error': f'{unreadable} conversation(s) Antigravity illisible(s).' if unreadable else None}


def inspect_claude(path, now=None):
    now = now or time.time()
    last = None
    title = 'Session Claude Code'
    cwd = ''
    with Path(path).open() as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get('isSidechain'):
                continue
            kind = event.get('type')
            cwd = event.get('cwd', cwd)
            if kind in ('custom-title', 'ai-title'):
                title = event.get('customTitle', event.get('aiTitle', title))
            if kind in ('user', 'assistant') or (kind == 'system' and event.get('subtype') in ('api_error', 'error')):
                last = event
    modified = Path(path).stat().st_mtime
    if not last:
        return {'active': False, 'session': None}
    status = None
    error = last.get('error') or {}
    code = error.get('type') if isinstance(error, dict) else None
    # Format réel (Claude Code 2.1.x, #15) : error est une chaîne ('rate_limit')
    # et le type d'API est porté par apiErrorType ('rate_limit_error').
    if code is None and isinstance(last.get('apiErrorType'), str):
        code = last['apiErrorType']
    if code is None and isinstance(error, str):
        code = {'rate_limit': 'rate_limit_error', 'overloaded': 'overloaded_error'}.get(error, error)
    if last.get('type') == 'system' or last.get('isApiErrorMessage'):
        # rate_limit_error (429) et overloaded_error (529) : erreurs temporaires de l'API Anthropic.
        if code in ('rate_limit_error', 'overloaded_error'):
            try:
                stamp = dt.datetime.fromisoformat(last['timestamp'].replace('Z', '+00:00')).timestamp()
            except (KeyError, AttributeError, ValueError):
                stamp = modified
            status = rate_limited('Limite fournisseur détectée', stamp)
            # #9/#15 : un 429 d'abonnement porte quotaLimits.resetsAt (epoch en
            # secondes) : c'est l'échéance du fournisseur, pas un backoff local.
            from claude_code_quota import refusal_from_record
            refusal = refusal_from_record(last)
            if refusal and isinstance(stamp, (int, float)) and refusal['resets_at'] > stamp:
                when = dt.datetime.fromtimestamp(refusal['resets_at']).strftime('%H:%M')
                status = {'state': 'rate_limited', 'label': f'Limite d’usage Claude atteinte · réinitialisation annoncée à {when}',
                          'retry_at': refusal['resets_at'], 'retry_source': 'provider', 'interrupted_at': stamp,
                          'rate_limit_type': refusal['rate_limit_type']}
        else:
            status = {'state': 'failed', 'label': 'Erreur enregistrée · à vérifier', 'retry_at': None}
    stop = last.get('message', {}).get('stop_reason')
    pending = last.get('type') == 'user' or (last.get('type') == 'assistant' and stop not in ('end_turn', 'stop_sequence', 'max_tokens'))
    active = pending and status is None and now - modified < 120
    if pending and status is None and now - modified >= 900:
        status = {'state': 'unfinished', 'label': 'Échange non clôturé · à vérifier', 'retry_at': None}
    session = dict(id=Path(path).stem, title=title, cwd=cwd, updated=modified, provider='Claude Code', **status) if status else None
    return {'active': active, 'session': session}


def scan_claude(home=None):
    home = Path(home or Path.home() / '.claude')
    projects = home / 'projects'
    if not projects.is_dir():
        return {'sessions': [], 'active': None, 'error': None}
    rows = []
    active = 0
    failed = 0
    def _mtime(p):
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0  # a protected/unreadable file sorts last and is skipped below
    for path in sorted(projects.glob('*/*.jsonl'), key=_mtime, reverse=True)[:100]:
        try:
            if time.time() - path.stat().st_mtime > 30 * 86400:
                continue
        except OSError:
            failed += 1  # unreadable (e.g. TCC-protected): skip, never re-probe
            continue
        try:
            if path.stat().st_size > 64 * 1024 * 1024:
                failed += 1
                continue
            value = inspect_claude(path)
            active += int(value['active'])
            if value['session']:
                rows.append(value['session'])
        except (OSError, ValueError, TypeError, AttributeError):
            failed += 1
    return {'sessions': rows, 'active': active, 'error': f'{failed} session(s) Claude Code illisible(s).' if failed else None}


def cowork_active(record, now=None):
    now = time.time() if now is None else now
    if record.get('isArchived') or record.get('isAgentCompleted') is True:
        return False
    stamp = record.get('lastActivityAt')
    if not isinstance(stamp, (int, float)) or isinstance(stamp, bool):
        return False
    age = now - stamp / 1000
    return 0 <= age < 120


def scan_cowork(home=None):
    home = Path(home or Path.home() / 'Library/Application Support/Claude')
    directory = home / 'local-agent-mode-sessions'
    if not directory.is_dir():
        return {'active': None, 'error': None}
    sessions = {}
    failed = 0
    for path in directory.glob('*/*/local_*.json'):
        try:
            if path.stat().st_size > 2 * 1024 * 1024:
                failed += 1
                continue
            record = json.loads(path.read_text())
            ident = record.get('sessionId')
            if not isinstance(ident, str):
                continue
            active = cowork_active(record)
            sessions[ident] = sessions.get(ident, False) or active
        except (OSError, ValueError, TypeError, AttributeError):
            failed += 1
    return {'active': sum(sessions.values()), 'error': f'{failed} métadonnée(s) Cowork illisible(s).' if failed else None}


# AutoClaw (#483) : les refus quota du gateway OpenClaw embarqué sont rejoués dans le
# journal de session (~/.openclaw-autoclaw/agents/*/sessions/<sid>.jsonl), champ
# errorMessage des messages assistant en échec : « 402 status code (no body) » = crédit
# épuisé (wallet vide, pas d'échéance fournisseur — reprise non programmable), « 403
# <autoclaw-403-response>… » = pay-view 810002 (forte demande) ou Forbidden. Les 400
# « no body » se produisent aussi sur les polls heartbeat, exclus du classement quota.
AUTOCLAW_SESSION_FILE_MAX = 64 * 1024 * 1024
AUTOCLAW_HEARTBEAT_MARKERS = ('heartbeat poll',)
AUTOCLAW_REFUSAL_RE = re.compile(r'^(402|403)\b')


def autoclaw_quota(session_path, now=None):
    """(état, échéance epoch, libellé, timestamp refus) si le journal de session porte un refus 402/403 ayant suivi une vraie requête utilisateur.

    Le dernier message utilisateur non heartbeat avant chaque refus détermine si le
    refus répond à une demande réelle (heartbeat = sonde automatique, pas un quota
    subi par l'opérateur). Échéance : aucune côté fournisseur pour un 402 crédit.
    """
    path = Path(session_path)
    try:
        if path.stat().st_size > AUTOCLAW_SESSION_FILE_MAX:
            return None
    except OSError:
        return None
    refusal = None
    real_request_seen = False
    try:
        with path.open(errors='replace') as stream:
            for line in stream:
                if 'errorMessage' not in line and 'role' not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                message = event.get('message')
                if not isinstance(message, dict):
                    continue
                if message.get('role') == 'user':
                    content = message.get('content')
                    text = content if isinstance(content, str) else json.dumps(content, default=str) if content is not None else ''
                    if not any(marker in text for marker in AUTOCLAW_HEARTBEAT_MARKERS):
                        real_request_seen = True
                    continue
                error = message.get('errorMessage')
                if isinstance(error, str) and AUTOCLAW_REFUSAL_RE.match(error):
                    stamp = event.get('timestamp')
                    if isinstance(stamp, str):
                        try:
                            from datetime import datetime, timezone
                            stamp = datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp()
                        except ValueError:
                            stamp = None
                    if isinstance(stamp, (int, float)):
                        refusal = (stamp, error)
    except OSError:
        return None
    if refusal is None or not real_request_seen:
        return None
    stamp, error = refusal
    if error.startswith('402'):
        return 'quota_confirmed', None, 'Crédits AutoClaw épuisés · rechargement requis', stamp
    if 'pay-view' in error or 'high demand' in error:
        return 'quota_candidate', None, 'AutoClaw en forte demande (pay-view) · à retenter', stamp
    return 'quota_candidate', None, 'Refus 403 AutoClaw · à vérifier', stamp


def autoclaw_session(record, now=None, quota=None):
    import math
    now = time.time() if now is None else now
    stamp = record.get('updatedAt', record.get('lastInteractionAt'))
    if not isinstance(stamp, (int, float)) or isinstance(stamp, bool) or not math.isfinite(stamp):
        return None
    updated = stamp / 1000
    age = now - updated
    if age < 0 or age > 30 * 86400:
        return None
    status = record.get('status')
    stopped = bool(record.get('autoclawUserStoppedAt')) or status == 'killed'
    active = status == 'running' and age < 120 and not stopped and not record.get('endedAt')
    state = None
    if stopped:
        state = ('stopped', 'Arrêt volontaire ou session arrêtée')
    elif status == 'failed':
        state = ('failed', 'Exécution en échec · à vérifier')
        if quota:
            state = (quota[0], quota[2])
    elif status == 'running' and age >= 900:
        state = ('unfinished', 'Exécution déclarée active mais silencieuse · à vérifier')
    summary = None
    if state or active:
        summary = dict(id=record.get('sessionId', ''), title='Session AutoClaw', provider='AutoClaw', updated=updated, cwd='', state=state[0] if state else 'active', label=state[1] if state else 'Activité récente', retry_at=None)
        if quota:
            summary['retry_source'] = 'unknown'
            summary['interrupted_at'] = quota[3]
        for source, target in [('totalTokens', 'tokens'), ('estimatedCostUsd', 'cost_usd')]:
            value = record.get(source)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
                summary[target] = value
        for source in ('modelProvider', 'model'):
            if isinstance(record.get(source), str):
                summary[source] = record[source]
    return {'active': active, 'summary': summary}


# #612 : solde de crédits AutoClaw lu passivement dans le journal compat de
# l'app (lignes « [IPC] Wallet v2 raw response »), écrites par AutoClaw à
# chaque lecture de son portefeuille. Aucun jeton ni identifiant n'est lu ;
# l'API du portefeuille n'est jamais appelée (choix d'agent, à valider).
AUTOCLAW_COMPAT_LOGS = ('autoclaw-compat.log', 'autoclaw-compat_old.log')
AUTOCLAW_WALLET_MARKER = '[IPC] Wallet v2 raw response:'
AUTOCLAW_COMPAT_TAIL = 4 * 1024 * 1024
AUTOCLAW_CREDITS_LABEL = 'AutoClaw · journal du portefeuille'


def _autoclaw_wallet(line):
    if AUTOCLAW_WALLET_MARKER not in line:
        return None
    try:
        event = json.loads(line)
        message = event.get('message') if isinstance(event, dict) else None
        if not isinstance(message, str) or AUTOCLAW_WALLET_MARKER not in message:
            return None
        payload = json.loads(message.split(AUTOCLAW_WALLET_MARKER, 1)[1])
    except (ValueError, AttributeError):
        return None
    data = payload.get('data') if isinstance(payload, dict) and payload.get('code') == 0 else None
    total = data.get('total_balance') if isinstance(data, dict) else None
    if not isinstance(total, int) or isinstance(total, bool) or total < 0:
        return None
    stamp = payload.get('time')
    fetched = stamp / 1000 if isinstance(stamp, (int, float)) and not isinstance(stamp, bool) and stamp > 1e11 else None
    if fetched is None and isinstance(event.get('ts'), str):
        try:
            fetched = dt.datetime.fromisoformat(event['ts'].replace('Z', '+00:00')).timestamp()
        except ValueError:
            fetched = None
    if fetched is None:
        return None
    wallets = []
    for wallet in data.get('wallets') or []:
        if not isinstance(wallet, dict):
            continue
        balance = wallet.get('balance')
        if isinstance(balance, int) and not isinstance(balance, bool):
            wallets.append({'type': str(wallet.get('public_wallet_type') or ''),
                            'name': str(wallet.get('display_name') or wallet.get('public_wallet_type') or ''),
                            'balance': balance})
    return {'fetched_at': fetched, 'total_balance': total, 'wallets': wallets}


def autoclaw_credits(home=None, now=None):
    """Dernier solde AutoClaw relevé dans le journal compat ({} sans relevé)."""
    now = time.time() if now is None else now
    logs = Path(home or Path.home() / '.openclaw-autoclaw') / 'logs'
    for name in AUTOCLAW_COMPAT_LOGS:
        path = logs / name
        try:
            with path.open('rb') as stream:
                size = stream.seek(0, os.SEEK_END)
                stream.seek(max(0, size - AUTOCLAW_COMPAT_TAIL))
                lines = stream.read().decode('utf-8', 'replace').splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            found = _autoclaw_wallet(line)
            if found:
                return dict(found, source_label=AUTOCLAW_CREDITS_LABEL, age_seconds=max(0.0, now - found['fetched_at']))
    return {}


def scan_autoclaw(home=None):
    home = Path(home or Path.home() / '.openclaw-autoclaw')
    if not (home / 'agents').is_dir():
        return {'sessions': [], 'active': None, 'error': None}
    entries = {}
    errors = 0
    for path in (home / 'agents').glob('*/sessions/sessions.json'):
        try:
            if path.stat().st_size > 32 * 1024 * 1024:
                errors += 1
                continue
            index = json.loads(path.read_text())
            agent_dir = path.parent
            for record in index.values():
                ident = record.get('sessionId')
                if not isinstance(ident, str) or not ident:
                    continue
                stamp = record.get('updatedAt', record.get('lastInteractionAt', 0))
                age = (time.time() - (stamp / 1000.0 if stamp > 1e11 else stamp)) if isinstance(stamp, (int, float)) else 0
                quota = autoclaw_quota(agent_dir / f'{ident}.jsonl') if (
                    record.get('status') == 'failed' and 0 <= age <= 30 * 86400) else None
                result = autoclaw_session(record, quota=quota)
                if result:
                    old = entries.get(ident)
                    if old is None or stamp > old[0]:
                        entries[ident] = (stamp, result)
        except (OSError, ValueError, TypeError, AttributeError):
            errors += 1
    return {'sessions': [v['summary'] for _, v in entries.values() if v['summary']], 'active': sum(v['active'] for _, v in entries.values()), 'error': f'{errors} index AutoClaw indisponible(s).' if errors else None}
