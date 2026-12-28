# Connaissance des quotas — lot du 21 octobre 2026

Ce lot observe des métadonnées et conserve leur provenance. Il ne décide d’aucune reprise, admission ou sélection de moteur. Le registre de délégation livré dans `3bae737` reste en place. La garde fournisseur Codex, dont sa réserve de 5 % et son refus des mesures inconnues, est inchangée.

## Parcours livré

- CLI : `reprise quota-status --engine codex-server` consulte le dernier état local ; `--refresh` demande explicitement une lecture native de métadonnées. `--socket` choisit une route explicite. Sans option, la configuration Codex enregistrée est utilisée, puis le socket natif par défaut ; aucune bascule vers un autre transport n’est tentée.
- `--engine codex-cli --refresh` utilise le lecteur stdio existant, sans lancer de tour. C’est un contexte distinct du socket propriétaire ; `CODEX_HOME` entre dans son identité de route, sans lecture de fichier d’authentification.
- MCP : `reprise_quotas({"engine":"codex-server","refresh":true})`. Sans `refresh`, lecture du registre uniquement. La route du pont est utilisée ; ce point d’entrée ne donne pas de choix libre de socket/profil. Aucune clé de demande d’inférence n’est requise pour cette lecture.
- Reprise native : bouton **Lire les quotas**, lecture explicite du socket configuré. Les actualisations ordinaires relisent seulement le registre pour recalculer sa fraîcheur. Aucun polling fournisseur supplémentaire n’est activé.
- Claude Desktop et Harness ont une route consultable, mais une actualisation retourne `quota_source_not_implemented` et un quota inconnu. Claude Code a un lecteur local depuis #15 (section « Claude Code : cache local » ci-dessous). `--profile` identifie le profil Harness explicitement choisi ; ni son fournisseur ni son compte ne sont déduits de ce nom. L’alias Codex automatique est refusé : choisir le transport à observer.

Les observations sont privées dans `tasks.sqlite` pour le CLI/l’app et `expert.sqlite` pour le pont MCP. Ces deux installations ne partagent pas implicitement leur état. Aucun enregistrement brut de réponse, identifiant de compte, email, token ou contenu de conversation n’est persisté dans ce nouveau registre. La clé locale de pseudonymisation et les observations ne sont pas exportées par `share`.

## Identité et preuve

Chaque observation possède un identifiant SQLite, sa route opaque, son moteur, son fournisseur effectivement établi, son profil lorsqu’explicite, sa source, sa date de lecture et les fenêtres rapportées. Les champs absents restent `null`. Le fournisseur est établi pour la source native de limites ChatGPT Codex ; les autres moteurs ne reçoivent pas un fournisseur supposé à partir de leur nom.

Pour Codex, seul `account/rateLimits/read.accountId`, dans **la même réponse que les limites**, établit l’identité du compte de la mesure. Il n’y a ni jointure par email ni lecture du stockage d’authentification. Ce champ n’est pas présent dans toutes les versions : s’il manque, l’identité demeure inconnue et les fenêtres sont limitées à l’observation de route. Le contexte actif peut changer après la lecture ; une observation récente ne prouve pas à elle seule le compte actuellement sélectionné.

Les clés compte/pool/route/profil sont des HMAC-SHA-256 avec un sel aléatoire local au registre, conservé pour les redémarrages. Elles sont pseudonymes, pas anonymes. Deux registres indépendants ne se rapprochent pas par ces clés. Un `quota_pool_key` nécessite fournisseur + compte prouvé + identifiant de pool rapporté. Deux routes ne partagent un pool que si les mêmes preuves de compte et de pool sont présentes. Une clé de carte et un `limitId` contradictoires ou invalides ne deviennent pas une identité connue.

À partir des lots #167–#168, les nouvelles écritures du journal de routage refusent une identité compte/pool mal formée et `routing_events.setup()` nettoie **une fois par base** les champs historiques mal formés, même si `user_version` est déjà récent. Une clé de forme admissible est un texte hexadécimal minuscule de 64 caractères ; **sa forme ne démontre pas** qu'elle provient réellement de `quota_knowledge`. Pour les événements, seul `account_key` invalide est remis à `NULL` : identifiant d'événement, reçu, demande et état terminal sont conservés. Toute déclaration d'admissibilité portant un compte ou pool invalide est révoquée vers `unknown` avec les deux identités remises à `NULL` ; l'horodatage historique `updated_at` est conservé. La transaction inscrit aussi un marqueur `routing_meta.legacy_opaque_identity_scrub_v1` ne contenant **que deux nombres agrégés** (`events_redacted`, `admissibility_revoked`), sans contenu ni identité. Une interruption annule nettoyage et marqueur pour permettre une nouvelle tentative. L'absence de valeur suspecte dans les enregistrements SQL actifs **ne garantit pas** l'effacement physique des anciennes pages, journaux WAL, sauvegardes ou archives : leur traitement relève d'une opération distincte de maintenance et ne doit pas être lancé à l'insu de l'opérateur.

La carte `rateLimitsByLimitId` est prioritaire, y compris lorsqu’elle est vide. Le champ historique `rateLimits` n’est utilisé que lorsque cette carte est absente ou `null` ; il n’ajoute jamais une deuxième mesure du même pool. Un champ historique sans `limitId` ne permet pas d’inventer un pool. Les entrées invalides sont écartées et la couverture partielle est signalée.

`ordinary_usage_allowed_observed` est un booléen strict ou `null`, conservé à sa portée native de réponse. Ce n’est pas une permission calculée par pool. Les pourcentages de fenêtre sont validés indépendamment : booléens, chaînes, valeurs non finies et hors `[0,100]` sont inconnus. Un zéro valide reste zéro. Durée et reset sont facultatifs et ne conditionnent pas la conservation du pourcentage. Aucun nom de fenêtre ne fixe une durée supposée.

## Fraîcheur et échec

`observed_at` date la fin de la lecture locale, pas la dernière mesure du fournisseur. `source_observed_at` est inconnu pour cette API. La consultation calcule `recent_read`, `stale`, `clock_skew`, `reset_elapsed` ou `unobserved`, avec un âge maximal local de 300 secondes exposé dans la réponse. Cette durée est une convention d’observation, **pas un quota ni une garantie de fraîcheur du cache fournisseur**.

**Moteur sans lecteur natif (#54)** : pour `harness-cli`, Reprise ne sait lire aucun compteur. `reprise_quotas` répond `knowledge: "not_exposed"` et `quota_source: null`, et `refresh` ne lit ni n'enregistre rien. `unknown` reste réservé aux routes lisibles pas encore observées ou mal attribuées. La connaissance de ces routes vient seulement des refus observés à l'usage (#59) ; aucun plafond n'est imposé.

**Connaissance au moment du refus (#20)** : un refus `quota_blocked` de la route Codex porte `quota_at_refusal`, tiré de la lecture `account/rateLimits/read` qui a motivé le refus (aucun appel supplémentaire, aucun identifiant de compte). Il contient `knowledge: "at_refusal"`, `observed_at`, `ordinary_usage_allowed`, les `pools` avec leurs fenêtres (`used_percent`, `resets_at`, `duration_minutes`) et `retry_not_before`. `retry_not_before` est la dernière échéance parmi les fenêtres du pool `codex` qui bloquent (au-delà de la réserve de 5 %). Il vaut `null` si une fenêtre bloquante n'a pas d'échéance ou si le refus ne s'explique par aucune fenêtre (`ordinaryUsageAllowed` faux). C'est une indication pour programmer la reprise, pas une garantie de disponibilité.

Un reset dépassé rend l’état actuel inconnu ; il ne signifie ni « épuisé » ni « renouvelé ». Une nouvelle tentative de lecture échouée devient le dernier état inconnu, sans réutiliser silencieusement une ancienne réussite. La dernière réussite reste conservée dans l’historique, référencée séparément avec `historical_only:true`. Le registre n’en déduit aucune nouvelle date de reprise. Les fenêtres et leurs pourcentages conservés sont toujours des observations, pas une promesse de capacité actuelle ; `effective_remaining_percent` reste `null`.

Consommation observée, crédit monétaire, budget choisi et quota fournisseur sont distincts. Ce lot ne convertit ni les tokens, ni le coût déclaré, ni les crédits, ni les anciens compteurs d’appels en quota restant. Les champs de budget et de consommation ne sont pas alimentés par la collecte de limites. Aucun plafond local quotidien n’est réintroduit.

## Compteur de cinq heures signalé

Le 21/10, l’utilisateur a signalé la fenêtre de cinq heures affichée expirée avec une date de reprise fausse (précision après avoir initialement évoqué la fenêtre hebdomadaire). La cause exacte de la version testée n’a pas été reproduite visuellement. Trois défauts établis dans les sources ont été corrigés : la dernière mesure globale des journaux était présentée comme « quota du compte » sans attribution ; tout reset passé devenait « épuisé » ; seul l’horaire du reset était affiché. Le pourcentage disparaissait aussi si le reset était absent.

La carte principale utilise désormais le registre et une lecture explicite. Les journaux restent dans un volet séparé « compte non attribué ». Le libellé « cinq heures » exige une durée rapportée de 300 minutes ; le libellé hebdomadaire exige 10 080 minutes. Un reset passé donne « mesure périmée » et quota actuel inconnu ; le reset, lorsqu’il existe, affiche date et heure locales complètes. C’est un reset déclaré par la source, jamais une date de reprise garantie. L’app est compilée sans être relancée ; la confirmation visuelle dans une nouvelle exécution reste à faire.

## Sources effectivement vérifiées

| Source | Vérification et portée |
|---|---|
| CLI installé `0.163.0-alpha.10.2` | `codex app-server generate-json-schema --out …` : `GetAccountRateLimitsResponse.accountId`, `ordinaryUsageAllowed`, carte des pools ; fenêtres `usedPercent`, `windowDurationMins`, `resetsAt`. Les schémas sont générés depuis le binaire, sans authentification ni inférence. |
| Socket Codex existant | Une lecture supervisée réelle `initialize` → `initialized` → `account/rateLimits/read` a confirmé `accountId` et un pool `codex`, fenêtres de 300 et 10 080 minutes, pourcentages et resets présents. Sortie expurgée ; compte brut non affiché ni conservé. Aucun lancement/redémarrage de daemon. |
| `quota.py`, `codex_rpc.py`, `codex_expert.py`, `owner_route.py`, `scheduler.py` | Inventaire des lecteurs existants. Le cache global de `scheduler_meta` n’est pas une preuve multi-compte ; sa politique n’est pas migrée dans ce lot. |
| `~/.codex/sessions/…` | Trois fichiers récents échantillonnés de façon bornée, uniquement champs de quota : `limit_id`, `primary/secondary.used_percent/window_minutes/resets_at`, crédits et contrôles monétaires distincts. Pas d’identité de compte de la mesure établie. Aucun collecteur supplémentaire de conversations n’est installé. |
| `~/.codex/state_5.sqlite` | Schémas de `threads`, `projects`, `project_roots` et relations consultés. `creator_account_id`/`creator_user_id` existent mais leurs valeurs n’ont pas été lues : le créateur d’un travail n’établit pas le compte fournisseur courant. |
| `~/.codex/logs_2.sqlite`, logs Desktop | Arborescence et schéma technique seulement, sans corps de journaux ni identifiants. Aucune table spécialisée de quotas démontrée. |
| Claude Code/Desktop | `detect.py` reconnaît une erreur `rate_limit_error` ; inventaire antérieur de `rate_limit_event` sans schéma de compte/pool validé ici. Les adaptateurs d’expertise gardent `quota_remaining:null`. Quick Apply n’est pas une sonde de quota. |
| DSH | `harness-events.cjs`, `detect.py` : `QUOTA`, `ACCOUNT_QUOTA`, `RATE_LIMIT` sont des symptômes de refus. `tools/harness_usage.py` et `usage_report.py` décrivent tokens/cache/coût, pas quota restant. Le profil est une route, pas une preuve de compte/pool. |
| Futurs adaptateurs | Aucune identité, limite ou échéance déduite d’un nom de produit ou de modèle. Source structurée et portée à valider avant collecte. |

La [documentation officielle OpenAI App Server](https://learn.chatgpt.com/docs/app-server#6-rate-limits-chatgpt) distingue la carte multi-pool du champ historique et définit le pourcentage consommé, la durée en minutes et le reset Unix en secondes. Le champ d’identité de notre adaptation est justifié par le schéma du binaire installé, et non supposé depuis un exemple documentaire. Les preuves locales ne démontrent pas les capacités de versions non testées ni la portée d’un quota Claude ou DSH.

## Validation

`tests/test_quota_knowledge.py` couvre identité manquante/changée, routes et homes CLI distincts, redémarrage, pseudonymisation et liste blanche, pools multiples/incohérents, carte vide/ancienne, valeurs invalides, reset absent/passé, données périmées, horloge incohérente, échec après réussite et absence de commande d’inférence. Les gardes et tests du scheduler existant restent exécutés séparément dans la suite complète.

Validation finale : **297 tests, OK, 1 skipped**, suite complète hors sandbox (les tests de sockets existants requièrent cet accès). Les 21 tests ciblés de connaissance passent aussi séparément. `sh native-install` et `swiftc -parse` réussissent, sans `--open` ni relance. `py_compile` et `git diff --check` passent. Une sonde réelle de métadonnées du socket existant a été exécutée avec sortie expurgée ; aucune inférence ni aucun repli payant. Les `ResourceWarning` de fixtures déjà présentes ne sont pas des échecs. Confirmation visuelle des compteurs dans une nouvelle exécution encore à faire.

## Échéance et observation

L'échéance lue dans un journal est une donnée d'événement, pas la preuve d'un état courant : l'interface affiche sa provenance, l'heure de lecture et l'incertitude de fraîcheur. La lecture du journal ne déclenche ni reprise, ni inférence, ni modification du registre.

**Distinction normative (#10, #173)** : `current_quota_status: unknown` signifie que la disponibilité **actuelle** n'est pas établie ; ce n'est pas une contre-preuve d'une interruption explicitement classée `rate_limit` / `exceeded_limit` dans un journal natif. La preuve doit être rattachée au bon Desktop, chat et compte/pool lorsqu'ils sont identifiés. L'interruption admissible peut être conservée puis tentée à l'échéance annoncée sans lecture supplémentaire du quota. Voir [QUOTA-CONTINUATION-CONTRACT](QUOTA-CONTINUATION-CONTRACT.md). Une mesure d'une autre instance Desktop ne doit jamais autoriser ou interdire silencieusement la reprise de ce chat.

## Claude Code : cache local et quotas sans abonnement Pro (#15, 30/11/2026)

**Source.** La source retenue est `~/.claude.json`, écrit par Claude Code et lisible même quand aucune application n'est lancée. Le module `reprise/claude_code_quota.py` le lit en lecture seule, de façon bornée et tolérante. Un JSON tronqué (fichier en cours de réécriture) est relu brièvement, puis devient `source_status: truncated`, donc un quota inconnu. Champs lus :
- `cachedUsageUtilization.fetchedAtMs` : epoch en millisecondes ;
- `cachedUsageUtilization.accountUuid` ;
- `utilization.five_hour` et `utilization.seven_day` : `utilization` entière de 0 à 100 et `resets_at` en ISO 8601 avec décalage ;
- `oauthAccount.accountUuid`, `organizationUuid`, `organizationType` et `billingType`.

Ce format a été constaté le 30/11 sur Claude Code 2.1.x (structure seulement, valeurs non recopiées). Les autres sous-clés (`extra_usage`, `limits`, `spend`…) ne sont pas utilisées.

**Ce qui n'est jamais fait.**
- Aucune écriture de `~/.claude.json` ni de `settings.json`.
- Aucune lecture du Keychain, de `.credentials.json` ou d'un token.
- Aucune modification de la statusline, aucun appel réseau par Reprise elle-même.
- Aucun tour de modèle : le CLI `claude` n'est lancé que pour la demande de relevé ci-dessous.
- Le `config.json` de Claude Desktop n'est **pas** lu : il contient un cache de tokens OAuth.

**Rafraîchissement (#612).** Claude Code ne met ce cache à jour que lorsqu'il lit lui-même l'usage ; il peut donc rester plusieurs jours sans bouger pendant que des sessions tournent (constaté le 28/12). `claude_code_quota.refresh_usage` demande un relevé à Claude Code quand le cache a plus de 7 minutes (demande opérateur 28/12, #612 ; le lancement du CLI, exclu le 30/11, est un choix d'agent, à valider) :
- commande `claude --print` en `stream-json`, avec la seule requête de contrôle `get_usage` (les données de `/usage`), puis fin de l'entrée ; aucun message, donc aucun tour de modèle ni coût, et aucune session enregistrée ;
- environnement en liste blanche, sans clé API ; Claude Code garde ses identifiants et réécrit lui-même son cache, que Reprise relit ensuite ;
- au plus une demande toutes les 7 minutes (tick et relecture par l’app prennent jusqu’à 2 minutes de plus), 30 minutes après un échec, 30 secondes pour le bouton « Lire les quotas » (`reprise claude-quota-status --refresh`) ; 20 secondes au plus par demande ;
- rien n'est lancé sans connexion claude.ai (clé API ou CLI déconnecté).

La requête `get_usage` est déclarée expérimentale par le SDK de Claude Code. Si elle change, le statut de `scheduler_meta.claude_usage_refresh` le montre et l'affichage revient aux relevés disponibles.

**Persistance.** `quota_knowledge.Registry.record_claude_code` enregistre une liste blanche :
- pour chaque fenêtre, `utilization`, `resets_at` et la durée ;
- `fetched_at` ;
- `account_key` et `organization_key`, des HMAC locaux de `Registry.opaque`, le même mécanisme que pour Codex ;
- le plan, le mode d'authentification, la source, l'état du compte et des codes d'anomalie.

Aucun UUID, email, nom ni nom d'organisation n'entre dans SQLite. Un cache inchangé n'ajoute pas de ligne.

**Fraîcheur : 10 minutes, calculées sur `fetchedAtMs` et jamais sur le mtime.** Les états sont recalculés à chaque consultation :
| État | Condition | Affichage |
|---|---|---|
| `fresh` | relevé de moins de 10 min et échéance future | pourcentage et échéance |
| `stale_lower_bound` | relevé périmé, échéance future | jauge atténuée « au dernier relevé », « ≥ X %, relevé il y a N » (l'usage ne fait que croître dans une fenêtre) |
| `reset_elapsed` | échéance passée | « fenêtre réinitialisée à HH:MM, usage depuis inconnu » : jamais l'ancienne valeur |
| `unknown` | valeur invalide, échéance absente sur un relevé périmé, horloge incohérente | pas de jauge |

**Plusieurs comptes.** Chaque relevé est indexé par le HMAC de `accountUuid`.
- Si `cachedUsageUtilization.accountUuid` diffère de `oauthAccount.accountUuid`, on obtient `account_status: mismatch` et aucune fenêtre n'est présentée.
- Après un changement de compte, le dernier relevé est celui du nouveau compte ; l'ancien n'est jamais présenté comme courant.

**Correspondance avec Desktop.** Le compte Desktop n'est pas prouvable sans credentials. La seule source sans credentials est `~/Library/Application Support/Claude/plan-usage-history.json`, dont les échantillons ont la forme `{t, org, u}`. Le HMAC de l'organisation de l'échantillon le plus récent est comparé à celui de `oauthAccount.organizationUuid`. Libellés possibles :
- « même organisation que Claude Desktop (compte non prouvé) » ;
- « organisation différente » ;
- « correspondance avec Desktop non prouvée ».

Les valeurs `u.fh`/`u.sd` de ce fichier n'ont pas d'échéance. Elles servent de repli (#612) quand le cache de Claude Code n'a pas de chiffre plus récent. Au-delà de 10 minutes et tant que le relevé est plus jeune que sa fenêtre, l'état est `last_known` : jauge atténuée « au dernier relevé », avec son âge. Ensuite : `unknown`.

**Plan.** `organizationType` passe par une liste blanche :
- `claude_pro` a été observé ;
- `claude_max`, `claude_team` et `claude_enterprise` sont **non vérifiés** (`plan_verified: false`) ;
- toute autre valeur donne « plan inconnu », ou « abonnement » si `billingType` est un abonnement connu.

Une connexion par clé API ou Console se détecte par la seule présence des noms de clés `primaryApiKey` / `customApiKeyResponses`, sans lecture des valeurs. C'est un pool payant distinct, jamais affiché comme quota Desktop.

**Ordre d'affichage** (`claude_quota.quota_summary`, écrit à chaque tick dans `scheduler_meta.claude_quota_state`) :
1. un refus réel récent : échéance enregistrée, journal Desktop `exceeded_limit` futur ou 429 de transcript ;
2. le cache Claude Code d'un abonnement claude.ai ;
3. le journal Desktop ;
4. « inconnu » explicite, avec le plan s'il est connu.

Un refus l'emporte sur un pourcentage plus ancien. Un relevé frais postérieur au refus reste affiché. `status`, `reason` et `resume_at` gardent la sémantique de `quota_state` (#132) ; un refus futur les met à `blocked`.

**429 de transcript.** Format constaté le 30/11 :
- `type: assistant`, `isApiErrorMessage: true` ;
- `error: "rate_limit"` est une **chaîne**, avec `apiErrorType: "rate_limit_error"` et `apiErrorStatus: 429` ;
- `quotaLimits = {status: "rejected", resetsAt: <epoch en secondes, 10 chiffres>, rateLimitType: "five_hour", …}`.

`detect.inspect_claude` reconnaît maintenant cette forme ; auparavant, la chaîne `error` la classait `failed`. Il retient `retry_at = resetsAt` avec `retry_source: 'provider'`. Le backoff local de 300 s reste le repli quand l'échéance est absente, passée ou en millisecondes.

**Compte gratuit (Desktop seul).** Claude Code n'est pas disponible, donc Desktop est la seule source. Sur ce poste, aucune ligne structurée de limite n'a été trouvée dans `~/Library/Logs/Claude` :
- `claude.ai-web*.log` couvre seulement du 26 au 30/11, sans aucun `[COMPLETION]` `exceeded_limit` ;
- `main*.log` ne contient qu'un message `[LimitAutoResumeEngine]` sans date ni epoch ;
- `QUOTA_EXCEEDED_ERR` est un code de stockage DOM, hors sujet.

Le lecteur `exceeded_limit` + `resetsAt` du journal renderer (#133) reste donc la source structurée. Les motifs de bandeau sont classés par locale dans `claude_quota_banner.MARKERS_BY_LOCALE`, avec la garde « au moins deux marqueurs d'une même locale » :
- `fr_free` est **vérifié** (DOM réel du 11/11) ;
- `fr_paid_unverified`, `en_free_unverified` et `en_paid_unverified` sont des replis **non vérifiés** (aucun bandeau réel fourni), tout comme les ajouts Pro/Max FR/EN de `claude_session_observer.REFUSAL_PATTERN`.

Aucun texte de ces replis n'est présenté comme réel.

## Classes de facturation proposées (à confirmer par l'opérateur)

Recherche croisée consolidée ; une classe non étayée par au moins deux sources cohérentes reste `unknown`. Aucun repli payant automatique à l'usage n'en découle.

| Canal | Classe proposée | Confiance |
|---|---|---|
| codex | included (fenêtre 5 h + cap hebdomadaire ; au-delà : crédits ou clé API, jamais automatique) | haute |
| claude-code OAuth Pro/Max | included | haute |
| claude-code clé API | paid | haute |
| claude-desktop Pro/Max | included | moyenne |
| asi1-mini (ASI:Cloud) | free | moyenne |
| asi1 / asi1-ultra API | unknown (une seule source) | faible |
| super-decider | unknown | — |
| ironclaw (SSH distant) | paid (#292) | moyenne |
| foundation-models (Apple) | free (Private Cloud Compute annoncé sans coût) | haute |

> Observation du 29/11/2026 10:52Z (refus `quota_blocked`, request_key `307-hypervisor-review-1`) : pool `codex`, fenêtre `primary` de **43 200 min (30 jours)** à 100 %, `resets_at` 1797737459 (≈ 19/12/2026). Une fenêtre mensuelle existe donc en plus des fenêtres déjà décrites ; à confirmer sur une seconde observation.
