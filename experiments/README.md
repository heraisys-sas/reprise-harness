# Expériences

Ce dossier rassemble les études exploratoires de Reprise : spikes, bancs et prototypes qui précèdent une décision de conception. Chaque expérience y laisse son code, ses jeux d'entrée synthétiques, ses schémas et un compte rendu (`REPORT.md`) qui permettent de la rejouer.

Une expérience n'est pas une fonctionnalité de l'application. Ce qui a été retenu a été réécrit dans `reprise/` et décrit dans `docs/contracts/` ; ce sont ces documents qui font foi sur le comportement réel. Les chiffres des rapports décrivent l'état du code au moment de la mesure, à la date et au commit qu'ils citent.

## Les expériences en un coup d'œil

| Dossier | Issue | Date | Question posée | Conclusion | Devenir |
|---|---|---|---|---|---|
| [`neurosymbolic/`](neurosymbolic/REPORT.md) | #325 | 30/11/2026 | Un moteur symbolique (Datalog ou MeTTa) branché derrière Apple Foundation Models peut-il tenir le rôle de coordinateur ? | Datalog fait passer le banc coordinateur v2 de 0/8 à 6/8. MeTTa obtient le même score mais coûte plus cher à intégrer : il est écarté. | Moteur de politique livré **en mode ombre** : [`POLICY-ENGINE-CONTRACT`](../docs/contracts/POLICY-ENGINE-CONTRACT.md). Suite (pré-filtre CoreML, paraphrases) suivie par #400, validation en cours. |
| [`metta-memory/`](metta-memory/REPORT.md) | #328 | 30/11/2026 | Comment compacter une session DeepSeek Harness sans perdre ce qui sert à reprendre le travail ? MeTTa aide-t-il ? | La compaction native de DSH ne restitue que 37 % des réponses de rappel. Tours de l'opérateur verbatim + registre d'identifiants : 98 %. MeTTa n'apporte aucun gain. | A donné naissance au **checkpoint déterministe** (#335) : [`HANDOFF-CHECKPOINT-CONTRACT`](../docs/contracts/HANDOFF-CHECKPOINT-CONTRACT.md). |
| [`compaction-prefilter/`](compaction-prefilter/README.md) | #402, #405–#408, #452 | 10–11/12/2026 | Peut-on accélérer l'extraction des faits du checkpoint (classeur CreateML, pré-filtre déterministe, capteurs sémantiques) sans perte ? | Le pré-filtre hybride #406 est retenu sur le banc synthétique ; les embeddings `NLContextualEmbedding` via IPC sont refusés sur le chemin critique (latence × 200, pas de gain). | Modules dans `reprise/`, **activés** par le superviseur depuis le 13/12, sauf `local_narrow` (voir plus bas). |
| [`compaction-bench/`](compaction-bench/PROTOCOL.md) | #352 | v3, 08/12/2026 | Le checkpoint de Reprise fait-il mieux que la compaction native de DSH sur la **réussite de la tâche** ? | Aucune mesure : le protocole est une proposition, pas encore gelée. | En attente des décisions de l'opérateur listées au §11 du protocole. |
| [`mcp-inverse/`](mcp-inverse/README.md) | #685 | 23/12/2026 | Relayer un outil MCP tiers par Reprise donne-t-il une trace plus utile que les journaux existants ? | Relais fiable et sans fuite, mais gain d'observabilité presque nul, en simulation comme en vraie session. | [Rapport](mcp-inverse/REPORT.md) ; suite : ACP ([spec](../docs/specs/MCP-INVERSE.md)). |
| [`acp/`](acp/README.md) | #688 | 23/12/2026 | Un seul client ACP peut-il piloter plusieurs agents locaux, voir toutes leurs actions, en refuser, les arrêter et les reprendre ? | Oui pour Claude Code et Codex, en vraie session sur Mac. | [Rapport](acp/REPORT.md) ; suite à choisir par l'opérateur ([spec](../docs/specs/ACP.md)). |

## Ce que contient chaque dossier

### `neurosymbolic/` — moteur de règles pour le coordinateur (#325)

AFM extrait de chaque demande un « but » structuré (`goal.schema.json`) ; un moteur de règles en déduit l'action suivante, avec la règle déclenchée et sa justification.

- Moteurs : `datalog.py` et `engine_datalog.py` (stdlib), `engine_metta.py` (hyperon) ; mêmes règles R01–R15 dans `policy.dl` et `policy.metta`.
- Faits et jeux : `facts.py` (registre réel des backends en lecture seule), `fixtures.json` (projets fictifs), `gold_goals.json`, `adversarial.json`, `paraphrases.json`.
- Mesures : `run_bench.py`, `compare_engines.py`, `afm_only_baseline.py` ; suite CoreML : `coreml_filter.swift`, `eval_coreml_filter.py`, `intent_train.json`.
- Tests : `python3 -I -B test_prototype.py` depuis le dossier (sans AFM ni hyperon).
- Rejouer le banc : section « Reproduire » du [rapport](neurosymbolic/REPORT.md). Il faut `fm` (Apple Intelligence) et, pour MeTTa seulement, un venv `/usr/bin/python3` avec `hyperon==0.2.9` : il n'existe pas de wheel pour le Python 3.13 embarqué de Reprise.
- Les sorties vont dans `results/`, ignoré par Git, sauf `results/goal.schema.v1.json`.

### `metta-memory/` — spike de compaction de contexte (#328)

Mesure ce que la compaction native de DeepSeek Harness conserve, puis compare plusieurs contextes de reprise sur 5 sessions réelles et 84 questions de rappel.

- Corpus : `dsh_corpus.py` lit les journaux DSH en lecture seule et les découpe en unités. **Le corpus, les questions et les caches ne sont pas dans le dépôt** : seules les métriques agrégées figurent dans le rapport.
- Extraction et règles : `extract.py`, `ledger.py` (registre d'identifiants par regex), `memory_rules.py`, `memory.metta`, `memory_pilot.metta`, `microq.py`.
- Évaluation : `run_eval.py`, `score_heldout.py`, `aggregate.py`, `recall_grid.py` ; dérive des règles : `run_drift.py`, `drift_cases.json` (synthétiques) ; parité MeTTa/Python : `test_pilot_parity.py`.
- PCC : `run_extract_pcc.sh` / `.zsh`, à lancer depuis Terminal.
- Rejouer : section « Reproduire (corpus hors dépôt) » du [rapport](metta-memory/REPORT.md). Sans le corpus privé, seuls `run_drift.py` et `test_pilot_parity.py` tournent.

### `compaction-prefilter/` — accélérer l'extraction des faits (#402 à #408, #452)

Bancs **100 % synthétiques** : aucune donnée de session réelle, aucun appel distant.

- `bench_compaction.py`, `deterministic_facts.py` et les jeux `turn_*.json` / `chunk_*.json` : classeur CreateML `.maxEnt` et « passe 0 » déterministe (#402, [REPORT.md](compaction-prefilter/REPORT.md)).
- `ablation_v2.py` : ablation des variantes A à G du pré-filtre (#406), en quelques millisecondes, sans modèle.
- `bench_sensors_v4.py`, `sensor_ipc.py` : capteurs sémantiques hors sandbox via une socket privée (#408, [REPORT-V4.md](compaction-prefilter/REPORT-V4.md)).
- Le [README du dossier](compaction-prefilter/README.md) est un guide de reproduction détaillé, écrit pour un agent sans contexte.

Contrôle rapide, sans Apple Intelligence :

```sh
python3 -m unittest discover -s experiments/compaction-prefilter -p 'test_*.py' -q
python3 experiments/compaction-prefilter/ablation_v2.py
```

`test_sensor_ipc.py` ouvre une socket Unix : sous la sandbox des agents, lancer cette partie hors sandbox.

### `compaction-bench/` — banc comparatif de compaction (#352)

Un seul fichier, [`PROTOCOL.md`](compaction-bench/PROTOCOL.md) : le protocole pré-enregistré (v3) d'une étude pilote qui opposera la compaction native de DSH (résumeur asi1) au checkpoint `reprise-checkpoint`. Le protocole n'est pas gelé ; aucun script ni résultat n'existe encore. Le §11 liste les décisions attendues de l'opérateur avant le gel.

## Ce qui est passé en production

| Résultat d'expérience | Code de production | Activé dans l'application ? | Référence |
|---|---|---|---|
| Moteur Datalog (#325) | `reprise/policy_engine.py`, `reprise/policy/routing.dl` | Oui, **en mode ombre** : il calcule et journalise, il ne décide rien | [POLICY-ENGINE-CONTRACT](../docs/contracts/POLICY-ENGINE-CONTRACT.md) |
| Checkpoint déterministe (#328 → #335) | `reprise/handoff_checkpoint.py`, `handoff_readers.py`, `handoff_service.py` | Oui : outil MCP `reprise_handoff_checkpoint` | [HANDOFF-CHECKPOINT-CONTRACT](../docs/contracts/HANDOFF-CHECKPOINT-CONTRACT.md) |
| Compaction DSH par pseudo-modèle (#335 lots 3–4, #385) | `reprise/checkpoint_completions.py`, `handoff_assistant_facts.py`, `handoff_turn_rank.py` | Oui : le superviseur de services lance le serveur avec `--assistant-facts auto --turn-rank system` ; le profil DSH de référence le désigne comme résumeur | [Guide opérateur](../docs/integrations/harness/REPRISE-CHECKPOINT-COMPACTION.md) |
| Concurrence AFM bornée à 2 (#405) | `handoff_assistant_facts.LOCAL_PARALLEL` | Oui, pour l'AFM local | Contrat, section « État du code » |
| Pré-filtre hybride, tri par densité, faits sans modèle, repli déterministe, budget adaptatif (#405–#407, #452) | `handoff_prefilter.py`, `handoff_tool_facts.py`, options de `checkpoint_completions` | Oui depuis le 13/12, par le superviseur | Contrat, section « État du code » |
| Schéma étroit `local_narrow` (#405) | option `--local-narrow` | Non : il écarte les interdits et décisions côté assistant, et n'a pas été mesuré sur corpus réel | Contrat, section « État du code » |
| Capteurs `NLContextualEmbedding` via IPC (#408) | aucun (reste dans `experiments/`) | Non : refusé sur le chemin critique | [REPORT-V4](compaction-prefilter/REPORT-V4.md) |

## Travailler dans ce dossier

Les règles de placement viennent de [USAGE.md](../USAGE.md) ; en voici l'application concrète.

- **Une expérience = un dossier** nommé d'après son sujet, rattaché à une issue. Il contient le code, les jeux d'entrée, les schémas et un `REPORT.md` qui donne la date, le commit de base, la machine, le protocole, les chiffres, le verdict et la façon de rejouer.
- **Pas de résultats générés dans l'arbre** : ils se régénèrent par les scripts. Les sorties brutes, reçus et journaux vont dans les commentaires de l'issue ou dans l'espace privé de l'opérateur.
- **Pas de données de session réelle**, même anonymisées : les corpus réels restent hors dépôt (par exemple `workspaces/claude/evidence/`, ignoré par Git), et les rapports n'en citent que des agrégats.
- **PCC seulement depuis Terminal**, par le relais de l'opérateur (décision opérateur 01/12, #324). Les bancs automatiques des agents n'appellent ni `model='pcc'` ni `model='auto'`.
- **Quand une expérience aboutit**, la fonctionnalité est réécrite dans `reprise/` avec ses tests, et ses garanties vont dans le contrat concerné. Le dossier reste comme trace de la mesure ; il n'est pas importé par l'application.
- **Quand elle échoue**, le rapport le dit avec la même précision : un verdict négatif est un résultat.
