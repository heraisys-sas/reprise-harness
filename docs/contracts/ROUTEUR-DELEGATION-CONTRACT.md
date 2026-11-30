# Spec commune — lot ① routeur : vetos, seuils, quality_index source unique

Branche cible : `autoclaw/routeur-vetos` (travail par codeur sur sa branche : `autoclaw/routeur-vetos-metaai`, `autoclaw/routeur-vetos-autocoder`, base `origin/dev` @ dafc6bc).

## Périmètre (lot ① de l'avis croisé du 25 nov. 2026)
Fichiers en périmètre : `reprise/routing_events.py`, `reprise/external_rankings.py`, `reprise/expert_router.py` (point d'entrée du choix uniquement), `reprise/tests/test_expert_router.py` et/ou un nouveau `reprise/tests/test_route_vetos.py`.
INTERDIT : toucher `reprise/expert_mcp.py` (logique de substitution — 4 constats de revue réservés à l'autre agent), `source/` (Swift), VERSION/CHANGELOG, `build/`.

## État actuel à connaître (code réel, base dafc6bc)
- `external_rankings.METRICS = ('price_per_mtok', 'latency_ms', 'ttft_ms', 'quality_index')` ; sources fermées : artificial-analysis, openrouter, lmarena.
- `route_metrics(db, channel)` : corroboration PAR MODÈLE exigée (≥ 2 sources pour une même métrique) ; divergence > 50 % → `conflict=True` et TOUTES les valeurs externes abandonnées (jamais de moyenne).
- `route_choice(db, channels, automatic=True)` : pré-filtre `routing_events.admissible` → garde les canaux avec `price_per_mtok` non None → prend le moins cher. Sinon None.
- `routing_events.admissible(db, channel, automatic)` : automatic=True → free/included seulement ; paid jamais ; unknown fail-closed.
- `populate_from_quota(db, quota_status)` : codex included seulement si compte connu ET usage ordinaire observé, sinon unknown.
- Routes locales codées : foundation-models=free, ironclaw=free (mais ironclaw jamais admissible en auto côté contrat).
- claude-desktop et claude-code sont DEUX canaux distincts et doivent le rester : aucun aliasing, aucune fusion, classes de facturation déclarées séparément, et au moins un test prouve que les deux apparaissent comme candidats séparés.

## Exigences du lot (à implémenter)
1. **quality_index source unique (directive Olivier)** : la corroboration ≥ 2 sources ne s'applique plus à quality_index. Une source unique suffit (même validation de format et mapping par modèle). Si ≥ 2 sources divergent > 50 % sur quality_index → quality_index seul est abandonné (None), les autres métriques survivent. La corroboration et la règle de divergence > 50 % sans moyenne RESTENT intangibles pour price_per_mtok, latency_ms, ttft_ms. `conflict=True` reste un drapeau d'affichage si au moins une métrique est en conflit. Tests exigés : qualité à 1 source utilisée ; qualité divergente jetée sans tuer le prix ; prix divergent jetant toujours tout (comportement historique inchangé).
2. **Vetos disponibilité** dans `routing_events` : nouvelle fonction `vetos(db, channel, ttl_s=None)` retournant la liste des raisons (vide = pas de veto) :
   - veto `paid`/`unknown` en mode auto (cohérent avec admissible, jamais plus large) ;
   - veto `quota-perime` : un `included` dont la dernière observation de quota date de plus de ttl_s redevient unknown → veto (jamais d'extrapolation) ; ttl_s paramètre, défaut conservateur (ex. 24 h) ;
   - nouveau registre de refus observés : table `route_refusals(channel, reason, ts)` + `record_refusal(db, channel, reason)` + veto `refus-recent` si un refus du canal date de moins d'une durée explicite (cooldown = durée, pas simple préférence d'ordre). AUCUN branchement automatique dans expert_mcp dans ce lot : l'API est exposée, le branchement sera un lot suivant.
   - `vetos` ne doit JAMAIS rendre admissible un canal que `admissible` refuse (vetos = filtre supplémentaire, jamais un passe-droit).
3. **Seuils par classe de tâche** dans `route_choice` : nouveau paramètre optionnel `task_class=None` (valeurs : None/`rapide`/`exigeant`/`interactif`). None = comportement actuel exact (aucune régression pour les appelants existants). `exigeant` : exige quality_index non None et ≥ seuil (seuil constant documenté). `interactif` : exige latency_ms et ttft_ms non None et sous seuils. `rapide` : pas de seuil, mais priorité au local free si corroboré disponible. Après seuils : moins cher parmi les survivants, sinon None (jamais de repli payant, jamais de moyenne).
4. **claude-desktop ≠ claude-code** : test de non-fusion exigé (les deux canaux distincts passent chacun la porte avec leurs propres classes).

## Contrats intangibles (à faire respecter par les tests)
- Jamais de repli payant à l'usage implicite (plans `included` utilisables automatiquement, #310) ; unknown fail-closed en auto ; jamais de moyenne sur données divergentes ; ironclaw jamais en auto ; dsh (#320, route Reprise → DeepSeek Harness, sens inverse de harness_integration) hors choix automatique dans le code actuel (`auto_route=False`) ; politique 30/11 (#310) : choix automatique route par route selon la facturation déclarée (`included` oui, `paid` non), application : lot routeur à venir ; jamais cible ni source d'une substitution sans provider/model nommés à chaque appel ; refus jamais re-substitués ; aucune écriture hors des tables de routage ; libellés sans pluriels « (s) » ; commentaires en français (accents tolérés dans le code, commits FR sans accents).

## Livrables par codeur
- Un patch unifié (diff git) applicable depuis la racine du dépôt, + la liste exacte des tests ajoutés.
- Convention de test : `/Applications/Reprise.app/Contents/Resources/runtime/bin/python3 -m unittest reprise.tests.test_expert_router` puis la suite complète `ci_test.py --parallel 4` en juge de paix.

## Réalisation (25 nov. 2026)
- Implémenté et validé (101 tests OK, juge de paix `ci_test.py --parallel 4` vert) selon la méthode demandée : Meta AI et un sous-agent AutoCoder ont codé en parallèle, comparaison idées/qualité, puis synthèse v3.
- Branches : synthèse retenue `autoclaw/routeur-vetos` @ 58271c0 ; versions parallèles conservées pour revue `autoclaw/routeur-vetos-autocoder` @ 7b28438 et `autoclaw/routeur-vetos-metaai` @ f4078db.
- Apport décisif Meta AI repris en synthèse : la priorité `rapide` au local free s'applique SANS exiger de prix corroboré (l'énoncé « si corroboré disponible » rendait la priorité morte — foundation-models n'a aucune cote externe) ; retombée sur le moins cher si le local est vetôé.
- Le chemin `task_class=None` reste inchangé (verbatim historique) ; `expert_mcp.py` et le manifeste non touchés.

## Branchement record_refusal (lot suivant #258, 25 nov. 2026)
- Observation branchée dans `expert_mcp` : tout refus déclencheur final (`quota_blocked`, `billing_unverified`, `engine_unavailable`, hors portes manifeste définitives) est journalisé via `routing_events.record_refusal` — flag opt-in ou non (l'observation est un fait, pas un choix de routage), borné try/except (ne lève jamais). Trois points d'observation : court-circuit preflight foundation-models (retour anticipé sans tour réel), tour réel dans `call`, refus du backend servi en substitution (attribué au servi, jamais à la cible d'origine). Backend résolu : demandé, sinon `result.backend`, sinon `codex`.
- `chain_candidates` applique désormais le même filtre `vetos()` que `route_choice` : un backend vetôé (refus-recent = cooldown 1800 s, quota-perime = TTL) est sauté au profit du suivant — filtre supplémentaire, jamais un passe-droit.
- Les refus observés ne changent rien au tour courant : refus d'origine inchangé, aucune re-substitution, aucune clé ajoutée au résultat (contrat intangible conservé) ; le veto ne protège que les résolutions suivantes.

## Route Reprise → DeepSeek Harness (#320, 30 nov. 2026)
- Backend `dsh` du registre : `billing='unknown'`, `modes=('expertise',)`, `auto_route=False` (donc dans `NEVER_AUTO_BACKENDS`), `write_capable=False`, session `stdio_thread`. Listé par `eligible_backends` (`veto:never_auto`) quand le pont est configuré (`--dsh-program`), jamais élu par `substitute_for_target` ni `chain_candidates`. Note d'état (30/11, #310) : politique de choix automatique route par route décidée ; code inchangé (`auto_route=False`), application par le lot routeur à venir.
- `attempt_substitution` ne remplace jamais une cible `dsh` défaillante : la route provider/model est nommée par l'appelant ; la changer serait un changement de route implicite.
- Sens : Reprise → DSH (CLI headless `dsh_expert.py`), l'inverse de `harness_integration` (DSH → Reprise via le pont MCP). Contrat du canal : [DELEGATION-CHANNELS](DELEGATION-CHANNELS.md).

## Route Reprise → AutoClaw v2 (#321, 30 nov. 2026)
- Backend `autoclaw` du registre : `billing='unknown'`, `modes=('expertise',)`, `auto_route=False` (donc dans `NEVER_AUTO_BACKENDS`), `write_capable=False`, session `stdio_thread`. Listé par `eligible_backends` (`veto:never_auto`) quand le pont est configuré (`--autoclaw-program`), jamais élu par `substitute_for_target` ni `chain_candidates`, hors `default_chain`. Note d'état (30/11, #310) : politique de choix automatique route par route décidée ; code inchangé (`auto_route=False`), application par le lot routeur à venir.
- `attempt_substitution` ne remplace jamais une cible `autoclaw` défaillante : la route provider/model est nommée par l'appelant ; la changer serait un changement de route implicite. Contrat intangible ajouté : autoclaw jamais en auto, jamais cible ni source d'une substitution.
- Voie retenue : zcode headless d'`AutoClaw2.app` (`node zcode.cjs --prompt=…`), utilisable application fermée, tour borné et vérifiable. Voies écartées : **AutoClaw v1** (OpenClaw) — jeton de gateway régénéré à chaque lancement et lisible seulement via un secret, repli silencieux de la CLI en exécution embarquée si la gateway échoue (aucune preuve du chemin servi) ; **gateway** v1 pour la même raison ; **`zcode app-server`** — protocole stdio interactif (sessions, permissions, événements) qui exigerait un client de protocole complet pour un seul tour, sans gain sur le contrôle strict de la ligne `result` du mode `--prompt`. Aucun lien avec `ironclaw`. Contrat du canal : [DELEGATION-CHANNELS](DELEGATION-CHANNELS.md).

## Classes de facturation et choix automatique (décision 30/11, #310)

Décision opérateur du 30/11/2026 : « payé à l'usage » (`paid`) ne se confond pas avec « plan à coût fixe avec quotas » (`included`). Un plan payé doit être utilisé au maximum.

| Classe | Choix ou repli automatique | Nommée explicitement par un harness |
|---|---|---|
| `free` | oui | oui |
| `included` (plan à coût fixe) | oui | oui |
| `paid` (à l'usage) | **non** | oui |
| `unknown` | **non** (fail-closed) | oui |

Interdit : tout choix ou repli automatique vers une route `paid`. `ironclaw` n'est jamais choisi automatiquement (pas de relais automatique vers IronClaw).

Routes déclarées (facturation déclarée par l'opérateur, 30/11) :

| Route | Facturation déclarée | Choix automatique (politique) |
|---|---|---|
| dsh · Morph (`morph/*`) | `included` (plan) | oui, route par route |
| dsh · Mimo | `included` | oui, route par route |
| dsh · DeepSeek officiel | `paid` (à l'usage) | non |
| autoclaw · Z.ai (Coding Plan) | `included` | oui, route par route |
| `asi1` / `asi1-mini` | `free` (inchangé) | oui |
| autres routes | `unknown` | non |

**État du code** : cette politique est décidée (#310) ; son application dans le code relève du lot routeur à venir. Aujourd'hui `auto_route=False` pour `dsh` et `autoclaw`, et la facturation est déclarée au niveau du backend (`unknown` pour dsh et autoclaw), pas par route.

## Moteur de politique en mode ombre (#325, 30 nov. 2026)

- `chain_candidates`, `substitute_for_target` et l'admission explicite d'`expert_mcp` appellent le moteur Datalog **après** leur décision, sans la modifier (try/except total, journal `policy-shadow.jsonl`). Désactivable par `REPRISE_POLICY_SHADOW=0`.
- Le moteur encode la politique cible de l'opérateur (30/11) : automatique pour `free` et `included`, jamais `paid` ni `unknown` ; seul `ironclaw` jamais élu ; route nommée admise (#310). Le routeur réel n'est pas modifié ici : la divergence `dsh`/`autoclaw` est attendue jusqu'au lot d'alignement.
- Détails, contrat JSON et propositions de règles : [POLICY-ENGINE-CONTRACT](POLICY-ENGINE-CONTRACT.md).
