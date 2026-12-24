# Spécification — Ce qui reste d'un agent sur le Mac

> **Version** : 0.2 (brouillon, 24/12/2026).
> **Statut** : à valider, relu par DSH et ChatGPT. Rien n'est codé ; le code attend l'accord de l'opérateur.
> **Origine** : idée d'« état système » issue d'un échange de l'opérateur avec MetaAI (24/12). [Texte d'origine archivé](../../archive/os-state-metaai-20261224/README.md), non normatif.
> **Suivi** : #711.

Sauf mention contraire, les choix ci-dessous sont des choix d'agent, à valider.

**Couleurs des schémas** : vert = déjà en place, orange = à ajouter, violet = décision, gris = plus tard.

## 1. En bref

**L'idée d'origine.** Pendant qu'un agent travaille, décrire ce que ses processus font sur le Mac : programmes lancés, zones de fichiers touchées, réseau, réglages système. Seulement des catégories et des ordres de grandeur, sans chemin, commande ni adresse. Un prédicteur s'en servirait pour repérer un comportement inattendu.

**Position.** Ni extension complète, ni projet à part :
- l'état système complet est **mis de côté**, avec des [conditions de retour](#5-ce-qui-ferait-revenir-le-reste) ;
- on en garde une question utile et vérifiable : **un agent laisse-t-il des processus derrière lui ?**

**Première étape proposée** : une mesure. Après un tour, Reprise compte ce qui tourne encore et avertit. Il ne tue rien de plus qu'aujourd'hui.

## 2. Le trou constaté

Chaque agent lancé par Reprise reçoit son propre groupe de processus. En fin de tour, Reprise tue ce groupe. Mais un programme peut ouvrir sa propre session : il quitte alors le groupe et échappe à l'arrêt.

```mermaid
flowchart LR
    R["Reprise"] -->|"lance"| A["Agent"]
    A --> B["Enfant ordinaire<br/>même groupe"]
    A --> C["Enfant détaché<br/>sa propre session"]
    K["Fin du tour :<br/>le groupe est tué"] -->|"arrêté"| B
    K -.->|"non atteint"| C
    C --> M["Mesure proposée :<br/>compté et signalé"]

    classDef ok fill:#dcfce7,stroke:#16a34a,color:#052e16,stroke-width:2px
    classDef ajout fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    classDef tard fill:#f3f4f6,stroke:#6b7280,color:#111827,stroke-width:2px
    class R,A,B,K ok
    class M ajout
    class C tard
```

| Essai du 24/12, avec un faux agent | `dsh_expert.run` | `claude_worker.stream` |
|---|---|---|
| Enfant ordinaire | Arrêté | Arrêté |
| Enfant détaché | **Survit** | **Survit** |

Les commentaires de ces deux fonctions affirment qu'aucun descendant ne survit au tour : c'est inexact.

**Ce qui n'est pas prouvé** : qu'un vrai agent le fasse. L'essai montre que c'est possible, pas que c'est fréquent. D'où une mesure avant toute correction.

## 3. La mesure

```mermaid
sequenceDiagram
    participant R as Reprise
    participant A as Agent et ses enfants
    participant V as Reçu
    R->>A: Lance le tour
    loop Toutes les 2 secondes
        R->>A: Relève les descendants
    end
    A-->>R: Fin du tour
    R->>A: Tue le groupe, comme aujourd'hui
    Note over R: Une seconde plus tard
    R->>A: Qui est encore là ?
    R->>V: Nombre de restants, ou « inconnu »
```

- **Relevé** : numéro de processus, parent et heure de démarrage, par `ps`, sans droit particulier. Ni commande, ni environnement, ni dossier : l'environnement contient des clés (G2, décision opérateur 20/12).
- **Attribution** : un descendant est un processus vu au moins une fois, pendant le tour, sous l'agent ou sous un de ses descendants. Il le reste si son parent disparaît ensuite.
- **Identité** : un restant est reconnu par son numéro **et** son heure de démarrage, car macOS réutilise les numéros.
- **Comptage** : une seconde après l'arrêt du groupe, pour ne pas compter un programme en train de mourir.
- **Résultat** : un seul nombre dans le reçu, `processes_left`. `null` veut dire « non mesuré », et non zéro. Le journal local note aussi le numéro et l'heure de démarrage de chaque restant, pour que l'opérateur puisse l'identifier tant qu'il tourne.
- **Avertissement** si le nombre dépasse zéro. Un serveur de développement laissé ouvert peut être voulu : la mesure ne tue donc rien.
- **Sans effet sur le tour** : si un relevé échoue ou est illisible, le tour continue et le résultat vaut `null`.

**Où** : DSH et le worker Claude Code, les deux chemins essayés. Les autres agents en ligne de commande suivront si la mesure sert. Les apps de bureau et le serveur partagé de Codex en sont exclus : leurs processus servent plusieurs tâches, et rien ne dit laquelle a lancé quoi.

**Limites**
- Un parent qui lance un enfant détaché et disparaît entre deux relevés n'est pas vu. Le nombre est donc un **minimum**, et zéro n'est pas une garantie.
- Un agent exécuté en micro-VM (#313) n'est pas concerné : ses processus Linux ne sont pas visibles depuis le Mac.

### Critères

| # | Critère |
|---|---|
| T1 | Enfant ordinaire : 0. Enfant détaché : 1, même si son parent meurt après un relevé |
| T2 | Un numéro réutilisé par un autre programme n'est pas compté |
| T3 | `ps` en échec ou sortie illisible : `null`, et le tour rend la même réponse |
| T4 | Aucune commande, aucun chemin et aucune variable d'environnement dans le reçu ou les journaux |
| T5 | Le processus restant est toujours vivant après la mesure |

### Arrêt ou suite

```mermaid
flowchart TB
    E["50 tours mesurés"] --> Q{"Des processus<br/>restent ?"}
    Q -->|"non"| S["Retirer la mesure<br/>et fermer l'issue"]
    Q -->|"oui, voulus"| G["Garder<br/>l'avertissement"]
    Q -->|"oui, oubliés"| C["Proposer un correctif<br/>dans la route concernée"]

    classDef ajout fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    classDef choix fill:#ede9fe,stroke:#7c3aed,color:#2e1065,stroke-width:2px
    classDef tard fill:#f3f4f6,stroke:#6b7280,color:#111827,stroke-width:2px
    class E ajout
    class Q choix
    class S,G,C tard
```

Cinquante est un ordre de grandeur : sans aucun cas en 50 tours, le vrai taux est probablement sous 6 %, si ces tours ressemblent aux suivants.

Les deux commentaires inexacts se corrigent dans tous les cas.

## 4. Pourquoi pas l'état système complet

| Raison | Détail |
|---|---|
| **Il nourrit un prédicteur en pause** | Il ajoute 79 champs à un état déjà réduit de 30 à 8, alors que les échecs manquent pour apprendre ([spec](OPENTELEMETRY.md), #700). Il ramène aussi la surprise à poids fixes, écartée |
| **Le capteur n'est pas fait pour une app** | Le manuel d'`eslogger` dit qu'il n'est pas une API, n'est pas destiné aux applications et peut changer sans préavis. Un client natif demande une [autorisation d'Apple](https://developer.apple.com/documentation/bundleresources/entitlements/com.apple.developer.endpoint-security.client), et la signature de Reprise (D4) reste à faire |
| **Il demande beaucoup de droits** | Un programme `root` avec accès complet au disque. `eslogger` choisit des types d'événements, pas des processus : ce programme verrait l'activité de tout le Mac avant de trier. Un service `root` s'accorde mal avec « Reprise père de ses services » (décision opérateur 16/12, #564) |
| **L'attribution est partielle** | Elle vaut pour les agents que Reprise lance, pas pour les apps de bureau |
| **Mieux vaut empêcher que constater** | La micro-VM (#313) peut bloquer l'accès aux clés et au réseau, là où ce capteur le signalerait après coup |

**Ce que l'idée a de bon**, et que la mesure reprend : aucune donnée de contenu, « inconnu » distinct de zéro, pas d'empreinte de chemin (elle se devine par dictionnaire), et un capteur en panne qui ne bloque pas la tâche.

Le paquet d'origine a aussi des [défauts à corriger](../../archive/os-state-metaai-20261224/README.md#défauts-relevés) si l'idée revient.

## 5. Ce qui ferait revenir le reste

| Partie | Condition de retour |
|---|---|
| Programmes lancés, processeur, blocage | Un incident réel que les journaux des agents n'expliquent pas |
| Fichiers, réglages système, persistance | D4 terminé, autorisation d'Apple obtenue, et un besoin que la micro-VM ne couvre pas |
| Réseau | Un agent hors micro-VM dont les connexions posent question |
| Prédiction et score | Prédicteur sorti de pause selon les règles de #700 |

## 6. Relectures

DSH conclut « faire la mesure », ChatGPT « réduire », c'est-à-dire faire la mesure légère sans rien lui ajouter : pas de désaccord de fond.

| Remarque | Source | Décision |
|---|---|---|
| Un programme tué peut rester listé un instant | DSH | **Retenue par prudence** : comptage une seconde après. Non reproduit en 30 essais, mais ne coûte presque rien |
| Sans numéro de processus, un restant ne peut pas être identifié | DSH | **Retenue** : dans le journal local seulement |
| La règle d'attribution n'est pas écrite | DSH, ChatGPT | **Retenue** |
| Un relevé partiel ne vaut pas zéro | ChatGPT | **Retenue** |
| 6 % suppose des tours comparables | ChatGPT | **Retenue** |
| Déplacer les défauts du paquet dans l'archive | DSH | **Retenue** |
| Comparer à un inventaire initial des processus | ChatGPT | **Écartée** : un programme déjà lancé ne peut pas devenir l'enfant de l'agent |
| Dater les démarrages plus finement que la seconde | ChatGPT | **Écartée** : il faudrait que le même numéro resserve dans la même seconde |
| Signaler les programmes apparus et disparus entre deux relevés | ChatGPT | **Écartée** : disparus, ils ne sont pas des restes |
| Retirer T3, qui répète la règle | DSH | **Écartée** : c'est son test |

## Journal des versions

| Version | Date | Changement |
|---|---|---|
| 0.1 | 24/12/2026 | Idée d'origine confrontée au code, réduite à une mesure |
| 0.2 | 24/12/2026 | Relectures de DSH et de ChatGPT : attribution, délai avant comptage et identification précisés ; défauts du paquet déplacés dans l'archive |
