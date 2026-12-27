# `tools/eval`

Bancs d'évaluation hors ligne et scripts de mesure pour le routage, la coordination et la recherche locale.

## Contenu
| Dossier | Rôle |
| --- | --- |
| [`apple/`](apple/README.md) | Évaluations du coordinateur et de l'orchestrateur Apple. |
| [`coordinator-eval/`](coordinator-eval/README.md) | Mesure d'un coordinateur avec ou sans avis Reprise. |
| [`local-routing-eval/`](local-routing-eval/README.md) | Mesures locales du moteur Apple, MLX, PCC et comparatifs de routeurs. |
| [`routing-eval/`](routing-eval/README.md) | Pilote de routage hors ligne, jeu annoté v1 et sous-dossier `cases/`. |
| [`search-eval/`](search-eval/README.md) | Banc de recherche locale (#314, D9). |

## Pour les IA
- Ne pas ajouter de `README.md` dans les feuilles `routing-eval/cases/<nom>/` (elles ne contiennent que `task.md` et `solution.*`).
- Les tests associés résident dans [`../tests/`](../tests/README.md) (notamment `test_eval_scripts.py`).
