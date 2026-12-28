# Build autonome et CI légère

Le build à utiliser pour les vérifications produit est celui de `release_build.py`, pas le lancement de développement de `native-install --open`.

```sh
python3 reprise/release_build.py build --runtime-archive /chemin/archive-python-epinglee.tar.gz
sh reprise/relaunch
```

La commande de build affiche le chemin exact `reprise/builds/EMPREINTE/Reprise.app`. Elle copie les sources dans une zone temporaire `reprise/builds/.work-*` (publication atomique par renommage ; `REPRISE_RUNTIME_CACHE=off` et `REPRISE_NATIVE_CACHE=off` désactivent respectivement les caches locaux de runtime extrait et de binaires Swift/App Intents, choix d'agent, à valider), construit les six binaires (en parallèle) et le runtime épinglé, déplace le bundle et vérifie le CLI sur un HOME/registre jetable. Elle refuse une source modifiée pendant le build et publie dans un nouveau répertoire sans remplacer un bundle ouvert. Le bundle contient `Contents/Resources/build-evidence.json` : commit observé, empreinte exacte des sources (y compris changements locaux), empreintes du bundle et preuve du smoke CLI. Le commit seul ne prouve donc pas un arbre propre.

`relaunch` vérifie les sources et l’intégrité du bundle avant ouverture sans arguments de développement et active l’instance déjà ouverte depuis ce même chemin de bundle (`lsappinfo find bundlepath=`, puis `open -a`) ; sinon il lance ce bundle (`open -n -a`) ; aucun daemon ni réglage d’automatisation n’est modifié. Le lancement normal de Reprise peut fermer une autre instance Reprise (comportement de l’application), sans toucher à Codex/Harness/Claude. Aucun lancement n’est inclus dans la compilation ou la CI. En cas de build périmé, reconstruire. Les anciens builds sont conservés ; aucune purge automatique. Ils s'accumulent (~80 Mo chacun) dans les clones des workspaces (`*/reprise/builds/*/Reprise.app`) et restent indexés par Spotlight, qui affiche alors plusieurs « Reprise » ; la purge se fait avec `bash tools/disk-cleanup.sh` (simulation sans argument, `--apply` pour supprimer) depuis un Terminal natif : la sandbox des agents refuse la suppression des binaires signés (mesure du 22/12/2026 : 32 builds ≈ 2,5 Go, 30 backups ≈ 2,5 Go). (choix d'agent, à valider)

`restart-chain --runtime-archive FILE` construit puis lance ce parcours autonome. `restart-chain --no-build` lance seulement un build courant vérifié. Il ne redémarre plus Quick Apply par défaut. `--server` reste une action explicite sur le daemon Quick Apply ; `--development` conserve la chaîne historique et son lancement avec arguments. Dans ces deux modes explicites, l’état par défaut est `~/Library/Application Support/Reprise/state` ; un override volontaire `REPRISE_STATE` reste possible. Aucun de ces scripts ne redémarre le planificateur ; `codexd`, enfant de l'application, est relancé avec elle (décision opérateur 15/12, #545). Les intégrations MCP/planificateur utilisent leurs propres releases et nécessitent une mise à jour explicite depuis Intégrations ; compiler la GUI ne les met pas à jour silencieusement. (Procédure historique de migration des sockets #323 archivée : `archive/docs-20261220/docs/runbooks/RUN-SOCKETS-MIGRATION.md`.)

## GitHub Actions

`.github/workflows/reprise.yml` : trois jobs (`linux-tests`, `tests` et `test-build` sur `xcode-27` ARM64, #547), changements `reprise/**`, `tools/**`, `harness/**` ou workflow ; événements push (toutes branches), PR, nuit et manuel. Concurrence annulant les exécutions remplacées, délai 20 minutes par job, permissions `contents:read`, aucun secret de signature/déploiement. Pas de runner persistant sur le poste utilisateur. Le choix du runner correspond au minimum Foundation Models : [référence GitHub](https://docs.github.com/en/actions/reference/runners/github-hosted-runners).

Seule l’archive officielle Python est mise en cache avec une clé liée au verrou ; son SHA est revérifié même après cache. Suite unittest via `ci_test.py` sur HOME jetable : chaque shard utilise désormais l’interpréteur CPython réellement extrait de l’archive épinglée, et non le `python3` fourni par l’image runner. `REPRISE_TEST_RUNTIME_ARCHIVE` explicite est obligatoire et vérifié (SHA-256) en CI ; une archive absente ou invalide provoque un échec, sans repli silencieux. Le cache d’extraction local est protégé par verrou et un marqueur d’empreinte. Le workflow conserve le test d’archive opt-in, la compilation sans `--open`, le contrat natif et le smoke CLI relogé. Pas de test GUI, de génération Foundation Models, de connexion compte ou d’inférence payante.

Répartition Linux / macOS (#286) :

| Job | Déclencheur | Commande |
|---|---|---|
| `linux-tests` (`ubuntu-24.04`, Python du runner) | chaque push et PR | `ci_test.py --guard-skips` : suite complète ; échoue si un test sauté sort de la sélection macOS ; puis `unittest discover -s tools/tests` (#285) |
| `tests` macOS, sélection | push sur `dev` | `ci_test.py --macos-only` : modules contenant un saut conditionnel (`skipIf`/`skipUnless`/`skipTest`/`support_portability`), puis `test-build` |
| `tests` macOS, 4 shards | PR vers `main`, nuit (`schedule`), `workflow_dispatch` | `ci_test.py --shard-index i --shard-count 4`, puis `test-build` |

Répartition des shards : `partition_modules` équilibre selon les durées murales par module de `reprise/tests/ci_durations.json` ; un module absent du fichier est estimé (nombre de tests × médiane par test) et listé à chaque run. Après ajout de modules lents, régénérer par `python3 reprise/ci_test.py --record-durations 8`, qui n'écrit rien si un module échoue seul. (choix d'agent, à valider, #423)

Un test propre à macOS se déclare par un saut conditionnel par capacité (`reprise/tests/support_portability.py`) ; un saut levé depuis un module qui n'en contient pas fait échouer le job Linux. La suite macOS complète reste le filet contre les écarts Linux/macOS (interpréteur épinglé, `/private/tmp`, APFS, `AF_UNIX`). Les branches autres que `dev` n'ont que le job Linux par push ; lancer `workflow_dispatch` pour une vérification macOS complète.

Le job livre un ZIP du bundle exact et son SHA256, nommés par commit, rétention sept jours. Ce sont des artefacts de validation non notarialisés ; aucun auto-déploiement, publication GitHub Release ou installation sur la machine réelle. La signature stable, notarisation, compte macOS vierge et validations UI/quotas/reprise métier restent distincts. Les exécutions hébergées consomment les minutes Actions selon le forfait du dépôt.

## Protection de la branche `dev` (#817)

Audit vérifié le 28/12/2026 sur `heraisys-sas/reprise-harness` (`#817`, `(choix d'agent, à valider)`) :

- **Constat PR #802 (`harness/762-dsh-acp-conteneur`, `5a2d051b`)** : aucun run GitHub Actions n'a été déclenché pour `5a2d051b` (`total: 0`, `statusCheckRollup: []`) alors que le commit précédent avait un run `push` rouge (`52189866891`). La PR était en conflit avec `dev` avant d'être remplacée par #807 ; GitHub ne déclenche pas `pull_request` sur une PR non fusionnable (`CONFLICTING`).
- **État mesuré de `dev`** : `enforce_admins: true`, `allow_force_pushes: false`, `allow_deletions: false`, `required_conversation_resolution: true` ; **aucun** `required_status_checks`, **aucun** `required_pull_request_reviews` et **aucun** ruleset (`[]`).
- **Point d'attention avant d'activer `required_status_checks`** : `reprise.yml` (`linux-tests`), `docs.yml` et `ansible-deploy.yml` utilisent des filtres `paths:`. Rendre `linux-tests` obligatoire tel quel bloquerait indéfiniment toute PR purement `docs/**` ou `experiments/**` (ex. #845). Seul `scanners` (`security.yml`) tourne sur toutes les PR.
- **Recommandation** : avant d'exiger `linux-tests` côté GitHub, soit ajouter un job synthétique toujours exécuté (`ci-gate` / chemin sans filtre), soit exiger uniquement `scanners` + `strict: true` (rebases sur `dev` avant merge) en complément de la porte `reprise_gh_merge` (qui refuse déjà les PR en conflit, sans revue croisée ni CI verte sur le `head_sha` exact).
