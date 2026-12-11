"""Kanban des issues d'un projet, en lecture seule (#411 Q5, lot #418).

Colonnes = étapes du gabarit de cycle du projet (label `etape:<id>`), filtre =
phase (label `phase:<id>`). Les cartes portent les signaux observés (labels
agent:/work:, PR ouvertes et leur CI ; en mode approfondi, branches liées et
marqueur agent-claim). Un signal non lu est déclaré non lu, jamais supposé.
Un écart entre label et signaux est un avertissement `label_signaux_divergents`
sur la carte ; rien n'est déplacé ni écrit (le déplacement est le lot #419).

Toute lecture GitHub passe par reprise_gh (op `read`, auditée). Le déplacement
(#419, accord opérateur 11/12) est une proposition (avant/après, sha256) puis,
après confirmation, au plus un ajout et un retrait de label audités via
reprise_gh (op `issue.label`) ; une proposition périmée est refusée.
"""
import hashlib
import json
import re

UNCLASSIFIED = 'non-classe'
MAX_PAGES = 5            # 500 issues ouvertes au plus ; au-delà, signalé « tronqué »
_BRANCH_ISSUE = re.compile(r'^[^/]+/(\d+)-')     # convention <agent>/<n>-<sujet>
_CLOSES = re.compile(r'(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)\b')
_CLAIM = re.compile(r'<!-- agent-claim: (\S+) (\S+) branch=(\S+) -->')
_ORIGIN = re.compile(r'^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)'
                     r'([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$')


def repo_from_origin(url):
    """OWNER/REPO depuis l'origin local ; un dépôt hors github.com est refusé, pas deviné."""
    match = _ORIGIN.match((url or '').strip())
    if not match:
        raise ValueError(f'origin non GitHub ou absent : {url!r}')
    return match.group(1)


def _paged(fetch, path):
    items, truncated = [], False
    for page in range(1, MAX_PAGES + 1):
        batch = fetch(f'{path}&per_page=100&page={page}')
        if not isinstance(batch, list):
            raise ValueError(f'réponse GitHub inattendue pour {path}')
        items.extend(batch)
        if len(batch) < 100:
            break
    else:
        truncated = True
    return items, truncated


def _names(issue):
    return [label.get('name') if isinstance(label, dict) else label for label in issue.get('labels') or []]


def _suffixes(names, prefix):
    return sorted(name[len(prefix):] for name in names if isinstance(name, str) and name.startswith(prefix))


def pull_issues(pull):
    """Numéros d'issues qu'une PR déclare traiter : branche <agent>/<n>-…, puis « Closes #n »."""
    found = set()
    match = _BRANCH_ISSUE.match(((pull.get('head') or {}).get('ref')) or '')
    if match:
        found.add(int(match.group(1)))
    found.update(int(n) for n in _CLOSES.findall(pull.get('body') or ''))
    return found


def _warn(card, message):
    card['warnings'].append({'code': 'label_signaux_divergents', 'message': message})


def build_board(issues, pulls, steps, phases, phase=None, ci=None, linked=None, claims=None,
                truncated=False):
    """Tableau pur (sans réseau). steps/phases : listes ordonnées {id, name[, roles]}.

    ci : {numéro de PR: état} ; linked : {issue: [branches]} ; claims : {issue: marqueur|None}.
    None pour linked/claims = signal non lu (mode non approfondi)."""
    step_ids = [step['id'] for step in steps]
    phase_ids = [item['id'] for item in phases]
    if phase is not None and phase not in phase_ids:
        raise ValueError(f'phase inconnue : {phase!r}')
    worker_steps = [i for i, step in enumerate(steps) if 'worker' in step.get('roles', [])]
    first_worker = worker_steps[0] if worker_steps else None
    by_issue = {}
    for pull in pulls:
        for number in pull_issues(pull):
            by_issue.setdefault(number, []).append(pull)
    columns = {sid: [] for sid in step_ids + [UNCLASSIFIED]}
    hidden = 0
    for issue in sorted(issues, key=lambda item: item['number']):
        if 'pull_request' in issue:
            continue
        names = _names(issue)
        card_steps, card_phases = _suffixes(names, 'etape:'), _suffixes(names, 'phase:')
        number = issue['number']
        card = {'number': number, 'title': issue.get('title') or '', 'url': issue.get('html_url'),
                'agent': _suffixes(names, 'agent:'), 'work': _suffixes(names, 'work:'),
                'step': None, 'phase': None, 'warnings': [],
                'pulls': [{'number': p['number'], 'head': (p.get('head') or {}).get('ref'),
                           'draft': bool(p.get('draft')),
                           'ci': (ci or {}).get(p['number'], 'non lu')}
                          for p in sorted(by_issue.get(number, []), key=lambda p: p['number'])],
                'linked_branches': None if linked is None else linked.get(number, []),
                'claim': 'non lu' if claims is None else claims.get(number)}
        if len(card_steps) > 1:
            _warn(card, 'plusieurs labels etape: ' + ', '.join(card_steps))
        elif card_steps and card_steps[0] not in step_ids:
            _warn(card, f'etape:{card_steps[0]} absent du gabarit de cycle du projet')
        elif card_steps:
            card['step'] = card_steps[0]
        if len(card_phases) > 1:
            _warn(card, 'plusieurs labels phase: ' + ', '.join(card_phases))
        elif card_phases and card_phases[0] not in phase_ids:
            _warn(card, f'phase:{card_phases[0]} absent du gabarit de projet')
        elif card_phases:
            card['phase'] = card_phases[0]
        if card['step'] and card['pulls'] and first_worker is not None \
                and step_ids.index(card['step']) < first_worker:
            _warn(card, f"PR ouverte alors que le label dit etape:{card['step']} (avant {step_ids[first_worker]})")
        if phase is not None and card['phase'] != phase:
            hidden += 1
            continue
        columns[card['step'] or UNCLASSIFIED].append(card)
    unread = [name for name, value in (('linked_branches', linked), ('claim', claims)) if value is None]
    return {'columns': [{'id': sid, 'name': next((s['name'] for s in steps if s['id'] == sid), 'Non classé'),
                         'cards': columns[sid]} for sid in step_ids + [UNCLASSIFIED]],
            'phase': phase, 'hidden_by_phase': hidden, 'unread': unread, 'truncated': truncated,
            'writes': 0}


def read_board(fetch, repo, steps, phases, phase=None, deep=False, ci_state=None, linked_branches=None):
    """Lit GitHub (via fetch = GET audité) puis construit le tableau.

    ci_state(sha) -> état ; linked_branches(node_id) -> [noms] (mode approfondi seulement)."""
    issues, truncated_issues = _paged(fetch, f'/repos/{repo}/issues?state=open')
    pulls, truncated_pulls = _paged(fetch, f'/repos/{repo}/pulls?state=open')
    issue_numbers = {item['number'] for item in issues if 'pull_request' not in item}
    relevant = [p for p in pulls if pull_issues(p) & issue_numbers]
    ci = {p['number']: (ci_state((p.get('head') or {}).get('sha')) if ci_state else 'non lu') for p in relevant}
    linked = claims = None
    if deep:
        linked, claims = {}, {}
        for item in issues:
            if 'pull_request' in item:
                continue
            linked[item['number']] = linked_branches(item['node_id']) if linked_branches else []
            comments = fetch(f"/repos/{repo}/issues/{item['number']}/comments?per_page=100")
            markers = [m for c in comments or [] if isinstance(c, dict) for m in _CLAIM.findall(c.get('body') or '')]
            claims[item['number']] = ({'agent': markers[-1][0], 'at': markers[-1][1], 'branch': markers[-1][2]}
                                      if markers else None)
    return build_board(issues, pulls, steps, phases, phase, ci, linked, claims,
                       truncated=truncated_issues or truncated_pulls)


def propose_move(issue, field, target, allowed):
    """Proposition de déplacement : field 'etape' ou 'phase', target dans la liste fermée du gabarit."""
    if field not in ('etape', 'phase'):
        raise ValueError(f'champ inconnu : {field!r}')
    if target not in allowed:
        raise ValueError(f'{field}:{target} absent du gabarit du projet')
    names = [n for n in _names(issue) if isinstance(n, str)]
    current = sorted(n for n in names if n.startswith(field + ':'))
    wanted = f'{field}:{target}'
    add = [] if wanted in current else [wanted]
    remove = [n for n in current if n != wanted]
    body = {'number': issue['number'], 'field': field, 'before': current, 'after': [wanted],
            'add': add, 'remove': remove}
    body['sha256'] = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return body


def apply_move(get_issue, add_label, remove_label, number, field, target, allowed, sha256):
    """Relit l'issue, recalcule la proposition, refuse si le sha256 diffère ; puis ajout, puis retrait.

    Ordre ajout → retrait : un échec du retrait laisse deux labels, visibles comme
    label_signaux_divergents, jamais une carte sans étape."""
    proposal = propose_move(get_issue(number), field, target, allowed)
    if proposal['sha256'] != sha256:
        raise ValueError('proposition périmée : relancer la proposition')
    writes = []
    if proposal['add']:
        add_label(number, proposal['add'])
        writes.append(('add', proposal['add']))
    for name in proposal['remove']:
        remove_label(number, name)
        writes.append(('remove', name))
    return {**proposal, 'writes': writes}
