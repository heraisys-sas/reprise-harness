# `deploy/ansible/roles`

Rôles Ansible utilisés par `deploy.yml`, `installer.yml` et `verifier.yml`.

## Contenu
| Rôle | Responsabilité | Sous-dossiers |
| --- | --- | --- |
| `reprise_build/` | Compilation du bundle et des composants natifs. | `defaults/`, `meta/`, `tasks/` |
| `reprise_desktop_commander/` | Installation/contrôle du connecteur Desktop Commander (`reprise_desktop_commander.py`). | `defaults/`, `library/`, `tasks/` |
| `reprise_diag/` | Collecte de diagnostics bornés (`reprise_diag.py`). | `defaults/`, `library/`, `tasks/` |
| `reprise_integrations/` | Inspection/application des intégrations gérées (`reprise_integration.py`). | `library/`, `tasks/` |
| `reprise_metaai/` | Mise en place de la liaison Meta AI. | `defaults/`, `tasks/` |
| `reprise_services/` | Gestion des services macOS/launchd (`reprise_app_services.py`). | `defaults/`, `handlers/`, `library/`, `tasks/` |
| `reprise_update/` | Mise à jour gérée et vérification (`tasks/verify.yml`). | `defaults/`, `tasks/` |
| `reprise_verify/` | Vérification post-déploiement et versions de daemons (`reprise_daemon_release.py`, `reprise_verify.py`). | `library/`, `tasks/` |

## Concepts clés
- Chaque rôle suit la structure Ansible standard (`defaults/main.yml`, `tasks/main.yml`, plus `library/`, `handlers/` ou `meta/` selon besoin).
- Vue d'ensemble et usage : [`../README.md`](../README.md).
