# Spec : interface Projets de Reprise — phases, cycle, personas, kanban et Pilotage

> **Statut (14/12/2026)** : la conception décrite ici est RÉALISÉE — implémentée via #425 (personas, gabarits, affectations), #437 (caractéristiques par persona), #426/#439/#445 (kanban), #440 (SwiftUI Hypervision/Routage/Pilotage), #443 (carte Pilotage L6), #490 (Pilotage en chat). Document conservé comme référence des décisions opérateur Q1–Q9 (11/12).

Statut : **v1, en revue opérateur** (phase 1 du développement guidé par la spec). Issue : #411. Baseline : `dev@50b7714`.
Maquette : [`docs/design/projects-ui-mockup.html`](../design/projects-ui-mockup.html), fichier autonome avec données fictives.
Remplace comme cible les maquettes `docs/design/roles-mockup.html` (#307) et `workspaces/autoclaw/prototypes/reprise-v2.html` (#118). Ces fichiers ne sont pas supprimés par ce lot.

## 1. Objectif
L'opérateur pilote, **projet par projet**, qui fait quoi et à quel moment. Deux sortes de projets sont concernées :
- le projet d'auto-amélioration `reprise-harness` ;
- les projets réels traités via Reprise, par exemple `heraisys-sas/remediation-cognitive`.

Pour cela, il dispose de gabarits réutilisables (phases de vie, étapes de cycle, personas), d'un kanban des issues et d'une carte Pilotage qui aiguille les demandes. Les réglages globaux du Mac (services, quotas, backends, intégrations) restent à part.

### Récits utilisateur
- **R1.** Dans la liste des projets, je vois pour chacun la phase de vie courante, son orchestrateur, la file d'issues par étape et les avertissements ouverts.
- **R2.** Pour un projet, je choisis un gabarit de phases et un gabarit de cycle, puis je les modifie : j'ajoute, retire, renomme ou réordonne des phases et des étapes.
- **R3.** Pour chaque phase, je désigne un **orchestrateur** (un persona) et j'affecte un persona à chaque étape du cycle.
- **R4.** Dans le catalogue, je crée et modifie des **personas** (harness, modèle préféré, spécialité, consignes, chaîne de routes) que j'utilise ensuite dans tous mes projets.
- **R5.** Toute modification devient une **proposition** : avant/après, avertissements, sha256 du contenu. Je la confirme, puis elle est appliquée et vérifiée par relecture. **Rien ne bloque l'application.**
- **R6.** Dans le **kanban** du projet, les colonnes sont les étapes et un filtre choisit la phase. Je déplace une carte à la souris ou au clavier, ce qui crée une proposition de changement de label.
- **R7.** Dans la carte **Pilotage**, je formule une demande. Les règles puis le modèle proposent un itinéraire (phase, étape, persona, route). Je clarifie dans le chat, je confirme une fois, et la demande part.

## 2. Décisions de l'opérateur
| # | Décision | Source |
|---|---|---|
| Q1 | Deux niveaux : **phases de vie** du projet (gabarit de projet, un orchestrateur par phase) et **étapes du cycle** de chaque livrable (gabarit de cycle). | (décision opérateur 10/12, #411 [Q1](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7602694739)) |
| Q2 | Le rôle est tenu par un **persona** : harness + modèle préféré + spécialité + consignes + chaîne de routes de secours. Les droits restent ceux du rôle (#307). | (décision opérateur 10/12, #411 [Q2](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7602759871)) |
| Q3 | **Aucun blocage** : en configuration, les incohérences sont des avertissements tracés. À l'exécution, la séparation auteur ≠ vérificateur ≠ intégrateur devient elle aussi un avertissement tracé. Restent inchangés : garde de périmètre E6, `main` réservée à l'opérateur, consentement nommé pour une route payante, aucun repli silencieux, go de fusion lié au SHA vérifié. | (décision opérateur 10/12, #411 [Q3](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7602851689)) |
| Q4 | La carte **Pilotage** combine aiguillage et chat : règles (`request_rules.py`), puis proposition du modèle, itinéraire, confirmation unique, envoi via `reprise_delegate`. Le backend réel est affiché à chaque réponse ; le statut « non qualifié » reste affiché tant que le banc #150/#381 n'a pas atteint son seuil. Le routage autonome est hors périmètre. | (décision opérateur 10/12, #411 [Q4](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7602921622)) |
| Q5 | Kanban par labels `etape:<id>` (colonnes) et `phase:<id>` (filtre). Un déplacement crée une proposition, appliquée via `reprise_gh` (#270, audité). Les écarts avec les signaux observés sont des avertissements. | (décision opérateur 10/12, #411 [Q5](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7603014508)) |
| Q6 | **Documentaliste et étude d'opportunité sont des personas, pas des étapes.** L'étude d'opportunité est fusionnée dans « Veille », la documentation dans « Traçabilité ». Le cycle reste proche de WORKFLOW-REPRISE. Cette correction remplace l'option C retenue d'abord. | (décision opérateur 10/12, #411 [Q6 corrigée](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7603392301)) |
| Q7 | **Affectations par phase avec héritage** : le projet porte un tableau étape → persona par défaut ; chaque phase en hérite et ne surcharge que ce qui change. L'interface affiche « hérité du projet » ou « surcharge de la phase ». | (décision opérateur 11/12, #411 [Q7](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7615994978)) |
| Q8 | Le catalogue **Modèles** (personas, gabarits de phases, gabarits de cycle) est une section transversale de la barre latérale, distincte des réglages du Mac et des projets. Motif : les caractéristiques des modèles récupérées par `external_rankings.py` alimentent le routage automatique et se lisent au niveau du persona. | (décision opérateur 11/12, #411 [Q8](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7616101968)) |
| Q9 | **Gabarits déclaratifs en v1** : étapes et personas affichés, étape suivante proposée par le Pilotage, chaque envoi confirmé ; aucun enchaînement automatique. La boucle O2 de #268 lira le même format plus tard. | (décision opérateur 11/12, #411 [Q9](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7616281827)) |
| R1 | La section et la carte d'aiguillage et de chat s'appellent **Pilotage** (« Pilote Apple » désigne seulement la page existante). | (décision opérateur 11/12, #411 [remarque](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7618162239)) |
| R2 | Les questions déléguées (`reprise_delegate`, carte Pilotage) sont limitées à **24 000 caractères** au lieu de 12 000. C'est une hypothèse de travail : la tenue de chaque transport reste à confirmer en conditions réelles. | (décision opérateur 11/12, #411 [remarque](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7618229798)) |

## 3. Modèle de données (vue conceptuelle)
```
Persona          { id, nom, harness, modèle préféré, spécialité, consignes, routes[ (harness, modèle) ... ] }
Rôle (#307)      { id, opérations gh, périmètre d'écriture, actions locales }   // inchangé
GabaritCycle     { id, étapes[ { id, nom, rôle requis } ] }
GabaritProjet    { id, phases[ { id, nom } ] }
Projet           { id (registre), dépôt, gabaritProjet, gabaritCycle (copiés puis modifiables),
                   phase courante,
                   affectations: { phase -> { orchestrateur: Persona, étapes: { étape -> Persona } } },
                   version de table, sha256 }
Avertissement    { code, portée (projet/phase/étape/issue), message, inclus dans le sha256 consenti }
```
- Les **droits viennent du rôle requis par l'étape**, pas du persona. Un persona qui tient Exécution et Revue cumule Worker et Relecteur, ce qui produit l'avertissement `sod_auteur_relecteur` (Q3). (choix d'agent, à valider)
- **Affectations par phase avec héritage** : la phase hérite des affectations du projet et peut en surcharger certaines (par exemple, un autre orchestrateur en Stabilisation). (décision opérateur 11/12, #411 [Q7](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7615994978))
- **Caractéristiques et routage automatique au niveau du persona** : le catalogue affiche, pour chaque route de la chaîne d'un persona, les métriques de `route_metrics()` avec leur origine et le drapeau `conflict` ; un persona peut porter une classe de tâche (`rapide`, `exigeant`, `interactif`) passée à `route_choice()`, qui choisit seulement parmi les routes admissibles : jamais une route payée à l'usage, les routes gratuites ou incluses dans un abonnement restant éligibles (décision opérateur D02, #310). Une métrique absente s'affiche « non mesuré », jamais estimée. (choix d'agent, à valider) (#411 [Q8](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7616101968))
- **Gabarits déclaratifs en v1** : une checklist d'étapes et de personas, sans exécution automatique ; la boucle O2 de #268 viendra après et lira le même format. (décision opérateur 11/12, #411 [Q9](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7616281827))
- **Stockage** : données privées de Reprise, à côté du registre de projets (`project_registry.py`). L'écriture passe par les API du module, jamais par SQLite directement. Les gabarits par défaut sont livrés comme données versionnées. (choix d'agent, à valider)

## 4. Gabarits « Logiciel » par défaut (choix d'agent, à valider)
- **Phases de vie** : Cadrage → Prototype → MVP → Stabilisation → Maintenance.
- **Étapes du cycle** :

| Étape | Rôle requis (#307) | Persona par défaut | Correspondance WORKFLOW-REPRISE / #268 |
|---|---|---|---|
| Veille et opportunité | Chercheur | Chercheur (étude d'opportunité) ou Documentaliste | #268 R8 E1 « sondage docs & open source » ; rôle Chercheur #307 : s'inspirer / intégrer / améliorer |
| Cartographie de l'existant | Chercheur | ASI1-cartographe | E2 « preuve citée » |
| Spécification et contrats | Architecte | Claude-architecte | E4 « contrat » |
| Planification | Orchestrateur | orchestrateur de la phase | E3 « routage + planification » |
| Exécution | Worker | Meta AI-mass-code, Codex-impl | E5 |
| Vérification | Déterministe | runner `reprise_verify` | E6 |
| Revue | Relecteur | ChatGPT-relecteur | E6b |
| Intégration | Orchestrateur, Intégrateur | orchestrateur de la phase | E7 |
| Traçabilité et documentation | Architecte (périmètre docs) | Documentaliste | E8, rédacteur #153 |

## 5. Structure de l'interface
```
Hypervision des harness : Vue d'ensemble · Sessions · Arrêts (quota, saturation) · Analyse des logs
                           · Quotas · Activité des pairs · Santé
Routage des requêtes     : Aiguillage et chat (Pilotage, entrée globale) · Personas · Backends et routes
Pilotage des projets     : liste → fiche projet
  et des dépôts             ├─ Phases et rôles   frise des phases (phase courante, orchestrateur)
                            │                     + tableau étape → persona pour la phase choisie
                            ├─ Kanban            colonnes = étapes, filtre = phase
                            ├─ Pilotage          aiguillage + chat, projet fixé par la fiche
                            ├─ CI                tests du projet via reprise_verify (MCP)
                            └─ Résumé            dépôt, diagnostic #57
                          · Gabarits de phases · Gabarits de cycle
Reprise                  : Intégrations · Services                       (réglages de ce Mac)
```
- Les trois sections principales résument les fonctions de Reprise : hypervision des harness (le rôle d'origine est la détection des arrêts pour quota épuisé ou saturation du serveur d'inférence), routage des requêtes, pilotage des projets et des dépôts. Le catalogue de Q8 se répartit en conséquence : les personas vont au routage, les gabarits au pilotage. (décision opérateur 11/12, #411 [nav](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7618489410))

Le contrat #118 s'applique : État → 1 à 3 actions → « Avancé ▸ ». Les preuves sont affichées en badges, et « non vérifié » remplace tout faux vert.

## 6. Comportements
### 6.1 Propositions et avertissements (Q3)
- Toute modification de gabarit, d'affectation, de persona ou de label kanban produit une proposition : avant/après, liste d'avertissements, sha256 du contenu **avertissements compris**.
- « Confirmer et appliquer » est **toujours disponible**. La confirmation reprend les avertissements, et le journal garde la proposition, son sha256 et ses avertissements. (décision opérateur 10/12, #411 [Q3](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7602851689))
- Avertissements v1 :
  - `sod_auteur_relecteur`, `sod_auteur_verificateur`, `sod_auteur_integrateur` ;
  - `route_non_prouvee` (aucune route admissible dans la chaîne d'un persona) ;
  - `phase_sans_orchestrateur` ;
  - `etape_sans_persona` ;
  - `label_signaux_divergents` (kanban).
- Il n'y a **pas** de contrainte « un orchestrateur au plus » : il y en a un par phase (Q1).

### 6.2 Kanban (Q5)
- Labels `etape:<id>` et `phase:<id>` : au plus un de chaque par issue ; couleur et description sur le modèle d'`agent:*`. Ils ne sont **pas créés par ce lot**.
- Les cartes affichent : numéro, titre, `agent:*`, `work:*` et les badges de signaux (branche liée, `agent-claim`, PR, CI, fusion dans `dev`).
- Signaux qui contredisent le label (par exemple une PR ouverte alors que le label dit `etape:spec`) : avertissement sur la carte, sans déplacement automatique.
- Déplacement : glisser-déposer **ou** menu « Déplacer vers… » au clavier. Dans les deux cas, cela crée une proposition, appliquée par `reprise_gh` avec audit.

### 6.3 Pilotage (Q4)
> Conception du 11/12. Le chat livré fonctionne autrement (#725) : voir [Chat Pilotage](../contracts/DELEGATION-CHANNELS.md#chat-pilotage-725).

1. Demande, saisie au clavier ou dictée (panneau « Parler à Reprise », #314).
2. **Règles** `request_rules.py` : opérateur, refus ou aucune règle. **Modèle** : rôle proposé. Accord ou désaccord affiché, sans pourcentage (#314 D3).
3. **Itinéraire proposé** : phase, étape, persona, route. Les alternatives et la possibilité de forcer une route viennent de l'écran O3 de #268.
4. Clarifications dans le même fil.
5. **Confirmation unique**, puis envoi via `reprise_delegate`. Le reçu est affiché.
- Chaque réponse indique le backend qui a réellement répondu : AFM sur l'appareil, puis PCC (`fm serve`, #600), puis un modèle compatible FM lu dans `reprise_backends`. Un backend indisponible renvoie un refus nommé, sans bascule.
- Un badge « non qualifié » (`production_qualified = false`) reste affiché jusqu'au seuil du banc #150/#381.
- La portée (projet, travail, checkpoint) est choisie par l'hôte, jamais par le modèle (APPLE-PILOT-CONTRACT ; décision opérateur 10/12, #411 [Q4](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7602921622))

## 7. Correspondance avec l'existant
> État au 11/12, avant réalisation ; pour l'état actuel, voir le statut en tête et [ARCHITECTURE](../contracts/ARCHITECTURE.md).

| Élément | Module ou source | État |
|---|---|---|
| Liste des projets | `project_registry.py` | partiel : pas de réassociation |
| Gabarits, personas, affectations | — | non implémenté |
| Droits par rôle, génération des politiques | #307 | non implémenté |
| Caractéristiques des modèles (prix/Mtok, latence, TTFT, quality_index) et choix automatique entre routes admissibles | `external_rankings.py` (`route_metrics`, `route_choice(task_class)`), `openrouter_adapter.py` (#310, #300) | présent ; priorité au journal local et routage thématique non implémentés |
| Chaînes de routes, admissibilité | `backend_registry.py`, `expert_router.py`, `routing_events.py`, `route_confidence.py` | présent, sans édition UI |
| Kanban | labels `agent:*`/`work:*`, `gh issue develop`, `reprise_gh` (#270) | lecture possible ; labels `etape:*`/`phase:*` absents |
| Règles d'aiguillage | `request_rules.py` (v1) | présent |
| Proposition de rôle par le modèle | `RequestStructurer.swift` (FoundationModels, dans l'app) | présent dans « Parler à Reprise » |
| Itinéraire et confirmation unique | #268 O3 | non livré |
| Envoi | `reprise_delegate` | présent |
| Conversation et checkpoint | `apple_pilot.py`, `apple_pilot_service.py`, `ApplePilotView.swift` | présent, page masquée par défaut (#336) |
| Backend PCC | `fm_serve.py` (#600) | sonde seulement |
| Banc de qualification | `tools/eval/apple/*` (#150, #381) | AFM 0/8 (v2) ; autres routes non mesurées |

## 8. Commandes
- Tests : `python3 -m unittest discover -s reprise/tests -q`, puis `python3 -m unittest discover -s tools/tests -q` (ou `python3 reprise/ci_test.py --parallel 8 --reuse-log`).
- Provenance : `reprise/reprise doc-provenance --path docs/specs/REPRISE-PROJECTS-UI.md`.
- Swift (lots ultérieurs) : `swiftc -parse` sur les fichiers modifiés ; build selon `docs/runbooks/BUILD-AND-CI.md`.
- Maquette : ouvrir le fichier HTML dans un navigateur. Les états de démonstration s'activent par `?demo=…` (liste en tête du fichier).

## 9. Lots prévus (à détailler en phase 2, issues filles de #411)
1. Maquette validée par l'opérateur, puis revue UI déléguée (Fable via `reprise_delegate`) et revue indépendante (ChatGPT).
2. Amendements de contrats, chacun avec sa décision pour source :
   - `HARNESS-ROLES-CONTRACT.md` : affectation via persona (Q2), un orchestrateur par phase (Q1) ;
   - `docs/specs/WORKFLOW-REPRISE.md` E6/E7 et les valeurs par défaut de #307 : séparation des tâches en avertissement (Q3).
3. Modèle de données et API (gabarits, personas, affectations, propositions et sha256), en Python, avec tests.
4. Kanban en lecture seule, puis labels `etape:*`/`phase:*` et déplacement via `reprise_gh`.
5. Portage SwiftUI : barre latérale, fiche projet, catalogue Modèles.
6. Pilotage : branchement de l'aiguillage existant et de l'écran Itinéraire O3 sur `reprise_delegate`.

## 10. Stratégie de test
- **Données** : tests unitaires des invariants (sha256 stable avertissements compris, héritage phase → projet, droits dérivés de l'étape, calcul des avertissements) dans `reprise/tests/`.
- **Kanban** : faux `reprise_gh` ; vérifier que chaque déplacement produit exactement une écriture auditée après confirmation.
- **Pilotage** : faux backend ; le backend affiché est bien celui qui a répondu ; un refus nommé ne déclenche aucune autre tentative.
- **Interface** : `swiftc -parse`, navigation au clavier (onglets, menu « Déplacer vers… »), VoiceOver sur les éléments clés.

## 11. Limites
- **Toujours** (choix d'agent, à valider) :
  - proposition → confirmation → application → relecture ;
  - provenance et fraîcheur affichées ;
  - avertissements tracés dans le sha256 consenti.
- **Demander d'abord** :
  - toute modification de contrat ;
  - création de labels sur GitHub ;
  - raccordement d'un nouveau backend au Pilotage ;
  - routage autonome.
- **Jamais** (AGENTS.md, règles d'or 1, 3 et 5 ; décision opérateur 10/12, #411 [Q3](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7602851689)) :
  - écriture directe dans SQLite ;
  - modification de `main` ;
  - repli de backend implicite ;
  - identifiant de modèle inventé ;
  - contournement des protections maintenues par Q3.

## 12. Critères de réussite (phase spec et maquette)
1. Les trois niveaux (réglages du Mac, catalogue Modèles, projets) sont distincts dans la navigation.
2. La fiche projet montre la frise des phases avec un orchestrateur par phase, et le tableau étape → persona de la phase choisie (héritage visible).
3. Une proposition contenant des avertissements peut être appliquée, et ses avertissements figurent dans la confirmation et dans le sha256.
4. Le kanban propose le filtre par phase, les badges de signaux, l'avertissement d'écart et une alternative au glisser-déposer accessible au clavier.
5. Le Pilotage montre l'enchaînement règles → modèle → itinéraire → confirmation unique, ainsi que le backend réel et le statut « non qualifié ».
6. Chaque élément porte un état dans la table de correspondance (§7).

## 13. Questions ouvertes
Aucune : les questions de cadrage Q1 à Q9 sont tranchées (§2). Restent « à valider » les choix d'agent signalés comme tels (gabarit « Logiciel » par défaut, classe de tâche par persona). Pour l'évolution multi-domaines (projets sans code et hybrides) et les modes parallèles (`council`, `lanes`, `review_panel`), voir [SUPER-TEAM-WORKFLOW](SUPER-TEAM-WORKFLOW.md) (#653, cible non implémentée).
