# `deploy`

Points d'entrée d'installation, de vérification et d'images de conteneurs isolées.

## Contenu
| Chemin | Rôle |
| --- | --- |
| `installer` | Script POSIX lançant `deploy/ansible/installer.yml` pour construire et installer Reprise sans paramètre. |
| `verifier` | Script POSIX lançant `deploy/ansible/verifier.yml` pour vérifier la dernière installation sans rien réinstaller. |
| `ansible/` | Playbooks, inventaire, modules Python et 8 rôles Ansible ([`ansible/README.md`](ansible/README.md)). |
| `dsh-vm/` | Image de conteneur des missions DSH isolées en micro-VM (#313). |
| `worker-tests/` | Image de conteneur Python + Git pour les tests cibles du worker Claude Code (#313). |

## Concepts clés
- Référence contractuelle : [`docs/contracts/INSTALLATION-CONTRACT.md`](../docs/contracts/INSTALLATION-CONTRACT.md) et [`docs/runbooks/MANAGED-UPDATE.md`](../docs/runbooks/MANAGED-UPDATE.md).
- Les étiquettes d'images de `dsh-vm/` et `worker-tests/` sont alignées avec `IMAGE` dans `reprise/dsh_vm.py` et `TEST_IMAGE_GIT` dans `reprise/claude_worker.py`.
