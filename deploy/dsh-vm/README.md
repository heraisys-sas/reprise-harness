# `deploy/dsh-vm`

Définition de l'image de conteneur exécutant les missions DeepSeek Harness isolées en micro-VM (#313).

## Contenu
- `Containerfile` : part d'une image Node épinglée par digest SHA-256, installe `@deepseek-ai/dsh@0.3.0-rc.4` et prépare `/work`, `/dshhome` et `/opt/reprise`.
- `entry.js` : point d'entrée Node lancé à l'intérieur du conteneur.

## Concepts clés
- Contrat de sécurité et d'isolation : [`docs/contracts/DSH-MICRO-VM.md`](../../docs/contracts/DSH-MICRO-VM.md).
- L'étiquette de l'image correspond à la constante `IMAGE` de `reprise/dsh_vm.py`.
