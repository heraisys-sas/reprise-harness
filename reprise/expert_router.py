"""Routeur de repli de délégation : substitution automatique entre backends.

Motifs empruntés au routeur LiteLLM (chaînes de repli ordonnées, cooldown
par cible comme PRÉFÉRENCE d'ordre — jamais comme assertion d'indisponibilité) :
https://docs.litellm.ai/docs/router/learn/reliability
https://docs.litellm.ai/docs/routing

Anti-patterns expressément NON adoptés (LiteLLM les documente, nous les
refusons) :
- réessayer la même cible après un refus de quota (quota refusé = travail
  conservé, continuation native sur la route d'origine, cf.
  docs/contracts/QUOTA-CONTINUATION-CONTRACT.md) ;
- repli vers une route payante (aucune facturation implicite).

Déclencheurs (opérateur, arbitrés) : les trois statuts `quota_blocked`,
`billing_unverified`, `engine_unavailable`. EXCEPTION NON NÉGOCIABLE : les
trois portes manifeste (backend désactivé, déclaré sans handler, inconnu du
manifeste) restent des refus définitifs — jamais substitués.

Zéro dépendance : stdlib uniquement.
"""
import backend_registry

TRIGGER_STATUSES = ('quota_blocked', 'billing_unverified', 'engine_unavailable')
# Exclusion contractuelle (#292 : dérivée du registre, champ auto_route) :
# ironclaw seul (décision opérateur 30/11, #310), jamais élu automatiquement.
# dsh et autoclaw sont élus ROUTE PAR ROUTE : seulement via leur route
# automatique déclarée free/included (backend_registry.auto_route).
NEVER_AUTO_BACKENDS = backend_registry.NEVER_AUTO_BACKENDS
# Canaux à retour asynchrone (admission puis wait_result) : signalés dans
# eligible_backends, jamais dispatchés automatiquement (#288).
ASYNC_RESULT_BACKENDS = backend_registry.ASYNC_RESULT_BACKENDS


MANIFEST_GATE_REASON_CODES = frozenset(('manifest_disabled', 'manifest_no_handler', 'manifest_unknown'))


def _manifest_gate_refusal(result):
    """True si le résultat est l'un des trois refus manifeste définitifs
    (#258 lot 2) : ces refus ne sont JAMAIS substitués."""
    return result.get('reason_code') in MANIFEST_GATE_REASON_CODES


def _policy_shadow(bridge, point, requested, choice, chain=None, configured=None):
    """#325 : mode ombre. Observe la décision automatique déjà prise ; ne la
    modifie jamais, ne lève jamais (import compris) ; aucune valeur retournée."""
    try:
        import policy_shadow
        policy_shadow.observe_bridge(bridge, point, 'automatic', requested, {'choice': choice},
                                     chain=chain, configured=configured)
    except Exception:
        pass


def handled_backends():
    return backend_registry.HANDLER_BACKENDS


def foundation_models_ready():
    import apple_expert
    return apple_expert.configured()


def _configured_backends(bridge):
    """Backends avec handler ET configurés sur CE pont (les mêmes conditions
    que les portes de connexion de _call), dans l'ordre du manifeste. Un
    backend non configuré n'est pas un candidat : la substitution évite les
    portes de connexion prévisibles."""
    configured = []
    for backend in handled_backends():
        if backend == 'codex' and bridge.program:
            configured.append(backend)
        elif backend == 'claude-code' and bridge.claude_program:
            configured.append(backend)
        elif backend == 'dsh' and getattr(bridge, 'dsh_program', None):
            # #320/#310 : élu seulement via sa route automatique (auto_route_ready).
            configured.append(backend)
        elif backend == 'claude-desktop' and bridge.desktop_tasks is not None:
            configured.append(backend)
        elif backend == 'chatgpt' and bridge.chatgpt_configured and bridge.chatgpt_tasks is not None:
            configured.append(backend)
        elif backend == 'foundation-models' and foundation_models_ready():
            configured.append(backend)
        elif backend == 'metaai' and bridge.metaai_values \
                and bridge.metaai_values.get('enabled', True) is not False \
                and bridge.metaai_tasks is not None:
            configured.append(backend)
        elif backend == 'autoclaw' and getattr(bridge, 'autoclaw_program', None):
            # #321/#310 : élu seulement via sa route automatique (auto_route_ready).
            configured.append(backend)
        elif backend == 'antigravity-app' and getattr(bridge, 'antigravity_app', None):
            configured.append(backend)
        elif backend == 'antigravity-cli' and getattr(bridge, 'antigravity_cli_program', None):
            configured.append(backend)
    return configured


def auto_route_ready(bridge, backend):
    """Backend à routes (dsh, autoclaw) : route automatique ÉLIGIBLE (déclarée,
    free/included) et, pour autoclaw, présente et activée dans le builtin de
    l'application installée ; None sinon. Pour dsh, la présence du provider
    dans le profil reprise-dsh n'est pas vérifiable sans lire ~/.dsh : une
    route absente échoue au tour (jamais re-substituée). Autres backends :
    toujours {} (aucune route à injecter)."""
    if not backend_registry.routed(backend):
        return {}
    route = backend_registry.auto_route(backend)
    if route is None:
        return None
    if backend == 'autoclaw':
        try:
            import autoclaw_expert
            autoclaw_expert.check_route(getattr(bridge, 'autoclaw_program', None),
                                        route['provider'], route['model'])
        except Exception:
            return None
    return route


def _manifest_admits(bridge, backend):
    entry = (bridge.experts or {}).get(backend)
    return entry is None or entry.get('enabled', True)


def excluded_backends(bridge, exclude=None):
    """Ensemble des backends exclus : appelant, chaîne active (#661) et exclusion locale."""
    excluded = set()
    caller = getattr(bridge, 'caller_backend', None)
    if isinstance(caller, str) and caller:
        excluded.add(caller)
    for item in (getattr(bridge, 'call_chain', None) or ()):
        if isinstance(item, str) and item:
            excluded.add(item)
    if isinstance(exclude, str) and exclude:
        excluded.add(exclude)
    elif exclude is not None:
        for item in exclude:
            if isinstance(item, str) and item:
                excluded.add(item)
    return excluded


def _exclude(bridge, requested_backend, configured, exclude=None):
    """Filtre les candidats : cible défaillante, appelant/chaîne (#661), ironclaw (contractuel),
    canal asynchrone, backend désactivé dans le manifeste courant."""
    blocked = excluded_backends(bridge, exclude)
    if isinstance(requested_backend, str) and requested_backend:
        blocked.add(requested_backend)
    candidates = []
    for backend in configured:
        if backend in blocked or backend in NEVER_AUTO_BACKENDS:
            continue
        if backend in ASYNC_RESULT_BACKENDS:
            continue
        if not _manifest_admits(bridge, backend):
            continue
        if auto_route_ready(bridge, backend) is None:
            continue  # backend à routes sans route automatique éligible
        candidates.append(backend)
    return candidates


def substitute_for_target(bridge, requested_backend, exclude=None, task_class=None):
    """Choisit le meilleur remplaçant pour une cible défaillante : candidats
    configurés et admissibles (free/included), ordonnés par
    external_rankings.route_choice (prix corroboré le plus bas, sinon premier
    candidat free/included de capacité comparable sans prix, jamais un
    backend léger comme foundation-models, #310) ; None si
    aucun candidat mesurable (refus d'origine inchangé). task_class (lot ①)
    est passée telle quelle à route_choice ; branchement automatique hors
    périmètre de ce lot."""
    import external_rankings
    import routing_events
    configured = _configured_backends(bridge)
    blocked = excluded_backends(bridge, exclude)
    if isinstance(requested_backend, str) and requested_backend:
        blocked.add(requested_backend)
    candidates = _exclude(bridge, requested_backend, configured, exclude)
    considered = [backend for backend in configured if backend not in blocked]
    # Vetos refus-recent / quota-perime, comme chain_candidates (#298) :
    # route_choice ne les applique pas quand task_class est None.
    candidates = [backend for backend in candidates if not routing_events.vetos(bridge.db, backend)]
    if not candidates:
        _policy_shadow(bridge, 'substitute_for_target', considered, None, configured=considered)
        return None
    served = external_rankings.route_choice(bridge.db, candidates, automatic=True,
                                            task_class=task_class)
    _policy_shadow(bridge, 'substitute_for_target', considered, served, configured=considered)
    return served


def chain_candidates(bridge, chain, exclude=None, allow_async=False):
    """Résout une chaîne au temps T : premier backend admissible
    (admissible(automatic=True)) ET configuré ET non exclu ET sans veto
    (refus-recent / quota-perime — même filtre que route_choice, lot 3 #258),
    dans l'ordre déclaré. `allow_async=True` autorise les backends à retour
    asynchrone (ex. `metaai` sur choix initial `batch`/`review`, #827) ;
    la substitution post-échec conserve `allow_async=False`. Retourne None si aucun."""
    import routing_events
    # Backend à routes sans route automatique éligible = non configuré pour
    # l'automatique (même lecture pour le moteur de politique en ombre).
    configured = {backend for backend in _configured_backends(bridge)
                  if auto_route_ready(bridge, backend) is not None}
    blocked = excluded_backends(bridge, exclude)
    chosen = None
    for backend in chain or []:
        if backend in NEVER_AUTO_BACKENDS or backend in blocked:
            continue
        if backend in ASYNC_RESULT_BACKENDS and not allow_async:
            continue
        if backend not in configured or not _manifest_admits(bridge, backend):
            continue
        ok, _ = routing_events.admissible(bridge.db, backend, True)
        if not ok:
            continue
        if routing_events.vetos(bridge.db, backend):
            continue  # refus-recent / quota-perime : même filtre que route_choice
        chosen = backend
        break
    considered = list(dict.fromkeys(backend for backend in chain or [] if backend not in blocked))
    _policy_shadow(bridge, 'chain_candidates', considered, chosen, chain=considered, configured=configured)
    return chosen


def eligible_backends(bridge, failed, explicit=True):
    """Backends éligibles signalés dans un refus déclencheur (#288 point 1).

    Fonction pure : lectures seules (admissibilité, vetos, métriques), aucun
    dispatch, aucun _call, aucune écriture. Par backend configuré sur ce pont
    (hors cible défaillante et hors backend désactivé dans le manifeste — les
    portes manifeste ne sont jamais proposées) :
    - billing : classe mesurée par admissible(automatic=False) ; pour un
      backend à routes, classe de sa route automatique (auto_route : la route
      qu'un choix automatique servirait, None si aucune n'est éligible) ;
    - explicit_ok : un appel explicite nommant ce backend serait admis ;
    - auto_excluded_reason : None si le backend serait élu par le même
      chemin automatique, sinon la première raison, dans l'ordre déterministe
      async_channel → veto:never_auto → billing_unknown → veto:<raison> →
      auto_route_unavailable →
      light_without_price (cible explicite : backend léger/local sans prix
      corroboré) / not_in_default_chain (sans cible : chain_candidates suit
      la chaîne). Cible explicite : aucun prix exigé d'une route free/included
      de capacité comparable (#310 ; un candidat au prix corroboré est préféré).
    Un prix absent ne vaut jamais zéro."""
    import external_rankings
    import routing_events
    chain = list(getattr(bridge, 'default_chain', None) or [])
    listed = []
    blocked = excluded_backends(bridge, failed)
    for backend in _configured_backends(bridge):
        if backend in blocked or not _manifest_admits(bridge, backend):
            continue
        allowed, billing = routing_events.admissible(bridge.db, backend, False)
        reason = None
        if backend in ASYNC_RESULT_BACKENDS:
            reason = 'async_channel'
        elif backend in NEVER_AUTO_BACKENDS:
            reason = 'veto:never_auto'
        elif billing == 'unknown':
            reason = 'billing_unknown'
        else:
            vetoed = [item for item in routing_events.vetos(bridge.db, backend) if item != 'unknown']
            if vetoed:
                reason = 'veto:' + vetoed[0]
            elif auto_route_ready(bridge, backend) is None:
                reason = 'auto_route_unavailable'  # route automatique absente du builtin AutoClaw
            elif (explicit and backend_registry.light(backend)
                  and external_rankings.route_metrics(bridge.db, backend)['price_per_mtok'] is None):
                # #310 : un backend léger/local n'est jamais servi sans prix
                # corroboré en substitution d'une cible explicite.
                reason = 'light_without_price'
            elif not explicit and backend not in chain:
                reason = 'not_in_default_chain'
        item = {'backend': backend, 'billing': billing, 'explicit_ok': bool(allowed),
                'auto_excluded_reason': reason,
                # Profil déclaré (registre) : un appel explicite d'un
                # backend abliteré (ironclaw) ou non privé (antigravity-cli) en avertit toujours.
                'safety': backend_registry.safety(backend)}
        if backend_registry.privacy(backend) != 'standard':
            item['privacy'] = backend_registry.privacy(backend)
        if backend_registry.routed(backend):
            item['auto_route'] = auto_route_ready(bridge, backend)
        listed.append(item)
    return listed


def is_trigger(result):
    """True si le résultat est un refus déclencheur (3 statuts arbitrés),
    hors portes manifeste définitives."""
    if not isinstance(result, dict):
        return False
    if _manifest_gate_refusal(result):
        return False
    return result.get('status') in TRIGGER_STATUSES


def trace_substitution(bridge, tool, requested_backend, served_backend, level=None,
                       request_key=None, thread_id=None, reason=None,
                       requested_route=None, served_route=None):
    """Journalise une substitution effective : event routing_substituted avec
    requested_route ET served_route non nuls (CHECK schema routing_events v4 ;
    les routes journalisées sont des dicts, ex. {'backend': 'codex'}). Pour un
    backend à routes, provider/model sont ajoutés (#310 : jamais silencieux)."""
    import routing_events
    return routing_events.record(bridge.db, 'routing_substituted', tool, served_backend,
                                 requested={'backend': requested_backend, **(requested_route or {})},
                                 served={'backend': served_backend, **(served_route or {})},
                                 level=level, request_key=request_key,
                                 thread_id=thread_id,
                                 account_key=bridge._account_key(served_backend),
                                 admissibility='granted', reason=reason)


def annotate(result, requested_backend, served_backend, requested_detail=None, served_detail=None,
             reason=None, served_billing=None, price_basis=None):
    """Marque un résultat substitué : jamais silencieux. Reçu (#310) : route
    demandée, route servie, motif (substitution_reason = refusal:<cause>),
    facturation de la route servie (served_billing) et price_basis
    (corroborated = prix externe corroboré, none = route free/included servie
    sans prix). Pour un backend à routes, la route nommée et la route servie
    (provider, model, classe) sont portées à part (requested_route_detail,
    served_route_detail) ; requested_route/served_route restent des noms."""
    out = dict(result, automatic_fallback=True,
               requested_route=requested_backend, served_route=served_backend)
    if reason:
        out['substitution_reason'] = reason
    if served_billing:
        out['served_billing'] = served_billing
    if price_basis:
        out['price_basis'] = price_basis
    if requested_detail:
        out['requested_route_detail'] = dict(requested_detail)
    if served_detail:
        out['served_route_detail'] = dict(served_detail)
    return out
