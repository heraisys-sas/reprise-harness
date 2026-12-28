# `harness/profile`

Profil de référence DeepSeek Harness (modèle de configuration sans secrets).

## Contenu
- `AGENTS.md` : instructions de référence pour les sessions DSH.
- `CONFIGURATION.md` : documentation de la configuration initiale (11/10/2026).
- `cordis.patch.yml` : patch de configuration Cordis pour le profil DSH.
- `install.py` : script d'installation locale du profil.

## Concepts clés
- L'intégration gérée par Reprise s'appuie sur `reprise/harness_integration.py` et `reprise/dsh_profile.py` (guide : [`../../docs/integrations/harness/HARNESS-INTEGRATION.md`](../../docs/integrations/harness/HARNESS-INTEGRATION.md)).
- Aucune clé API ni credential fournisseur n'est stocké ici.
