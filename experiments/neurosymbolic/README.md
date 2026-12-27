# `experiments/neurosymbolic`

Prototype comparant Datalog (stdlib) et MeTTa (`hyperon`) derrière Apple Foundation Models pour le rôle de coordinateur (#325).

## Contenu
- `REPORT.md` : résultats (Datalog retenu ; MeTTa écarté car plus coûteux à intégrer) et instructions de reproduction.
- Moteurs et règles : `datalog.py`, `engine_datalog.py`, `engine_metta.py`, `policy.dl`, `policy.metta`, `chain.py`.
- Jeux et évaluation : `facts.py`, `fixtures.json`, `goal.schema.json`, `gold_goals.json`, `adversarial.json`, `paraphrases.json`, `run_bench.py`, `compare_engines.py`, `afm_only_baseline.py`, `test_prototype.py`.
- Suite CoreML : `coreml_filter.swift`, `eval_coreml_filter.py`, `intent_train.json`.
- `results/` : répertoire des sorties locales (`goal.schema.v1.json` versionné).

## Vérification rapide
```sh
cd experiments/neurosymbolic && python3 -I -B test_prototype.py
```

- L'implémentation retenue vit en mode ombre dans `reprise/policy_engine.py` et `reprise/policy/routing.dl` ([`../../docs/contracts/POLICY-ENGINE-CONTRACT.md`](../../docs/contracts/POLICY-ENGINE-CONTRACT.md)).
