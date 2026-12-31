"""Configurer Reprise depuis le Pilotage : une proposition affichée, appliquée seulement par un bouton.

Décision opérateur 28/12 (#812) : pas de validation pour déléguer, un bouton pour configurer.
Deux réglages : un service de Reprise (démarrer, arrêter, relancer ; l'app agit elle-même) et la
première route d'un type de travail (persona du catalogue). `apply` recalcule la proposition depuis la
demande et compare l'empreinte : un réglage changé entre-temps périme le bouton.
"""
import re

import backend_registry
import pilotage_tools
import project_workflow

OPERATIONS = {'relance': 'restart', 'relancer': 'restart', 'redemarre': 'restart', 'redemarrer': 'restart',
              'demarre': 'start', 'demarrer': 'start', 'lance': 'start', 'lancer': 'start',
              'arrete': 'stop', 'arreter': 'stop', 'stoppe': 'stop', 'stopper': 'stop'}
BUTTONS = {'restart': 'Relancer', 'start': 'Démarrer', 'stop': 'Arrêter'}
# nom dans la demande : (ChildService, ce que son arrêt interrompt)
SERVICES = {
    'codexd': ('codexd', 'les délégations Codex'), 'codex': ('codexd', 'les délégations Codex'),
    'claude-desktopd': ('claude-desktopd', 'Quick Apply'), 'quick apply': ('claude-desktopd', 'Quick Apply'),
    'claude desktop': ('claude-desktopd', 'Quick Apply'),
    'chatgpt-holder': ('chatgpt-holder', 'ReChatGPT et les délégations ChatGPT'),
    'chatgpt': ('chatgpt-holder', 'ReChatGPT et les délégations ChatGPT'),
    'checkpoint-completions': ('checkpoint-completions', 'la compaction des sessions DSH'),
    'compaction': ('checkpoint-completions', 'la compaction des sessions DSH'),
}
_SERVICE = re.compile(pilotage_tools._LEAD + r"(%s) (?:le |la |les )?(?:(?:service|serveur|relais)(?: de| du| d')? ?(?:la |l')?)?(%s)" % (
    '|'.join(OPERATIONS), '|'.join(sorted(map(re.escape, SERVICES), key=len, reverse=True))) + pilotage_tools._END)
_ROUTE = re.compile(pilotage_tools._LEAD + r"(?:mets|mettre|utilise|utiliser|choisis|choisir|configure|configurer|passe|passer) "
                    + pilotage_tools._TO + r"(?: (?:par defaut|en premier))? (?:pour|sur|a) (?:les? |la |l')?(.{2,60}?)(?: (?:par defaut|en premier))?"
                    + pilotage_tools._END)
WORK_WORDS = {'revue': 'relecteur', 'review': 'relecteur', 'relecture': 'relecteur', 'recherche': 'chercheur', 'code': 'worker',
              'developpement': 'worker', 'execution': 'worker', 'correctif': 'worker', 'architecture': 'architecte'}


def _words(text):
    """Forme comparable d'un nom : sans accent, sans pluriel."""
    return ' '.join(word.rstrip('s') for word in re.findall(r'[a-z0-9]+', pilotage_tools._fold(text)))


def _label(route):
    name = project_workflow.BACKEND_LABELS.get(route['harness'], route['harness'])
    return f"{name} · {route['model']}" if route.get('model') else name


def _steps(show, wanted):
    """Étapes du cycle désignées par « revues », « exécution »… : nom exact d'abord, sinon rôle."""
    steps = show['workflow']['cycle_template']['steps']
    key = _words(wanted)
    exact = [s for s in steps if key in (_words(s['id']), _words(s['name']))]
    if exact:
        return exact
    roles = {_words(label): role for role, label in project_workflow.ROLE_LABELS.items()} | WORK_WORDS
    return [s for s in steps if roles.get(key) in s['roles']] if key in roles else []


def _service(match):
    name, effect = SERVICES[match.group(2)]
    operation = OPERATIONS[match.group(1)]
    detail = {'restart': f'Interrompt un instant {effect}.', 'stop': f"Arrête {effect} jusqu'au prochain démarrage.",
              'start': f'Rétablit {effect}.'}[operation]
    return {'kind': 'service', 'service': name, 'operation': operation, 'button': f'{BUTTONS[operation]} {name}',
            'text': f'**{BUTTONS[operation]} le service {name} ?**\n\n{detail}'}


def _route(registry, project_id, backend, wanted):
    show = project_workflow.show(registry, project_id)
    steps = _steps(show, wanted)
    if not steps:
        names = ', '.join(s['name'] for s in show['workflow']['cycle_template']['steps'])
        return {'kind': 'message', 'text': f'Je ne reconnais pas ce type de travail. Types de ce projet : {names}.'}
    assigned = show['effective'][show['workflow']['current_phase']]['steps']
    catalog = project_workflow.catalog(registry, 'persona')
    found = sorted({p for s in steps if (p := (assigned.get(s['id']) or {}).get('persona')) in catalog})
    if len(found) != 1:
        return {'kind': 'message', 'text': 'Précisez une seule étape : ' + ', '.join(s['name'] for s in steps) + '.' if found
                else "Cette étape n'est pas confiée à un agent réglable."}
    persona, body = found[0], catalog[found[0]]['body']
    route = {'provider': None, 'model': None, 'harness': backend} | (backend_registry.auto_route(backend) or {})
    route = {key: route[key] for key in ('harness', 'provider', 'model')}
    before = body['routes']
    if before[0]['harness'] == backend:
        return {'kind': 'message', 'text': f"{_label(before[0])} est déjà la première route pour « {body['name']} »."}
    # Une route déjà réglée pour cet agent garde son modèle.
    route = next((r for r in before if r['harness'] == backend), route)
    after = dict(body, routes=[route] + [r for r in before if r != route][:9])
    proposal = project_workflow.propose_catalog(registry, 'persona', persona, after)
    lines = [f"**Mettre {_label(route)} en premier pour « {body['name']} » ?**", '',
             '- Avant : ' + ', puis '.join(map(_label, before)),
             '- Après : ' + ', puis '.join(map(_label, proposal['after']['routes']))]
    projects = project_workflow.usage(registry, 'persona').get(persona) or []
    if len(projects) > 1:
        lines.append('- Concerne aussi : ' + ', '.join(name for name in projects if name != registry.get(project_id)['name']))
    if backend_registry.billing(backend) == 'paid':
        lines.append('- Route payante : chaque envoi demandera votre accord.')
    lines += [f"- Attention : {w['message']}" for w in proposal['warnings'] if w.get('message')]
    return {'kind': 'route', 'persona': persona, 'body': after, 'sha256': proposal['sha256'],
            'button': 'Appliquer ce réglage', 'text': '\n'.join(lines)}


def propose(registry, project_id, request):
    """Réglage demandé, ou None si la demande ne configure rien. Aucune écriture."""
    match = _SERVICE.match(pilotage_tools._normal(request))
    if match:
        return _service(match)
    match = _ROUTE.match(pilotage_tools.marked(request))
    if match:
        return _route(registry, project_id, pilotage_tools.NAMES[int(match.group(1))][1], match.group(2))
    return None


def apply(registry, project_id, request, sha256):
    """Applique la route proposée, si rien n'a changé depuis l'affichage du bouton."""
    proposal = propose(registry, project_id, request)
    if not proposal or proposal['kind'] != 'route' or proposal['sha256'] != sha256:
        raise ValueError("Le réglage a changé depuis cette proposition : redemandez-le.")
    project_workflow.apply_catalog(registry, 'persona', proposal['persona'], proposal['body'], sha256)
    return {'text': f"Réglage appliqué : {_label(proposal['body']['routes'][0])} est la première route pour « {proposal['body']['name']} »."}
