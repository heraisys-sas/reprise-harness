# `deploy/ansible/library`

Modules Python Ansible partagés entre les playbooks du dossier `deploy/ansible/`.

## Contenu
- `reprise_bundle.py` : module Ansible gérant la préparation et le contrôle du bundle `Reprise.app` / payload helpers.

## Concepts clés
- Les modules propres à un rôle résident dans `deploy/ansible/roles/<role>/library/`.
- Vérifié par `tools/tests/test_desktop_commander_template.py` (qui inspecte `**/library/*.py`).
