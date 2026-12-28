# `docs/integrations/codex`

Documentation de l'intégration Codex et historique de ses transports.

## Contenu
- `CODEX-INTEGRATION.md` : historique et variantes de transport du backend `codex` (socket app-server, isolation read-only, réserve de 5 %, suppression de `--daily-limit` depuis #276).

## Concepts clés
- Contrats courants : [`../../contracts/CODEX-EXECUTION-CONTRACT.md`](../../contracts/CODEX-EXECUTION-CONTRACT.md), [`../../contracts/CODEX-SESSION-OWNERSHIP.md`](../../contracts/CODEX-SESSION-OWNERSHIP.md), [`../../contracts/APPROVALS-CONTRACT.md`](../../contracts/APPROVALS-CONTRACT.md).
- Implémentation : `reprise/codex_expert.py`, `reprise/codex_rpc.py`, `reprise/codex_session_pool.py`, `reprise/codex_daemon.py`.
