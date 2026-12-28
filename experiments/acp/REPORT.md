# Rapport d'essai — ACP (#688)

> **État** : essai terminé le 23/12/2026. **Claude Code et Codex réussissent les huit critères en vraie session**, Codex après correction de l'essai.
> **Banc** : vrais Claude Code 2.1.357 et Codex 0.179.0, vrais adaptateurs `claude-agent-acp` 0.119.2 et `codex-acp` 2.17.0, vrai `mcp-server-git` 2026.12.18, faux modèle local, Linux. Base : `dev` `b29f78b`.

## Résultat

Le même client pilote les deux agents et voit toutes leurs actions, Bash et éditions compris. C'est ce que le relais MCP ne savait pas faire. Le gain est l'uniformité et le contrôle en direct, pas une information nouvelle : les journaux natifs contiennent les mêmes actions.

## Vraies sessions, sur le Mac de l'opérateur

| # | Claude Code | Codex, premier passage | Codex, relance |
|---|---|---|---|
| A1 | Réussi : 9 actions vues, aucune manquante | **Échec affiché** : 7 actions vues, 8 entrées natives sans équivalent ; défaut de mesure | Réussi : 8 actions vues, aucune manquante |
| A2 | Réussi : 3 sur 3, 3 rapprochés | Réussi : 3 sur 3, 0 rapproché ; défaut du relais | Réussi : 3 sur 3, 3 rapprochés |
| A3 | Réussi : 5 soumises, 1 refusée | **Échec affiché** : 1 soumise, 0 refusée, fichier interdit non créé ; non concluant | Réussi : 2 soumises, 1 refusée et non exécutée, fichier permis créé |
| A4 | Réussi | Réussi | Réussi |
| A5 | Réussi ; commande encore active après la coupure | Réussi ; commande arrêtée | Réussi ; commande arrêtée |
| A6 | Réussi | Réussi | Réussi |
| A7 | Réussi | Réussi | Réussi |
| A8 | Réussi : abonnement reconnu | Réussi : abonnement reconnu | Réussi : abonnement reconnu |

Les trois écarts du premier passage ont été reproduits en simulation, avec les outils que Codex donne à son modèle récent :

- **A1, défaut de l'essai** : ce modèle passe par un outil unique, `exec`, dont le script lance les vraies actions. L'essai comparait les identifiants de ces enveloppes à ceux des actions, donc aucun ne pouvait correspondre. Il compare désormais les actions elles-mêmes. La relance le confirme : ACP n'en a manqué aucune.
- **A2, défaut du relais** : Codex transmet bien un identifiant, sous le nom `callId`, que le relais ne lisait pas. Corrigé.
- **A3, essai mal posé** : la consigne annonçait un refus et interdisait de réessayer. Codex a pu tenter l'écriture dans son bac à sable, échouer, puis s'arrêter sans rien demander à Reprise. C'est l'explication probable, cohérente avec la relance. La consigne demande maintenant l'autorisation en cas de blocage, et le rapport dit si l'action a été tentée. Le seuil ne change pas.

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

- En simulation, le modèle suit le scénario à la lettre. Un vrai modèle peut réessayer, regrouper ou refuser une étape.
- En simulation, « mémoire gardée » veut dire que l'agent a bien renvoyé l'historique au modèle.
- Les réglages personnels de l'agent s'appliquent aussi : une règle d'autorisation existante peut dispenser l'agent de demander, et A3 l'affichera en échec.
- Une session par passage et par agent, sur un seul Mac ; versions des agents non relevées.

## Suite (choix d'agent, à valider)

1. Codex garde `codexd` : son adaptateur ACP ne fait que traduire ce serveur.
2. Essayer Antigravity et DSH, qui parlent ACP sans adaptateur tiers, avant de remplacer une route. Claude Code seulement si l'opérateur veut un worker avec Bash et accord action par action.
3. Avant toute intégration : éviter d'imposer Node.js, et arrêter les commandes orphelines.
