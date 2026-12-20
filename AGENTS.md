# Contexte de travail — projet Reprise & Harness

Instructions de projet pour les agents qui travaillent sur ce dépôt. Complète (sans écraser) les préférences globales de Harness (`~/.dsh/AGENTS.md`). Répondre en français, identifiants techniques en anglais.

## Règles d'or
1. Jamais de commit direct sur `main` ; travail sur une branche liée à l'issue, intégrée à `dev`.
2. Réserver l'issue (label `agent:<nom>`, branche liée, `agent-claim`) avant d'y travailler.
3. Utiliser les fonctionnalités prévues de Reprise sans les contourner ; tracer leurs manques dans une issue.
4. Re-vérifier SHAs et chiffres avant tout effet de bord (merge, push, fermeture).
5. Ne jamais modifier directement SQLite ni franchir une protection ; conserver l'incertitude.
6. **Trois seuls garde-fous non négociables, défauts opérationnels partout** `(décision opérateur 20/12)` : (G1) jamais de coût payant à l'usage implicite (env en liste blanche sans clés API payantes, `paid` interdit en auto) ; (G2) jamais de fuite de secret (logs/commits/diffs masqués) ; (G3) jamais d'action irréversible silencieuse (suppression, force-push, fusion sur `main`). Tout le reste doit avoir un défaut opérationnel : chaque script, sous-commande et backend détecte seul son environnement standard et choisit la bonne option par défaut ; les flags ne servent qu'à surcharger.

Ce fichier garde les règles durables ; les consignes opérationnelles vivent dans [ORCHESTRATEUR.md](ORCHESTRATEUR.md) (orchestration) et [WORKER.md](WORKER.md) (exécution d'un lot — tout exécutant, y compris un orchestrateur qui prend en charge un travail). Le détail par sujet :
- [USAGE.md](USAGE.md) : placement des fichiers et hygiène de l'arbre ;
- [Workflow des agents](docs/runbooks/AGENT-WORKFLOW.md) : clones et worktrees, commandes, escalade, délégation ASI1, procédure de correction, protocole du coordinateur ;
- [Canaux de délégation](docs/contracts/DELEGATION-CHANNELS.md) : Codex, Claude (QTi, bridge MCP), ChatGPT, Meta AI, Quick Apply et faits techniques établis ;
- [Passation entre harness](docs/contracts/HANDOFF-CONTRACT.md).

## Ce projet est
Une application macOS de **supervision** (SwiftUI/AppKit + helpers Python) qui suit les sessions d'agents, détecte les anomalies post-update, lit les journaux locaux de Claude Desktop et sert de canal de délégation vers des experts externes (Codex, Claude, ChatGPT, Meta AI). `reprise/` = l'app native + les modules Python ; `harness/` = config Harness ; `tools/` = outils ; `archive/routing-plugins/` = plugins de routage DSH archivés (#326).

## Invariants transverses
- Les contrats de `docs/contracts/` font foi ; l'état courant des issues et labels `agent:*` se lit sur GitHub.
- Distinguer ce qui est **corrigé** de ce qui est **à confirmer en conditions réelles** (hors sandbox) ; ne pas supposer un résultat de test non exécuté.
- Lier les issues avant de les prendre : lire les issues existantes avant d'en ouvrir une autre.

## Source des règles
- Toute règle ajoutée à un `.md` doit porter sa source : `(décision opérateur JJ/MM, #issue)` ou `(choix d'agent, à valider)` (#335 lot 6, https://github.com/heraisys-sas/reprise-harness/issues/335#issuecomment-7312854605).
- `reprise doc-provenance` liste les énoncés normatifs sans source ; l'opérateur les tranche dans Reprise (« À trancher »).
