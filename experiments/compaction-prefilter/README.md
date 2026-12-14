# Guide autonome de reproduction — Pré-filtre et pipeline de compaction (`#405`–`#408`)

> [!IMPORTANT]
> Ce guide est conçu pour qu'**une nouvelle session vierge sans mémoire (ou un agent léger)** puisse comprendre, configurer, modifier sans régression et ré-exécuter de bout en bout le pré-filtre et ses bancs **100 % synthétiques**, sans aucune donnée de session privée ni appel distant.

---

## 1. Carte des fichiers (production vs bancs synthétiques)

### Modules de production (`reprise/`, pure bibliothèque standard)

| Fichier | Rôle | Points d'entrée / constantes clés |
|---|---|---|
| [reprise/handoff_prefilter.py](../../reprise/handoff_prefilter.py) | Pré-filtre hybride déterministe `#406` (scoreur structurel + réutilisation opérateur + redondance bornée + `BM25+MMR`) | `select_candidates()`, `rank_bm25_mmr()`, `prioritize_jobs()`, `detect_operator_reuse()`, `SCORER_VERSION = 'prefilter-v2'` |
| [reprise/handoff_tool_facts.py](../../reprise/handoff_tool_facts.py) | Extracteurs déterministes d'outils/verbatim, mode secours `#406`, repli anti-éviction et budget adaptatif `#407`/`#452` | `extract_tool_facts()`, `extract_fallback_facts()`, `extract_instant_prefilter_facts()`, `merge_with_non_eviction()`, `adaptive_budget()`, `MODEL_PROFILES` |
| [reprise/handoff_assistant_facts.py](../../reprise/handoff_assistant_facts.py) | Extraction AFM local (`LOCAL_PARALLEL = 2`, schéma étroit `local_narrow`, intégrité des pertes) `#405` + opt-in `prefilter` et `ranker` `#452` | `extract(..., parallel=None, local_narrow=False, prefilter='none')`, `select(..., ranker='spread'\|'density_quartiles')`, `to_lines()` |
| [reprise/assistant-facts-local-narrow.schema.json](../../reprise/assistant-facts-local-narrow.schema.json) | Schéma réduit AFM local à 2 classes (`fait \| incertain`, max 6 objets `{kind, statement, source}`) `#405` | `type: object`, `properties.facts` (`LOCAL_NARROW_SCHEMA` / `LOCAL_NARROW_INSTRUCTIONS` dans `handoff_assistant_facts.py`) |
| [reprise/checkpoint_completions.py](../../reprise/checkpoint_completions.py) | Point d'intégration dans le serveur de checkpoint (`build_checkpoint`, options de ligne de commande) `#407`/`#452` ; défauts neutres, activé par le superviseur depuis le 13/12 sauf `--local-narrow` (décision opérateur 13/12, #335) | `build_checkpoint(..., facts_mode='none', turn_rank='none', fallback_facts=False, model_profile=None, prefilter='none', local_narrow=False, fact_ranker='spread', instant_prefilter=False)` |
| [reprise/secret_patterns.py](../../reprise/secret_patterns.py) | Masquage des secrets avant extraction, scoring ou transit IPC (décision opérateur 08/12, #335) | `redact()`, `is_masked()` |

### Bancs et prototypes 100 % synthétiques (`experiments/compaction-prefilter/`)

| Fichier | Rôle | Nature des données |
|---|---|---|
| [ablation_v2.py](ablation_v2.py) | Ablation temporelle stricte **A..G** (`S1..S4` train → `S5..S8` eval) `#406` | 100 % synthétique (`zero_leakage` vérifié par assertion) |
| [bench_sensors_v4.py](bench_sensors_v4.py) | Banc Vague 4 `#408` : `#406` sandboxé vs `NLContextualEmbedding` via IPC (+ paraphrases `S9..S10` + 31 intentions `#400`) | 100 % synthétique (`zero_leakage` vérifié) |
| [sensor_ipc.py](sensor_ipc.py) | Adaptateur IPC fail-open sur socket Unix privée `0700`/`0600` (`fallback_core`) `#408` | Code stdlib pure |
| [bench_compaction.py](bench_compaction.py), [deterministic_facts.py](deterministic_facts.py) | Banc préliminaire `#402` : Passe 0 + `CreateML .maxEnt` sur `turn_*` / `chunk_*` | Fixtures synthétiques JSON |
| [chunk_train.json](chunk_train.json), [chunk_eval.json](chunk_eval.json), [turn_train.json](turn_train.json), [turn_eval.json](turn_eval.json) | Jeux d'entraînement/évaluation étiquetés pour `MLTextClassifier(.maxEnt)` | 100 % synthétique |
| [test_prefilter.py](test_prefilter.py), [test_sensor_ipc.py](test_sensor_ipc.py) | Suite unitaire locale des bancs et de la frontière IPC (`10` tests au total) | Tests synthétiques |
| [REPORT.md](REPORT.md), [REPORT-V4.md](REPORT-V4.md) | Comptes-rendus expérimentaux `#402` et `#408` | Résultats mesurés |

---

## 2. Comment fonctionne le pipeline (spécification exacte)

### 2.1 Pré-filtre `#406` ([handoff_prefilter.py](../../reprise/handoff_prefilter.py))

1. **Normalisation et masquage** : chaque texte candidat est immédiatement passé par `secret_patterns.redact()` (`_normalize_candidates()`). Les jetons `[REDACTED]` et `[secret-probable]` sont exclus de tout comptage.
2. **Extraction d'identifiants normalisés (`extract_normalized_identifiers`)** :
   - issues `#NNN`, clés `request_key` / `thread_id` / `parent_request_key`, empreintes SHA (7–40 hex normalisées sur 7 car.), chemins Unix/relatifs, blocs `` `code` `` et identifiants `snake_case`.
3. **Auto-supervision référentielle (`detect_operator_reuse`)** :
   - un identifiant introduit par l'assistant puis repris dans un tour `operator` ultérieur (absent des tours `operator` antérieurs, anti-écho strict) attribue un label faible **`'positive_weak'`** à la phrase source (choix d'agent, à valider) ;
   - les phrases sans réutilisation conservent **`'unknown'`** (sans être transformées en `drop`, pour éviter le biais de censure temporelle) (choix d'agent, à valider).
4. **Signaux structurels & résolution (`_compute_structural_features`)** :
   - récence exponentielle (`DEFAULT_RECENCY_HALF_LIFE = 12.0` tours) ;
   - rareté IDF intra-session des identifiants ;
   - verdicts (`PASS`, `FAILED`, `Ran N tests ... OK`), blocages (`HTTP 402/403/429/503`, `PermissionError`, `quota_blocked`, …), questions ouvertes (`?`, `à trancher`, `faut-il`, …) et changement de sujet (`1 - Jaccard`) ;
   - **expiration** (`_detect_resolutions`) : un blocage résolu par un événement ultérieur partageant un identifiant (ou adjacent/lexical sans identifiant) descend de `1,0` à `0,20` et perd son statut impératif ; une question suivie d'une réponse opérateur descend de `0,85` à `0,15`.
5. **Formule d'utilité et sélection sans `%` fixe (`select_candidates`)** :
   - poids par défaut (`DEFAULT_WEIGHTS`) : `text = 0.35`, `structural = 0.50`, `reuse = 0.30`, `redundancy = 0.45` ;
   - filtre de bruit (`DEFAULT_NOISE_FLOOR = 0.12`, ignoré si `mandatory_tier is not None`, y compris `tier == 0`) ;
   - si toutes les phrases éligibles tiennent dans `budget_tokens` : **100 % sont conservées** (aucune coupure artificielle à `20 %`) ;
   - sinon : réserve impérative (`DEFAULT_MANDATORY_SHARE = 0.35` du budget) dans l'ordre `interdit (tier 0) → blocage actif (tier 1) → décision (tier 2)`, puis sélection gloutonne par densité marginale `(utility - 0.45 * min(0.35, Jaccard_max)) / estimated_tokens`, avec départage déterministe invariant par permutation, et **restitution dans l'ordre chronologique** (`seq`, `id`).

### 2.2 Faits déterministes & non-éviction `#407` ([handoff_tool_facts.py](../../reprise/handoff_tool_facts.py))

- `extract_tool_facts()` capture les verdicts de tests, événements Git/GitHub, timeouts et erreurs shell/build dans `role == 'tool'` (en ignorant les reçus `mcp__reprise_*` et les JSON purs d'arguments d'appel via `_is_pure_tool_call_args`).
- `extract_fallback_facts()` ajoute sur les tours `uncovered_seqs` les faits d'outils (plafonnés à `max_facts // 2`, anti-famine) plus les faits, consignes restrictives et arbitrages déterministes et candidats `#406` retenus (`mandatory` ou `utility >= 0.30`) (`_extract_verbatim_assistant_line`).
- `merge_with_non_eviction()` garantit **zéro éviction de fait LLM** : les faits LLM sont sélectionnés jusqu'au budget via `handoff_assistant_facts.select`, et le repli n'occupe que l'espace restant.
- `adaptive_budget()` ajuste `facts_share` entre `0.20` (`DEFAULT_FACTS_SHARE`) et `0.45` (`MAX_FACTS_SHARE`) selon la redondance lexicale moyenne, pour un plafond dérivé de `MODEL_PROFILES` (`default: 81000`, `asi1: 81000`, `claude-200k: 150000`, `gpt-128k: 96000`, `compact-32k: 24000`).

### 2.3 Extraction AFM local bornée `#405` ([handoff_assistant_facts.py](../../reprise/handoff_assistant_facts.py))

- Concurrence locale bornée par `_LOCAL_SLOTS = BoundedSemaphore(LOCAL_PARALLEL)` avec `LOCAL_PARALLEL = 2`, `LOCAL_CALL_TIMEOUT_S = 30`, `MAX_FAILURES = 3`.
- Option `local_narrow=True` : découpe courte `LOCAL_SHORT_MORCEAU_CHARS = 800`, schéma 2 classes (`fait | incertain`, `LOCAL_NARROW_SCHEMA`).
- Option `prefilter` : `'none'` (défaut de la fonction), `'hybrid'` (`handoff_prefilter`, passé par le superviseur depuis le 13/12) ou `'bm25_mmr'` ; sans effet sur PCC.
- Option `ranker` dans `select()` : `'spread'` (défaut conservé pour `model='pcc'`) (choix d'agent, à valider) ou `'density_quartiles'` (tri intra-tranche `#406` en opt-in local `#452`) ; `extract_instant_prefilter_facts()` / `build_checkpoint(..., instant_prefilter=True)` fournit le mode secours instantané sans appel LLM sous budget exact en caractères (`len(text) + 16`) (`#452`).
- Comptabilité explicite des pertes : `total_chunks`, `processed_chunks`, `skipped_chunks`, `unread_chunks`, `prefiltered_chunks`, `uncovered_seqs`, `incomplete`, `skipped_details` (raisons normalisées et masquées).

---

## 3. Invariants et règles de sécurité à préserver (choix d'agent, à valider)

1. **Aucune fuite train/eval** : tout nouvel exemple ou jeu synthétique ajouté dans `experiments/compaction-prefilter/` doit rester disjoint des ensembles d'évaluation (`zero_leakage = true`) (choix d'agent, à valider).
2. **Confidentialité stricte dans le dépôt** : aucune donnée issue de sessions réelles privées ne doit jamais être ajoutée dans `experiments/` ou `reprise/tests/` (choix d'agent, à valider).
3. **Masquage préalable obligatoire** : `secret_patterns.redact()` doit toujours s'exécuter avant extraction d'identifiants, scoring, journalisation `skipped_details` ou envoi IPC hors sandbox (choix d'agent, à valider).
4. **Provenance et non-éviction** : `detect_operator_reuse()` ne doit jamais attribuer un signal positif sur un écho d'identifiant déjà émis par l'opérateur, et `merge_with_non_eviction()` ne doit jamais évincer un fait LLM retenu (choix d'agent, à valider).
5. **Repli IPC `fail-open`** : tout capteur sémantique hors sandbox (`NLContextualEmbedding`, `sensor_ipc.py`) doit basculer sans exception sur `sensor_status = 'fallback_core'` (cœur `#406`) et rester désactivé par défaut tant que le rapport latence/gain ne justifie pas son activation (choix d'agent, à valider).
6. **Zéro appel PCC implicite** : les bancs automatisés locaux ne doivent jamais appeler `model='pcc'` ni `model='auto'` sans accord explicite de l'opérateur (décision opérateur 01/12, #324).

---

## 4. Procédure pas-à-pas pour reproduire et vérifier

Exécuter depuis la racine du dépôt :

```zsh
# 1. Tests unitaires rapides (production + bancs synthétiques, en sandbox)
PYTHONPATH=reprise:reprise/tests python3 -m unittest \
  test_handoff_prefilter \
  test_handoff_tool_facts \
  test_handoff_assistant_facts \
  test_doc_provenance -q

# 2. Banc d'ablation synthétique A..G (#406, sans modèle ni réseau, ~10 ms)
python3 experiments/compaction-prefilter/ablation_v2.py

# 3. Tests du pré-filtre et de la frontière IPC (#408)
# (sandbox OK pour test_prefilter.py ; exécution hors sandbox requise pour AF_UNIX dans test_sensor_ipc.py)
python3 -m unittest discover -s experiments/compaction-prefilter -p 'test_*.py' -q

# 4. Vérification de provenance documentaire (doit retourner « non sourcé : 0 »)
python3 reprise/reprise doc-provenance experiments/compaction-prefilter/README.md
python3 reprise/reprise doc-provenance docs/design/ORCHESTRATOR-ARCHITECTURE.md
```

Pour ré-exécuter le banc Vague 4 complet avec le binaire natif `Embedding.swift` (hors sandbox uniquement, compile sous `/tmp`) :

```zsh
python3 experiments/compaction-prefilter/bench_sensors_v4.py
```

---

## 5. Repères synthétiques attendus (référence `dev`)

Mesures de référence issues d'[ablation_v2.py](ablation_v2.py) (`S1..S4` → `S5..S8`, split temporel strict, sans appel LLM) :

| Bras | Rappel global | Blocages actifs | Questions ouvertes | Sessions courtes | Bruit | p95 (`ms`/phrase) |
|---|---:|---:|---:|---:|---:|---:|
| `A_fixed_20pct` (baseline 20 %) | `0,250` | `0,000` | `0,500` | `0,286` | `0,375` | `0,0023` |
| `B_text_only` (unigram seul) | `0,750` | `1,000` | `0,750` | `1,000` | `0,062` | `0,0007` |
| `C_structural_only` | `0,800` | `1,000` | `1,000` | `1,000` | `0,059` | `0,0634` |
| `D_hybrid_text_struct` | `0,800` | `1,000` | `1,000` | `1,000` | `0,059` | `0,0582` |
| `E_hybrid_plus_reuse` | `0,800` | `1,000` | `0,750` | `1,000` | `0,000` | `0,1516` |
| **`F_prefilter_v2_full`** (`#406`) | **`0,800`** | **`1,000`** | **`1,000`** | **`1,000`** | **`0,000`** | `0,1442` |
| `G_bm25_mmr_recency` | `0,600` | `0,333` | `1,000` | `1,000` | `0,294` | `0,1411` |

Et repères Vague 4 (`#408`, [REPORT-V4.md](REPORT-V4.md)) : sur le banc synthétique structuré, `NLContextualEmbedding` via IPC dégrade les questions ouvertes (`1,000 → 0,750`) avec un surcoût `p95` de `203,7×` (`414,647 ms` vs `2,036 ms`), mais remonte le rappel sur des paraphrases hors domaine pures (sans mots-clés regex) lorsqu'il est normalisé en Z-score intra-session (`0,167 → 0,833` seul, `0,500` hybride). Le cœur sandboxable `#406` + `#407` + `.maxEnt` reste donc le chemin nominal par défaut.
---

## 6. Repères sur corpus réel (banc à froid #335, 5 sessions, corpus #328)

Contrairement aux bancs synthétiques ci-dessus, ces chiffres viennent d'un banc sur sessions réelles (revue de compaction #328, question-témoin par session + 3 questions de contrôle ; durées incluent les appels `fm` locaux). Le pré-filtre `#406` complet (mode `pcc-full`) est le meilleur bras observé en qualité ; `--pcc-prefilter-share 0.25` (`pcc-share`) est le bras économique au prix d'une chute du contrôle.

| Bras | Questions (84) | Contrôle (15) | Appels | Durée |
|---|---:|---:|---:|---:|
| `pcc-full` (`#406` complet côté PCC) | `83` | `11` | `49` | `1389 s` |
| `local-hybrid-maxent` (local + `.maxEnt`) | `81` | `7` | `941` | `2415 s` |
| `local-hybrid` (pré-filtre local) | `81` | `7` | `753` | `2408 s` |
| `local-none` (sans pré-filtre local) | `80` | `5` | `611` | `2405 s` |
| `pcc-share` (pré-filtre 25 % côté PCC) | `79` | `5` | `14` | `663 s` |

Constats mesurés (14/12/2026) :
1. Les bras locaux prennent `~480 s` par session **même sans plafond de temps** : la limite est le volume réel, pas un cap artificiel.
2. `.maxEnt` fondu dans le pré-filtre local n'apporte rien sur corpus réel (`+0` question, `+0` contrôle) malgré `+25 %` d'appels.
3. `pcc-share 0.25` divise la durée par `2,1` et les appels PCC par `3,5`, mais la perte de contrôle est uniforme (`−6` points) : le pré-filtre à 25 % écarte des passages ciblés par les questions-témoins.
4. Limites statistiques (revue Meta AI du 14/12, request_key `bench-335-significance-review-20261214-a1`) : les écarts ne sont **pas significatifs** (Fisher p ≈ 0,21 sur les questions, p ≈ 0,066 sur le contrôle ; seulement 5 sessions, grader non aveugle, questions-témoins écrites en connaissant le filtre). Ces repères sont descriptifs ; pour conclure, prévoir ~24 sessions/groupe sur le contrôle et un jeu tenu-out écrit par un auteur indépendant.

## 7. Verdict Z-score `NLContextualEmbedding` (usage humain, à trancher)

Le capteur IPC Z-score (déjà implémenté et testé, [sensor_ipc.py](sensor_ipc.py) + [Embedding.swift](../../reprise/swift/Embedding.swift), commit `d3e7e7d` #314) est **validé uniquement hors chemin critique** (choix d'agent, à valider) :

- **Ce qu'il apporte** : retrouver des contenus formulés en paraphrase sans aucun marqueur regex ni mot-clé (`S9..S10`), où le cœur `#406` échoue (rappel `0,167`). En Z-score intra-session seul : rappel `0,833` (blocages `1,000`, questions ouvertes `1,000`, bruit `0,375`). Le cosinus brut est inutilisable (`0,000`, anisotropie des vecteurs).
- **Ce qu'il coûte** : `p95 ≈ 185 ms` par session (`~26 ms` par phrase, nouveau sous-processus `Embedding` par requête) contre `~1 ms` pour le cœur — ratio `~230×` (mesures REPORT-V4.md 11/12 et retest 14/12, décision opérateur 14/12, #335). Sortie hors sandbox (`XPC` + `AF_UNIX`), donc repli `fail-open` obligatoire sur `#406`.
- **Candidat d'usage pour #335** : capteur optionnel en marge du bras `pcc-share` (contrôle à `5/15`), pour re-ranker les passages écartés par le partage à 25 % — jamais en remplacement du cœur, derrière une socket privée `0700`/`0600` avec masquage préalable (`secret_patterns.redact()`) et repli immédiat (`fallback_core`) (choix d'agent, à valider).

Reproductibilité (hors sandbox, `~30 s` en tout) :

```zsh
python3 experiments/compaction-prefilter/bench_sensors_v4.py --json-out /tmp/bench-v4-retest.json
# verdict attendu : GO_OPTIONNEL_PARAPHRASE, delta_ood = +0.333, delta_v2 = 0.000
```

Mesures de retest du 14/12/2026 : verdict `GO_OPTIONNEL_PARAPHRASE` (`delta_ood = +0.333`, `delta_v2 = 0.000`, ratio p95 `231×` : `470,475 ms` vs `2,037 ms`) — cohérent avec [REPORT-V4.md](REPORT-V4.md) (11/12/2026, ratio `203,7×`). Tests unitaires du banc : `10/10 OK`.
