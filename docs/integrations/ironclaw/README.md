# `docs/integrations/ironclaw`

Intégration expérimentale de l'agent distant IronClaw via SSH et gestion associée des secrets.

## Contenu
- `IRONCLAW-SSH.md` : sonde et usage SSH direct vers IronClaw (désactivé sans configuration explicite).
- `KEYCHAIN-AND-SSH.md` : stockage Trousseau macOS, cache privé et clés SSH associées.

## Concepts clés
- Backend `ironclaw` : `auto_route: false` (explicite uniquement, facturation distante).
- Code correspondant : `reprise/ironclaw*.py`, `reprise/remote_agent.py`.
