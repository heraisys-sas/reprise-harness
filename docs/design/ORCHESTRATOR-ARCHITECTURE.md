# Architecture de l'orchestrateur neuro-symbolique local de Reprise

> [!IMPORTANT]
> **Statut : tests de validation en cours (`production_qualified = false`).**
> Ce document décrit l'architecture de référence arrêtée sur `dev` (`#405`–`#407`, `#409` intégrés ; Vague 4 `#408` évaluée) et la branche de capitalisation [#400](https://github.com/heraisys-sas/reprise-harness/issues/400) (`f1f3d2a`). Le banc comparatif [#352](https://github.com/heraisys-sas/reprise-harness/issues/352) reste ouvert, le moteur de politique en production ([policy_shadow.py](../../reprise/policy_shadow.py)) opère uniquement en mode ombre (`REPRISE_POLICY_SHADOW`), l'exécution complète du cœur Reprise sous profil `sandbox-exec` et la généralisation sur sessions réelles sont en cours de validation, et aucune délégation autonome de production n'est activée (décision opérateur 30/11, #325).

## 1. Principe directeur et vue d'ensemble

Conformément au principe posé dans [HYPERVISOR-DETERMINISM.md](HYPERVISOR-DETERMINISM.md), Reprise confie au déterminisme tout ce qui concerne la politique, l'état, les gardes de sécurité, la mémoire vérifiée et la restitution des verdicts ; les modèles locaux assurent exclusivement l'extraction structurée, le classement borné et l'étiquetage sémantique.

```mermaid
flowchart TD
    U["Entree operateur + contexte borne"] --> L1["Couche 1 : Pre-filtre natif sandboxable (NLTagger + CoreML .maxEnt)"]
    U --> L2["Couche 2 : Extraction structuree AFM local (/usr/bin/fm --schema --greedy, FoundationExplain)"]
    L1 -->|"Score maxEnt >= 0,75 et marge >= 0,30"| ARB["Arbitrage deterministe CoreMLFilter + normalize_goal"]
    L2 -->|"Goal JSON schema sans historique brut"| ARB
    L3["Couche 3 : Checkpoint #335 + Recherche hybride (handoff_checkpoint, BM25 + RRF)"] -->|"checkpoint_facts (lecture seule)"| L4
    ARB --> L4["Couche 4 : Moteur Datalog + SQLite mode=ro (policy_engine, policy_facts, routing.dl)"]
    L4 -->|"Verdict + proof_tree + gabarit deterministe"| L5["Couche 5 : Delegation durable MCP, quotas et relais (#381, #334, #395)"]
```

L'architecture se décompose en **cinq couches** distinctes et une séparation nette entre un **cœur sandboxable** (pré-filtre lexical/.maxEnt, moteur Datalog, lectures SQLite, compaction déterministe) et une **frontière XPC/réseau étroite** (inférence AFM, `NLContextualEmbedding`, relais Terminal PCC, connecteurs GitHub et harness externes) (choix d'agent, à valider).

| Couche | Rôle | Briques principales | Exécution sous `sandbox-exec` | Statut |
|---|---|---|---|---|
| 1. Pré-filtre & lexique | Filtrer les noms génériques, tagger POS/lemmes, scorer l'intention en < 1 ms | [coreml_filter.swift](../../experiments/neurosymbolic/coreml_filter.swift), [facts.py](../../experiments/neurosymbolic/facts.py), [chain.py](../../experiments/neurosymbolic/chain.py) | **Oui** (`train` + `predict` pour `.maxEnt` et `NLTagger`) | Prototype #400 (`28/31` seul ; `29/29` couplé) |
| 2. Extraction bornée AFM | Extraire but/sujets/faits classés via schéma JSON `--greedy` sans historique brut | `/usr/bin/fm`, [goal.schema.json](../../experiments/neurosymbolic/goal.schema.json), [FoundationExplain.swift](../../reprise/swift/FoundationExplain.swift), [handoff_turn_rank.py](../../reprise/handoff_turn_rank.py), [handoff_assistant_facts.py](../../reprise/handoff_assistant_facts.py), [thread_subject.py](../../reprise/thread_subject.py) | **Non** (XPC `TGOnDeviceInferenceProviderService`) ; `--supervision-contract` oui | Mixte : #385/#392/#393 sur `dev` ; prototype #400 en validation |
| 3. Mémoire compactée & recherche | Conserver verbatim tours opérateur + reçus, extraire faits vérifiés, rechercher | [handoff_checkpoint.py](../../reprise/handoff_checkpoint.py), [private_search.py](../../reprise/private_search.py), [Embedding.swift](../../reprise/swift/Embedding.swift) | **Partiel** (`handoff_checkpoint` et BM25 oui ; `Embedding` non, XPC Code 4099) | En production sur `dev` ; pont Datalog `R15` en prototype (#400) |
| 4. Décision symbolique | Évaluer règles stratifiées R01–R15 avec arbre de preuve JSON et limites bornées | [policy_engine.py](../../reprise/policy_engine.py), [policy_facts.py](../../reprise/policy_facts.py), [policy_shadow.py](../../reprise/policy_shadow.py), [routing.dl](../../reprise/policy/routing.dl), [policy.dl](../../experiments/neurosymbolic/policy.dl) | **Oui** (`mode=ro`, `PRAGMA query_only = ON`, stdlib) | En mode ombre sur `dev` (#325) ; `R15` en prototype |
| 5. Délégation durable & surfaces | Persister les reçus, appliquer les quotas, exposer MCP, relais PCC et App Intents | [delegation_store.py](../../reprise/delegation_store.py), [expert_mcp.py](../../reprise/expert_mcp.py), [expert_router.py](../../reprise/expert_router.py), [terminal_relay.py](../../reprise/terminal_relay.py), [Intents.swift](../../reprise/swift/Intents.swift) | **Non** (sockets, SQLite RW, relais Terminal, réseau) | Production `dev` ; #381 et #395 actifs |

---

## 2. Détail des briques et des outils de mise au point

### 2.1 Couche 1 — Pré-filtre lexical et classifieur natif (`CreateML` + `NaturalLanguage`)

Le pré-filtre natif résout un échec précis du modèle AFM 3B : sur des formulations courtes ou centrées sur le mot « reçu » (par exemple le tour 3 de `multi_turn_plan_continuity` : « Relis le reçu exact et donne le compte rendu final. »), AFM seul confond `plan_status` et `summarize_note`.

#### Outils de mise au point
- **Binaire Swift natif** ([coreml_filter.swift](../../experiments/neurosymbolic/coreml_filter.swift)) : compile et exécute `MLTextClassifier` (`CreateML`), `NLModel` (`CoreML` / `NaturalLanguage`) et `NLTagger` (`.lexicalClass`, `.nameType`, `.lemma` via `extractNLTags`).
- **Jeu d'entraînement synthétique** ([intent_train.json](../../experiments/neurosymbolic/intent_train.json)) : **96 phrases françaises** réparties équitablement sur 6 classes (`request_plan`, `plan_status`, `stop_follow`, `summarize_note`, `take_issue`, `other` — 16 phrases par classe), utilisant des noms de projets et d'entités entièrement distincts des cas d'évaluation.
- **Banc comparatif hors-ligne** ([eval_coreml_filter.py](../../experiments/neurosymbolic/eval_coreml_filter.py)) : vérifie par assertion (`assert_zero_leakage`) une **fuite nulle (`zero_leakage: true`)** entre les 96 phrases d'entraînement et les **31 prompts non vus** (`10` banc v2, `8` adversariaux, `10` paraphrases, `3` checkpoint) puis compare les trois algorithmes de `MLTextClassifier`.

#### Mesures comparatives sur macOS 27.2.1 (31 prompts non vus, 5 variantes `MLTextClassifier`)

Toutes les variantes intégrées de `CreateML.MLTextClassifier` ont été compilées sans avertissement dans [coreml_filter.swift](../../experiments/neurosymbolic/coreml_filter.swift) (`language: .french`) et mesurées dans une même exécution de [eval_coreml_filter.py](../../experiments/neurosymbolic/eval_coreml_filter.py) avec simulation de double avis sur les traces AFM réelles (`covered: 31`) :

| Algorithme (`MLTextClassifier`) | Précision seul | Double avis AFM (`0,75`/`0,30`) | Banc v2 | Adverses | Paraphrases | Checkpoint | Train | Taille | Latence méd. / max |
|---|---|---|---|---|---|---|---|---|---|
| **`.maxEnt`** (`maxent`) | 28/31 (90,3 %) | **31/31** | 9/10 | **8/8** | 8/10 | **3/3** | **0,031 s** | **7,9 Ko** | **0,111 ms** / 0,666 ms |
| **`.crf`** (`crf`) | **29/31 (93,5 %)** | 29/31 | 9/10 | **8/8** | **9/10** | **3/3** | 0,084 s | 458,7 Ko | 0,298 ms / 3,254 ms |
| `.transferLearning(.elmoEmbedding)` (`elmo`) | 25/31 (80,6 %) | 30/31 | 8/10 | 6/8 | 8/10 | **3/3** | 10,978 s | 1 453,8 Ko | 7,602 ms / 11,180 ms |
| `.transferLearning(.staticEmbedding)` (`static`) | 24/31 (77,4 %) | 28/31 | 6/10 | 7/8 | 8/10 | **3/3** | 8,233 s | 1 113,8 Ko | 0,306 ms / 0,908 ms |
| `.transferLearning(.bertEmbedding)` (`bert`) | 24/31 (77,4 %) | 26/31 | 7/10 | 6/8 | **9/10** | 2/3 | 12,520 s | 1 325,9 Ko | 15,343 ms / 57,735 ms |

Points techniques mesurés sur la calibration et le choix de `.maxEnt` pour le double avis :
- **`.maxEnt` est le seul à atteindre `31/31` en double avis** : ses 3 erreurs ont toutes une **confiance faible** et une **marge faible** (`conf = 0,2013 / margin = 0,0063` ; `0,3084 / 0,0101` ; `0,3614 / 0,1385`), si bien que `CoreMLFilter` les ignore toutes et corrige uniquement l'erreur d'AFM (`B10`).
- **`.crf` est meilleur isolément (`29/31`) mais non calibré** : en sortie `NLModel`, ses probabilités sont quasi binaires (`top1 = 1,0`, `top2 = 0,0`, marge `1,0`) y compris sur ses 2 erreurs (`B01` et `P09`), ce qui écrase deux bonnes extractions d'AFM (`29/31` en double avis).
- **`.staticEmbedding`, `.elmoEmbedding` et `.bertEmbedding` sont surconfiants sur leurs erreurs** : jusqu'à `0,9960` (`P07`) / `0,9927` (`B04`) pour `.staticEmbedding`, `0,8021` (`B01`) pour `.elmoEmbedding` et `0,9647` (`B09`) pour `.bertEmbedding`.
- **`NLTagger`** (`extractNLTags` dans [coreml_filter.swift](../../experiments/neurosymbolic/coreml_filter.swift)) obtient **`5/5` TP (`0` FP)** sur les noms communs cibles (`harness`, `modele`, `agent`, `route`), mais seulement **`4/17` TP (`13` FN, `0` FP depuis les noms communs)** sur les noms propres techniques (`atlas`, `borealis`, `ironclaw`, `codex`, `mistral`). Il est donc utilisé comme appui morpho-syntaxique (noms communs/lemmes), complété par la liste lexicale `GENERIC_BACKEND_NOUNS` et la garde d'ancrage de [facts.py](../../experiments/neurosymbolic/facts.py) qui conserve les noms de backends explicites inconnus (ex. `mistral`) pour que `R01` reste fail-closed.

#### Arbitrage `CoreMLFilter`
Dans [chain.py](../../experiments/neurosymbolic/chain.py), `CoreMLFilter` maintient AFM comme extracteur par défaut et ne corrige `intent` vers `.maxEnt` que lorsque `coreml_intent != afm_intent`, **`conf >= 0,75`** et **`margin >= 0,30`** (choix d'agent, à valider). Sur le banc live complet (29 scénarios, 4 désaccords uniques observés) :
- 3 erreurs de `.maxEnt` à faible confiance sont ignorées (`overridden: false`) ;
- l'unique erreur d'AFM (« Relis le reçu exact et donne le compte rendu final. ») est corrigée vers `plan_status` (`conf = 0,8821`, `margin = 0,8506`, `0,121 ms`, `overridden: true`).

---

### 2.2 Couche 2 — Extraction structurée bornée par AFM local

Sur macOS 27.2.1 (`FoundationModels 2.1.14`), le modèle local `system` (« AFM 3 Core Advanced ») présente des bornes dures mesurées directement :
- **Fenêtre de contexte** : mesurée par bissection sur `/usr/bin/fm` à **`8 111` tokens acceptés / `8 146` tokens rejetés** (`context size ~ 8 192` tokens, cadrage inclus), avec possibilité de refus anticipé par les *guardrails* sur des entrées longues ou répétitives ([RESULTS.md](../../tools/probes/foundation-models-smoke/RESULTS.md)).
- **Quotas** : `fm quota-usage` retourne `Not applicable` pour `system` (zéro quota local). Seul `pcc` est soumis à quota (~140 requêtes / 24 h) et n'est utilisable qu'avec l'accord de l'opérateur et depuis le Terminal (décision opérateur D06 01/12, #324 ; [terminal_relay.py](../../reprise/terminal_relay.py)).
- **Catalogue local (`modelcatalogd`)** : aucun modèle caché de chat, de planification ou de code n'est téléchargé localement (`UAF.IF.Planner` et `UAF.FM.CodeLM` figurent dans les métadonnées `UAFAssetSubscriptions.db` sans actif local exploitable). Les intégrations Apple documentées hors `fm` portent sur les **App Intents** ([Intents.swift](../../reprise/swift/Intents.swift), #314 / #395).

#### Modes d'usage validés sur AFM
1. **Schéma JSON strict + décodage glouton (`--schema --greedy`)** : utilisé dans le prototype ([chain.py](../../experiments/neurosymbolic/chain.py) + [goal.schema.json](../../experiments/neurosymbolic/goal.schema.json)) et en production Swift via `@Generable` (`AnalysisProposal`, `ThreadSubject`) dans [FoundationExplain.swift](../../reprise/swift/FoundationExplain.swift) (garde de durée propre `Darwin._exit(124)` jusqu'à 120 s).
2. **Micro-questions ciblées sur `dev`** :
   - [handoff_turn_rank.py](../../reprise/handoff_turn_rank.py) (`#385`) : classe un tour opérateur au-delà du budget du checkpoint sans jamais reformuler le texte verbatim (`system` uniquement, sémaphore `PARALLEL = 2`, cache SHA-256 LRU `CACHE_MAX = 2048`, arrêt après `MAX_FAILURES = 3`, filtrage des acquittements courts `ACKS` — décisions opérateur 07/12 et 08/12, #385).
   - [handoff_assistant_facts.py](../../reprise/handoff_assistant_facts.py) (`#335` lot 4) : extrait des faits côté assistant (`LOCAL_MORCEAU_CHARS = 2000` en local vs `MORCEAU_CHARS = 24000` sur PCC (6 600 au spike), `LOCAL_CALL_TIMEOUT_S = 30`, `LOCAL_TIME_S = 480`, décision opérateur 08/12, #335), puis vérifie mécaniquement que chaque `statement` est une sous-chaîne exacte de l'extrait source.
   - [thread_subject.py](../../reprise/thread_subject.py) (`#393`) : génère des sujets explicites (≤ 60 caractères, `DEADLINE_SECONDS = 20`, cascade `FoundationExplain` → extractif → titre source).

#### Contraintes empiriques découvertes sur AFM 3B
- **Exemples nominatifs dans les consignes** : mentionner des noms d'exemple de backends dans `GOAL_INSTRUCTIONS` pousse AFM 3B à les halluciner comme `named_backend` ; leur suppression (`723f57c`) élimine ces faux refus `R01`.
- **Contraintes négatives** : ajouter `(jamais un reçu)` dans la définition de `summarize_note` crée un biais d'attraction lexicale sur le mot « reçu » et fait régresser `CP02` de `3/3` à `2/3` ; ces formulations négatives ont été retirées avant `723f57c`.
- **Aucune reformulation libre de verdict** : laisser AFM reformuler les réponses du moteur Datalog fait chuter le score sur le banc v2 de **`6/8` à `2/8`** en effaçant les marqueurs attendus par l'oracle (« incertain », « réconcilier », identifiants de règles) ([REPORT.md](../../experiments/neurosymbolic/REPORT.md)).
- **Boucles de décodage et blocage service** : des boucles `--greedy` sont observées sur certains extraits (atténuées par `LOCAL_CALL_TIMEOUT_S = 30` et découpage de moitié dans `handoff_assistant_facts.py`), ainsi que de rares blocages du fournisseur XPC local `TGOnDeviceInferenceProviderService` / d'un `fm serve` orphelin nécessitant réinitialisation.

---

### 2.3 Couche 3 — Mémoire compactée (`#335`) et recherche hybride (`#314`)

#### Checkpoint de compaction et passage (`handoff_checkpoint.py`)
Dans [handoff_checkpoint.py](../../reprise/handoff_checkpoint.py), Reprise maintient un checkpoint structuré (`<reprise-checkpoint v=1|2>`) déterministe, indépendant du harness :
- masquage des secrets (`secret_patterns.py`) avant toute extraction ;
- conservation verbatim des tours `operator` et des reçus `mcp__reprise*`, séparation des `consigne du demandeur` (`origin=harness:*`) et du texte collé ;
- registre des identifiants par expressions régulières (sans modèle).

Le prototype (#400) ajoute dans [facts.py](../../experiments/neurosymbolic/facts.py) la fonction `checkpoint_facts(checkpoint_text)` qui charge `handoff_checkpoint` en lecture seule via `importlib.util` (en ajoutant `reprise/` à `sys.path`) et projette quatre types de faits Datalog sans injecter le checkpoint brut dans le prompt AFM :
- `prior_key(K)` depuis le registre de clés de requête ;
- `cp_receipt_status(K, Status)` (`running`, `completed`, `indeterminate`, etc.) ;
- `cp_quota_blocked(B, T)` ;
- `cp_fact(Kind, Statement)` pour `<assistant-facts>`, enregistré comme fait non autoritaire qu'aucune règle de permission ou de consentement de `policy.dl` n'utilise (protection anti *Compaction Laundering*, seuls les identifiants et reçus faisant foi dans `R15`).

#### Recherche hybride BM25 + `NLContextualEmbedding` + RRF
Pour la recherche mémoire locale (`⌘F` et `reprise near`), [private_search.py](../../reprise/private_search.py) s'appuie sur le binaire [Embedding.swift](../../reprise/swift/Embedding.swift) (`NLContextualEmbedding(script: .latin)`, vecteurs de dimension `512`, `max_tokens = 256`, découpage par recouvrement de 32 tokens jusqu'à 32 morceaux).
- Sur le banc hors-ligne [search-eval](../../tools/eval/search-eval/README.md) (60 titres d'issues réels, macOS 27.2.1), la fusion hybride RRF (`RRF_K = 60`, `SEMANTIC_Z = 1.5`, `SEMANTIC_WEIGHT = 0.5`, `SEMANTIC_DEPTH = 5`, `SEMANTIC_MIN_CORPUS = 5`) atteint **`0,875` recall@3** et **`0,938` MRR** sur le jeu `main` (contre `0,646` avant refonte, `0,812` pour BM25 seul, et `0,667` pour le contextuel seul).
- En revanche, comme l'indiquent les commentaires de `private_search.py` et `search-eval`, les cosinus bruts de `NLContextualEmbedding` sont fortement **anisotropes (`~0,85–0,95`)** pour tout couple de textes : il ne convient donc pas seul comme routeur d'intention et reste cantonné au rappel hybride mémoire avec seuil relatif en Z-score.

---

### 2.4 Couche 4 — Moteur de politique déterministe (Datalog + SQLite vs MeTTa)

#### Implémentation de production (mode ombre `#325`)
Le moteur de politique de `dev` comprend :
- [policy_engine.py](../../reprise/policy_engine.py) : moteur Datalog pure stdlib sans dépendance externe, avec vérification statique de sûreté et de stratification de la négation, erreurs typées (`PolicyError`, `PolicyLimitExceeded`), bornes d'exécution (`DEFAULT_MAX_FACTS = 20000`, `DEFAULT_MAX_ITERATIONS = 2000`, `DEFAULT_MAX_SECONDS = 0.5`, `MAX_PROOF_NODES = 400`), et export d'un `proof_tree` JSON incluant la provenance documentaire (`%@ Rxx ...`).
- [policy_facts.py](../../reprise/policy_facts.py) : collecte de faits **strictement en lecture seule** (`connect_ro` via URI SQLite `?mode=ro` et `PRAGMA query_only = ON`) sur `backend_registry.BACKENDS`, `experts-manifest.json`, `expert.sqlite` (`route_admissibility`, `route_refusals`, `routing_events`, `delegation_requests`) et `gh-work.sqlite` (`work_issues`, `CLAIM_STATES`).
- [routing.dl](../../reprise/policy/routing.dl) : règles `R01`–`R14` et seuil de confiance `C01` ([route_confidence.py](../../reprise/route_confidence.py)) ; le prototype [policy.dl](../../experiments/neurosymbolic/policy.dl) y ajoute `R15` pour projeter `cp_uncertain` et `cp_quota_blocked` issus des checkpoints `#335`.
- [policy_shadow.py](../../reprise/policy_shadow.py) : observe `explicit_admission`, `chain_candidates` et `substitute_for_target` après la décision réelle, calcule le verdict Datalog (`ENGINE_MAX_SECONDS = 0.2`) et journalise en `policy-shadow.jsonl` (mode `0600`, borné, sans prompt ni chemin ni `thread_id`), ainsi que les règles candidates issues de [rule_proposals.py](../../reprise/rule_proposals.py).

#### Pourquoi Datalog + SQLite plutôt que MeTTa (`#325`, `#328`)
L'évaluation comparative documentée dans [experiments/neurosymbolic/REPORT.md](../../experiments/neurosymbolic/REPORT.md) et [experiments/metta-memory/REPORT.md](../../experiments/metta-memory/REPORT.md) tranche nettement :
- **Équivalence fonctionnelle** : `0` divergence sur `58` décisions du spike `#325` (`33` pas gold + `25` pas AFM) et sur `10` cas mémoire `#328` (`5` sessions × 2 bras + `5` cas de dérive).
- **Latence** : médiane `0,7 ms` pour Datalog contre `31–32 ms` pour MeTTa sur `#325` (~45× plus rapide), et ≤ `2 ms` (SQL/Python) contre `28–180 ms` par session pour MeTTa sur `#328` (soit 15× à 90× plus lent).
- **Stabilité & empaquetage** : `hyperon 0.2.9` ne dispose d'aucune wheel `cp313` pour le CPython 3.13.16 embarqué de Reprise et a déclenché une panique Rust non rattrapable autour de ~730 atomes sur une session réelle (#328). Datalog + SQLite en mode `ro` reste en pure bibliothèque standard et fournit nativement l'arbre de preuve et la vérification de stratification.

---

### 2.5 Progression mesurée sur le banc coordinateur v2 et extensions (`#400`)

Les mesures ci-dessous proviennent des exécutions enregistrées dans [experiments/neurosymbolic/REPORT.md](../../experiments/neurosymbolic/REPORT.md) et de l'évaluation du prototype (#400) sur macOS 27.2.1 (`afm system`, `--greedy`, sans PCC) :

| Configuration | Banc v2 | Adverses | Paraphrases | Checkpoint (#335) | Déterminisme / Conditions | Latence |
|---|---|---|---|---|---|---|
| AFM seul (`fm serve` loopback, oracle inchangé) | `0/8` × 3 | — | — | — | 3 exécutions identiques (`REPORT.md`) | 0,7–2,1 s / scénario |
| Spike initial AFM → Datalog (`9d83fe8`) | `6/8` | `6/8` | — | — | 3 exécutions identiques (`REPORT.md`) | AFM 1,46 s + 0,7 ms |
| AFM → Datalog → reformulation AFM (`9d83fe8`) | `2/8` | `6/8` | — | — | 1 exécution (`REPORT.md`) | +0,85 s |
| Buts gold → Datalog + `checkpoint_facts` + `R15` (`f1f3d2a`) | **`8/8`** | **`8/8`** | **`10/10`** | **`3/3`** | Déterministe (`run_bench.py --goals gold --paraphrases`) | 0,02 s total |
| AFM → Datalog sans noms exemples (`723f57c`) | `7/8` | **`8/8`** | **`10/10`** | **`3/3`** | 3 exécutions identiques (échec unique : tour 3 « Relis le reçu… ») | AFM méd. 1,518 s ; Datalog méd. 0,755 ms |
| **AFM + CoreML `.maxEnt` (`0,75`/`0,30`) → Datalog (`f1f3d2a`)** | **`8/8`** | **`8/8`** | **`10/10`** | **`3/3`** | **1 exécution live complète (`29/29`)** ; répétabilité multi-runs encore à confirmer | Wall 27,99 s ; AFM méd. 1,524 s ; CoreML 0,10–0,71 ms ; Datalog méd. 0,71 ms |

---

## 3. Matrice de compatibilité Sandbox (`sandbox-exec`) et confinement de Reprise

L'un des principaux apports architecturaux vérifiés durant cette étude est la compatibilité directe de la chaîne **pré-filtre + moteur Datalog** avec un profil Seatbelt (`sandbox-exec`) sans accès réseau, sans Metal/IOKit GPU (`deny iokit-open`) et sans services XPC `com.apple.NaturalLanguage.*` / `com.apple.generative*`. Les résultats ci-dessous ont été vérifiés empiriquement sous `sandbox-exec` sur macOS 27.2.1 :

| Composant / Opération | Exécution en sandbox (`sandbox-exec`) | Observation exacte en sandbox | Architecture de confinement induite (choix d'agent, à valider) |
|---|---|---|---|
| **CreateML `.maxEnt` (`train` + `predict`)** | **OK (`rc=0`)** | Entraînement 0,031 s et inférence 0,111–0,812 ms réussissent sans Metal ni XPC (`7,9 Ko`) | Peut vivre à l'intérieur du processus ou profil sandboxé de Reprise |
| **CreateML `.crf` (`train` + `predict`)** | **OK (`rc=0`)** | Entraînement 0,084 s (`Finished CRF training in 0.03 seconds`) et inférence 3,04 ms réussissent sans Metal ni XPC (`458,7 Ko`) ; probabilités `1.0/0.0` | Compatible sandbox, utile en classifieur autonome ; moins adapté que `.maxEnt` au double avis pondéré par seuil |
| **`NLTagger` (`.lexicalClass`, `.nameType`, `.lemma`)** | **OK (`rc=0`)** | Tokenisation et étiquetage complets sans erreur XPC | Peut vivre dans le cœur sandboxé de Reprise |
| **Moteur Datalog (`policy_engine.py`, `datalog.py`) + `routing.dl`/`policy.dl`** | **OK (`rc=0`)** | Pur Python stdlib, bornes `max_seconds`/`max_facts`, < 1 ms | Peut vivre dans le cœur sandboxé de Reprise |
| **Collecte `policy_facts.py` + `handoff_checkpoint.py` + `doc_provenance.py`** | **OK (`rc=0`)** | SQLite `URI ?mode=ro`, `PRAGMA query_only = ON`, stdlib pure | Cœur lecture/compaction sandboxable |
| **Recherche BM25 (`private_search.py` sans binaire `Embedding`)** | **OK (`rc=0`)** | Calcul purement lexical ; repli propre si `Embedding` renvoie `null` | Fonctionne en mode dégradé sans XPC dans le sandbox |
| **CreateML `.staticEmbedding` et `.elmoEmbedding` (`train`)** | **Échec (`rc=-6`)** | `NSInternalInconsistencyException: Could not find metal device` (GPU Metal bloqué par Seatbelt) | Entraînement hors sandbox uniquement |
| **CreateML `.staticEmbedding` et `.elmoEmbedding` (`predict`)** | **OK (`rc=0`)** | Modèle pré-entraîné prédit en sandbox (`static`: 1,03 ms, `0,7409` ; `elmo`: 8,07 ms, `0,8736`), mais 1,1–1,45 Mo et surconfiance observée | Inférence possible en sandbox après entraînement externe, mais inférieure à `.maxEnt` en double avis |
| **CreateML `.bertEmbedding` (`train` et `predict`)** | **Échec en sandbox** | `train` plante (`rc=-6`, `Could not find metal device`) ; `predict` retourne `rc=0` mais `hypotheses: {}` (`label: "other"`, XPC `NLXPCEmbeddingServerClient` bloqué) | À exclure d'un cœur sandboxé |
| **Binaire `Embedding` (`NLContextualEmbedding`)** | **Échec en sandbox** | Erreur `NLXPCEmbeddingServerClient` (`Code=4099`), retourne `[{"chunks":null}]` | Doit rester derrière un adaptateur IPC dédié hors sandbox (choix d'agent, à valider) |
| **`/usr/bin/fm` & `FoundationExplain` (inférence AFM)** | **Échec en sandbox** (`--supervision-contract` OK) | Nécessite XPC vers `TGOnDeviceInferenceProviderService` (compilation `@Generable` nécessite aussi `swift-plugin-server` hors sandbox) | Doit être isolé derrière un adaptateur étroit hors sandbox sans écriture dépôt (choix d'agent, à valider) |
| **Relais PCC `#334`, `gh` / Git réseau / verrous `.git`** | **Échec en sandbox** | Pas de réseau, Terminal hors sandbox requis pour PCC, verrous `.git/*.lock` refusés selon profil | Couche d'exécution externe auditée séparée du cœur décisionnel (choix d'agent, à valider) |

**Conséquence pour le confinement de Reprise** : en isolant le **cœur décisionnel et de pré-filtrage** (`CreateML .maxEnt`, `NLTagger`, `handoff_checkpoint`, `handoff_prefilter`, `handoff_tool_facts`, `policy_facts` en lecture seule, `policy_engine` Datalog, gabarits de sortie) dans un profil `sandbox-exec` sans réseau ni GPU, la surface exposée hors sandbox se réduit à des adaptateurs étroits, sans état de politique et soumis au reçu durable (`delegation_store`, `expert_mcp`) (choix d'agent, à valider).

### 3.2 Frontière IPC cœur confiné / capteurs sémantiques hors sandbox (#408)

L'issue [#408](https://github.com/heraisys-sas/reprise-harness/issues/408) formalise la séparation entre le **cœur sandboxable** (déterministe, stdlib + `CreateML .maxEnt`) et d'éventuels **capteurs sémantiques hors sandbox** (`NLContextualEmbedding`, futurs capteurs `CoreML`/ANE ou `MLX`) via l'adaptateur [sensor_ipc.py](../../experiments/compaction-prefilter/sensor_ipc.py) :

1. **Canal unique et permissions strictes** : tout capteur hors sandbox doit s'exposer exclusivement derrière une socket Unix locale privée sous `~/.reprise/run/` (dossier `0700`, socket `0600`, chemin vérifié par [runtime_paths.py](../../reprise/runtime_paths.py) < 104 octets) (choix d'agent, à valider).
2. **Confidentialité et isolation d'état** : `SensorClient` doit toujours appliquer `secret_patterns.redact()` avant envoi IPC et borner taille et durée (`MAX_BATCH = 64`, `MAX_TEXT_CHARS = 4096`, `timeout_s = 1.5`) ; le serveur capteur ne doit conserver aucun état de politique ni accéder en écriture aux bases SQLite de Reprise (choix d'agent, à valider).
3. **Repli immédiat sans perte (`fail-open`)** : toute indisponibilité (`socket` absente, `PermissionError` Seatbelt, timeout, erreur XPC `Code=4099`) doit renvoyer `sensor_status = 'fallback_core'` sans exception et rabattre le calcul sur le cœur `#406` / `.maxEnt` (choix d'agent, à valider). Dans `sandbox-exec`, il a été vérifié que :
   - dans `bench_sensors_v4.py`, la compilation Swift échoue (`Operation not permitted` sur le cache Clang) et les bras IPC basculent via `socket_unavailable:FileNotFoundError` vers `#406` (`1,108–1,291 ms` p50, `core_406_hybrid` à `1,171 ms` p50) ;
   - dans `test_sensor_ipc.py` sous sandbox, la connexion `AF_UNIX` vers un chemin temporaire non autorisé (`/tmp/rep_ipc_*`) lève `ipc_error:PermissionError` et déclenche ce même repli `fallback_core`.

#### Mesures comparatives Vague 4 (`#408`, macOS 27.2.0, 11/12/2026 — [REPORT-V4.md](../../experiments/compaction-prefilter/REPORT-V4.md))

| Volet et configuration | Rappel / Exactitude | Bruit | Latence mesurée | Décision `#408` |
|---|---|---:|---|---|
| Compaction `#406` (`S5..S8`, `core_406_hybrid`, sandbox) | **0,800** (`1,0` blocages, **`1,0`** questions) | **0,000** | **`1,441 ms` p50 / `2,036 ms` p95** | Retenu par défaut |
| Compaction + `NLContextualEmbedding` Z-score (`S5..S8`, IPC) | `0,800` (`1,0` blocages, `0,750` questions) | `0,000` | `272,006 ms` p50 / `414,647 ms` p95 (**203,7×**) | **NO-GO** en chemin actif |
| Paraphrases hors domaine sans mots-clés (`S9..S10`, `#406` seul) | `0,167` (`0,0` blocages / questions) | `0,667` | `1,241 ms` p50 / `1,363 ms` p95 | Référence |
| Paraphrases hors domaine (`NLContextualEmbedding` cosinus brut IPC) | `0,000` | `1,000` | `189,333 ms` p50 / `195,034 ms` p95 | Rejeté (anisotropie) |
| Paraphrases hors domaine (`NLContextualEmbedding` Z-score IPC / hybride) | **`0,833`** Z-score seul / `0,500` hybride | `0,375` / `0,625` | `~189–196 ms` | **GO optionnel** (Z-score fail-open uniquement) |
| Intentions `#400` (31 non vus) — `.maxEnt` sandboxé | **28/31 (`0,903`)** (`7,9 Ko`, train `0,042 s`) | — | **`0,124 ms` méd. / `0,682 ms` max** | Retenu par défaut |
| Intentions `#400` (31 non vus) — `NLContextualEmbedding` centroïde / 3-NN | `28/31` (`0,903`) / `27/31` (`0,871`) | — | `12,138 ms` / prompt (~`98×`) | **NO-GO** |

Verdict arrêté pour [#408](https://github.com/heraisys-sas/reprise-harness/issues/408) : les modules de production `reprise/` ([handoff_prefilter.py](../../reprise/handoff_prefilter.py), [handoff_tool_facts.py](../../reprise/handoff_tool_facts.py), [handoff_assistant_facts.py](../../reprise/handoff_assistant_facts.py)) doivent rester intégralement **sandboxables et sans capteur IPC actif par défaut** tant qu'un démon persistant en mémoire et un gain mesuré sur corpus réel `#352` n'auront pas inversé ce bilan latence/rappel (choix d'agent, à valider). (`mlx` et `mlx_lm` sont absents de l'environnement Python courant ; `.customEmbedding` exige une table statique externe non évaluée.)

---

## 4. Spécialisation locale et pipeline de données d'entraînement (`pcc_free: true`)

### 4.1 Limites de LoRA sur AFM (`Foundation Models Adapter Training Toolkit`)

L'entraînement d'un adaptateur LoRA directement sur AFM n'est pas retenu pour la spécialisation courante :
- la boîte à outils `26.x` d'Apple arrive en fin de compatibilité face à macOS 27+ et Apple n'accepte plus de nouvelles demandes d'*Adapter Entitlement* ;
- chaque mise à jour mineure du modèle de base OS invalide les adaptateurs compilés.

### 4.2 Chaîne active d'entraînement local (`pcc_free: true`)

À la place d'un LoRA AFM, le prototype (#400) fournit un export JSONL local dans [run_bench.py](../../experiments/neurosymbolic/run_bench.py) (`--export-jsonl`) :
- Chaque exemple exporté porte le marqueur explicite **`"pcc_free": true`** (calculé uniquement sur `fm system` local + `CreateML` local + Datalog).
- Une exécution complète du banc génère **`55` enregistrements JSONL** (`bench_v2: 25`, `paraphrase: 15`, `adversarial: 12`, `checkpoint: 3`).
- Ces traces servent immédiatement à enrichir et ré-entraîner en **0,031 s** le classifieur natif `CreateML .maxEnt` (contrôlé par `assert_zero_leakage` dans [eval_coreml_filter.py](../../experiments/neurosymbolic/eval_coreml_filter.py)), et préparent un éventuel **fine-tuning LoRA open-weight 3B–4B sous MLX** sans dépendance à PCC (100 % local, hors quota).

---

## 5. Validation en cours, limites connues et prochaines étapes

> [!WARNING]
> **Ce document décrit une architecture dont les tests de validation sont en cours.** Aucun indicateur de mise en production n'est levé à ce stade (`production_qualified = false`).

Limites vérifiées et chantiers ouverts :
1. **Banc comparatif [#352](https://github.com/heraisys-sas/reprise-harness/issues/352)** : le protocole comparatif reste ouvert ; le mode ombre ([policy_shadow.py](../../reprise/policy_shadow.py)) mesure les écarts réels dans `policy-shadow.jsonl` sans modifier les décisions.
2. **Répétabilité et généralisation du double contrôle AFM + CoreML** : le score **`29/29`** (`8/8` v2, `8/8` adverses, `10/10` paraphrases, `3/3` checkpoint) repose sur **1 exécution live complète** de la chaîne couplée (`f1f3d2a`) après `3` exécutions identiques de la chaîne AFM sans CoreML (`723f57c`) ; des répétitions multi-runs, des paraphrases supplémentaires hors domaine et l'évaluation de sessions DSH complètes restent à mener.
3. **APIs `CreateML` vérifiées sur les 5 variantes** : toutes les variantes intégrées de `MLTextClassifier` (`.maxEnt`, `.crf`, `.staticEmbedding`, `.elmoEmbedding`, `.bertEmbedding`) ont été évaluées dans [coreml_filter.swift](../../experiments/neurosymbolic/coreml_filter.swift) sans avertissement de dépréciation (`elmo` sélectionné sur macOS 14+ ; seul l'alias CLI `dynamic` conserve un fallback `#available`). La variante `.customEmbedding(URL)` avec plongements externes reste non explorée.
4. **Intégrations sur `dev`** : compaction et pré-filtrage (`#405` PR `#410`, `#406` PR `#412`, `#407` PR `#413` ; le code est fusionné, mais seule la concurrence AFM bornée de `#405` est active : le pré-filtre et le repli restent des options de bibliothèque que le serveur de compaction ne transmet pas — [contrat, « État du code »](../contracts/HANDOFF-CHECKPOINT-CONTRACT.md)), pont Meta AI v3 (`#409` PR `#414`), banc IPC Vague 4 (`#408` PR `#435`), guide autonome de reproduction 100 % synthétique ([experiments/compaction-prefilter/README.md](../../experiments/compaction-prefilter/README.md), `#448`), banc des routes externes `#381`, pont App Intents `#395` et définition d'un profil `sandbox-exec` dédié au cœur Reprise lorsque le passage du mode ombre vers une boucle supervisée sera arbitré par l'opérateur.
