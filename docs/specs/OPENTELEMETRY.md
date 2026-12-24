# Spécification — Prédire l'issue d'une délégation, en mode ombre

> **Version** : 0.3 (brouillon évolutif, 24/12/2026).
> **Statut** : à valider. Rien n'est implémenté.
> **Origine** : idée de l'opérateur (24/12) d'expérimenter un « modèle du monde » de l'orchestration, inspiré de JEPA. OpenTelemetry (v0.1) en est le support, pas le but.
> **Suivi** : issue à ouvrir si l'étape 1 est acceptée.

Sauf mention contraire, les choix ci-dessous sont des choix d'agent, à valider.

**Couleurs des schémas** : vert = déjà en place, orange = à ajouter, violet = décision, gris = plus tard.

## 1. En bref

**L'idée.** Avant chaque délégation, Reprise écrit ce qu'il en attend : chances de réussite et durée, pour chaque route possible. Après, il compare avec ce qui s'est passé. Il ne change aucun choix.

**Ce que l'expérience peut montrer** : que ses prédictions sont justes, et meilleures qu'une simple moyenne.

**Ce qu'elle ne peut pas montrer seule** : qu'un autre choix aurait mieux réussi. Il faut pour cela des [tâches jumelles](#7-les-autres-choix-auraient-ils-été-meilleurs).

**Le principal risque** : trop peu de données. En [simulation](#6-combien-de-délégations-faut-il), 200 délégations suffisent souvent si les routes sont très différentes, rarement si elles se ressemblent. L'étape 1 rejoue donc l'historique avant d'ajouter quoi que ce soit à Reprise.

```mermaid
flowchart TB
    O["Observations sans contenu<br/>tâche, tests, quota,<br/>agent, historique"] --> Z["État explicite<br/>champs lisibles"]

    subgraph reel["Routage actuel : décide et exécute"]
        direction TB
        C["Choix actuel<br/>inchangé"] --> G{"Garde déterministe<br/>irréversible, secret, coût"}
        G -->|"permis"| X["Exécution"]
        G -->|"veto"| V["Refus"]
        X --> I["État réel observé<br/>issue, durée"]
    end

    subgraph ombre["Mode ombre : observe et écrit"]
        direction TB
        A["Actions candidates<br/>routes possibles"] --> P["Prédicteur<br/>conditionné par l'action"]
        P --> E["Énergie, risque,<br/>incertitude par route"]
        E --> J[("Prédiction écrite<br/>avant l'exécution")]
        J --> S["Surprise<br/>prédit / réel"]
    end

    O --> reel
    Z --> P
    I --> S
    S -->|"boucle fermée :<br/>historique mis à jour"| P

    classDef ok fill:#dcfce7,stroke:#16a34a,color:#052e16,stroke-width:2px
    classDef ajout fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    class C,G,X,V,I ok
    class O,Z,A,P,E,J,S ajout
```

Ce schéma reprend la boucle dessinée par l'opérateur (24/12), avec trois adaptations : l'encodeur appris devient un état explicite, la meilleure action prédite n'est pas exécutée, et la garde reste hors du prédicteur. Aucune flèche ne va du mode ombre vers le choix ou la garde. Le prédicteur n'autorise jamais rien, même plus tard (proposition de l'opérateur, 24/12).

**Actions candidates.** Le schéma d'origine en compte cinq sortes : router vers un agent ou un autre, demander un avis, bac à sable, escalader à l'humain. La première version ne compare que les **routes**, seules actions dont Reprise enregistre déjà l'issue.

## 2. Est-ce vraiment un JEPA ?

**Non, et le dire évite une fausse promesse.** Un JEPA apprend sa propre représentation de l'état et prédit dans cet espace. Ici, l'état est une liste de champs choisis à la main. C'est un **prédicteur d'issue conditionné par l'action**. On garde la démarche, pas l'architecture :

| Dans JEPA | Ici |
|---|---|
| Représentation apprise | Champs structurés, lisibles |
| Prédiction de l'état suivant, selon l'action | Chances de réussite et durée, selon la route |
| Distance à l'état but | Chances d'atteindre le but |
| Hiérarchie de niveaux | Un seul niveau : la **tâche** |

Les niveaux « projet » et « action d'outil » sont reportés : le premier donne trop peu d'exemples, le second n'est pas visible depuis Reprise pour toutes les routes.

### Les quatre sorties

Une seule grandeur est prédite pour l'issue, `p` : la probabilité que la délégation réussisse dans le délai. Le reste s'en déduit.

| Sortie | Calcul | Lecture |
|---|---|---|
| Énergie d'une route | −log2(`p`) | 0 = réussite certaine ; 1 = une chance sur deux |
| Marge | Écart d'énergie entre les deux meilleures routes | Proche de 0 = choix indifférent |
| Incertitude | Largeur de l'intervalle à 80 % autour de `p` | Large = trop peu d'exemples |
| Surprise | −log2(probabilité donnée à ce qui est arrivé) | Haute = inattendu |

**Une surprise isolée n'est pas une dérive.** À `p` = 0,9, un échec sur dix est normal. Seule une série de surprises mérite un avertissement, et jamais un refus.

Les durées médiane et longue (90e centile) sont prédites à part. Elles permettraient de dire « plus long que prévu » avant la coupure.

## 3. Une trajectoire

> **Champs provisoires.** L'opérateur prépare son schéma d'état minimal et de trajectoire ; il remplacera ou complétera celui-ci.

Deux lignes par délégation. La première est écrite **avant** l'envoi : une prédiction écrite après n'en est pas une.

```mermaid
sequenceDiagram
    participant A as Agent appelant
    participant R as Reprise
    participant J as Journal
    participant E as Expert
    A->>R: Demande une délégation
    R->>J: Ligne 1 : état, candidats, prédictions, choix
    R->>E: Envoie la tâche
    E-->>R: Réponse, échec ou coupure
    R->>J: Ligne 2 : issue, durée, modèle utilisé
    Note over J: Plus tard : tests, fusion ou note de l'opérateur
```

Exemple **inventé** :

```json
{"id": "7c1e…", "ts": 1798080000, "source": "live",
 "state": {"kind": "implementation", "level": "deep", "mode": "explicit",
           "size": "l", "paths": "2-5", "followup": false, "risk": "write"},
 "candidates": [
   {"route": "dsh", "model": "asi1", "version": "0.3.0", "eligible": true,
    "quota": "unknown", "active": 1, "recent_failures": 2,
    "n": 31, "p": 0.55, "low": 0.44, "high": 0.66, "t50": 240, "t90": 900},
   {"route": "claude-code", "model": null, "version": "2.1.357", "eligible": true,
    "quota": "ok", "active": 0, "recent_failures": 0,
    "n": 24, "p": 0.90, "low": 0.82, "high": 0.96, "t50": 360, "t90": 840}],
 "chosen": "dsh", "predictor": "m3", "schema": 1}

{"id": "7c1e…", "outcome": "timed_out", "duration": 900, "served": "dsh",
 "model_used": "asi1", "tests": "not_run", "accepted": null}
```

Lecture : énergie de 0,86 pour DSH et de 0,15 pour Claude Code. La coupure ne surprend guère (1,15 bit).

**Règles du journal**
- **Aucun contenu** (G2, décision opérateur 20/12) : ni question, ni réponse, ni chemin, ni nom de dépôt, ni embedding. Un embedding calculé depuis du contenu peut le révéler ([Morris et al., 2023](https://arxiv.org/abs/2310.06816)). Tailles et nombres sont rangés par tranches.
- **Identifiant haché** : `request_key` est un texte choisi par l'agent et peut nommer le sujet.
- **Jamais gênant** : si l'écriture échoue ou tarde, la délégation part quand même, et la trajectoire est comptée comme manquante.
- **Local**, dans un fichier à part. `policy-shadow.jsonl` ne convient pas : sa rotation ne garde qu'un seul ancien fichier.

## 4. Ce qui est déjà connu, ce qu'il faut enregistrer

| Donnée | Rejouable aujourd'hui ? | Source ou manque |
|---|---|---|
| Route demandée, route servie, niveau, issue, début | Oui | `routing_events` |
| Fin, donc durée | Oui | `notification_events`, par `request_key` |
| Suite, profondeur, numéro d'essai | Oui | `delegation_requests` |
| Échecs récents, nombre d'exemples | Oui | Recalculés à la date du choix |
| Modèle utilisé | En partie | [Annexe A](#annexe-a--le-modèle-réellement-utilisé) |
| Candidats et vetos | En partie | `policy-shadow.jsonl`, tant qu'il n'a pas tourné |
| Genre, taille, nombre de chemins, risque | **Non** | Seule une empreinte est gardée |
| Quota et tours actifs au moment du choix | **Non** | Seul l'état courant est sûr |
| Version de l'agent | **Non** | À noter à l'envoi |
| Prédiction | **Non** | N'existe pas |

**Conséquence** : l'historique permet d'essayer un prédicteur par route, mais pas l'effet du genre ou de la taille d'une tâche. C'est la seule raison d'ajouter un journal.

**Point d'accroche** : `expert_mcp.py`, là où `policy_shadow.observe_bridge` observe déjà chaque délégation sans pouvoir la bloquer.

**Qui choisit ?** Le plus souvent l'agent appelant, qui nomme la route (`mode: explicit`). Reprise ne choisit que par sa chaîne par défaut ou après un refus. Le prédicteur juge donc surtout les choix des agents ; `mode` sépare les deux cas.

## 5. Qu'est-ce qu'une réussite ?

« Soumis » ne veut pas dire « bon ». Trois étiquettes, jamais mélangées :

| Étiquette | Signal | Disponible pour |
|---|---|---|
| **Rendue** | L'agent a répondu dans le délai | Toutes les délégations |
| **Vérifiée** | Tests réellement lancés et réussis | Une partie des implémentations |
| **Acceptée** | PR fusionnée, ou note explicite de l'opérateur | Peu de cas |

- La première version ne prédit que **« rendue »**. Elle parle de fiabilité, pas de qualité, et le rapport l'écrit.
- Lire ou acquitter une réponse n'est pas l'accepter.
- Quota épuisé, refus et admission ne sont ni des réussites ni des échecs, comme dans `route_confidence.py`.
- Une absence d'étiquette reste « inconnue ».

**Piège** : optimiser « rendue » favoriserait les réponses rapides et creuses. Aucun routage ne doit s'appuyer sur cette étiquette seule.

## 6. Combien de délégations faut-il ?

### Les références à battre

| Modèle | Principe |
|---|---|
| M0 | Même probabilité pour toutes les routes |
| M1 | `route_confidence.py`, tel quel |
| M2 | Fiabilité par route, mémoire de 30 jours, ramenée vers la moyenne quand les exemples manquent |
| **M3**, candidat | M2, affiné par genre de tâche et par mode ; oubli partiel à chaque nouvelle version de l'agent |

M1 oublie trop vite pour servir de référence seule. Après 14 réussites à une par jour, il ne donne que 67 % le lendemain, et classe la route `unknown`. Le battre ne prouverait rien : M3 doit battre **le meilleur des trois**.

La mesure est la perte logarithmique, soit la surprise moyenne, calculée dans l'ordre du temps : chaque prédiction n'utilise que le passé.

### Simulation

300 historiques fictifs par case, 6 routes d'usage inégal, 3 genres de tâches, 5 délégations par jour. Part des historiques où le gain est démontré (seuil unilatéral de 5 %) :

| Délégations | M2 bat M0, routes assez proches | M2 bat M0, routes très différentes | M3 bat M2, routes très différentes |
|---|---|---|---|
| 100 | 18 % | 53 % | 27 % |
| 200 | 31 % | 74 % | 51 % |
| 400 | 40 % | 83 % | 71 % |
| 800 | 68 % | 95 % | 89 % |

Sans aucune différence entre routes, aucun faux gain n'est apparu. Ces chiffres dépendent des hypothèses : ils donnent un ordre de grandeur, pas une promesse.

**Leçon** : « quelques centaines de trajectoires » suffisent seulement pour de gros écarts. Mais un écart trop petit pour être vu en 400 délégations change aussi peu de choses au routage.

### Éviter un prédicteur qui dit toujours pareil

Un prédicteur peut sembler bien calibré en répondant 85 % partout. Deux contrôles :
- **Résolution** (terme du score de Brier) : elle vaut 0 si toutes les prédictions sont égales.
- **Paires d'états canaris** : quota presque épuisé ou sain, petite question ou grosse implémentation. Si les données montrent une différence, les prédictions doivent différer. Ce sont des calculs, sans appel à un agent.

C'est la leçon utile de [SADL](https://arxiv.org/abs/2611.21596) : une sortie de belle allure ne garantit pas que les distinctions utiles à la décision ont survécu.

## 7. Les autres choix auraient-ils été meilleurs ?

Le mode ombre ne voit que la route choisie. Si une route ne reçoit que des tâches faciles, elle paraîtra fiable à tort. Trois moyens, du moins cher au plus fort :

| Moyen | Coût | Ce qu'il prouve |
|---|---|---|
| Comparer des tâches semblables | Nul | Un indice seulement : les agents choisissent selon des critères non enregistrés |
| **Tâches jumelles** : même question en lecture seule sur deux routes gratuites | Environ 20 paires, lancées à la main | Un gros écart, sur ces tâches |
| Tirage au sort entre routes jugées équivalentes, probabilité notée | Change le routage : accord séparé | L'effet réel, sur l'usage courant |

**Règles des jumelles** : lancement explicite ; aucune route payante (G1, décision opérateur 20/12) ; pas de code privé vers `antigravity-cli`, route non privée ; réponses jugées par l'opérateur sans voir la route.

**Limite** : avec 20 paires départagées, il faut au moins 15 victoires pour conclure. Une route réellement meilleure 8 fois sur 10 serait reconnue dans 80 % des cas ; 7 fois sur 10, dans 42 % seulement.

## 8. Étapes et arrêt

```mermaid
flowchart TB
    E1["Étape 1<br/>Rejouer l'historique du Mac"] --> Q1{"Assez d'issues<br/>et d'échecs ?"}
    Q1 -->|"non, presque tout<br/>réussit"| S["Arrêt<br/>on garde le rapport"]
    Q1 -->|"oui, ou trop peu<br/>d'exemples"| E2["Étape 2<br/>Mode ombre"]
    E2 --> Q2{"Bilan à 200,<br/>puis 400 issues"}
    Q2 -->|"aucun gain"| S
    Q2 -->|"gain démontré"| E3["Étape 3<br/>Tâches jumelles"]
    E3 --> Q3{"Meilleur choix<br/>et accord de<br/>l'opérateur ?"}
    Q3 -->|"non"| S
    Q3 -->|"oui"| E4["Étape 4<br/>Conseil sur les choix<br/>réversibles"]

    classDef ajout fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    classDef choix fill:#ede9fe,stroke:#7c3aed,color:#2e1065,stroke-width:2px
    classDef tard fill:#f3f4f6,stroke:#6b7280,color:#111827,stroke-width:2px
    class E1,E2 ajout
    class Q1,Q2,Q3 choix
    class S,E3,E4 tard
```

**Étape 1 : une commande en lecture seule.** Elle affiche, par route, le nombre d'issues, les coupures, les durées, les remplacements et le modèle utilisé, puis compare M0, M1 et M2 sur l'historique. Elle est utile même si l'expérience s'arrête là. Elle ne modifie rien.

| # | Critère de l'étape 1 |
|---|---|
| T1 | Les coupures de DSH à 300 s (#696) et le remplacement d'`agy` par ChatGPT ressortent |
| T2 | Au moins 95 % des délégations terminées ont une durée ; les autres sont listées |
| T3 | Un faux prompt, un faux secret et une `request_key` parlante n'apparaissent nulle part |
| T4 | Les bases sont inchangées |
| T5 | Aucune prédiction rejouée n'utilise une donnée postérieure au choix |

**Règles d'arrêt**, fixées avant de voir les résultats :

| Moment | On arrête si |
|---|---|
| Fin de l'étape 1 | Moins de 5 % d'échecs sur au moins 200 issues : rien à prédire |
| 200 issues en mode ombre | M3 ne fait pas mieux que la meilleure référence, même de peu |
| 400 issues | Le gain n'est toujours pas démontré |
| À tout moment | Plus de 5 % de trajectoires manquantes sans cause corrigée, ou un contenu trouvé dans le journal |

Regarder deux fois augmente un peu le risque de conclure à tort. C'est acceptable ici, car un gain ne mène qu'à l'étape 3.

## 9. La place d'OpenTelemetry

Le journal suffit à l'expérience. OpenTelemetry devient un **format d'export**, ajouté si un outil doit lire les trajectoires : un span par délégation, de l'envoi à l'issue, avec les sorties en attributs `reprise.prediction.*`. Les [conventions GenAI](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/CHANGELOG.md) seraient épinglées à `v0.1.0`, car elles changent encore.

| Retiré de la v0.1 | Raison | Reviendrait si |
|---|---|---|
| Collecteur | Un programme à tenir à jour, sans lecteur | Plusieurs sources à réunir |
| Émission en direct partout | L'issue est écrite à 19 endroits dans `expert_mcp.py` : un oubli créerait une seconde vérité | Un besoin en temps réel |
| Catalogue de spans, 80 attributs | L'expérience n'utilise que les champs de la section 3 | Le niveau « action d'outil » commence |
| Propagation `traceparent` | Claude Code n'envoie rien en stdio ([mesure](MCP-INVERSE.md)) | Une liaison le transmet |
| Autonomie réduite en cas de panne de mesure | Une panne de mesure ne doit pas gêner un travail légitime | — |

**Décisions ouvertes de la v0.1**

| Question | Réponse proposée |
|---|---|
| Rétention | 180 jours pour les trajectoires, durée déjà déclarée pour `routing_events` (sa purge n'est appelée que dans les tests) |
| Seuil de surprise | Aucun avant l'étape 2 ; il se règle sur une série, pas sur un cas |
| Nom de modèle | Oui, en local |
| `reprise.project.id` | Non : inutile au premier prédicteur |
| Collecteur | Aucun |
| Format | JSONL local ; OTLP/JSON à l'export |

## 10. Sources de l'idée

| Référence du texte d'origine | État |
|---|---|
| JEPA conditionné par l'action | [V-JEPA 2](https://arxiv.org/abs/2506.09985), résumé lu : 62 heures de vidéos de robot après un long pré-entraînement. Reprise n'a rien de comparable, d'où l'absence de réseau de neurones |
| Hiérarchie de niveaux | [H-JEPA](https://arxiv.org/abs/2610.06805), lu en partie : les prédictions d'un niveau servent de sous-buts au niveau inférieur |
| SADL | [SADL, 2026](https://arxiv.org/abs/2611.21596), résumé et page de synthèse lus. Porte sur des encodeurs appris, en robotique : seule la mise en garde se transpose |
| Marques `8f4b`, `1d11`, `ee27` | **Non vérifiées** : renvois internes à la conversation d'origine, illisibles hors d'elle |

## Annexe A — Le modèle réellement utilisé

Une prédiction par route n'a de sens que si l'on sait quel modèle a travaillé. La v0.2 disait l'information hors de portée pour DSH et `agy` : c'était faux. Essai du 24/12 avec les vrais programmes Linux et un faux fournisseur local :

| Agent | Source | Force de la preuve |
|---|---|---|
| DSH 0.3.0-rc.4 | Journal de session, champ `responseModel` | Nom annoncé par le fournisseur. Absent si identique ou non donné : à noter « aucun écart signalé » |
| `agy` 1.6.3 | `transcript.jsonl`, étape `PLANNER_RESPONSE`, champ `model` | Modèle appelé. Le remplacement silencieux de Helium (#698) y est visible |
| Claude Code | Reçu : `model` ou `effective_model` | Lu dans le code, non rejoué |
| Codex | Réponse du serveur à l'ouverture | Lu dans le code, non rejoué ; seulement si un modèle est demandé |
| ChatGPT, Meta AI, AutoClaw | Non cherchée | « Non vérifié » |

Ces champs ne sont pas documentés : s'ils disparaissent, la valeur devient « non vérifié ». Un écart avertit, il ne bloque rien.

## Annexe B — Les sessions hors Reprise

Les sessions `claude -p` directes, trouvées par `claude_direct_sessions.py` (#690), sont **comptées mais exclues** des trajectoires : Reprise n'a vu ni l'état ni le choix. Leur nombre dit quelle part du travail échappe à l'expérience. Limites : Claude Code seulement, 7 jours.

## Journal des versions

| Version | Date | Changement |
|---|---|---|
| 0.1 | 24/12/2026 | Proposition de l'opérateur : principes, catalogue de spans, liste blanche, métriques, phases, six décisions ouvertes. |
| 0.2 | 24/12/2026 | Confrontation au code et aux conventions : lecture des bases au lieu d'émetteurs, règles assouplies. |
| 0.3 | 24/12/2026 | Recentrage sur le but donné par l'opérateur : un prédicteur d'issue en mode ombre. Trajectoire, étiquettes, références, simulation, tâches jumelles et règles d'arrêt ajoutées. Boucle reprise du schéma de l'opérateur ; champs encore provisoires. Modèle utilisé et sessions hors Reprise en annexes. Collecteur et catalogue de spans retirés. Trois schémas. |
