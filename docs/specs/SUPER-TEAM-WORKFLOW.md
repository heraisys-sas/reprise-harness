# Spécification — Modèle « Super Team » généralisé (code, non-code et hybride)

> **Statut** : spécification cible **non implémentée** au commit `dev @ 12b339e`.
> **Issue de suivi** : [#653](https://github.com/heraisys-sas/reprise-harness/issues/653) (liée à [#646](https://github.com/heraisys-sas/reprise-harness/issues/646), [#411](https://github.com/heraisys-sas/reprise-harness/issues/411) et [#307](https://github.com/heraisys-sas/reprise-harness/issues/307)).
> **Portée** : ce document ne modifie aucune règle en vigueur ; il prépare l'évolution vers des flux parallèles multi-modèles et des projets avec ou sans code (graphisme, administratif, comptabilité, juridique, éditorial, hybride) (décision opérateur 21/12, #653).

## 1. Objet et schéma cible

Adapter à Reprise le patron **« 7. Super Team »** sans enfermer l'outil dans le seul développement logiciel ni dans Git/`unittest` (décision opérateur 21/12, #653) :

```mermaid
flowchart LR
    Lead["Lead (verbatim handoffs)"] --> Council["1. Conception : Council of Models (propose, blind_vote, merge)"]
    Council --> Lanes["2. Exécution + Contrôle : Lanes disjointes + Verifier"]
    Lanes --> Panel["3. Revue spécialisée : Team of Reviewers (3 à 4 rôles, fresh)"]
    Panel -->|"quorum atteint"| Ship["Ship (git_pr / export_archive / operator_signoff)"]
    Panel -->|"constats bloquants (max_cycles=3)"| Lanes
```

*(Plafond `max_cycles=3` : décision opérateur 28/12, #803.)*

Principes directeurs :
- Les tâches simples restent en mode `single` (1 persona, sans surcharge) (choix d'agent, à valider).
- Les primitives `council`, `lanes`, `review_panel` et `verifiers` sont composables par phase et par étape, et restent facultatives (décision opérateur 21/12, #653).
- Les trois gardes non négociables de la règle d'or D12 s'appliquent à tout mode : **G1** (aucun coût payant à l'usage implicite), **G2** (aucune fuite de secret ou de donnée personnelle), **G3** (aucune action irréversible silencieuse) (décision opérateur 20/12, D12).

## 2. Correspondance avec l'existant (`dev @ 12b339e`)

| Principe cible | Briques déjà livrées | Écart à combler |
|---|---|---|
| **Lead** (`verbatim handoffs`) | `handoff_checkpoint.py` (longueur préfixée, rangs d'autorité, masquage G2) et `memory.sqlite` (D07, 5 outils `reprise_memory_*`). | Aucune enveloppe canonique d'artefacts immuables (demande exacte + SHA-256) transmise d'étape en étape. |
| **1. Council of Models** | `project_workflow.py` (catalogue Q8, personas, routes ordonnées) et `external_rankings`. | Exécution strictement `1 étape → 1 persona` ; aucune passe `propose → vote anonyme → fusion`. |
| **2. Lanes + Verifier** | Worktrees Git (#299), `reprise_verify.py` (instantané APFS `clonefile(2)` + `sandbox-exec`), `perimetre_guard.py`. | `project_registry.py` et `reprise_verify.py` exigent Git et `unittest` ; aucun contrôle de disjonction avant lancement parallèle. |
| **3. Team of Reviewers** (*fresh*) | `reprise_gh_autoreview.py` (`MAX_AUTO_REVIEW_CYCLES=3`, porté de 2 à 3 après `12b339e`, décision opérateur 28/12, #803, verdict structuré, SHA-256) et avertissements SOD (Q3). | Un seul relecteur auto séquentiel ; pas de panel parallèle multi-rôles ni d'invariant `fresh_context: true` ; `ROLES` est figé sur 9 termes logiciels (`project_workflow.py:25`). |
| **Ship** | `reprise_gh_merge` (politique v2, CI verte, revue croisée liée au SHA, auto-revue active via MCP depuis #648). | Couplé à une PR GitHub ; aucun adaptateur pour export daté, archive validée ou clôture comptable. |
| **Exécution parallèle** | `reprise_delegate` / `wait_result` / `reprise_notifications`. | Prérequis [#646](https://github.com/heraisys-sas/reprise-harness/issues/646) : retour immédiat `return_mode="receipt"` sur `dsh`/`autoclaw`/`claude-code`, espace isolé auto, `verify` post-tour et réveil réactif. |

## 3. Espaces de travail et artefacts multi-domaines

Pour accueillir les projets sans code et hybrides, `projects.sqlite` évoluerait vers des espaces typés `workspace_kind` et des artefacts génériques (décision opérateur 21/12, #653 ; schéma choix d'agent, à valider) :

| `workspace_kind` | Support | Mécanisme d'instantané / preuve | Usages typiques |
|---|---|---|---|
| `git` | Dépôt ou worktree Git existant. | `HEAD^{tree}` + worktree isolé (#299) + `clonefile(2)`. | Code, documentation versionnée, config. |
| `folder` | Dossier local hors Git. | Manifeste d'empreintes SHA-256 + instantané APFS `clonefile(2)` (même primitive que `reprise_verify.py`). | Graphisme, maquettes, pièces admin, compta, rédaction. |
| `external` | Espace SaaS via connecteur MCP/lecture seule. | Export daté horodaté + empreinte SHA-256 au moment de la revue. | Drive, Notion, Figma, logiciel comptable. |

Un projet **hybride** peut associer plusieurs espaces nommés (par exemple `code` en `git`, `design` en `folder`, `admin-compta` en `folder` privé chiffré) (décision opérateur 21/12, #653 ; forme choix d'agent, à valider). Aucune réassociation silencieuse ni accès implicite à un espace tiers n'est autorisé (choix d'agent, à valider).

## 4. Enveloppe de *verbatim handoff*

Entre deux étapes, le Lead transmet une enveloppe structurée plutôt qu'un résumé libre afin d'éviter la dérive sémantique (choix d'agent, à valider) :

```json
{
  "schema_version": 1,
  "operator_request_verbatim": "<texte exact de la demande opérateur, jamais reformulé>",
  "authority_rank": "operator",
  "acceptance_criteria": ["<critère vérifiable>"],
  "artifacts": [
    {"space": "design", "path": "logo/v2/export.svg", "workspace_kind": "folder", "sha256": "<hex>"}
  ],
  "prior_stage_refs": [
    {"stage": "design_council", "sha256": "<hex>", "authority_rank": "model"}
  ]
}
```

- Les champs `operator_request_verbatim` et `prior_stage_refs` restent séparés par rang d'autorité : une sortie de modèle n'est jamais promue au rang d'instruction opérateur (choix d'agent, à valider ; même discipline que `handoff_checkpoint.py`).
- Tout contenu d'artefact transmis vers un backend externe passe par le masquage G2 avant envoi (décision opérateur 20/12, D12).

## 5. Modes d'exécution des étapes (gabarits composables)

En conservant les règles existantes de [#411](https://github.com/heraisys-sas/reprise-harness/issues/411) (copies indépendantes Q8, héritage projet → phase Q7, avertissements non bloquants Q3, gabarits déclaratifs Q9), chaque étape d'un gabarit de cycle porte un `execution_mode` optionnel (choix d'agent, à valider) :

| Mode | Comportement | Règles clés |
|---|---|---|
| `single` | Un persona exécute l'étape (comportement actuel). | Défaut pour les tâches simples et les phases légères. |
| `council` | `propose` (N personas en parallèle) → anonymisation (`Option A`, `B`, `C`) → `blind_vote` → `merge`. | L'identité du modèle/harness est masquée pendant le vote ; les dissidences restent consignées dans le livrable de synthèse. |
| `lanes` | N couloirs parallèles sur des `scope` disjoints → assemblage unique → `verifier`. | Disjonction vérifiée statiquement avant lancement ; contrôle post-tour refusant toute écriture hors `scope`. |
| `review_panel` | 3 à 4 personas de rôles distincts en parallèle + politique de sortie + boucle de correction. | `fresh_context: true` par défaut (nouvelle session, `--resume` interdit après correction). Seuls les constats classés `BLOQUANT` déclenchent une repasse ; les `MINEUR` vont en backlog. Plafond `max_cycles: 3` (décision opérateur 28/12, #803), escalade opérateur en cas de non-convergence. |

Politique de sortie d'un `review_panel` (décision opérateur 21/12, #653) :
- **`no_blocker`** est la politique par défaut (aucun constat `BLOQUANT` ouvert) ;
- **`all_approve`** est activée sur les phases et livrables critiques (`Stabilisation`, `Clôture comptable`, chemins sensibles, publication externe).
- Les politiques `majority` et `operator_signoff` restent sélectionnables explicitement dans le gabarit (choix d'agent, à valider).

## 6. Rôles métier extensibles et profils de droits fermés

Pour ne pas limiter Reprise à la liste figée `ROLES` de `project_workflow.py:25` (`chercheur`, `architecte`, `orchestrateur`, `worker`, `deterministe`, `relecteur`, `integrateur`, `red_team`, `operateur`), la cible sépare deux notions (décision opérateur 21/12, #653 ; schéma choix d'agent, à valider) :

1. **Rôles métier (ouverts, définis dans le catalogue)** : ex. `directeur_artistique`, `coloriste`, `accessibilite`, `comptable`, `fiscaliste`, `juriste`, `relecteur_editorial`, `securite`, `maintenabilite`.
2. **Profils de droits (socle fermé, #307)** : `read_only`, `write_scoped`, `verify_only`, `external_write`, `operator_approve`.

Chaque rôle du catalogue déclare exactement un profil de droits fermé (choix d'agent, à valider). Les droits effectifs restent portés par le rôle requis par l'étape, jamais par le persona (décision opérateur 10/12, #411 Q2). La séparation des tâches (auteur ≠ relecteur ≠ intégrateur, ou deux reviewers partageant le même backend) reste un avertissement tracé dans le `sha256` consenti, jamais un blocage de configuration (décision opérateur 10/12, #411 Q3).

## 7. Vérifieurs pluggables (`verifiers`)

La notion de `verify_command` de [VERIFY-CONTRACT](../contracts/VERIFY-CONTRACT.md) s'étend à une liste `0..N` de vérifieurs déterministes hors LLM (`kind: argv | builtin | none`) exécutés sur un instantané isolé (choix d'agent, à valider) :

- **Code** (`argv`) : suites `unittest`/`pytest`, lint, compilation, scan `secret_patterns`.
- **Graphisme** (`argv` / `builtin`) : dimensions, résolution DPI, espace colorimétrique, poids maximal, présence de polices, contraste WCAG.
- **Administratif / comptabilité** (`builtin` / `argv`) : équilibre débit = crédit, détection de doublons de facture, présence SIRET/TVA/dates, complétude des pièces requises, validité CSV/PDF, masquage PII (G2).
- **Éditorial / juridique** (`builtin` / `argv`) : liens valides, longueur bornée, présence des mentions obligatoires.
- **Aucun automatisme** (`none`) : déclaré explicitement dans le rapport de sortie plutôt que bloqué (choix d'agent, à valider).

## 8. Adaptateurs de `Ship`

`Ship` devient une interface d'aboutissement indépendante de GitHub (décision opérateur 21/12, #653 ; noms choix d'agent, à valider) :

- `git_pr` : fusion PR via `reprise_gh_merge` (politique v2, CI verte, revue croisée liée au SHA, auto-revue #648).
- `export_archive` : paquet daté en lecture seule accompagné d'un manifeste SHA-256 des livrables et des verdicts.
- `operator_signoff` : approbation humaine explicite liée au `sha256` du dossier ; obligatoire dès que l'action est externe ou irréversible (envoi client, déclaration fiscale, virement, fusion `main`) (décision opérateur 20/12, D12 G3).

## 9. Garde-fous transversaux (G1 / G2 / G3)

- **G1 (coût)** : avant tout éventail parallèle (`council`, `lanes`, `review_panel`), Reprise calcule un préflight agrégé du nombre de routes et de leur classe de facturation ; en mode automatique, seules les routes `free` et `included` sont éligibles, jamais `paid` (décision opérateur 20/12, D12).
- **G2 (confidentialité)** : les enveloppes *verbatim*, votes anonymisés, journaux et rapports appliquent `secret_patterns.redact` et le filtrage PII adapté aux projets administratif/comptabilité (décision opérateur 20/12, D12).
- **G3 (irréversibilité)** : aucun `Ship` externe ou irréversible sans `operator_signoff`, aucune boucle `fix → fresh_reviewers` au-delà de `max_cycles` (choix d'agent, à valider).

## 10. Exemples de gabarits catalogue (modifiables)

> Tous ces gabarits sont des modèles à copier par projet (Q8) ; aucun n'est imposé (choix d'agent, à valider).

### `logiciel`
- `specification` : `council` (`architecte`, `securite`, `maintenabilite`) → `blind_vote` → spec fusionnée.
- `execution` : `lanes` (couloirs par module/test disjoints) + `verifier` (`argv`: suite ciblée/complète).
- `revue` : `review_panel` (3–4 rôles : `correction`, `securite`, `maintenabilite`, `tests`, `fresh_context: true`).
- `ship` : `git_pr` (`no_blocker` par défaut ; `all_approve` en `Stabilisation` et chemins sensibles) (décision opérateur 21/12, #653).

### `creation_graphique`
- `brief` : `single` (enveloppe *verbatim* du client/opérateur).
- `pistes_da` : `council` (3 propositions visuelles anonymisées + `blind_vote`).
- `declinaisons` : `lanes` disjointes (`identite/**`, `web/**`, `print/**`) + `verifier` (dimensions, DPI, profil couleur, contraste WCAG, poids).
- `revue` : `review_panel` (`directeur_artistique`, `accessibilite`, `coherence_marque`, `droits_usage`, `fresh_context: true`).
- `ship` : `export_archive` + `operator_signoff` (livraison client).

### `admin_compta`
- `collecte` : `single` (pièces figées en `folder` privé chiffré, manifeste SHA-256).
- `traitement` : `lanes` disjointes (`saisie/**`, `rapprochement/**`, `fiscal/**`) + `verifier` (équilibre débit=crédit, doublons, SIRET/TVA/dates, complétude des pièces, scan PII).
- `revue` : `review_panel` (`conformite`, `comptable`, `fiscaliste`, `fresh_context: true`).
- `ship` : `operator_signoff` + `export_archive` avec `all_approve` en `Clôture comptable` (décision opérateur 21/12, #653).

### `hybride` (exemple « Lancement produit »)
- Phase *Produit* (`code` en `git`) → gabarit `logiciel`.
- Phase *Identité* (`design` en `folder`) → gabarit `creation_graphique`.
- Phase *Administratif & facturation* (`admin-compta` en `folder` privé) → gabarit `admin_compta`.
- Jalon *Lancement* → `review_panel` transverse + `operator_signoff` (choix d'agent, à valider).

## 11. Feuille de route incrémentale

| Lot | Périmètre | Dépendance |
|---|---|---|
| **Lot 1 — Fondations** | Retour immédiat `return_mode="receipt"` (`dsh`/`autoclaw`/`claude-code`), `workspace` auto, réveil réactif, enveloppe *verbatim handoff* et `fresh_context: true`. | [#646](https://github.com/heraisys-sas/reprise-harness/issues/646) |
| **Lot 2 — Multi-domaines** | `workspace_kind: git|folder|external`, projets hybrides multi-espaces, rôles catalogue extensibles mappés sur #307, `verifiers` pluggables (`argv|builtin|none`), gabarits `creation_graphique`, `admin_compta`, `hybride`. | Lot 1 |
| **Lot 3 — Primitives « Super Team »** | Exécuteurs `council` (`blind_vote`), `lanes` (disjonction statique + contrôle post-tour), `review_panel` (`no_blocker` / `all_approve`, `max_cycles=3`, décision opérateur 28/12, #803) et adaptateurs de `Ship`. | Lot 2 |

## 12. Critères de réussite (phase spécification)

1. La distinction entre livré (`dev @ 12b339e`) et cible non implémentée est explicite dans tout le document.
2. Les quatre exemples de gabarits couvrent code, graphisme, administratif/compta et hybride sans dépendance obligatoire à Git ou `unittest`.
3. Chaque règle porte une provenance explicite (`décision opérateur 21/12`, `D12`, `Q1–Q9` ou `choix d'agent, à valider`).
4. Les gardes G1/G2/G3 et la politique `no_blocker` / `all_approve` sont vérifiables de façon falsifiable lors de l'implémentation.

## 13. Questions ouvertes

- Format exact d'export et d'horodatage pour les espaces `external` (Drive, Notion, Figma, logiciel comptable) (choix d'agent, à valider).
- Règle de résolution d'une égalité en `blind_vote` au sein d'un `council` (arbitrage Lead vs vote opérateur) (choix d'agent, à valider).
- Politique de rétention et de chiffrement par défaut des espaces `folder` de type `admin_compta` (`vault.py` vs conteneur chiffré) (choix d'agent, à valider).
