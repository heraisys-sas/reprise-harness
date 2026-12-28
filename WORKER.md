# WORKER — consignes d'exécution Reprise & Harness

Complète [AGENTS.md](AGENTS.md). S'applique à tout harness qui **exécute** un lot de travail (issue, correctif, lot borné) — y compris un orchestrateur qui prend en charge un travail : celui qui exécute porte le chapeau worker, avec les droits du rôle requis par l'étape, jamais des droits propres. Répondre en français, identifiants techniques en anglais.

## Prise en charge d'une issue
- Avant de prendre une issue, lire son dernier marqueur `agent-claim` : une réservation de moins de 24 h, ou dont la branche a reçu un commit depuis, appartient à son auteur ; sinon elle est périmée et peut être reprise.
- Réservation : label `agent:<nom>` (un seul par issue ; créer le label s'il manque, couleur `1D76DB`), branche liée `gh issue develop <n> --base dev --name <agent>/<n>-<sujet>`, commentaire `<!-- agent-claim: <nom> <AAAA-MM-JJTHH:MMZ> branch=<branche> -->` (branche, commit, état des tests).
- Tous les agents partagent le compte GitHub `heraisys-sas` : l'assigné ne distingue personne.
- Ne jamais fermer ni retirer le label d'une issue réservée par un autre agent sans son marqueur de libération (`<!-- agent-release: ... -->`) ou une réservation périmée.

## Exécution
- Branche liée à l'issue, intégrée à `dev` ; jamais de commit direct sur `main`.
- Tests : demander la suite complète à Reprise avec `reprise_verify` (`level: full`, `worktree` : chemin absolu), puis lire le verdict avec `wait_result`, par attentes de 240 s au plus ; Reprise met les demandes en file et ne relance pas un contenu déjà testé (décision opérateur 26/12, #431). Verdict `known_failures` : ces tests échouent déjà sur la base, le changement n'ajoute pas d'échec ; les signaler sans les corriger. Verdict `failed` : lire d'abord `regressions` (choix d'agent, à valider, #431). Si l'outil est absent ou refuse, lancer soi-même `python3 reprise/ci_test.py --parallel 8`, une seule fois, et le signaler. Puis `python3 -m unittest discover -s tools/tests -q` (décision opérateur 11/12) ; résultats exacts, sans figer leur nombre. Ne pas supposer un test non exécuté.
- Conserver le vrai code de sortie (`pipefail`, pas de `tail`/`grep` qui masque un échec).
- Un patch reçu d'un expert n'est appliqué que s'il est produit par Git et vérifié par `git apply --check`.
- Distinguer ce qui est **corrigé** de ce qui est **à confirmer en conditions réelles** (hors sandbox).
- Traçabilité dans l'issue ou le commit, jamais seulement dans la conversation.

## Passation
- Pousser, vérifier le SHA distant, publier un checkpoint (branche, commit, preuves, non publié, actions en vol, prochaine action), libérer le label ; état `work:active|available|blocked`.
- Abandon : poster `<!-- agent-release: <nom> <date> -->` avec le motif et l'état ; la fermeture de l'issue vaut libération.
- Les labels ne sont pas un verrou atomique ; une automatisation nécessite une réservation Reprise réconciliée. Détail : [HANDOFF-CONTRACT.md](docs/contracts/HANDOFF-CONTRACT.md).

## Environnement d'exécution
- Sandbox : écriture limitée au workspace. Vérifier l'état d'un service par `connect()` sur son socket, jamais par l'existence du fichier.
- Nomenclature Unix : voir la section du même nom dans [ORCHESTRATEUR.md](ORCHESTRATEUR.md) (« socket » jamais « serveur », « Quick Apply » la marque).
- Détail des contraintes : [AGENT-WORKFLOW.md](docs/runbooks/AGENT-WORKFLOW.md).
