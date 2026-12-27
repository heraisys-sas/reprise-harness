# `reprise/tests/fixtures`

Fixtures synthétiques et simulateurs locaux utilisés par la suite `reprise/tests/`.

## Contenu
- `fake_dsh.py`, `fake_zcode_node.py` : faux exécutables simulant DSH et le runtime Node/zcode d'AutoClaw2.
- `cdp_targets_dom.mjs`, `claude_quota_notice_dom.mjs`, `desktop_apply_dom.mjs` : fixtures DOM pour les tests CDP / extraction.
- `claude_sessions_status.json` : exemple de statut de sessions Claude.
- `app_intents/` : métadonnées App Intents synthétiques (`extract.actionsdata`, `root.ssu.yaml`, `root-empty.ssu.yaml`).
- `policy_spike/` : référence du spike Datalog (`datalog_afm.json`, `datalog_gold.json`) utilisée par `test_policy_spike_parity.py`.

## Pour les IA
- Ne contient aucune donnée réelle de session ni secret.
- Les tests `test_doc_provenance.py` ignorent les `.md` placés sous `tests/fixtures/`.
