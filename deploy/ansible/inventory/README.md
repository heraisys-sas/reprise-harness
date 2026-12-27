# `deploy/ansible/inventory`

Inventaire et variables globales du déploiement Ansible local (`deploy/ansible/`).

## Contenu
- `hosts.ini` : déclaration de l'hôte cible local.
- `group_vars/all.yml` : variables communes consommées par les playbooks `deploy.yml`, `installer.yml` et `verifier.yml`.

## Concepts clés
- Aucun secret ni jeton ne figure dans cet inventaire.
- Voir [`../README.md`](../README.md) pour les commandes de lancement et la sémantique de chaque playbook.
