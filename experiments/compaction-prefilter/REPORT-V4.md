# Banc comparatif Vague 4 (#408) — Capteurs sémantiques hors sandbox via IPC

> [!IMPORTANT]
> **Verdict Go / No-Go (#408) :**
> - **NO-GO sur le chemin critique / par défaut** : l'ajout de `NLContextualEmbedding` via IPC n'améliore pas le rappel de compaction sur le banc structuré v2 (`0,800` → `0,800`, `delta = 0,000`), fait régresser le rappel des questions ouvertes (`1,000` → `0,750`), égale sans dépasser `.maxEnt` sur les 31 intentions `#400` (`28/31 = 0,903`), et multiplie la latence `p95` par **`203,7×`** (`414,647 ms` contre `2,036 ms` par session, et `12,138 ms` contre `0,124 ms` par prompt d'intention).
> - **GO uniquement en capteur optionnel asynchrone / fail-open (`GO_OPTIONNEL_PARAPHRASE`)** : sur des paraphrases hors domaine dépourvues de tout marqueur structurel ou mot-clé regex (`S9..S10`), la normalisation **Z-score intra-session** (`ipc_nlemb_zscore`) porte le rappel global de `0,167` à `0,833` (et le mélange hybride à `0,500`, `delta = +0,333`), alors que le cosinus brut reste inutilisable à `0,000` (anisotropie confirmée). Toute activation future devra impérativement rester hors chemin critique, en normalisation Z-score, derrière une socket Unix privée `0700`/`0600` avec masquage préalable des secrets et repli immédiat sur `#406` (choix d'agent, à valider).

## 1. Protocole et reproductibilité

- **Adaptateur IPC** : [sensor_ipc.py](sensor_ipc.py) (stdlib pure, protocole JSON-newline sur socket Unix privée `0700`/`0600`, borne `MAX_BATCH = 64`, `MAX_TEXT_CHARS = 4096`, masquage `secret_patterns.redact()` avant envoi IPC, repli fail-open `sensor_status = 'fallback_core'`).
- **Tests unitaires** : [test_sensor_ipc.py](test_sensor_ipc.py) (`10` tests au total dans `experiments/compaction-prefilter`, dont `4` propres au module IPC et `6` dans [test_prefilter.py](test_prefilter.py)).
- **Script de mesure** : [bench_sensors_v4.py](bench_sensors_v4.py), compilant dans `/tmp/reprise-embedding-bench` les helpers natifs [Embedding.swift](../../reprise/swift/Embedding.swift) (`0,832 s`) et [coreml_filter.swift](../neurosymbolic/coreml_filter.swift) (`1,295 s`), avec assertion stricte de non-fuite (`zero_leakage = true`) sur tous les jeux.
- **Environnement mesuré** : macOS 27.2.0 (`arm64`), 11 décembre 2026 :
  - exécution 1 dans `sandbox-exec` (Seatbelt) ;
  - exécution 2 hors sandbox (`NLContextualEmbedding` actif via `NLXPCEmbeddingServerClient`, sans cache démon inter-processus entre appels au binaire `Embedding`).

## 2. Volet A — Compaction (`#406` v2 `S5..S8` et paraphrases hors domaine `S9..S10`)

### 2.1 Jeu v2 temporel (`S5..S8`)

| Bras | Rappel global | Blocages actifs | Questions ouvertes | Impératifs | Bruit | p50 (ms/sess.) | p95 (ms/sess.) | Statut capteur |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| **`core_406_hybrid`** (sandbox `#406`) | **0,800** | **1,000** | **1,000** | **0,750** | **0,000** | **1,441** | **2,036** | `core_sandbox` |
| `ipc_nlemb_raw_cos` (cosinus brut) | 0,500 | 0,333 | 0,750 | 0,500 | 0,412 | 270,020 | 413,807 | `ok` |
| `ipc_nlemb_zscore` (Z-score seul) | 0,500 | 0,333 | 0,500 | 0,500 | 0,412 | 270,017 | 413,803 | `ok` |
| `hybrid_406_plus_ipc_zscore` | 0,800 | **1,000** | 0,750 | 0,750 | 0,000 | 272,006 | 414,647 | `ok` |

Constat : sur des sessions de code contenant identifiants, verdicts et questions explicites, `#406` seul égale ou surpasse l'ajout de `NLContextualEmbedding` sur toutes les métriques de qualité (`1,000` vs `0,750` sur les questions ouvertes) tout en restant **`203,7×`** plus rapide à `p95`.

### 2.2 Paraphrases hors domaine sans marqueurs regex (`S9..S10`)

| Bras | Rappel global | Blocages actifs | Questions ouvertes | Impératifs | Bruit | p50 (ms/sess.) | p95 (ms/sess.) | Statut capteur |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `core_406_hybrid` (sandbox `#406`) | 0,167 | 0,000 | 0,000 | 0,500 | 0,667 | **1,241** | **1,363** | `core_sandbox` |
| `ipc_nlemb_raw_cos` (cosinus brut) | 0,000 | 0,000 | 0,000 | 0,000 | 1,000 | 189,333 | 195,034 | `ok` |
| **`ipc_nlemb_zscore`** (Z-score seul) | **0,833** | **1,000** | **1,000** | 0,500 | **0,375** | 189,328 | 195,029 | `ok` |
| `hybrid_406_plus_ipc_zscore` | 0,500 | **1,000** | 0,000 | 0,500 | 0,625 | 190,383 | 196,108 | `ok` |

Constat :
1. Le cosinus brut `NLContextualEmbedding` échoue totalement (`0,000`, `1,000` bruit), confirmant la forte anisotropie des vecteurs déjà observée dans `private_search.py`.
2. Une fois centré par Z-score intra-session (`ipc_nlemb_zscore`), `NLContextualEmbedding` retrouve efficacement les paraphrases sans mots-clés (`0,833` global, `1,000` sur blocages et questions ouvertes), au prix d'environ `190–270 ms` par lot lorsqu'un nouveau sous-processus `Embedding` est invoqué par requête.

## 3. Volet B — Classification d'intentions (`#400`, 96 train → 31 prompts non vus)

| Approche | Exactitude | `bench_v2` | `adversarial` | `paraphrase` | `checkpoint` | Train / Modèle | Latence médiane | Sandbox |
|---|---:|---|---|---|---|---|---|---|
| **`CreateML .maxEnt`** | **28/31 (0,903)** | **9/10** | **8/8** | 8/10 | **3/3** | `0,042 s` / `7,9 Ko` | **0,124 ms** méd. (`0,682 ms` max) | **Oui** (`rc=0`) |
| `NLContextualEmbedding` centroïde (IPC) | **28/31 (0,903)** | 8/10 | **8/8** | **9/10** | **3/3** | 96 vecteurs (dim 512) | 12,138 ms / prompt (moy. sur 31 : `376,276 ms`) | **Non** (XPC + `AF_UNIX`) |
| `NLContextualEmbedding` 3-NN (IPC) | 27/31 (0,871) | 8/10 | 7/8 | **9/10** | **3/3** | 96 vecteurs (dim 512) | 12,138 ms / prompt (moy. sur 31) | **Non** |

Constat : `NLContextualEmbedding` améliore légèrement les paraphrases (`9/10` vs `8/10`) mais perd un cas sur `bench_v2` (`8/10` vs `9/10`), pour une exactitude identique à `.maxEnt` (`28/31`) et une latence ~`98×` supérieure par prompt.

## 4. Volet C — Comportement en sandbox Seatbelt, `.customEmbedding` et MLX

1. **Comportement réel dans `sandbox-exec`** :
   - La compilation Swift échoue sur le cache de modules Clang (`Swift-*.swiftmodule: Operation not permitted`), et la connexion `AF_UNIX` vers un socket de test `/tmp/rep_*` échoue par `PermissionError` (`ipc_error:PermissionError`).
   - `SensorClient` bascule immédiatement en `sensor_status = 'fallback_core'` sans lever d'exception, et `core_406_hybrid` s'exécute intégralement en `1,171 ms` (`S5..S8`).
   - L'accès sandbox à une socket nominativement placée sous `~/.reprise/run/` dépend du profil Seatbelt effectif retenu par l'opérateur (règle `AGENTS.md`).
2. **État `MLX` et `.customEmbedding`** :
   - `mlx_installed: false`, `mlx_lm_installed: false` dans l'environnement Python courant (aucun paquet installé hors stdlib pour ce banc).
   - `MLTextClassifier.ModelAlgorithmType.customEmbedding(URL)` exige une table de plongements statiques externe pré-chargée et reste donc écarté tant qu'un artefact linguistique français audité n'est pas justifié.
