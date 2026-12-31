"""Carte Pilotage (#421, spec §6.3) : règles → itinéraire → confirmation unique → envoi.

propose() ne fait aucun effet de bord : règles request_rules, phase courante du
projet, persona affecté à l'étape, route déclarée du persona, puis sha256 de
l'itinéraire (le texte n'y figure que par son empreinte). send() recalcule la
proposition, refuse une empreinte périmée sans appel, puis appelle l'expéditeur
exactement une fois ; un refus est rendu nommé, sans nouvelle tentative ni
bascule de backend (D02, #310). La portée est choisie par l'hôte, jamais par
le modèle. L'envoi réel passe par la voie opérateur de reprise_delegate (#441,
operator_delegate : même Bridge, identité operator/cli) ; sans profil Harness
choisi, l'expéditeur refuse en le nommant.
"""
import hashlib
import json
import re

import request_rules
try:
    from delegation_limits import QUESTION_MAX_CHARS  # #433/#434
except ImportError:  # pile L5/L6 avant fusion de #434 : même valeur (décision opérateur 11/12, #411 R2)
    QUESTION_MAX_CHARS = 24000

# Mode « Automatique » du chat : le modèle local de l'app répond s'il suffit, sinon la demande
# part à ASI1 (demande opérateur 26/12). « @ » est exclu des identifiants d'étape : pas de collision.
AUTO_STEP = '@auto'
SCOPES = ('projet', 'travail', 'checkpoint')
UNAVAILABLE = {'status': 'refused', 'code': 'envoi_operateur_indisponible', 'backend': None,
               'message': "Aucune voie opérateur pour reprise_delegate : l'envoi depuis l'app attend #441. "
                          "Déléguez depuis votre harness (outil MCP reprise_delegate)."}
MODEL_PROPOSAL = {'status': 'non_branchee', 'issue': 442,
                  'message': "Proposition d'étape par le modèle : non branchée (#442) ; l'étape est choisie par vous."}


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def _rules(text, request):
    """Règles appliquées à la nouvelle demande seule : les échanges joints comme contexte peuvent citer
    « main », « payant » ou « supprimer » sans rien demander. Un secret bloque partout (G2)."""
    if request is None:
        return request_rules.route(text)
    verdict = request_rules.route(request)
    if not (verdict or {}).get('secret') and request_rules.contains_secret(text):
        return dict(request_rules.route(text), context=True,
                    reason='Un échange précédent contient un secret : ouvrez une nouvelle conversation.')
    return verdict


def persona_instructions(personas, persona_id):
    """Champ « Instructions données au modèle » du persona, prêt à précéder la demande ; None s'il est vide."""
    body = (personas.get(persona_id) or {}).get('body') or {}
    written = (body.get('instructions') or '').strip()
    return f"Consignes permanentes de votre rôle « {body.get('name') or persona_id} » :\n{written}\n\n" if written else None


def with_instructions(personas, persona_id, text):
    """Premier message d'un fil : consignes du persona, puis la demande. Une suite native ne les répète pas."""
    prefix = persona_instructions(personas, persona_id)
    if prefix is None:
        return text
    full = f'{prefix}Demande :\n{text}'
    if len(full) > QUESTION_MAX_CHARS:
        raise ValueError(f'Demande trop longue avec les instructions du persona : {len(full)} caractères, '
                         f'maximum {QUESTION_MAX_CHARS}')
    return full


def itinerary(show, personas, text, step, scope='projet', phase=None, request=None):
    """Itinéraire pur, testable : show = project_workflow.show(...), personas = catalogue.
    request = la nouvelle demande quand text contient aussi des échanges précédents ; elle doit y figurer."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError('Demande vide')
    if len(text) > QUESTION_MAX_CHARS:
        raise ValueError(f'Demande trop longue : {len(text)} caractères, maximum {QUESTION_MAX_CHARS}')
    if request is not None and (not isinstance(request, str) or not request.strip() or request not in text):
        raise ValueError('La nouvelle demande doit figurer dans le texte envoyé')
    if scope not in SCOPES:
        raise ValueError('Portée inconnue : ' + ', '.join(SCOPES))
    workflow = show.get('workflow') or {}
    phase = phase or workflow.get('current_phase')
    view = (show.get('effective') or {}).get(phase)
    if view is None:
        raise ValueError('Phase inconnue pour ce projet')
    rules = _rules(text, request)
    steps = view.get('steps') or {}
    persona_id = route = named = None
    routes = []
    if step == AUTO_STEP:
        import backend_registry
        import pilotage_tools
        # Agent nommé par l'opérateur (décision du 28/12) : il reçoit la demande, sans les consignes de l'orchestrateur.
        named = pilotage_tools.recipient(request or text)
        persona_id = None if named else (view.get('orchestrator') or {}).get('persona')
        route = {'harness': named or 'dsh', **(backend_registry.auto_route(named or 'dsh') or {})}
    elif step is not None:
        if step not in steps:
            raise ValueError('Étape inconnue dans cette phase')
        import backend_registry
        import pilotage_tools
        persona_id = steps[step].get('persona')
        body = (personas.get(persona_id) or {}).get('body') or {}
        routes = list(body.get('routes') or [])
        route = routes[0] if routes else None
        # Un agent nommé l'emporte aussi sur le rôle choisi dans le menu, sauf s'il tient déjà ce rôle.
        named = pilotage_tools.recipient(request or text)
        if named and named != (route or {}).get('harness'):
            persona_id, routes = None, []
            route = {'harness': named, **(backend_registry.auto_route(named) or {})}
        else:
            named = None
    instructions = persona_instructions(personas, persona_id)
    if rules and rules.get('role') == 'refus':
        blocked = {'code': 'regle_refus', 'message': rules.get('reason')}
    elif rules and rules.get('role') == 'operateur':
        blocked = {'code': 'regle_operateur', 'message': rules.get('reason')}
    elif step is None:
        blocked = {'code': 'etape_a_choisir', 'message': "Choisissez l'étape du cycle concernée."}
    elif step != AUTO_STEP and not named and (persona_id is None or persona_id.startswith('@')):
        blocked = {'code': 'etape_sans_delegation', 'message': "Cette étape n'est pas tenue par un persona délégable."}
    elif route is None:
        blocked = {'code': 'persona_sans_route', 'message': "Ce persona n'a aucune route déclarée."}
    elif instructions and request_rules.contains_secret(instructions):
        blocked = {'code': 'instructions_secret',
                   'message': f"Les instructions du persona « {persona_id} » contiennent un secret : "
                              "retirez-le dans « Modèles », puis réessayez."}
    else:
        blocked = None
    proposal = {
        'project_id': show.get('project_id'), 'phase': phase, 'step': step, 'scope': scope,
        'persona': persona_id, 'recipient': named,
        # Par empreinte seulement : les modifier périme la confirmation et ouvre un nouveau fil.
        'instructions_sha256': hashlib.sha256(instructions.encode()).hexdigest() if instructions else None,
        'route': route, 'alternatives': routes[1:],
        'rules': None if rules is None else {k: rules[k] for k in ('rule', 'role', 'reason', 'version', 'secret', 'context') if k in rules},
        'model': MODEL_PROPOSAL, 'blocked': blocked, 'production_qualified': False,
        'text_sha256': hashlib.sha256(text.encode()).hexdigest(), 'text_chars': len(text),
        'workflow_sha256': show.get('sha256'),
    }
    return {'proposal': proposal, 'sha256': _digest(proposal)}


def send(fresh, sha256, text, sender):
    """fresh = itinerary() recalculé à l'instant ; sender(proposal, text) appelé au plus une fois."""
    if not isinstance(sha256, str) or sha256 != fresh['sha256']:
        return {'status': 'refused', 'code': 'proposition_perimee', 'calls': 0,
                'message': "La proposition a changé depuis votre confirmation : relisez-la puis confirmez de nouveau."}
    blocked = fresh['proposal']['blocked']
    if blocked:
        return {'status': 'refused', 'calls': 0, **blocked}
    answer = sender(fresh['proposal'], text) or {}
    if answer.get('status') != 'ok':
        return {'status': 'refused', 'calls': 1, 'retried': False, 'code': answer.get('code', 'refus_backend'),
                'message': answer.get('message', 'Le backend a refusé sans motif.'), 'backend': answer.get('backend')}
    return {'status': 'sent', 'calls': 1, 'backend': answer.get('backend'), 'receipt': answer.get('receipt')}


def unavailable_sender(proposal, text):
    return dict(UNAVAILABLE)


# Statuts d'un reçu reprise_delegate qui valent « envoyé » (réponse prête, admise ou en cours) ;
# tout autre statut est rendu comme refus nommé, sans nouvel essai.
SENT_STATUSES = ('finished', 'admitted', 'running', 'needs_review')
# Attente client admise seulement là où le tour survit à la CLI : Codex (tour tenu par codexd)
# et dsh en return_mode='receipt' (#646 : admission par sous-processus détaché, budgets
# wait/execution admis ; la voie opérateur reste synchrone pour PilotageChat.swift).
# claude-code/autoclaw tournent dans le processus de la CLI jusqu'à leur fin.
WAIT_BACKENDS = {'codex': 600}


def request_key(proposal, attempt=1, message_id=None):
    """Clé stable par proposition ; « Renvoyer » (décision de l'opérateur) incrémente la tentative,
    sinon le registre rejouerait le refus déjà enregistré pour la même clé. message_id (chat) :
    poser deux fois la même question est légitime, chaque message a donc sa propre demande."""
    import operator_delegate
    key = operator_delegate.request_key_for(_digest(proposal))
    if not isinstance(attempt, int) or attempt < 1 or attempt > 99:
        raise ValueError('Tentative entre 1 et 99')
    if message_id is not None:
        if not isinstance(message_id, str) or not re.fullmatch(r'[0-9A-Za-z-]{1,64}', message_id):
            raise ValueError('Identifiant de message invalide')
        key = f'{key}-{message_id}'
    return key if attempt == 1 else f'{key}-{attempt}'


def delegate_sender(project_root, grant, delegate=None, attempt=1, message_id=None, answer=None,
                    thread_id=None, followup=None):
    """Expéditeur réel (#441) : un appel operator_delegate.delegate, clé stable par proposition et tentative.
    thread_id : poursuit la conversation du backend (operator_delegate.followup) au lieu d'en ouvrir une."""
    import operator_delegate as od
    call = delegate or od.delegate
    read = answer or od.answer

    def sender(proposal, text):
        route = proposal.get('route') or {}
        backend = route.get('harness')
        try:
            args = od.route_args(route, text, request_key(proposal, attempt, message_id), kind='chat')
            if backend in WAIT_BACKENDS:
                args['wait_seconds'] = WAIT_BACKENDS[backend]
            if thread_id is None:
                result = call(project_root, grant, args)
            else:
                args = {k: v for k, v in args.items() if k != 'kind'} | {'thread_id': thread_id}
                result = (followup or od.followup)(project_root, grant, args)
        except od.Refused as refused:
            return {'status': 'refused', 'code': refused.code, 'message': refused.message, 'backend': backend}
        except ValueError as error:
            if thread_id is None:
                raise
            return {'status': 'refused', 'code': 'suite_impossible', 'backend': backend,
                    'message': f'Cette conversation ne peut pas être poursuivie ({error}).'}
        backend = result.get('backend') or backend
        state = result.get('status')
        if state in SENT_STATUSES:
            return {'status': 'ok', 'backend': backend,
                    'receipt': {'request_key': args['request_key'], 'state': state,
                                'available': result.get('available'), 'total_length': result.get('total_length'),
                                'requested_by': result.get('requested_by')}}
        message = result.get('reason') or result.get('message')
        if not message and result.get('available'):  # le reçu compact ne porte pas la cause : la lire au registre
            message = read(project_root, grant, args['request_key']).get('message')
        return {'status': 'refused', 'backend': backend, 'code': result.get('reason_code') or state or 'refus_backend',
                'message': message or f'Statut du backend : {state}'}
    return sender
