# Spécification — OpenTelemetry pour Reprise

> **Version** : 0.2 (brouillon évolutif, 24/12/2026).
> **Statut** : proposition de l'opérateur (v0.1, 24/12), relue et confrontée au code. Rien n'est implémenté.
> **Suivi** : issue à ouvrir si la première étape est acceptée.
> **Lien avec l'existant** : prolonge le [MCP inversé](MCP-INVERSE.md) (récepteur local, liste blanche) et le « journal normalisé unique » de la [feuille de route](../../ROADMAP.md).

L'intention, le catalogue et la liste blanche viennent de la v0.1 de l'opérateur. Sauf mention contraire, les changements et choix ajoutés en v0.2 sont des choix d'agent, à valider. La section 9 les liste tous.

**Couleurs des schémas** : violet = Reprise, vert = déjà en place, orange = à ajouter, gris = plus tard ou optionnel.

## 1. L'idée en un schéma

Reprise enregistre déjà l'admission, la route, l'issue et la fin d'une délégation, mais dans plusieurs tables que personne ne lit ensemble. La trace est d'abord une **projection en lecture seule** de ces tables. Elle peut être effacée et recalculée ; elle n'est jamais une seconde source de vérité. Les reçus contiennent les réponses des agents : la projection n'y lit que des champs codés, comme le statut.

```mermaid
flowchart LR
    subgraph bases["Déjà en place : source de vérité"]
        direction TB
        RE[("routing_events<br/>route, issue")]
        DR[("delegation_requests<br/>état, lignée, reçu")]
        NE[("notification_events<br/>heure de fin")]
    end
    P["Projection<br/>lecture seule"]
    W["Écrivain<br/>liste blanche"]
    RAP["Rapport<br/>par route"]
    F[("Traces locales<br/>OTLP/JSON")]
    C["Collecteur ou<br/>interface OTel"]

    RE --> P
    DR --> P
    NE --> P
    P --> RAP
    P --> W --> F
    F -.->|"optionnel"| C

    classDef ok fill:#dcfce7,stroke:#16a34a,color:#052e16,stroke-width:2px
    classDef ajout fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    classDef tard fill:#f3f4f6,stroke:#6b7280,color:#111827,stroke-width:2px
    class RE,DR,NE ok
    class P,W,RAP,F ajout
    class C tard
```

L'alternative serait d'émettre les spans en direct. Dans `expert_mcp.py`, l'issue d'une route est enregistrée à 19 endroits : il faudrait les instrumenter tous, et un oubli donnerait une trace en désaccord avec le reçu.

## 2. Objectifs et limites

**Objectifs**
- Reconstruire une délégation, de l'admission au résultat vérifié ou à la réconciliation.
- Mesurer la surprise et la calibration des routes.
- Mesurer ce que chaque liaison laisse observer.
- Distinguer déclaré, observé, admis, réclamé, soumis et vérifié.
- Rester local, sans contenu, sans secret et sans coût implicite (G1 et G2, décision opérateur 20/12, D12).

**Hors périmètre** : remplacer les reçus et checkpoints, prouver ce qu'un harness n'a pas prouvé, enregistrer du contenu, envoyer vers un service distant par défaut, piloter visuellement les harness.

**Ce que la trace ne verra pas** : une session lancée sans passer par Reprise n'émet rien. Le signalement « hors Reprise » (#690) lit les journaux de Claude Code et reste nécessaire.

## 3. Ce qui existe, ce qui manque

| Élément de la v0.1 | Dans le code au 24/12 (`d9d5583`) | Conséquence |
|---|---|---|
| Admission, tentative, lignée | `delegation_requests` : `attempt`, `parent`, `root`, `state` | Projetable |
| Décision de route, issue | `routing_events` : route demandée, route servie, motif, état terminal | Projetable |
| Durée d'une délégation | Début dans `routing_events.ts`, fin dans `notification_events.created_at`, jointes par `request_key` | Projetable |
| Substitution de route | Événement `routing_substituted`, avec demandée et servie | Projetable ; absente du catalogue v0.1, ajoutée |
| Politique | `policy-shadow.jsonl`, en mode ombre | Projetable |
| Tests | Statut dans le reçu du worker (`ran`, `none`, `not_run`), motif en texte libre. `verify_jobs` a ses propres clés, sans lien direct avec une délégation | Statut projetable ; motif à coder |
| Quota | Refus enregistrés ; `quota_observations`, dont les clés ne se joignent pas à un backend | Partiel |
| **Prédicteur** | `route_confidence.py` estime la fiabilité d'une route (loi Beta, demi-vie provisoire de 24 h), en mode ombre | Surprise et score de Brier calculables |
| **Énergie, marge, incertitude** | Rien | Reportées, voir la section 6 |
| Span `chat`, tokens | Non observables par la plupart des liaisons | Absents, comme le prévoit la v0.1 |
| Modèle réellement servi | Worker Claude Code : oui. DSH et AutoClaw : `effective_model_verified: false`. `agy` : modèle demandé seulement | « Non vérifié » sera le cas courant |
| Contexte MCP entrant | Aucun `traceparent` lu ; Claude Code n'en envoie pas en stdio (0 sur 2 dans l'[essai](MCP-INVERSE.md)) | Reporté |

**Vérifié par une sonde** : avec les vrais modules et dix délégations simulées, une seule jointure rend l'issue et la durée de chacune. La fiabilité rejouée donne une surprise de 0,2 bit pour une réussite attendue et de 3 bits pour une coupure inattendue. À confirmer sur les vraies données du Mac.

### Aurait-on vu les problèmes des 23 et 24 décembre ?

| Problème | Avec la v0.1 | Avec la v0.2 |
|---|---|---|
| DSH coupé à 300 s (#696) | Oui : issue `timeout` et durées groupées à 300 s | Oui, dès l'étape 1 |
| Quota d'`agy` bloqué, ChatGPT répond à sa place | En partie : quota visible, substitution absente du catalogue | Oui, dès l'étape 1 |
| Tests « non lancés » | En partie : `verification.method = none`, sans motif | Oui : statut dès l'étape 1, motif codé à l'étape 2 |
| `agy` remplace un modèle en silence (#698) | Non : aucune comparaison exigée | Étape 2 : `reprise.model.check`. « Non vérifié » tant qu'`agy` ne dit pas quel modèle a servi |
| Sessions hors Reprise (#690) | Non | Non |

## 4. Règles

### Règles fermes

Elles protègent d'une fuite ou d'une fausse preuve.

1. **Local par défaut.** Un export réseau demande un accord explicite, qui montre la destination et la liste des attributs.
2. **Aucun contenu** : ni prompt, ni réponse, ni argument ou résultat d'outil, ni sortie de commande, ni chemin, ni ligne de commande, ni variable d'environnement, ni message d'erreur.
3. **Liste blanche appliquée par l'écrivain**, avant tout stockage. Un attribut inconnu est supprimé et compté ; la trace est conservée.
4. **La trace n'est pas une preuve.** Les reçus et checkpoints restent dans leurs magasins.
5. **Rien d'inventé** : pas de tokens estimés, pas de quota déduit présenté comme observé, pas de filiation fictive.

### Règles souples

Une erreur ici ne cause aucune fuite : Reprise avertit et continue.

| Cas | v0.1 | v0.2 |
|---|---|---|
| Panne de télémétrie | Tâche non bloquée, mais « autonomie réduite » (section 12) | Perte comptée et affichée, **autonomie inchangée** |
| Nom de span hors catalogue | Interdit | Échec en test ; `reprise.unknown` et compteur en production |
| Valeur d'énumération inconnue | `unknown` et compteur | Inchangé |
| Action irréversible | Journal de preuve exigé | Assuré par les gardes existantes (G3) ; la télémétrie n'ajoute aucun refus |
| Baggage reçu | Supprimé | Inchangé : Reprise n'en émet pas et n'en propage pas |

## 5. Le trajet d'une délégation

```mermaid
sequenceDiagram
    autonumber
    box rgba(124, 58, 237, 0.14) Reprise
        participant A as Admission
        participant R as Routeur
        participant V as Vérification
    end
    box rgba(37, 99, 235, 0.14) Harness
        participant H as Agent
    end
    box rgba(234, 88, 12, 0.14) Trace
        participant T as Projection
    end

    A->>R: Demande admise (attempt)
    R->>H: Route choisie, envoi
    H-->>R: Quota épuisé
    R->>H: Route de remplacement
    H-->>A: Résultat soumis
    A->>V: Tests, si applicables
    Note over T: Lecture après coup, sans effet sur la tâche
    A-->>T: reprise.task, reprise.result
    R-->>T: reprise.route.decide, reprise.dispatch
    V-->>T: tests réussis, en échec ou non lancés
```

### Niveaux de preuve

```mermaid
stateDiagram-v2
    direction LR
    [*] --> admitted: demande acceptée
    admitted --> taken: réclamée par le harness
    admitted --> submitted: réponse directe
    taken --> submitted: résultat rendu
    submitted --> verified: tests, diff ou humain
    admitted --> uncertain: envoi ou retour douteux
    taken --> uncertain: coupure
    uncertain --> submitted: réconciliation
    verified --> [*]

    classDef ok fill:#dcfce7,stroke:#16a34a,color:#052e16
    classDef doute fill:#ffedd5,stroke:#ea580c,color:#431407
    classDef cours fill:#ede9fe,stroke:#7c3aed,color:#2e1065
    class verified ok
    class uncertain doute
    class admitted,taken,submitted cours
```

`declared` (capacité annoncée) et `observed` (événement vu par Reprise) qualifient un fait isolé, pas une étape. `finished` ne vaut que `submitted` : un harness qui dit avoir fini n'a rien prouvé.

### Identifiants

- **Une trace par tentative.** Une reprise crée une nouvelle trace, liée à la précédente (`reprise.link.type`, `reprise.link.reason`).
- **`request_key` n'est jamais exportée** : c'est un texte choisi par l'agent, qui peut nommer le sujet de la tâche. `reprise.task.id` est un hachage à clé de la demande racine.
- **Identifiants stables** : les identifiants de trace et de span sont dérivés de `attempt` par hachage à clé. Recalculer la projection redonne les mêmes, sans doublon.
- **Clé** : le sel local déjà utilisé par `routing_events`, pas de nouveau secret à gérer.
- **`reprise.project.id`** : identifiant opaque, jamais un chemin, une URL ou une branche.
- **Heure** : UTC. Un écart suspect est marqué (`reprise.clock.skew_suspected`), pas corrigé.

## 6. Surprise et calibration

La surprise mesure à quel point une issue contredit la prévision : `-log2(probabilité donnée à l'issue observée)`. Le score de Brier est l'écart au carré entre la probabilité de réussite et l'issue (0 ou 1).

```mermaid
flowchart LR
    H[("Issues passées<br/>de la route")] --> C["route_confidence<br/>probabilité de réussite"]
    C --> S{"Issue observée"}
    S -->|"attendue"| B["Surprise faible"]
    S -->|"contraire"| G["Surprise forte<br/>à regarder"]
    S -->|"quota, occupé,<br/>simple admission"| N["Non comptée"]

    classDef ok fill:#dcfce7,stroke:#16a34a,color:#052e16,stroke-width:2px
    classDef doute fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    classDef neutre fill:#ede9fe,stroke:#7c3aed,color:#2e1065,stroke-width:2px
    class H,B ok
    class G doute
    class C,S,N neutre
```

- **Calcul par rejeu** : la prévision d'une tâche n'utilise que les issues antérieures. Aucune valeur n'est à stocker pour commencer.
- **Un quota épuisé n'est pas une surprise** : `route_confidence` l'écarte déjà, car c'est une indisponibilité connue.
- **Peu de données** : une route compte sans doute peu de délégations par semaine. Le rapport affiche toujours le nombre d'observations, et aucune alerte de dérive n'existe avant 100 issues par route.
- **Énergie, marge et incertitude** entrent au schéma le jour où un prédicteur les produit. D'ici là, les émettre reviendrait à inventer des valeurs (règle 5).

## 7. Étapes

```mermaid
flowchart LR
    E1["Étape 1<br/>Rapport et projection"] --> Q{"Utile sur<br/>14 jours réels ?"}
    Q -->|"non"| STOP["Arrêt"]
    Q -->|"oui"| E2["Étape 2<br/>Modèle servi,<br/>motif des tests"]
    E2 --> E3["Étape 3<br/>Contexte MCP,<br/>collecteur optionnel"]
    E3 --> E4["Étape 4<br/>Alertes de dérive"]

    classDef ajout fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    classDef neutre fill:#ede9fe,stroke:#7c3aed,color:#2e1065,stroke-width:2px
    classDef tard fill:#f3f4f6,stroke:#6b7280,color:#111827,stroke-width:2px
    class E1 ajout
    class Q neutre
    class STOP,E2,E3,E4 tard
```

### Étape 1 : la plus petite utile

Une commande en lecture seule, `reprise telemetry report`, écrite avec la bibliothèque standard Python. Elle affiche par route le nombre de délégations, les issues, les durées (médiane, 95e centile, maximum), les substitutions et les surprises les plus fortes. L'option `--otlp <fichier>` écrit les mêmes délégations en OTLP/JSON, à travers la liste blanche.

**Réussite, sur 14 jours de données réelles du Mac :**

| # | Critère |
|---|---|
| T1 | Les coupures de DSH à 300 s ressortent sans être cherchées |
| T2 | Le remplacement d'`agy` par ChatGPT du 24/12 apparaît, avec son motif |
| T3 | Au moins 95 % des délégations terminées ont une durée ; les autres sont listées, pas masquées |
| T4 | Un faux prompt, un faux chemin, un faux secret et une `request_key` parlante n'apparaissent dans aucun fichier |
| T5 | Aucune écriture dans les bases, aucun port ouvert, aucun accès réseau |
| T6 | Un outil OpenTelemetry tiers relit le fichier OTLP |

**Règle de sortie** : si le rapport n'apprend rien d'utile à l'opérateur, on s'arrête là.

### Étapes suivantes

- **Étape 2** : ajouter aux reçus le modèle servi quand le harness le donne, et un motif codé pour les tests non lancés. C'est la seule étape qui touche au chemin de délégation.
- **Étape 3** : contexte de trace MCP et collecteur optionnel, seulement si une liaison réelle transmet le contexte.
- **Étape 4** : annulation, checkpoints, capteurs et alertes de dérive.

## 8. Propagation du contexte

- **MCP** : `traceparent` et `tracestate` dans `params._meta`, sans préfixe. C'est l'usage documenté par [SEP-414](https://modelcontextprotocol.io/seps/414-request-meta), au statut *Final*, et par les conventions MCP d'OpenTelemetry.
- **Claude Code en stdio** n'envoie pas de `traceparent`, mais fournit `claudecode/toolUseId` ([mesure](MCP-INVERSE.md)). La corrélation passe donc par cet identifiant. Il n'est pas documenté : son absence doit rester tolérée.
- **Claude Code lancé avec `-p`** lit `TRACEPARENT` dans son environnement ; une session interactive l'ignore ([documentation](https://code.claude.com/docs/en/monitoring-usage)). C'est la voie la plus simple pour les délégations de Reprise. Ses traces sont en bêta et joignent l'adresse du compte quand elle est disponible : elles doivent passer par la liste blanche.
- **Pont Desktop** : aucune filiation fictive. Envoi et retour sont deux spans liés.

## 9. Ce qui change par rapport à la v0.1

| Point | Changement | Raison |
|---|---|---|
| Architecture | Projection des bases existantes, au lieu d'émetteurs dans quatre composants | Pas de seconde source de vérité |
| Liste blanche | Ajout des attributs de ressource de la section 5 de la v0.1 et de `event.name` | Le processeur `redaction` filtre aussi la ressource : avec la liste de la v0.1, il supprimerait `service.name` |
| Collecteur | N'est plus le point de contrôle | Dans son [code](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/main/processor/redactionprocessor/processor.go), `redaction` ne traite ni les attributs de liens ni le message de statut d'un span. Il est en bêta pour les traces, en alpha pour les métriques et journaux |
| Identifiant de tâche | Hachage de la demande racine | `request_key` peut contenir du sens |
| `invoke_agent` (client) | `gen_ai.provider.name` ajouté | [Requis par la convention](https://github.com/open-telemetry/semantic-conventions-genai/blob/v0.1.0/docs/gen-ai/client-invoke-agent.md) |
| `execute_tool` et `tools/call` | Un seul span par appel d'outil | La [convention MCP](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/mcp/README.md) déconseille le doublon |
| Conventions GenAI | Épinglées à [`v0.1.0`](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/CHANGELOG.md) | Premières publiées dans leur propre dépôt, avec de nombreuses ruptures : d'où l'intérêt du préfixe `reprise.*` |
| Panne de télémétrie | Ne réduit plus l'autonomie | Un défaut de mesure ne doit pas gêner une tâche légitime |
| Énergie, marge, incertitude | Reportées | Aucun prédicteur ne les produit |
| Échantillonnage | Retiré | Un seul utilisateur, volume faible |
| Ajouts | `reprise.route.requested`, `reprise.route.served`, `reprise.substitution.reason`, `reprise.model.check`, `reprise.tests.status`, `reprise.tests.not_run_reason` | Problèmes réels des 23 et 24/12 |

## 10. Décisions ouvertes : recommandations

| # | Question | Recommandation |
|---|---|---|
| Q1 | Rétention | Fichiers OTLP : 30 jours, recalculables. Bases : la durée de 180 jours est déclarée dans `routing_events`, mais aucun appel à `purge()` n'existe hors des tests. À trancher à part, car purger réduit l'historique de calibration |
| Q2 | Seuil de surprise | Aucun au départ : afficher les cinq plus fortes. Après 100 issues sur une route, retenir son 95e centile |
| Q3 | Nom de modèle | Toujours en local. À distance, seulement avec l'accord d'export |
| Q4 | `reprise.project.id` | Oui dans les traces locales, jamais dans les métriques, retiré par défaut d'un export distant |
| Q5 | Collecteur | Externe et optionnel. L'embarquer ajouterait un programme à livrer et à mettre à jour, sans utilisateur aujourd'hui |
| Q6 | Format | OTLP/JSON, un objet par ligne : lisible avec la bibliothèque standard et par le collecteur. Le [format de fichier](https://github.com/open-telemetry/opentelemetry-specification/blob/main/specification/protocol/file-exporter.md) est encore en développement : un test de relecture le surveille |

## 11. Catalogue des spans

L'étape indique quand le span devient possible sans inventer de valeur.

| Span | Type | Parent ou lien | Attributs requis | Étape |
|---|---|---|---|---|
| `reprise.task` | INTERNAL | racine ; lien vers la tentative précédente | `task.id`, `attempt.id`, `task.class`, `autonomy.level`, `outcome` | 1 |
| `reprise.route.decide` | INTERNAL | `reprise.task` | `route.requested`, `route.served`, `substitution.reason` s'il y a lieu, `predictor.mode`, `predictor.version` | 1 |
| `reprise.dispatch` | CLIENT | `reprise.task` | `adapter.name`, `liaison.type`, `dispatch.outcome`, `idempotency.key_hash` | 1 |
| `reprise.result` | INTERNAL | `reprise.task`, ou lien si retour différé | `result.level`, `verification.method`, `tests.status` s'il y a lieu | 1, complété en 2 |
| `reprise.policy.evaluate` | INTERNAL | `reprise.task` | `policy.rule_id`, `policy.decision`, `risk.class`, `action.irreversible` | 2 |
| `invoke_agent {agent}` | CLIENT ou INTERNAL | `reprise.task` | `gen_ai.operation.name`, `gen_ai.agent.name`, `gen_ai.provider.name`, `harness.name`, `harness.version`, `model.check` | 2 |
| `reprise.reconcile` | INTERNAL | lien vers la trace incertaine | `reconcile.reason`, `reconcile.resolution` | 2 |
| `tools/call {tool}` | CLIENT et SERVER | contexte MCP | `mcp.method.name`, `gen_ai.tool.name`, `mcp.protocol.version` | 3 |
| `execute_tool {tool}` | INTERNAL | `invoke_agent` | `gen_ai.operation.name`, `gen_ai.tool.name`, `tool.risk_class`, `tool.side_effect`, `outcome` | 3 |
| `chat {model}` | CLIENT | `invoke_agent` | `gen_ai.operation.name`, `gen_ai.request.model` ; seulement si l'appel est observé | 3 |
| `reprise.permission` | INTERNAL | `invoke_agent` ou `reprise.task` | `permission.class`, `.decision`, `.scope`, `.actor` | 4 |
| `reprise.quota.observe` | INTERNAL | `reprise.task` ou racine courte | `quota.source`, `.status`, `.window`, `.observed_age_s` | 4 |
| `reprise.checkpoint` | INTERNAL | `reprise.task` | `checkpoint.kind`, `.recoverable`, `.size_bucket` | 4 |
| `reprise.cancel` | CLIENT | `reprise.task` | `cancel.requested_by`, `.outcome`, `.process_tree_killed` | 4 |
| `reprise.sensor.observe` | INTERNAL | `reprise.task` | `sensor.type`, `sensor.confidence` ; ni image, ni texte, ni titre de fenêtre | 4 |

Les attributs sans préfixe `gen_ai.` ou `mcp.` portent le préfixe `reprise.`. Une valeur requise mais inconnue vaut `unknown` ; elle n'est ni omise ni devinée.

**Événements de span** : `state.observed`, `surprise.computed`, `quota.exhausted`, `heartbeat.missed`, `process.exited`, `receipt.received`, `uncertainty.threshold_crossed`.

**Énumérations**

| Attribut | Valeurs |
|---|---|
| `reprise.evidence.level` | `declared`, `observed`, `admitted`, `taken`, `submitted`, `verified`, `uncertain` |
| `reprise.outcome` | `success`, `failure`, `cancelled`, `timeout`, `quota_exhausted`, `denied`, `uncertain`, `reconciliation_required` |
| `reprise.liaison.type` | `native_server`, `acp`, `cli_headless`, `mcp_bridge`, `desktop_bridge`, `accessibility`, `visual` |
| `reprise.risk.class`, `reprise.tool.risk_class` | `read_only`, `reversible_write`, `irreversible`, `external_send`, `credential` |
| `reprise.predictor.mode` | `off`, `shadow`, `active` |
| `reprise.autonomy.level` | `advise`, `confirm`, `act_reversible`, `act_irreversible` |
| `reprise.quota.source` | `harness_event`, `cli_probe`, `bridge`, `manual`, `inferred` (jamais présenté comme disponible) |
| `reprise.verification.method` | `tests`, `diff`, `human`, `receipt_only`, `none` |
| `reprise.link.reason` | `quota`, `crash`, `timeout`, `human`, `uncertain_state` |
| `reprise.model.check` | `match`, `mismatch`, `unverified` |
| `reprise.tests.status` | `passed`, `failed`, `not_run` |
| `reprise.tests.not_run_reason` | `container_unavailable`, `image_missing`, `no_target`, `not_applicable` |
| `reprise.substitution.reason` | `quota_blocked`, `billing_unverified`, `engine_unavailable` |

Toute énumération accepte aussi `unknown`.

## 12. Liste blanche

Seule source : un registre de schéma dans le code. Il produit la liste de l'écrivain, celle du collecteur, les tests et cette documentation. Tout le reste est supprimé et compté.

- **Ressource** : `service.name`, `service.version`, `deployment.environment.name`, `os.type`, `reprise.schema.version`, `reprise.component`.
- **Commun** : `reprise.task.id`, `reprise.attempt.id`, `reprise.project.id`, `reprise.task.class`, `reprise.autonomy.level`, `reprise.evidence.level`, `reprise.outcome`, `error.type` (énuméré), `event.name` (catalogue).
- **Adaptateur** : `reprise.adapter.name`, `reprise.adapter.version`, `reprise.harness.name`, `reprise.harness.version`, `reprise.liaison.type`, `reprise.dispatch.outcome`, `reprise.capability.typed_events`, `reprise.capability.receipt`, `reprise.capability.cancel_reliable`, `reprise.capability.resume_handle`, `reprise.capability.trace_propagation`, `reprise.capability.deterministic`, `reprise.sensor.type`, `reprise.sensor.confidence`, `reprise.session.id_hash`, `reprise.idempotency.key_hash`, `reprise.clock.skew_suspected`.
- **Route et prédicteur** : `reprise.route.requested`, `reprise.route.served`, `reprise.substitution.reason`, `reprise.predictor.mode`, `reprise.predictor.version`, `reprise.surprise`, `reprise.surprise.bucket`, `reprise.prediction.horizon_s`.
- **Politique** : `reprise.policy.version`, `reprise.policy.rule_id`, `reprise.policy.decision`, `reprise.risk.class`, `reprise.action.irreversible`.
- **Agent, modèle, outil** : `gen_ai.operation.name`, `gen_ai.agent.name`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens` et `gen_ai.usage.output_tokens` (seulement si rapportés), `gen_ai.tool.name`, `reprise.model.check`, `reprise.tool.risk_class`, `reprise.tool.side_effect`, `mcp.method.name`, `mcp.protocol.version`.
- **Permission et quota** : `reprise.permission.class`, `reprise.permission.decision`, `reprise.permission.scope`, `reprise.permission.actor`, `reprise.quota.source`, `reprise.quota.status`, `reprise.quota.window`, `reprise.quota.remaining_ratio`, `reprise.quota.observed_age_s`, `reprise.quota.resets_in_bucket`.
- **Résultat** : `reprise.checkpoint.kind`, `reprise.checkpoint.recoverable`, `reprise.checkpoint.size_bucket`, `reprise.cancel.requested_by`, `reprise.cancel.outcome`, `reprise.cancel.process_tree_killed`, `reprise.result.level`, `reprise.verification.method`, `reprise.tests.status`, `reprise.tests.not_run_reason`, `reprise.tests.passed`, `reprise.tests.failed`, `reprise.diff.files_changed`, `reprise.diff.insertions_bucket`, `reprise.diff.deletions_bucket`, `reprise.reconcile.reason`, `reprise.reconcile.resolution`, `reprise.link.type`, `reprise.link.reason`.
- **Réservés à un futur prédicteur, non émis** : `reprise.energy.selected`, `reprise.energy.margin`, `reprise.uncertainty`, `reprise.action.selected`, `reprise.action.candidate_count`, `reprise.state.schema_version`, `reprise.state.feature_count`, `reprise.state.missing_count`.

**Interdits nommément**, avec un test pour chacun :
- messages, instructions système, définitions, arguments et résultats d'outils (`gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.system_instructions`, `gen_ai.tool.definitions`) ;
- texte ou titre de tâche, `request_key` en clair ;
- chemins, URL, URI de ressource MCP, branche, ligne de commande, variables d'environnement ;
- `mcp.session.id` en clair, `http.url`, `db.statement`, `code.filepath` ;
- message d'exception, pile d'appel, message de statut d'un span ;
- nom d'hôte, d'utilisateur ou de compte, adresse courriel, adresse IP, numéro de série.

Un nom d'outil, d'agent ou de modèle inconnu du registre des backends est émis comme `unknown`.

## 13. Métriques

Calculées par la projection sur toutes les délégations. Aucune étiquette ne porte un identifiant de tâche, de tentative, de projet ou de session.

| Métrique | Type | Étiquettes | Étape |
|---|---|---|---|
| `reprise.tasks` | compteur | adaptateur, liaison, issue, classe de tâche | 1 |
| `reprise.task.duration` | histogramme (s) | adaptateur, issue | 1 |
| `reprise.route.substitutions` | compteur | route demandée, route servie, motif | 1 |
| `reprise.surprise` | histogramme | adaptateur, version du prédicteur, liaison | 1 |
| `reprise.prediction.brier` | histogramme | version du prédicteur, classe de tâche | 1 |
| `reprise.receipt.completeness` | jauge | adaptateur, niveau de preuve | 1 |
| `reprise.telemetry.redacted_attributes` | compteur | clé connue ou inconnue | 1 |
| `reprise.telemetry.dropped` | compteur | raison | 1 |
| `reprise.policy.decisions` | compteur | règle, décision, classe de risque | 2 |
| `reprise.observation.missing_ratio` | jauge | adaptateur, liaison | 2 |
| `reprise.time_to_first_event` | histogramme (s) | adaptateur, liaison | 2 |
| `reprise.time_to_receipt` | histogramme (s) | adaptateur, niveau de preuve | 2 |
| `reprise.permission.wait` | histogramme (s) | classe de permission, décision | 4 |
| `reprise.quota.remaining_ratio`, `reprise.quota.observed_age` | jauges | source, fenêtre | 4 |
| `reprise.cancel.outcomes` | compteur | adaptateur, issue d'annulation | 4 |

## 14. Journaux, stockage et collecteur

- **Journaux** : structurés, sans texte libre. Le corps est le nom d'événement, ou vide. Même liste blanche que les spans.
- **Stockage** : dossier dédié en `0700`, fichiers en `0600`, rotation par taille et par âge.
- **Collecteur optionnel** : écoute sur `127.0.0.1` seulement, version épinglée, configuration générée depuis le registre, aucun exporteur distant. Il lui faut un pipeline pour les traces, un pour les métriques et un pour les journaux.

## 15. Tests

| Test | Attendu | Étape |
|---|---|---|
| Contenu piégé | Prompt, argument, chemin, secret et `request_key` parlante absents partout | 1 |
| Liste blanche | Attributs inconnus et interdits supprimés et comptés, y compris dans les liens et le statut | 1 |
| Projection stable | Deux calculs donnent les mêmes identifiants | 1 |
| Lecture seule | Empreinte des bases inchangée | 1 |
| Aucun réseau | Aucun port ouvert, aucune connexion | 1 |
| Panne d'écriture | La délégation aboutit, la perte est comptée | 1 |
| Reprise après quota | Nouvelle trace liée, raison `quota` | 1 |
| Cardinalité | Aucun nom hors catalogue, aucune étiquette à identifiant | 1 |
| Pont opaque | Niveau `uncertain`, aucun renvoi, réconciliation liée | 2 |
| Propagation MCP | Spans client et serveur dans la même trace | 3 |
| Baggage | Ni stocké, ni propagé | 3 |

## 16. Journal des versions

| Version | Date | Changement |
|---|---|---|
| 0.1 | 24/12/2026 | Proposition de l'opérateur : principes, catalogue, liste blanche, métriques, phases et six décisions ouvertes. |
| 0.2 | 24/12/2026 | Confrontation au code et aux conventions publiées : projection au lieu d'émetteurs, règles fermes et souples séparées, attributs ajoutés pour les problèmes réels, prédicteur ramené à ce qui existe, recommandations, étape 1 avec règle de sortie, cinq schémas. |
