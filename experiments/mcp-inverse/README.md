# Prototype du MCP inversé (#685)

Reprise se place entre Claude Code et un serveur MCP tiers, relaie `git_status` et garde une trace sans contenu. Conception et critères : [spécification](../../docs/specs/MCP-INVERSE.md). Résultats : [rapport](REPORT.md).

## Lancer l'essai

```sh
python3 experiments/mcp-inverse/essai.py
```

Une session Claude Code s'ouvre avec la demande déjà saisie. Quand elle a répondu « fini », tapez `/exit` : le rapport s'affiche et s'enregistre dans `rapport-session.txt`, à côté du script (non suivi par git, sans contenu des appels).

- **Consommation** : une vingtaine de tours courts sur le plan de la session connectée. Aucune clé API n'est transmise (G1).
- **Effets** : tout se passe dans un dossier temporaire, supprimé à la fin. Les réglages et intégrations ne changent pas. Au premier lancement, `mcp-server-git` est installé dans `.venv/`, ici même (Python 3.10 ou plus récent).
- **`--simulate`** : faux modèle local, sans compte ni quota ; mesure aussi C5 et le cas `OTEL_LOG_TOOL_DETAILS=1` de C7.
- **`--json`** : rapport détaillé.

## Fichiers

| Fichier | Rôle |
|---|---|
| `relay.py` | Relais stdio : ouverture écrite avant l'envoi, aucun rejeu |
| `receiver.py` | Récepteur OpenTelemetry sur `127.0.0.1` ; seul module qui connaît les champs de Claude Code |
| `journal.py` | Liste blanche, états et rapprochement |
| `essai.py` | Mesure de C1 à C8a |
| `slow_server.py` | Serveur factice pour C6 |
| `probe.py` | Sonde Q3/Q4 : `python3 experiments/mcp-inverse/probe.py` |
| `test_prototype.py` | Tests, sans Claude Code ni réseau |

| Essai | Date | Résultat |
|---|---|---|
| Sonde et essai simulés, Claude Code 2.1.357, Linux | 23/12/2026 | Réussis |
| Vraie session, Mac | 23/12/2026 | C1, C2, C4, C6 et C7 réussis ; C3 : 21/21 rapprochés, simultanéité non observée ; C5 non mesuré |
