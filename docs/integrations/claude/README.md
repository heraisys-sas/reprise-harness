# `docs/integrations/claude`

Intégration de Claude Code (CLI) et Claude Desktop (Quick Entry / connecteur MCP / observation).

## Contenu
- `CLAUDE-INTEGRATION.md` : backend d'expertise `claude-code` (auth native sans clés API, sans outils en expertise).
- `CLAUDE-CONNECTOR.md` : connecteur MCP `get_task`/`submit_result` de Claude Desktop.
- `CLAUDE-DESKTOP-APPLY.md` : transport CDP expérimental pour Claude Apply.
- `CLAUDE-SESSION-OBSERVER.md` : observation passive des sessions et quotas de Claude Desktop.

## Concepts clés
- Le dispatch Quick Entry (`QTi`) ne prouve qu'une admission ; seul un `submit_result` validé établit la réponse d'une tâche Desktop.
- Contrats liés : [`../../contracts/DELEGATION-PERSISTENCE.md`](../../contracts/DELEGATION-PERSISTENCE.md) et [`../../contracts/QUICK-ENTRY-CONTRACT.md`](../../contracts/QUICK-ENTRY-CONTRACT.md).
