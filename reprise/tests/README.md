# `reprise/tests`

Suite principale de tests unitaires et d'intégration (Python `unittest`, mocks/fakes locaux sans inférence réseau ni coût API).

## Contenu
- Fichiers `test_*.py` (~290 modules) couvrant le pont MCP (`expert_mcp`, `codex_session_pool`, `expert_queue`, `delegation_stream`), les reçus durables, le routeur, les intégrations, `reprise_gh`, `reprise_verify`, les checkpoints et le rapport `delegation_report`.
- Helpers partagés : `support_clock.py`, `support_portability.py`, `support_sandbox.py`, `support_tmp.py`.
- Données de test : `fixtures_quota_banner.json`, `ci_durations.json` (équilibrage des shards CI), [`fixtures/`](fixtures/README.md), [`swift/`](swift/README.md).

## Commandes
```sh
python3 reprise/ci_test.py --guard-skips --parallel 4
cd reprise/tests && python3 -m unittest test_delegation_report
```

- Lancer un module seul depuis `reprise/tests` (ou avec `PYTHONPATH=reprise:reprise/tests`) car certains tests importent `support_*` ou `test_codex_expert`.
- En sandbox sans accès à `~/.local/bin/claude`, `ps` ou loopback, les tests instanciant `Bridge()` ou inspectant des processus nécessitent un environnement non restreint.
