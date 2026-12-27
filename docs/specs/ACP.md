# Spécification — ACP, piloter les agents locaux depuis Reprise

> **Version** : 0.5 (brouillon évolutif, 26/12/2026).
> **Statut** : [prototype](../../experiments/acp/README.md) codé dans `experiments/`, huit critères réussis **en vraie session sur Mac**, pour Claude Code et pour Codex ([rapport](../../experiments/acp/REPORT.md)). Reste à choisir la suite. Rien n'est intégré à l'application.
> **Suivi** : [#688](https://github.com/heraisys-sas/reprise-harness/issues/688). Suite du [MCP inversé](MCP-INVERSE.md) (décision opérateur 23/12, #685).
> **Évolution** : cette spécification et ses schémas s'affinent au fur et à mesure (décision opérateur 23/12, #685). Voir le [journal des versions](#11-journal-des-versions).

Sauf mention contraire, les choix ci-dessous sont des choix d'agent, à valider.

**Couleurs des schémas** : bleu = agent, violet = Reprise, vert = outil tiers ou issue favorable, orange = incertitude ou refus, gris = hors ACP.

## 1. L'idée en un schéma

Le relais MCP ne voyait qu'un outil à la fois, et ni Bash ni les éditions. Avec l'[Agent Client Protocol](https://agentclientprotocol.com/protocol/v1/overview), Reprise **ouvre elle-même la session de l'agent** : elle voit ses actions, en autorise ou en refuse, l'arrête et le reprend.

```mermaid
flowchart LR
    R["Reprise<br/>un seul client ACP"]
    subgraph locaux["Agents locaux, sur le Mac"]
        direction TB
        AC["Adaptateur Claude"] --> C["Claude Code"]
        AX["Adaptateur Codex"] --> X["Codex"]
    end
    REL["Relais MCP<br/>fourni par Reprise"]
    T["Serveur MCP tiers"]
    J[("Journal<br/>sans contenu")]
    F["ChatGPT Desktop<br/>Meta AI"]

    R <-->|"ACP"| AC
    R <-->|"ACP"| AX
    C -->|"outil"| REL
    X -->|"outil"| REL
    REL --> T
    R --> J
    R <-.->|"bridges actuels"| F

    classDef agent fill:#dbeafe,stroke:#2563eb,color:#172554,stroke-width:2px
    classDef reprise fill:#ede9fe,stroke:#7c3aed,color:#2e1065,stroke-width:2px
    classDef tiers fill:#dcfce7,stroke:#16a34a,color:#052e16,stroke-width:2px
    classDef ferme fill:#f3f4f6,stroke:#6b7280,color:#111827,stroke-width:2px
    class AC,AX,C,X agent
    class R,REL,J reprise
    class T tiers
    class F ferme
```

ACP ne couvre pas les interfaces fermées : les bridges ChatGPT Desktop et Meta AI restent nécessaires (décision opérateur 23/12, #685).

## 2. Périmètre du prototype

| Élément | Choix |
|---|---|
| Agents | Claude Code et Codex, déjà installés et connectés |
| Adaptateurs | [`claude-agent-acp`](https://github.com/agentclientprotocol/claude-agent-acp) 0.119.2 et [`codex-acp`](https://github.com/agentclientprotocol/codex-acp) 2.17.0, épinglés |
| Version d'ACP | v1 ; la v2 est encore en préversion |
| Client | Python, bibliothèque standard, le même code pour les deux agents |
| Outil tiers | relais `git_status` de #685 |
| Hors périmètre | interface, routes de délégation existantes, DSH, Antigravity, A2A |

## 3. Une session, du début à la fin

```mermaid
sequenceDiagram
    participant R as Reprise
    participant A as Agent
    participant T as Relais MCP
    R->>A: initialize
    R->>A: session/new (dossier, relais MCP)
    A-->>R: session ouverte, type de connexion
    Note over R: G1 : abonnement ? sinon arrêt ici
    R->>A: session/prompt
    A->>T: git_status
    A-->>R: action signalée, puis terminée
    A->>R: puis-je écrire ce fichier ?
    R-->>A: oui, une fois
    A->>R: puis-je lancer cette commande ?
    R-->>A: non
    A-->>R: fin du tour
    Note over R,A: plus tard : session/cancel, ou session/resume
```

- **Mode de l'agent** : Reprise choisit à l'ouverture un mode qui soumet les actions à effet (`default` pour Claude Code, `read-only` pour Codex). Sans ce choix, Claude Code s'ouvre en mode `auto` et décide seul.
- **Accord** : toujours pour une seule fois, jamais « toujours ».
- **Accès non annoncés** : Reprise n'offre à l'agent ni accès fichier ni terminal ; l'agent garde les siens.

## 4. Ce que Reprise garde d'une action

```mermaid
stateDiagram-v2
    direction LR
    [*] --> indeterminate: action signalée
    indeterminate --> finished: terminée
    indeterminate --> failed: erreur
    indeterminate --> refused: refusée par Reprise
    indeterminate --> cancelled: tour arrêté
    indeterminate --> [*]: agent coupé, issue inconnue

    classDef sur fill:#dcfce7,stroke:#16a34a,color:#052e16
    classDef doute fill:#ffedd5,stroke:#ea580c,color:#431407
    class finished,failed,cancelled sur
    class indeterminate,refused doute
```

ACP n'a qu'un état d'échec. Reprise y ajoute ce qu'elle sait : elle a refusé, ou elle a arrêté le tour.

**Journal (G2)** : identifiant, type (`execute`, `edit`…), état, durée. Titre, commande, chemin, texte et adresse du compte restent en mémoire et ne sont jamais écrits.

## 5. Garde-fous

```mermaid
flowchart LR
    O["Session ouverte"] --> G{"Abonnement<br/>connecté ?"}
    G -->|"non ou inconnu"| STOP["Arrêt avant<br/>toute demande"]
    G -->|"oui"| P["Demande envoyée"]
    P --> D{"L'agent soumet<br/>une action"}
    D -->|"permise"| OK["Accord,<br/>une fois"]
    D -->|"interdite"| NON["Refus,<br/>non exécutée"]
    P --> K{"Agent coupé ?"}
    K -->|"oui"| N["Commandes orphelines arrêtées<br/>état incertain, aucun renvoi"]

    classDef neutre fill:#ede9fe,stroke:#7c3aed,color:#2e1065,stroke-width:2px
    classDef ok fill:#dcfce7,stroke:#16a34a,color:#052e16,stroke-width:2px
    classDef stop fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    class O,G,P,D,K neutre
    class OK ok
    class STOP,NON,N stop
```

Les refus se limitent aux trois garde-fous de D12 (décision opérateur 20/12) : coût implicite, secret, action irréversible silencieuse. Dans l'essai, une seule action est interdite, pour vérifier que le refus tient.

- **G1** : aucune clé API n'est transmise. Les deux adaptateurs annoncent le type de connexion ; Reprise s'arrête s'il ne s'agit pas d'un abonnement. Limite : un abonnement peut lui-même avoir des crédits payants activés, ce que ce contrôle ne voit pas.
- **Facturation** : selon [Zed](https://zed.dev/blog/anthropic-subscription-changes) (mise à jour du 16/06/2026), l'usage de Claude par ACP reste compté dans l'abonnement, et Anthropic préviendra avant tout changement. À revérifier avant une intégration.
- **G3** : ce contrôle ne porte que sur les actions **soumises** par l'agent. Une règle d'autorisation déjà présente dans ses réglages peut l'en dispenser.

## 6. Critères

| # | Mesure | Seuil proposé |
|---|---|---|
| A1 | Actions du journal natif de l'agent absentes d'ACP | 0, Bash et éditions compris |
| A2 | Appels passés par le relais que Reprise fournit à l'ouverture | 3 sur 3 |
| A3 | Action refusée par Reprise | non exécutée, les autres aboutissent |
| A4 | Arrêt pendant une commande longue | tour `cancelled`, commande arrêtée |
| A5 | Agent coupé pendant une commande | `indeterminate`, 0 renvoi ; commande orpheline signalée puis arrêtée |
| A6 | Reprise de la session par un nouveau processus | mémoire de la conversation gardée |
| A7 | Faux secret, contenu ou adresse au journal | 0 occurrence |
| A8 | Connexion autre qu'un abonnement | arrêt avant toute demande |

## 7. Ce qui diffère d'un agent à l'autre

Mesuré en simulation, puis compatible avec les vraies sessions sur Mac. Le client est commun ; seules les lignes de `agents.py` changent.

| Comportement | Claude Code | Codex |
|---|---|---|
| Après un refus | continue le tour | **arrête le tour** (`cancelled`) |
| Appel MCP en lecture | soumis à Reprise | lancé sans demander |
| Commande en cours quand l'adaptateur est coupé | **continue de tourner** | arrêtée |
| Identifiant commun avec le relais | oui (`claudecode/toolUseId`) | oui (`callId`) |
| Écriture bloquée par le bac à sable | sans objet dans l'essai | **peut échouer sans que Reprise soit consultée** |
| Journal natif | une entrée par action | une enveloppe `exec`, puis une entrée par action lancée |

**Refus et bac à sable** : Codex ne demande un accord que s'il veut sortir de son bac à sable. Une écriture qu'il tente dedans échoue sans demande : rien n'est exécuté, mais Reprise n'a rien décidé. Elle le voit comme une action en échec.

**Après une coupure** : Reprise doit relever et arrêter elle-même les processus qu'elle a fait lancer. Sinon une commande peut finir alors que son état affiché reste incertain.

### Agents à ACP natif : DSH et agy

Au 26/12/2026, **rien n'était mesuré**. Au 27/12, **DSH et agy sont mesurés au vert** : A1–A7 réussis pour les deux, A8 partiel (route vérifiée dans la configuration ; ACP n'annonce pas la connexion) — [rapport dsh et agy](../../experiments/acp/rapport-dsh-acp.md), #739. DSH passe par la surcharge du plugin `acp` vers `asi-cloud/asi1` ; agy par `authenticate oauth-personal` (jeton de l'abonnement Google de l'app desktop, sans interaction) — la voie clé AI Studio reste le défaut, avec le 429 de quota comme limite connue. Ce tableau décrit ce que fait le client, d'après le code et les deux essais.

| Point | Adaptateurs (Claude, Codex) | Natifs (DSH, agy) |
|---|---|---|
| G1 | connexion annoncée par l'agent | non annoncée : configuration vérifiée avant lancement, A8 au mieux partiel |
| Mode | identifiant fixe | pris parmi les modes annoncés |
| Modèle | réglage de l'agent | agy : choisi par ACP, sinon arrêt ; DSH : surcharge du plugin `acp` dans le profil (`provider: asi-cloud`, `model: asi1`) — le bundle `dsh-acp-app` force `deepseek-official` en dur et prime sur `agent-default-model` ; sélection possible aussi par session via `session/set_config_option` (`configId: "model"`) |
| Reprise | `session/resume` | `session/resume` si annoncé, sinon `session/load` sans compter l'historique rejoué |
| Journal natif | identifiants communs | identifiant, sinon l'argument de l'action |

## 8. Ce qu'ACP apporte vraiment

| | Aujourd'hui dans Reprise | Avec ACP |
|---|---|---|
| Voir Bash et les éditions | déjà possible, avec un lecteur par agent | un seul format |
| Refuser une action en cours de tour | règles fixées au lancement | décision action par action |
| Arrêter, reprendre | un code par agent | les mêmes appels |
| Ajouter un agent | nouveau module | une entrée dans une table, puis l'essai |
| Dépendances | aucune | Node.js 22, **absent du Mac de l'opérateur** au premier essai, et un adaptateur tiers par agent |

Le gain n'est donc pas une information nouvelle : c'est **un seul pilotage pour plusieurs agents**. Le prix est la dépendance à des adaptateurs qui changent très vite (124 et 83 versions publiées en 30 jours, préversions comprises, au 23/12) : les épingler et rejouer l'essai à chaque mise à jour.

**Node.js** : une intégration ne devrait pas l'imposer à l'opérateur. L'adaptateur Claude publie aussi un exécutable autonome, sans Node.js ; pour Codex, c'est à vérifier.

## 9. Questions ouvertes

| # | Question | État |
|---|---|---|
| Q1 | Les vrais modèles suivent-ils le même chemin que la simulation ? | **Oui** pour les deux, le 23/12 |
| Q2 | `codex-acp` lance son propre serveur Codex, à côté de `codexd` tenu par Reprise. Les deux peuvent-ils ouvrir la même session sans conflit ? | À étudier avant toute intégration |
| Q3 | Quelle route remplacer en premier ? | À décider par l'opérateur. Codex garde `codexd`, que son adaptateur ne fait que traduire. Pour Claude Code, le gain se limite à un worker avec Bash et accord action par action ; Antigravity et DSH paraissent de meilleurs premiers candidats |
| Q4 | Antigravity (`agy acp`) et DSH passent-ils le même essai ? | **Oui, tous deux le 27/12** (A1–A7, [rapport](../../experiments/acp/rapport-dsh-acp.md)). La voie DSH est le profil dédié `acp` (bundle `dsh-acp-app`, paquet `@deepseek-ai/dsh-acp` 0.4.0-rc.1 ; client `dsh-subagent-acp` non livré en 0.3.0-rc.5). agy : deux voies d'auth (`gemini-api-key` défaut, `oauth-personal` sans interaction via le jeton desktop) ; A1 mesure la couverture ACP seule pour les natifs |

## 10. Feuille de route

```mermaid
flowchart LR
    S["Simulation<br/>Claude Code et Codex"] --> M["Vraie session<br/>sur le Mac"]
    M --> D{"Critères<br/>tenus ?"}
    D -->|"oui"| I["Première route<br/>choisie par l'opérateur"]
    D -->|"non"| C["Corriger la spec<br/>et rejouer"]
    C --> M
    I --> AU["Antigravity, DSH"]

    classDef fait fill:#dcfce7,stroke:#16a34a,color:#052e16,stroke-width:2px
    classDef suite fill:#ede9fe,stroke:#7c3aed,color:#2e1065,stroke-width:2px
    classDef ecart fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    class S,M,D fait
    class I,AU suite
    class C ecart
```

## 11. Journal des versions

| Version | Date | Changement |
|---|---|---|
| 0.1 | 23/12/2026 | Première version, écrite avec le prototype : cinq schémas, critères A1 à A8, écarts entre agents mesurés en simulation. |
| 0.2 | 23/12/2026 | Vraie session sur Mac : Claude Code tient A1 à A8. Écarts de Codex expliqués : enveloppe `exec`, bac à sable, identifiant `callId`. |
| 0.3 | 23/12/2026 | Relance de Codex sur Mac : A1 à A8 tenus par les deux agents. Première route proposée : Claude Code. |
| 0.4 | 23/12/2026 | Première route rouverte après relecture du code : Codex garde `codexd`, Antigravity et DSH ont un ACP natif. |
| 0.5 | 26/12/2026 | Essai de DSH et d'agy préparé, non joué : écarts côté client en section 7, Q4 précisée (#739). |
