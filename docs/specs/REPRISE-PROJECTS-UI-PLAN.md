# Plan : interface Projets, phases, personas, kanban et Pilotage (#411)

> **Statut (14/12/2026)** : plan HISTORIQUE — tous les lots L1 à L6 sont implémentés et fusionnés dans `dev` (voir le bandeau de [REPRISE-PROJECTS-UI.md](REPRISE-PROJECTS-UI.md)). Conservé pour la traçabilité du découpage.

Phase 2 du développement guidé par la spec ([REPRISE-PROJECTS-UI.md](REPRISE-PROJECTS-UI.md), décisions Q1 à Q9). Base : `dev@50b7714`, branche `claude/411-projets-workflow-ui`. Ce plan ne déclare rien d'implémenté ; il ordonne les lots et dit comment vérifier chacun.

Chaque lot devient une issue fille de #411, avec sa branche liée vers `dev` (AGENTS.md, workflow Git). Le découpage et l'ordre sont un choix d'agent, à valider.

## 1. Constats qui orientent le plan
- `reprise/project_registry.py` (`ProjectRegistry`, `projects.sqlite`) sait déjà ajouter une colonne par migration transactionnelle sans perte de ligne (`verify_command`, #327). Les nouvelles tables suivront ce précédent, derrière une API, jamais par écriture SQLite directe (choix d'agent, à valider), conformément à la règle d'or 5 d'AGENTS.md.
- `reprise/reprise_gh.py` (#270) n'accepte en `issue.label` que les labels `agent:*` et `work:*` (`_label_refusal`). Le déplacement de cartes du kanban (labels `etape:*`/`phase:*`, Q5) exige donc d'élargir cette politique : c'est un lot à part, soumis à votre accord.
- `reprise/swift/Dashboard.swift` porte la barre latérale actuelle (sections « Suivre » et « Piloter », Pilote Apple masqué derrière `experimentalPilot`, #336). Le portage SwiftUI la restructure en Hypervision des harness / Routage des requêtes / Pilotage des projets et des dépôts / Reprise (décision opérateur 11/12, #411).
- `reprise/external_rankings.py` fournit `route_metrics()` et `route_choice(task_class)` (#310, #300) ; aucune modification n'est prévue, seulement une lecture.
- L'aiguillage existe (`request_rules.py`, `RequestStructurer.swift`) ; l'itinéraire avec confirmation unique (#268 O3) n'existe pas.

## 2. Lots et dépendances

```
L1 Contrats ─────────┐
L2 Données + API ────┼──> L3 Caractéristiques ──┐
L4a Kanban lecture ──┘                           ├──> L5 SwiftUI ──> L6 Pilotage
L4b Labels etape/phase (accord requis) ─────────┘
```
L1, L2 et L4a peuvent avancer en parallèle ; L2 n'est intégré qu'après L1 (le contrat fait foi). L5 consomme les API de L2/L3/L4a. L6 vient en dernier.

### L1 — Amendements de contrats (documentation seule)
- [ ] `docs/contracts/HARNESS-ROLES-CONTRACT.md` : affectation par persona (Q2), orchestrateur par phase (Q1), héritage avec surcharge (Q7), catalogue transversal (Q8).
  - Acceptation : chaque ajout cite sa décision Q ; la table « Rôles configurables par dépôt » est conservée comme valeur initiale.
- [ ] `docs/specs/WORKFLOW-REPRISE.md` E6/E7 et valeurs par défaut de #307 : séparation des tâches en avertissement (Q3), protections maintenues listées.
- [ ] `docs/contracts/PROJECT-REGISTRY-CONTRACT.md` : nouvelles tables (catalogue, gabarits, affectations, propositions), mêmes règles (explicite, pas de réassociation silencieuse).
- Vérification : `reprise/reprise doc-provenance` sur chaque fichier : 0 énoncé non sourcé, 0 « à trancher ».
- Limite : toute modification de contrat est soumise à votre relecture avant intégration (spec §11, « demander d'abord »).

### L2 — Modèle de données et API (Python)
- [ ] Module `reprise/project_workflow.py` : `Persona`, `GabaritProjet`, `GabaritCycle`, affectations `{phase -> {orchestrateur, étapes}}` avec héritage (Q7), avertissements (spec §6), proposition → sha256 (avertissements inclus) → application.
  - Stockage : tables ajoutées à `projects.sqlite` par migration transactionnelle dans `ProjectRegistry` (précédent #327). (choix d'agent, à valider)
  - Gabarit « Logiciel » par défaut inséré une fois ; un projet copie le gabarit (Q9 : déclaratif, aucune exécution).
- [ ] CLI dans `reprise/project_commands.py` : `project-workflow-show`, `persona-list`, `persona-propose`, `assignment-propose`, `proposal-apply --sha256` (sortie JSON, pour l'app).
- [ ] `reprise/package_helpers.py` : nouveau module embarqué.
- Tests `reprise/tests/test_project_workflow.py` : sha256 stable et sensible aux avertissements ; héritage phase → projet ; droits dérivés de l'étape ; chaque avertissement ; application refusée si le sha256 ne correspond plus ; migration sans perte de ligne sur une base existante.
- Vérification : `python3 -m unittest discover -s reprise/tests -q` puis `-s tools/tests`, résultats exacts.

### L3 — Caractéristiques des modèles au niveau du persona
- [ ] Fonction de lecture `persona_routes(persona)` : pour chaque route, `route_metrics()` (valeurs, `origin`, `conflict`) et, si le persona porte une classe de tâche, le résultat de `route_choice(task_class=…)`.
- Tests : métrique absente → « non mesuré » ; `conflict` propagé ; aucune route payée à l'usage élue en automatique (décision opérateur D02, #310).
- Dépend de L2.

### L4a — Kanban en lecture seule
- [ ] Lecture des issues par `reprise_gh` (`read`) : colonnes par label `etape:*`, filtre `phase:*`, badges branche liée / claim / PR / CI, avertissement `label_signaux_divergents`.
- Tests : faux `reprise_gh` ; issue sans label → colonne « Non classé » ; aucune écriture.

### L4b — Labels `etape:*`/`phase:*` et déplacement (accord requis)
- [ ] Élargir `_label_refusal` de `reprise/reprise_gh.py` aux préfixes `etape:` et `phase:`, avec liste fermée issue du gabarit du projet.
- [ ] Création des labels sur le dépôt, puis déplacement = proposition → confirmation → une écriture auditée (`gh-audit.jsonl`).
- Tests : faux `reprise_gh` ; un déplacement confirmé produit exactement une écriture auditée ; un label hors liste est refusé.
- Limite : création de labels GitHub et changement de politique `reprise_gh` soumis à votre accord (spec §11).

### L5 — Portage SwiftUI
- [ ] Barre latérale Hypervision des harness / Routage des requêtes / Pilotage des projets et des dépôts / Reprise dans `Dashboard.swift`.
- [ ] Nouveaux fichiers `reprise/swift/ProjectsView.swift` (frise des phases, tableau étape → persona, kanban, résumé) et `reprise/swift/ModelsCatalogView.swift` (personas, gabarits), alimentés par la CLI JSON de L2/L3/L4a.
- Vérification : `swiftc -parse` sur les fichiers modifiés, build selon `docs/runbooks/BUILD-AND-CI.md`, navigation clavier (onglets, menu « Déplacer vers… »), VoiceOver sur les éléments clés ; captures comparées à la maquette.
- À confirmer en conditions réelles : rendu sur le Mac opérateur (hors sandbox).

### L6 — Pilotage
- [ ] Fusion de l'aiguillage de « Parler à Reprise » et de la page Pilote Apple en une carte Pilotage : verdict des règles → proposition du modèle → itinéraire (phase, étape, persona, route) → confirmation unique → `reprise_delegate`.
- [ ] Backend affiché = backend qui a répondu ; refus nommé sans nouvelle tentative ; bandeau « non qualifié » tant que le banc #150/#381 n'a pas qualifié la route.
- Tests : faux backend ; refus nommé → aucune autre tentative ; aucun envoi sans confirmation.
- Limite : raccorder un nouveau backend (PCC, autre modèle FM) est soumis à votre accord (spec §11).

## 3. Risques
| Risque | Parade |
|---|---|
| Migration de `projects.sqlite` sur une base réelle | Migration transactionnelle testée sur copie, sans perte de ligne (précédent #327) ; aucune écriture directe |
| Élargir `reprise_gh` ouvre une surface d'écriture | Liste fermée par projet, audit inchangé, lot séparé et soumis à accord |
| `Dashboard.swift` volumineux, conflits avec d'autres agents | Nouvelles vues dans des fichiers à part ; seule la barre latérale est modifiée dans `Dashboard.swift` |
| Métriques externes rares ou en conflit | Affichage « non mesuré » ; aucune estimation |
| Orchestrateur Apple non qualifié | Pilotage déclaratif (Q9), confirmation systématique, bandeau visible |

## 4. Points de contrôle
1. Après L1 : relecture des contrats par l'opérateur avant toute intégration.
2. Après L2 : tests verts, démonstration CLI JSON sur reprise-harness et remediation-cognitive.
3. Avant L4b : accord explicite sur la politique `reprise_gh` et la création des labels.
4. Après L5 : captures de l'app comparées à la maquette, contrôle clavier.
5. Avant L6 en usage réel : accord sur le backend raccordé.

## 5. Suite
Votre validation de ce plan ouvre la phase 3 : création des issues filles L1 à L6 (une par lot, liées à #411), puis réservation du premier lot.
