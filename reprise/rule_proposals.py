"""Proposeur de règles HORS CIRCUIT (#325) et registre des propositions.

Le proposeur est statistique, simple et déterministe ; il ne touche jamais au
routage réel. Toute proposition munie d'une règle exécutable tourne en OMBRE dès
sa création comme « règle candidate » (policy_shadow l'évalue à part et accumule
des preuves). L'approbation de l'opérateur ne sert qu'à une future promotion en
décision (hors de ce lot) : dans ce lot, une règle approuvée reste en ombre.

Statuts : candidate (ombre) -> approved | rejected | expired (14 jours après la
création, comme #324). Plafond : MAX_CANDIDATES candidates actives. Journal par
proposition (created, modified, approved, rejected, expired, reopened, renewed).
Une proposition refusée ne revient que si ses preuves ont au moins doublé.

Invariants verrouillés : R02 (jamais d'élection automatique paid/unknown), R03
(ironclaw), R05, R13 ne peuvent qu'être resserrés. Le proposeur ne génère
jamais d'assouplissement ; approve refuse une proposition « looser » verrouillée ;
une règle exécutable ne peut dériver que r_refuse (restriction).
R04 (#310, routes nommées paid/unknown admises) est exclue de l'apprentissage.

Empreinte : SHA-256 du JSON canonique {kind, subject, params} du gabarit,
jamais de texte tiré des journaux. Stockage : policy-proposals.sqlite (0600)
dans l'état Reprise, distinct d'expert.sqlite.

CLI : reprise policy shadow-report | proposals list | proposals generate |
proposals approve <empreinte> | proposals reject <empreinte>.
"""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

import policy_engine
import policy_facts
import policy_shadow
import route_confidence

STORE_NAME = 'policy-proposals.sqlite'
STATUSES = ('candidate', 'approved', 'rejected', 'expired')
EFFECTS = ('stricter', 'looser', 'threshold')
KINDS = ('reliability_threshold', 'divergence_review')
LOCKED_RULES = frozenset({'R02', 'R03', 'R05', 'R13'})
LEARNING_EXCLUDED = frozenset({'R04'})
ALLOWED_HEADS = frozenset({'r_refuse'})
EXPIRY_S = 14 * 86400
MAX_CANDIDATES = 20
DIVERGENCE_MIN = 3
WINDOW_DAYS = 14
MAX_IMPACT_CHANGES = 50
SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS policy_proposals(
        fingerprint TEXT PRIMARY KEY, kind TEXT NOT NULL, subject TEXT NOT NULL,
        effect TEXT NOT NULL, locked INTEGER NOT NULL, rule TEXT, params TEXT NOT NULL,
        evidence TEXT NOT NULL, evidence_trials INTEGER NOT NULL, status TEXT NOT NULL,
        rejected_trials INTEGER, created_at REAL NOT NULL, updated_at REAL NOT NULL,
        expires_at REAL NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS policy_proposal_events(
        id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL, ts REAL NOT NULL,
        event TEXT NOT NULL, detail TEXT NOT NULL)''',
)


class ProposalError(ValueError):
    pass


def fingerprint(kind, subject, params):
    canonical = json.dumps({'kind': kind, 'subject': subject, 'params': params},
                           sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def validate_rule(text):
    """Règle candidate : analysable, têtes limitées à r_refuse, compatible avec la politique."""
    rules = policy_engine.parse(text)
    if not rules:
        raise ProposalError('Règle vide')
    for label, (_, head, _), _ in rules:
        if head not in ALLOWED_HEADS:
            raise ProposalError('Une règle candidate ne peut dériver que r_refuse (restriction), pas %s' % head)
        if not (label or '').startswith('P-'):
            raise ProposalError('Étiquette P-<empreinte> requise')
    policy_engine.load_policy(extra_rules=(text,))
    return text


def store_path(state_dir):
    return Path(state_dir) / STORE_NAME


class Store:
    """Registre des propositions (écriture : CLI opérateur et proposeur seulement)."""

    def __init__(self, state_dir, now=None):
        self.now = now or time.time
        path = store_path(state_dir)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fresh = not path.exists()
        self.db = sqlite3.connect(path, timeout=2)
        if fresh:
            os.chmod(path, 0o600)
        import sqlite_wal_kit
        sqlite_wal_kit.check_component_version(self.db, 'rule_proposals', 1)
        sqlite_wal_kit.enable_wal(self.db)
        sqlite_wal_kit.ensure_schema_migrations(self.db, 'rule_proposals', 1)
        with self.db:
            for statement in SCHEMA:
                self.db.execute(statement)

    def close(self):
        self.db.close()

    def _event(self, fp, event, detail=None):
        self.db.execute('INSERT INTO policy_proposal_events(fingerprint, ts, event, detail) VALUES (?,?,?,?)',
                        (fp, self.now(), event, json.dumps(detail or {}, sort_keys=True, ensure_ascii=False)))

    def expire(self):
        now = self.now()
        with self.db:
            rows = self.db.execute("SELECT fingerprint FROM policy_proposals WHERE status='candidate' AND expires_at<=?",
                                   (now,)).fetchall()
            for (fp,) in rows:
                self.db.execute("UPDATE policy_proposals SET status='expired', updated_at=? WHERE fingerprint=?", (now, fp))
                self._event(fp, 'expired')
        return [fp for (fp,) in rows]

    def get(self, fp):
        cursor = self.db.execute('SELECT * FROM policy_proposals WHERE fingerprint=?', (fp,))
        row = cursor.fetchone()
        return dict(zip([c[0] for c in cursor.description], row)) if row else None

    def resolve(self, prefix):
        if not isinstance(prefix, str) or len(prefix) < 8 or any(c not in '0123456789abcdef' for c in prefix):
            raise ProposalError('Empreinte hexadécimale (au moins 8 caractères) requise')
        rows = self.db.execute('SELECT fingerprint FROM policy_proposals WHERE fingerprint LIKE ?',
                               (prefix + '%',)).fetchall()
        if len(rows) != 1:
            raise ProposalError('Empreinte %s : %s' % (prefix, 'inconnue' if not rows else 'ambiguë'))
        return rows[0][0]

    def active_candidates(self):
        return self.db.execute("SELECT COUNT(*) FROM policy_proposals WHERE status='candidate'").fetchone()[0]

    def offer(self, proposal):
        """Insère ou met à jour une proposition. Retourne l'événement (ou 'capped'/'unchanged'/'kept_rejected')."""
        kind, subject, params = proposal['kind'], proposal['subject'], proposal['params']
        if kind not in KINDS or proposal['effect'] not in EFFECTS:
            raise ProposalError('Type ou effet de proposition inconnu')
        if proposal['effect'] == 'looser' and proposal['locked']:
            raise ProposalError('Assouplissement d\'une règle verrouillée : jamais proposé')
        fp = fingerprint(kind, subject, params)
        if proposal.get('rule'):
            validate_rule(proposal['rule'])
        now = self.now()
        evidence = json.dumps(proposal['evidence'], sort_keys=True, ensure_ascii=False)
        trials = int(proposal['evidence_trials'])
        current = self.get(fp)
        with self.db:
            if current is None:
                if self.active_candidates() >= MAX_CANDIDATES:
                    return fp, 'capped'
                self.db.execute('INSERT INTO policy_proposals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                                (fp, kind, subject, proposal['effect'], int(bool(proposal['locked'])),
                                 proposal.get('rule'), json.dumps(params, sort_keys=True), evidence, trials,
                                 'candidate', None, now, now, now + EXPIRY_S))
                self._event(fp, 'created', {'evidence_trials': trials})
                return fp, 'created'
            status = current['status']
            if status == 'rejected':
                if trials >= 2 * max(1, current['rejected_trials'] or 0):
                    if self.active_candidates() >= MAX_CANDIDATES:
                        return fp, 'capped'
                    self.db.execute("UPDATE policy_proposals SET status='candidate', evidence=?, evidence_trials=?, "
                                    'created_at=?, updated_at=?, expires_at=? WHERE fingerprint=?',
                                    (evidence, trials, now, now, now + EXPIRY_S, fp))
                    self._event(fp, 'reopened', {'evidence_trials': trials,
                                                 'rejected_trials': current['rejected_trials']})
                    return fp, 'reopened'
                return fp, 'kept_rejected'
            if status == 'expired':
                if trials <= current['evidence_trials']:
                    return fp, 'unchanged'
                if self.active_candidates() >= MAX_CANDIDATES:
                    return fp, 'capped'
                self.db.execute("UPDATE policy_proposals SET status='candidate', evidence=?, evidence_trials=?, "
                                'created_at=?, updated_at=?, expires_at=? WHERE fingerprint=?',
                                (evidence, trials, now, now, now + EXPIRY_S, fp))
                self._event(fp, 'renewed', {'evidence_trials': trials})
                return fp, 'renewed'
            if evidence == current['evidence']:
                return fp, 'unchanged'
            self.db.execute('UPDATE policy_proposals SET evidence=?, evidence_trials=?, updated_at=? WHERE fingerprint=?',
                            (evidence, trials, now, fp))
            self._event(fp, 'modified', {'evidence_trials': trials})
            return fp, 'modified'

    def approve(self, prefix, note=None):
        fp = self.resolve(prefix)
        self.expire()
        row = self.get(fp)
        if row['status'] != 'candidate':
            raise ProposalError('Proposition %s au statut %s : seule une candidate s\'approuve' % (fp[:12], row['status']))
        if row['locked'] and row['effect'] == 'looser':
            raise ProposalError('Proposition %s : assouplirait une règle verrouillée (R02/R03/R05/R13) ; refusé' % fp[:12])
        if row['rule']:
            validate_rule(row['rule'])
        with self.db:
            self.db.execute("UPDATE policy_proposals SET status='approved', updated_at=? WHERE fingerprint=?",
                            (self.now(), fp))
            self._event(fp, 'approved', {'note': note} if note else {})
        return fp

    def reject(self, prefix, note=None):
        fp = self.resolve(prefix)
        self.expire()
        row = self.get(fp)
        if row['status'] not in ('candidate', 'approved'):
            raise ProposalError('Proposition %s au statut %s : rien à refuser' % (fp[:12], row['status']))
        with self.db:
            self.db.execute("UPDATE policy_proposals SET status='rejected', rejected_trials=?, updated_at=? "
                            'WHERE fingerprint=?', (row['evidence_trials'], self.now(), fp))
            self._event(fp, 'rejected', {'note': note} if note else {})
        return fp

    def rows(self, statuses=None):
        cursor = self.db.execute('SELECT * FROM policy_proposals ORDER BY created_at, fingerprint')
        names = [c[0] for c in cursor.description]
        rows = [dict(zip(names, row)) for row in cursor.fetchall()]
        return [row for row in rows if statuses is None or row['status'] in statuses]

    def events(self, fp):
        return [{'ts': ts, 'event': event, 'detail': json.loads(detail)} for ts, event, detail in self.db.execute(
            'SELECT ts, event, detail FROM policy_proposal_events WHERE fingerprint=? ORDER BY id', (fp,))]


_RULES_CACHE = {}


def shadow_rules(state_dir):
    """Règles candidates et approuvées à évaluer en ombre (lecture seule, mode=ro)."""
    path = store_path(state_dir)
    try:
        wal = Path(str(path) + '-wal')
        try:
            wst = wal.stat()
            wal_sig = (wst.st_mtime_ns, wst.st_size)
        except FileNotFoundError:
            wal_sig = None
        key = (str(path), path.stat().st_mtime_ns, wal_sig)
    except FileNotFoundError:
        return []
    if key in _RULES_CACHE:
        return _RULES_CACHE[key]
    db = policy_facts.connect_ro(path)
    if db is None:
        return []
    with closing(db):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='policy_proposals'").fetchone():
            return []
        rows = db.execute("SELECT fingerprint, status, rule FROM policy_proposals WHERE status IN ('candidate','approved') "
                          'AND rule IS NOT NULL ORDER BY fingerprint').fetchall()
    rules = []
    for fp, status, rule in rows:
        try:
            validate_rule(rule)
        except Exception:  # noqa: BLE001 - règle invalide : ignorée, n'invalide qu'elle-même
            continue
        rules.append({'fingerprint': fp, 'status': status, 'rule': rule})
    _RULES_CACHE.clear()
    _RULES_CACHE[key] = rules
    return rules


# --------------------------------------------------------------------------
# Proposeur (déterministe)
# --------------------------------------------------------------------------

def _quote(name):
    if not isinstance(name, str) or '"' in name or '\\' in name or not name:
        raise ProposalError('Nom de backend invalide')
    return '"%s"' % name


def reliability_proposal(backend, est):
    params = {'backend': backend, 'state': 'unreliable', 'quantile': est['quantile'],
              'exit': est['thresholds']['exit']}
    fp = fingerprint('reliability_threshold', backend, params)
    rule = ('[P-%s] r_refuse(unreliable_route, %s) :- r_request(%s, automatic), unreliable(%s).'
            % (fp[:12], _quote(backend), _quote(backend), _quote(backend)))
    return {'kind': 'reliability_threshold', 'subject': backend, 'params': params, 'effect': 'threshold',
            'locked': True, 'rule': rule, 'evidence_trials': est['trials'],
            'evidence': {k: est[k] for k in ('successes', 'trials', 'n_eff', 'last_seen', 'lower', 'mean', 'state')}}


def propose(*, routing_db=None, journal=(), now):
    """Propositions candidates : seuil de fiabilité (route jugée unreliable par la borne
    basse) et revue de divergences répétées où le moteur est plus strict que le réel."""
    out = []
    if routing_db is not None:
        names = [row[0] for row in routing_db.execute('SELECT DISTINCT channel FROM routing_events ORDER BY channel')]
        history = route_confidence.history(routing_db, names, now=now)
        for name in names:
            est = route_confidence.estimate(history.get(name, ()), now=now)
            if est['state'] == 'unreliable':
                out.append(reliability_proposal(name, est))
    groups = {}
    for entry in journal:
        if entry.get('agree', True) or entry.get('kind') != 'stricter' or 'error' in entry:
            continue
        for name in entry.get('backends', ()):
            refusals = (entry.get('engine') or {}).get('refused', {}).get(name, [])
            rules = sorted({r.get('rule') or '' for r in refusals})
            if not refusals or set(rules) & LEARNING_EXCLUDED:
                continue
            key = (entry.get('point'), name, tuple(sorted(r['reason'] for r in refusals)), tuple(rules))
            slot = groups.setdefault(key, {'count': 0, 'first_ts': entry['ts'], 'last_ts': entry['ts']})
            slot['count'] += 1
            slot['last_ts'] = max(slot['last_ts'], entry['ts'])
            slot['first_ts'] = min(slot['first_ts'], entry['ts'])
    for (point, name, reasons, rules), slot in sorted(groups.items()):
        if slot['count'] < DIVERGENCE_MIN:
            continue
        params = {'point': point, 'backend': name, 'reasons': list(reasons), 'rules': list(rules)}
        out.append({'kind': 'divergence_review', 'subject': '%s:%s' % (point, name), 'params': params,
                    'effect': 'stricter', 'locked': bool(set(rules) & LOCKED_RULES), 'rule': None,
                    'evidence_trials': slot['count'], 'evidence': dict(slot)})
    return out


def generate(state_dir, *, now=None):
    now = time.time() if now is None else now
    db = policy_facts.connect_ro(Path(state_dir) / 'expert.sqlite')
    try:
        routing_db = db if db is not None and db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='routing_events'").fetchone() else None
        journal = policy_shadow.read_journal(state_dir, since=now - WINDOW_DAYS * 86400)
        proposals = propose(routing_db=routing_db, journal=journal, now=now)
    finally:
        if db is not None:
            db.close()
    store = Store(state_dir, now=lambda: now)
    try:
        expired = store.expire()
        results = [dict(zip(('fingerprint', 'event'), store.offer(p)), kind=p['kind'], subject=p['subject'])
                   for p in proposals]
    finally:
        store.close()
    return {'generated': results, 'expired': expired}


# --------------------------------------------------------------------------
# Impact simulé et contrat JSON
# --------------------------------------------------------------------------

def simulate(rule, entries, *, limit=MAX_IMPACT_CHANGES):
    out = {'window_days': WINDOW_DAYS, 'replayed': 0, 'changed': 0, 'stricter': 0, 'looser': 0, 'mixed': 0,
           'changes': [], 'errors': 0}
    if not rule:
        return out
    for entry in entries:
        if 'error' in entry or not entry.get('facts'):
            continue
        try:
            _, _, _, base = policy_shadow.replay(entry)
            _, _, _, other = policy_shadow.replay(entry, extra_rules=(rule,))
        except Exception:  # noqa: BLE001
            out['errors'] += 1
            continue
        out['replayed'] += 1
        change = policy_shadow.direction(policy_shadow.outcome(base), policy_shadow.outcome(other))
        if change:
            out['changed'] += 1
            out[change] += 1
            if len(out['changes']) < limit:
                out['changes'].append({'ts': entry['ts'], 'point': entry.get('point'), 'direction': change,
                                       'before': policy_shadow.outcome(base), 'after': policy_shadow.outcome(other)})
    return out


def listing(state_dir, *, now=None, statuses=None):
    now = time.time() if now is None else now
    result = {'schema': 'reprise.policy.proposals/v1', 'generated_at': round(now, 3), 'decides': False,
              'limits': {'max_candidates': MAX_CANDIDATES, 'expiry_days': EXPIRY_S // 86400,
                         'locked_rules': sorted(LOCKED_RULES), 'learning_excluded': sorted(LEARNING_EXCLUDED)},
              'proposals': []}
    if not store_path(state_dir).is_file():
        return result
    entries = policy_shadow.read_journal(state_dir, since=now - WINDOW_DAYS * 86400)
    store = Store(state_dir, now=lambda: now)
    try:
        store.expire()
        for row in store.rows(statuses):
            result['proposals'].append({
                'fingerprint': row['fingerprint'], 'kind': row['kind'], 'subject': row['subject'],
                'status': row['status'], 'shadow': row['status'] in ('candidate', 'approved') and bool(row['rule']),
                'effect': row['effect'], 'locked': bool(row['locked']), 'rule': row['rule'],
                'params': json.loads(row['params']), 'evidence': json.loads(row['evidence']),
                'evidence_trials': row['evidence_trials'], 'rejected_trials': row['rejected_trials'],
                'created_at': row['created_at'], 'updated_at': row['updated_at'], 'expires_at': row['expires_at'],
                'impact': simulate(row['rule'], entries), 'events': store.events(row['fingerprint'])})
    finally:
        store.close()
    return result


def render_listing(result):
    lines = ['Propositions de règles (hors circuit ; candidates évaluées en ombre seulement)']
    if not result['proposals']:
        lines.append('  aucune')
    for p in result['proposals']:
        impact = p['impact']
        lines.append('  %s %-10s %-22s %-28s effet=%s%s ; impact %d/%d (strict %d, permissif %d)' % (
            p['fingerprint'][:12], p['status'], p['kind'], p['subject'], p['effect'],
            ' verrouillée' if p['locked'] else '', impact['changed'], impact['replayed'],
            impact['stricter'], impact['looser']))
    return '\n'.join(lines)


def main(root, argv=None):
    from app_paths import state_location
    parser = argparse.ArgumentParser(prog='reprise policy', description='Moteur de politique en mode ombre (#325)')
    parser.add_argument('--state', help='Dossier d’état Reprise (défaut : emplacement standard)')
    sub = parser.add_subparsers(dest='command', required=True)
    report = sub.add_parser('shadow-report', help='Accords et divergences moteur/réel')
    report.add_argument('--json', action='store_true')
    report.add_argument('--days', type=int, default=WINDOW_DAYS)
    proposals = sub.add_parser('proposals', help='Propositions de règles')
    psub = proposals.add_subparsers(dest='action', required=True)
    plist = psub.add_parser('list')
    plist.add_argument('--json', action='store_true')
    plist.add_argument('--status', choices=STATUSES, action='append')
    pgen = psub.add_parser('generate')
    pgen.add_argument('--json', action='store_true')
    for name in ('approve', 'reject'):
        p = psub.add_parser(name)
        p.add_argument('fingerprint')
        p.add_argument('--note')
    args = parser.parse_args(argv)
    state = Path(args.state).expanduser() if args.state else state_location(root)
    try:
        if args.command == 'shadow-report':
            result = policy_shadow.report(state, window_days=args.days)
            print(json.dumps(result, ensure_ascii=False) if args.json else policy_shadow.render_report(result))
        elif args.action == 'list':
            result = listing(state, statuses=args.status)
            print(json.dumps(result, ensure_ascii=False) if args.json else render_listing(result))
        elif args.action == 'generate':
            result = generate(state)
            print(json.dumps(result, ensure_ascii=False) if args.json else
                  '\n'.join(['%s %s %s' % (r['fingerprint'][:12], r['event'], r['subject']) for r in result['generated']]
                            + ['expirées : %d' % len(result['expired'])]))
        else:
            if not store_path(state).is_file():
                raise ProposalError('Aucune proposition enregistrée')
            store = Store(state)
            try:
                fp = (store.approve if args.action == 'approve' else store.reject)(args.fingerprint, args.note)
            finally:
                store.close()
            print('%s : %s (règle évaluée en ombre seulement)' % (fp, 'approuvée' if args.action == 'approve' else 'refusée'))
    except ProposalError as error:
        print('Refusé : %s' % error, file=sys.stderr)
        return 2
    return 0
