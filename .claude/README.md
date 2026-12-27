# `.claude`

Configuration locale Claude Code propre au dépôt.

## Contenu
- `settings.json` : règles `permissions.deny` limitant la lecture automatique des artefacts bruyants ou volumineux (`pnpm-lock.yaml`, archives `.tar.gz`, JSON de benchmarks d'embeddings dans `archive/routing-plugins/embeddings/`).

## Concepts clés
- Ces règles s'appliquent aux sessions Claude Code ouvertes dans ce dépôt pour préserver le contexte et éviter la lecture d'archives générées.
- Ne contient aucun secret ni jeton d'authentification.
