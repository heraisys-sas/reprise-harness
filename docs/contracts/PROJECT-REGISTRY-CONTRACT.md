# Project registry (prototype port)

This registry gives a named project a stable UUID and records explicit, existing workspaces for Codex, Harness, and Claude. The SQLite database is private Reprise state (`projects.sqlite`); it is not stored in `~/.codex`.

## Decisions and boundaries

- Registration and association are explicit. Reprise validates canonical Git worktree roots and rejects path/harness collisions. An associated workspace may share the source's Git common-dir **or** be an independently cloned repository whose local `remote.origin.url` matches the source's local `remote.origin.url` exactly and is nonempty. No `git fetch`, network call, clone, mutation or silent workspace reassignment occurs.
- Matching `origin` is **not cryptographic proof of common history or trusted contents**; Git remote names are configurable locally. The operator must verify the clone before explicitly associating it. If either origin is missing or differs for independent clones, registration fails closed. An upstream expressed using different SSH/HTTPS URL spellings must be normalized by the operator, never inferred by the registry. Runtime code still validates its own worktree identity and project state.
- A harness slot is singular. Re-associating a different path is rejected; this UI has no reassignment/removal workflow yet.
- Harness and Claude connectors continue to use their own workspace paths and existing path-indexed delegation state. The project identity does not merge requests, results, or client configuration.
- Selecting a project scopes connector plans to the registered workspace. Verification accepts an optional selected path and rejects mismatch with the installed manifest.
- Project creation/association writes the local registry. It does not install or activate a connector, start services, reload a client, or invoke inference.
- A registered path may later become stale. Registration-time Git validation is not proof of ongoing availability; connector plan/apply performs its own checks.

## Port trace

Ported from the local registry prototype onto dev `f7d5ec1`: registry and CLI modules, package assets, project selector and associations, and optional workspace checks for Harness/Claude verification. The current UI exposes only an existing directory picker; changing an occupied association requires a future explicit workflow.

## Commande de vérification déclarée (#327)

Colonne `projects.verify_command` (JSON, NULL par défaut), ajoutée par migration transactionnelle sans perte de ligne ; exposée comme champ `verify` des projets. `ProjectRegistry.set_verify(project_id, config)` valide la configuration (`reprise_verify.validate_config`) ; CLI `reprise project-verify-set --project-id <id> --config <json>|--clear`. Voir [VERIFY-CONTRACT](VERIFY-CONTRACT.md).

## Gabarits, personas et affectations (#411, lot #416)

Implémenté dans `reprise/project_registry.py` (tables `workflow_catalog`, `project_workflows`, `workflow_journal`). Les décisions viennent de #411 (Q1, Q2, Q7, Q8, Q9) et sont détaillées dans `docs/specs/REPRISE-PROJECTS-UI.md` §3.

- **Catalogue transversal** : personas, gabarits de projet (phases) et gabarits de cycle (étapes) sont communs à tous les projets (décision opérateur 11/12, #411 [Q8](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7616101968)).
- **Par projet** : une copie du gabarit choisi, une table étape → persona par défaut, et pour chaque phase un orchestrateur et ses seules surcharges (décision opérateur 11/12, #411 [Q7](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7615994978)). Modifier la copie d'un projet ne modifie jamais le modèle du catalogue.
- **Stockage** : tables ajoutées à `projects.sqlite` par migration transactionnelle sans perte de ligne, comme `verify_command` (#327), et lues ou écrites uniquement par l'API de `ProjectRegistry` ; aucune écriture SQLite directe (choix d'agent, à valider).
- **Écriture explicite** : toute modification est une proposition (avant/après, avertissements, sha256) appliquée seulement si l'opérateur confirme ce sha256 ; un sha256 périmé est refusé. Les avertissements n'empêchent pas l'application (décision opérateur 10/12, #411 [Q3](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7602851689)).
- **Gabarits déclaratifs** : le registre décrit les étapes et les affectations ; il ne lance aucune délégation (décision opérateur 11/12, #411 [Q9](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7616281827)).
- Les règles existantes restent : aucune réassociation silencieuse de workspace, aucun service démarré, aucune inférence.

## Évolution cible (non implémentée)

Voir [SUPER-TEAM-WORKFLOW](../specs/SUPER-TEAM-WORKFLOW.md) (#653) pour l'ouverture hors Git (`workspace_kind: git | folder | external`) et l'association de plusieurs espaces au sein d'un même projet hybride (graphisme, administratif, comptabilité, code). Aucune règle ci-dessus n'est modifiée à ce stade.
