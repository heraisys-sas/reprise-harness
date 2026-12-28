"""Rapport en lecture seule sur les délégations passées (#700).

Lit STATE/expert.sqlite et répond à trois questions : que sont devenues les
délégations, quelles routes échouent, et y a-t-il assez d'échecs pour essayer un
prédicteur (docs/specs/OPENTELEMETRY.md, étape 1).

- Lecture seule : aucune base n'est modifiée, aucun agent appelé ; aucun réseau, sauf GitHub en
  lecture avec --deliveries (delivery_signals, #723).
- Des nombres seulement (G2) : ni request_key, ni question, ni réponse, ni chemin.
  Une route ou un état hors format connu s'affiche « autre ».
- L'issue écrite dans routing_events au retour de l'appel peut n'être qu'une
  admission. L'issue finale est alors cherchée dans le reçu de même request_key,
  si ce reçu vient bien de la même route.
- Un reçu `finished` sans réponse de Meta AI, Claude Desktop ou ChatGPT dit que la demande
  est partie, pas qu'une réponse est arrivée : il ne compte pas comme réussite.
- Une substitution écrit deux lignes pour un seul envoi (l'envoi, puis sa trace
  routing_substituted) : la trace est comptée à part, jamais comme une délégation.
- `needs_review` n'est pas un échec avéré : la réponse est incomplète, perdue à la capture, ou reste à relire.
- Un refus de crédit du fournisseur (402, aucun token) que DSH a noté `failed` est lu comme
  un quota : le travail n'a pas commencé.
- Un échec dû à un défaut connu de Reprise (KNOWN_DEFECTS) reste affiché avec sa cause,
  mais ne dit rien de l'agent : il ne compte ni dans le seuil, ni dans les références.
"""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
import math
from pathlib import Path
import re
import statistics
import sys
import time

import delivery_signals
import policy_facts
import route_confidence

SCHEMA = 'reprise.delegation-report/1'
TOKEN = re.compile(r'[a-z][a-z0-9_-]{0,39}')
SUCCESS = route_confidence.SUCCESS
REVIEW = frozenset({'needs_review', 'captured_incomplete'})
FAILURE = route_confidence.FAILURE - REVIEW
# Rendu avant la fin du tour : l'issue reste à chercher dans le reçu.
PENDING = frozenset({'dispatched', 'admitted', 'running', 'awaiting_approval', 'unknown', 'indeterminate'})
# Canaux qui rendent la main avant la réponse, comme dans `expert_mcp`.
DEFERRED = frozenset({'claude-desktop', 'chatgpt', 'metaai', 'autoclaw-app'})
NO_CREDIT = re.compile(r'PI_AI_ERROR 402\b')
OUTCOMES = ('success', 'failure', 'review', 'not_done', 'missing')
MISSING = ('no_key', 'no_receipt', 'other_route', 'ambiguous', 'pending')
MISSING_LABELS = {'no_key': 'sans clé', 'no_receipt': 'sans statut dans un reçu', 'other_route': 'reçu d’une autre route',
                  'ambiguous': 'plusieurs reçus différents', 'pending': 'admission seule'}

WINDOW_DAYS = 14
TARGET = 200             # issues par route, seuil proposé par l'opérateur (24/12, #700)
MIN_FAILURES = 20        # reprise du prédicteur (décision opérateur 24/12, #700)
MIN_ROUTES = 2
LEFTOVER_TURNS = 50      # tours à mesurer avant de garder ou retirer la mesure (docs/specs/ETAT-SYSTEME.md, #711)
LONG_HALF_LIFE_S = 30 * 86400.0
SHRINK = 4.0             # poids de la moyenne générale quand une route a peu d'exemples
RISKIEST = 0.10

# Défauts de Reprise dont la cause est établie. Un échec non diagnostiqué n'y a pas sa place :
# il reste compté. `seconds` borne la durée ; `fixed_at` est l'heure de fusion du correctif dans dev.
KNOWN_DEFECTS = (
    {'id': 'dsh-limite-300s', 'route': 'dsh', 'status': 'timed_out', 'seconds': (295, 310),
     'cause': 'ancienne limite de 300 s', 'issue': 696, 'fixed_in': 'ea35f9b4', 'fixed_at': 1798074691.0},
)


class Unavailable(Exception):
    pass


def _token(value):
    return value if isinstance(value, str) and TOKEN.fullmatch(value) else 'autre'


def outcome(status):
    if status in SUCCESS:
        return 'success'
    if status in FAILURE:
        return 'failure'
    if status in REVIEW:
        return 'review'
    return 'missing' if status in PENDING else 'not_done'


def _refused_for_credit(result):
    usage = result.get('usage') if isinstance(result.get('usage'), dict) else {}
    spent = any(value for name, value in usage.items() if name != 'steps_with_usage')
    return (result['status'] == 'failed' and not spent and isinstance(result.get('error'), str)
            and NO_CREDIT.match(result['error']) is not None)


def _receipts(db, tables):
    """request_key -> [(route, statut)] ; plusieurs scopes peuvent partager une clé."""
    out = defaultdict(list)
    if 'delegation_requests' not in tables:
        return out
    for key, raw in db.execute('SELECT request_key, result FROM delegation_requests WHERE result IS NOT NULL'):
        try:
            result = json.loads(raw)
        except ValueError:
            continue
        if isinstance(result, dict) and isinstance(result.get('status'), str):
            status = result['status']
            if status in SUCCESS and not result.get('response') and (
                    result.get('admission_only') is True or result.get('backend') in DEFERRED):
                status = 'admitted'
            elif _refused_for_credit(result):
                status = 'quota_blocked'
            out[key].append((result.get('backend'), status))
    return out


def leftovers(db):
    """Processus restés après un tour (#711), par route : tours mesurés, tours concernés, tours non mesurés."""
    routes = defaultdict(Counter)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='delegation_requests'").fetchone():
        for (raw,) in db.execute('SELECT result FROM delegation_requests WHERE result IS NOT NULL'):
            try:
                result = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(result, dict) or 'processes_left' not in result:
                continue
            count = result['processes_left']
            name = 'unmeasured' if type(count) is not int else 'with_left' if count else 'clean'
            routes[_token(result.get('backend'))][name] += 1
    rows = {route: {'measured': c['clean'] + c['with_left'], 'with_left': c['with_left'], 'unmeasured': c['unmeasured']}
            for route, c in sorted(routes.items())}
    return {'target': LEFTOVER_TURNS, 'measured': sum(r['measured'] for r in rows.values()),
            'with_left': sum(r['with_left'] for r in rows.values()), 'routes': rows}


def transport_metrics(db):
    """Signaux de transport #781/#783 : pool Codex, attente en file FIFO et flux tronqués (nombres seuls, G2)."""
    pool_measured = pool_hits = 0
    queue_measured = 0
    waited = []
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'delegation_requests' in tables:
        for (raw,) in db.execute('SELECT result FROM delegation_requests WHERE result IS NOT NULL'):
            try:
                result = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(result, dict):
                continue
            reused = result.get('reused_session')
            if type(reused) is bool:
                pool_measured += 1
                if reused:
                    pool_hits += 1
    if 'expert_queue_waits' in tables:
        for (wait_ms,) in db.execute('SELECT queue_wait_ms FROM expert_queue_waits'):
            if type(wait_ms) in (int, float) and math.isfinite(wait_ms) and wait_ms >= 0:
                queue_measured += 1
                if wait_ms > 0:
                    waited.append(float(wait_ms))
    streams_total = streams_truncated = 0
    if 'delegation_stream_chunks' in tables:
        row = db.execute(
            "SELECT COUNT(*), COALESCE(SUM(CASE WHEN truncated > 0 THEN 1 ELSE 0 END), 0) "
            "FROM (SELECT scope, request_key, "
            "SUM(CASE WHEN kind='status' AND text='stream_truncated' THEN 1 ELSE 0 END) AS truncated "
            "FROM delegation_stream_chunks GROUP BY scope, request_key)").fetchone()
        if row:
            streams_total, streams_truncated = int(row[0] or 0), int(row[1] or 0)
    return {
        'pool': {
            'measured': pool_measured,
            'hits': pool_hits,
            'hit_rate': round(pool_hits / pool_measured, 3) if pool_measured else None,
        },
        'queue': {
            'measured': queue_measured,
            'waited': len(waited),
            'waited_median_ms': round(statistics.median(waited), 1) if waited else None,
            'waited_p90_ms': round(_quantile(waited, 0.9), 1) if waited else None,
            'max_ms': round(max(waited), 1) if waited else (0 if queue_measured else None),
        },
        'streams': {
            'total': streams_total,
            'truncated': streams_truncated,
        },
    }


def _ends(db, tables):
    """request_key -> heure du dernier reçu. Tous les genres comptent : un échec
    incertain n'émet qu'`attention_required`, jamais `turn_terminal`."""
    if 'notification_events' not in tables:
        return {}
    return dict(db.execute('SELECT request_key, MAX(created_at) FROM notification_events GROUP BY request_key'))


def _recover(channel, receipts, alone):
    """(statut, None) si le reçu tranche, sinon (None, cause)."""
    if not receipts:
        return None, 'no_receipt'
    same = [status for route, status in receipts if route == channel or (route is None and alone)]
    if not same:
        return None, 'other_route'
    if len(set(same)) > 1:
        return None, 'ambiguous'
    return (None, 'pending') if same[0] in PENDING else (same[0], None)


def load(db):
    """(délégations, nombre de traces de substitution écartées)."""
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'routing_events' not in tables:
        raise Unavailable('Aucun historique de routage dans cette base.')
    receipts, ends = _receipts(db, tables), _ends(db, tables)
    events = [dict(zip(('id', 'ts', 'type', 'channel', 'state', 'key'), row)) for row in db.execute(
        'SELECT id, ts, type, channel, terminal_state, request_key FROM routing_events ORDER BY id')]
    by_key = defaultdict(list)
    for event in events:
        if event['key'] is not None:
            by_key[event['key']].append(event)
    kept, traces = [], 0
    for event in events:
        siblings = by_key.get(event['key'], [])
        if event['type'] == 'routing_substituted' and any(
                s['id'] < event['id'] and s['channel'] == event['channel'] and s['type'] != 'routing_substituted'
                for s in siblings):
            traces += 1
            continue
        status, cause, recovered = event['state'], None, False
        if status in SUCCESS and (event['channel'], 'admitted') in receipts.get(event['key'], ()):
            status = 'admitted'
        no_credit = status == 'failed' and (event['channel'], 'quota_blocked') in receipts.get(event['key'], ())
        if no_credit:
            status = 'quota_blocked'
        if status in PENDING:
            if event['key'] is None:
                cause = 'no_key'
            else:
                found, cause = _recover(event['channel'], receipts.get(event['key']),
                                        len({s['channel'] for s in siblings}) == 1)
                if found:
                    status, recovered = found, True
        # Une autre route a pris la suite sous la même clé : la fin notée est la sienne.
        later = [s['ts'] for s in siblings if s['id'] > event['id'] and s['channel'] != event['channel']]
        end = min(later) if later else ends.get(event['key'])
        result = outcome(status)
        kept.append({'ts': event['ts'], 'route': _token(event['channel']), 'status': _token(status),
                     'outcome': result, 'cause': (cause or 'no_receipt') if result == 'missing' else None,
                     'recovered': recovered, 'no_credit': no_credit,
                     'end': end if result != 'missing' and end is not None and end >= event['ts'] else None})
        kept[-1]['defect'] = _defect(kept[-1])
    return kept, traces


def _quantile(values, q):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))]


def _rate(count, days):
    return round(count / days, 3) if days > 0 else None


def _weeks(rate):
    return round(TARGET / rate / 7, 1) if rate else None


def _defect(row):
    if row['outcome'] != 'failure' or row['end'] is None:
        return None
    seconds = row['end'] - row['ts']
    return next((d for d in KNOWN_DEFECTS if (d['route'], d['status']) == (row['route'], row['status'])
                 and d['seconds'][0] <= seconds <= d['seconds'][1]), None)


def _usable(row):
    """L'issue renseigne sur l'agent : ni inconnue, ni due à un défaut connu de Reprise."""
    return row['outcome'] in ('success', 'failure') and not row.get('defect')


def _summary(rows, now, window_days):
    counts = Counter(row['outcome'] for row in rows)
    usable = [row for row in rows if _usable(row)]
    recent = [row for row in usable if row['ts'] > now - window_days * 86400]
    durations = [row['end'] - row['ts'] for row in usable if row['end'] is not None]
    # Un jour au moins : une route essayée ce matin n'a pas encore de rythme.
    mean = _rate(len(usable), max(1.0, (now - min(row['ts'] for row in rows)) / 86400)) if rows else None
    window = _rate(len(recent), window_days)
    return {'total': len(rows), **{name: counts[name] for name in OUTCOMES},
            'known_defects': sum(row['defect'] is not None for row in rows),
            'credit_refusals': sum(row['no_credit'] for row in rows),
            'recovered': sum(row['recovered'] for row in rows),
            'missing_causes': {name: n for name in MISSING
                               if (n := sum(row['cause'] == name for row in rows))},
            'usable': len(usable), 'without_duration': len(usable) - len(durations),
            'median_s': round(statistics.median(durations), 1) if durations else None,
            'p90_s': round(_quantile(durations, 0.9), 1) if durations else None,
            'per_day': mean, 'per_day_window': window,
            'weeks_to_target': _weeks(mean), 'weeks_to_target_window': _weeks(window)}


def _failure_groups(rows):
    """Échecs avérés par route, statut et défaut connu ; une même durée répétée trahit une limite de temps."""
    groups = defaultdict(list)
    for row in rows:
        if row['outcome'] == 'failure':
            groups[row['route'], row['status'], (row['defect'] or {}).get('id', '')].append(row)
    out = []
    for (route, status, _), items in sorted(groups.items(), key=lambda item: (-len(item[1]), item[0])):
        seconds = Counter(round(row['end'] - row['ts']) for row in items if row['end'] is not None)
        known = sorted(seconds.elements())
        defect = items[0]['defect']
        if defect:
            defect = {name: defect[name] for name in ('id', 'cause', 'issue', 'fixed_in', 'fixed_at')}
            defect['after_fix'] = sum(row['ts'] > defect['fixed_at'] for row in items)
        out.append({'route': route, 'status': status, 'count': len(items),
                    'min_s': known[0] if known else None, 'max_s': known[-1] if known else None,
                    'repeated_s': next(([s, n] for s, n in seconds.most_common(1) if n >= 3), None),
                    'last': max(row['ts'] for row in items), 'defect': defect})
    return out


def _smoothed(history, now, prior):
    decay = math.log(2.0) / LONG_HALF_LIFE_S
    weights = [(math.exp(-decay * (now - ts)), ok) for ts, ok in history]
    return (SHRINK * prior + sum(w for w, ok in weights if ok)) / (SHRINK + sum(w for w, _ in weights))


def baselines(rows):
    """Trois références rejouées dans l'ordre du temps.

    Chaque prédiction n'utilise que les issues déjà **terminées** au moment du choix.
    Une issue sans heure de fin est jugée, mais ne sert jamais d'exemple."""
    usable = sorted((row for row in rows if _usable(row)), key=lambda row: row['ts'])
    finished = sorted((row for row in usable if row['end'] is not None), key=lambda row: row['end'])
    predictions = {'constant': [], 'route_confidence': [], 'route_30d': []}
    everything, by_route, cursor = [], defaultdict(list), 0
    for row in usable:
        while cursor < len(finished) and finished[cursor]['end'] <= row['ts']:
            done = finished[cursor]
            observation = (done['end'], done['outcome'] == 'success')
            everything.append(observation)
            by_route[done['route']].append(observation)
            cursor += 1
        constant = (1 + sum(ok for _, ok in everything)) / (2 + len(everything))
        history = by_route[row['route']]
        current = route_confidence.estimate(history, now=row['ts'])['mean']
        predictions['constant'].append(constant)
        predictions['route_confidence'].append(0.5 if current is None else current)
        predictions['route_30d'].append(_smoothed(history, row['ts'], constant))
    truth = [row['outcome'] == 'success' for row in usable]
    failures = truth.count(False)
    top = max(1, math.ceil(RISKIEST * len(truth))) if truth else 0
    out = {}
    for name, values in predictions.items():
        if not truth:
            out[name] = {'brier': None, 'log_loss_bits': None, 'failures_in_riskiest': None}
            continue
        bounded = [min(0.999, max(0.001, p)) for p in values]
        # À risque égal, l'ordre chronologique départage : aucun regard sur l'issue.
        riskiest = sorted(range(len(truth)), key=lambda i: (values[i], i))[:top]
        out[name] = {'brier': round(sum((p - ok) ** 2 for p, ok in zip(values, truth)) / len(truth), 4),
                     'log_loss_bits': round(sum(-math.log2(p if ok else 1 - p)
                                                for p, ok in zip(bounded, truth)) / len(truth), 4),
                     'failures_in_riskiest': sum(not truth[i] for i in riskiest)}
    return {'evaluated': len(truth), 'failures': failures, 'riskiest': top, 'models': out}


def report(state_dir, *, now=None, window_days=WINDOW_DAYS):
    now = time.time() if now is None else now
    db = policy_facts.connect_ro(Path(state_dir) / 'expert.sqlite', timeout=2.0)
    if db is None:
        raise Unavailable('Base expert.sqlite absente : %s' % state_dir)
    with closing(db):
        rows, traces = load(db)
        left = leftovers(db)
        transport = transport_metrics(db)
    routes = defaultdict(list)
    for row in rows:
        routes[row['route']].append(row)
    failures = Counter(row['route'] for row in rows if row['outcome'] == 'failure' and _usable(row))
    return {'schema': SCHEMA, 'generated_at': round(now, 3), 'window_days': window_days,
            'first': min((row['ts'] for row in rows), default=None), 'substitution_traces': traces,
            'total': _summary(rows, now, window_days),
            'routes': {name: _summary(items, now, window_days) for name, items in
                       sorted(routes.items(), key=lambda item: (-len(item[1]), item[0]))},
            'failures': _failure_groups(rows), 'leftovers': left, 'transport': transport, 'baselines': baselines(rows),
            'predictor': {'ready': sum(failures.values()) >= MIN_FAILURES and len(failures) >= MIN_ROUTES,
                          'failures': sum(failures.values()), 'routes': len(failures),
                          'min_failures': MIN_FAILURES, 'min_routes': MIN_ROUTES}}


def _seconds(value):
    if value is None:
        return '-'
    return '%d s' % round(value) if value < 120 else '%d min' % round(value / 60)


def _delay(value):
    return '-' if value is None else '> 2 ans' if value > 104 else '%d sem.' % math.ceil(value)


def render(result):
    total, lines = result['total'], []
    if not total['total']:
        return 'Aucune délégation enregistrée.'
    day = lambda ts: time.strftime('%d/%m/%Y', time.localtime(ts))
    lines.append('%d délégations depuis le %s : %d réussies, %d échecs avérés, %d à relire, %d sans travail effectué, '
                 '%d sans issue connue' % (total['total'], day(result['first']), total['success'], total['failure'],
                                           total['review'], total['not_done'], total['missing']))
    lines.append('%d issues retrouvées dans les reçus ; %d traces de substitution écartées (double écriture)'
                 % (total['recovered'], result['substitution_traces']))
    if total['credit_refusals']:
        lines.append('%d refus de crédit, notés « failed » par DSH, sont comptés sans travail effectué' % total['credit_refusals'])
    lines += ['', '%-18s %5s %8s %7s %8s %6s %6s %8s %8s %9s %9s' % (
        'Route', 'Total', 'Réussies', 'Échecs', 'À relire', 'Sans', 'Issue', 'Durée', 'Durée', '%d issues' % TARGET,
        'rythme'), '%-18s %5s %8s %7s %8s %6s %6s %8s %8s %9s %9s' % (
        '', '', '', '', '', 'trav.', 'inc.', 'médiane', '9 sur 10', 'en moy.', '%d j' % result['window_days'])]
    for name, row in result['routes'].items():
        lines.append('%-18s %5d %8d %7d %8d %6d %6d %8s %8s %9s %9s' % (
            name[:18], row['total'], row['success'], row['failure'], row['review'], row['not_done'], row['missing'],
            _seconds(row['median_s']), _seconds(row['p90_s']), _delay(row['weeks_to_target']),
            _delay(row['weeks_to_target_window'])))
    if total['missing']:
        lines += ['', 'Issues inconnues : ' + ', '.join('%d %s' % (n, MISSING_LABELS[name])
                                                       for name, n in total['missing_causes'].items())]
    if total['without_duration']:
        lines.append('Issues sans durée : %d' % total['without_duration'])
    if result['failures']:
        lines += ['', 'Échecs avérés']
        for item in result['failures']:
            detail = ''
            if item['repeated_s']:
                detail = ', dont %d à %d s' % (item['repeated_s'][1], item['repeated_s'][0])
            elif item['min_s'] is not None:
                detail = (', en %d s' % item['min_s'] if item['min_s'] == item['max_s']
                          else ', entre %d et %d s' % (item['min_s'], item['max_s']))
            lines.append('  %s, %s : %d%s ; dernier le %s' % (item['route'], item['status'], item['count'], detail,
                                                              day(item['last'])))
            defect = item['defect']
            if defect:
                lines.append('    Défaut de Reprise : %s, corrigé le %s (#%d) ; non compté pour l’agent.' % (
                    defect['cause'], day(defect['fixed_at']), defect['issue']))
                if defect['after_fix']:
                    lines.append('    Attention : %d après ce correctif. Régression, ou version corrigée pas encore installée.'
                                 % defect['after_fix'])
        lines.append('  Les routes ne reçoivent pas les mêmes tâches : leurs taux d’échec ne se comparent pas directement.')
    scores = result['baselines']
    if scores['evaluated']:
        lines += ['', 'Références rejouées sur %d issues (Brier et surprise : plus bas est meilleur)' % scores['evaluated']]
        for key, label in (('constant', 'Même taux partout'), ('route_confidence', 'Estimateur actuel, 24 h'),
                           ('route_30d', 'Par route, 30 jours')):
            row = scores['models'][key]
            lines.append('  %-24s Brier %.3f ; surprise %.2f bit ; %d échecs sur %d parmi les %d délégations jugées les plus risquées'
                         % (label, row['brier'], row['log_loss_bits'], row['failures_in_riskiest'], scores['failures'],
                            scores['riskiest']))
    left = result['leftovers']
    if left['routes']:
        lines += ['', 'Processus restés après un tour : %d tour(s) concerné(s) sur %d mesuré(s), bilan à %d' % (
            left['with_left'], left['measured'], left['target'])]
        for name, row in left['routes'].items():
            lines.append('  %s : %d sur %d%s' % (name, row['with_left'], row['measured'],
                                                 ' ; %d non mesuré(s)' % row['unmeasured'] if row['unmeasured'] else ''))
    transport = result.get('transport')
    if transport and (transport['pool']['measured'] or transport['queue']['measured'] or transport['streams']['total']):
        lines += ['', 'Transport (#781/#783)']
        pool = transport['pool']
        if pool['measured']:
            lines.append('  Pool Codex : %d réutilisation(s) sur %d mesurée(s) (%.0f %%)' % (
                pool['hits'], pool['measured'], pool['hit_rate'] * 100))
        queue = transport['queue']
        if queue['measured']:
            detail = ''
            if queue['waited']:
                detail = ' (médiane %d ms, 9 sur 10 %d ms, max %d ms)' % (
                    round(queue['waited_median_ms']), round(queue['waited_p90_ms']), round(queue['max_ms']))
            lines.append('  File FIFO : %d attente(s) sur %d mesurée(s)%s' % (
                queue['waited'], queue['measured'], detail))
        streams = transport['streams']
        if streams['total']:
            lines.append('  Flux rédigés : %d tronqué(s) sur %d' % (streams['truncated'], streams['total']))
    gate = result['predictor']
    lines += ['', 'Prédicteur : %s. %d échecs avérés hors défauts connus, sur %d route(s) ; il en faut %d sur %d.' % (
        'assez de données pour essayer' if gate['ready'] else 'en pause', gate['failures'], gate['routes'],
        gate['min_failures'], gate['min_routes'])]
    return '\n'.join(lines)


def main(root, argv=None):
    from app_paths import state_location
    parser = argparse.ArgumentParser(prog='reprise delegation-report',
                                     description='Que sont devenues les délégations ? Lecture seule (#700).')
    parser.add_argument('--state', help='Dossier d’état Reprise (défaut : emplacement standard)')
    parser.add_argument('--days', type=int, default=WINDOW_DAYS, help='Fenêtre du rythme récent (défaut : %(default)s)')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--deliveries', action='store_true',
                        help='Ajoute les livraisons à vérifier et les issues reprises par un autre agent, lues sur GitHub (#723)')
    parser.add_argument('--repo', help='Dépôt OWNER/REPO pour --deliveries (défaut : celui du dossier courant)')
    args = parser.parse_args(argv)
    if args.days < 1:
        parser.error('--days doit valoir au moins 1')
    try:
        result = report(Path(args.state).expanduser() if args.state else state_location(root), window_days=args.days)
    except Unavailable as error:
        print(error, file=sys.stderr)
        return 1
    if args.deliveries:
        result['deliveries'] = delivery_signals.collect(args.repo, args.days)
    print(json.dumps(result, ensure_ascii=False) if args.json
          else '\n'.join([render(result), *(delivery_signals.render(result['deliveries']) if args.deliveries else ())]))
    return 0
