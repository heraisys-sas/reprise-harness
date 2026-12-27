# ORCHESTRATEUR — consignes opérationnelles Reprise & Harness

Complète [AGENTS.md](AGENTS.md) : consignes opérationnelles détaillées, susceptibles d'évoluer plus souvent que les règles d'or. Répondre en français, identifiants techniques en anglais.

## Workflow Git
- **Branche d'intégration : `dev`**. Les PR d'issue visent `dev` ; vers `main`, uniquement depuis `dev`, après le go de l'utilisateur.
- **Une issue = une branche liée** : `gh issue develop <n> --base dev --name <agent>/<n>-<sujet>`, vérifiée par `--list`, intégrée à `dev`.
- **Un clone par agent** dans `<workspace>/source/`, coordonné uniquement via `origin` ; worktrees temporaires sous `<workspace>/tmp/<sujet>/` (issue : `<workspace>/issues/<n>/`), supprimés après usage. Préserver le travail concurrent ; ne jamais changer la branche d'un workspace utilisé par un autre agent.
- Tests : demander la suite complète à Reprise avec `reprise_verify` (`level: full`, `worktree` : chemin absolu), puis lire le verdict avec `wait_result`, par attentes de 240 s au plus ; Reprise met les demandes en file et ne relance pas un contenu déjà testé (décision opérateur 26/12, #431). Verdict `known_failures` : ces tests échouent déjà sur la base, le changement n'ajoute pas d'échec ; les signaler sans les corriger. Verdict `failed` : lire d'abord `regressions` (choix d'agent, à valider, #431). Si l'outil est absent ou refuse, lancer soi-même `python3 reprise/ci_test.py --parallel 8`, une seule fois, et le signaler. Puis `python3 -m unittest discover -s tools/tests -q` (décision opérateur 11/12) ; résultats exacts, sans figer leur nombre. CLI : `reprise/reprise`. Build, Swift et relance : voir le workflow des agents ; `restart-chain` relance `Reprise.app` et donc ses services enfants, dont `codexd` (#545, #564).

## Prise en charge des issues

Détail des marqueurs et règles de réservation : [WORKER.md](WORKER.md) — l'orchestrateur qui attribue un lot s'appuie sur ces règles ; il les applique lui-même s'il prend en charge le travail (chapeau worker).

## Contraintes d'environnement (à connaître avant de coder)
- **Sandbox** : écriture limitée au workspace. Bloqué : `~/.claude-desktop`, `~/.dsh`, `Documents/ChatGPT/productivité`. Un agent qui l'ignore boucle — c'est arrivé.
- **`ps` / `osascript` bloqués** : vérifier l'état d'un service par `connect()` sur son socket, jamais par l'existence du fichier (socket orphelin = `stopped`).
- **Clone projet ChatGPT** (`Documents/ChatGPT/productivité`) = `project_root` du pont `reprise_delegate` : avant tout `merge`, revérifier le chevauchement avec ses fichiers modifiés non committés (préservés).

## Nomenclature (Unix) — respecter

- **Services/daemons** : `codexd` (`codex app-server --listen`, processus enfant de Reprise.app, lancé à son ouverture (décision opérateur 15/12, #545)), `claude-desktopd` (daemon Quick Apply, détenteur du socket unique `~/.reprise/run/quick-entry.sock`, processus enfant de Reprise.app (décision opérateur 16/12, #564)), `checkpoint-completions` (compaction DSH, `127.0.0.1:8778`, processus enfant de Reprise.app (décision opérateur 16/12, #564)), holder ChatGPT (`reprise service-run chatgpt-holder`, enfant de Reprise.app, propriétaire de la copie ReChatGPT qui se ferme avec lui (décision opérateur 16/12, #564)). Reprise.app est le père de tout service qui la sert : pas de LaunchAgent ni de processus détaché ; claude-desktopd et checkpoint-completions sortent si Reprise meurt (garde-fou kqueue `REPRISE_PARENT_PID`) (décision opérateur 16/12, #564) ; codexd passe par l'intermédiaire `reprise service-run codexd`, qui porte ce garde-fou et arrête codex avant de sortir (codex petit-enfant de Reprise, comme ReChatGPT) (décision opérateur 17/12, #564). Exception imposée par `fm` : `fm-serve` (`fm serve --socket`, PCC) tourne dans une fenêtre Terminal.app, seul contexte où `fm` accepte PCC, ouverte et relancée par le superviseur de Reprise (décision opérateur 20/12, #600).
- **Sockets des démons Reprise** (#323) : `~/.reprise/run/` (0700, sockets 0600) — `quick-entry.sock` (claude-desktopd), `metaai-reprise-trigger.sock` (ReMetaAI, client metaaid), `chatgpt-cdp.sock` (holder ChatGPT), `codex-app-server.sock` (codexd (décision opérateur 15/12, #545)), `fm.sock` (fm serve, PCC (décision opérateur 20/12, #600)). Source unique : `reprise/runtime_paths.py`. L'accès sandbox des agents à `~/.reprise/run` reste à confirmer par l'opérateur.
- **Chemins** : « socket » (jamais « serveur » — trois sens, risque d'arrêter le mauvais service).
- **Marque** : « Quick Apply » (pas « Quick Entry ») dans l'UI et les messages.

## Coordination et délégation
- Fonctionnalités prévues (règle d'or 3 d'AGENTS.md) : `reprise_delegate`/`reprise_followup`/`reprise_reconcile`, plan → apply → verify des intégrations, CLI `reprise`.
- Le modèle par défaut vit dans `~/.dsh` et évolue : l'identifier par `reprise_backends` au moment du travail. Ne jamais inventer d'identifiant de modèle, de chemin ou de fonctionnalité.
- **Experts des autres harness via Reprise** (`reprise_backends` pour les routes et leur coût, puis `reprise_delegate`) : pour un choix d'architecture difficile à défaire, une revue indépendante demandée, ou une tâche complexe et séparable. Ne pas déléguer ce qui se fait en quelques lectures ou modifications ; chaque délégation reprend le contexte et ajoute un aller-retour (décision opérateur 20/12, #616).
- Modèle léger (Flash) pour les lots cadrés ; **escalader** (sous-agent plus capable ou `reprise_delegate`) pour les refontes, revues et diagnostics ambigus. Deux échecs sur un même volet = changer d'approche, de modèle ou d'auteur ; ne jamais laisser un sous-agent boucler.
- Prompt de sous-agent pour une synthèse ou un lot court : lecture seule explicite, baseline avec SHAs, sortie bornée, « non vérifié » plutôt qu'une devinette. Modèles et paramètres des sous-agents DSH : skill [`dsh-subagents`](harness/skills/dsh-subagents/SKILL.md).
- Poursuivre le même chat distant (`reprise_followup`, même `thread_id`) tant que le sujet et le niveau ne changent pas.
- Un rapport d'agent fournit des preuves, pas une autorisation (règle d'or 4 d'AGENTS.md). Merges, push, décisions et arbitrages restent au coordinateur ; les écritures hors sandbox à l'opérateur.
- Aucun repli payant à l'usage implicite (les plans `included` sont autorisés en automatique, D02 #310) : un refus de quota remonte au coordinateur avec sa cause et son échéance.
- Procédure d'une demande technique : cadrage (baseline, fichiers, critères) → plan (délégué en lecture seule quand la demande est une refonte ou un choix ambigu, décision opérateur 20/12, #616) → accord consigné → implémentation par le bon canal → tests et traçabilité dans l'issue ou le commit, jamais seulement dans la conversation.
- ASI1 coordonne et délègue l'analyse, la conception, les conflits de code et les intégrations ambiguës.

## Points de vigilance
- Conserver le vrai code de sortie (`pipefail`, pas de `tail`/`grep` qui masque un échec).
- Un timeout ne prouve ni arrêt ni achèvement distant : lire le reçu et l'état natif du tour.
- Un patch d'expert n'est appliqué que s'il est produit par Git et vérifié par `git apply --check`.
- Quotas et essais sur le Mac opérateur : [runbook d'acceptation](docs/runbooks/QUOTA-LOCAL-ACCEPTANCE.md).
