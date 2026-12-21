"""Relance automatique des conversations agy CLI interrompues par le fournisseur (#598 lot 2).

Sous-ensemble de #575 pour agy : une conversation du CLI (~/.gemini/antigravity-cli) arrêtée par
un 503 « high demand » ou refusée par un quota à échéance annoncée est reprise sans terminal par
`agy -r <conversation> -p <consigne>` (même fil, réglages du projet, clé AI Studio de Reprise).

Bornes (choix d'agent, à valider) :
- aucune relance tant qu'un client agy tient la conversation (verrou de présence) : la session
  ouverte dans le Terminal reste à l'opérateur ;
- au plus len(AGY_RESUME_DELAYS) lancements par conversation et par 24 h, aux délais 10 min,
  30 min puis 1 h après l'arrêt ; un quota se relance à son échéance (+1 min) ;
- une interruption de plus de 6 h n'est jamais relancée ;
- une issue incertaine (délai dépassé, tick interrompu) n'est jamais rejouée ;
- aucun repli : clé, CLI ou réglages absents laissent l'événement en attente, motif visible.

Table propre (agy_continuations) : la réconciliation Codex (scheduler.reconcile) ne la lit pas
et ne peut donc ni annuler ni consommer ces événements.
"""
import os
from pathlib import Path
import subprocess
import time
import uuid

import detect
import scheduler

DELAYS = detect.AGY_RESUME_DELAYS
MAX_PER_DAY = len(DELAYS)
DAY = 86400
MAX_AGE = 6 * 3600          # au-delà, l'opérateur reprend lui-même
QUOTA_MARGIN = 60
RECHECK = 600               # client attaché, clé ou CLI absents : nouvel examen 10 min plus tard
TIMEOUT = 1200              # un tour agy -p au-delà : issue incertaine, jamais rejouée
LAUNCHED = ('running', 'done', 'failed', 'uncertain')
PROMPTS = {
    'unavailable': ("Ton tour précédent a été arrêté par le fournisseur (modèle saturé, erreur 503). "
                    "Reprends là où tu t'étais arrêté : vérifie d'abord les derniers échanges et ce qui est "
                    "déjà fait, puis poursuis la tâche. Si elle est terminée ou attend une réponse humaine, arrête-toi."),
    'quota': ("Ton tour précédent a été refusé par une limite d'usage du fournisseur, désormais échue. "
              "Reprends là où tu t'étais arrêté : vérifie d'abord les derniers échanges et ce qui est "
              "déjà fait, puis poursuis la tâche. Si elle est terminée ou attend une réponse humaine, arrête-toi."),
}
SCHEMA = ('CREATE TABLE IF NOT EXISTS agy_continuations ('
          'event_key TEXT PRIMARY KEY, conversation TEXT NOT NULL, kind TEXT NOT NULL, '
          'interrupted_at REAL NOT NULL, cwd TEXT NOT NULL, due REAL NOT NULL, status TEXT NOT NULL, '
          'created REAL NOT NULL, updated REAL NOT NULL, started_at REAL, reason TEXT)')


def setup(db):
    db.execute(SCHEMA)
    db.commit()


def enabled(db):
    """Mode automatique global et interrupteur propre (agy_resume_enabled, vrai par défaut)."""
    return scheduler.enabled(db) and scheduler.get(db, 'agy_resume_enabled', True) is True


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def eligible(row, now):
    """Type d'interruption relançable ('unavailable' ou 'quota') ou None."""
    if row.get('source') != 'antigravity-cli' or row.get('provider') != 'Antigravity':
        return None
    if row.get('parent'):
        return None
    try:
        uuid.UUID(str(row.get('id')))
    except ValueError:
        return None
    cwd = row.get('cwd')
    if not isinstance(cwd, str) or not Path(cwd).is_absolute() or not Path(cwd).is_dir():
        return None
    at = row.get('interrupted_at')
    if not _number(at):
        return None
    if row.get('state') == 'rate_limited' and row.get('retry_source') == 'local_backoff':
        kind, floor = 'unavailable', at
    elif row.get('state') == 'quota_confirmed' and _number(row.get('retry_at')):
        kind, floor = 'quota', row['retry_at']
    else:
        return None
    return kind if now - max(at, floor) <= MAX_AGE else None


def event_key(row):
    mark = row.get('interrupted_step')
    mark = mark if isinstance(mark, int) else float(row['interrupted_at'])
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'reprise:agy:%s:%s' % (row['id'], mark)))


def launches(db, conversation, now):
    marks = ','.join('?' * len(LAUNCHED))
    return db.execute('SELECT COUNT(*) FROM agy_continuations WHERE conversation=? AND status IN (%s) '
                      'AND started_at>=?' % marks, (conversation, *LAUNCHED, now - DAY)).fetchone()[0]


def reconcile(db, scan, now):
    """Crée les événements des interruptions relançables ; périme ceux qui ne le sont plus."""
    rows = {}
    for row in scan.get('sessions', []):
        kind = eligible(row, now)
        if kind:
            rows[row['id']] = (row, kind, event_key(row))
    created = []
    with db:
        db.execute('BEGIN IMMEDIATE')
        if not scan.get('error'):
            # Lecture complète : un événement dont l'interruption n'est plus la dernière étape
            # (reprise manuelle, nouvelle conversation, nouvel arrêt) n'est plus relancé.
            for key, conversation in db.execute("SELECT event_key, conversation FROM agy_continuations "
                                                "WHERE status='scheduled'").fetchall():
                current = rows.get(conversation)
                if current is None or current[2] != key:
                    db.execute("UPDATE agy_continuations SET status='superseded', updated=? WHERE event_key=?",
                               (now, key))
        for conversation, (row, kind, key) in rows.items():
            if db.execute('SELECT 1 FROM agy_continuations WHERE event_key=?', (key,)).fetchone():
                continue
            count = launches(db, conversation, now)
            if count >= MAX_PER_DAY:
                status, due, reason = 'skipped', now, 'au plus %d relances par 24 h' % MAX_PER_DAY
            elif kind == 'quota':
                status, due, reason = 'scheduled', float(row['retry_at']) + QUOTA_MARGIN, None
            else:
                status, due, reason = 'scheduled', float(row['interrupted_at']) + DELAYS[count], None
            db.execute('INSERT INTO agy_continuations VALUES (?,?,?,?,?,?,?,?,?,NULL,?)',
                       (key, conversation, kind, float(row['interrupted_at']), row['cwd'], due, status,
                        now, now, reason))
            created.append({'conversation': conversation, 'kind': kind, 'status': status, 'due': due})
    return created


def _defer(db, key, now, reason):
    with db:
        db.execute("UPDATE agy_continuations SET due=?, updated=?, reason=? WHERE event_key=? AND status='scheduled'",
                   (now + RECHECK, now, reason, key))


def _finish(db, key, now, status, reason):
    with db:
        db.execute('UPDATE agy_continuations SET status=?, updated=?, reason=? WHERE event_key=?',
                   (status, now, reason, key))


def execute(argv, env, cwd, log, timeout=TIMEOUT):
    """Lance agy ; ('done' | 'failed' | 'uncertain', motif). Le groupe est toujours arrêté."""
    import runtime
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(log, 'wb') as output:
        os.chmod(log, 0o600)
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                   cwd=cwd, env=env, start_new_session=True)
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return 'uncertain', 'délai de %d s dépassé ; tour agy arrêté, issue inconnue' % timeout
        finally:
            runtime.terminate(process, grace=5)
    return ('done', None) if code == 0 else ('failed', 'agy a terminé avec le code %d' % code)


def run_due(db, root, state, now, scan, attached=detect.agy_attached, runner=execute, base=None):
    """Au plus une relance par tick. Rend la liste des événements examinés."""
    import agy_session
    base = Path(base or Path.home() / '.gemini/antigravity-cli')
    processed = []
    with db:
        # Le tick tient tick.lock : un lancement encore « running » vient d'un tick interrompu.
        db.execute("UPDATE agy_continuations SET status='uncertain', updated=?, "
                   "reason='tick interrompu pendant la relance ; jamais rejouée' WHERE status='running'", (now,))
        db.execute("UPDATE agy_continuations SET status='expired', updated=?, reason='interruption trop ancienne' "
                   "WHERE status='scheduled' AND ?-due>?", (now, now, MAX_AGE))
    current = {row['id']: row for row in scan.get('sessions', [])}
    for key, conversation, kind, cwd in db.execute(
            "SELECT event_key, conversation, kind, cwd FROM agy_continuations WHERE status='scheduled' AND due<=? "
            "ORDER BY due LIMIT 1", (now,)).fetchall():
        outcome = {'conversation': conversation, 'kind': kind}
        processed.append(outcome)
        row = current.get(conversation)
        if row is None or eligible(row, now) != kind or event_key(row) != key:
            _finish(db, key, now, 'superseded', "l'interruption n'est plus la dernière étape")
            outcome['status'] = 'superseded'
            continue
        holder = attached(base, conversation)
        if holder is not False:
            reason = 'conversation ouverte dans un client agy' if holder else 'présence agy indéterminée'
            _defer(db, key, now, reason)
            outcome.update(status='deferred', reason=reason)
            continue
        if launches(db, conversation, now) >= MAX_PER_DAY:
            _finish(db, key, now, 'skipped', 'au plus %d relances par 24 h' % MAX_PER_DAY)
            outcome['status'] = 'skipped'
            continue
        key_value = agy_session.read_key()
        if not key_value:
            reason = 'clé Google AI Studio absente de Reprise (carte Antigravity ou reprise agy-key-save)'
            _defer(db, key, now, reason)
            outcome.update(status='deferred', reason=reason)
            continue
        try:
            program = agy_session._agy_program()
            _, settings, _ = agy_session.resolve(root, cwd)
        except (ValueError, OSError) as error:
            _defer(db, key, now, str(error)[:200])
            outcome.update(status='deferred', reason=str(error)[:200])
            continue
        with db:
            claimed = db.execute("UPDATE agy_continuations SET status='running', started_at=?, updated=?, reason=NULL "
                                 "WHERE event_key=? AND status='scheduled'", (now, now, key)).rowcount
        if not claimed:
            continue
        argv = [program, '--settings', str(settings), '-r', conversation, '-p', PROMPTS[kind],
                '--output-format', 'stream-json']
        try:
            status, reason = runner(argv, agy_session.launch_env(key_value), cwd,
                                    Path(state) / 'agy-continuations' / (key + '.log'))
        except OSError as error:
            status, reason = 'failed', 'lancement impossible : ' + type(error).__name__
        _finish(db, key, now, status, reason)
        outcome.update(status=status, reason=reason)
    return processed


def tick(db, root, state, now=None, scan=None, **kwargs):
    """Point d'entrée du tick : ne lève pas pour une conversation ; rend un résumé."""
    now = time.time() if now is None else now
    setup(db)
    if not enabled(db):
        return {'enabled': False}
    scan = detect.scan_antigravity_cli(now=now) if scan is None else scan
    created = reconcile(db, scan, now)
    processed = run_due(db, root, state, now, scan, **kwargs)
    return {'enabled': True, 'created': created, 'processed': processed}


def status(db, limit=20):
    setup(db)
    columns = ('event_key', 'conversation', 'kind', 'interrupted_at', 'due', 'status', 'started_at', 'reason')
    return [dict(zip(columns, row)) for row in db.execute(
        'SELECT %s FROM agy_continuations ORDER BY updated DESC LIMIT ?' % ','.join(columns), (limit,))]
