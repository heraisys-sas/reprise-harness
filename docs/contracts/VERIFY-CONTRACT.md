# Contrat reprise_verify (#327)

`reprise_verify` exécute **à la place des harness** les tests de ce qu'ils produisent et leur renvoie un **verdict court**. L'exécution est locale et déterministe, sans aucun jeton de modèle. Module : `reprise/reprise_verify.py`. Exposition : façade MCP Reprise (`expert_mcp.py`, à côté de `reprise_delegate`), avec le verdict lu par `wait_result`.

## Entrée

| Champ | Sens |
|---|---|
| `project` | Nom ou UUID du registre des projets. Par défaut : le projet dont un emplacement contient la racine du pont. |
| `worktree` | Chemin absolu : racine, source ou workspace enregistré du projet, `<l'un d'eux>/issues/<n>` (worktree d'issue #299), ou tout autre worktree lié au même dépôt Git, par exemple `workspaces/<agent>/tmp/<sujet>/source` (choix d'agent, à valider, #431). |
| `issue` | Raccourci pour `<workspace du pont>/issues/<n>`. Exclusif avec `worktree`. |
| `level` | `targeted` (défaut) ou `full` (avant fusion). |

Le modèle ne fournit **aucune commande**. Tout argument hors de cette liste est refusé.

La v1 ne vérifie pas une branche sans worktree : elle ne fait jamais de checkout implicite.

Le worktree est refusé dans ces cas :
- c'est un lien symbolique ;
- il est hors des emplacements du projet et n'est pas lié à son dépôt Git ;
- ce n'est pas la racine d'un worktree Git ;
- son `git-common-dir` diffère de celui de l'emplacement de base.

## Commande déclarée (registre des projets)

Colonne `projects.verify_command` (JSON). Elle est ajoutée par une migration sans perte, dans la transaction d'ouverture du registre. Elle se déclare avec `reprise project-verify-set --project-id <id> --config '<json>'`, et se retire avec `--clear`.

```json
{"full": ["{python}", "-B", "reprise/ci_test.py", "--parallel", "8"],
 "cwd": ".",
 "base": "dev",
 "targeted": {"argv": ["{python}", "-B", "-m", "unittest", "{modules}", "-q"],
              "tests_dir": "reprise/tests", "cwd": "reprise/tests"},
 "timeouts": {"targeted": 600, "full": 1800}}
```

- `ci_test.py --parallel` termine par un bilan unique au format unittest, que Reprise sait lire ; les traces des échecs n'y figurent que sous `reprise_verify`.
- Les commandes sont des listes argv, jamais une chaîne shell.
- `{python}` désigne l'interpréteur de Reprise.
- `{modules}` reçoit la sélection targeted. Les noms de modules de découverte (`test_x`) ne s'importent que depuis le dossier des tests, d'où le `cwd` du gabarit.
- Les `cwd` sont relatifs et contenus dans le worktree.
- Délais par défaut : targeted 600 s, full 1800 s. Plafond : 7200 s.

## Sélection targeted (heuristique)

Fichiers modifiés : `merge-base(HEAD, origin/<base> ou <base>)`, plus les changements non commités, plus les fichiers non suivis non ignorés.

| Fichier modifié | Effet |
|---|---|
| `<tests_dir>/test_*.py` | sélectionné (s'il est supprimé : ignoré) |
| autre `.py` de `<tests_dir>` (helper, fixture) | **full** |
| module `.py` ailleurs | `test_<module>.py` + les tests qui l'importent (`import`/`from` ou nom cité entre guillemets) ; aucun → **full** |
| document `.md`/`.rst`/`.txt` | tests qui citent son nom ; sinon ignoré |
| tout autre fichier | **full** |

Le niveau passe aussi en **full** dans ces cas :
- aucun test n'est sélectionné ;
- plus de 60 modules sont sélectionnés ;
- la base est introuvable ;
- aucun gabarit targeted n'est déclaré.

Quand le niveau passe en full, le verdict porte `requested_level: targeted`, `level: full` et `escalation_reason`. On escalade plutôt que de refuser, parce que full est toujours correct, seulement plus coûteux.

Limite : les importations transitives ne sont pas suivies. Un verdict targeted est donc **partiel** (`partial: true`, `selected`/`total`). Lancer full avant la fusion.

## Exécution, durabilité, bornes

- **Job durable.** Une ligne `verify_jobs` dans `<état>/verify.sqlite`. La réponse est `admitted` + `request_key` (`verify-…`) + `next_call: wait_result`.
- **Lanceur.** Un processus détaché (nouvelle session) exécute le job. Il survit à la fin du pont, borné par son propre délai.
- **Récupération.** `wait_result` lit le verdict avec sa propre connexion. C'est sûr pour son thread worker.
- **Job actif dont le lanceur est mort ou dont l'échéance est dépassée.** À la lecture, il passe en `error` (`runner_lost` / `deadline_exceeded`) et son groupe est tué.
- **Doublons et plafond.** Deux demandes pour la même clé pendant un job en cours renvoient le même `request_key`. Au plus 2 jobs s'exécutent à la fois ; les suivants attendent leur tour, dans l'ordre d'admission et au plus une heure. Au-delà de 10 jobs en cours ou en file, la réponse est `busy` (`verify_busy`) (choix d'agent, à valider, #431).
- **Demande faite pendant un tour DSH lancé par Reprise** (#431, demande opérateur 26/12).
  - Le tour reçoit `reprise_verify` et `wait_result` par son overlay, si le projet a déclaré sa commande. Le profil DSH n'est pas modifié.
  - Le temps pendant lequel ses tests sont en file ou en cours ne compte pas dans son délai de 900 s, dans la limite de 1800 s de plus (`verify_wait_seconds` dans le reçu).
  - En mode PTC, un programme DSH est borné à 300 s : attendre par tranches de 240 s au plus.
  - Si l'outil est absent ou refuse, l'agent lance ses tests lui-même et le signale.
- **Groupe de processus.** La commande tourne dans un nouveau groupe. Au délai : SIGTERM, 2 s de grâce, puis SIGKILL. Le groupe est **toujours** tué en fin d'exécution, même après une sortie normale.
- **Descendant sorti du groupe** (`setsid`) : non détectable sans `ps`. C'est signalé `isolation.escaped_descendants: unverified`, jamais supposé absent.
- **Hors slot d'inférence.** `reprise_verify` ne passe ni par le slot d'inférence, ni par le registre de délégation, ni par la substitution de backend.

## Instantané de l'état testé (#431)

- **La commande ne s'exécute jamais dans le worktree.** Après un cache manqué, Reprise fige l'état testé dans `/private/tmp/rvsnap-*` (dossier 0700 avec un marqueur `owner.json` qui nomme le magasin) (décision opérateur 11/12, #431) :
  - par défaut, un **clone APFS** (`clonefile(2)`, copie sur écriture) du worktree ;
  - si `clonefile` répond `EXDEV`, `ENOTSUP` ou `EOPNOTSUPP` (autre volume, autre système de fichiers, Linux), un **export `git archive`** de l'arbre calculé. Toute autre erreur est un refus, jamais un repli.
- **Le mode est toujours nommé** dans le verdict : `snapshot {mode: apfs_clone|git_archive, seconds, fallback_reason?}` (décision opérateur 11/12, #431).
- **`tree_hash`, la base et la sélection targeted sont recalculés sur l'instantané.** Git est interrogé sur la source, avec le commit et l'arbre figés. L'index et les objets temporaires vivent dans l'instantané, et `GIT_OPTIONAL_LOCKS=0` s'applique à tout appel Git. Ni l'index ni le dépôt de la source ne sont écrits (choix d'agent, à valider).
- **Le cache est d'abord consulté sur la source**, sans instantané, puis de nouveau sur l'instantané. Un hit ne coûte donc pas de clone (choix d'agent, à valider).
- **`snapshot.exclude`** (registre) liste des caches à retirer du clone, par exemple `["**/__pycache__"]`. Chaque chemin retiré doit être ignoré par Git, sinon la demande est refusée : `tree_hash` reste égal à `HEAD^{tree}` après `reprise_issue_save` (décision opérateur 11/12, #431).
- **`snapshot.deps`** (registre) liste les dossiers ignorés indispensables, par exemple `[".venv"]`. En mode `git_archive`, un dossier déclaré absent donne `status: error`, `reason: snapshot_without_deps: <dossiers>`. Un projet sans `deps` s'exécute normalement. Ce champ remplace `snapshot.prepare` de la spécification : sous la sandbox (réseau refusé), une préparation ne pourrait pas installer de dépendances (choix d'agent, à valider).
- **Cycle de vie.**
  - L'instantané est supprimé après le verdict, après un hit ou un job dédupliqué découvert sur l'instantané, sur `busy`, sur un échec de lancement et quand un job périmé est récupéré.
  - Les orphelins de ce magasin seul (lus dans le marqueur) sont balayés par la rétention.
  - `worktree` reste le chemin de la source : journaux, regroupement et UI.
- **Limites.**
  - Pour un worktree lié, l'index et `HEAD` sont relus juste après le clone. Une écriture Git dans cet intervalle n'est pas couverte.
  - En mode `git_archive`, l'arbre n'a pas de `.git`.
  - Un programme in-tree est identifié par son chemin relatif, le même dans la source et dans l'instantané.

## Isolation

- **sandbox-exec obligatoire** (`/usr/bin/sandbox-exec`, profil généré pour chaque exécution) :
  - **Réseau.** Le réseau externe est refusé. Le loopback (`localhost`) et les sockets Unix restent permis pour les tests locaux, sauf la connexion à quatre ports de services : 8778 (compaction), 9222 et 9333 (débogage Chrome et Claude Desktop) et 3000 (IronClaw).
  - **Écriture.** Elle n'est permise que dans l'arbre de l'instantané (jamais dans la source ni dans la racine de l'instantané, #431), un TMPDIR dédié (`/private/tmp/rv-*`, chemin court pour la limite AF_UNIX) et les périphériques usuels (`/dev/null`, `/dev/fd`, tty).
  - **Lecture refusée** sous le HOME réel et sous `$HOME` : `~/.dsh`, `~/.claude*`, `~/.codex`, `~/.reprise`, `~/.ssh`, `~/.gnupg`, `~/.aws`, `~/.config/gh`, `~/.netrc`, `~/Library/Keychains`, `~/Library/Application Support/Reprise`. Elle est aussi refusée pour les **autres workspaces** du projet.
  - **Réautorisations.** Le worktree, le TMPDIR, le `git-common-dir` et le préfixe de l'interpréteur de Reprise restent lisibles.
  - **Trousseau.** Le `mach-lookup` vers `com.apple.SecurityServer`, `securityd`, `secd` et `trustd.agent` est refusé.
- **sandbox-exec indisponible ou en échec au démarrage** : `status: error`, `reason: isolation_unavailable`, `isolation.kind: none`. Il n'y a **jamais** d'exécution non isolée silencieuse. Le mode `isolation='none'` n'existe que pour les tests unitaires du module, et n'est pas accessible depuis MCP.
- **Environnement en liste blanche** (`PATH`, `LANG`, `LC_*`, `TZ`) :
  - `HOME` et `TMPDIR` sont temporaires ;
  - `PYTHONDONTWRITEBYTECODE=1` et `PYTHONNOUSERSITE=1` sont fixés.

  Ce sont les conventions de `ci_test.py` (HOME jetable, `-B`), dont le lanceur n'est pas réutilisé tel quel : il fixe son propre dossier de tests et n'a pas de cache par arbre, seulement `--reuse-log` par âge.
- **Champ `isolation`.** Le verdict porte `isolation {kind, network, home, env, escaped_descendants}`. La doc et l'UI ne disent « isolé » **que si `kind = sandbox-exec`**.
- **Programme du worktree.** Si `argv[0]` résout dans le worktree (par exemple `./run-tests.sh`), il n'est jamais lancé hors sandbox : sa version est notée `in-tree`, et son contenu est déjà couvert par `tree_hash`. Un chemin relatif se résout depuis le `cwd` d'exécution.
- **Git.** Les appels Git de Reprise (empreinte, base) neutralisent `core.fsmonitor` et `core.hooksPath`, et ignorent les `GIT_*` hérités. Les filtres `clean` déclarés dans la config du dépôt (côté opérateur) restent actifs.
- **Conteneur** : plus tard (#313).

## Empreinte et cache

- **`tree_hash`** est l'identifiant d'arbre Git réel de l'état testé : HEAD, index, fichiers modifiés non commités et fichiers non suivis non ignorés.
  - Il est calculé avec un index copié et un magasin d'objets temporaire. Le magasin réel sert d'alternate, en lecture seule : **rien n'est écrit dans le dépôt**.
  - Il est égal à `HEAD^{tree}` après un `reprise_issue_save` du même état (`git add -A`).
  - Les fichiers ignorés n'en font pas partie.
- **Clé de cache.** Projet, `tree_hash`, niveau et `command_sha`. Le `command_sha` couvre l'argv résolu (sélection comprise), le `cwd`, le niveau et l'interpréteur (chemin réel + `--version`).
- **Réutilisation.** Un verdict full du même arbre et du même interpréteur répond aussi à une demande targeted.
- **Statuts mis en cache** : `passed`, `known_failures`, `failed` et `flaky`. Jamais `error` ni `timeout`, qui viennent de l'infrastructure.
- **Verdict renvoyé du cache** : `cached: true`, sans réexécution.

## Verdict (compact)

`status` (`passed|known_failures|failed|flaky|error|timeout`), `level`, `requested_level`, `escalation_reason?`, `partial`, `selected`, `total`, `counts {tests, failures, errors, skipped}`, `failures[{test, excerpt}]`, `failed_tests`, `flaky_tests?`, `regressions?`, `preexisting_failures?`, `unnamed_failures?`, `imputation`, `duration_s`, `tree_hash`, `command`, `cwd`, `interpreter {path, version}`, `isolation`, `exit_code`, `cached`, `notify?`.

Bornes :
- au plus 8 échecs ;
- extrait de 20 lignes et 400 caractères au plus ;
- environ 3000 caractères au total, `failures_omitted` au-delà.

Le verdict reste ainsi sous la limite de transport compacte de `wait_result` (7000 octets).

## Flaky et imputation (fiabilité, #325)

- **Flaky.** Les tests en échec sont relancés **une fois**, dans le délai restant, avec le gabarit targeted. S'ils passent tous, le statut est `flaky` et aucune imputation n'est faite. Sinon, ceux qui ont passé sont listés dans `flaky_tests`.
- **Imputation.** Seules les **régressions par rapport à la base** sont imputées. Les échecs déjà présents sur `merge-base` sont exclus.
  - Leur connaissance vient du cache, ou d'une exécution bornée d'une copie `git archive` de la base dans le TMPDIR, sous la même sandbox.
  - **`known_failures`** (`imputation: preexisting`) : des tests échouent, mais tous échouent déjà sur la base. Ils restent listés dans `failed_tests` et `failures`, et comptés dans `preexisting_failures` (choix d'agent, à valider, #431).
  - **`failed`** : au moins une régression, listée dans `regressions` et montrée en premier dans `failures`, ou comparaison impossible.
  - Un échec sans nom de test (lot interrompu, sortie tronquée) pose `unnamed_failures: true` : sans régression nommée, le verdict reste `failed` avec `imputation: base_unknown`.
  - `error`, `timeout` et `flaky` sont exclus (`imputation: excluded`).
  - Base inconnue, ou suite de la base interrompue avant de nommer ses échecs : `imputation: base_unknown`.
  - Le résultat de la base est gardé en cache : elle n'est testée qu'une fois pour toutes les demandes qui la partagent (#431).
- **Observation.** Chaque verdict délivré, du cache compris, est enregistré dans `verify_observations` : harness appelant, `clientInfo.name` de `initialize` (déclaratif, non authentifié), statut, niveau, `imputable`, `regressions`, `notify`. Ces observations servent à #325 et au futur registre des affirmations.

## Notifications (champ `notify` ; l'UI viendra plus tard)

- `full_failed` : échec d'une vérification full (avant fusion ou finish).
- `repeated_failures_no_progress` : trois échecs consécutifs du même harness sur le même worktree, sans baisse du nombre d'échecs.
- `repeated_infrastructure_failure` : `error` ou `timeout` répétés sur le même worktree.

## Rétention et masquage

- Les verdicts compacts et les observations sont gardés **90 jours**.
- Les journaux complets ne sont gardés que pour les exécutions non `passed` :
  - les **5 derniers par worktree** ;
  - pendant **7 jours** ;
  - dans `<état>/verify-logs.noindex/` (0700, fichiers 0600) ;
  - purgés quand leur worktree disparaît.
- Les extraits et les journaux sont **masqués avant stockage et avant renvoi** :
  - jetons de motifs connus (`ghp_`, `github_pat_`, `sk-`, `xox*`, `AKIA…`, `Authorization: Bearer`, `token=`/`password=`…) ;
  - chemins sous HOME remplacés par `~`.

## require_verify (#299)

- **`reprise_issue_save`** : désactivé par défaut. Il s'active par appel (`require_verify: true`) ou par l'intégration (`reprise_gh_mcp --save-require-verify`). Le dernier verdict de l'arbre courant (tout niveau) doit être `passed`. Le contrôle est fail-closed : base absente ou aucun verdict, et c'est un refus `VerifyRequired`.
- **`reprise_issue_finish outcome=done`** : **actif par défaut**, niveau **full**. Seul l'opérateur peut le désactiver (`--no-finish-verify`) ; le modèle ne le peut pas. Il ne bloque jamais un harness dépourvu de l'outil :
  - **Projet sans commande déclarée** (ou sans registre) : `finish` passe, et le reçu porte `verify: not_configured`.
  - **Commande déclarée, verdict full `passed` du même arbre en cache** : `finish` passe, avec `verify: passed`.
  - **Commande déclarée, aucun verdict exploitable** (rien, `error` ou `timeout`) : `finish` **lance lui-même** la vérification full et refuse avec `verify_pending`. Le refus porte la `request_key` `verify-…`, que l'agent suit avec `wait_result` avant de rappeler `finish`. Une vérification déjà en cours rend la même clé.
  - **Verdict `known_failures`** (ou `failed` avec `imputation: preexisting`, verdicts en cache plus anciens) : `finish` passe, avec `verify: preexisting_failures` (choix d'agent, à valider, #431). Quelques tests ne peuvent pas passer dans le bac à sable (`ps`, trousseau) : ils sont signalés, sans bloquer.
  - **Autre verdict `failed`, ou `flaky`, en cache pour l'arbre courant** : refus `verify_failed`, avec un résumé des tests en échec. Il n'y a pas de relance en boucle : seul un nouvel arbre, enregistré après correction, relance une vérification.
  - **Plafond de jobs atteint** : refus `verify_busy`.
  - **Registre illisible** : refus `VerifyRequired` (fail-closed).
- **Moment du contrôle.** Il a lieu avant toute écriture et avant `begin_op` : un refus ne consomme pas la clé d'idempotence. Le rejeu d'une clé déjà réussie rend son résultat. `finish` vérifie d'abord que tout est enregistré, et ne lance jamais la vérification d'un arbre non enregistré.
- `flaky` ne vaut pas `passed`. `known_failures` non plus, sauf pour `reprise_issue_finish` comme décrit ci-dessus.
- **Même état des deux côtés.** Les intégrations gérées DSH et Claude Desktop transmettent à l'entrée `reprise-gh` `--verify-state`, égal au `--state` (ou au `--expert-state`) du pont. Une entrée antérieure sans ce paramètre est signalée à la vérification (`update_required`, `missing_verify_tools`, `gh_verify_state_missing` pour Claude Desktop). Il faut alors relancer plan/apply.

## Exposition

- **Façade Reprise.**
  - Outil `reprise_verify` ; `wait_result` route les clés `verify-…`.
  - `reprise_backends` déclare `verify {tool, enabled, levels, result, isolation, command_source}`.
- **Clients.**
  - Claude Code (sans `--tools`) voit l'outil.
  - DSH le voit par la sélection gérée (`harness_integration.VERIFY`).
  - Codex le reçoit par le complément de `--tools` de `codex_config_update`.
  - Claude Desktop le voit via `claude_mcp.OUTBOUND`. Cette façade n'expose pas `wait_result` : un nouvel appel identique rend le verdict en cache une fois le job fini.
- **Installations existantes.** Elles dérivent jusqu'au plan/apply : `harness-integration-verify` renvoie `update_required: true` et `missing_verify_tools: ["reprise_verify"]`.
- **Voie opérateur.** `reprise verify --project-root <emplacement> [--worktree <chemin>] [--level full] [--state <état>]` soumet puis attend le verdict. C'est le même service, avec la même sandbox et le même cache, et l'observation est attribuée à `operator`.
- **Réseau.** La vérification n'en exige aucun. Le réseau externe est bloqué par la sandbox. Un test qui en dépend échoue de façon visible : il n'est pas sauté silencieusement.

## Évolution cible : vérifieurs pluggables (non implémentée)

Voir [SUPER-TEAM-WORKFLOW](../specs/SUPER-TEAM-WORKFLOW.md) (#653) pour la généralisation de `verify_command` en liste `0..N` de vérifieurs déterministes hors LLM (`kind: argv | builtin | none`) couvrant les projets non-code et hybrides (graphisme, administratif, comptabilité, éditorial). Aucune règle ci-dessus n'est modifiée à ce stade.
