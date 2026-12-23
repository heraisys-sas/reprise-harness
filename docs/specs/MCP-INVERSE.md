# Spécification — MCP inversé, mesuré avec OpenTelemetry

> **Version** : 0.2 (brouillon évolutif, 23/12/2026).
> **Statut** : prototype **non implémenté** au commit `dev @ 7f03082` ; le code attend le feu vert de l'opérateur.
> **Suivi** : [#685](https://github.com/heraisys-sas/reprise-harness/issues/685) ; panel d'experts et arbitrage : [#683](https://github.com/heraisys-sas/reprise-harness/issues/683).
> **Évolution** : cette spécification et ses schémas s'affinent au fur et à mesure (décision opérateur 23/12, #685). Voir le [journal des versions](#13-journal-des-versions).

Sauf mention contraire, les choix ci-dessous sont des choix d'agent, à valider.

**Couleurs des schémas de flux** : bleu = agent, violet = Reprise, vert = outil tiers, orange = observation, gris = pas encore décidé ou hors prototype.

## 1. L'idée en un schéma

Aujourd'hui, Reprise ne voit pas les appels qu'un agent adresse à ses autres serveurs MCP. Avec le MCP inversé, elle se place sur le chemin, relaie l'appel et en garde une trace.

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

| Élément | Choix proposé | Raison |
|---|---|---|
| Agent | Claude Code, lancé à la main | Il sait exporter vers OpenTelemetry. |
| Serveur tiers | [`mcp-server-git`](https://pypi.org/project/mcp-server-git/), version épinglée | Local et sans secret. |
| Outil relayé | `git_status` seulement | Lecture, résultat facile à comparer. |
| Récepteur | OTLP `http/json`, actif pendant l'essai | Lisible avec la bibliothèque standard Python. |
| Emplacement | `experiments/` | Les intégrations installées ne changent pas. |

**Hors prototype** : outils d'écriture, autres agents, interface, A2A, micro-VM (#313), reçus signés. ACP est l'[étape suivante](#11-acp-létape-suivante), pas une partie de cet essai.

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
    C->>R: tools/call git_status
    R->>J: Appel ouvert (running)
    R->>G: Même appel, inchangé
    G-->>R: Résultat
    R->>J: Appel fermé (finished, durée, tailles)
    R-->>C: Même résultat, non modifié
    C--)T: Événement claude_code.tool_result
    T->>J: Rapproche de l'appel
    Note over R,J: Ni prompt, ni arguments, ni résultat dans le journal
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

Pour préparer une éventuelle traduction vers A2A, sans l'implémenter :

| État Reprise | État A2A le plus proche | Remarque |
|---|---|---|
| `running` | `WORKING` | |
| `finished` | `COMPLETED` | Fin de l'appel, pas preuve d'un travail juste. |
| `failed` | `FAILED` | |
| `indeterminate` | aucun | À conserver tel quel, sans le convertir en échec. |
| `needs_input` | `INPUT_REQUIRED` | Hors prototype. |
| `blocked_auth` | `AUTH_REQUIRED` | Hors prototype. |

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
- Un appel sans événement, ou l'inverse, reste visible comme **non rapproché** : le trou n'est pas masqué.
- Le contenu des échanges n'est jamais enregistré (G2, décision opérateur 20/12, D12).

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
- **Secret dans les arguments** : l'outil de l'essai est local, donc l'appel passe ; le secret ne doit pas atteindre le journal (critère C7).

| Panne | Comportement |
|---|---|
| Récepteur arrêté | L'appel passe ; la trace est marquée incomplète. |
| Serveur tiers arrêté | `failed`, avec la cause rendue à l'agent. |
| Relais arrêté en plein appel | `indeterminate` au redémarrage, sans rejeu. |
| Relais indisponible au lancement | Erreur explicite ; le serveur reste utilisable en direct. |

## 7. Critères de réussite

| # | Mesure | Seuil proposé |
|---|---|---|
| C1 | Résultats relayés identiques à l'appel direct, dépôt inchangé | 20 sur 20 |
| C2 | Une seule entrée au journal par appel, avec le bon `work_id` | 20 sur 20 |
| C3 | Appels rapprochés sans ambiguïté de l'événement de Claude Code | au moins 19 sur 20 |
| C4 | Surcoût médian du relais | moins de 100 ms |
| C5 | Récepteur coupé : appels perdus | 0 |
| C6 | Relais coupé en plein appel | `indeterminate`, 0 rejeu |
| C7 | Faux secret placé dans les arguments, retrouvé au journal | 0 occurrence |
| C8 | Comparaison écrite avec `claude_session_observer.py` et les journaux locaux | au moins une information utile en plus |

**Sortie** (décision opérateur 23/12, #685) : dans les deux cas, un `REPORT.md` conclut l'essai et ACP est l'étape suivante.

- **C8 réussit** : ACP devient la couche au-dessus du relais.
- **C8 échoue parce que le relais voit trop peu des actions internes de l'agent** : ACP est le plan B immédiat, prototypé à la place. Le relais MCP seul n'est pas généralisé.

Si C8 échoue pour une autre raison, le rapport la nomme et l'opérateur choisit la suite (choix d'agent, à valider).

## 8. Limites connues

- Le relais ne voit que les outils MCP qui passent par lui. Le bash et les modifications de fichiers internes à l'agent lui échappent ; OpenTelemetry peut en montrer une partie, à mesurer. Si cela ne suffit pas, voir le [plan B](#11-acp-létape-suivante).
- Les traces détaillées de Claude Code sont en bêta et les [conventions OpenTelemetry pour l'IA](https://www.dash0.com/knowledge/opentelemetry-genai-semantic-conventions-explained) encore en développement : la traduction tient dans un seul module.
- Le `work_id` attribue un appel ; ce n'est pas une preuve de sécurité.

## 9. Questions ouvertes

| # | Question | Pourquoi elle compte | État |
|---|---|---|---|
| Q1 | Cette définition du « MCP inversé » convient-elle ? | #683 emploie le terme sans le définir. | Opérateur |
| Q2 | Le trio Claude Code, `mcp-server-git`, `git_status` convient-il ? | Il fixe la portée de l'essai. | Opérateur |
| Q3 | Relais en stdio ou en HTTP local ? | La [documentation de Claude Code](https://code.claude.com/docs/en/monitoring-usage) décrit l'envoi de `traceparent` en HTTP et SSE. Rien trouvé pour stdio, le transport actuel de Reprise. Côté ACP, stdio est le seul transport MCP que tout agent doit accepter : il faciliterait l'injection du relais. | À vérifier |
| Q4 | En stdio, quel identifiant rapproche l'appel et l'événement ? | Sans lui, C3 dépend de l'heure et de la durée. | À vérifier |
| Q5 | Quelle session Claude Code utiliser ? | La route `claude-code` était en `blocked_auth` dans #683. Les variables d'export se passent au lancement : Claude Code les ignore dans les réglages du projet. | Opérateur |

## 10. Feuille de route

```mermaid
flowchart LR
    S["Spec affinée<br/>Q1 à Q5 tranchées"] --> GO{"Feu vert<br/>opérateur"}
    GO --> P["Prototype MCP<br/>1 agent, 1 outil"]
    P --> M{"C8 : trace<br/>plus utile ?"}
    M -->|"oui"| E["Relais MCP étendu<br/>puis ACP au-dessus"]
    M -->|"non, contexte<br/>insuffisant"| B["Plan B immédiat<br/>prototype ACP à la place"]
    E --> ACP["ACP<br/>pilote les agents locaux"]
    B --> ACP
    ACP -.-> A2A["A2A<br/>si un agent l'adopte"]

    classDef suite fill:#ede9fe,stroke:#7c3aed,color:#2e1065,stroke-width:2px
    classDef choix fill:#dbeafe,stroke:#2563eb,color:#172554,stroke-width:2px
    classDef ok fill:#dcfce7,stroke:#16a34a,color:#052e16,stroke-width:2px
    classDef planb fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    classDef plustard fill:#f3f4f6,stroke:#6b7280,color:#111827,stroke-dasharray:5 4
    class S,P,ACP suite
    class GO,M choix
    class E ok
    class B planb
    class A2A plustard
```

Dans ce schéma, le vert et l'orange marquent les deux issues de l'essai. Un écart sur C1 à C7 fait corriger la spec, puis relancer l'essai.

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
