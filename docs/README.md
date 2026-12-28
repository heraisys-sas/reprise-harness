# `docs`

Documentation durable du projet Reprise & Harness. Les contrats font foi sur le comportement attendu ; l'état courant des issues vit sur GitHub.

## Contenu
| Dossier | Rôle |
| --- | --- |
| [`contracts/`](contracts/README.md) | Contrats de référence et d'architecture (persistance, quotas, checkpoints, politiques, canaux). |
| [`decisions/`](decisions/README.md) | Journal consolidé des décisions de l'opérateur. |
| [`design/`](design/README.md) | Notes de conception UI/architecture et maquettes HTML. |
| [`integrations/`](integrations/README.md) | Guides d'intégration par canal (Antigravity, Apple, Claude, Codex, Harness, IronClaw, Meta AI). |
| [`runbooks/`](runbooks/README.md) | Procédures opérationnelles (build/CI, déploiement, prérequis, mises à jour, workflow agents). |
| [`specs/`](specs/README.md) | Spécifications fonctionnelles et expérimentales (ACP, MCP inversé, OpenTelemetry, projets UI, CI projets). |
| [`templates/`](templates/README.md) | Gabarits distribués avec la skill `reprise-delegation` et modèle conteneur. |

## Vérifications
- La CI `docs-check` (`.github/workflows/docs.yml`) lance `reprise/tests/test_doc_provenance.py` et vérifie les liens relatifs sous `docs/`.
- Tout énoncé normatif ajouté dans un `.md` porte sa source (`(décision opérateur JJ/MM, #issue)` ou `(choix d'agent, à valider)`).
