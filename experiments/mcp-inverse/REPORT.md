# Rapport d'essai — MCP inversé (#685)

> **État** : simulation et vraie session faites le 23/12/2026. C8a est confirmé ; reste à l'opérateur à juger C8b.
> **Bancs** : (1) simulation : vrai Claude Code 2.1.357, vrai `mcp-server-git` 2026.12.18, faux modèle local, Linux ; (2) vraie session connectée, lancée par l'opérateur sur son Mac.

## Résultat

Le relais fonctionne et ne fuit pas, mais **il n'apporte presque rien en observabilité**. Le journal natif de Claude Code contient déjà les 21 appels relayés, plus les deux actions que le relais ne voit pas (Bash et écriture de fichier). L'intérêt du relais reposerait donc sur la gouvernance (C8b), que `git_status` ne peut pas démontrer.

## Critères

| # | Résultat en simulation | Vraie session, Mac | Verdict |
|---|---|---|---|
| C1 | 20 résultats relayés sur 20 identiques à l'appel direct ; erreur identique aussi | 20 sur 20, erreur identique | Réussi |
| C2 | 20 appels sur 20, une entrée chacun, bon `work_id` | 20 sur 20 | Réussi |
| C3 | 21 appels sur 21 rapprochés par `tool_use_id`, dont 6 simultanés ; aucun état discordant | 21 sur 21 rapprochés, aucun état discordant, mais **0 simultané** : affiché « ÉCHEC » | Rapprochement réussi ; simultanéité vérifiée en simulation seulement (voir ci-dessous) |
| C4 | Surcoût médian de −0,2 à 1,3 ms selon le passage, donc de l'ordre du bruit de mesure | 0,3 ms | Réussi |
| C5 | Récepteur coupé : 21 appels sur 21 aboutis | Non mesuré : prévu en simulation seulement | Réussi en simulation |
| C6 | Relais tué en plein appel : `indeterminate`, un seul envoi | `indeterminate`, un seul envoi | Réussi |
| C7 | Faux secret absent du journal : réussite, erreur, et `OTEL_LOG_TOOL_DETAILS=1` | Absent : réussite et erreur | Réussi (détails OpenTelemetry : simulation seulement) |
| C8a | Voir ci-dessous | 23 actions au journal natif, pour 21 relayées | Gain très faible |
| C8b | Voir ci-dessous | Non testé | Analyse, à juger par l'opérateur |

## C3 : pourquoi aucun appel simultané sur le Mac

Un vrai modèle écrit ses appels l'un après l'autre, et Claude Code peut lancer chacun dès qu'il est écrit. `git_status` répond en une vingtaine de millisecondes : chaque appel est donc fini avant que le suivant commence.

Vérifié en simulation en espaçant de 300 ms les six appels d'un même message : 21 sur 21 rapprochés et 0 simultané, comme sur le Mac ; sans pause, 6 simultanés. C'est l'explication la plus probable, mais les horaires de la session réelle n'ont pas été conservés pour la prouver.

Le défaut est dans la mesure : le seuil exigeait un chevauchement que la session réelle ne garantit pas. `essai.py` affiche désormais « partiel » dans ce cas (choix d'agent, à valider). Le rapprochement utilise l'identifiant, jamais l'heure.

## C8a — Observabilité

Tableau établi en simulation. La vraie session donne le même total de 23 actions natives pour 21 appels relayés ; le rapport reçu était coupé avant les noms des deux actions manquantes, qui correspondent aux deux étapes Bash et écriture du scénario.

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

C8a étant confirmé, l'opérateur tranche :
- **un service à identifiants, hors GitHub, a besoin de gouvernance** : second essai C8b ;
- **sinon** : plan B, prototype ACP, dont les actions signalées couvrent aussi Bash et les éditions.

## Limites

- Une seule vraie session, un seul agent. La version de Claude Code sur le Mac n'a pas été relevée.
- `claudecode/toolUseId` n'est pas dans la documentation consultée : la sonde `probe.py` sert à le revérifier après une mise à jour.
