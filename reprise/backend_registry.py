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
SAFETY_PROFILES = ('standard', 'abliterated')
FIELDS = ('billing', 'modes', 'workspace_write_default', 'write_capable', 'consent',
          'memory_snapshot', 'handler', 'session', 'auto_route', 'async_result', 'safety')

BACKENDS = {
    # Modèle local Apple (AFM) : gratuit par construction, expertise seule au
    # jalon 1, seul backend admettant une sélection mémoire (consentement local).
    'foundation-models': {
        'billing': 'free', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': False, 'consent': True, 'memory_snapshot': True,
        'handler': True, 'session': 'push_only', 'auto_route': True, 'async_result': False,
        'safety': 'standard',
    },
    # codex : facturation unknown par défaut (jamais free par défaut) ;
    # implementation reste déclarée car le mode est prévu par le contrat,
    # mais workspace_write_default reste False : le grant #104 est explicite.
    'codex': {
        'billing': 'unknown', 'modes': ('expertise', 'implementation'),
        'workspace_write_default': False, 'write_capable': True, 'consent': True,
        'memory_snapshot': False, 'handler': True, 'session': 'stdio_thread',
        'auto_route': True, 'async_result': False,
        'safety': 'standard',
    },
    # ironclaw : runtime distant PAYANT (#292 : corrige l'ancienne déclaration
    # « free » qui contredisait expert_router et reprise_backends « Remote
    # IronClaw runtime (paid) ») ; LLM abliteré (sans refus d'alignement,
    # opérateur 29/11) ; appel explicite uniquement, jamais auto ni chaîne.
    'ironclaw': {
        'billing': 'paid', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': False, 'consent': False, 'memory_snapshot': False,
        'handler': True, 'session': 'push_only', 'auto_route': False, 'async_result': False,
        'safety': 'abliterated',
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
        'safety': 'standard',
    },
    'asi1': {
        'billing': 'free', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': False, 'consent': False, 'memory_snapshot': False,
        'handler': False, 'session': None, 'auto_route': True, 'async_result': False,
        'safety': 'standard',
    },
    'asi1-mini': {
        'billing': 'free', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': False, 'consent': False, 'memory_snapshot': False,
        'handler': False, 'session': None, 'auto_route': True, 'async_result': False,
        'safety': 'standard',
    },
    # claude-code : abonnement Claude, crédits payants à désactiver par
    # l'opérateur (porte billing_unverified) : facturation non déclarée.
    # #315 : worker agentique (implementation) dans le worktree d'issue, sous
    # grant opérateur explicite (--claude-code-workspace-write), jamais par défaut.
    'claude-code': {
        'billing': 'unknown', 'modes': ('expertise', 'implementation'), 'workspace_write_default': False,
        'write_capable': True, 'consent': False, 'memory_snapshot': False,
        'handler': True, 'session': 'stdio_thread', 'auto_route': True, 'async_result': False,
        'safety': 'standard',
    },
    # claude-desktop : inclus dans l'abonnement Claude (déclaration opérateur
    # #292) ; retour asynchrone (admission Quick Apply puis submit_result).
    'claude-desktop': {
        'billing': 'included', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': True, 'consent': False, 'memory_snapshot': False,
        'handler': True, 'session': 'durable_taskstore', 'auto_route': True,
        'async_result': True,
        'safety': 'standard',
    },
    # metaai : session Meta AI gratuite (déclaration opérateur #292) ; retour
    # asynchrone par pont fichiers (admission puis wait_result).
    'metaai': {
        'billing': 'free', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': True, 'consent': False, 'memory_snapshot': False,
        'handler': True, 'session': 'durable_taskstore', 'auto_route': True,
        'async_result': True,
        'safety': 'standard',
    },
    # dsh : DeepSeek Harness en destination (#320, sens Reprise → DSH, CLI
    # headless). Route provider/model nommée à chaque appel ; facturation de la
    # route inconnue (traitée comme payante, admise seulement nommée) ; appel
    # explicite uniquement, jamais élu ni substitué ; lecture seule à ce lot.
    'dsh': {
        'billing': 'unknown', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': False, 'consent': False, 'memory_snapshot': False,
        'handler': True, 'session': 'stdio_thread', 'auto_route': False, 'async_result': False,
        'safety': 'standard',
    },
    # autoclaw : AutoClaw v2 en destination (#321, zcode headless, application
    # fermée). Route provider/model nommée à chaque appel ; facturation de la
    # route inconnue (admise seulement nommée) ; appel explicite uniquement,
    # jamais élu ni substitué ; lecture seule (--mode plan, outils d'écriture retirés).
    'autoclaw': {
        'billing': 'unknown', 'modes': ('expertise',), 'workspace_write_default': False,
        'write_capable': False, 'consent': False, 'memory_snapshot': False,
        'handler': True, 'session': 'stdio_thread', 'auto_route': False, 'async_result': False,
        'safety': 'standard',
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
# Jamais élus automatiquement (expert_router.NEVER_AUTO_BACKENDS).
NEVER_AUTO_BACKENDS = tuple(name for name, item in BACKENDS.items() if not item['auto_route'])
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


def handler(backend):
    """True seulement si le backend déclaré possède un handler de dispatch."""
    item = entry(backend)
    return bool(item and item['handler'])


def auto_declared(backend):
    """Éligibilité DÉCLARÉE au routage automatique : facturation free/included
    déclarée, auto_route et retour synchrone. Ne remplace pas l'admissibilité
    mesurée (routing_events) : c'est une condition nécessaire, jamais suffisante."""
    item = entry(backend)
    return bool(item and item['auto_route'] and not item['async_result']
                and item['billing'] in ('free', 'included'))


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
