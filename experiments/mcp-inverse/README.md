# Sonde de transport du MCP inversé (#685)

Répond aux questions Q3 et Q4 de la [spécification](../../docs/specs/MCP-INVERSE.md) : quel identifiant partagent l'appel MCP reçu par un relais et l'événement OpenTelemetry de Claude Code ? Ce n'est pas le prototype : aucun relais ni serveur tiers.

```sh
python3 experiments/mcp-inverse/probe.py
```

- **Sans option** : utilise la session Claude Code connectée. Un court échange est décompté du plan ; aucune clé API n'est transmise.
- **`--simulate`** : faux modèle local, sans compte ni quota.
- **`--json`** : rapport détaillé.

La sonde n'écoute que sur `127.0.0.1`, travaille dans un dossier temporaire et ne modifie aucune configuration.

| Essai | Date | Résultat |
|---|---|---|
| Simulation, Claude Code 2.1.357, Linux | 23/12/2026 | Réussi : 5 appels simultanés sur 5 rapprochés, traces bêta activées ou coupées |
| Vraie session, Mac | — | À faire |
