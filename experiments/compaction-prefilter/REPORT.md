# Prototype pré-filtre de compaction (#402) — Passe 0 déterministe + `CreateML .maxEnt`

Date : 10/12/2026. Base : `dev` (`f6aa85b`), branche `agy/402-compaction-prefilter`. Machine : macOS 27.2.1, AFM local (`system`, `--greedy`, sans PCC). Rien n'est modifié dans `reprise/` : ce dossier constitue une étude exploratoire autonome sur des jeux **100 % synthétiques** (aucune donnée de session réelle). **Validation sur corpus réel (`#328` / `#335`) encore à conduire.**

## 1. Objectif

Mesurer si l'outillage issu de l'architecture orchestrateur ([#400](https://github.com/heraisys-sas/reprise-harness/issues/400)) — **Passe 0 déterministe** + **`CreateML MLTextClassifier(.maxEnt)`** sandboxable — permet d'accélérer sans perte les deux étapes de compaction qui sollicitent AFM local :
1. **Volet A (`handoff_turn_rank`, `#385`)** : classer les tours opérateur (`important` vs `banal`) en cascade asymétrique `.maxEnt` → AFM.
2. **Volet B (`handoff_assistant_facts`, `#335` lot 4)** : extraire verbatim à 0 ms les faits techniques structurés (Passe 0), puis prioriser ou écrêter les morceaux restants via `.maxEnt` avant AFM.

## 2. Protocole

- **Contrôle de fuite (`zero_leakage`)** : `bench_compaction.py` et `test_prefilter.py` vérifient qu'aucun énoncé d'évaluation ne figure dans les jeux d'entraînement (`turn_train.json` 80 tours vs `turn_eval.json` 40 tours ; `chunk_train.json` 60 morceaux vs `chunk_eval.json` 30 morceaux).
- **Exécution sandboxée `.maxEnt` + Passe 0** : le binaire `coreml_filter` compilé dans un dossier privé `0700` entraîne et prédit les deux modèles `.maxEnt` entièrement dans le sandbox ; la Passe 0 (`deterministic_facts.py`) masque les secrets via `reprise/secret_patterns.py` et vérifie chaque citation verbatim (`_norm(stmt) in _norm(text)`).
- **Référence AFM live** : `/usr/bin/fm respond --model system --greedy --no-stream` avec les schémas `reprise/turn-class.schema.json` et `reprise/assistant-facts.schema.json` (`errors: 0` sur les 70 cas).

## 3. Résultats mesurés

### 3.1 Volet A — Classement des tours opérateur (`40` tours non vus : `20` important, `20` banal)

| Configuration | Appels AFM | Économie AFM | Temps total | Accélération | `TP` / `FN` / `FP` | Perte vs AFM seul (`lost_vs_afm`) |
|---|---:|---:|---:|---:|---|---:|
| AFM seul (`system --greedy`) | 40 | 0 % | 40,16 s (méd. 0,985 s) | 1,00× | `16` / `4` / `4` (32/40) | — |
| `.maxEnt` seul (`sandbox-exec`, 8,5 Ko, train 0,025 s) | 0 | 100 % | **5,71 ms** (méd. 0,108 ms) | ~7 000× | `17` / `3` / `2` (35/40) | — |
| **Cascade `.maxEnt` → AFM (`T_imp=0,75`, `T_banal=0,85`)** | **19** | **52,5 %** | **19,33 s** | **2,08×** | **`18` / `2` / `1` (37/40)** | **`0`** (`+2` gagnés) |
| Cascade `.maxEnt` → AFM (`T_imp=0,75`, `T_banal=0,90`) | 24 | 40,0 % | 24,27 s | 1,65× | `18` / `2` / `3` (35/40) | `0` (`+2` gagnés) |
| Cascade `.maxEnt` → AFM (`T_imp=0,80`, `T_banal=0,90`) | 29 | 27,5 % | 29,34 s | 1,37× | `17` / `3` / `3` (34/40) | `0` (`+1` gagné) |
| Cascade `.maxEnt` → AFM (`T_imp=0,85`, `T_banal=0,95`) | 36 | 10,0 % | 36,26 s | 1,11× | `16` / `4` / `4` (32/40) | `0` |

Sur les 9 couples testés (`T_imp ∈ {0,75, 0,80, 0,85}` × `T_banal ∈ {0,85, 0,90, 0,95}`), **aucun cas jugé important par AFM seul n'est perdu par la cascade** (`lost_vs_afm = 0`), tout en économisant jusqu'à **52,5 % des appels AFM** et en améliorant la précision globale de `32/40` à `37/40`.

### 3.2 Volet B — Extraction des faits assistant (`30` morceaux non vus : `15` dense, `15` filler)

| Configuration | Appels AFM | Temps total | Accélération | Rappel dense (`15`) | Faux positifs `filler` (`15`) |
|---|---:|---:|---:|---:|---:|
| AFM seul (30 morceaux) | 30 | 36,95 s | 1,00× | `10/15` (66,7 %) | — |
| **Passe 0 déterministe seul** | **0** | **3,33 ms** | ~11 000× | **`10/15` (66,7 %)** | **0** |
| Passe 0 + AFM complet | 30 | 36,95 s | 1,00× | **`12/15` (80,0 %)** | — |
| **Passe 0 + priorisation `.maxEnt` (budget 5 appels AFM)** vs naïf `4/15` | **5** | **5,67 s** | **6,52×** | **`12/15` (80,0 %)** | — |
| Passe 0 + priorisation `.maxEnt` (budget 10 appels AFM) vs naïf `8/15` | 10 | 11,73 s | 3,15× | `12/15` (80,0 %) | — |
| **Passe 0 + écrêtage `.maxEnt` (`T_filler=0,85` ou `0,90`)** | **11** | **12,17 s** | **3,04×** | **`12/15` (80,0 %)** | — |
| Passe 0 + écrêtage `.maxEnt` (`T_filler=0,95`) | 18 | 20,67 s | 1,79× | `12/15` (80,0 %) | — |

Le triage `.maxEnt` (`9,2 Ko`, train `0,025 s`, médiane `0,159 ms`, précision brute `26/30`) permet, combiné à la Passe 0 déterministe, d'atteindre **`12/15` dès 5 appels AFM (`5,67 s`, `6,52×` plus rapide qu'AFM complet `10/15` en `36,95 s`)**, alors qu'un parcours séquentiel naïf sans triage reste à `4/15` pour le même budget.

## 4. Limites et suite proposée

1. **Corpus synthétique** : la Passe 0 capture `10/15` morceaux denses sur ce jeu parce que 10 cas portent des verdicts ou erreurs structurés ; sur des sessions réelles plus conversationnelles (`#328` / `#335`), la part des faits narratifs pris en charge par AFM est plus forte et le gain de l'écrêtage dépendra du calibrage sur corpus réel.
2. **Intégration sans risque dans `reprise/` (piste ultérieure, non implémentée ici)** :
   - **Priorisation sans perte** : activer la Passe 0 déterministe + le tri par `P(dense)` en complément de `spread_order()` dans `handoff_assistant_facts.py` apporte un gain pur sous plafond `LOCAL_TIME_S = 480` sans sauter de morceau.
   - **Cascade `handoff_turn_rank.py`** : entraînable sur des historiques déjà classés par `model='system'` (sans données PCC), avec repli automatique vers AFM en cas de doute ou d'erreur CoreML.
