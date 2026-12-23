# Spécification — MCP inversé, mesuré avec OpenTelemetry

> **Version** : 0.6 (brouillon évolutif, 23/12/2026).
> **Statut** : [prototype](../../experiments/mcp-inverse/README.md) codé dans `experiments/`, C1 à C7 réussis en simulation, puis essai en vraie session sur Mac le 23/12 ([rapport](../../experiments/mcp-inverse/REPORT.md)). **Suite** : l'opérateur a retenu ACP le 23/12 ([spécification ACP](ACP.md), #688). Rien n'est intégré à l'application.
> **Suivi** : [#685](https://github.com/heraisys-sas/reprise-harness/issues/685) ; panel d'experts et arbitrage : [#683](https://github.com/heraisys-sas/reprise-harness/issues/683).
> **Évolution** : cette spécification et ses schémas s'affinent au fur et à mesure (décision opérateur 23/12, #685). Voir le [journal des versions](#13-journal-des-versions).

Sauf mention contraire, les choix ci-dessous sont des choix d'agent, à valider.

**Couleurs des schémas de flux** : bleu = agent, violet = Reprise, vert = outil tiers, orange = observation, gris = pas encore décidé ou hors prototype.

## 1. L'idée en un schéma

Aujourd'hui, Reprise ne voit pas les appels qu'un agent adresse à ses autres serveurs MCP. Avec le MCP inversé, elle se place sur le chemin : **serveur MCP pour l'agent, client MCP du serveur tiers**. Elle relaie l'appel et en garde une trace sans contenu (définition validée, décision opérateur 23/12, #685).

```mermaid
flowchart LR
    subgraph avant["Aujourd'hui"]
        direction LR
        A1["Agent"] -->|"outils Reprise"| R1["Reprise"]
        A1 -->|"appel direct, invisible pour Reprise"| T1["Serveur MCP tiers"]
    end
    subgraph apres["Avec le MCP inversé"]
        direction LR
        A2["Agent"] -->|"un seul point de passage"| R2["Reprise"]
        R2 -->|"appel relayé"| T2["Serveur MCP tiers"]
        R2 --> J2[("Journal")]
    end
    avant ~~~ apres

    classDef agent fill:#dbeafe,stroke:#2563eb,color:#172554,stroke-width:2px
    classDef reprise fill:#ede9fe,stroke:#7c3aed,color:#2e1065,stroke-width:2px
    classDef tiers fill:#dcfce7,stroke:#16a34a,color:#052e16,stroke-width:2px
    classDef trace fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    class A1,A2 agent
    class R1,R2 reprise
    class T1,T2 tiers
    class J2 trace
```

Le service gh (#270) suit déjà ce principe pour GitHub : accès centralisé, acteur identifié, audit. Le prototype vérifie s'il vaut pour un serveur que Reprise n'a pas écrit.

**Question à trancher** : le relais donne-t-il une trace plus utile que les journaux déjà lus par Reprise, sans gêner l'agent ?

## 2. Architecture du prototype

```mermaid
flowchart LR
    CC["Claude Code<br/>lancé à la main"]

    subgraph relais["Voie 1 : relais"]
        REL["Relais MCP"]
        GIT["mcp-server-git<br/>git_status"]
    end
    subgraph observation["Voie 2 : observation"]
        REC["Récepteur local<br/>OpenTelemetry"]
    end
    subgraph existant["Déjà en place"]
        LOG["Journaux locaux<br/>de Claude Code"]
    end

    J[("Journal d'essai<br/>sans contenu")]
    CMP["Comparaison<br/>apporte-t-il plus ?"]

    CC -->|"appel MCP"| REL
    REL <-->|"relayé"| GIT
    CC -.->|"OTLP"| REC
    CC -.->|"écrit"| LOG
    REL --> J
    REC -->|"rapproche"| J
    J --> CMP
    LOG --> CMP

    classDef agent fill:#dbeafe,stroke:#2563eb,color:#172554,stroke-width:2px
    classDef reprise fill:#ede9fe,stroke:#7c3aed,color:#2e1065,stroke-width:2px
    classDef tiers fill:#dcfce7,stroke:#16a34a,color:#052e16,stroke-width:2px
    classDef trace fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    class CC agent
    class REL,CMP reprise
    class GIT tiers
    class REC,J,LOG trace
```

Le trio agent, serveur et outil est validé (décision opérateur 23/12, #685).

| Élément | Choix | Raison |
|---|---|---|
| Agent | Claude Code, session locale connectée, lancée à la main avec les variables OpenTelemetry dans son environnement (décision opérateur 23/12, #685) | Il sait exporter vers OpenTelemetry. |
| Transport du relais | stdio (choix d'agent, à valider ; voir [Q3](#9-questions-et-réponses)) | Identifiant partagé présent, et aucun port ouvert pour le relais. |
| Serveur tiers | [`mcp-server-git`](https://pypi.org/project/mcp-server-git/), épinglé à `2026.12.18` | Local et sans secret. |
| Outil relayé | `git_status` seulement | Lecture, résultat facile à comparer. |
| Récepteur | OTLP `http/json`, actif pendant l'essai | Lisible avec la bibliothèque standard Python. |
| Emplacement | `experiments/` | Les intégrations installées ne changent pas. |

**Hors prototype** : outils d'écriture, autres agents, interface, micro-VM (#313), reçus signés. ACP est l'[étape suivante](#11-acp-létape-suivante), pas une partie de cet essai. A2A est écarté : il fait dialoguer des agents, il ne relaie pas des outils (décision opérateur 23/12, #685).

## 3. Le trajet d'un appel

```mermaid
sequenceDiagram
    autonumber
    actor O as Opérateur
    box rgba(37, 99, 235, 0.14) Agent
        participant C as Claude Code
    end
    box rgba(124, 58, 237, 0.14) Reprise
        participant R as Relais
    end
    box rgba(22, 163, 74, 0.14) Outil tiers
        participant G as mcp-server-git
    end
    box rgba(234, 88, 12, 0.14) Observation
        participant J as Journal
        participant T as Récepteur
    end

    O->>C: Lance l'essai avec un work_id
    C->>R: git_status + tool_use_id
    R->>J: Appel ouvert (running, tool_use_id)
    R->>G: Même appel, inchangé
    G-->>R: Résultat
    R->>J: Appel fermé (finished, durée, tailles)
    R-->>C: Même résultat, non modifié
    C--)T: Événement + même tool_use_id
    T->>J: Rapproche par tool_use_id
    Note over R,J: Ni prompt, ni arguments, ni résultat, ni message d'erreur
```

L'ouverture est écrite **avant** l'envoi : si le relais s'arrête en plein appel, le journal garde la preuve qu'une tentative a pu avoir lieu.

## 4. Les états d'un appel

Les noms viennent des états déjà utilisés par Reprise ; aucun nouveau vocabulaire n'est créé.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> running: appel ouvert
    running --> finished: résultat reçu
    running --> failed: erreur explicite du serveur
    running --> indeterminate: délai dépassé ou relais coupé
    indeterminate --> finished: preuve retrouvée
    indeterminate --> failed: échec prouvé
    finished --> [*]
    failed --> [*]

    classDef ok fill:#dcfce7,stroke:#16a34a,color:#052e16
    classDef ko fill:#fee2e2,stroke:#dc2626,color:#450a0a
    classDef doute fill:#ffedd5,stroke:#ea580c,color:#431407
    classDef cours fill:#ede9fe,stroke:#7c3aed,color:#2e1065
    class finished ok
    class failed ko
    class indeterminate doute
    class running cours
```

`indeterminate` n'entraîne jamais de rejeu automatique.

## 5. Ce que contient la trace

```mermaid
erDiagram
    ESSAI ||--o{ APPEL : regroupe
    ESSAI ||--o{ EVENEMENT : regroupe
    APPEL |o--o| EVENEMENT : "rapproché de"
    ESSAI {
        string work_id PK
        string agent
        string version_agent
        datetime debut
    }
    APPEL {
        string call_id PK
        string work_id FK
        string tool_use_id
        string serveur
        string outil
        string etat
        int duree_ms
        int octets_entree
        int octets_sortie
    }
    EVENEMENT {
        string event_id PK
        string work_id FK
        string session_id
        string tool_use_id
        string etat
        int duree_ms
    }
```

- `work_id` identifie l'essai. Le relais le reçoit au lancement et Claude Code le porte dans `OTEL_RESOURCE_ATTRIBUTES`.
- `tool_use_id` relie l'appel et l'événement. Claude Code le transmet au relais dans `params._meta["claudecode/toolUseId"]` et le répète dans `claude_code.tool_result`.
- Le récepteur ne garde qu'une **liste blanche** de champs. Tout le reste est jeté, même si l'agent l'envoie.
- Un appel sans événement, ou l'inverse, reste visible comme **non rapproché** : le trou n'est pas masqué.
- Le contenu des échanges n'est jamais enregistré, messages d'erreur compris (G2, décision opérateur 20/12, D12). Un échec est noté par son seul état et une catégorie fixe.

### Rapprocher les appels, même parallèles

```mermaid
flowchart LR
    A["Appel relayé"] --> Q{"tool_use_id<br/>présent ?"}
    Q -->|"oui"| E{"Un seul<br/>événement<br/>identique ?"}
    E -->|"oui"| OK["Rapproché"]
    E -->|"non"| NR["Non rapproché<br/>visible au journal"]
    Q -->|"non"| F{"Un seul candidat ?<br/>même outil,<br/>même moment"}
    F -->|"oui"| P["Rapproché<br/>par déduction"]
    F -->|"non"| NR

    classDef neutre fill:#ede9fe,stroke:#7c3aed,color:#2e1065,stroke-width:2px
    classDef ok fill:#dcfce7,stroke:#16a34a,color:#052e16,stroke-width:2px
    classDef doute fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    class A,Q,E,F neutre
    class OK ok
    class P,NR doute
```

- **Cas normal** : `tool_use_id` suffit. L'ordre et l'heure ne servent pas, donc deux appels identiques et simultanés restent distincts.
- **Secours** : la clé `claudecode/toolUseId` ne figure pas dans la documentation consultée et peut disparaître d'une version à l'autre. Sans elle, un appel n'est rapproché que s'il a un candidat unique : même `work_id`, même outil, intervalles qui se recouvrent.
- **Appels parallèles sans identifiant** : plusieurs candidats, donc **non rapprochés**. Reprise ne devine pas.
- **Transparence** : le journal distingue le rapprochement par identifiant et par déduction. Seul le premier compte pour C3 (choix d'agent, à valider).

## 6. Avertir plutôt que bloquer

Seules les trois gardes de la règle D12 peuvent refuser un appel (décision opérateur 20/12, D12). Tout le reste avertit et laisse passer (décision opérateur 22/12, #675).

```mermaid
flowchart LR
    A["Appel reçu"] --> G{"Garde D12<br/>en jeu ?"}
    G -->|"oui"| X["Refus expliqué"]
    G -->|"non"| D{"Autre<br/>anomalie ?"}
    D -->|"oui"| W["Avertissement au journal"]
    D -->|"non"| P["Appel relayé"]
    W --> P

    classDef neutre fill:#ede9fe,stroke:#7c3aed,color:#2e1065,stroke-width:2px
    classDef ok fill:#dcfce7,stroke:#16a34a,color:#052e16,stroke-width:2px
    classDef ko fill:#fee2e2,stroke:#dc2626,color:#450a0a,stroke-width:2px
    classDef alerte fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    class A,G,D neutre
    class P ok
    class X ko
    class W alerte
```

- **Gardes D12** : coût payant implicite (G1), fuite de secret (G2), action irréversible silencieuse (G3).
- **Autre anomalie** : par exemple un récepteur absent ou un argument inhabituel.
- **Secret dans les arguments** : toléré dans cet essai **uniquement parce que le serveur est local** (décision opérateur 23/12, #685). Il ne doit jamais atteindre le journal (C7). Avec un serveur distant, G2 s'appliquerait avant l'envoi.

| Panne | Comportement |
|---|---|
| Récepteur arrêté | L'appel passe ; la trace est marquée incomplète. |
| Serveur tiers en erreur | `failed`. Le message complet va à l'agent, jamais au journal. |
| Relais arrêté en plein appel | `indeterminate` au redémarrage, sans rejeu. |
| Relais indisponible au lancement | Erreur explicite ; le serveur reste utilisable en direct. |

## 7. Critères de réussite

| # | Mesure | Seuil proposé |
|---|---|---|
| C1 | Résultats relayés identiques à l'appel direct, dépôt inchangé | 20 sur 20 |
| C2 | Une seule entrée au journal par appel, avec le bon `work_id` | 20 sur 20 |
| C3 | Appels rapprochés par `tool_use_id` de l'événement de Claude Code | au moins 19 sur 20 et 0 rapprochement faux ; 6 appels simultanés, vérifiés en simulation (décision opérateur 23/12, #685) |
| C4 | Surcoût médian du relais | moins de 100 ms |
| C5 | Récepteur coupé : appels perdus | 0 |
| C6 | Relais coupé en plein appel | `indeterminate`, 0 rejeu |
| C7 | Faux secret retrouvé au journal, dans les trois cas ci-dessous | 0 occurrence |
| C8a | **Observabilité** : ce que la trace ajoute au journal natif de Claude Code (`~/.claude/projects`), et part des actions de l'agent que le relais ne voit pas | mesuré, sans seuil |
| C8b | **Gouvernance** : ce que le relais permettrait sur un outil à effets de bord | analysé, non testé |

**C3 et la simultanéité** : en vraie session, les six appels « parallèles » ne se sont pas chevauchés. Explication probable, reproduite en simulation : le modèle les écrit l'un après l'autre et `git_status` finit en une vingtaine de millisecondes. Une session réelle ne garantit donc pas le chevauchement.

### C7 en détail

Un faux secret est placé dans `repo_path`, puis cherché dans **tout** ce que l'essai écrit : journal, sorties du relais, sortie d'erreur du serveur tiers.

| Cas | Pourquoi |
|---|---|
| Appel réussi, chemin contenant le faux secret | Les arguments ne doivent pas fuir. |
| Appel en erreur, chemin inexistant contenant le faux secret | `mcp-server-git` **recopie l'argument dans son message d'erreur** (« Error executing tool git_status: <chemin> », vérifié le 23/12). |
| Même erreur avec `OTEL_LOG_TOOL_DETAILS=1` | Claude Code envoie alors les arguments et l'erreur au récepteur : la liste blanche doit les jeter. Cette option reste coupée le reste du temps. |

### C8 en détail

Un seul outil en lecture apporte peu d'observabilité. C8 sépare donc deux gains (décision opérateur 23/12, #685) :

| Gain | Attendu ici | Ce que le rapport doit montrer |
|---|---|---|
| **C8a — Observabilité** | Faible | Les informations absentes des journaux déjà lus, et le nombre d'actions internes (Bash, éditions) invisibles pour le relais sur une courte session mixte. |
| **C8b — Gouvernance** | Potentiellement fort | Pour un outil à effets de bord choisi avec l'opérateur : les identifiants gardés par Reprise plutôt que par chaque agent, et les gardes D12 applicables avant l'appel. |

L'essai ne **prouve** pas C8b, puisque `git_status` n'a ni identifiant secret ni effet de bord : il dit si un second essai le mérite. C8 réussit si C8a apporte une information utile ou si l'opérateur juge C8b assez solide (choix d'agent, à valider).

**Sortie** (décision opérateur 23/12, #685) : dans les deux cas, un `REPORT.md` conclut l'essai et ACP est l'étape suivante.

- **C8 réussit** : ACP devient la couche au-dessus du relais.
- **C8 échoue faute de visibilité sur Bash et les éditions internes** : ACP est le plan B immédiat, prototypé à la place. Le relais MCP seul n'est pas généralisé.

Si C8 échoue pour une autre raison, le rapport la nomme et l'opérateur choisit la suite (choix d'agent, à valider).

**Décision** (opérateur 23/12, #685) : ACP est prototypé maintenant, sans second essai de gouvernance. Le relais reste une expérience ; ACP l'injecte dans son propre essai.

## 8. Limites connues

- **Résultat de C8a, en simulation et en vraie session** : le journal natif contient déjà tous les appels relayés, plus Bash et les écritures. Le relais n'apporte presque rien en observabilité ; son intérêt dépendrait de C8b.
- Le relais ne voit que les outils MCP qui passent par lui. Le bash et les modifications de fichiers internes à l'agent lui échappent ; OpenTelemetry peut en montrer une partie, à mesurer. Si cela ne suffit pas, voir le [plan B](#11-acp-létape-suivante).
- Le rapprochement dépend d'une clé propre à Claude Code. Un autre agent demandera sa propre vérification.
- Les traces détaillées de Claude Code sont en bêta et les [conventions OpenTelemetry pour l'IA](https://www.dash0.com/knowledge/opentelemetry-genai-semantic-conventions-explained) encore en développement : la traduction tient dans un seul module.
- Le `work_id` attribue un appel ; ce n'est pas une preuve de sécurité.

## 9. Questions et réponses

| # | Question | Réponse | État |
|---|---|---|---|
| Q1 | Définition du « MCP inversé » | Relais sur le chemin : serveur MCP pour l'agent, client MCP du serveur tiers. Trace sans contenu, `indeterminate` conservé sans rejeu. | **Validée** (décision opérateur 23/12, #685) |
| Q2 | Trio d'essai | Claude Code, `mcp-server-git` épinglé, `git_status` seul, dans `experiments/`. | **Validé** (décision opérateur 23/12, #685) |
| Q3 | stdio ou HTTP local ? | Les deux conviennent. **stdio proposé** : c'est le transport actuel de Reprise, il n'ouvre pas de port, et tout agent ACP doit l'accepter. | Levée ; stdio confirmé en vraie session ; choix à valider |
| Q4 | Quel identifiant partagé ? | `tool_use_id`, reçu dans `_meta` **en HTTP comme en stdio**. `traceparent` n'arrive qu'en HTTP et avec les traces bêta. | Levée ; confirmée en vraie session pour stdio |
| Q5 | Session Claude Code | Locale, connectée, lancée à la main avec les variables OpenTelemetry. | **Validée** (décision opérateur 23/12, #685) |

### Résultats de la sonde (Q3 et Q4)

[`probe.py`](../../experiments/mcp-inverse/probe.py) lance le vrai Claude Code 2.1.357 avec un **faux modèle local** : cinq appels simultanés, dont une erreur, sur Linux, le 23/12/2026.

| Mesure | HTTP | stdio |
|---|---|---|
| `tool_use_id` reçu par le serveur MCP | 3 sur 3 | 2 sur 2 |
| `traceparent`, traces bêta activées | 3 sur 3 | 0 sur 2 |
| `traceparent`, traces bêta coupées | 0 sur 3 | 0 sur 2 |
| Appels rapprochés d'un seul événement | 3 sur 3 | 2 sur 2 |

En HTTP, le `traceparent` mène au même `tool_use_id` : les deux chemins concordent.

**Confirmé en conditions réelles pour stdio** : 21 appels sur 21 rapprochés par `tool_use_id` dans une session connectée, sur Mac, le 23/12. Le transport HTTP n'a été essayé qu'en simulation. Dans la simulation, `CLAUDE_CODE_PROPAGATE_TRACEPARENT=1` était nécessaire, car le modèle n'était pas à l'adresse d'Anthropic ; la documentation annonce le même comportement par défaut avec l'adresse normale. SSE n'a pas été testé.

## 10. Feuille de route

```mermaid
flowchart LR
    S["Spec<br/>Q1 à Q5 traitées"] --> GO["Feu vert<br/>donné le 23/12"]
    GO --> P["Prototype MCP<br/>essayé le 23/12"]
    P --> M{"C8 : gain<br/>suffisant ?"}
    M -->|"oui"| E["Relais MCP étendu<br/>puis ACP au-dessus"]
    M -->|"non, Bash et éditions<br/>invisibles"| B["Plan B immédiat<br/>prototype ACP à la place"]
    E --> ACP["ACP<br/>pilote les agents locaux"]
    B --> ACP

    classDef suite fill:#ede9fe,stroke:#7c3aed,color:#2e1065,stroke-width:2px
    classDef choix fill:#dbeafe,stroke:#2563eb,color:#172554,stroke-width:2px
    classDef ok fill:#dcfce7,stroke:#16a34a,color:#052e16,stroke-width:2px
    classDef planb fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    class S,ACP suite
    class M choix
    class GO,P ok
    class E ok
    class B planb
```

Dans ce schéma, le vert marque les étapes faites et l'issue favorable, l'orange le plan B. L'opérateur a retenu le plan B le 23/12. Un écart sur C1 à C7 fait corriger la spec, puis relancer l'essai.

## 11. ACP, l'étape suivante

L'[Agent Client Protocol](https://agentclientprotocol.com/protocol/v1/overview) permet à Reprise de lancer et de piloter un agent : ouvrir une session, envoyer une demande, suivre ses actions, l'annuler. Il ne remplace pas MCP : il se place au-dessus (décision opérateur 23/12, #685).

```mermaid
flowchart LR
    R["Reprise"]

    subgraph locaux["Agents locaux compatibles ACP"]
        A["Agent CLI ou de code"]
        REL["Relais MCP<br/>injecté par Reprise"]
        T["Serveurs MCP tiers"]
        A -->|"appel MCP"| REL
        REL --> T
    end
    subgraph fermes["Interfaces fermées"]
        F["ChatGPT Desktop<br/>Meta AI"]
    end

    R -->|"ACP : ouvre la session<br/>et fournit le relais"| A
    A -.->|"ACP : actions signalées"| R
    R <-->|"bridges actuels"| F

    classDef agent fill:#dbeafe,stroke:#2563eb,color:#172554,stroke-width:2px
    classDef reprise fill:#ede9fe,stroke:#7c3aed,color:#2e1065,stroke-width:2px
    classDef tiers fill:#dcfce7,stroke:#16a34a,color:#052e16,stroke-width:2px
    classDef ferme fill:#f3f4f6,stroke:#6b7280,color:#111827,stroke-width:2px
    class A agent
    class R,REL reprise
    class T tiers
    class F ferme
```

| Issue de C8 | Rôle d'ACP | Ce que devient le relais MCP |
|---|---|---|
| **Réussite** | Couche au-dessus : pilote les agents locaux et leur injecte le relais automatiquement. | Étendu à d'autres outils et agents. |
| **Échec par manque de contexte** | Plan B immédiat, prototypé à la place. | Pas généralisé seul ; le code de l'essai reste une expérience. |

**Pourquoi ACP répond aux deux cas**
- **Injection** : à l'ouverture d'une session, le client fournit la liste des serveurs MCP. Tout agent ACP doit accepter ceux en stdio ([session-setup](https://agentclientprotocol.com/protocol/v1/session-setup)). Plus besoin de modifier la configuration de chaque agent.
- **Contexte** : l'agent signale ses propres actions, dont les commandes et les modifications de fichiers ([tool-calls](https://agentclientprotocol.com/protocol/tool-calls)), que le relais MCP ne voit pas.

**À vérifier pour chaque agent** : la norme *recommande* de se connecter aux serveurs fournis et de signaler les actions, sans l'imposer. Le premier critère d'un prototype ACP serait donc de mesurer ces deux points.

### Couverture

| Cible | Voie |
|---|---|
| Agents CLI ou de code compatibles ACP (adaptateurs publiés pour Claude Code et Codex ; `agy acp` pour Antigravity) | ACP, après essai de chacun |
| DSH | ACP partiel : son serveur [ne reprend pas encore une session](https://socket.dev/npm/package/@deepseek-ai/dsh-acp) ; garder l'adaptateur actuel pour la reprise |
| ChatGPT Desktop, Meta AI et autres interfaces fermées | Bridges actuels de Reprise, toujours nécessaires |

ACP n'étend donc pas la couverture aux interfaces fermées et ne justifie le retrait d'aucun de leurs bridges (décision opérateur 23/12, #685).

## 12. Comment cette spécification évolue

1. Chaque réponse à une question ouverte met à jour la section concernée **et** son schéma, dans la même PR.
2. Une décision de l'opérateur remplace la mention « choix d'agent » par sa date et son issue.
3. La version change à chaque affinage, avec une ligne au journal ci-dessous.
4. Une fois le prototype validé, les règles retenues passent dans `docs/contracts/`, qui fait foi.

## 13. Journal des versions

| Version | Date | Changement |
|---|---|---|
| 0.1 | 23/12/2026 | Première version : définition, sept schémas, critères et questions ouvertes. |
| 0.2 | 23/12/2026 | ACP devient l'étape suivante dans les deux issues de C8 (décision opérateur, #685) : section 11, schéma de couverture, feuille de route et règle de sortie revues. |
| 0.3 | 23/12/2026 | Arbitrage opérateur sur la v0.1 : Q1, Q2 et Q5 validées, C7 et C8 précisés, A2A retiré. Q3 et Q4 levées en simulation par une sonde ; rapprochement des appels parallèles documenté, avec son schéma. |
| 0.4 | 23/12/2026 | Prototype codé et mesuré en simulation. C8a comparé au journal natif de Claude Code, et non à `claude_session_observer.py`, qui observe les quotas de Claude Desktop. |
| 0.5 | 23/12/2026 | Essai en vraie session sur Mac : `tool_use_id` et C8a confirmés. Seuil de C3 corrigé, car une session réelle ne garantit pas des appels simultanés. |
| 0.6 | 23/12/2026 | Décision opérateur : critère C3 validé, passage au prototype ACP (#688), décrit dans [ACP.md](ACP.md). |
