# Rapport d'essai — ACP (#688)

> **État** : simulation réussie le 23/12/2026 ; **vraies sessions sur Mac à faire**. Ce rapport ne conclut pas encore l'essai.
> **Banc** : vrais Claude Code 2.1.357 et Codex 0.179.0, vrais adaptateurs `claude-agent-acp` 0.119.2 et `codex-acp` 2.17.0, vrai `mcp-server-git` 2026.12.18, faux modèle local, Linux. Base : `dev` `b29f78b`.

## Résultat provisoire

Le même client pilote les deux agents et voit toutes leurs actions, Bash et éditions compris. C'est ce que le relais MCP ne savait pas faire. Le gain est l'uniformité et le contrôle en direct, pas une information nouvelle : les journaux natifs contiennent les mêmes actions.

## Critères

| # | Claude Code | Codex | Verdict en simulation |
|---|---|---|---|
| A1 | 8 actions sur 8 du journal natif | 8 sur 8 | Réussi |
| A2 | 3 appels sur 3 par le relais, 3 rapprochés par identifiant | 3 sur 3, 0 rapproché par identifiant | Réussi |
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
- Le contrôle A8 a été vérifié sur des connexions à refuser ; la reconnaissance d'un vrai abonnement reste à voir sur le Mac.
- Les réglages personnels de l'agent s'appliquent aussi : une règle d'autorisation existante peut dispenser l'agent de demander, et A3 l'affichera en échec.

## Suite

1. Lancer `python3 experiments/acp/essai_acp.py` sur le Mac.
2. Compléter ce rapport et la spec, puis l'opérateur choisit la première route à remplacer, ou arrête là.
