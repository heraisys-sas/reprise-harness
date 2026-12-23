# Rapport d'essai — MCP inversé (#685)

> **État** : simulation réussie le 23/12/2026 ; **vraie session sur Mac à faire**. Ce rapport ne conclut pas encore l'essai.
> **Banc** : vrai Claude Code 2.1.357, vrai `mcp-server-git` 2026.12.18, faux modèle local, Linux.

## Résultat provisoire

Le relais fonctionne et ne fuit pas, mais **il n'apporte presque rien en observabilité**. Le journal natif de Claude Code contient déjà les 21 appels relayés, plus les deux actions que le relais ne voit pas (Bash et écriture de fichier). L'intérêt du relais reposerait donc sur la gouvernance (C8b), que `git_status` ne peut pas démontrer.

## Critères

| # | Résultat en simulation | Verdict |
|---|---|---|
| C1 | 20 résultats relayés sur 20 identiques à l'appel direct ; erreur identique aussi | Réussi |
| C2 | 20 appels sur 20, une entrée chacun, bon `work_id` | Réussi |
| C3 | 21 appels sur 21 rapprochés par `tool_use_id`, dont 6 simultanés ; aucun état discordant | Réussi |
| C4 | Surcoût médian de −0,2 à 1,3 ms selon le passage, donc de l'ordre du bruit de mesure | Réussi |
| C5 | Récepteur coupé : 21 appels sur 21 aboutis | Réussi |
| C6 | Relais tué en plein appel : `indeterminate`, un seul envoi | Réussi |
| C7 | Faux secret absent du journal : réussite, erreur, et `OTEL_LOG_TOOL_DETAILS=1` | Réussi |
| C8a | Voir ci-dessous | Gain très faible |
| C8b | Voir ci-dessous | Analyse, à juger par l'opérateur |

## C8a — Observabilité

| Source | Appels `git_status` | Bash et écriture | Ce qu'elle ajoute |
|---|---|---|---|
| Journal natif de Claude Code | 21 sur 21 | 2 sur 2 | Déjà sur le disque |
| OpenTelemetry | 21 sur 21 | 2 sur 2 | Durée, tailles et état, sans contenu, en direct |
| Relais | 21 sur 21 | **0 sur 2** | `indeterminate` après une coupure, preuve de l'envoi |

OpenTelemetry **sans relais** voit donc plus que le relais seul.

Correction : la spec v0.3 comparait avec `claude_session_observer.py`. Ce module observe les quotas de Claude Desktop, pas les outils de Claude Code. La comparaison utilise le journal natif (`~/.claude/projects`).

## C8b — Gouvernance (analyse, non testée)

| Gain possible sur un outil à effets de bord | Ce qu'il faut pour en profiter |
|---|---|
| Identifiants gardés par Reprise, jamais donnés à l'agent | Que l'agent ne puisse pas les lire ailleurs : même compte Unix, donc pas une frontière de sécurité |
| Gardes D12 appliquées avant l'envoi | Une règle par outil : le relais ne sait pas seul ce qui est irréversible |
| Une seule politique pour plusieurs agents | Que l'agent n'ait plus d'accès direct au même serveur, ni de détour par Bash |
| Pas de rejeu après une coupure | Acquis dans l'essai |

`reprise-gh` (#270) apporte déjà ces gains pour GitHub. Un second essai n'a d'intérêt que pour un autre service à identifiants.

## Suite proposée (choix d'agent, à valider)

1. Rejouer l'essai avec une vraie session : `python3 experiments/mcp-inverse/essai.py`.
2. Si C8a se confirme, l'opérateur tranche :
   - **un service à identifiants, hors GitHub, a besoin de gouvernance** : second essai C8b ;
   - **sinon** : plan B, prototype ACP, dont les actions signalées couvrent aussi Bash et les éditions.

## Limites

- Le modèle était simulé : il suit le scénario à la lettre. Un vrai modèle peut appeler l'outil moins de fois ou en désordre.
- Un seul agent, une seule version, Linux.
- `claudecode/toolUseId` n'est pas dans la documentation consultée : la sonde `probe.py` sert à le revérifier après une mise à jour.
