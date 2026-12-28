# Avis demandé : faut-il généraliser l'Agent Client Protocol dans un superviseur d'agents ?

Tu es consulté comme expert indépendant. Cette question se suffit à elle-même. Nous cherchons les erreurs de notre raisonnement, pas une confirmation : contredis-nous dès que tu as un argument solide.

## Contexte

Reprise est une application macOS (Swift et Python, bibliothèque standard) à un seul utilisateur. Elle supervise des agents de code locaux et leur délègue des tâches ou des demandes d'avis. Trois règles sont fixes : aucun coût à l'usage implicite (abonnements seulement, aucune clé API payante), aucune fuite de secret dans les journaux, aucune action irréversible silencieuse. Pour le reste, un avertissement est préféré à un refus.

L'Agent Client Protocol (ACP, celui de Zed, à ne pas confondre avec Agent Communication Protocol) est un protocole JSON-RPC sur stdio entre un client et un agent : ouvrir une session, envoyer une demande, suivre les actions, les autoriser une par une, annuler, reprendre.

## Ce que nous avons mesuré

Un prototype ACP v1 en Python pilote Claude Code et Codex avec le même client. En vraie session sur un Mac, une fois l'essai corrigé, les deux ont tenu nos huit critères : actions toutes visibles, outil MCP fourni par le client, refus respecté, annulation, coupure sans renvoi, reprise, journal sans contenu, contrôle de l'abonnement. Cela fait une session concluante par agent, pas une preuve de fiabilité dans la durée.

- Les adaptateurs utilisés pour ces deux agents demandent Node.js 22, absent du Mac au départ. Ils ont publié 124 et 83 versions en 30 jours, préversions comprises.
- L'adaptateur Claude existe aussi en exécutable autonome, sans Node.js. Nous ne l'avons pas essayé.
- L'adaptateur Codex traduit le serveur `codex app-server`, que Reprise pilote déjà directement par un service nommé `codexd`.
- Codex arrête son tour après un refus. Une commande lancée par Claude Code survit à la coupure de l'adaptateur.
- ACP n'a pas apporté d'information absente des journaux natifs. Il apporte un format commun et la décision action par action.

## Situation par agent

| Agent | Liaison actuelle | Possibilité ACP |
|---|---|---|
| Codex | `codexd`, serveur natif | adaptateur, essayé |
| Claude Code | `claude -p`, sans interface, sans Bash | adaptateur, essayé |
| Antigravity en ligne de commande | `agy -p` | native selon sa documentation, non essayée |
| DSH (DeepSeek Harness) | `dsh`, sans interface | native selon son paquet, non essayée ; les anciennes versions refusent les outils MCP et la reprise de session |
| AutoClaw | `zcode`, sans interface | adaptateur non officiel, avec Node.js 22 |
| ChatGPT Desktop, Claude Desktop, Meta AI | ponts propres à Reprise | aucune trouvée |
| IronClaw | agent distant par SSH | non vérifiée |

## Options

- **A. Mixte** : garder `codexd` et les ponts, essayer ACP avec Antigravity puis DSH, et ne passer Claude Code à ACP que s'il faut un agent avec Bash et un accord action par action.
- **B. Généraliser** : faire d'ACP la voie unique de tous les agents compatibles, Codex compris, et accepter Node.js ou des exécutables autonomes.
- **C. S'arrêter là** : garder les liaisons actuelles et le prototype comme référence.
- **D. Autre** : une option que nous n'avons pas vue.

Notre préférence provisoire est A. Elle peut être fausse.

## Questions

1. Quelle option choisis-tu, et quel est l'argument le plus fort contre elle ?
2. Garder `codexd` à côté d'ACP est-il un bon choix, ou crée-t-il deux systèmes à maintenir sans vrai gain ?
3. Node.js est-il un vrai obstacle ici ? Exécutable autonome, Node.js embarqué ou Node.js installé par l'utilisateur : que choisir ?
4. Pour chaque agent du tableau, faut-il changer la liaison ? Réponds en une ligne par agent.
5. Quel risque avons-nous oublié ?
6. Quel essai court et mesurable te ferait changer d'avis ?

## Forme de la réponse

En français, 700 mots au plus, dans l'ordre des questions. Sépare ce que tu sais, avec sa source, de ce que tu supposes. Si tu ne connais pas un outil, dis-le au lieu de deviner.
