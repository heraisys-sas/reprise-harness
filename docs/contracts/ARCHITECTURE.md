# Architecture de Reprise — état actuel

Référence de l'architecture **livrée**, établie depuis le code de `dev` (`017a7f8`, 28/11/2026) pour #289, recalée sur `b1ba10c` (20/12/2026, v0.3.0 : #564, #600, #625), puis sur `71fc2e0` (27/12/2026) pour la délégation DSH, `remote-ssh` et la revue automatique. La cible multi-harness et ses réserves restent dans [HARNESS-SUPERVISION-ARCHITECTURE](HARNESS-SUPERVISION-ARCHITECTURE.md) ; ce document décrit ce qui existe, ses frontières et ses écarts connus. Il remplace l'ancienne critique d'architecture Astra (retirée de l'arbre le 04/11 ; recommandation A+B conservée ci-dessous).

## En une phrase

Reprise est une application macOS qui **observe** les sessions d'agents (Codex, Harness, Claude, ChatGPT, Meta AI…), **reprend** les travaux interrompus par quota et sert de **service de délégation durable** entre harness, sans inférence propre en arrière-plan ni repli payant à l'usage implicite (les plans à coût fixe, `included`, peuvent être utilisés automatiquement).

## Composants

| Composant | Rôle | Code principal | Point d'accès |
|---|---|---|---|
| Application | Tableau de bord, réglages, connexions, Pilotage, projets, services | `reprise/swift/` (`Native.swift`, `Dashboard.swift`, `Integrations.swift`, `ChildService.swift`, `CodexDaemon.swift`, `ServicesPage.swift`, `PilotageChat.swift`, `Pilotage/`, `ProjectsUI.swift`, `ProjectsEditors.swift`) | `Reprise.app` |
| CLI | Opérations explicites (intégrations, état, mises à jour, Quick Apply) | `reprise/reprise` | `reprise <commande>` |
| Scheduler | Relance des interruptions quota Codex confirmées, une fois par événement ; reste un LaunchAgent hors de Reprise.app pour pouvoir la réveiller (décision opérateur 20/12, #604) | `scheduler.py`, `scheduler_service.py` | LaunchAgent `local.agent-reprise` (`reprise tick`) |
| Pont MCP de délégation | Outils `reprise_*` pour les harness clients | `expert_mcp.py`, `expert_router.py`, `delegation_*.py` | stdio, entrée gérée `reprise-harness` |
| Connecteur Claude Desktop | Réception (`get_task`/`await_task`/`submit_result`) + délégation sortante | `claude_mcp.py`, `desktop_task_store.py` | stdio, entrée gérée de `~/Library/Application Support/Claude/claude_desktop_config.json` |
| `claude-desktopd` | Daemon Quick Apply : déclenche un tour Claude Desktop — **enfant de Reprise.app** (`reprise service-run quick-apply`), lancé à son ouverture, relancé s'il s'arrête, sorti si elle meurt (décision opérateur 16/12, #564) | `ChildService.swift` (père), `managed_services.py`, `claude_desktop_quick.py`, `desktop_mode.py` | socket `~/.reprise/run/quick-entry.sock` (dossier 0700, #323) |
| `checkpoint-completions` | Pseudo-modèle de compaction DSH (#335) — **enfant de Reprise.app** (`reprise service-run checkpoint-completions`), comme `claude-desktopd` ; le tick n'en lit plus que la santé (décision opérateur 16/12, #564). Extraction PCC via `fm serve` tenu par Terminal.app (`fm_serve.py`, #600/#602, remplace `terminal-relay` archivé) | `ChildService.swift` (père), `managed_services.py`, `checkpoint_completions.py`, `service_supervisor.py`, `fm_serve.py` | TCP `127.0.0.1:8778`, jeton `~/.reprise/run/checkpoint-completions.token`, socket `~/.reprise/run/fm.sock` |
| `codexd` | `codex app-server --listen unix://…` — **enfant de Reprise.app** : lancé à son ouverture (réglage actif par défaut), relancé s'il s'arrête (superviseur commun `ChildService`, #564), arrêté à sa fermeture ; une sollicitation Codex qui le trouve arrêté ouvre Reprise (décision opérateur 15/12, #545). Lancé via l'intermédiaire `reprise service-run codexd` (`codex_daemon.serve_supervised`) : garde-fou `parent_guard`, codex petit-enfant de Reprise, arrêté si Reprise meurt ; SIGKILL de dernier recours sur tout le groupe (décision opérateur 17/12, #564) | `CodexDaemon.swift`, `ChildService.swift` (père), `managed_services.py`, `codex_daemon.py`, `codex_rpc.py`, `codex_expert.py` (clients) | socket `~/.reprise/run/codex-app-server.sock` (lien publié par Codex vers son socket privé) |
| Pont ChatGPT | Admission durable + holder CDP qui dispatch et capture la réponse | `chatgpt_quick.py`, `chatgpt_desktop_pipe.py` | état `chatgpt-state`, socket du holder `~/.reprise/run/chatgpt-cdp.sock` (#323) |
| `metaaid` | Pont fichiers Meta AI (inbox/outbox JSON) et injection UI ; passera sous Reprise.app au lot 3 de #564 | `metaaid.py`, `metaai_taskstore.py`, `metaai_ui_dispatch.py`, `metaai_mcp_server.py` | LaunchAgent `app.reprise.metaaid`, `connections/metaai.json`, socket ReMetaAI `~/.reprise/run/metaai-reprise-trigger.sock` (#323) |
| Experts locaux et distants | Foundation Models (local), Claude Code (CLI), IronClaw (SSH, payant, jamais automatique) | `apple_expert.py`, `claude_expert.py`, `ironclaw*.py` | appel explicite |
| Délégation DSH | Session DSH par tour, outils Reprise transmis dans la limite des droits du demandeur ; tours détachés de DSH, AutoClaw, Claude Code et `remote-ssh` (#646, #754) | `dsh_expert.py`, `dsh_tools.py`, `dsh_jobs.py` | `reprise_delegate` |
| Agent d'une autre machine | Demande confiée par SSH, une fiche par machine, appel nommé seulement ([REMOTE-SSH](REMOTE-SSH.md), #770) | `remote_agent.py`, `dsh_relay.py` | `reprise_delegate(backend="remote-ssh")` ; CLI `reprise remote-agent` |
| App AutoClaw | File de demandes que l'app vient lire par MCP, sur son crédit, appel nommé seulement ([AUTOCLAW-APP](AUTOCLAW-APP.md), #779) | `autoclaw_app.py`, `metaai_taskstore.py` | `reprise_delegate(backend="autoclaw-app")` ; CLI `reprise autoclaw-app` |
| Mission DSH isolée | Micro-VM Apple `container`, désactivée par défaut ([DSH-MICRO-VM](DSH-MICRO-VM.md), #313) | `dsh_vm.py`, `dsh_relay.py`, `container_service.py` | CLI `reprise dsh-vm` |
| Mémoire projet | Mémoire locale chiffrée, opt-in, sans inférence ; réactivation du partage inter-harness via la base alimentée par le compactage actée le 20/12 (décision opérateur D07, #324) | `orchestrator_memory*.py`, `memory_admin.py`, `coordinator_recall.py` | CLI `memory-inspect`, `memory-recall` (« Déjà traité ? » de Pilotage, #520) |
| Service gh et travail sur issue | Accès GitHub audité par acteur (`OP_PATHS`, #306) ; `reprise_issue_take`/`save`/`finish` (#299) | `reprise_gh*.py`, `reprise_issue_*.py`, `perimetre_guard.py` | stdio `reprise_gh_mcp.py` ; CLI `reprise gh`, `reprise work gc`, `reprise work photo`/`photos`/`restore`/`sweep` ([photos](../specs/PHOTOS-ISSUE.md)) |
| Registre projets | UUID de projet ↔ workspaces de harness | `project_registry.py` | CLI `reprise project-list` / `project-create` / `project-associate` |
| Mises à jour gérées | Bundle relocalisable, releases d'intégration, plan/apply/verify | `managed_update.py`, `package_helpers.py`, `harness_integration.py`, `claude_integration.py`, `codex_config_update.py` | `~/Library/Application Support/Reprise/integration-releases/<sha256>` |

## Supervision des services (#564)

Reprise.app est le père de tout service qui la sert (décision opérateur 16/12, #564) : ni LaunchAgent ni processus détaché pour ces services.
- **Superviseur** `ChildService` (Swift) : un `Process` par service (`codexd`, `claude-desktopd`, `checkpoint-completions`, `chatgpt-holder`), fin signalée par le noyau (`terminationHandler`), relance à délai croissant (1 → 60 s, remis à zéro après 2 min stables), disjoncteur (plus de 5 sorties en 10 min → « en échec », relance manuelle), socket tenu par un processus extérieur jamais remplacé mais re-sondé toutes les 10 s. À la fermeture de Reprise (`applicationWillTerminate`), les 4 enfants sont arrêtés en parallèle. Carte « Services enfants de Reprise » dans Intégrations / page Services.
- **Service Apple `container`** : tenu par launchd et partagé avec Claude Desktop, donc pas un `ChildService`. Reprise le démarre à son ouverture, puis avant chaque test isolé du worker ou mission `dsh-vm`, s'il est arrêté (`container_service.py`, `reprise container-service-startup`) et ne l'arrête jamais ; un échec est un avertissement dans la page Services (décision opérateur 25/12, #313). Sa cause figure dans le reçu, et les appels automatiques n'essaient plus pendant 2 min ; l'ouverture de Reprise et le bouton « Vérifier et démarrer » réessaient toujours (décision opérateur 28/12, #823).
- **Côté enfant** : `reprise service-run <service>` prépare l'état puis sert au premier plan dans le même processus ; refus sans `REPRISE_PARENT_PID`. `parent_guard.py` enregistre ce pid dans kqueue (`EVFILT_PROC`/`NOTE_EXIT`) : l'enfant sort dès que Reprise meurt, même par crash.
- **Plus d'autre lanceur** : `desktop_mode.daemon_start`/`daemon_startup`, `service_supervisor.checkpoint_start` et le playbook Ansible ne lancent plus rien (`managed_by_reprise`) ; `daemon_stop` refuse d'arrêter par la CLI un enfant d'une Reprise vivante.
- **Holder ChatGPT (lot 2)** : `reprise service-run chatgpt-holder` ; ReChatGPT reste enfant du holder (pipe CDP), donc petit-enfant de Reprise, et se ferme avec lui ; les clients (`send`, bouton ReChatGPT) ouvrent Reprise au lieu de lancer un holder (décision opérateur 16/12, #564).
- **Écarts connus** : metaaid (lot 3) encore LaunchAgent ; le scheduler reste volontairement un LaunchAgent hors de Reprise.app pour pouvoir la réveiller (décision opérateur 20/12, #604) ; ReClaude ouverte par LaunchServices (père launchd par construction) : Reprise la ferme en quittant (fermeture normale) (décision opérateur 16/12, #564).

## Délégation : le chemin d'un appel

```text
Harness client (Codex, DSH, Claude Code, Claude Desktop)
  → outil MCP reprise_delegate(request_key, question, kind[, backend, model, budgets])
  → expert_mcp.Bridge : validation, budgets admis (#279), portes manifeste,
    admission durable (delegation_store) AVANT tout envoi
  → backend : codex (codexd) | claude-code (CLI) | claude-desktop (Quick Apply + MCP)
              | chatgpt (holder CDP) | metaai (inbox fichiers) | foundation-models | ironclaw
              | dsh | autoclaw | antigravity-cli | remote-ssh (nommé seulement)
  → reçu durable ; résultat lu par wait_result / reprise_requests / reprise_reconcile
```

Invariants (détail : [DELEGATION-PERSISTENCE](DELEGATION-PERSISTENCE.md)) :
- **Admission ≠ envoi ≠ résultat.** Aucune transaction ne couvre un appel externe ; un envoi incertain devient `indeterminate` et se réconcilie, il n'est jamais rejoué automatiquement.
- **`request_key` persistée par l'appelant**, ou générée et rendue si elle manque (décision opérateur 23/12, #682) : la même clé rend le même reçu après redémarrage ; la lignée passe par `parent_request_key`.
- **Aucun repli payant à l'usage implicite.** Le routeur (`expert_router`) ne substitue qu'entre routes `free`/`included`, jamais vers une route `paid` ou `unknown`, jamais après un refus de manifeste. #288 exigeait un prix externe corroboré pour la cible explicite ; depuis #310 (30/11), une route `free`/`included` **de capacité comparable** est servie sans prix (un candidat au prix corroboré reste préféré), jamais un backend léger ou local (`light` au registre : `foundation-models`, raison `light_without_price`) ; la `default_chain` de l'opérateur est inchangée. Reçu : `requested_route`, `served_route`, `substitution_reason: refusal:<cause>`, `served_billing`, `price_basis: none|corroborated`. Sans candidat, le refus d'origine porte `eligible_backends`, rien n'est lancé.
- **Claude Desktop (recommandation Astra A+B, 20/10)** : Quick Apply déclenche, MCP `get_task`/`await_task` remet la demande, SQLite conserve ; seul `submit_result` validé vaut retour.
- **Backends asynchrones** (metaai, chatgpt) : l'admission rend la main ; la réponse se collecte par `wait_result` sur la même clé.

## Déclarations de backends

| Source | Ce qu'elle déclare |
|---|---|
| `reprise/experts-manifest.json` (obligatoire depuis #276) | backends activés, capacité, reprise de session, `default_chain`, `automatic_fallback` |
| `backend_registry.py` (source unique depuis #292) | facturation déclarée, modes, handler, session, écriture, consentement, snapshot mémoire |
| `expert_mcp.py` | `EXPERTS_HANDLED_BACKENDS` et `WORKSPACE_WRITE_BACKENDS` dérivés du registre ; budgets admis (`BACKEND_BUDGETS`, #279) |

Registre unifié par #292 (`31b6d58`) : metaai `free`, claude-desktop `included`, ironclaw `paid` (jamais automatique) ; cohérence vérifiée par `test_backend_registry_consistency.py`.

## État durable

L'état vit sous `~/Library/Application Support/Reprise/`, jamais dans le dépôt : `state/` (SQLite privés : reçus de délégation, tours actifs, journal de routage, quotas, tâches Desktop), `integration-releases/` (bundles immuables adressés par empreinte), `connections/` (configurations explicites, p. ex. `metaai.json` avec `bridge_root`), états propres à ChatGPT et Meta AI, `pilotage-conversations.json` (conversations du chat Pilotage, en clair, 0600). Exception : les missions et journaux de `reprise dsh-vm` sont dans `~/Projets/reprise-harness/workspaces/dsh-vm/<route>/state/` ([DSH-MICRO-VM](DSH-MICRO-VM.md), choix opérateur 26/12, #313). Les registres chiffrés passent par `vault.py` (Trousseau `local.reprise.vault.v1`). Aucune donnée d'état n'est copiée dans un bundle (`package_helpers`).

### Stockage SQLite (D07, phases 1–4 — fusionné dans `dev` @ `ef18cce`)

- **Mémoire inter-harness** : `memory.sqlite` unifiée (`memory_store.py`, `memory_mcp.py`, outils `reprise_memory_search`/`get`/`put`/`link`/`checkpoint` exposés sur les ponts Claude, Claude Code, Antigravity et DSH).
- **Socle** : `sqlite_wal_kit.py` (Python 3.9, stdlib) : WAL + `busy_timeout`, `schema_migrations` (`check_component_version` avant `enable_wal` : une base de version future est refusée sans être modifiée), `private_file()` (`lstat` + `chmod 0600` sans fermer de fd existant qui libérerait les verrous `fcntl` du processus, création `O_CREAT | O_EXCL | O_NOFOLLOW` si absent, sidecars `-wal`/`-shm` durcis à `0600`), lecteurs `open_read_only` / `connect_ro_wal_safe` (repli sur copie privée via `/bin/cp` en processus fils). `sqlite_store_kit.ensure_private_db_file()` délègue à `private_file()`.
- **Fusionné** : `gh-state.sqlite` (revues + travail ; anciens `gh-reviews.sqlite`/`gh-work.sqlite` importés puis conservés).
- **WAL + 0600 + `schema_migrations`, fichiers séparés** : `tasks.sqlite` (sentinelle d'initialisation de l'état), `expert.sqlite`, `verify.sqlite`, rule-proposals, `quick.sqlite`, `chatgpt.sqlite`, `metaai-tasks.sqlite`, `connection.sqlite`.
- **Non fusionnés** : tasks/expert/verify/policy-proposals restent séparés (écrivains et cycles de vie distincts, daemons anciens qui écrivent directement dans `tasks.sqlite`/`quick.sqlite`, import d'état qui contrôle chaque base ; une fusion exige une migration à chaud multi-processus sans gain de sûreté). `connection.sqlite` : un seul ouvreur (`claude_desktop.open_state`), migré à bas risque.
- **Frontières inchangées** : `gh-actors.sqlite` et `local-admissions.sqlite` (rollback, `synchronous=FULL`) ne sont ni fusionnés ni passés en WAL ; `projects.sqlite` reste en journal rollback car `orchestrator_memory._REGISTRY_PROBE` exige l'en-tête de format 1/1 (non-WAL) et refuse un `-journal` résiduel ; `memory_admin.py` exige le même en-tête 1/1 et refuse tout `-journal`/`-wal`/`-shm`.

## Frontières et règle d'or (décision opérateur 20/12, D12)

Trois seuls garde-fous non négociables : (G1) jamais de coût payant à l'usage implicite ; (G2) jamais de fuite de secret ; (G3) jamais d'action irréversible silencieuse. Tout le reste suit un défaut opérationnel : auto-détection de l'environnement standard (`expert_mcp.default_backend_paths()`, `antigravity_integration._resolve_claude_program()` depuis #640, `claude auth status --json`, `AUTO_ROUTES` par défaut sur `dsh`/`autoclaw`, jeton `checkpoint-completions.token` lu par défaut), les flags ne servent qu'à surcharger.

- **Lecture et action séparées** : les observateurs (`detect.py`, `claude_session_observer.py`, `codex_thread_observer.py`, `quota_knowledge.py`) ne déclenchent jamais de commande.
- **Pas d'inférence de fond** : Reprise n'appelle un modèle que sur demande explicite (délégation, pilote Apple opt-in). Exception : une fusion demandée (`pull.merge`) sans revue croisée, CI verte, déclenche une revue par `claude-code` sans outils, en route `free` ou `included`, deux cycles de corrections au plus par PR. Reprise s'abstient si la PR touche `.github/`, la garde GitHub, le périmètre ou le masquage des secrets (`reprise_gh_autoreview.py`, #633).
- **Daemons d'autrui** : Claude Desktop n'est jamais tué ni redémarré ; `codexd` est un enfant de Reprise (décision opérateur 15/12, #545), Reprise n'arrête que le processus qu'elle a lancé ; l'état d'un service se vérifie par `connect()` sur son socket.
- **Intégrations** : `inspect → plan → apply → verify → remove`, sauvegardes privées, aucune activation implicite du client ([INSTALLATION-CONTRACT](INSTALLATION-CONTRACT.md)).
- **Écriture déléguée** : `mode=implementation` (Codex) écrit dans le projet du pont, réseau coupé (#252) ; `expertise` reste en lecture seule.

## Modules livrés mais non branchés

`evidence_citations.py` (#268) et `competence_{types,stats,rank}.py` (O1) ont été retirés du tronc (non branchés, non empaquetés ; contrats déjà archivés). `reprise_gh.py` (#270) et `perimetre_guard.py` sont empaquetés et branchés (service gh, #299).

## Écarts connus

| Écart | Suivi |
|---|---|
| Substitution automatique : prix externe plus exigé pour une route `free`/`included` comparable (#310) ; metaai reste asynchrone, jamais substitué | #288, #310 |
| Capture ChatGPT incomplète (écho du prompt) | #288 (#280 fermé) |
| Matrice multi-harness et service unifié de réception | [HARNESS-SUPERVISION-ARCHITECTURE](HARNESS-SUPERVISION-ARCHITECTURE.md) |
| Modèle « Super Team » généralisé (projets non-code/hybrides, `council`/`lanes`/`review_panel`, vérifieurs pluggables) — cible non implémentée | [SUPER-TEAM-WORKFLOW](../specs/SUPER-TEAM-WORKFLOW.md), #653, #646 |
| MCP inversé (relais d'un outil MCP tiers par Reprise, mesuré avec OpenTelemetry) — prototype dans `experiments/`, non intégré | [MCP-INVERSE](../specs/MCP-INVERSE.md), #685, #683 |
| Pilotage des agents locaux par ACP (Claude Code, Codex) — prototype dans `experiments/`, non intégré | [ACP](../specs/ACP.md), #688 |
| Prédicteur d'issue des délégations en mode ombre, sans effet sur le routage (export OpenTelemetry éventuel) — en pause ; seul le rapport sur l'historique, `reprise delegation-report`, existe | [OPENTELEMETRY](../specs/OPENTELEMETRY.md), #700 |
