"""Registre unique des backends de délégation (pré-lot A0, décision 25/11/2026).

Une seule source de vérité pour : classe de facturation déclarée, modes
admis, écriture workspace, éligibilité au consentement opérateur et au
snapshot mémoire. Avant ce registre, trois sources divergentes coexistaient :
la garde codée en dur de coordinator_jobs.consent(), le dictionnaire
LOCAL_BILLING de routing_events, et les snapshots de capacité fournis par
l'hôte — d'où le bug latent D2 (consent() acceptait « codex » que
LOCAL_BILLING ne connaît pas).

Règles (revue Meta AI + Claude Desktop, dossier plan 7 lots) :
- fail-closed : un backend absent du registre n'existe pas (facturation
  « unknown », aucun mode, pas de consentement) ;
- « codex » n'est JAMAIS « free » par défaut : sa facturation reste
  « unknown » tant qu'une observation quota (routing_events.populate_from_quota)
  ne l'a pas portée à « included » ; tant qu'elle est unknown, il n'est pas
  éligible au routage automatique, seulement au choix explicite ;
- l'écriture workspace est refusée par défaut (défaut fermé) : le grant
  opérateur #104 sera posé explicitement au lot A, jamais déduit ;
- jalon 1 du pilote Apple : expertise seule (décision Q2) ; l'implémentation
  reste déclarée pour codex mais reste bloquée faute de grant installé.
"""
VERSION = 2

# Mêmes classes que routing_events.BILLING_CLASSES ; tuple local pour éviter
# tout import inverse (routing_events importe ce module).
BILLING_CLASSES = ('free', 'included', 'paid', 'unknown')

# Champs obligatoires de chaque entrée, sans valeur par défaut (#292) :
# - billing : classe de facturation DÉCLARÉE (opérateur) ; free/included sont
#   les seules classes éligibles au routage automatique, et seulement si elles
#   sont déclarées ici — un prix absent ne vaut jamais zéro, rien n'est déduit ;
# - modes : modes de délégation admis ;
# - workspace_write_default : défaut fermé de l'autorisation d'écriture (le
#   grant opérateur reste capability_entry(workspace_write_authorized=...)) ;
# - write_capable : capacité DÉCLARÉE d'écrire dans un espace de travail
#   (champ « writes » de reprise_backends) — jamais une autorisation ;
# - consent / memory_snapshot : éligibilité au consentement et au snapshot ;
# - handler : un handler de dispatch existe dans expert_mcp._call ;
# - session : sémantique de session attendue dans experts-manifest.json
#   (None pour un canal sans handler) ;
# - auto_route : False = jamais élu automatiquement (contractuel), même si sa
#   facturation le permettrait ;
# - async_result : le retour est asynchrone (admission puis wait_result) ;
#   un tel canal est signalé, jamais dispatché automatiquement ;
# - safety : profil d'alignement déclaré du modèle servi ('standard' ou
#   'abliterated' = LLM sans refus d'alignement) ; exposé par reprise_backends,
#   reprise_experts_list et eligible_backends pour qu'un appel explicite soit
#   conscient (décision opérateur 29/11 pour ironclaw).
# - light : modèle local ou léger (capacité non comparable, ex. AFM à 8k de
#   contexte) ; jamais servi par une substitution SANS prix corroboré (#310,
#   arbitrage coordinateur 30/11 : pas de dégradation silencieuse vers un
#   modèle plus léger). La default_chain configurée par l'opérateur l'admet.
SAFETY_PROFILES = ('standard', 'abliterated')
PRIVACY_LEVELS = ('standard', 'non_private')
FIELDS = ('billing', 'modes', 'workspace_write_default', 'write_capable', 'consent',
          'memory_snapshot', 'handler', 'session', 'auto_route', 'async_result', 'safety', 'light', 'privacy')

BACKENDS = {
    # Modèle local Apple (AFM) : gratuit par construction, expertise seule au
    # jalon 1, seul backend admettant une sélection mémoire (consentement local).
    'foundation-models': {
        'billing': 'free', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': False, 'consent': True, 'memory_snapshot': True,
        'handler': True, 'session': 'push_only', 'auto_route': True, 'async_result': False,
        'safety': 'standard', 'light': True, 'privacy': 'standard',
    },
    # codex : facturation unknown par défaut (jamais free par défaut) ;
    # implementation reste déclarée car le mode est prévu par le contrat,
    # mais workspace_write_default reste False : le grant #104 est explicite.
    'codex': {
        'billing': 'unknown', 'modes': ('expertise', 'implementation'),
        'workspace_write_default': False, 'write_capable': True, 'consent': True,
        'memory_snapshot': False, 'handler': True, 'session': 'stdio_thread',
        'auto_route': True, 'async_result': False,
        'safety': 'standard', 'light': False, 'privacy': 'standard',
    },
    # ironclaw : runtime distant PAYANT (#292 : corrige l'ancienne déclaration
    # « free » qui contredisait expert_router et reprise_backends « Remote
    # IronClaw runtime (paid) ») ; LLM abliteré (sans refus d'alignement,
    # opérateur 29/11) ; appel explicite uniquement, jamais auto ni chaîne.
    'ironclaw': {
        'billing': 'paid', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': False, 'consent': False, 'memory_snapshot': False,
        'handler': True, 'session': 'push_only', 'auto_route': False, 'async_result': False,
        'safety': 'abliterated', 'light': False, 'privacy': 'standard',
    },
    # remote-ssh (#770) : agent d'une autre machine, une fiche par machine (remote_agent) ; la classe de
    # facturation est celle de la fiche, donc unknown ici. Appel nommé uniquement.
    'remote-ssh': {
        'billing': 'unknown', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': False, 'consent': False, 'memory_snapshot': False,
        'handler': True, 'session': 'push_only', 'auto_route': False, 'async_result': False,
        'safety': 'standard', 'light': False, 'privacy': 'standard',
    },
    # autoclaw-app (#779) : file lue par l'app AutoClaw (autoclaw_app) ; crédit du compte de l'app, non mesuré.
    # Appel nommé uniquement ; retour asynchrone (admission puis wait_result).
    'autoclaw-app': {
        'billing': 'unknown', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': False, 'consent': False, 'memory_snapshot': False,
        'handler': True, 'session': 'durable_taskstore', 'auto_route': False, 'async_result': True,
        'safety': 'standard', 'light': False, 'privacy': 'standard',
    },
    # Canaux de chat connus du routage local (commentaire du 25/11/2026,
    # Olivier : chatgpt reste ouvert et gratuit même quand la jauge codex est
    # épuisée ; asi1/asi1-mini, route CUDOS, toujours gratuites). Hors
    # périmètre consentement pilote pour l'instant : fail-closed.
    'chatgpt': {
        'billing': 'free', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': True, 'consent': False, 'memory_snapshot': False,
        'handler': True, 'session': 'window_continuation', 'auto_route': True,
        'async_result': False,
        'safety': 'standard', 'light': False, 'privacy': 'standard',
    },
    'asi1': {
        'billing': 'free', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': False, 'consent': False, 'memory_snapshot': False,
        'handler': False, 'session': None, 'auto_route': True, 'async_result': False,
        'safety': 'standard', 'light': False, 'privacy': 'standard',
    },
    'asi1-mini': {
        'billing': 'free', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': False, 'consent': False, 'memory_snapshot': False,
        'handler': False, 'session': None, 'auto_route': True, 'async_result': False,
        'safety': 'standard', 'light': False, 'privacy': 'standard',
    },
    # claude-code : abonnement Claude, crédits payants à désactiver par
    # l'opérateur (porte billing_unverified) : facturation non déclarée.
    # #315 : worker agentique (implementation) dans le worktree d'issue, sous
    # grant de l'intégration (--claude-code-workspace-write) et jeton worker émis par
    # l'opérateur ; explicite pour DSH, accordé avec la route pour Antigravity (24/12).
    'claude-code': {
        'billing': 'unknown', 'modes': ('expertise', 'implementation'), 'workspace_write_default': False,
        'write_capable': True, 'consent': False, 'memory_snapshot': False,
        'handler': True, 'session': 'stdio_thread', 'auto_route': True, 'async_result': False,
        'safety': 'standard', 'light': False, 'privacy': 'standard',
    },
    # claude-desktop : inclus dans l'abonnement Claude (déclaration opérateur
    # #292) ; retour asynchrone (admission Quick Apply puis submit_result).
    'claude-desktop': {
        'billing': 'included', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': True, 'consent': False, 'memory_snapshot': False,
        'handler': True, 'session': 'durable_taskstore', 'auto_route': True,
        'async_result': True,
        'safety': 'standard', 'light': False, 'privacy': 'standard',
    },
    # metaai : session Meta AI gratuite (déclaration opérateur #292) ; retour
    # asynchrone par pont fichiers (admission puis wait_result).
    'metaai': {
        'billing': 'free', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': True, 'consent': False, 'memory_snapshot': False,
        'handler': True, 'session': 'durable_taskstore', 'auto_route': True,
        'async_result': True,
        'safety': 'standard', 'light': False, 'privacy': 'standard',
    },
    # dsh : DeepSeek Harness en destination (#320, sens Reprise → DSH, CLI
    # headless). Backend À ROUTES : la facturation se lit par route
    # (ROUTE_BILLING) ; billing='unknown' ici = aucune classe au niveau du
    # backend. Élection automatique (#310, 30/11) seulement via sa route
    # automatique déclarée (AUTO_ROUTES) si elle est free/included ; mode
    # workspace-write (décision opérateur 12/12 : profil dédié, PTC porté par l'overlay de dsh_expert).
    'dsh': {
        'billing': 'unknown', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': True, 'consent': False, 'memory_snapshot': False,
        'handler': True, 'session': 'stdio_thread', 'auto_route': True, 'async_result': False,
        'safety': 'standard', 'light': False, 'privacy': 'standard',
    },
    # autoclaw : AutoClaw v2 en destination (#321, zcode headless, application
    # fermée). Backend À ROUTES, comme dsh (facturation par route, élection
    # automatique via AUTO_ROUTES seulement) ; lecture seule (--mode plan,
    # outils d'écriture retirés).
    'autoclaw': {
        'billing': 'unknown', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': False, 'consent': False, 'memory_snapshot': False,
        'handler': True, 'session': 'stdio_thread', 'auto_route': True, 'async_result': False,
        'safety': 'standard', 'light': False, 'privacy': 'standard',
    },
    # antigravity-app : Antigravity.app (Google OAuth), distinct d'antigravity-cli ;
    # billing='unknown' tant que GetUserStatus n'a pas observé un plan inclus/gratuit.
    'antigravity-app': {
        'billing': 'unknown', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': False, 'consent': False, 'memory_snapshot': False,
        'handler': True, 'session': 'stdio_thread', 'auto_route': True, 'async_result': False,
        'safety': 'standard', 'light': False, 'privacy': 'standard',
    },
    # antigravity-cli : CLI agy avec clé Google AI Studio (GEMINI_API_KEY) ;
    # gratuit mais NON PRIVÉ (privacy='non_private'), jamais élu automatiquement.
    # Écrit et exécute dans le seul dossier du projet, bac à sable d'agy (décision opérateur 28/12).
    'antigravity-cli': {
        'billing': 'free', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': True, 'consent': False, 'memory_snapshot': False,
        'handler': True, 'session': 'stdio_thread', 'auto_route': False, 'async_result': False,
        'safety': 'standard', 'light': False, 'privacy': 'non_private',
    },
}

# Dérivations (#292) : aucune de ces tables n'est plus codée ailleurs.
# Facturations déclarées (toutes classes sauf unknown) : seedées dans
# route_admissibility par routing_events.seed_local. codex n'y figure pas :
# facturation unknown tant que populate_from_quota n'a pas observé d'inclusion.
DECLARED_BILLING = {name: item['billing'] for name, item in BACKENDS.items()
                    if item['billing'] != 'unknown'}
# Nom historique conservé (consommé par routing_events).
LOCAL_BILLING = DECLARED_BILLING
# Backends avec handler de dispatch (expert_mcp.EXPERTS_HANDLED_BACKENDS).
HANDLER_BACKENDS = tuple(name for name, item in BACKENDS.items() if item['handler'])
# Capacité d'écriture déclarée (expert_mcp.WORKSPACE_WRITE_BACKENDS).
WRITE_CAPABLE_BACKENDS = frozenset(name for name, item in BACKENDS.items()
                                   if item['write_capable'])
# Jamais élus automatiquement (expert_router.NEVER_AUTO_BACKENDS) : ironclaw
# seul depuis la décision opérateur du 30/11 (#310).
NEVER_AUTO_BACKENDS = tuple(name for name, item in BACKENDS.items() if not item['auto_route'])

# --- Facturation PAR ROUTE (décision opérateur 30/11/2026, #310) ------------
# Source unique pour les backends à routes (dsh, autoclaw) : reçus
# (dsh_expert, autoclaw_expert), admissibilité (routing_events.admissible,
# vetos), routeur (expert_router, external_rankings) et moteur de politique
# (policy_facts). Une route absente de cette table vaut « unknown » :
# jamais élue automatiquement, admise seulement nommée (#310, fail-closed).
# Entrées : (backend, provider, model, classe, motif) ; model None = tout
# modèle de ce provider. Correspondance EXACTE (aucun préfixe, aucune
# casse ignorée) ; une entrée à modèle exact prime sur l'entrée provider.
ROUTED_BACKENDS = ('dsh', 'autoclaw')
ROUTE_BILLING = (
    # dsh · Morph : exclu (décision opérateur 24/12, #706 ; remplace « included »
    # du 30/11). Non déclaré, donc unknown :
    # ni proposé ni choisi, servi seulement si nommé. Pour réactiver, rétablir la ligne :
    # ('dsh', 'morph', None, 'included', 'opérateur JJ/MM : dsh · Morph = included'),
    # dsh · MiMo : seul le Token Plan (provider xiaomi-token-plan-ams) est un
    # plan ; le provider « xiaomi » (MiMo API, clé MIMO_API_KEY) est une API
    # distincte (CACHE-POLICY : comptes API et Token Plan séparés) — non
    # déclaré, donc unknown (fail-closed) tant que l'opérateur ne le classe pas.
    ('dsh', 'xiaomi-token-plan-ams', None, 'included', 'opérateur 30/11 (#310) : dsh · Mimo (Token Plan) = included'),
    # dsh · ASI1 servi par ASI:Cloud (CUDOS) : gratuit (opérateur 30/11 :
    # « ASI1 est gratuit sur cudos »). Modèles EXACTS asi1 et asi1-mini (seuls
    # modèles ASI1 déclarés dans DSH_ROUTES et le profil) ; les autres modèles
    # hébergés sur asi-cloud (openai/gpt-oss-20b, deepseek/…) restent unknown.
    ('dsh', 'asi-cloud', 'asi1', 'free', 'opérateur 30/11 : ASI1 gratuit sur CUDOS (asi-cloud/asi1)'),
    ('dsh', 'asi-cloud', 'asi1-mini', 'free', 'opérateur 30/11 : ASI1 gratuit sur CUDOS (asi-cloud/asi1-mini)'),
    # dsh · DeepSeek officiel : payant à l'usage, jamais automatique.
    ('dsh', 'deepseek-official', None, 'paid', 'opérateur 30/11 (#310) : dsh · DeepSeek officiel = paid'),
    # dsh · NearAI : payant à l'usage (opérateur 30/12, #861) ; sert seulement
    # la route dsh-vm (mission micro-VM, #313), jamais élue automatiquement.
    ('dsh', 'near-ai', None, 'paid', 'opérateur 30/12 (#861) : dsh · NearAI = paid'),
    # autoclaw · Z.ai Coding Plan individuel. Les autres plans du builtin
    # (team, start, offpeak, highspeed, bigmodel-*) restent unknown.
    ('autoclaw', 'account:zai-individual-coding-plan', None, 'included',
     'opérateur 30/11 (#310) : autoclaw · Z.ai Coding Plan = included'),
)
# Route automatique d'un backend à routes : la seule route qu'un choix ou un
# repli automatique peut servir (jamais d'effort : Morph Flash refuse
# reasoning_effort, #81). Éligible seulement si sa classe (ROUTE_BILLING) est
# free/included ; sinon le backend n'est pas éligible en automatique.
# autoclaw : le builtin zcode ne déclare pas de modèle par défaut ; GLM-5.3 est
# le premier modèle du provider dans le builtin 2.5.3 (déclaration Reprise,
# contrôlée au tour par autoclaw_expert.check_route).
AUTO_ROUTES = {
    'dsh': {'provider': 'asi-cloud', 'model': 'asi1'},
    'autoclaw': {'provider': 'account:zai-individual-coding-plan', 'model': 'GLM-5.3'},
}


def _check_route_tables():
    for backend, provider, model, cls, reason in ROUTE_BILLING:
        if backend not in ROUTED_BACKENDS or cls not in BILLING_CLASSES or not provider or not reason:
            raise ValueError('Invalid ROUTE_BILLING entry')
    if set(AUTO_ROUTES) - set(ROUTED_BACKENDS):
        raise ValueError('AUTO_ROUTES only for routed backends')


def routed(backend):
    """True pour un backend dont la facturation se lit par route (dsh, autoclaw)."""
    return backend in ROUTED_BACKENDS


def route_id(route):
    """Identifiant stable « provider/model » d'une route (faits, journaux)."""
    return '%s/%s' % (route['provider'], route['model'])


def route_billing(backend, provider, model=None):
    """Classe de facturation déclarée d'une route ; « unknown » si non déclarée."""
    exact = [item for item in ROUTE_BILLING
             if item[0] == backend and item[1] == provider and item[2] is not None and item[2] == model]
    if exact:
        return exact[0][3]
    wide = [item for item in ROUTE_BILLING if item[0] == backend and item[1] == provider and item[2] is None]
    return wide[0][3] if wide else 'unknown'


def route_billing_of(backend, route):
    """route_billing pour un dict {provider, model[, effort]} (None -> unknown)."""
    if not isinstance(route, dict):
        return 'unknown'
    return route_billing(backend, route.get('provider'), route.get('model'))


def route_billing_table(backend):
    """Déclarations par route d'un backend, pour reprise_backends (lecture)."""
    return [{'provider': provider, 'model': model, 'billing': cls}
            for name, provider, model, cls, _ in ROUTE_BILLING if name == backend]


def auto_route(backend):
    """Route automatique ÉLIGIBLE d'un backend à routes (copie, sans effort),
    ou None : backend non routé, aucune route déclarée, ou classe hors
    free/included. Un backend à routes sans route automatique éligible n'est
    jamais élu automatiquement."""
    route = AUTO_ROUTES.get(backend)
    if not routed(backend) or not route:
        return None
    if route_billing_of(backend, route) not in ('free', 'included'):
        return None
    return {'provider': route['provider'], 'model': route['model']}
# Retour asynchrone : signalés dans eligible_backends, jamais dispatchés en auto.
ASYNC_RESULT_BACKENDS = tuple(name for name, item in BACKENDS.items() if item['async_result'])

# Migrations de facturation versionnées (#292), appliquées une seule fois par
# routing_events.migrate_declared_billing : (version, canal, ancienne, nouvelle).
# Non destructives : seule une ligne portant exactement l'ancienne valeur
# seedée est modifiée ; une déclaration ou observation différente est conservée.
BILLING_MIGRATIONS = (
    (1, 'ironclaw', 'free', 'paid'),
)


def entry(backend):
    """Entrée complète d'un backend, ou None si inconnu du registre."""
    if not isinstance(backend, str):
        return None
    return BACKENDS.get(backend)


def billing(backend):
    """Classe de facturation déclarée ; « unknown » pour tout inconnu."""
    item = entry(backend)
    return item['billing'] if item else 'unknown'


def known(backend):
    """True seulement si le backend est déclaré dans le registre."""
    return entry(backend) is not None


def safety(backend):
    """Profil d'alignement déclaré ; None pour un backend inconnu du registre."""
    item = entry(backend)
    return item['safety'] if item else None


def privacy(backend):
    """Niveau de confidentialité déclaré ('standard'|'non_private') ; 'standard' pour inconnu."""
    item = entry(backend)
    return item['privacy'] if item else 'standard'


def handler(backend):
    """True seulement si le backend déclaré possède un handler de dispatch."""
    item = entry(backend)
    return bool(item and item['handler'])


def auto_declared(backend):
    """Éligibilité DÉCLARÉE au routage automatique : facturation free/included
    déclarée (celle de la route automatique pour un backend à routes),
    auto_route et retour synchrone. Ne remplace pas l'admissibilité mesurée
    (routing_events) : c'est une condition nécessaire, jamais suffisante."""
    item = entry(backend)
    if not item or not item['auto_route'] or item['async_result']:
        return False
    if routed(backend):
        return auto_route(backend) is not None
    return item['billing'] in ('free', 'included')


def light(backend):
    """True pour un backend local ou léger déclaré (foundation-models) ; un
    backend inconnu est traité comme léger (fail-closed)."""
    item = entry(backend)
    return bool(item['light']) if item else True


def consent_backends():
    """Backends éligibles au consentement opérateur (consent())."""
    return tuple(name for name, item in BACKENDS.items() if item['consent'])


def require_consent_backend(backend):
    """Garde de consentement : même message que la garde historique, source unique."""
    item = entry(backend)
    if item is None or not item['consent']:
        raise ValueError('Explicit supported consent backend required')
    return item


def capability_entry(backend, *, workspace_write_authorized=False):
    """Entrée de snapshot de capacité (forme consommée par coordinator_jobs
    ._authority et coordinator_worker._capability).

    Le registre déclare ce qu'un backend EST ; l'autorisation d'écriture est
    un grant opérateur posé hors registre (#104, lot A) : elle reste False
    sauf paramètre explicite, et refuse tout backend inconnu (fail-closed).
    """
    item = entry(backend)
    if item is None:
        raise ValueError('Unknown backend requested from registry')
    if not isinstance(workspace_write_authorized, bool):
        raise ValueError('Invalid workspace write authorization')
    if workspace_write_authorized and 'implementation' not in item['modes']:
        raise ValueError('Workspace write requires an implementation-capable backend')
    return {'id': backend, 'configured': True, 'modes': list(item['modes']),
            'workspace_write_authorized': bool(workspace_write_authorized)}


_check_route_tables()
