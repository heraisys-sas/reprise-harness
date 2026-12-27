# `docs/integrations/metaai`

Intégration Meta AI par pont de fichiers partagés (TaskStore et daemon `metaaid`).

## Contenu
- `METAI-INTEGRATION.md` : architecture fichiers (`bridge_root`, `inbox`/`outbox`), arbitrage #277 retirant WebDAV (`dav_root` refusé depuis #276) et contrat demandeur `CIRCUIT_DEMANDEUR`.
- `METAI-QUICKINVOKE.md` : invocation rapide via copie patchée et pont UI automatisé.

## Concepts clés
- Meta AI est asynchrone : un reçu initial est une admission, et la réponse finale se lit via `wait_result` / `reprise_requests`.
- La revue automatique PR (`reprise_gh_request_review`) passe par `reprise/reprise_gh_metaai.py` et bloque les chemins sensibles définis dans `reprise/reprise_gh_autoreview.py`.
