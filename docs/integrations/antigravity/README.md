# `docs/integrations/antigravity`

Intégration entre Reprise et Antigravity (`Antigravity.app` OAuth et CLI `agy` isolé).

## Contenu
- `ANTIGRAVITY-INTEGRATION.md` : architecture d'intégration, séparation stricte entre `antigravity-app` et `antigravity-cli`, et suivi distinct des quotas (#341).

## Concepts clés
- `antigravity-app` et `antigravity-cli` sont deux backends distincts (facturation et pools indépendants ; le CLI `agy` Google AI Studio est étiqueté `non_private` par défaut).
- Modules correspondants : `reprise/antigravity_expert.py`, `reprise/antigravity_integration.py`, `reprise/antigravity_quota.py`, `reprise/agy_session.py`, `reprise/agy_continuation.py`.
