# `.github/workflows`

Workflows GitHub Actions d'intégration continue et de déploiement documenté.

## Contenu
- `reprise.yml` : exécute la suite Python `reprise/ci_test.py --guard-skips --parallel 4` (job `linux-tests`) et les jobs macOS conditionnels (`tests`, `test-build`).
- `docs.yml` : exécute `test_doc_provenance` et un contrôle des liens relatifs Markdown sur tout changement touchant `docs/**`.
- `ansible-deploy.yml` : vérifications liées au déploiement Ansible (`deploy/ansible/`).

## Concepts clés
- Chemin sensible : tout changement dans `.github/` est bloqué par la garde de revue automatique Meta AI (`_SENSITIVE_PATH_RE` dans `reprise/reprise_gh_autoreview.py`).
- La CI `docs-check` actuelle affiche les liens cassés sans forcément bloquer : vérifier manuellement les liens avant fusion.
