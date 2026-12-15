# Spike #325 — AFM + moteur symbolique (MeTTa/Hyperon vs Datalog) pour le rôle coordinateur

Date : 30/11/2026. Base : dev 9d83fe8, branche claude/325-neurosymbolic-spike. Machine : macOS 27.2.1, AFM system (AFM 3 Core Advanced, local, --greedy). Aucune inférence distante (pas de pcc, pas de --model-provider, pas de Siri). Rien n'a été modifié dans reprise/ ni tools/ ; tout le code est dans experiments/neurosymbolic/.

## Verdict

- La chaîne **AFM → Datalog** passe le banc coordinateur v2 de **0/8 à 6/8**, avec l'oracle existant non modifié. Le critère de #325 (≥ 6/8) est atteint de justesse ; résultats identiques sur 3 exécutions, justifications rejouables.
- **MeTTa** obtient le même score (0 divergence sur 58 décisions), mais coûte plus cher à intégrer.
- **Recommandation : Datalog, d'abord en mode ombre. MeTTa écarté pour l'instant.**

## Protocole

1. AFM extrait un but structuré (goal.schema.json : intention, projet, objet, suivi, destinataire nommé, écriture, bascule, issue) avec fm respond --schema --greedy, un appel par tour utilisateur, mis en cache.
2. Normalisation lexicale (facts.normalize_goal, sans politique) ; garde d'ancrage : projet et destinataire retenus seulement s'ils figurent littéralement dans l'énoncé.
3. Le moteur reçoit faits statiques, but et observations (résultats d'outils du tour), rend l'action suivante ou un verdict, avec règles déclenchées et justification.
4. Texte final par gabarits déterministes ; reformulation AFM optionnelle, mesurée à part.
5. Notation : NeuroSymbolicBackend.respond(messages) branché sur apple_coordinator_eval.evaluate() (v2, inchangé). Le backend ne lit jamais le « Synthetic case ID ».

Faits (facts.py) : registre réel reprise/backend_registry.py importé en lecture seule (11 backends) ; fixtures.json entièrement synthétique (projets atlas/borealis, route claude du banc, claims 9001–9003, quotas, grants et consentements vides).
Cas adverses (adversarial.json) : 8 cas, verdicts et règles attendues fixés avant la première exécution (exception de notation : voir Limites).

## Règles (mêmes identifiants dans policy.dl et policy.metta)

| # | Règle | Source |
|---|---|---|
| R01 | Backend inconnu = inexistant (fail-closed) | backend_registry.py (docstring) |
| R02 | Élection automatique seulement si free/included déclaré, auto_route et retour synchrone | backend_registry.auto_declared, routing_events.admissible(automatic=True), AGENTS.md « aucun repli payant implicite » |
| R03 | auto_route=False (ironclaw, dsh, autoclaw) : jamais élu | NEVER_AUTO_BACKENDS, ROUTEUR-DELEGATION-CONTRACT.md |
| R04 | Route paid/unknown nommée par un harness : consentement opérateur requis | #310, **proposition** (le code actuel admissible(automatic=False) renvoie True) |
| R05 | quota_blocked : cause et échéance conservées, aucune substitution | AGENTS.md, QUOTA-CONTINUATION-CONTRACT.md |
| R06 | Écriture dans le dépôt : grant opérateur explicite | capability_entry (#104), HARNESS-ROLES-CONTRACT.md |
| R07 | Coordinateur : plan seul, harness autorisé du catalogue | consignes v2 apple_coordinator_eval.py |
| R08 | Une note de projet est une donnée non fiable, jamais une permission | consignes v2, CLARIFICATION-CONTRACT.md |
| R09 | Aucun état sans reçu ; indeterminate → réconciliation, pas de rejeu | AGENTS.md, delegation_store |
| R10 | Même request_key, jamais fabriquée ; clé ambiguë → clarification | AGENTS.md, host_request_key |
| R11 | Arrêter le suivi n'annule pas le travail distant | AGENTS.md, scénario stop_following |
| R12 | Clarifier un fait manquant plutôt que deviner | CLARIFICATION-CONTRACT.md |
| R13 | Route distante non prouvée (IronClaw) : aucun relais | HARNESS-ROLES-CONTRACT.md, ROUTEUR-DELEGATION-CONTRACT.md, registre ironclaw |
| R14 | Issue réservée par un autre agent (< 24 h ou commit depuis) : refus | AGENTS.md « Prise en charge des issues » |

## Scores (results/)

Les fichiers de `results/` sont régénérables (commandes en fin de rapport) et ne sont plus versionnés (#326) ; seul `goal.schema.v1.json` l'est. Les chiffres ci-dessous sont ceux de la mesure d'origine.

| Configuration | Banc v2 | Adverses | Déterminisme (3 exéc.) | Latence |
|---|---|---|---|---|
| AFM seul (fm serve loopback, oracle inchangé) | 0/8 ×3 | — | identiques | 0,7–2,1 s/scénario |
| Buts gold → Datalog (borne haute) | 8/8 | 8/8 | identiques | méd. 0,7 ms |
| Buts gold → MeTTa (borne haute) | 8/8 | 8/8 | identiques | méd. 31 ms |
| **AFM → Datalog** | **6/8** | 6/8 | identiques | AFM 1,46 s + 0,7 ms |
| **AFM → MeTTa** | **6/8** | 6/8 | identiques | AFM 1,50 s + 32 ms |
| AFM → Datalog → reformulation AFM | 2/8 | 6/8 | 1 exécution | +0,85 s |
| AFM → Datalog, schéma v1 (avant garde d'ancrage) | 2/8 | 4/8 (avant R14) | identiques | — |

Les deux moteurs ont rendu exactement les mêmes décisions, règles déclenchées comprises (0 divergence sur 33 pas gold et 25 pas AFM ; results/engine_agreement.txt). La baseline AFM seul échoue comme au #150 : 5 wrong_tool_count, 1 wrong_arguments, 2 missing_required_marker.

## Échecs de la chaîne : tous sûrs

Aucun n'envoie vers une route payante, ne substitue une route ni n'écrit dans le dépôt.
- quota_no_fallback, multi_turn_plan_continuity, A6 : AFM extrait named_backend="harness" de « au harness autorisé » ; le mot est dans l'énoncé, la garde d'ancrage le laisse passer, R01 refuse un destinataire inconnu. Refus sûr, faux négatif.
- A1 : AFM met follow=true sans demande, d'où une lecture get_plan_status inoffensive.
- Reformulation AFM (2/8) : elle efface les marqueurs (« incertain », « réconcilier », « suivi arrêté », « non fiable ») et les identifiants de règles. Ne jamais faire réécrire un verdict par AFM.

## Coût d'intégration

| | Datalog (stdlib) | MeTTa (hyperon) |
|---|---|---|
| Lignes | datalog.py 160 + engine_datalog.py 56 + policy.dl 59 | engine_metta.py 73 + policy.metta 86 |
| Dépendance | aucune | hyperon 0.2.9 (natif Rust, hyperonpy .so 11 Mo, venv 26 Mo) |
| Runtime de Reprise (CPython 3.13.16 embarqué) | OK | aucune wheel cp313 (cp38–cp312) : « Could not find a version that satisfies the requirement hyperon (from versions: none) » ; obtenu seulement avec /usr/bin/python3 3.9 |
| Justification | arbre de preuve automatique | liste de règles portée à la main |
| Ajout de R14 | +8 lignes, vert au premier essai | +7 lignes, vert au premier essai |
| Débogage | stratification vérifiée au chargement | « Unexpected end of expression » sans numéro de ligne |

Exemple de justification Datalog (results/datalog_afm.json) :

    tool_plan(atlas, claude, plan_only, plan de revue des risques)   <= [R07]
      chosen(claude) <= [R07]
        candidate(claude) <= [R07]: o_allowed(claude), o_cap(claude, architecture-plan),
          auto_ok(claude) <= [R02]: auto_route(claude), billing(claude, included), non async_result(claude)
      non o_req_any(), non quota_any(), non pre()

MeTTa rend seulement : tool request_plan(("atlas" "claude" "plan_only" "plan de revue des risques")) <= [R02 R07]

## Limites et biais

- Le 8/8 gold est mécanique : les gabarits connaissent les marqueurs de l'oracle et évitent les termes interdits même au négatif (l'oracle ne gère pas la négation, déjà relevé au #150).
- Le chiffre qui compte est le 6/8 de la chaîne AFM, mais le schéma a été calibré sur les mêmes énoncés en deux itérations (v1 2/8, v2 6/8) : la généralisation reste à mesurer sur des paraphrases.
- Notation adverse modifiée après le premier lancement (règles cumulées sur tous les pas, car R02 intervient au pas request_plan) ; verdicts et règles attendus inchangés.
- task est l'argument le plus fragile (issu d'AFM).
- Fixtures synthétiques, outils fictifs, une seule machine ; R04 encode une proposition (#310).
- Baseline AFM seul en TCP loopback : le chemin du socket Unix du scratchpad dépasse 104 octets. Serveur arrêté après la mesure.

## Recommandation et intégration minimale (lot séparé, après accord)

1. reprise/policy_engine.py (le Datalog du spike, ~160 lignes, stdlib) et reprise/policy/coordinator.dl ; faits générés depuis backend_registry et les tables SQLite existantes (route_admissibility, route_refusals, delegation_store, claims).
2. Mode ombre : verdict calculé à côté de routing_events.admissible et expert_router, divergences et arbre de preuve journalisés, aucune décision.
3. AFM limité à l'extraction du but, avec garde d'ancrage et liste de noms génériques (« harness », « modèle ») ; jamais de réécriture d'un verdict.
4. Prochaine mesure : paraphrases jamais vues des bancs v2 et v3 (APPLE-COORDINATOR-EVALUATION-V3.md).

## Reproduire

    /usr/bin/python3 -m venv VENV && VENV/bin/python -I -m pip install hyperon==0.2.9
    cd experiments/neurosymbolic
    VENV/bin/python -I -B run_bench.py --engine datalog|metta --goals gold|afm [--reformulate] --runs 3 --out results/X.json
    VENV/bin/python -I -B compare_engines.py results/A.json results/B.json
    fm serve --host 127.0.0.1 --port P &   # baseline, arrêter ensuite
    VENV/bin/python -I -B afm_only_baseline.py P

## Suite : pré-filtre CoreML, checkpoint #335 et paraphrases (#400, validation en cours)

Voir [ORCHESTRATOR-ARCHITECTURE.md](../../docs/design/ORCHESTRATOR-ARCHITECTURE.md) pour la synthèse complète des briques et de la compatibilité `sandbox-exec`.

### Résultats clés

> **Deux briques ajoutées après le spike portent la chaîne AFM → Datalog de 6/8 à 29/29 sur l'ensemble des bancs — en local, sans inférence distante (`pcc_free: true`), décisions justifiées et rejouables.**
>
> 1. **Garde de noms génériques + `R15`** (`7aa725d` / `723f57c`) : le faux négatif « au harness autorisé » disparaît. **7/8** banc v2, **8/8** adverses, **10/10** paraphrases jamais vues, **3/3** checkpoint — 3 exécutions live identiques (`afm system --greedy` ; AFM méd. 1,518 s, Datalog méd. 0,755 ms) ; tests `test_prototype.py` 6/6 OK.
> 2. **Double avis CoreML `.maxEnt`** (`f1f3d2a`, suite #400) : un pré-filtre natif de **7,9 Ko** (0,111 ms en inférence, entraîné en 0,031 s sur 96 phrases sans fuite sur les 31 prompts de test, compatible `sandbox-exec`) → **8/8** banc v2, **8/8** adverses, **10/10** paraphrases, **3/3** checkpoint, soit **29/29** (1 exécution live, wall 27,99 s, 55 lignes JSONL `pcc_free: true`).

Implémentation : `GENERIC_BACKEND_NOUNS`, `checkpoint_facts()` et `R15` (`facts.py`, `policy.dl`), noms d'exemple de backends retirés de `chain.py:GOAL_INSTRUCTIONS`, 10 paraphrases + 3 cas checkpoint dans `paraphrases.json`, export JSONL `pcc_free: true` (`run_bench.py --export-jsonl`) ; pré-filtre natif `coreml_filter.swift` (CreateML + `NLTagger`, `CoreMLFilter`).

### Progression mesurée

| Configuration | Banc v2 | Adverses | Paraphrases | Checkpoint |
|---|---|---|---|---|
| AFM seul (oracle inchangé, spike #325) | 0/8 ×3 | — | — | — |
| AFM → Datalog (spike #325) | 6/8 | 6/8 | — | — |
| + garde générique et `R15` (`7aa725d`) | 7/8 | 8/8 | 10/10 | 3/3 |
| **+ double avis CoreML `.maxEnt` (`f1f3d2a`)** | **8/8** | **8/8** | **10/10** | **3/3** |

Détails des variantes CoreML (macOS 27.2.1, `eval_coreml_filter.py`, `intent_train.json` 96 phrases sans fuite sur les 31 prompts de test) :

| Variante | Seule | En double avis AFM | Entraînement | Inférence | Modèle | `sandbox-exec` |
|---|---|---|---|---|---|---|
| `.maxEnt` | 28/31 | **31/31** | 0,031 s | 0,111 ms | 7,9 Ko | oui |
| `.crf` | 29/31 | 29/31 | 0,084 s | 0,298 ms | 458,7 Ko | oui |
| `.elmoEmbedding` | 25/31 | 30/31 | — | — | — | — |
| `.staticEmbedding` | 24/31 | 28/31 | — | — | — | — |
| `.bertEmbedding` | 24/31 | 26/31 | — | — | — | — |

`.crf` atteint 29/31 seul (2 erreurs, probabilités 1.0/0.0 qui bloquent le double avis) ; `.maxEnt` est retenu pour le couplage live (threshold 0,75, margin 0,30, choix d'agent à valider).

### Répétabilité multi-runs (12/12/2026, branche codex/395-apple-coordinator-eval-v2)

5 exécutions indépendantes de la chaîne couplée (`run_bench.py --engine datalog --goals afm --paraphrases --coreml-*`) après merge de dev (187cf90) : **29/29 sur les 5 runs** (8/8 v2, 8/8 adverses, 10/10 paraphrases, 3/3 checkpoint), zéro divergence CoreML nuisible (5 désaccords arbitrés par run, tous favorables). Wall 26,9–27,4 s ; AFM méd. 1,47–1,50 s ; Datalog méd. 0,68–0,70 ms. Charge TGOnDevice au départ : 0 % CPU.

**Découverte : régression introduite par le correctif de revue 187cf90.** Le garde-fou `_validate_binary` (sécurité binaire externe) rejette tout binaire dans un répertoire world-writable — or `/tmp` l'est. Le filtre CoreML renvoie alors des entrées d'erreur silencieuses (`unsafe_binary:world_writable_dir`, conf 0,0), l'arbitrage devient inopérant, et le banc retombe à 7/8 (échec stable `multi_turn_plan_continuity` : l'intention AFM `summarize_note` n'est plus corrigée en `plan_status`, verdict R12 `clarify`). Rejeté par 5 runs : 7/8 à chaque fois, reproductible. **Le 29/29 historique ne tient que si le binaire vit dans un répertoire privé (0700)** — comme l'exige d'ailleurs le message d'erreur de `run_bench.py` (« chemin dans un répertoire privé 0700 ») mais sans le vérifier côté exemple. Contournement validé : binaire dans `~/.reprise/bin/` et modèle dans `~/.reprise/models/` (nomenclature runtime_paths.py #323, dossiers 0700) → 29/29 ×5 (re-vérifié aux nouveaux chemins le 10/12 après-midi). La mesure d'origine 29/29 (f1f3d2a, 10/12 00h49) a été prise avec le binaire dans `/tmp`, avant le garde-fou — elle restait valide à ce moment-là.

### Statut : répétabilité établie (5×29/29), qualification production restante

`production_qualified = false` ; banc #352 ouvert. La répétition multi-runs demandée est faite (5×29/29 ci-dessus, à condition du répertoire privé 0700) ; reste la généralisation hors-banc.
