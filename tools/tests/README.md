# `tools/tests`

Tests unitaires Python des scripts `tools/`, des bancs `tools/eval/`, des sondes `tools/probes/` et des modèles `deploy/ansible/`.

## Contenu
- 15 modules `test_*.py` couvrant `verify.py`, `context_pack.py` / `harness_usage.py`, `project_policy.py`, les scripts d'évaluation (`apple`, `coordinator`, `local_routing`, `routing`, `search`, `holdout`), les sondes (`quickapply_census`, `siri_intents_probe`), `ui_pages` et les modules Ansible (`test_desktop_commander_template.py`).

## Commande
```sh
python3 -m unittest discover -s tools/tests
```
