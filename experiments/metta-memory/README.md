# `experiments/metta-memory`

Spike de compaction de contexte sur 5 sessions DeepSeek Harness réelles et 84 questions de rappel (#328).

## Contenu
- `REPORT.md` : protocole, résultats agrégés (37 % compaction native vs 98 % checkpoint déterministe) et reproduction.
- Corpus et extraction : `dsh_corpus.py`, `extract.py`, `ledger.py` (registre d'identifiants), `microq.py`.
- Règles et parité : `memory_rules.py`, `memory.metta`, `memory_pilot.metta`, `test_pilot_parity.py`, `run_drift.py`, `drift_cases.json`.
- Évaluation et schémas : `run_eval.py`, `score_heldout.py`, `aggregate.py`, `recall_grid.py`, `classify.schema.json`, `contradict.schema.json`, `facts.schema.json`, `run_extract_pcc.sh`, `run_extract_pcc.zsh`.

## Concepts clés
- Aucun corpus réel ni cache n'est commité ici ; seuls `run_drift.py` et `test_pilot_parity.py` tournent sans corpus privé.
- Ce spike a donné naissance à `reprise/handoff_checkpoint.py` (#335, [`../../docs/contracts/HANDOFF-CHECKPOINT-CONTRACT.md`](../../docs/contracts/HANDOFF-CHECKPOINT-CONTRACT.md)).
