## 0.5.0 — Super Team, Pilotage enrichi, Clients MCP et metaaid supervisé

*Release couvrant les fusions dans `dev` du 29 au 31/12/2026 (20 PR) ; faits saillants :*

### Pilotage
- Pilotage : les calculs sont faits par Reprise, pas par le modèle ; le calcul effectué s'affiche sous la réponse (#810 / #811).
- Pilotage : routes, quotas, demandes, diagnostic, tests, essai d'une route et mémoire du projet, lus par Reprise sans passer par ASI1 (#812 / #813).
- Pilotage : « fais relire ce projet par Codex » part à l'agent nommé, sans validation sauf route payante ; « reprends la tâche coupée » repose la question interrompue (#812 / #815).
- Pilotage : relancer un service ou changer la première route d'un type de travail, avec avant, après et un bouton pour valider (#812 / #816).
- Pilotage : calculatrice et outils dans tous les modes ; nouvelle conversation en Automatique ; le modèle local garde plus de demandes simples et le chat dit pourquoi il passe la main ; issues et PR ouvertes lues par Reprise (#812 / #841).
- Pilotage : bandeau « Avancement des étapes » (`PilotageAvancement.swift`) affichant étape (`etape:`) et phase (`phase:`) des issues suivies, avec déplacement par le chemin audité du Kanban et confirmation Touch ID liée au `sha256` (#851 / #852). À confirmer visuellement dans `Reprise.app`.

### Super Team (`#653`)
- Lot A : alignement des gabarits et personas par défaut (`Relecteur (Meta AI → ChatGPT)`) sur Super Team et #827 (#856).
- Lot B : `super_team_runner.py` (preflight G1 fail-closed, `run_review_panel` à contexte vierge, vote anonyme déterministe et `report_sha256`) (#858).
- Lot C : `super_team_lanes.py` (voies disjointes, périmètre post-tour, détection de collisions) et `super_team_ship.py` (archive d'export déterministe `0o444` et signature opérateur G3) (#859).
- Lot D : CLI `reprise super-team` avec garde de présence opérateur (`operator_presence`) sur `signoff-record`, validation de requête scellée et JSON strict (#860).
- Lot E : badges `execution_mode` / contexte vierge / `ship_policy` / `max cycles` dans `PhasesView` et onglet `Super Team` en lecture seule dans `TemplatesPage` (#862).

### Interface macOS, services et mises à jour
- Carte « Clients MCP et releases » dans `ServicesPage` (`reprise/client_releases.py`, `reprise client-releases`) : détection des versions chargées par client, validation stricte des chemins/`CFBundleIdentifier` et rechargement propre (#865 / #866).
- `metaaid` intégré comme 5e service enfant supervisé de `Reprise.app` (verrou commun, `legacy_launchagent_running()` fail-closed distinguant sortie propre `KeepAlive`, chemin `bridge_root` lu dans `connections/metaai.json`) (#564 lot 3 / #867).
- `metaai_bridge_watch.py` : déduplication de `handle_task_visible()` et des erreurs JSON répétées dans `consume_inbox()` (`_SEEN_INBOX`), mettant fin à la croissance continue de `metaaid.log` (#868 / #869).
- Service Apple `container` : cause d'échec mémorisée et purgée dès que le service est observé actif par `ready()` ; délai de réessai automatique ramené de 5 à 2 min (#823, #825 / #826).
- Mises à jour : isolation de `app-before.app` de Spotlight/LaunchServices et nettoyage idempotent des reçus remplacés (#672 / #853).

### Protection G1 et DSH
- DSH lancé par Reprise ne demande plus de titre de conversation (`session-title-llm`) à une route facturée à l'usage (#843 / #844).
- Recherche web DeepSeek (`web-search-deepseek`, `web-deepseek-api`) coupée hors route DeepSeek dans `dsh_expert.overlay_text()`, et désactivation des deux entrées (plus `session-title-llm`) dans `dsh_vm.write_home()` (#863 / #864).

### Revues croisées
- `reprise gh record-review --presence` transmet désormais le SHA-256 complet (64 caractères hexadécimaux) à `operator_presence.confirm()` au lieu d'une valeur tronquée à 16 caractères (#870 / #872). À confirmer avec Touch ID après déploiement.

### Essai ACP natif
- Corrections des faux échecs de `dsh` et `agy` dans `experiments/acp/` (`AgentTimeout` distinct de `AgentGone`, `turn_timeout` à 1200 s pour `agy`, détection `agent executor error:`, lecture de `configOptions` G1, `seen['over']`, rapprochement par chemins absolus et `_fold_code()` pour `run_code`) (#855 / #857). Critère réel `agy` restant à confirmer.

## 0.4.1 — routage par tâche, durcissement ACP, revues vérifiées et interface opérateur

*Release couvrant les fusions dans `dev` du 28 au 29/12/2026 ; faits saillants :*

### Routage et délégation
- Routage automatique par type de tâche (`metaai → chatgpt` pour `batch`/`review`, `dsh` pour les actions) et `populate_from_quota` dans `reprise_quotas` (#827 / #828).
- `claude-code` : correction de la troncature en tête sur `max_tokens` (`CLAUDE_CODE_MAX_OUTPUT_TOKENS=32000`, `stream-json` fail-closed) (#808 / #829).
- Délégation de revue : worktree d'issue pour `dsh`/`autoclaw`/`codex` et snapshot APFS nettoyé en lecture seule pour `claude-code` (#830 lots A et C / #831).
- `reprise_backends` expose `workspace_git` (dérive locale hors ligne vis-à-vis de `origin/dev`) et `wait_result` lit `expert.sqlite` pour les délégations non-Desktop (`codex`) (#820 / #846).
- DSH PTC : limite des programmes portée à 300 s dans le profil de référence (#842).
- Antigravity CLI : une délégation peut écrire et lancer des commandes, dans le seul dossier du projet. Une action refusée n'arrête plus le tour sans réponse : Reprise relance une fois, puis nomme l'action (#814). À confirmer sur le Mac.

### Revues croisées et notifications
- Enregistrement vérifié dans `gh_reviews` des revues croisées issues de `expert.sqlite` (`reprise gh record-review --presence`) (#804 / #835).
- Revues Meta AI : `wait_seconds`, push MCP `notifications/message` et notification durable `delegation_notifications` (#832 / #836).
- Auto-revue : contexte `±25` lignes autour des hunks et `stream-json` fail-closed (#830 lot B / #837).

### Sécurité, ACP et CI
- Conteneur `dsh-acp` durci : digest `node:22-slim@sha256:c88745c2…`, `USER node` (`/home/node/.dsh`), `/opt/*` en lecture seule, `safe.directory /essai-work`, 32 paquets Python vérifiés via `--require-hashes --only-binary=:all:` (`requirements-mcp.lock`), verrou `flock`, allowlist auth (`#13`), `_validate_agy_oauth()` (`#14`), filtre `essai_acp.py` durci (`DS-0002` éliminé sur `experiments/acp/container/Dockerfile`) (#809 / #845).
- Audit PR #802 et état de protection de la branche `dev` documentés dans `docs/runbooks/BUILD-AND-CI.md` (#817 / #847).

### Interface macOS et quotas
- Jauges Claude : Reprise fait relever le quota par Claude Code toutes les 7 minutes environ (données de `/usage`, sans tour de modèle ni coût), au lieu d'attendre qu'une app Claude le fasse. Un relevé plus ancien reste en jauge, atténuée et datée (#612 / #834). À confirmer sur le Mac, depuis le service planifié.
- « Réseau des agents » : alignement strict `StatusTone` et `setup_check` (#821 / #822), vue étroite lisible avec une boîte par harnais (#833 / #839), libellé « Configuré » neutre (`checkmark.circle`) distinct de « À faire » orange (#840 / #848).
- Cartes `DeliverySignalsCard` et `OperatorActionsCard` (`OperatorControls.swift`) (#838).

## 0.4.0 — durcissements sécurité, analyseurs CI, sessions MCP et délégation multi-canaux

*Release couvrant les fusions dans `dev` du 23 au 28/12/2026 ; faits saillants :*

### Sécurité et CI
- CI sécurité `.github/workflows/security.yml` : 8 analyseurs (`gitleaks`, `ruff`, `bandit`, `mypy`, `semgrep`, `trivy`, `shellcheck`, `actionlint`) avec empreintes SHA-256 épinglées et artefacts expurgés (#792 / #793).
- Durcissements des modules Python critiques (`reprise_gh_pulls`, `artificial_analysis_adapter`, `reprise_verify`, `reprise_gh_autoreview`, `dsh_relay`, `perimetre_guard`, `reprise_gh`, `websocket_transport`, `openrouter_adapter`, `external_rankings`, `reprise_gh_actors`) (#794 / #796).
- `test_autoclaw_expert.py` : répertoire d'état `0700` et nettoyage `addCleanup` sous `xcode-27` (#800 / #801).

### Application
- Pilotage : le modèle Apple local répond d'abord, puis ASI1 si besoin ; conversations gardées sur le Mac, mise en forme, bouton Arrêter (#725 / #726, #727).
- Pilotage : les « Instructions données au modèle » d'un persona sont enfin envoyées, une fois par fil (#741).
- Page Sessions : sessions Claude Code lancées hors Reprise signalées (#690 / #691).
- Le service Apple `container` démarre à l'ouverture de Reprise (#719).

### Compaction DSH
- asi1 compacté par Reprise à 80 % de la fenêtre, élagage de DSH en dernier recours (#694 / #695), avec 30 000 tokens de messages récents gardés (#335 / #732). Le profil DSH déjà en place se modifie à la main ([guide](docs/integrations/harness/REPRISE-CHECKPOINT-COMPACTION.md)).
- La consigne de compaction de DSH 0.3 n'entre plus dans le checkpoint (#335 / #731).

### Délégation
- Pool de sessions Codex gardées ouvertes derrière MCP, file FIFO bornée et réponses au fil de l'eau (`reprise_stream`) (#781 / #782) ; métriques associées dans `reprise delegation-report` (#783 / #784).
- Déblocage des sélections multi-issues (`number` optionnel dans `reprise_issue_save`/`finish`, `reprise work list` / `release`) (#774 / #778).
- Backend `autoclaw-app` : l'app AutoClaw vient chercher les demandes de Reprise avec sa tâche planifiée et rend la réponse, sur son propre crédit. `reprise autoclaw-app setup` affiche ce qu'il faut ajouter dans l'app ([contrat](docs/contracts/AUTOCLAW-APP.md)) (#779). À confirmer sur le Mac.
- Backend `remote-ssh` : confier une demande à un agent installé sur une autre machine, par SSH, avec une fiche par machine. `reprise remote-agent container` prépare un container local avec DSH et ASI1 ; la clé du modèle reste sur le Mac ([contrat](docs/contracts/REMOTE-SSH.md)). Ce container est joint sans port ni réseau local (#770). À confirmer sur le Mac.
- DSH 0.4 : profil de référence sans les plugins `workflow`, supprimés par DSH, et `retainTail` ajouté pour garder les messages récents au compactage (profil de référence et délégations). Le profil déjà en place se modifie à la main ([guide](docs/integrations/harness/REPRISE-CHECKPOINT-COMPACTION.md)).
- Les sessions DSH lancées par Reprise (Pilotage, `reprise_delegate`) reçoivent les outils Reprise du demandeur ; GitHub en lecture seule pour l'opérateur (#754). Elles peuvent aussi ouvrir une autre session DSH : trois sauts et trois sessions DSH au plus (#767).
- La limite de sessions simultanées par agent est tenue : un pont qui démarre n'efface plus le créneau d'un tour en cours (#767).
- Antigravity CLI : un délai dépassé dit si les serveurs gratuits de Google sont saturés (503) ou si le quota est atteint, au lieu d'un simple délai (#767).
- AutoClaw : la commande de connexion crée d'abord le secret privé (fichier 0600) dont AutoClaw2 2.9.1 a besoin pour chiffrer l'identification, faute d'accès au Trousseau (#767). À confirmer sur le Mac.
- DSH : un appel `run_code` sans `description` (oubli fréquent d'ASI1) n'échoue plus ; Reprise remplit ce libellé, dans l'app DSH et dans les délégations.
- DSH : mode PTC rétabli dans les délégations (le modèle groupe ses outils dans un programme) ; DSH 0.3 avait renommé le réglage et l'ignorait. Le reçu signale désormais une entrée de configuration ignorée.
- Dossiers acceptés dans `paths`, `request_key` générée si elle manque (#682 / #684).
- Revue d'une issue sans worktree : Reprise crée le dossier, envoie aussi une revue de cadrage sans code, et retire le dossier si l'expert ne répond pas et n'y a rien laissé (#740).
- DSH : 900 s par tour et session conservée après une coupure (#696 / #697) ; réponse terminée rendue sans attendre (#701 / #702) ; crédit épuisé signalé et Morph exclu (#706 / #707) ; commande en cours arrêtée avec le tour (#711 / #718).
- `antigravity-cli` : modèle fixé à chaque délégation (#698 / #699). Antigravity peut confier une implémentation à Claude Code (#692 / #693).
- Reçus : `work_completed` devient `turn_completed`. Le champ dit que le tour est terminé, pas que le travail demandé est livré (#797).
- Classe « exigeant » : avertir au lieu d'écarter les routes (#728 / #729).
- Photos Git des dossiers d'issue avant et après chaque tour de Claude Code, reprise par un autre agent (`reprise work restore`) et ménage horaire des dossiers créés par Reprise devenus inutiles (#299, [spec](docs/specs/PHOTOS-ISSUE.md)). Le ménage, le retrait après un tour sans réponse et `reprise work gc` gardent un dossier qui contient des fichiers ignorés par Git, hors caches (#746, #740). À confirmer sur le Mac.
- `reprise delegation-report` : devenir des délégations (#700 / #703, #705), processus restés après un tour (#711 / #715), livraisons à vérifier (#723 / #724).
- Les tests qui échouaient seulement dans le bac à sable de `reprise_verify` y passent, ou y sont sautés avec leur raison (Trousseau, `ps`, fichier des conversations du Pilotage) (#431).
- `reprise_verify` : statut `known_failures` quand tous les échecs existent déjà sur la base ; `failed` montre les régressions en premier (#431).

### GitHub et revue croisée
- Plafond de cycles de revue croisée automatique porté de `2` à `3` tours (`MAX_AUTO_REVIEW_CYCLES`, `super_team_model.MAX_CYCLES`, `docs/specs/SUPER-TEAM-WORKFLOW.md`) (#803 / #805) ; suivi de l'enregistrement des revues croisées vérifiées dans `gh_reviews` (hors Meta AI sur `sensitive_path`) : #804. Incident de troncature `claude-code` suivi dans #808.
- Opération CI typée et bornée `reprise_gh_rerun_failed` (#764 / #775).
- Revues de PR par Meta AI enregistrées par Reprise : `reprise gh request-review` (#663 / #734).
- Le message de blocage d'une fusion ne conseille plus `reprise_delegate` (#270 / #733).
- Outils d'issue de Reprise pour Claude Desktop : `--gh-workspace` (#299 / #717).

### Isolation (#313)
- Missions DSH en micro-VM, désactivées par défaut (#713), clé dans le Trousseau (#716). Les missions sont désormais rangées dans `workspaces/dsh-vm/` ; une configuration existante est à recopier ([emplacements](docs/contracts/DSH-MICRO-VM.md)) (#730).
- Serveur ACP DSH dans un Apple Container (`experiments/acp/container`, `REPRISE_ACP_DSH_CONTAINER`), intégré sans régression sur `reprise/dsh_expert.py` et avec gardes de volume/modèle/rapport `non mesuré` (#762 / #802 / #807 ; suivis `trivy` et `DS-0002` dans #809).
- Tests du worker Claude Code dans une image avec `git` (#704) ; connecteur Desktop Commander en micro-VM (#720).

### Installation et documentation
- Playbooks et rôles Ansible réécrits avec défauts opérationnels (#788 / #789).
- `OPENTELEMETRY.md` v0.9.1 et 4 transpositions non neuronales inspirées de LLM-JEPA (#790 / #791) ; `README.md` d'orientation par répertoire (#786 / #787).
- `deploy/installer` accepte une première installation sur un Mac neuf (#722) ; prérequis réécrits (#721).
- Le bouton « Régénérer » des copies d'app fonctionne de nouveau (#681).


## 0.3.2 — délégation asynchrone, revue par issue et page Jetons & accès

*Release couvrant les fusions dans `dev` du 21 au 23/12/2026 ; faits saillants :*

### Délégation et revue
- Revue par issue : `issue: <n>` joint le diff et les fichiers du worktree pour tous les experts ; `paths` est désormais transmis à ChatGPT, Meta AI et Antigravity ; `review_source` nomme ce qui a été relu ou écarté (#675 / #676). À confirmer avec de vrais experts.
- Délégation asynchrone uniforme (dsh, autoclaw, claude-code) : `return_mode=receipt`, `wait_result`, `wait_seconds` et `verify` (#646 / #655, #666).
- `reprise-dsh` ouvert à tout Reprise, avec garde anti-cycle et profondeur maximale de 3 sauts (#661 / #662).
- Super Team : spécification, enveloppe de passation, `fresh_context`, modèle multi-domaines et disjonction des lots (#653 / #654, #659, #664).

### reprise-gh et revue croisée
- `reprise_gh_read` : pagination sans perte (#663 / #665), `next_arguments` à renvoyer tel quel et refus d'un `offset` placé dans `path` (#674).
- Revue croisée automatique : cause exacte des verdicts illisibles journalisée (#656 / #657), formats de verdict français acceptés et libellés inconnus rejetés (#667).
- Page « Jetons & accès » avec confirmation Touch ID (#317 / #662).

### Installation (#679)
- `deploy/installer` : construire et installer la version du dépôt sans paramètre, via Ansible.
- `managed_update apply` : un journal qui a grossi ne périme plus le plan ; un refus nomme ce qui a changé.
- `ansible-playbook deploy.yml --tags X` n'exécute plus que le rôle demandé.

### Corrections et entretien
- Meta AI : purge périodique de `processed/` et `archived/` (#668), modules manquants à l'installation (#671), baseline de bundle et contrôle CHERCHER/REMPLACER (#670).
- `tools/disk-cleanup.sh` : purge des anciens builds et des restes de sauvegardes de l'app (#672 / #673).
- ChatGPT : `chatgpt_desktop_pipe.py` découpé en trois modules et une façade, sans changement de comportement annoncé (#658 / #660).
- CI : contrôle léger des PR documentaires (#656 / #657).


## 0.3.1 — stockage WAL unifié, revue croisée auto et durcissements

*Release couvrant les fusions dans `dev` du 20 au 21/12/2026 ; faits saillants :*

### Stockage et mémoire (#D07, #641)
- Phase 3a/3b/4 : `sqlite_wal_kit`, `gh-state.sqlite`, lecteurs RO sans perte `fcntl` et WAL des canaux ; verrous `fcntl` préservés dans `private_file`.
- Mémoire Phase 1/2 : `memory.sqlite` unifiée (Option A) avec shadow write, outils MCP `reprise_memory_*` et rappel unifié ; plafond 8 Ko de `_redact_obj` levé sur `record_checkpoint_mirror`.

### Revue croisée automatique (#633, #648, #628–#631)
- Revue croisée automatique par Reprise sur `pull.merge`, activée via MCP ; `skip_reason` exposé ; sans `gh-policy.json`, la politique par défaut s'applique (`default_policy()`), et une politique présente mais illisible reste un refus.
- Durcissements sur les constats des revues Claude Code : `WRITE_TOOLS`, pagination, TOCTOU `head_sha`, nonce/verdict, `issue.close` (API, CLI, MCP `reprise_gh_close_issue`), `run_root` 0700.

### Quota et backends (#575)
- Adaptateur quota Claude Code et agrégateur `next-wake.json` ; auto-détection des backends de délégation, `claude auth status`, routes par défaut dsh/autoclaw.

### Corrections
- `chatgpt-holder` : détection et journalisation de `child_exited` (#638).
- `antigravity` : auto-détection et conservation de `claude_program` (#640).
- `managed_update` : tolérance `release_present` False→True dans les plans combinés (#580).
- `handoff` : injection de checkpoint bloquée hors rôle operator ; `tool_facts` durci.
- Swift : arrêt des services enfants en parallèle dans `applicationWillTerminate`.
- Divers : `REPRISE_CHECKPOINT_TOKEN` câblé dans `dsh_expert.child_environment`, reason_code manifeste, rupture de cycle routeur, slot de substitution.

### Refactoring et docs
- `sqlite_store_kit`, snapshot, `RepriseProcess` et `native-install -O` ; extraction `integration_kit` et découpage durci de `expert_mcp`.
- Règle d'or 20/12, révision P0-D, documents obsolètes archivés ; contrats recalés sur `gh-state.sqlite`, `memory.sqlite` et #640.


## 0.3.0 — supervision native, fm serve (PCC), jauges de quota, reprise-gh compact et Helium Medium

*Release couvrant les fusions dans `dev` du 15 au 20/12/2026 ; faits saillants :*

### Architecture & supervision
- Reprise père de ses services (`claude-desktopd`, `checkpoint-completions`, `codexd` via intermédiaire, holder ChatGPT) + `tick.lock` + alignement docs/Ansible (#564).
- `fm serve` remplace le relais Terminal zsh pour PCC : fenêtre invisible, `show`/`hide`, trace `start_detail` (#600, #602).
- Déploiement app : dérive du planificateur signalée (`scheduler_drift`), `PATH` du plist conservé (#604).
- Page « Services et clones » et fiches connecteurs communes (#576, #581).

### Antigravity (agy) & délégation
- Route par défaut `antigravity-cli` passée à **`Gemini 4 Helium (Medium)`** (décision opérateur 20/12, #540 / #618).
- Connecteur Claude Code : `--agy-program` transmis quand `agy` est installé (#561 / #562).
- Voie opérateur : `operator_delegate.grants` transmet `antigravity_app` et `antigravity_cli_*` (#611 / #620).
- `agy` CLI : détection des arrêts 503/429 et relance `agy -r` (#598).

### reprise-gh, provenance & gouvernance
- `reprise_gh_read` : options rétrocompatibles `compact: true` et `fields: [...]` contre la troncature à 32 Ko (#621).
- Backend `pull.merge_request` : table `gh_merge_requests`, demande agent + confirmation par présence opérateur (#596 lot 1 / #624).
- `doc-provenance-submit` et bouton « Soumettre » dans « À trancher » avec garde de présence `#438` (#597 / #623).
- Scission `AGENTS.md` / `ORCHESTRATEUR.md` / `WORKER.md` et provenances profil DSH (#590, #588, #589).
- Révision **D07** : réactivation de la mémoire partagée inter-harness alimentée par le compactage (#324 / #619).

### Interface & quotas
- Accueil : « Suivi des quotas » retiré, jauge Claude sur l'historique Desktop, jauge Codex relue après `codexd`, jauge AutoClaw crédits (#612).
- Nouveau logo Reprise / logotype « Re » (#462).
- Carte DSH : choix d'accès `reprise-gh` (#591).

### Corrections
- DSH 0.3.0 : `tool-executor-ptc` → `tool-registry-ptc` (#570) ; bloc ne différant que par `bash-sandbox` reste géré (#594).
- ReChatGPT : retrait de `sparkle.node` (#586), fausse alerte mises à jour (#584), conversation neuve par rechargement (#568), `selectors_stale` (#556).
- ReMetaAI : désactivation de la terminaison automatique AppKit (#558).
- Tests : assertion anti-fuite complète dans `test_reprise_gh_actors.py` (#527 / #622).

## 0.2.2 — codexd re-père, intégration Antigravity (agy), accueil graphe des agents

*11 PR fusionnées dans dev depuis la 0.2.1 (14-15/12) ; faits saillants :*

### Architecture
- codexd redevient un processus enfant de Reprise.app, lancé à son ouverture ; socket `codex-app-server.sock` déplacé dans `~/.reprise/run/` (#545, décision opérateur 15/12).
- Nettoyage Codex obsolète (Codex.app, socket personnalisé) et CI : tests Linux en parallèle, macOS sur xcode-27, durées bornées (#547).

### Antigravity (agy)
- Plugin Reprise découvert nativement par agy, migration de l'ancienne installation (#542).
- Clé Google AI Studio gérée par Reprise, réglages de session par projet sous `~/.reprise/settings/agy` (#552).
- Jauges Antigravity : un quota par pool (Anthropic / Gemini), quota Gemini épuisé visible (#536).
- antigravity-cli : route par défaut Gemini 4 Hydrogen (Medium) (#540).
- Pont claude-code : `--antigravity-app` passé quand l'app est installée (#511).

### Interface
- Accueil : réseau des agents en graphe, « Vérifier tout » et quotas, liaisons complètes et cliquables (#538, #471).
- Applications clonées : « Régénérer » régénère ReChatGPT et le holder ChatGPT (#543).

### Corrections
- Artificial Analysis : migration vers `/api/v2/language/models/free` (l'ancienne API renvoie 410) (#548).
- delegation_store : migration idempotente sous concurrence (#525).
- Caches natifs : restauration atomique — staging + vérification de manifeste avant bascule, rollback complet (#533).

### Documentation et expérimentation
- Interface Projets (#411) : récupération de la spec (décisions Q1–Q9), du plan de lots et de la maquette, avec bandeaux de statut.
- Rapport neurosymbolique (#400) : résultats clés mis en valeur ; répétabilité 5×29/29 de la chaîne AFM+CoreML→Datalog et régression 187cf90 documentée (#395).

## 0.2.1 — Compaction : activation du pré-filtre et du repli (décision opérateur 13/12, #335)

### Compaction et délégation
- Le serveur `checkpoint-completions` expose `--prefilter`, `--local-narrow`, `--fact-ranker`, `--instant-prefilter`, `--fallback-facts` et `--model-profile`. Le superviseur active `--prefilter hybrid --fact-ranker density_quartiles --instant-prefilter --fallback-facts --model-profile asi1` (#405–#407, #452) ; `--local-narrow` reste désactivé.
- Profil DSH de référence : provider `reprise-checkpoint` et compaction d'asi1 et asi1-mini par ce pseudo-modèle (`maxTokens` 27000).
- Sonde de départ paresseux du daemon Quick Apply (lot C #239) active par défaut : `connect()` seul, jamais de lancement ; clé `delegation_lazy_start=False` pour la couper.
- Documentation : `experiments/README.md`, section « État du code » du contrat de checkpoint, états de compaction à jour.

## 0.2.0 — Projets et Pilotage, délégation opérateur, compaction v2, Antigravity, bouton d'arrêt Reprise

*87 PR fusionnées dans dev depuis la 0.1.30 (détails dans l'historique Git) ; faits saillants :*

### Projets et Pilotage (#411)
- Modèle déclaratif des projets : personas, gabarits, affectations, propositions sha256 (#425) ; caractéristiques des routes d'un persona et routage automatique (#437).
- Kanban des issues : lecture seule (#426), labels `etape:`/`phase:` et déplacement audité (#439), application d'un déplacement avec Touch ID lié au sha256 (#445).
- Interface SwiftUI Hypervision / Routage / Pilotage (#440) ; carte Pilotage L6 — règles, itinéraire, confirmation unique (#443) ; rubrique « Pilotage » en vrai chat (#490).
- Retrait du « Pilote Apple (expérimental) » : « Préciser ma demande » et « Déjà traité ? » repris dans le chat Pilotage (#520).

### Délégation — voie opérateur
- `reprise delegate` avec identité operator/cli (#444), questions limitées à 24 000 caractères (#434) ; `reprise delegate-followup` poursuit un fil (#479) ; `reprise delegate-backends` liste routes et facturation (#484).

### Compaction et checkpoint
- Pré-filtre v2 densité/hybride, provenance stricte, BM25+MMR (#412) ; faits déterministes tool, repli anti-éviction, budget adaptatif (#413) ; `density_quartiles` opt-in et fallback instant (#453).
- Faits d'assistant au checkpoint : AFM local par tour (#392), classement local des tours (#387). Supervision des services locaux : checkpoint-completions et relais PCC (#344).

### Intégrations
- **Antigravity** : intégration complète, lots 0 à 5 (#341) ; détection quota 429 individual et 5 h tierce avec échéance (#481).
- **Codex** : purge du mode partagé, alerte Santé quand codexd ne répond pas (#398) ; catalogue de modèles explicite (#505).
- **ChatGPT** : conversation neuve par défaut, continuation explicite (#492) ; attente d'un compositeur stable avant refus `selectors_stale` (#500).
- **Claude** : pont MCP `--dsh-program`/`--autoclaw-program` (#377) ; profil reprise-dsh initialisé par Reprise (#383).
- **DSH/Harness** : `managed_update` reconnaît l'entrée `reprise-harness` pointant vers `claude_mcp.py` (#513).

### UI et supervision
- Bouton « Arrêter Reprise et ses démons en arrière-plan » : arrêt authentifié Quick Apply + scheduler + app, codexd préservé, confirmation et gardes (#507).
- Applications clonées regroupées, cartes inutiles retirées, jauges relues (#497).
- Détection quota AutoClaw : scan des refus 402 crédit et 403 pay-view dans les journaux de session openclaw (#486).

### Build, CI et déploiement
- Cache runtime CoW, cache natif, 4 swiftc parallèles (#369) ; cache d'opération `managed_update`, CoW APFS, `verify --wait-tick` (#366).
- CI : test-build sur image xcode-27 (SDK macOS 27) et tests hermétiques (#510) ; shards équilibrés par durée mesurée (#424, #488).

### Limites connues à la sortie de cette release
- Le job CI `test-build` exige l'image xcode-27 ; le chemin `/Applications/Xcode_27.2.app` est codé en dur dans le workflow (#509 point 3).
- `managed_update --components codex` : l'entrée `reprise-harness` vers `claude_mcp.py` est reconnue depuis #513/#514 ; toute autre entrée hors liste blanche reste refusée (« Helper MCP étranger »).
- Holder ChatGPT démarré hors bande : mise à jour du connecteur à faire via la GUI Intégrations (connector_update_required).

# CHANGELOG — Reprise

Historique des versions, consolidé depuis les notes de release et les notes produit datées (détails complets dans l'historique Git, commits et balises).

## 0.1.30 — faits d'assistant au checkpoint (#335, lot 4), pseudo-modèle de compaction « reprise-checkpoint » (lot 3), relais Terminal PCC (#334)

- **Extraction classée** `reprise/handoff_assistant_facts.py` : les faits côté assistant (verdicts de tests, blocages, effets incertains, décisions et interdits énoncés) entrent au bloc `<assistant-facts>` du checkpoint — le banc #328 passe de 0/15 à 93 % de rappel avec PCC (49 % en AFM local) sur ce bloc.
- **L'AFM/PCC classe, jamais ne reformule** : chaque fait est une citation exacte d'une phrase du texte source, vérifiée mécaniquement ; un énoncé non verbatim est écarté et compté (`dropped`), jamais stocké. Secrets masqués avant tout retour.
- **Modèles** : AFM local par défaut (`fm respond`, modèle `system`) ; PCC par le relais Terminal #334 (`pcc.respond`) ; `auto` = PCC si le relais répond, sinon AFM — le relais vivant est le signal de consentement de l'opérateur (#324). Aucun repli implicite. Schéma `reprise/assistant-facts.schema.json` (repris du banc #328), un appel par morceau de 6 600 caractères, en série, plafond 40 faits par checkpoint.
- **Bibliothèque** : `handoff_checkpoint.build_detailed/build` acceptent `assistant_facts=...` (dicts `{seq, kind, text}` ou lignes) — masqués, dédupliqués, plafonnés, jamais raccourcis par le budget ; format v1/v2 inchangé, `merge` reste idempotent.
- **Compaction** : le pseudo-modèle `reprise-checkpoint` expose `--assistant-facts {none|system|pcc|auto}` — défaut `none` (zéro inférence, lot 3 inchangé) ; un échec d'extraction (cause nommée, logée en stderr) ne compromet pas la compaction. L'outil MCP `reprise_handoff_checkpoint` reste sans inférence.
- **Tests** 18 cas synthétiques nouveaux (`test_handoff_assistant_facts.py`) + 4 cas serveur : garde verbatim, masquage, choix `auto`, échec nommé, idempotence sur 3 fusions ; manifestes d'export complétés.

### Pseudo-modèle de compaction « reprise-checkpoint » (#335, lot 3)

- **Serveur local** `reprise/checkpoint_completions.py` : endpoint OpenAI Chat Completions émulé pour `@deepseek-ai/dsh-compaction-basic` ; le pseudo-modèle `reprise-checkpoint` ne fait aucune inférence — il convertit les messages wire en événements neutres et rend le checkpoint déterministe de `handoff_checkpoint`, balisé `<reprise-checkpoint>`. SSE (`finish_reason` sur le chunk final, chunk usage, `data: [DONE]`) et réponse JSON classique ; `GET /v1/models`.
- **Fail-closed** : écoute loopback seulement (127.0.0.1/::1) ou socket Unix privé sous `~/.reprise/run/` (0700/0600) ; jeton local exigé (`Authorization: Bearer`, comparaison à temps constant ; généré et imprimé au démarrage si absent) ; refus de tout autre modèle (404 `model_not_found`) ; zéro réseau sortant, stdlib seulement.
- **Autorité** : tout message `user` du fil est une consigne du demandeur (`origin: harness:dsh`, rang 2, plafond 4000 caractères, sans autorité d'interdit ni de décision) — jamais un tour opérateur (rang 1), réservé au lecteur du journal natif (lot 2) et aux arbitrages Reprise (anti « Compaction Laundering »). `system`/`developer` ignorés ; l'instruction de compaction est un déclencheur, pas un tour ; le checkpoint réinjecté est fusionné et les nouveaux tours numérotés après son dernier seq (idempotent sur 3 compactions).
- **CLI** `reprise checkpoint-completions-serve [--port|--socket|--token|--token-file|--max-chars]` ; ligne de profil DSH dans `docs/integrations/harness/REPRISE-CHECKPOINT-COMPACTION.md` ; section « Point d'accès compaction » au contrat HANDOFF-CHECKPOINT.
- **Tests** 19 cas synthétiques (`reprise/tests/test_checkpoint_completions.py`) : wire req/resp + SSE, 3 compactions idempotentes, identifiants verbatim, secrets masqués, refus modèle inconnu / jeton absent / écoute hors loopback / socket hors dossier d'exécution.

### Relais Terminal : PCC et actions shell déclarées (#334)

- **Relais `reprise/relay/terminal-relay.zsh`**, sans dépendance : zsh (`zsh/net/socket`) et l'awk du système. Il sert `~/.reprise/run/terminal-relay.sock` (0600, dossier 0700 de #323) depuis Terminal.app, seul contexte où `fm` accepte PCC.
  - **Liste fermée** : `pcc.respond`, `fm.quota`, `script.run` (noms du manifeste du dépôt).
  - **Exécution** : une requête à la fois ; délai par action (TERM puis KILL).
  - **Reçus** : sans contenu.
  - **Refus PCC** : remonté tel quel au client.
  - **Remplacement d'un socket** seulement sur preuve d'orphelinat (verrou libre et `connect()` refusé).
- **Protocole** : une ligne JSON par requête et par réponse, en sous-ensemble strict (objet plat de chaînes) analysé par une seule expression régulière awk. Les données passent par des fichiers 0600 et stdin. Exception imposée par `fm` : les instructions passent par argv, en un seul mot `--instructions=…`.
- **Client `reprise/terminal_relay.py`** : `health()` (`running`, `busy`, `stopped`, `absent`), `call()` avec erreurs typées et `respond()`, seule voie `fm` : modèle local par défaut, PCC par le relais quand il répond. CLI `reprise terminal-relay {status|call|start}`. `start` ouvre un fichier `.command` (`open -a Terminal`) ; rien n'est installé à l'ouverture de session.
- **Branchement** : l'extraction PCC de `experiments/metta-memory/extract.py` (#328) passe par `respond()`.
- **Sondes du lot 1**, à exécuter par l'opérateur : `zsh reprise/relay/probe-pcc-contexts.zsh`.
- **Tests** : `reprise/tests/test_terminal_relay.py`, vrai relais zsh et faux `fm`. Runbook : [TERMINAL-RELAY](archive/terminal-relay/TERMINAL-RELAY.md).

## 0.1.29 — checkpoints de passage, audit de provenance, PCC autorisé, reprise_verify, routeur et politique en mode ombre

**Limites connues à la sortie de cette release** :
- La sandbox de `reprise_verify` (isolation sandbox-exec) n'a été vérifiée qu'en local, pas sur les runners de la CI.
- Pendant les tests, un test de metaaid lit encore le vrai `metaai.json` au lieu d'une copie de test ; il n'y écrit pas (dernière modification le 24/11), mais le défaut reste à corriger.
- La provenance de la délégation DSH reste à confirmer en conditions réelles.
- Une erreur de test intermittente a été observée une fois, non identifiée.

## « À trancher » V1.1 et « Résoudre » dans Santé (#336)

- **Registre des décisions de l'opérateur** : `docs/decisions/OPERATOR-DECISIONS.md`. Un seul fichier : un tableau lisible et un bloc JSON délimité lu par `doc_provenance` (pas d'écart entre deux copies ; l'audit ignore ce fichier). 11 décisions (#310, #320, #324, #328, #336, AGENTS.md). Champs : `id`, `subject`, `quote`, `recorded_text`, `date`, `issue`, `url`, `keywords`, `detection`.
  - `quote` : texte exact de l'opérateur entre « », sinon « citation à confirmer ». Citations exactes trouvées : D01 (routes payantes nommées), D03 (« je n'ai pas édicté cette règle », #335), D06 (PCC, deux citations). Les autres décisions gardent le passage consigné, copié tel quel.
  - « ASI1 gratuit sur CUDOS » : absent des issues lues ; seul CHANGELOG.md le rapporte (« déclaration opérateur 25/11 »). Citation à confirmer.
- **Contradictions « Vous ≠ dépôt »** (`doc_provenance.contradicts`). Heuristique déterministe, par proposition (phrase, cellule, incise) : sujet (ET de OU), motif contraire, neutralisants, puis polarité (`permits` + opposition, `forbids` + permission sans opposition, `classifies` : motifs contraires seuls). Seuls les énoncés non sourcés des instructions et de la politique sont comparés. Limites documentées dans le registre : pas de négation portée par la phrase voisine, double négation lue comme opposition.
  - Gestes : « Garder ma décision » (diff qui annote la ligne, la rend sourcée et garde son id ; jamais appliqué) · « Garder le dépôt » (écart noté dans le registre d'arbitrages) · « Plus tard » (7 jours).
  - Dépôt réel (base 435ba9b) : 5 candidats, dont `ROUTEUR-DELEGATION-CONTRACT.md:25` (« jamais de repli payant », D02), `HARNESS-SUPERVISION-ARCHITECTURE.md:155` (« Aucun repli automatique vers un autre abonnement », D02) et le rapport historique `experiments/neurosymbolic/REPORT.md:28` (« auto_route=False (ironclaw, dsh, autoclaw) », D03).
- **Thèmes** : les énoncés de politique sans source ni contradiction sont classés par expression régulière, par ordre de priorité : pistes à valider, secrets et confidentialité, Git, reçus, quotas et facturation, sandbox et exécution, installation, autres. Dépôt réel : 211 énoncés en 6 thèmes.
  - « Je confirme ces principes » enregistre un arbitrage par thème (`theme:<clé>`, ids confirmés, état privé 0600) et produit UN diff qui source toutes ses lignes. Un nouvel énoncé rouvre le thème avec ce seul énoncé.
  - CLI : `reprise doc-provenance-decide --theme KEY --decision confirm_theme` ; `--decision keep_decision|keep_repo` pour une contradiction.
- **Compteur « À trancher »** (en-tête et badge) : instructions + contradictions + 1 par thème non confirmé. Dépôt réel : 32 + 5 + 6 = 43. La ligne « N règles de politique sans source » disparaît.
- **Santé, `reprise_health.check()`** : liste `issues: [{id, kind, label, detail, resolution}]`, en plus de `actions_for_human` (inchangé).
  - `daemon_stopped` : Quick Apply → `{verb: start, command: [quick-apply-daemon-start]}` après confirmation ; codex-server → `{verb: open}`, sans commande (codexd est externe et jamais démarré par Reprise).
  - `signature_stale` → `{verb: delegate_fix}` avec une tâche : titre, preuves (marqueur, version de Claude Desktop, 5 lignes de journal masquées par `secret_patterns.redact`, 200 caractères au plus) et critères.
  - Signature non vérifiée : plus un élément ; `pending_activity` l'affiche en statut discret, sans compteur.
  - `anomaly` (Claude, Codex, ajoutées par `summarize()`) → `{verb: open, page, tab}`, sans doublon d'un socket arrêté ou d'une signature à adapter.
- **UI Santé** : un bouton « Résoudre » (démarrage confirmé puis nouveau contrôle, deux fois de plus à une seconde d'écart si le socket tarde ; « Échec du démarrage. » et « Détails » sinon) ou « Ouvrir ». Feuille de tâche : « Créer la tâche » écrit `health-tasks/<date>-<id>.md` (0600) dans l'état Reprise via `reprise health-task --id ID` ; « Copier la tâche ». L'app ne crée pas d'issue GitHub et ne délègue rien. Le bandeau, la carte, le badge et « Vérifier tout » ne comptent plus les signatures non vérifiées.

## Interface : « À trancher », rédaction et Pilote Apple expérimental (#336)

- **Audit de provenance des `.md`** (`reprise/doc_provenance.py`, stdlib). Il lit les `.md` suivis par Git, hors `archive/`, `experiments/*/results`, CHANGELOG et fixtures, et ignore le code (blocs et en ligne).
  - Énoncés normatifs : doit, jamais, interdit, toujours, obligatoire ; MUST, NEVER, SHALL, ALWAYS, REQUIRED en capitales.
  - Classes : « sourcé » (décision de l'opérateur datée, citation attribuée, lien vers un commentaire de décision, marqueur de convention), « choix d'agent » (`(choix d'agent, à valider)`), « non sourcé ».
  - Champs : `fichier`, `ligne`, `texte` (240 caractères au plus), `classe`, `date_commit`, `id`. La date vient d'un seul `git blame --porcelain` par fichier (environ 1,5 s pour le dépôt ; `git log -L` par ligne est trop lent) ; une ligne non committée n'a pas de date. L'`id` hache le fichier, le texte normalisé sans marqueur de provenance et le rang d'occurrence : il survit au déplacement des lignes et à l'application du correctif.
- **File « À trancher » recadrée** (`--scope queue`, défaut et UI) : AGENTS.md, `AGENTS*.md` et `*.template.md` entiers ; ailleurs, seuls les énoncés de politique (facturation, payant, repli, auto, routage, quota, confidentialité ou privé, PCC, Siri, distant, merge, main, push, commit, sandbox, secret). Les invariants techniques restent dans l'audit (`--scope all`, champ `perimetre`). File : 248 éléments (691 en `all`). L'en-tête « N à trancher » et le badge ne comptent que le périmètre `instructions` (32, affichés en entier) ; les 216 énoncés `politique` tiennent sur une ligne repliée « N règles de politique sans source · Parcourir », sans compteur ni badge. Au-delà de 40, l'UI montre les 10 plus anciens et un lien « N autres » ; le badge affiche au plus « 10+ ».
- **CLI** `reprise doc-provenance [--json] [--scope queue|all] [--path P]`, ou `python3 reprise/doc_provenance.py --json [--scope queue|all] [P]` et `reprise doc-provenance-decide --id ID --decision mine|not_mine|later [--note N]`. Sans `--path` : le dépôt du code Reprise, sinon les dépôts sources des projets enregistrés.
- **Arbitrages de l'opérateur** (rang 1, #335) dans `doc-provenance-decisions.json` de l'état Reprise (0600, écriture atomique). `mine` et `not_mine` sortent l'élément de la file ; `later` le masque 7 jours.
  - Correctif proposé en diff unifié, jamais appliqué : « (décision opérateur JJ/MM/AAAA) » pour `mine`, « (choix d'agent, rejeté par l'opérateur JJ/MM) » pour `not_mine`. La marque remplace un « à valider » existant et se place avant la dernière barre d'une ligne de tableau. Retirer la phrase pourrait casser une liste ou un tableau : la marque reste une édition locale et réversible.
- **Chiffres sur le dépôt** (base 1c37a2a) : 714 énoncés, 23 sourcés, 691 non sourcés, 0 choix d'agent. Après ce lot : 715 énoncés, dont 24 sourcés (la convention d'AGENTS.md porte sa source).
- **AGENTS.md** : section « Source des règles » (convention de marquage).
- **Vue d'ensemble** : tableau « À trancher » en tête (type « Sans source » ; « Vous ≠ dépôt » et « Règle ≠ règle » sont prévus pour le lot 6 de #335). Une ligne par élément : sujet, type, ancienneté ; détail avec passage, `fichier:ligne` et date ; « C'est ma règle » · « Ce n'est pas ma règle » · « Plus tard » ; feuille « Correction proposée » avec « Copier le diff ». Même nombre en badge de la barre latérale. « Créer la branche » est reporté : c'est un effet de bord dans un dépôt partagé.
- **Confirmation unique** : les paires interrupteur « J'ai vérifié… » + bouton (Codex, ReMetaAI, connecteur Claude, profil Harness, association d'un chat Claude Desktop, copies du Pilote Apple, création des dossiers d'état) deviennent un bouton qui ouvre une confirmation montrant le plan. Les gardes des fonctions `apply*` sont inchangées.
- **Réécritures** de la revue de #336 (légende des couleurs, Quick Apply lié au dernier test du socket, observation, clones, outils Harness, boutons sans parenthèses).
- **Pilote Apple** masqué tant que l'interrupteur « Expérimental » est coupé (défaut, `ExperimentalApplePilot`) ; le code reste.

## Secrets de format inconnu, étage 2 par entropie (#335)

- **`secret_patterns.find_probable`**, à la suite des motifs connus. Il mesure sur les jetons de 20 caractères ou plus l'entropie de Shannon, les classes de caractères, les changements de classe et la longueur des mots en camelCase. Le seuil est abaissé près d'un mot-clé (`key`, `token`, `password`, `clé`, `mot de passe`…, y compris en `clé=valeur` et `"clé": "valeur"`). Les seuils sont calibrés par mesure et détaillés dans le contrat HANDOFF-CHECKPOINT.
- **Identifiants gardés intacts** : chemins, hexadécimal de 7 à 64 caractères (SHAs, sha256), UUID, empreintes (`sha512-`, `SHA256:`, `base64,`), données de plus de 200 caractères, URL encodées, valeurs de `request_key`, `thread_id` et autres clés Reprise, identifiants composés (`host-req-…`, noms de modèles, `anticonstitutionnellement-2026`).
- **Usage par module.**
  - `handoff_checkpoint` et `reprise_verify` masquent avec le marqueur distinct `[secret-probable]`. Aucune valeur masquée, quel que soit le marqueur, n'entre au registre. Au remasquage d'un checkpoint relu, un `request_key` ou un `thread_id` d'apparence aléatoire est réévalué sous sa forme `clé=valeur` : il reste au registre et `merge(x, []) == x` tient.
  - `reprise_issue_save` ajoute seulement `warnings: [{path, line, kind}]` au résultat, sans bloquer l'enregistrement. Le blocage de l'étage 1 est inchangé.
- **Faux positifs.**
  - Dépôt : 2 lignes sur 171 486 (un secret de test, une constante sentinelle).
  - Tests : 1 ligne sur 65 696.
  - Corpus hors dépôt : 67 lignes sur 161 896.
- **Rappel.** Base62 aléatoire : 92 à 98 % sans contexte, au moins 99,7 % avec un mot-clé. Base36 avec un mot-clé : environ 75 %. Les limites (hexadécimal, `/`, moins de 20 caractères) sont dans le contrat.

## Outil MCP `reprise_handoff_checkpoint` et lecteur DSH, lot 2 (#335)

- **Outil MCP `reprise_handoff_checkpoint`** sur le pont expert, à côté de `reprise_verify`. Il ne prend aucun slot d'inférence et ne fait aucun appel réseau ni modèle.
  - `harness` vaut `dsh` à ce lot ; les autres valeurs sont refusées avec `unsupported_harness`.
  - La session est choisie par `session_id`, sinon c'est la plus récente du projet, ou bien celle d'avant `before_session_id` pour un relais.
  - `max_chars` vaut 40 000 par défaut (80/84 au banc du lot 1).
  - `attachment=<sha256>` relit une pièce jointe, avec pagination.
- **Portée.** L'outil ne lit que les sessions du projet du pont : `cwd` ou racine Git identique, après realpath. Sinon il refuse avec `out_of_scope`.
- **Lecteur `reprise/handoff_readers.py`.** Interface `read_events(harness, session_ref)`, prévue pour le lot 5.
  - Lecture seule de `~/.dsh/sessions` ; le zstd multi-trames est décodé par `dsh-session-read.cjs` avec le node embarqué de DSH.
  - Couche dialogue : seuls les tours `source.kind=user` comptent comme tours opérateur. Les reçus `mcp__reprise_*` sont gardés, les autres sorties d'outils exclues.
  - Un checkpoint réinjecté est fusionné. Le résumé natif est gardé comme référence bornée, jamais réinjecté.
  - Une session créée par Reprise (`dsh_expert_routes` ou reçu de délégation) voit son premier tour marqué `origin=harness:reprise`, `via=request_key:<clé>`.
- **Stockage des pièces jointes** dans l'état privé du pont : `handoff-attachments/<projet>/<sha256>`, dossiers 0700, fichiers 0600, 30 jours, plafond de 64 Mio, purge à chaque appel.
- **Exposition.** Sélection gérée DSH (`HANDOFF`), `--tools` de Codex et `OUTBOUND` de Claude Desktop. Une installation antérieure signale `update_required` et `missing_handoff_tools`.
- **Résultats élagués.** Ceux de `compaction/prune` ne sont pas comptés une seconde fois.
- **Motifs de secrets factorisés** dans `reprise/secret_patterns.py`, importé par `handoff_checkpoint`, `reprise_issue_save` et `reprise_verify`. Il n'y a plus de borne de mot à gauche, donc un secret collé (`xxxsk-ant-…`, `abcrgh_…`, `tokenBearer …`) est masqué et détecté. Sur le dépôt, une seule ligne nouvellement masquée : un secret de test.
- **Contrôle sur 2 sessions DSH réelles** (chiffres seulement) : 22 032 et 35 561 caractères, sans troncature à 40 000. Un journal de 55 Mo est refusé (`session_too_large`).

## Checkpoint de compaction et de passage, lot 1b (#335)

- **Format v2**, émis seulement quand le contenu l'exige : un checkpoint sans contenu nouveau reste v1, octet pour octet, et un checkpoint v1 reste lisible.
- **Provenance par tour** (`origin` : `operator`, `reprise`, `harness:<nom>`). Seuls les tours de l'opérateur ont autorité d'interdit ou de décision. Les prompts venus d'un harness vont dans `<requester-turns>` (« consigne du demandeur »). `detect_delegation` reconnaît les délégations Reprise par les formats réellement émis (en-tête AutoClaw, instruction de tâche MCP) ou par un `request_key` connu ; dsh et codex n'émettent pas d'en-tête.
- **Texte collé** (`<pasted_content>`, longs blocs clôturés, heuristique de longueur) séparé du texte rédigé. Ses instructions ne sont jamais promues. Au-delà de `paste_max_chars` (4 000), il est remplacé par une référence `sha256`, un squelette structurel et ses identifiants ; `build_detailed` rend le texte intégral à part.
- **Fichiers et images** : `<attachment kind=file|image>` avec empreinte et marque `ephemeral=1` ; emplacement pour une description d'image non verbatim.
- Le budget ne retire jamais les références d'attachement ni les squelettes. Banc #328 inchangé : 82/84, 824/824.

## Checkpoint de compaction et de passage, lot 1 (#335)

- **Bibliothèque `reprise/handoff_checkpoint.py`** : stdlib seulement, déterministe, sans réseau ni modèle.
  - `build`, `parse` et `merge` produisent un bloc balisé `<reprise-checkpoint v=1>` qui contient : les tours de l'opérateur verbatim, en entrées à longueur préfixée ; le registre des identifiants par regex (SHAs, `request_key`, verdicts, issues, branches, chemins) ; les reçus `mcp__reprise_*` bornés ; `<assistant-facts>`, vide jusqu'au lot 4 ; `<open-items>`, dérivé des statuts non terminaux.
  - Les secrets sont masqués avant tout traitement. Les motifs sont en parité testée avec `reprise_issue_save` et `reprise_verify`.
- **Fusion.** Elle est idempotente (`merge(x, []) == x`), sans doublon, avec un ordre stable par `seq`. Un checkpoint réinjecté par DSH en tête de plage est reconnu et fusionné, jamais imbriqué.
- **Budget `max_chars`.** Sont réduits, dans l'ordre : les plus anciens tours non protégés, puis le texte des reçus, puis ces tours eux-mêmes. Interdits, décisions, corrections et identifiants ne sont jamais réduits. `<truncated>` compte ce qui a été retiré ; `over_budget=1` signale que le contenu protégé dépasse seul le budget.
- **Banc #328 rejoué hors dépôt.**
  - `build` : 82/84 en rappel, 824/824 identifiants protégés, 0 inversion.
  - 3 compactions successives : même score, sortie identique à `build` en une fois.
- Contrat : [HANDOFF-CHECKPOINT-CONTRACT](docs/contracts/HANDOFF-CHECKPOINT-CONTRACT.md).

## Private Cloud Compute autorisé (#324, décision du 01/12)

- **PCC considéré comme sûr. Préférence d'autonomie : le modèle local reste le défaut, PCC sert quand la tâche le justifie.**
- **PCC autorisé sans intervention humaine**, y compris pour la mémoire privée et les transcriptions. Cette décision de l'opérateur annule la restriction du 30/11. Aucun autre traitement distant n'est admis pour la mémoire privée.
- **Limite technique inchangée** : `fm` refuse PCC hors du contexte Terminal. L'usage depuis un démon ou depuis l'application reste à démontrer (voir PREREQUISITES).

## `reprise_verify` : vérification par Reprise à la place des harness (#327)

- **Limites connues de `reprise_verify` (#327)** :

  - La sandbox de reprise_verify (isolation sandbox-exec) n'a été vérifiée qu'en local, pas sur les runners de la CI.
  - Pendant les tests, un test de metaaid lit encore le vrai metaai.json au lieu d'une copie de test ; il n'y écrit pas (dernière modification le 24/11), mais le défaut reste à corriger.

- **Outil MCP `reprise_verify`** (façade Reprise, à côté de `reprise_delegate`) : exécute la commande de test **déclarée du projet** (registre, colonne `verify_command`, CLI `reprise project-verify-set`), jamais une commande du modèle ; niveaux `targeted` (sélection par fichiers modifiés, escalade documentée vers `full`) et `full`. Job durable, lanceur détaché, verdict lu par `wait_result` (clés `verify-…`), délai par niveau (600/1800 s) et groupe tué.
- **Isolation sandbox-exec obligatoire** : réseau externe refusé, écriture limitée au worktree et à un TMPDIR dédié, lectures sensibles (`~/.dsh`, `~/.claude*`, `~/.codex`, trousseau, état Reprise, autres workspaces) refusées ; indisponible → `error`/`isolation_unavailable`, jamais d'exécution non isolée.
- **Cache** par (projet, `tree_hash` réel de l'état testé, niveau, commande résolue, interpréteur) ; verdict compact borné ; flaky (une relance) ; imputation des seules régressions par rapport à la base ; observations `verify_observations` (harness appelant, `notify`) pour #325 ; rétention 90 j / journaux 7 j, 5 par worktree, masqués.
- **`require_verify`** : `reprise_issue_finish done` contrôle par défaut le verdict full (`--no-finish-verify` opérateur). Sans commande déclarée, `finish` passe (`verify: not_configured`). Sans verdict, il lance lui-même la vérification et refuse avec `verify_pending` et une clé à suivre par `wait_result`. Sur un verdict `failed` ou `flaky` de l'arbre, il refuse avec `verify_failed`, sans relance. `reprise_issue_save` exige le verdict en option (`require_verify`, `--save-require-verify`).
- Voie opérateur `reprise verify --project-root … [--worktree …] [--level full]` (même service).
- **Exposition** : sélection gérée DSH, complément `--tools` Codex, `OUTBOUND` Claude Desktop. Les installations existantes dérivent (`update_required`, `missing_verify_tools`) jusqu'au plan/apply. L'entrée gh DSH et Claude Desktop reçoit `--verify-state`, égal à l'état du pont.
- Contrat : [VERIFY-CONTRACT](docs/contracts/VERIFY-CONTRACT.md).

## Lot routeur : facturation par route, dsh et autoclaw en choix automatique (#310)

- **Décision opérateur du 30/11 appliquée au routeur réel** : choix et repli automatiques pour `free` et `included` (plan à coût fixe), jamais `paid` (à l'usage) ni `unknown` ; route nommée par un harness admise quelle que soit sa classe, classe dans le reçu. `NEVER_AUTO_BACKENDS = ('ironclaw',)`.
- **Source unique de facturation par route** : `backend_registry.ROUTE_BILLING` (dsh · `morph/*` et `xiaomi-token-plan-ams/*` = `included`, dsh · `deepseek-official/*` = `paid`, autoclaw · `account:zai-individual-coding-plan/*` = `included`, le reste `unknown`). Consultée par `routing_events.admissible`/`vetos` (paramètre `route`, `billing_class`), `expert_router`, `external_rankings.route_choice`, les reçus `dsh_expert`/`autoclaw_expert` et `policy_facts`. Aucune ligne `route_admissibility` pour dsh/autoclaw ; pas de veto `quota-perime` sur une route déclarée.
- **Routes automatiques** (`AUTO_ROUTES`) : dsh → `morph/morph-dsv41flash-1017` (sans effort, #81), autoclaw → `account:zai-individual-coding-plan/GLM-5.3` (contrôlée dans le builtin installé). `auto_route=True` pour dsh et autoclaw ; sans route automatique `free`/`included`, pas d'élection. `attempt_substitution` injecte la route automatique du backend élu, retire les routes nommées de la cible défaillante et porte `requested_route_detail`/`served_route_detail` (journal `routing_substituted` compris) ; une route nommée défaillante n'est jamais remplacée par une autre route du même backend.
- **Arbitrages coordinateur (30/11)** : dsh · `asi-cloud/asi1` et `asi-cloud/asi1-mini` = `free` (ASI1 gratuit sur CUDOS, modèles exacts ; les autres modèles asi-cloud restent `unknown`). `route_choice` (chemin automatique sans classe de tâche) sert une route free/included **sans prix corroboré** quand aucun candidat n'a de prix (premier dans l'ordre du manifeste ; un candidat au prix corroboré reste préféré) ; la raison `no_external_price` disparaît de `eligible_backends`. Capacité comparable seulement : champ registre `light` (`foundation-models`), jamais servi sans prix (raison `light_without_price`, pas de dégradation silencieuse) ; `default_chain` inchangée. Reçu de substitution : `substitution_reason: refusal:<cause>`, `served_billing`, `price_basis: none|corroborated`. Ajout de dsh/autoclaw à `default_chain` documenté (FIRST-DEPLOYMENT §3).
- **Moteur de politique (#325)** : `routed_backend`, `r_route` et `route_billing` émis depuis la même source ; la divergence dsh/autoclaw disparaît (test dédié). `reprise_backends` expose `automatic_route` et `route_billing` pour dsh et autoclaw.

## Rangement du dépôt (#326)

- **`routing/` archivé** vers `archive/routing-plugins/` (`git mv`, historique conservé) : plugins DSH RouteEmbedding et rôles planner/executor, inutilisés par les profils au 30/11, jamais embarqués ; README d'archive ajouté. Imports de `tools/eval/local-routing-eval/{classify,contracts}.mjs` réparés vers l'archive ; références mises à jour (`.gitignore`, `.ignore`, `.claude/settings.json`, README, USAGE, PREREQUISITES, `tools/evaluate_context.py`).
- **Fichiers racine retirés** : `issue-body.md` (#256) et `REPRISE-RELAY-130-TRAVAIL.md` (règles du relais reportées dans `QUICK-ENTRY-CONTRACT.md`).
- **Résultats d'évaluation retirés du suivi** (régénérables, ignorés) : JSON de `archive/routing-plugins/embeddings`, `tools/eval/local-routing-eval/results.json`, `experiments/neurosymbolic/results/` (schéma conservé). Charte `USAGE.md` : `experiments/` ajouté.

## Moteur de politique en mode ombre (#325)

- **Datalog stdlib intégré, sans décision** : `policy_engine.py` (durci : stratification, arité et sûreté vérifiées au chargement, bornes faits/itérations/temps, preuve JSON) et `policy/routing.dl` (R01–R14, sources dans la preuve). Parité testée avec le spike : banc v2 et cas adverses, buts gold et AFM en cache, décisions et règles identiques.
- **Mode ombre** aux points `chain_candidates`, `substitute_for_target` et admission explicite : verdict comparé à la décision réelle, divergences journalisées avec l'arbre de preuve (`policy-shadow.jsonl`, 0600, borné, rotation). Une erreur du moteur ne change jamais la décision. `REPRISE_POLICY_SHADOW=0` le désactive.
- **Politique cible de l'opérateur (30/11)** : élection automatique `free`/`included`, jamais `paid` ni `unknown` ; seul `ironclaw` exclu ; route nommée admise (#310). Routeur réel inchangé : divergence `dsh`/`autoclaw` attendue jusqu'au lot d'alignement.
- **Faits incertains** (`route_confidence.py`) : fiabilité Beta avec décroissance (demi-vie 24 h provisoire), borne basse 10 %, hystérésis 0,7/0,6, `unknown` sous 5 observations effectives.
- **Propositions de règles** (`rule_proposals.py`) : candidates évaluées en ombre dès leur création, approbation, refus mémorisé, expiration à 14 jours, plafond 20, invariants R02/R03/R05/R13 verrouillés. CLI `reprise policy shadow-report | proposals list|generate|approve|reject`, contrat JSON figé pour la future UI.
- `reprise setup check` : ligne « moteur de politique (ombre) ». Hyperon reste hors de l'application (pas de wheel CPython 3.13) ; contrat [POLICY-ENGINE-CONTRACT](docs/contracts/POLICY-ENGINE-CONTRACT.md).

## Mémoire recentrée sur Reprise, lot L1 (#324)

- Docs : politique de facturation plan/usage (#310, 30/11).

- **Décision opérateur du 30/11/2026** : trois mémoires (état opérationnel, connaissance reconstructible, faits privés approuvés), fin du partage inter-harness. La mémoire privée n'est jamais transmise à un traitement distant (Siri AI ou Private Cloud Compute compris).
- **Connecteur `reprise-memory` retiré** des installations gérées DSH et Claude Desktop : les options `--memory-access`, `--memory-project-id` et `--memory-scope-id` sont supprimées. Une installation existante apparaît comme dérive (`memory_connector_legacy` à l'inspection, refus de `verify`), et le plan suivant retire l'entrée gérée (`retired_memory_connector`). Une entrée personnalisée reste refusée sans écrasement. Aucune donnée n'est supprimée.
- **Serveur MCP mémoire retiré** : `reprise_memory_mcp.py` et `reprise_memory_adapter.py` sont supprimés du dépôt et du bundle (aucun appelant interne). `memory_integration.py` ne fait plus que reconnaître l'existant.
- **Apple Pilot** : le champ UUID du travail et les brouillons de faits et de checkpoints sont retirés (l'identifiant de travail est alloué automatiquement). La vérification d'une opération reste disponible en lecture seule.
- **Contrats** : ORCHESTRATOR-MEMORY-CONTRACT (décision, migration, rappel v2 désormais documenté comme raccordé), MEMORY-ADMIN, intégrations, ROADMAP. Paramètres consignés pour L2/L3 : expiration des propositions à 14 jours, résumé AFM ≤ 2000 tokens.

## Sockets des démons regroupés dans `~/.reprise/run/` (#323)

- **Migration directe, sans lien ni repli** (décision opérateur du 30/11/2026). Le socket Quick Apply passe de `~/.claude-desktop/quick-entry.sock` à `~/.reprise/run/quick-entry.sock`. Le socket ReMetaAI passe de `~/.reprise/metaai-reprise-trigger.sock` à `~/.reprise/run/metaai-reprise-trigger.sock`. Le socket du holder ChatGPT passe de `chatgpt-cdp-profiles/dedicated.pipe.sock` à `~/.reprise/run/chatgpt-cdp.sock`. Le journal du relais ReClaude va dans `~/Library/Logs/reprise/claude-relay-diag.log`. `codexd` et `fm` ne bougent pas.
- **Source unique** : `reprise/runtime_paths.py` fournit les constantes et `ensure_run_dir()`. Le dossier est créé en 0700 puis contrôlé par `lstat` (propriétaire, pas de lien, pas de permissions ouvertes) ; les sockets sont créés sous umask 0o077 en 0600, avec une limite `sun_path` explicite. Le JS injecté dans ReClaude est généré depuis la constante, la dylib ReMetaAI reçoit le chemin à la compilation, et Swift utilise `RuntimePaths`.
- **Patch ReClaude `REPRISE-TRIGGER v2 (#323)`** : un asar portant le marqueur v1 est signalé périmé et `patch()` refuse de l'empiler (restore puis patch). L'outil `tools/claude_quickentry_patch.py` passe à `repriseQE-v2`.
- **Dérive signalée** : `reprise setup check` signale l'ancien socket (orphelin ou encore tenu), le patch ReClaude périmé, la copie ReMetaAI compilée avec l'ancien chemin, `metaai.json` avec un `ui_socket` périmé et les manifestes DSH/Claude Code qui pointent l'ancien socket. `metaai-integration-inspect` ajoute le contrôle `socket_current`.
- Procédure opérateur : [RUN-SOCKETS-MIGRATION](archive/docs-20261220/docs/runbooks/RUN-SOCKETS-MIGRATION.md). Les entrées ci-dessous gardent les chemins de leur époque.

## 0.1.27 — service gh dans chaque harness, registre unique des backends, retours ChatGPT/Meta AI fiables

- **Service gh branché partout (#270 lots 4a-4c)** : entrée gérée `reprise-gh` pour DSH, Claude Desktop, Codex (`config/batchWrite`, suppression native) et Claude Code (`claude mcp` uniquement) ; accès `off|read|write` (défaut `off`, option omise = choix installé), jeton 0600 émis seulement sur `write` explicite, révocation avant retrait, véto opérateur → repli `read` sans réémission ; acteur par harness, harness `dsh` commun aux profils ; Meta AI réservé en lecture.
- **Intégration gérée de Claude Code (#295)** : inspect/plan/apply/verify/remove par `claude mcp add-json/remove -s local`, jamais `~/.claude.json` ; entrée vers la release immuable ; adoption d'une entrée manuelle sur `--adopt-existing` ; `verify` signale entrée morte et `project_root` obsolète.
- **Registre unique des backends (#292)** : champs obligatoires (handler, session, auto_route, write_capable, async_result, safety), tables dérivées, migration versionnée ; ironclaw `paid` + `safety: abliterated`, jamais automatique ; claude-desktop `included`, metaai `free`.
- **Refus utiles (#288, #301)** : un refus quota/facturation/moteur liste les `eligible_backends` sans rien dispatcher ; pagination avec `next_call` et erreur `continuation_requires_sha256` explicite.
- **ChatGPT (#288)** : capture sans écho du prompt, `captured_incomplete` → `needs_review`, `wait_result` terminal ; holder relancé depuis la release (`reprise chatgpt-holder-start`), dérive signalée par `verify` (#305).
- **Meta AI** : admission `admitted` + `next_call: wait_result` ; nom réel de l'outil dans les reçus.
- **Codex** : `wait_result` et `approval_list` ajoutés à l'entrée gérée, jamais un outil de délégation.
- **Issues prises par Reprise (#299)** : outils MCP `reprise_issue_take`, `reprise_issue_save`, `reprise_issue_finish` (jeton valide + `--allow-write` + `--workspace`) ; registre `gh-work.sqlite`, worktree `issues/<n>/`, détecteur de secrets, PR vers `dev` uniquement ; `reprise work gc` (dry-run par défaut). Non encore éprouvé contre le vrai GitHub.
- **Sécurité du service gh (#306)** : chaque opération d'écriture est liée à son chemin d'API (`OP_PATHS`, fail-closed) ; un véto par opération ne peut plus être contourné par un autre chemin.
- Suite complète sur dev : **2715 tests OK / skipped=5**.

## 0.1.26 — routeur : routes gratuites chatgpt/asi1/asi1-mini ; garde-fou VERSION vs CHANGELOG

- **Routeur de délégation — extension `LOCAL_BILLING` (déclaration opérateur 25/11)** : `chatgpt` gratuit et ouvert même quand la jauge Codex est épuisée ; `asi1` et `asi1-mini` (route ASI:Cloud CUDOS) gratuites. Le routeur `rapide` automatique peut élire `chatgpt` en substitution sur jauge codex épuisée ; le chemin historique `task_class=None` reste inchangé (chatgpt jamais élu sans prix corroboré). Tests `RoutesGratuitesTests` (`test_route_vetos.py`) : admission sans veto + bascule automatique rapide sur chatgpt.
- **Garde-fou numéro de bundle (#264)** : `reprise/VERSION` (source unique du CFBundleShortVersionString via native-install) doit être ≥ la première entrée `## X.Y.Z` du `CHANGELOG.md` — `test_version_guard.py` (cas synthétiques + garde réel sur l'arbre, skip si fichier absent, chemins résolus depuis `__file__` pour les shards CI).
- **Fix CI** : imports de `test_chatgpt_desktop_pipe` en top-level dans `test_chatgpt_anchor_regression.py` et `test_chatgpt_conversation_anchor.py` (fin du double `sys.path` provoquant un double run des modules sous certains discover).
- Suite complète sur dev : **2447 tests OK / skipped=5** (290,8 s).

## 0.1.25 — routeur de délégation automatique : substitution entre backends sur refus quota/facturation/moteur

- **Routeur maison `reprise/expert_router.py` (lot 4, zéro dépendance)** — motifs empruntés au routeur LiteLLM avec attribution (chaînes de repli ordonnées, cooldown par cible comme préférence d'ordre uniquement — [reliability](https://docs.litellm.ai/docs/router/learn/reliability), [routing](https://docs.litellm.ai/docs/routing)) ; anti-patterns expressément refusés : réessayer la même cible après un refus de quota (contrat QUOTA-CONTINUATION : travail conservé, continuation native), repli implicite vers une route payante (ironclaw exclu contractuellement via `NEVER_AUTO_BACKENDS`).
- **Déclencheurs arbitrés opérateur** : les trois statuts `quota_blocked`, `billing_unverified`, `engine_unavailable` déclenchent une substitution post-tour réel (jamais en preflight) ; les trois portes manifeste (#258 lot 2 : backend désactivé, déclaré sans handler, inconnu du manifeste) restent des **refus définitifs jamais substitués** ; mode `implementation` jamais substitué (choix conservateur).
- **Choix du remplaçant** : cible explicite → candidats configurés à l'instant T et admissibles (free/included, `routing_events.admissible`), ordonnés par `external_rankings.route_choice(automatic=True)` ; délégation sans cible → `default_chain` déclarée dans `experts-manifest.json` (`["codex", "foundation-models"]`, validation stricte : liste non vide, ids uniques et déclarés), résolue post-déclencheur avec exclusion de la cible défaillante. Aucun candidat → refus d'origine préservé byte-identique ; seul un `busy` du substitut renvoie le refus d'origine.
- **Traçabilité** : type `routing_substituted` (réservé depuis routing_events v4) écrit avec `requested_route` ET `served_route` non nuls ; résultat annoté `automatic_fallback: true` + routes — jamais silencieux.
- **Activation délibérée** : `Bridge(automatic_fallback_enabled=False)` — OFF par défaut, bool strict, état réel reflété dans `reprise_backends` ; le flip se fait au déploiement avec l'opérateur.
- **Activation déclarative (manifeste)** : le flag devient dérivable de `experts-manifest.json` (`"automatic_fallback": true` — ON au déploiement, défaut code inchangé) : kwarg `automatic_fallback_enabled` omis → sentinel `None` → dérivation via `load_fallback_flag` (miroir de `load_default_chain` : fichier absent ou champ absent → False, non-bool → ValueError), re-dérivée à `reload_experts_manifest` sauf kwarg explicite (`automatic_fallback_explicit`) ; True/False explicite prioritaire ; validation bool document-niveau dans `load_experts_manifest` (fail-fast, bridge refusé).
- 21 tests nouveaux (`test_expert_router.py`) ; `expert_router.py` ajouté à l'export release (`share_files`). Suite complète sur dev : **2392 tests OK / skipped=5**.

## 0.1.24 — catalogue experts déclaratif : failover last-known-good, manifeste, followup ChatGPT

- **Catalogue Codex dynamique avec failover last-known-good persisté (#253, #242)** : résolution ordonnée des routes codex et admission des modèles explicites contre `model/list` (proxy RPC, cache TTL) ; le dernier catalogue valide est persisté atomiquement (`CATALOG_PATH`) et sert de repli — absent, corrompu ou sans modèle valide = ignoré ; admission refusée avant toute insertion en base ; un échec d'écriture du last-known-good est journalisé sans invalider le catalogue live.
- **Fix CI (#257)** : `test_parser_accepts_legacy_alias` référence `expert_mcp.py` par chemin absolu — les shards CI lancent les tests avec cwd = `reprise/tests/`, où le chemin relatif `reprise/...` est inexistant ; l'alias déprécié `--chatgpt-socket` reste accepté par le parser et `--help` rend 0 en documentant `--chatgpt-state`.
- **Renommage (#258 lot 1)** : `codex_expert_mcp.py` → `expert_mcp.py`.
- **Manifeste experts déclaratif `reprise/experts-manifest.json` (#258 lot 2, #259)** : chargé par `load_experts_manifest` avec validation stricte — `schema_version` imposé, `session` obligatoire dans `EXPERTS_SESSION_MODES`, `capacity` entier ≥ 1, clés inconnues rejetées ; manifeste invalide = ValueError, le bridge refuse de démarrer (fail-fast) ; fichier absent = repli legacy (`{}` — `CODEX_PARALLEL_SLOTS` pour codex, 1 sinon). Capacité par backend (#259) portée au preflight dans `Bridge._call` : backend désactivé, déclaré sans handler ou inconnu du manifeste → `engine_unavailable`, jamais de fallthrough vers un autre backend. Outil `reprise_experts_list` : déclaration du manifeste à côté de la disponibilité mesurée (handlers, programmes, TaskStores) — déclaration ≠ disponibilité, rechargement via `reload_experts_manifest`. `metaai` déclarée `enabled: false` (dispatch refusé tant qu'aucune session mesurée n'existe).
- **Followup multi-tours ChatGPT (#260)** : ancrage de conversation par `drain_lifecycle` (3-tuple completed / conversation_id / divergent, extraction bornée 64 KiB/trame, regex `"conversation_id"`, best-effort jamais fatale) ; champs durables `conversation_id` + `conversation_id_divergent` dans le reçu — divergence reportée, jamais un refus ; compatibilité des anciens reçus sans champ prouvée en test. Levée conditionnelle du refus v1 : possession = ligne `chatgpt_submissions(scope, request_key)` avec `dispatch_receipt` présent (lecture SQLite ro, timeout 2 s, base absente/illisible = non possédé), sinon `ThreadNotOwned('chatgpt', ident)` typé ; le followup chatgpt n'est plus renommé `codex_followup` (le contrôle `expert_threads` scope codex était inapplicable). Mode implementation chatgpt toujours refusé ; at-most-once conservé (request_key du followup = identité propre, prouvé en test). `EXPERTS_SESSION_MODES` élargi à `window_continuation`, manifeste chatgpt → `resumable: true`. Limites : validation live Desktop non faite (tests synthétiques SSE/WS injectés, aucun live dispatch chatgpt).
- **Docs `serverName reprise_experts` (#261)** : 13 mentions passées aux préfixes `mcp__reprise_experts__*` et `serverName: reprise_experts` (DELEGATION-PERSISTENCE, CODEX-INTEGRATION, DSH-REPRISE-CODEX-ROUTE, reprise-delegation, MANAGED-UPDATE, ASI1-ORCHESTRATOR.template) avec nuance legacy : les profils gérés déployés avant le renommage ne sont pas régénérés automatiquement — préfixe `mcp__reprise_codex__*` possible jusqu'à la prochaine installation, même serveur. Découverte au passage : `--codex-entry` n'accepte ni `reprise_codex` ni `reprise_experts` — valeurs valides = noms d'entrées du profil (ex. `reprise-harness` → `expert_mcp.py`).
- Suite complète sur dev : **2334 tests OK / skipped=5** (`python3 -m unittest discover -s reprise/tests -q`).

## 0.1.23 — pont Meta AI : redéploiement de la copie pilotable depuis la GUI

- **`metaai_reprise_build.py` : CLI `metaai-integration-inspect/plan/apply/verify`** (JSON stdout, plan consommé par stdin, exit 0/1 — mêmes conventions que `codex-integration-*`) : inspect rend l'état réel (version originale/copie, marqueurs de patch, signature, socket, outils) ; le plan `metaai-reprise` porte l'empreinte de l'arbre de l'originale — apply refuse si Meta AI tourne, si le plan est périmé ou si les outils manquent, puis resynchronise la copie (`refresh_app`, rsync -a --delete), ré-extrait le Sparkle si son empreinte a changé (`Sparkle-real.meta.json`), réapplique patchs + signature, et consigne l'état dans `~/.reprise/metaai-reprise-state.json` ; verify recontrôle le tout.
- **GUI** : carte « Copie Meta AI Reprise » dans la Vue Intégrations (état, préparer le redéploiement, acquittement, appliquer, vérifier) ; dispatch `reprise` → `metaai_cli`.
- 21 tests nouveaux (`test_metaai_reprise_cli.py`), OK sous 3.9 et 3.13.

## 0.1.22 — pont Meta AI : invocation rapide (copie patchée), tour 100 % automatisé

## Notes produit — 23 novembre 2026 (b)

- **Pont UI Meta AI fermé de bout en bout, sans Accessibilité ni CDP (23/11)** — copie patchée « Meta AI Reprise.app » pilotée par socket in-process : injection par **remplacement du binaire Sparkle** de la copie (ré-export du vrai Sparkle ; DYLD_INSERT strippé par AMFI sur les apps enregistrées), **shim Security.framework** ré-exportant la vraie Security et émulant les tokens de session via l'API legacy SecKeychain* (contournement du mur keychain de macOS 26 : `-34018` sans entitlement, `application-identifier` sans profil ignoré, `keychain-access-groups` étranger = SIGKILL AMFI) — **session partagée avec l'originale, aucune connexion requise** ; composer `MetaAIComposerNSTextView` piloté par `insert` + `send` (`insertNewline:` au délégué, confirmation par vidage du composer). **Dispatcher UI + lanceur dans metaaid** (`ui_bridge` dans la connexion) : chaque `dispatch_task` est injecté et soumis automatiquement (marker `.ui-state/`, idempotent). Build/déploiement idempotent `metaai_reprise_build.py` (copie rsync sans xattrs, signature Apple Development, chmod 755 — le bit exec est perdu par `write_bytes`). Validé live : `tache-20261123-151306-c1d6` — dispatch → prompt soumis en 3 s → `answered` en ~25 s, 23 × 7 = 161, `confiance=1`, `source=metaai`. Limites : copie gelée (re-déploiement après chaque mise à jour de Meta AI), TCC propre à la copie au premier accès fichiers, single-instance avec l'originale. [Intégration](docs/integrations/metaai/METAI-QUICKINVOKE.md).

## 0.1.21 — pont Meta AI : transport fichiers WebDAV, TaskStore partagé, daemon metaaid

## Notes produit — 23 novembre 2026

- **Pont Meta AI fermé de bout en bout avec l'agent réel (23/11)** — Meta AI native (`com.meta.endo.vanilla`, SwiftUI, pas d'Electron → pas de CDP ; route AX écartée) intégrée par son **connecteur fichiers** sur un volume webdavfs localhost monté par le daemon `metaaid` (LaunchAgent `app.reprise.metaaid`, wsgidav + watcher embarqués, installateur `metaai-install.py` : plist écrit, launchctl jamais exécuté silencieusement). Cycle `pending → dispatched → answered` sur le **TaskStore partagé** `metaai-tasks.sqlite` : aller par `dispatch_task` (inbox JSON), retour par outbox **clé/valeur sans JSON** (bug tool-call du modèle : tout contenu JSON est rejeté par le connecteur — erreur « A write needs a `contents` string… ») consommé par le watcher → `record_result`. **Pont MCP** `metaai_mcp_server.py` (stdio, zéro dépendance) sur le même store : `enqueue_task`, `dispatch_task`, `get_task` (usage agent exécutant, sans écriture inbox — jamais en double avec Meta AI), `submit_result`, `get_status`, `list_tasks`. Validé live : `tache-20261123-124609-84bf` — 17 × 23 = 391, `confiance=1`, `source=metaai`. Limites : déclencheur du tour manuel ou « Programmé » natif ; webdavfs CLI ne transmet pas les creds d'URL (auth anonymous localhost-only, code creds prêt) ; le grant de partage Meta AI est révoqué au logout. Leçons : ne jamais stat-er un mount webdavfs zombie (crash loop) ; Python 3.9 sans PEP 604. [Intégration](docs/integrations/metaai/METAI-INTEGRATION.md).

## 0.1.20 — route ChatGPT fermée, clones d'app, santé actionnable

Version commune portée à 0.1.20. **Route ChatGPT fermée de bout en bout** (admission durable → dispatch holder CDP dédié → capture de réponse → résultat livré au délégant ; preuve live t1, dispatch opt-in `--chatgpt-dispatch`, `dispatch_receipt` borné). **Holder longue durée** à relance bornée de son propre Chrome (#198 partiel), politique une-fenêtre + titre ReChatGPT, dispatch Entrée primaire. **Clones d'app** ReChatGPT/ReClaude : identité propre, version gelée, auto-update du cloné coupé, module géré `app_clones.py` + vue Intégrations (lecture). **Santé post-update actionnable** : relance réelle de l'app dans toutes les distributions, liens d'action par élément à examiner ; Connexions sans les entrées « serveur dédié » sans service (#93). Suite complète 2084 tests OK ; détails dans les notes produit datées ci-dessous.

## Notes produit — 17 novembre 2026

- **Clones d'app ReChatGPT / ReClaude (17/11)** — Copies APFS à identité propre (`com.reprise.rechatgpt`, `com.anthropic.claudefordesktop.reprise`), version gelée (auto-update du clone désactivé par son identité), originale `/Applications` pristine. Module géré `app_clones.py` (inspect/plan/apply/verify + manifeste `app-clones.json`), gardes PID/disque/originale, re-sign ad-hoc deep ; le holder dédié démarre sur la copie quand elle existe. Vue « Intégrations → Clones d’app » en lecture du manifeste. [Contrat](docs/contracts/APP-CLONES-CONTRACT.md), [runbook](docs/runbooks/APP-CLONES.md).
- **Route ChatGPT Desktop fermée de bout en bout (17/11)** — Validée live (`t1-live-1794938260` : PONG capturé, `delivery=captured`, `completion=sentinel`). Capture v1.1 par le holder : le flux de tokens vit dans le process principal owl, invisible au CDP ; complétude par WS `conversation-turn-complete`, fenêtre calme MutationObserver (20 s), marqueur rendu « réponse terminée » et settle DOM (6 s) ; SSE mort, AXTree écarté (faux positifs), deux sondes identiques ne complètent plus seules ; extraction ancrée (écho du prompt, sentinel `REPRISE-CAPTURE-FIN` prioritaire, pied), dernière sonde retenue. Dispatch Entrée primaire (keyCode 13), bouton en repli, select-all du composeur avant insertion, staging `ready` double et marqueur fsync avant la frontière irréversible. Chaînon admission → dispatch opt-in `--chatgpt-dispatch` (#226) : reçu borné en colonne `dispatch_receipt`, réponse capturée en retour synchrone, `reprise_backends` à `holder_capture_sync` avec le grant, admission seule (#221) sans. `chatgpt_mcp.py` supprimé (cb7989c) ; `operator_isolation_verified` reste `false` ; release/redéploiement des connecteurs gérés restent à faire.

## 0.1.18 — collecte et échéance Claude

Version commune portée à 0.1.18 (application, helpers, connecteurs). Dans Intégrations, la boîte de réception permet de lister les tâches Claude du projet autorisé, de lire un résultat vérifié par empreinte et de l'acquitter explicitement. Le connecteur permet d'activer ou de désactiver `await_task`, ou de conserver le réglage existant. La livraison incertaine n'est jamais rejouée ; un résultat accepté par `submit_result` reste le critère de fin d'une tâche MCP. Le suivi Claude présente une échéance relevée dans le journal comme événement daté, pas comme un état courant.

## 0.1.17 — attente et retour MCP Claude

Version commune portée à 0.1.17. L'outil `await_task` attend une tâche précise pendant une durée bornée ; masqué par défaut, activé explicitement avec `--enable-await` dans l'intégration Claude gérée (une mise à jour ordinaire conserve ce choix). Livraison et retour par MCP (`await_task` ou `get_task`, puis `submit_result`), avec reçus sans rejeu. Un premier aller-retour réel supervisé a confirmé le retour `await_task` → `submit_result` et son acquittement ; il ne démontre ni le réveil autonome d'une conversation froide, ni l'isolation par identité de chat.

## 0.1.16 — retrait du proxy ASI1 et suivi Claude

Suivi passif des chats Claude Desktop déclarés, affichage de leurs observations quota/reset, retrait du proxy planner CUDOS (absence confirmée par une source employé rapportée par l'opérateur le 28 octobre 2026). L'inférence et les appels d'outils conservent le fournisseur direct existant.

## Notes produit — mi-octobre 2026

Consolidées depuis les notes datées de l'ancien README de l'application :

- **Mode partagé intégré (16/10)** — Page Connexion Codex en trois étapes : préparer le serveur, lancer Desktop, vérifier le chat. Reprises automatiques en pause pendant la préparation ; Desktop déjà ouvert jamais fermé ni relancé ; raccordement WebSocket Unix au Desktop installé, expérimental ; lancement automatique à l'ouverture bloqué par changement de version de Desktop.
- **Connexion Codex dans l'interface (16/10)** — Transport enregistré, socket local et serveur d'expertise dédiés ; chemin personnalisé testé sans appel au modèle avant enregistrement ; réglages moteur inclus dans les sauvegardes version 2.
- **Interface et diagnostics (16/10)** — Correction du lancement Desktop : URL Unix avec `localhost` explicite pour éviter le proxy SOCKS interne ; « Arrêter le serveur » passe par `codex app-server daemon stop` avec contrôles d'état préalables (verrou worker, sessions chargées).
- **Connexions par moteur et état courant (15–16/10)** — Distinction configuration chargée / service joignable ; source de quota distincte avec attribution inconnue ; aucun pourcentage de quota inventé ; échéance passée = mesure périmée, jamais épuisement garanti.
