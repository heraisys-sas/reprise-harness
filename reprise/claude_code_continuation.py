"""Relance automatique des sessions Claude Code refusées par un quota à échéance annoncée (#575).

Une session Claude Code dont le dernier événement est un refus 429 d'abonnement portant
`quotaLimits.resetsAt` (detect.scan_claude : state 'rate_limited', retry_source 'provider')
est reprise sans terminal par `claude --resume <session> --permission-mode dontAsk -p <consigne>`.

Bornes (décision coordinateur, plan v2 #575) :
- opt-in explicite : `claude_code_resume_enabled` faux par défaut ;
- relance à l'échéance + 5 min ; une échéance dépassée de plus de 6 h n'est jamais relancée ;
- au plus 2 lancements par session et par 24 h ; une issue incertaine n'est jamais rejouée ;
- jamais --dangerously-skip-permissions, jamais de contenu du transcript dans la consigne ;
- connexion abonnement native exigée (claude.ai + firstParty) ; extra usage actif => report ;
- session possiblement ouverte (processus claude, présence indéterminée, .jsonl modifié depuis
  l'interruption) => report prudent, jamais de relance ;
- journal : métadonnées seules (G2), jamais le corps des réponses ni des outils.

Table propre (claude_code_continuations) : scheduler.reconcile (Codex) ne la lit pas.
"""
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import time
import uuid

import claude_code_quota
import claude_expert
import detect
import scheduler

DELAY = 300                 # grâce après l'échéance annoncée
MAX_AGE = 6 * 3600          # au-delà de due, l'opérateur reprend lui-même
MAX_PER_DAY = 2
DAY = 86400
RECHECK = 600
TIMEOUT = 600
WRITE_GRACE = 30            # écriture du .jsonl tolérée juste après l'événement d'interruption
OUTPUT_MAX = 1024 * 1024
ENV_KEEP = ('HOME', 'USER', 'LOGNAME', 'PATH', 'TMPDIR', 'LANG', 'LC_ALL', 'SSL_CERT_FILE', 'SSL_CERT_DIR')
LAUNCHED = ('running', 'done', 'failed', 'uncertain')
PROMPT = ("Ton tour précédent a été refusé par une limite d'usage du fournisseur, désormais échue. "
          "Reprends là où tu t'étais arrêté : vérifie d'abord les derniers échanges et ce qui est "
          "déjà fait, puis poursuis la tâche. Si elle est terminée ou attend une réponse humaine, arrête-toi.")
QUOTA_MARKERS = ('usage limit', 'rate limit', 'limit reached', 'quota', 'resets')
SCHEMA = ('CREATE TABLE IF NOT EXISTS claude_code_continuations ('
          'event_key TEXT PRIMARY KEY, session_id TEXT NOT NULL, interrupted_at REAL NOT NULL, '
          'retry_at REAL NOT NULL, cwd TEXT NOT NULL, due REAL NOT NULL, status TEXT NOT NULL, '
          'created REAL NOT NULL, updated REAL NOT NULL, started_at REAL, reason TEXT)')


def setup(db):
    db.execute(SCHEMA)
    db.commit()


def enabled(db):
    """Mode automatique global ET interrupteur propre, faux par défaut (opt-in)."""
    return scheduler.enabled(db) and scheduler.get(db, 'claude_code_resume_enabled', False) is True


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def continuation_environment():
    """Liste blanche stricte : aucune variable ANTHROPIC_* / CLAUDE_CODE_*, ni plafond de tours."""
    return {key: os.environ[key] for key in ENV_KEEP if key in os.environ}


def canonical_id(value):
    if not isinstance(value, str) or value.startswith('-'):
        return None
    try:
        return value if str(uuid.UUID(value)) == value else None
    except ValueError:
        return None


def valid_cwd(value, home=None):
    if not isinstance(value, str) or not value or value.startswith('-') or not Path(value).is_absolute():
        return False
    try:
        path = Path(value).resolve(strict=True)
        return (path.is_dir() and path != Path('/')
                and path != Path(home or Path.home()).resolve())
    except (OSError, RuntimeError):
        return False


def eligible(row, now, home=None):
    """True si la ligne scan_claude est un refus quota à échéance fournisseur relançable."""
    if row.get('provider') != 'Claude Code' or row.get('state') != 'rate_limited':
        return False
    if row.get('retry_source') != 'provider' or row.get('is_subagent'):
        return False
    retry_at, at = row.get('retry_at'), row.get('interrupted_at')
    if not _number(retry_at) or not _number(at) or retry_at <= at:
        return False
    if canonical_id(row.get('id')) is None or not valid_cwd(row.get('cwd'), home):
        return False
    return now - (retry_at + DELAY) <= MAX_AGE


def event_key(row):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'reprise:claude-code:%s:%r:%r' % (
        row['id'], float(row['interrupted_at']), float(row['retry_at']))))


def launches(db, session_id, now):
    marks = ','.join('?' * len(LAUNCHED))
    return db.execute('SELECT COUNT(*) FROM claude_code_continuations WHERE session_id=? AND status IN (%s) '
                      'AND started_at>=?' % marks, (session_id, *LAUNCHED, now - DAY)).fetchone()[0]


def reconcile(db, scan, now, home=None):
    """Crée les événements relançables ; périme ceux dont l'interruption n'est plus la dernière étape.

    Une lecture en erreur (scan['error']) ne supersede rien : l'absence d'une session n'est pas prouvée.
    """
    rows = {}
    for row in scan.get('sessions', []):
        if eligible(row, now, home):
            rows[row['id']] = (row, event_key(row))
    created = []
    with db:
        db.execute('BEGIN IMMEDIATE')
        if not scan.get('error'):
            for key, session in db.execute("SELECT event_key, session_id FROM claude_code_continuations "
                                           "WHERE status='scheduled'").fetchall():
                current = rows.get(session)
                if current is None or current[1] != key:
                    db.execute("UPDATE claude_code_continuations SET status='superseded', updated=? "
                               "WHERE event_key=?", (now, key))
        for session, (row, key) in rows.items():
            if db.execute('SELECT 1 FROM claude_code_continuations WHERE event_key=?', (key,)).fetchone():
                continue
            if launches(db, session, now) >= MAX_PER_DAY:
                status, reason = 'expired', 'au plus %d relances par 24 h' % MAX_PER_DAY
            else:
                status, reason = 'scheduled', None
            due = float(row['retry_at']) + DELAY
            db.execute('INSERT INTO claude_code_continuations VALUES (?,?,?,?,?,?,?,?,?,NULL,?)',
                       (key, session, float(row['interrupted_at']), float(row['retry_at']), row['cwd'],
                        due, status, now, now, reason))
            created.append({'session': session, 'status': status, 'due': due})
    return created


def _defer(db, key, now, reason):
    with db:
        db.execute("UPDATE claude_code_continuations SET due=?, updated=?, reason=? "
                   "WHERE event_key=? AND status='scheduled'", (now + RECHECK, now, reason, key))


def _finish(db, key, now, status, reason):
    with db:
        db.execute('UPDATE claude_code_continuations SET status=?, updated=?, reason=? WHERE event_key=?',
                   (status, now, reason, key))


def transcript(session_id, projects=None):
    """Chemin du .jsonl de la session, ou None."""
    base = Path(projects or claude_code_quota.CLAUDE_PROJECTS)
    try:
        found = sorted(base.glob('*/%s.jsonl' % session_id))
    except OSError:
        return None
    return found[0] if len(found) == 1 else None


def transcript_quiet(session_id, interrupted_at, projects=None):
    """(True, None) si le .jsonl n'a pas été modifié depuis l'interruption, sinon (False, motif)."""
    path = transcript(session_id, projects)
    if path is None:
        return False, 'transcript de session introuvable ou ambigu'
    try:
        modified = path.stat().st_mtime
    except OSError:
        return False, 'transcript de session illisible'
    if modified > interrupted_at + WRITE_GRACE:
        return False, 'transcript modifié depuis l\'interruption (session reprise ou ouverte)'
    return True, None


def attached(session_id, cwd):
    """True si un processus claude tient la session, False si aucun, None si indéterminé.

    Heuristique (pas de verrou de présence côté Claude Code) : argv contenant l'identifiant, ou
    processus `claude` dont le répertoire courant est celui de la session."""
    try:
        listing = subprocess.run(['ps', '-axo', 'pid=,command='], capture_output=True, text=True,
                                 timeout=5, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    pids = []
    for line in listing.splitlines():
        pid, _, command = line.strip().partition(' ')
        command = command.strip()
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        if session_id in command:
            return True
        words = command.split()
        if words and Path(words[0]).name == 'claude':
            pids.append(pid)
    if not pids:
        return False
    try:
        out = subprocess.run(['lsof', '-a', '-d', 'cwd', '-Fn', '-p', ','.join(pids)], capture_output=True,
                             text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    target = str(Path(cwd).resolve())
    for line in out.splitlines():
        if line.startswith('n') and line[1:] == target:
            return True
    return False


def overage_active(document):
    """True si le cache d'usage de Claude Code déclare explicitement l'extra usage actif."""
    cache = document.get('cachedUsageUtilization') if isinstance(document, dict) else None
    usage = cache.get('utilization') if isinstance(cache, dict) else None
    extra = usage.get('extra_usage') if isinstance(usage, dict) else None
    return isinstance(extra, dict) and extra.get('is_enabled') is True


def billing_check(path=None):
    """None si admis ; sinon motif 'billing_unverified'. Absence d'information = admis (non explicite)."""
    status, document = claude_code_quota.read_json(path or claude_code_quota.CLAUDE_JSON)
    if status == 'readable' and overage_active(document):
        return 'billing_unverified : extra usage actif dans le cache quota Claude Code'
    return None


def execute(argv, env, cwd, log, timeout=TIMEOUT):
    """Lance claude ; ('done' | 'failed' | 'uncertain', motif). Seules des métadonnées sont conservées."""
    import runtime
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    started = time.monotonic()
    meta = {'pid': None, 'returncode': None, 'duration_s': None, 'is_error': None, 'subtype': None}
    status, reason = 'failed', None
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
                                   cwd=cwd, env=env, start_new_session=True)
        meta['pid'] = process.pid
        try:
            code = process.wait(timeout=timeout)
            meta['returncode'] = code
            output.seek(0)
            body = output.read(OUTPUT_MAX)
            try:
                terminal = json.loads(body.decode('utf-8', 'replace'))
            except ValueError:
                terminal = None
            if isinstance(terminal, dict):
                meta['is_error'] = terminal.get('is_error') if isinstance(terminal.get('is_error'), bool) else None
                subtype = terminal.get('subtype')
                meta['subtype'] = subtype if isinstance(subtype, str) and len(subtype) <= 60 else None
            if code == 0 and meta['is_error'] is False and meta['subtype'] == 'success':
                status, reason = 'done', None
            else:
                text = str(terminal.get('result', '')).lower() if isinstance(terminal, dict) else ''
                if isinstance(terminal, dict) and (terminal.get('api_error_status') == 429
                                                   or any(m in text for m in QUOTA_MARKERS)):
                    reason = 'refus quota à la relance ; aucune replanification immédiate'
                else:
                    reason = 'claude a terminé avec le code %s' % code
        except subprocess.TimeoutExpired:
            status, reason = 'uncertain', 'délai de %d s dépassé ; tour claude arrêté, issue inconnue' % timeout
        finally:
            runtime.terminate(process, grace=5)
            meta['duration_s'] = round(time.monotonic() - started, 1)
    descriptor = os.open(str(log), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(descriptor, 'w') as handle:
        os.fchmod(handle.fileno(), 0o600)
        json.dump(meta, handle)
    return status, reason


def run_due(db, state, now, scan, allow_launch=True, attached=attached, runner=execute, program=None,
            auth=claude_expert.auth_status, billing=billing_check, projects=None, home=None):
    """Au plus une relance par tick. Rend la liste des événements examinés."""
    processed = []
    with db:
        db.execute("UPDATE claude_code_continuations SET status='uncertain', updated=?, "
                   "reason='tick interrompu pendant la relance ; jamais rejouée' WHERE status='running'", (now,))
        db.execute("UPDATE claude_code_continuations SET status='expired', updated=?, "
                   "reason='échéance trop ancienne' WHERE status='scheduled' AND ?-due>?", (now, now, MAX_AGE))
    if not allow_launch:
        return processed
    current = {row['id']: row for row in scan.get('sessions', [])}
    for key, session, interrupted_at, cwd in db.execute(
            "SELECT event_key, session_id, interrupted_at, cwd FROM claude_code_continuations "
            "WHERE status='scheduled' AND due<=? ORDER BY due LIMIT 1", (now,)).fetchall():
        outcome = {'session': session}
        processed.append(outcome)

        def defer(reason):
            _defer(db, key, now, reason)
            outcome.update(status='deferred', reason=reason)
        row = current.get(session)
        if row is None or not eligible(row, now, home) or event_key(row) != key:
            if scan.get('error'):
                defer('lecture des sessions Claude Code incomplète')
            else:
                _finish(db, key, now, 'superseded', "l'interruption n'est plus la dernière étape")
                outcome['status'] = 'superseded'
            continue
        if not valid_cwd(cwd, home):
            _finish(db, key, now, 'superseded', 'répertoire de session invalide')
            outcome['status'] = 'superseded'
            continue
        holder = attached(session, cwd)
        if holder is not False:
            defer('session ouverte dans un client Claude Code' if holder else 'présence Claude Code indéterminée')
            continue
        quiet, why = transcript_quiet(session, interrupted_at, projects)
        if not quiet:
            defer(why)
            continue
        if launches(db, session, now) >= MAX_PER_DAY:
            _finish(db, key, now, 'expired', 'au plus %d relances par 24 h' % MAX_PER_DAY)
            outcome['status'] = 'expired'
            continue
        binary = program or claude_expert.default_program()
        if not binary:
            defer('CLI Claude introuvable')
            continue
        refused = billing()
        if refused:
            defer(refused)
            continue
        env = continuation_environment()
        login = auth(binary, cwd, env)
        if not login.get('logged_in'):
            defer('connexion abonnement native claude.ai (firstParty) requise ; aucun repli API')
            continue
        with db:
            claimed = db.execute("UPDATE claude_code_continuations SET status='running', started_at=?, updated=?, "
                                 "reason=NULL WHERE event_key=? AND status='scheduled'", (now, now, key)).rowcount
        if not claimed:
            continue
        argv = [binary, '--resume', session, '--permission-mode', 'dontAsk', '--output-format', 'json',
                '-p', PROMPT]
        try:
            status, reason = runner(argv, env, cwd, Path(state) / 'claude-code-continuations' / (key + '.json'))
        except OSError as error:
            status, reason = 'failed', 'lancement impossible : ' + type(error).__name__
        _finish(db, key, now, status, reason)
        outcome.update(status=status, reason=reason)
        break
    return processed


def tick(db, state, now=None, scan=None, allow_launch=True, **kwargs):
    """Point d'entrée du tick ; rend un résumé. allow_launch=False : réconcilie sans lancer."""
    now = time.time() if now is None else now
    setup(db)
    if not enabled(db):
        return {'enabled': False}
    scan = detect.scan_claude() if scan is None else scan
    created = reconcile(db, scan, now, kwargs.get('home'))
    processed = run_due(db, state, now, scan, allow_launch=allow_launch, **kwargs)
    return {'enabled': True, 'created': created, 'processed': processed, 'launch_allowed': allow_launch}


def launched(summary):
    """True si ce résumé de tick contient une relance effectivement lancée."""
    return any(p.get('status') in ('done', 'failed', 'uncertain')
               for p in (summary or {}).get('processed', []))


def status(db, limit=20):
    setup(db)
    columns = ('event_key', 'session_id', 'interrupted_at', 'retry_at', 'due', 'status', 'started_at', 'reason')
    return [dict(zip(columns, row)) for row in db.execute(
        'SELECT %s FROM claude_code_continuations ORDER BY updated DESC LIMIT ?' % ','.join(columns), (limit,))]
