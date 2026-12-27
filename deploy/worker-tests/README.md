# `deploy/worker-tests`

Image de conteneur minimaliste pour exécuter les tests cibles du worker Claude Code (#313).

## Contenu
- `Containerfile` : image Python épinglée par digest SHA-256 avec `git` installé, lien `/usr/bin/python3` et `safe.directory /work`.

## Concepts clés
- L'étiquette de l'image correspond à `TEST_IMAGE_GIT` dans `reprise/claude_worker.py`.
- Procédure de construction : [`docs/runbooks/PREREQUISITES.md`](../../docs/runbooks/PREREQUISITES.md).
