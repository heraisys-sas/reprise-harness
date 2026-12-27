# `docs/integrations/harness`

Intégration gérée entre DeepSeek Harness (DSH) et Reprise.

## Contenu
- `HARNESS-INTEGRATION.md` : installation/réparation/retrait gérés du profil DSH, niveaux de preuve et refus.
- `DSH-REPRISE-CODEX-ROUTE.md` : route opérateur `DSH → Reprise → Codex` (distincte du fournisseur Codex direct de DSH).
- `REPRISE-CHECKPOINT-COMPACTION.md` : compaction DSH via le pseudo-modèle local `reprise-checkpoint` (#335 lot 3).
- `reprise-delegation.md` : copie de référence de la skill de délégation (`reprise_experts`).

## Concepts clés
- Modules principaux : `reprise/dsh_expert.py`, `reprise/dsh_jobs.py`, `reprise/dsh_profile.py`, `reprise/dsh_tools.py`, `reprise/harness_integration.py`, `reprise/checkpoint_completions.py`.
- Contrat lié : [`../../contracts/HANDOFF-CHECKPOINT-CONTRACT.md`](../../contracts/HANDOFF-CHECKPOINT-CONTRACT.md).
