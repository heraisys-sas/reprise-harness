# `archive`

Composants retirés du chemin actif, conservés uniquement comme référence historique ou preuve d'expérience.

## Contenu
| Dossier | Rôle |
| --- | --- |
| `asi1-planner-proxy/` | Archive du proxy planner ASI1 retiré (28/10/2026), avec `manifest.json` et archive source. |
| `docs-20261220/` | Instantané de documents et d'exemples sortis de l'arbre actif lors du tri du 20/12/2026. |
| `os-state-metaai-20261224/` | Proposition initiale « État système » (`reprise.os_state/1`) et validateur associé. |
| `routing-plugins/` | Plugins DSH de routage (`embeddings/` et `roles/`) archivés (#326). |
| `terminal-relay/` | Relais Terminal (#334) archivé le 20/12/2026. |

## Pour les IA
- Rien dans `archive/` n'est importé par `reprise/` ni chargé au runtime.
- Pour le comportement courant, lire `reprise/` et `docs/contracts/` plutôt que ces archives.
- Ne pas ajouter de fichiers de travail ni de nouveaux prototypes ici ; utiliser `experiments/` ou `docs/`.
