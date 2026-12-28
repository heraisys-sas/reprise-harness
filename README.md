# Reprise & Harness

Reprise est une application macOS de supervision des agents et de continuité des tâches. Elle rassemble des observations locales, des diagnostics après mise à jour, des reprises planifiées et des connecteurs vers plusieurs harness. Chaque action dépend des capacités et des preuves propres à son adaptateur : une configuration ou un accusé de soumission ne prouve ni le chargement du connecteur ni l'achèvement d'un travail.

## Vue d'ensemble

```mermaid
flowchart LR
    Sources["Sessions, journaux et quotas locaux"] --> Observe["Reprise : collecte et analyse"]
    Observe --> UI["Application, CLI et outils MCP"]
    UI --> Humain["Diagnostic et action humaine"]
    UI --> Adapter["Adaptateur disponible et activé"]
    Adapter --> Harness["Codex, Harness ou Claude"]
    Harness --> Receipt["Événement ou résultat vérifiable"]
    Receipt --> Observe
```

Le schéma résume les chemins possibles. La portée de lecture, le contrôle d'action et le niveau de preuve varient selon le harness ; certains parcours restent expérimentaux ou manuels.

## Fonctions et état

| Domaine | Fonction | État et limites |
| --- | --- | --- |
| Supervision locale | Observe des sessions et journaux pris en charge, reconstruit certains travaux interrompus, affiche les diagnostics et la santé après mise à jour. Recherche et cache d'analyse locaux chiffrés ; explications génératives Foundation Models facultatives, avec les règles déterministes comme référence. | La veille signale les actions à examiner ; elle ne pilote pas les interfaces. Le chiffrement ne couvre pas les journaux, instructions de tâches ni bases des applications sources. |
| Reprises et quotas | Planifie des continuations Codex après certains refus de quota, conserve l'événement et contrôle le résultat natif ; propose une reprise CLI Harness explicite avec profil existant. | La reprise automatique sur quota couvre Codex et Antigravity CLI (`agy_continuation.py`, #598) et reste soumise à l'authentification, aux permissions et à la disponibilité du compte. Une fin de tour n'établit pas la réussite métier. Les autres adaptateurs peuvent être en détection seule. |
| Délégation | `reprise_delegate` et les outils associés fournissent des appels et suivis Codex avec reçus durables. Côté Claude, le dispatch natif QTi (socket `quick-entry.sock` tenu par claude-desktopd ; l'injection ReClaude est client relais, #130) transmet un tour et MCP réclame une tâche et rend le résultat. | Le dispatch QTi est fire-and-forget : au plus une admission, jamais la réponse. Pour une tâche MCP, seul `submit_result` accepté établit le retour ; un état incertain ne déclenche pas de renvoi automatique. L'existence d'un connecteur ne prouve ni son chargement dans le client ni un échange réel. |
| Projets, mémoire et checkpoints | Un registre prototype associe des UUID de projets à des workspaces existants. Une API locale expérimentale conserve des faits et des checkpoints chiffrés, explicitement liés au projet et au travail. | L'association de projet n'installe pas de connecteur. Une mémoire commune (`memory.sqlite`) est accessible aux harness par les outils `reprise_memory_*` du pont. L'API des faits chiffrés, distincte, n'est pas exposée comme outil au modèle et ne déclenche pas d'inférence. La lecture mémoire exige le pilote activé et une action explicite avec projet et travail sélectionnés. L'orchestration et la délégation Apple automatiques ne sont pas raccordées. |
| Route `foundation-models/system` | `reprise_delegate` propose un appel local explicite à `/usr/bin/fm`, avec contexte borné et reçu récupérable. | Disponible sur macOS 27+ lorsque le modèle est pris en charge par l'appareil. La présence de l'exécutable ne garantit pas la disponibilité du modèle ni une génération. Cette route n'a ni outils, ni suivi conversationnel, ni repli automatique. |
| Pilotage | Chat de l'app : le modèle Apple local répond d'abord, sinon la question part à ASI1 par DSH ; un menu permet de choisir un autre type de demande. | Une route gratuite ou incluse part sans confirmation ; toute autre demande un accord à chaque envoi. Les conversations sont gardées en clair sur le Mac ([détail](docs/contracts/DELEGATION-CHANNELS.md#chat-pilotage-725)). L'ancienne page « Pilote Apple » est retirée (#520). |
| Intégrations et mises à jour | Les parcours gérés inspectent, planifient, appliquent, vérifient et retirent des composants ; les procédures de build et de mise à jour conservent les états et distinguent les releases. | Vérifier séparément la configuration écrite, le chargement client, la découverte des outils et un échange de bout en bout. La CI produit un artefact de validation ; elle ne publie ni ne déploie l'application. |
| Routage expérimental | Des embeddings Apple locaux classent certaines demandes courtes dans un profil Harness isolé ; un routage optionnel par rôles est également fourni. Ces plugins sont archivés (#326). | Le pilote d'embeddings n'est pas activé dans le profil quotidien. Il estime une catégorie par similarité, pas la difficulté ni la probabilité de succès. La délégation Apple automatique n'est pas branchée. |

### Claude Desktop : admission, dispatch et retour

Ce schéma décrit un chemin supervisé et conditionnel. Le dispatch natif QTi (socket `~/.reprise/run/quick-entry.sock` (#323) tenu par claude-desktopd ; l'injection ReClaude est client relais, #130) transmet le prompt ; son reçu ne contient pas la réponse du modèle. La configuration écrite, le connecteur effectivement chargé, la livraison de la tâche et le résultat sont des preuves distinctes.

```mermaid
flowchart LR
    A["Reprise admet une tâche"] --> B["Dispatch natif QTi (socket claude-desktopd)"]
    B -. "si l'envoi QTi aboutit" .-> C["Prompt soumis au chat web"]
    C -. "si le connecteur est chargé et la tâche reçue" .-> D["Tâche réclamée via MCP"]
    D --> E["Claude exécute le travail"]
    E --> F["submit_result accepté et enregistré"]
    F --> G["Résultat récupérable"]
    B -. "sinon : échec ou état incertain" .-> H["Réconciliation requise"]
```

Le chemin dispatch QTi → MCP ne garantit pas une exécution de bout en bout, et une soumission au chat n'est pas une réponse. Seul `submit_result` accepté et enregistré établit le résultat d'une tâche MCP. Work/Cowork est une capacité distincte, dont le lancement réel reste à démontrer. Les détails des garanties et des états incertains figurent dans le [contrat de persistance des délégations](docs/contracts/DELEGATION-PERSISTENCE.md) et le [connecteur Claude Desktop](docs/integrations/claude/CLAUDE-CONNECTOR.md).

## Continuité de projet : compaction fiable, mémoire longue et passage entre harness

Un agent qui compacte sa session, ou qui la relaie à une nouvelle session, perd aujourd'hui l'essentiel de ce qui guide le travail. Sur 5 sessions DeepSeek Harness réelles (#328, 84 questions de rappel), la compaction native n'en restitue que **37 %** (10 interdits ou décisions de l'opérateur sur 38, 12 % des identifiants intacts).

Reprise y substitue un **checkpoint déterministe** (#335, [contrat](docs/contracts/HANDOFF-CHECKPOINT-CONTRACT.md)) :
- les consignes de l'opérateur, telles qu'écrites ;
- le registre des identifiants : SHAs, `request_key`, issues, chemins, verdicts ;
- les reçus et verdicts de Reprise ;
- un bloc de faits côté assistant, extrait par Apple Foundation Models en local, ou par Private Cloud Compute quand la tâche le justifie.

Rien n'est reformulé par un modèle. Mesure : **98 %** de rappel et 100 % des identifiants, identiques après 3 compactions successives. Avec les faits extraits par Private Cloud Compute, le rappel atteint **100 %**.

Le même checkpoint apporte deux bénéfices au-delà de la fiabilité :
- **Une mémoire de projet longue.** Les checkpoints successifs d'un projet, chaînés et versionnés par Reprise, forment son historique de décisions, sans perte cumulative : un résumé de résumé finit toujours par oublier, un checkpoint fusionné ne perd rien.
- **Un passage d'un harness à l'autre sans perte de précision.** Le format est neutre vis-à-vis du harness. Un travail commencé dans DeepSeek Harness peut se poursuivre dans Codex, Claude Code ou AutoClaw (outil MCP `reprise_handoff_checkpoint`), avec les mêmes consignes, les mêmes identifiants et le même historique. Le choix du harness devient une question de coût, de quota ou de compétence, plus de mémoire.

**État au 13/12/2026**
- Livré :
  - la bibliothèque du checkpoint et son format v2 (lots 1 et 1b) ;
  - l'outil MCP `reprise_handoff_checkpoint`, avec les lecteurs DSH et Antigravity (lot 2) ;
  - le pseudo-modèle `reprise-checkpoint`, qui remplace le résumeur de DSH sans plugin (lot 3) ; Reprise le lance et le surveille, et il sert dès que le profil DSH le désigne comme résumeur ([guide](docs/integrations/harness/REPRISE-CHECKPOINT-COMPACTION.md)) ;
  - les faits côté assistant (lot 4) et le classement local des tours (#385).
  - le pré-filtre, le repli déterministe et le budget adaptatif (#405–#407, #452), activés le 13/12 ; le profil DSH de référence désigne `reprise-checkpoint` comme résumeur d'asi1.
- À venir :
  - les lecteurs de Codex, Claude Code et AutoClaw (lot 5) ;
  - le registre de projet (lot 6) ;
  - le banc comparatif sur la réussite des tâches (#352), dont le protocole n'est pas encore gelé.

Le détail de ce qui tourne réellement est dans la section « État du code » du [contrat](docs/contracts/HANDOFF-CHECKPOINT-CONTRACT.md).

## Construire et lancer

Sur macOS 26+ ARM64 avec Xcode complet (SDK macOS 27) et Python de build ([prérequis complets](docs/runbooks/PREREQUISITES.md)), construire puis lancer le bundle autonome avec une archive Python épinglée :

```sh
python3 reprise/release_build.py build --runtime-archive /chemin/archive-python-epinglee.tar.gz
sh reprise/relaunch
```

La compilation ne lance pas l'application. `relaunch` vérifie le build avant ouverture. Pour la chaîne de développement, voir `native-install` dans la [documentation de build et CI](docs/runbooks/BUILD-AND-CI.md). Pour installer, migrer ou diagnostiquer Reprise, commencer par [MAINTENANCE.md](MAINTENANCE.md) et le [contrat d'installation](docs/contracts/INSTALLATION-CONTRACT.md).

Lancer la suite Python avec :

```sh
python3 -m unittest discover -s reprise/tests -q
```

## Dépôt

| Chemin | Rôle |
| --- | --- |
| [`reprise/`](reprise/README.md) | Application SwiftUI/AppKit, helpers Python, supervision, planification, recherche, connecteurs et intégrations gérées. |
| [`docs/`](docs/README.md) | Documentation durable : contrats, décisions, conception, intégrations par canal, runbooks, specs, gabarits. |
| [`deploy/`](deploy/README.md) | Installation/vérification locale, playbooks/rôles Ansible et images de conteneurs isolées (`dsh-vm`, `worker-tests`). |
| [`harness/`](harness/README.md) | Configuration et compétences de référence pour DeepSeek Harness ; les modèles déclarés ne garantissent ni disponibilité ni authentification. |
| [`archive/routing-plugins/`](archive/routing-plugins/README.md) | Plugins DSH de routage (embeddings Apple, rôles planner/executor), archivés : inutilisés par les profils, réinstallables. |
| [`tools/`](tools/README.md) | Outils de vérification, d'analyse locale et pilotes d'évaluation. |
| [`experiments/`](experiments/README.md) | Spikes et bancs reproductibles (moteur de règles, compaction, pré-filtre) avec leurs rapports ; ce qui en a été retenu vit dans `reprise/` et `docs/contracts/`. |
| [`archive/`](archive/README.md) | Composants retirés conservés pour référence (y compris les documents de travail en attente de transfert vers leurs issues). |
| `.github/workflows/` | Workflows GitHub Actions : `reprise.yml` (`linux-tests`), `docs.yml` (`docs-check`, provenance + liens sous `docs/`), `ansible-deploy.yml` (vérifications Ansible). |

L'historique des versions est consolidé dans le [CHANGELOG](CHANGELOG.md) ; les documents datés de session ne vivent pas dans l'arbre.

## Documentation pratique

- [Architecture cible de supervision multi-harness](docs/contracts/HARNESS-SUPERVISION-ARCHITECTURE.md) — contrat de conception, avec matrice des capacités par adaptateur et réserves de conception consolidées ; ce n'est pas une annonce d'implémentation complète.
- [Quotas et fraîcheur des observations](docs/contracts/QUOTA-KNOWLEDGE.md) — distingue quota observé, disponibilité actuelle et résultat d'une reprise.
- [Route opérateur DSH → Reprise → Codex](docs/integrations/harness/DSH-REPRISE-CODEX-ROUTE.md) — distingue le MCP Reprise du fournisseur Codex direct de DSH, avec étapes, permissions et preuves ; [intégration Codex](docs/integrations/codex/CODEX-INTEGRATION.md) (historique/variantes) et [intégration Harness](docs/integrations/harness/HARNESS-INTEGRATION.md).
- [Checkpoint de compaction et de passage](docs/contracts/HANDOFF-CHECKPOINT-CONTRACT.md) et [compaction DSH par `reprise-checkpoint`](docs/integrations/harness/REPRISE-CHECKPOINT-COMPACTION.md) — garanties, limites et état réel du code ; les mesures d'origine sont dans [`experiments/`](experiments/README.md).
- [Registre de projets](docs/contracts/PROJECT-REGISTRY-CONTRACT.md) et [mémoire/checkpoints](docs/contracts/ORCHESTRATOR-MEMORY-CONTRACT.md) — prototypes et frontières d'accès.
- [Pilote Apple](docs/integrations/apple/APPLE-PILOT-SERVICE.md) et [route Apple Intelligence](docs/integrations/apple/APPLE-INTELLIGENCE-INTEGRATION.md) — deux fonctions expérimentales distinctes ; le premier n'a plus de page dans l'app (#520).
- [Premier déploiement](docs/runbooks/FIRST-DEPLOYMENT.md) — installation de Reprise puis de chaque harness dans les deux sens, avec `reprise setup check` (lecture seule).
- [Prérequis](docs/runbooks/PREREQUISITES.md) — à installer avant, avec ou après Reprise : obligatoires, recommandés et facultatifs (Apple Intelligence, `container`, GitHub, harness), avec vérification et comportement si absent.
- [Planificateur](docs/runbooks/SCHEDULER-SERVICE.md) et [mise à jour gérée](docs/runbooks/MANAGED-UPDATE.md).

## Configuration, confidentialité et contribution

Les règles de placement et d'hygiène de l'arbre sont dans [USAGE.md](USAGE.md). Les fichiers de configuration sont des modèles sans identifiants. Vérifier les profils, permissions et capacités réellement disponibles avant activation ; aucun coût ou quota fournisseur n'est garanti. Reprise chiffre l'index de recherche et le cache d'analyse, pas les sources locales qui les alimentent ni les conversations du Pilotage (fichier lisible par votre seul compte). Les conversations, bases, clés du Trousseau, captures et binaires locaux sont exclus du dépôt.

Contribuer sur `dev`, puis intégrer via la MR `dev` → `main`. Ne pas committer directement sur `main`.
