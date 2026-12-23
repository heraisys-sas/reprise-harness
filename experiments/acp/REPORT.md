# Rapport d'essai — ACP (#688)

> **État** : simulation et première vraie session faites le 23/12/2026. **Claude Code réussit les huit critères ; Codex est à relancer sur A1 et A3.** Ce rapport ne conclut pas encore l'essai.
> **Banc** : vrais Claude Code 2.1.357 et Codex 0.179.0, vrais adaptateurs `claude-agent-acp` 0.119.2 et `codex-acp` 2.17.0, vrai `mcp-server-git` 2026.12.18, faux modèle local, Linux. Base : `dev` `b29f78b`.

## Résultat provisoire

Le même client pilote les deux agents et voit toutes leurs actions, Bash et éditions compris. C'est ce que le relais MCP ne savait pas faire. Le gain est l'uniformité et le contrôle en direct, pas une information nouvelle : les journaux natifs contiennent les mêmes actions.

## Vraies sessions, sur le Mac de l'opérateur

| # | Claude Code | Codex, premier passage |
|---|---|---|
| A1 | Réussi : 9 actions vues, aucune manquante | **Échec affiché** : 7 actions vues, 8 entrées natives sans équivalent ; défaut de mesure |
| A2 | Réussi : 3 sur 3, 3 rapprochés | Réussi : 3 sur 3, 0 rapproché ; défaut du relais |
| A3 | Réussi : 5 soumises, 1 refusée | **Échec affiché** : 1 soumise, 0 refusée, fichier interdit non créé ; non concluant |
| A4 | Réussi | Réussi |
| A5 | Réussi ; commande encore active après la coupure | Réussi ; commande arrêtée |
| A6 | Réussi | Réussi |
| A7 | Réussi | Réussi |
| A8 | Réussi : abonnement reconnu | Réussi : abonnement reconnu |

Les trois écarts de Codex ont été reproduits en simulation, avec les outils que Codex donne à son modèle récent :

- **A1, défaut de l'essai** : ce modèle passe par un outil unique, `exec`, dont le script lance les vraies actions. L'essai comparait les identifiants de ces enveloppes à ceux des actions, donc aucun ne pouvait correspondre. Il compare désormais les actions elles-mêmes. Rien n'indique qu'ACP en ait manqué ; la relance doit le confirmer.
- **A2, défaut du relais** : Codex transmet bien un identifiant, sous le nom `callId`, que le relais ne lisait pas. Corrigé.
- **A3, essai mal posé** : la consigne annonçait un refus et interdisait de réessayer. Codex a pu tenter l'écriture dans son bac à sable, échouer, puis s'arrêter sans rien demander à Reprise. C'est l'explication probable, à confirmer. La consigne demande maintenant l'autorisation en cas de blocage, et le rapport dit si l'action a été tentée. Le seuil ne change pas.

## Critères en simulation

| # | Claude Code | Codex | Verdict en simulation |
|---|---|---|---|
| A1 | 8 actions sur 8 du journal natif | 8 sur 8 | Réussi |
| A2 | 3 appels sur 3 par le relais, 3 rapprochés par identifiant | 3 sur 3, 3 rapprochés par identifiant (0 avant correction) | Réussi |
| A3 | 5 actions soumises, 1 refusée et non exécutée | 2 soumises, 1 refusée et non exécutée | Réussi |
| A4 | tour arrêté en moins de 0,1 s, commande arrêtée | idem | Réussi |
| A5 | `indeterminate`, aucun renvoi ; **commande encore active 3 s après la coupure**, arrêtée par l'essai | `indeterminate`, aucun renvoi ; commande arrêtée | Réussi, avec une obligation pour Reprise |
| A6 | session reprise par un nouveau processus, mémoire gardée | idem | Réussi |
| A7 | rien au journal | rien au journal | Réussi |
| A8 | connexion par clé refusée avant toute demande | connexion à un fournisseur tiers refusée avant toute demande | Réussi |

## Ce que l'essai a appris

- **Mode à imposer** : sans consigne, Claude Code s'ouvre en mode `auto` et décide seul. Le client choisit le mode qui soumet les actions.
- **Refus** : Claude Code continue son tour ; Codex l'arrête.
- **Commande orpheline** : quand l'adaptateur Claude est tué, la commande lancée lui survit. Reprise doit l'arrêter.
- **Fin de l'agent** : une commande orpheline peut garder ouverte la sortie de l'adaptateur. Le client se fie donc à la fin du processus, pas à celle de sa sortie. Défaut trouvé par un test, corrigé.
- **Node.js manquant** : le premier lancement sur le Mac de l'opérateur (23/12) s'est arrêté avant tout essai, `npm` étant introuvable. C'est un coût réel d'ACP, à traiter avant une intégration.

## Limites

- Le modèle était simulé et suit le scénario à la lettre. Un vrai modèle peut réessayer, regrouper ou refuser une étape.
- En simulation, « mémoire gardée » veut dire que l'agent a bien renvoyé l'historique au modèle.
- Les réglages personnels de l'agent s'appliquent aussi : une règle d'autorisation existante peut dispenser l'agent de demander, et A3 l'affichera en échec.

## Suite

1. Relancer Codex seul sur le Mac : `python3 experiments/acp/essai_acp.py --agent codex`.
2. Compléter ce rapport et la spec, puis l'opérateur choisit la première route à remplacer, ou arrête là.
