# `tools/examples/desktop-cdp-example`

Exemple minimal et banc de transport CDP / WKWebView pour Claude Apply.

## Contenu
- `apply.py`, `cdp.mjs`, `launch.sh`, `stop.sh` : script d'adaptation CDP, lancement et arrêt d'une instance de test.
- `test_apply_adapter.py` : tests de l'adaptateur `apply.py`.
- `wkwebview/` : prototype `ClaudeApply.swift` et sa spécification `SPEC.md`.

## Concepts clés
- Documentation associée : [`../../../docs/integrations/claude/CLAUDE-DESKTOP-APPLY.md`](../../../docs/integrations/claude/CLAUDE-DESKTOP-APPLY.md).
- Exemple expérimental : ne remplace pas le connecteur MCP supervisé de production (`reprise/claude_desktop*.py`).
