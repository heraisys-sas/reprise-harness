"""Livraisons à vérifier et issues reprises par un autre agent (#723), en lecture seule.

Appelé par `reprise delegation-report --deliveries`. Lit GitHub par reprise_gh (op `read`, auditée).

- Rien ici n'est un échec avéré : chaque cas est « à vérifier » par une lecture. Le seuil du
  prédicteur et ses références n'en tiennent pas compte, et rien n'est bloqué.
- Une livraison est une PR fusionnée. Elle est signalée si, sous 7 jours, une PR titrée comme un
  correctif traite la même issue ou la cite, et touche un même fichier de code ; ou si son issue
  est rouverte. La quantité de code réécrit n'est pas utilisée : elle signale surtout des
  restructurations prévues.
- Une reprise est une réservation (`agent-claim`) posée moins de 24 h après celle d'un autre agent,
  sans libération ni fermeture entre les deux. Un transfert demandé par l'opérateur y figure aussi :
  le marqueur ne le dit pas.
- Numéros et noms d'agents seulement : ni titre, ni commentaire, ni chemin.
"""
import calendar
from collections import defaultdict
import re
import time

from project_kanban import pull_issues

DAY = 86400
FOLLOW_DAYS = 7
CLAIM_SECONDS = 24 * 3600     # durée d'une réservation, WORKER.md
MAX_PAGES = 30                # au-delà, le rapport se dit incomplet
_FIX = re.compile(r'\b(?:fix(?:e[sd])?|hotfix|revert|corrig\w*|correctif\w*|correction\w*|r[ée]par\w*|'
                  r'r[ée]gression\w*|r[ée]ouverture)\b', re.I)
_REF = re.compile(r'#(\d+)\b')
_DOC = re.compile(r'\.md$|^docs/|^archive/|(?:^|/)VERSION$')
_MARKER = re.compile(r'^\s*<!--\s*agent-(claim|release|handoff):\s*([A-Za-z0-9][A-Za-z0-9._-]*)([^>]*)-->', re.M)
_BRANCH = re.compile(r'\bbranch=(\S+)')


def _epoch(text):
    return calendar.timegm(time.strptime(text, '%Y-%m-%dT%H:%M:%SZ'))


def _stamp(seconds):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(seconds))


def _pages(fetch, path, fresh=None):
    """(éléments, tronqué). `fresh` arrête la lecture d'une liste triée du plus récent au plus ancien."""
    items = []
    for page in range(1, MAX_PAGES + 1):
        batch = fetch('%s%sper_page=100&page=%d' % (path, '&' if '?' in path else '?', page))
        if not isinstance(batch, list):
            raise ValueError('réponse GitHub inattendue')
        items += batch
        if len(batch) < 100 or (fresh and not fresh(batch[-1])):
            return items, False
    return items, True


def _issues(pull):
    """Issues traitées par la PR : branche, « Closes #n », numéros du titre."""
    return pull_issues(pull) | {int(n) for n in _REF.findall(pull.get('title') or '')}


def claims(comments):
    """issue -> [(heure, genre, agent, branche)] dans l'ordre du temps."""
    out = defaultdict(list)
    for comment in comments:
        for kind, agent, rest in _MARKER.findall(comment.get('body') or ''):
            branch = _BRANCH.search(rest)
            out[int(comment['issue_url'].rsplit('/', 1)[1])].append(
                (_epoch(comment['created_at']), kind, agent.lower(), branch.group(1) if branch else None))
    return {issue: sorted(rows, key=lambda row: row[0]) for issue, rows in out.items()}


def takeovers(by_issue, closed, since):
    """Réservations posées sur celle, encore valable, d'un autre agent."""
    out = []
    for issue, rows in sorted(by_issue.items()):
        held = None
        for ts, kind, agent, branch in rows:
            if kind != 'claim':
                held = None
                continue
            if held and held[1] != agent and ts - held[0] < CLAIM_SECONDS and ts >= since and not any(
                    held[0] < when < ts for when in closed.get(issue, ())):
                out.append({'issue': issue, 'from': held[1], 'to': agent, 'at': ts,
                            'hours': round((ts - held[0]) / 3600, 1),
                            'same_branch': None if not (branch and held[2]) else branch == held[2]})
            held = (ts, agent, branch)
    return out


def corrections(pulls, reopened, files, by_issue, since):
    """Livraisons suivies d'un correctif lié ou d'une réouverture. `files(n)` = chemins de la PR n."""
    merged = sorted(((_epoch(p['merged_at']), p) for p in pulls if p.get('merged_at')), key=lambda row: row[0])
    cache = {}

    def code(number):
        if number not in cache:
            cache[number] = {path for path in files(number) if not _DOC.search(path)}
        return cache[number]

    out = []
    for ts, pull in merged:
        if ts < since:
            continue
        number, issues, limit = pull['number'], _issues(pull), ts + FOLLOW_DAYS * DAY
        fixes = [later['number'] for when, later in merged
                 if ts < when <= limit and later['number'] != number and _FIX.search(later.get('title') or '')
                 and (issues & _issues(later)
                      or number in map(int, _REF.findall('%s %s' % (later.get('title'), later.get('body') or ''))))
                 and code(number) & code(later['number'])]
        again = sorted(issue for issue in issues if any(ts < when <= limit for when in reopened.get(issue, ())))
        if fixes or again:
            holders = {agent for issue in pull_issues(pull) for when, kind, agent, _ in by_issue.get(issue, ())
                       if kind == 'claim' and when <= ts}
            # Plusieurs agents sur l'issue : le défaut n'est imputé à aucun sans lecture.
            out.append({'pull': number, 'at': ts, 'fixed_by': fixes, 'reopened': again,
                        'agent': holders.pop() if len(holders) == 1 else None, 'shared': len(holders) > 1})
    return out


def read(fetch, repo, now, days, base='dev'):
    since = now - days * DAY
    root = '/repos/%s' % repo
    early = since - CLAIM_SECONDS          # une réservation posée juste avant la période compte encore
    recent = lambda name: lambda item: _epoch(item[name]) >= early
    pulls, cut_pulls = _pages(fetch, '%s/pulls?state=closed&base=%s&sort=updated&direction=desc' % (root, base),
                              recent('updated_at'))
    events, cut_events = _pages(fetch, root + '/issues/events', recent('created_at'))
    comments, cut_comments = _pages(fetch, '%s/issues/comments?since=%s' % (root, _stamp(early)))
    moments = {'closed': defaultdict(list), 'reopened': defaultdict(list)}
    for event in events:
        if event.get('event') in moments and event.get('issue'):
            moments[event['event']][event['issue']['number']].append(_epoch(event['created_at']))
    by_issue = claims(comments)

    def files(number):
        return [name for item in _pages(fetch, '%s/pulls/%d/files' % (root, number))[0]
                for name in (item.get('filename'), item.get('previous_filename')) if name]

    dates = [ts for ts in (_epoch(p['merged_at']) for p in pulls if p.get('merged_at')) if ts >= since]
    return {'days': days, 'follow_days': FOLLOW_DAYS, 'merged': len(dates),
            'recent': sum(ts > now - FOLLOW_DAYS * DAY for ts in dates),
            'to_check': corrections(pulls, moments['reopened'], files, by_issue, since),
            'takeovers': takeovers(by_issue, moments['closed'], since),
            'truncated': cut_pulls or cut_events or cut_comments}


def collect(repo, days, now=None):
    """Lecture par reprise_gh. Un échec rend `{'error': …}` : le reste du rapport s'affiche quand même."""
    import reprise_gh
    try:
        repo = reprise_gh._resolve_repo(repo)
        return read(lambda path: reprise_gh.request(reprise_gh.OPERATOR, 'GET', path, op='read', repo=repo)[1],
                    repo, time.time() if now is None else now, days)
    except (reprise_gh.GhError, ValueError, KeyError, TypeError) as error:
        return {'error': str(error)[:300]}


def render(result):
    if 'error' in result:
        return ['', 'Livraisons à vérifier : non lues (%s)' % result['error']]
    numbers = lambda items: ', '.join('#%d' % n for n in items)
    lines = ['', 'Livraisons à vérifier : %d sur %d PR fusionnées en %d jours, dont %d de moins de %d jours' % (
        len(result['to_check']), result['merged'], result['days'], result['recent'], result['follow_days'])]
    for item in result['to_check']:
        why = [text for text in (
            'correctif %s' % numbers(item['fixed_by']) if item['fixed_by'] else '',
            'issue rouverte %s' % numbers(item['reopened']) if item['reopened'] else '') if text]
        who = 'plusieurs agents' if item['shared'] else item['agent'] or 'agent inconnu'
        lines.append('  PR #%d, %s : %s' % (item['pull'], who, ' ; '.join(why)))
    lines.append('Issues reprises par un autre agent en moins de 24 h, sans libération : %d' % len(result['takeovers']))
    for item in result['takeovers']:
        branch = {True: 'même branche', False: 'autre branche', None: 'branche inconnue'}[item['same_branch']]
        lines.append('  #%d : %s, puis %s après %s h, %s' % (item['issue'], item['from'], item['to'],
                                                            ('%.1f' % item['hours']).replace('.', ','), branch))
    lines.append('  À lire avant de conclure : un correctif ou un transfert peut avoir été prévu ou demandé. '
                 'Aucun effet sur le seuil du prédicteur.')
    if result['truncated']:
        lines.append('  Lecture incomplète : trop d’activité sur la période ; réduire --days.')
    return lines
