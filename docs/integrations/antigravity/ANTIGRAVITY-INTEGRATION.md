# Intégration Antigravity ↔ Reprise (#341)

Spécification technique et constats du **Lot 0** pour l’intégration bidirectionnelle entre **Google Antigravity** (`Antigravity.app` et CLI `agy` / `language_server`) et **Reprise**, dans les limites des contrats [DELEGATION-CHANNELS](../../contracts/DELEGATION-CHANNELS.md), [ROUTEUR-DELEGATION-CONTRACT](../../contracts/ROUTEUR-DELEGATION-CONTRACT.md), [QUOTA-KNOWLEDGE](../../contracts/QUOTA-KNOWLEDGE.md) et [HANDOFF-CHECKPOINT-CONTRACT](../../contracts/HANDOFF-CHECKPOINT-CONTRACT.md).

---

## 1. Constats locaux établis (02/12/2026, `Antigravity.app` `hub-2.37.0`)

Relevés effectués en lecture seule sur `/Applications/Antigravity.app` et les endpoints locaux de `language_server` (sans inférence payante ni persistance d’identifiants) :

### 1.1 Découverte locale et serveur de langage
- Le binaire `/Applications/Antigravity.app/Contents/Resources/bin/language_server` émet un fichier de découverte sous `~/.gemini/antigravity/daemon/hub_<port>.json` (permissions `0600`) contenant les clés `pid`, `httpPort`, `httpsPort`, `lsVersion` et `csrfToken`.
- Les sessions agent reçoivent dans leur environnement `ANTIGRAVITY_LS_ADDRESS`, `ANTIGRAVITY_CSRF_TOKEN`, `ANTIGRAVITY_LS_VERSION`, `ANTIGRAVITY_APP_DATA_DIR`, `ANTIGRAVITY_PROJECT_ID` et `ANTIGRAVITY_AGENTAPI_EXE`.
- Le wrapper `~/.gemini/antigravity/bin/agentapi` délègue à `language_server agentapi` (`new-conversation`, `send-message`, `get-conversation-metadata`).
- Endpoints Connect HTTP+JSON observés en fonctionnement réel (en-tête `x-antigravity-csrf-token`) :
  - `/exa.language_server_pb.LanguageServerService/GetUserStatus` → retourne `userStatus.planStatus` (`planInfo.planName`, `teamsTier`, `monthlyPromptCredits`, `availablePromptCredits`, `availableFlowCredits`), `userStatus.userTier` (`id`, `name`) et `userStatus.cascadeModelConfigData.clientModelConfigs[]` avec `label`, `modelOrAlias` et `quotaInfo` (`remainingFraction` dans `[0, 1]`, `resetTime` ISO 8601 UTC ; `{}` lorsque le modèle n’expose pas de quota).
  - `/exa.language_server_pb.LanguageServerService/GetAvailableModels` et `GetMcpServerStates` (liste/état des serveurs MCP chargés).
  - `/exa.language_server_pb.LanguageServerService/RefreshMcpServers` (rechargement MCP exposé dans le service).
  - `/product.v1.ConversationService/ListConversations` (retourne `conversations[]` avec `id`, `metadata.{createTime, projectId, rootConversationId}`, `state`, `annotations`).
- Journaux locaux de session : `~/.gemini/antigravity/brain/<conversation_id>/.system_generated/logs/transcript.jsonl` (JSONL avec `step_index`, `source`, `type`, `content`, `tool_calls`).

### 1.2 Plugins, hooks et CLI `agy` (`1.5.22`, relevé du 03/12/2026)
- Structure native d’un plugin Antigravity (`~/.gemini/config/plugins/<nom>/` ou `.agents/plugins/<nom>/`, enregistrable via `plugins.json` seulement à l'intérieur du workspace, voir #542) : `plugin.json`, `mcp_config.json`, `hooks.json`, `rules/AGENTS.md`, `skills/<skill>/SKILL.md`.
- Événements documentés dans `hooks.json` : `SessionStart`, `PreToolUse`, `PostToolUse`, `PreInvocation`, `PostInvocation`, `Stop`, avec `injectSteps` (`systemMessage`, `userMessage`, `errorMessage`) et `terminationBehavior` (`force_continue` / `terminate`).
- **CLI `agy` standalone installé** (`~/.local/bin/agy`, version `1.5.22`, état sous `~/.gemini/antigravity-cli/`, `settings.json` distinct, partage `~/.gemini/config/`) :
  - Mode non interactif pour Reprise → CLI : `-p`/`--print`, `--mode {accept-edits,auto,plan}`, `--output-format {text,json,stream-json}`, `--json-schema`, `--model`, `--effort {low,medium,high,xhigh,max}`, `--resume <id>` (`-r`/`-c`), `--disable-slash-commands`, `--sandbox`, et **`--settings <json|chemin>`** (réglages de session éphémères sans modifier `settings.json` utilisateur ; clés repérées dans le binaire : `modelProvider`, `apiKey`, `customModels`).
  - **`agy usage --json`** : exécuté sans inférence (`usage` à `0` tokens), retourne un JSON structuré par groupes (`groups[].buckets[]`) avec `window` (`weekly`, `5h`), `remaining_fraction` et `reset_time` ISO 8601 (`Gemini Models` et `Claude and GPT models`).
  - Sous-commandes complémentaires : `agy models` (catalogue des IDs et efforts), `agy conversations {list,clean,compact}`, `agy plugin`, `agy mcp`, `agy acp`.
- Flags relevés dans `language_server --help` et chaînes statiques : `-model_api_client_type=ccpa|gemini`, `-inference_api_server_url`, `-gemini_dir`, `-app_data_dir`, `-config_dir`, `-headless`, `-standalone`, `-persistent_mode`, `ANTIGRAVITY_GEMINI_DIR`, `AUTH_MODE_GEMINI_API_KEY`, `GEMINI_API_KEY`, `AGY_LLM_GATEWAY_URL`, `AGY_LLM_GATEWAY_MODELS`.
- Symboles internes de compaction repérés dans `language_server` et `agy` (non documentés publiquement) : `LIFECYCLE_HOOK_ON_COMPACTION`, `hooks_go_proto.OnCompactionArgs` (`InteractionId`, `StepIndex`, `Summary`), `localharness_go_proto.OnCompactionArgs`, `AntigravityCompactionConfig`, `TRAJECTORY_COMPACTION_ROLLING_CHECKPOINT`, `enable-compact-slash-command`.

### 1.3 Éléments restant à confirmer hors sandbox / en conditions réelles
- Exacte configuration `--settings` / `GEMINI_API_KEY` et forme des erreurs `429 RESOURCE_EXHAUSTED` / `QuotaFailure` sur `agy -p` / `language_server -model_api_client_type=gemini` avec clé Google AI Studio (et vérification de l’isolation complète vis-à-vis du compte OAuth de `Antigravity.app`).
- Différence éventuelle de compte ou de granularité entre `LanguageServerService/GetUserStatus` (`Antigravity.app`) et `agy usage --json`.
- Déclenchement effectif d’un handler `OnCompaction` depuis `hooks.json` et comportement de `AGY_LLM_GATEWAY_URL` / `-inference_api_server_url` vis-à-vis de `reprise/checkpoint_completions.py` (`#335` lot 3).
- Comportement réel de `RefreshMcpServers` et `GetMcpServerStates` après installation du plugin Reprise sans redémarrage d’`Antigravity.app`.

---

## 2. Principes d’architecture et règles du canal

### 2.1 Adaptateur géré `reprise/antigravity_integration.py` (Antigravity → Reprise)
- L’adaptateur suit le même cycle `inspect / plan / apply / verify / remove` que `reprise/harness_integration.py` et `reprise/claude_code_integration.py` : verrou coopératif, manifeste `managed.json`, journal `operation.json` et sauvegardes privées avant modification (choix d'agent, à valider).
- Emplacement du plugin : `~/.gemini/config/plugins/reprise-harness/`, découvert nativement par agy, sans entrée `plugins.json` ni portée projet. agy refuse une entrée `plugins.json` qui pointe hors du workspace (relevé `cli.log` du 15/12) ; une ancienne installation (copie sous `Application Support/Reprise/antigravity-integration/plugins` + entrée Reprise dans `plugins.json`) est migrée par le plan : seule l'entrée Reprise est retirée, avec sauvegarde, et `verify` contrôle `agy plugin list` (décision opérateur 15/12, #542).
- Les réglages interactifs `~/.gemini/antigravity-cli/settings.json` (`model`, `trustedWorkspaces`) ne sont pas poussés : un plugin global démarre aussi dans un workspace non approuvé, et la route Reprise fixe son modèle à chaque appel (choix d'agent, à valider, #542).
- Les chemins MCP et scripts du plugin pointent vers la copie versionnée sous `Application Support/Reprise/integration-releases/<empreinte>/` et ne pointent jamais vers le clone source ni vers un bundle mobile (choix d'agent, à valider).
- Le composant `antigravity` est intégré dans `reprise/package_helpers.py`, `reprise/managed_update.py`, `reprise/setup_check.py`, `deploy/ansible/roles/reprise_integrations/`, le CLI `reprise antigravity-integration-*` et l’onglet **Intégrations** (`reprise/swift/Integrations.swift`) (choix d'agent, à valider).
- L’outil `reprise_gh_mcp.py` n’est exposé qu’avec un jeton d’acteur dédié `antigravity` et sans jamais stocker ni afficher de secret (décision opérateur, #270).
- **Écriture par Claude Code** : avec la route `claude-code`, le plugin accorde le mode `implementation` (`--claude-code-workspace-write`, `--claude-worker-token-file`). Claude Code modifie les fichiers du worktree de l'issue, sans shell ; `reprise_issue_save` enregistre. Le jeton de l'acteur `claude-code-worker`, commun avec DSH, reste émis par l'opérateur : sans lui, l'appel rend `blocked_auth` (décision opérateur 24/12, #692).
- Le droit est accordé par défaut avec la route ; `--no-claude-code-workspace-write` au plan la limite à l'expertise ; ce choix est conservé par les plans suivants. `inspect` rend `claude_workspace_write` et `claude_worker_token_present` (choix d'agent, à valider).
- Une implémentation, ou une revue `dsh` (900 s au plus), dépasse les 180 s du client MCP d'Antigravity : l'appeler avec `return_mode: "receipt"`, puis enchaîner `wait_result` (choix d'agent, à valider).

### 2.2 Deux routes distinctes et politique de confidentialité (Reprise → Antigravity)
- Les deux routes `antigravity-app` (compte Google OAuth) et `antigravity-cli` (clé API Google AI Studio) restent strictement séparées et ne sont jamais fusionnées ni substituées silencieusement l’une par l’autre (choix d'agent, à valider).
- `antigravity-app` reste en classe de facturation `unknown` par défaut tant que `GetUserStatus` n’a pas observé un plan `free` ou `included`, et son écriture workspace reste fermée par défaut (`workspace_write_default: False`) (décision opérateur 30/11, #310).
- `antigravity-cli` fonctionne dans un répertoire isolé dédié (`--app_data_dir` / `ANTIGRAVITY_GEMINI_DIR`) avec liste blanche d’environnement afin de ne jamais hériter des jetons OAuth d’`Antigravity.app` ni d’autres fournisseurs (choix d'agent, à valider).
- `antigravity-cli` sur clé API gratuite Google AI Studio est déclaré en classe `free` et avec le niveau de confidentialité `privacy: 'non_private'` dans `reprise/backend_registry.py` et `reprise/policy/routing.dl` ; il est refusé sur les tâches ou dépôts marqués privés sauf opt-in explicite, et ne bascule jamais vers un projet facturé à l’usage (décision opérateur 30/11, #310 ; choix d'agent, à valider).

- **Clé Google AI Studio gérée par Reprise** : fichier 0600 `~/Library/Application Support/Reprise/credentials/gemini-api-key.key`, enregistré depuis la carte Antigravity ou par `reprise agy-key-save` ; la route `antigravity-cli` le lit avant l'environnement. L'authentification d'agy passe par la clé (`modelProvider: "gemini"`), pas par OAuth (décision opérateur 15/12, #552).
- **Modèle fixé à chaque appel** de la route `antigravity-cli`, premier tour et suites : `--model "Gemini 4 Hydrogen (Medium)"` par défaut, ou le modèle demandé par l'appelant (décision opérateur 24/12, #698). Essais sur agy 1.5.22 et 1.6.3 avec un faux fournisseur local :
  - `agy -p "/model <nom> <prompt>"` est refusé (`/model takes no arguments`) : ce préfixe ne marche qu'en session interactive ;
  - un modèle inconnu dans `--settings` est remplacé en silence (« Gemini 4 Helium (Medium) » devenait Gemini 4 Neon ou Gemini 3.1 Pro), alors qu'inconnu dans `--model` il fait échouer l'appel ;
  - Helium manque au catalogue d'agy en mode clé API ; demandé explicitement, il passe par l'URL `gemini-api://gemini-helium`, avec la même clé.
- **Écrire et exécuter** : une délégation à `antigravity-cli` modifie les fichiers et lance des commandes dans le seul dossier du projet (décision opérateur 28/12). Réglages du tour : `--mode accept-edits`, `--sandbox`, `toolPermission: "proceed-in-sandbox"` et `write_file(<projet>)`. Jamais `--dangerously-skip-permissions`. Essais sous Linux avec un faux fournisseur, à confirmer sur le Mac :
  - les commandes n'écrivent que dans le projet et `/tmp` ; `.git` reste en lecture seule (ni `git add` ni commit), et le réseau est coupé ;
  - une commande hors du bac à sable, ou un fichier hors du projet, est refusée. agy arrête alors le tour sans réponse : Reprise relance une fois la même conversation, puis nomme l'action refusée (`denied_actions` dans le reçu) ;
  - une règle `deny` `unsandboxed(*)` bloque aussi les commandes du bac à sable : ne pas l'ajouter.
- **Réglages de session par projet** : `~/.reprise/settings/agy/<id du projet>.json` (liste blanche `model`, `modelProvider` ; ni clé ni chemin), passés par `--settings`. `~/.reprise/settings/<harnais>/` est l'emplacement commun des réglages de ce type pour les autres harnais (`runtime_paths.harness_settings_dir`). `reprise agy` (et le bouton « Ouvrir agy dans ce projet ») déduit le projet Reprise du dossier courant, injecte la clé et lance agy ; `~/.gemini/antigravity-cli/settings.json` et `~/.zshrc` ne sont jamais écrits, aucun chemin de workspace n'y est requis : un plugin global démarre aussi dans un workspace non approuvé (essai du 15/12) (décision opérateur 15/12, #552).

### 2.3 Compactage et passage de session (`#335`)
- Un lecteur lecture seule `antigravity` dans `reprise/handoff_readers.py` lit les trajectoires locales d’Antigravity uniquement dans la portée du même projet Git (`same_project`), après masquage par `secret_patterns.py` (choix d'agent, à valider).
- Les hooks `SessionStart` / `PreInvocation` / `Stop` du plugin injectent le checkpoint déterministe Reprise ou rappellent `reprise_handoff_checkpoint` sans boucle ni inférence ; l’usage de `OnCompaction` ou de `checkpoint_completions.py` reste subordonné aux sondes du Lot 0 (choix d'agent, à valider).

### 2.4 Quotas séparés (`quota_knowledge.py` et `Dashboard.swift`)
- Les observations `Antigravity.app` (via `GetUserStatus`) et `antigravity-cli` (refus/limites RPM, TPM, RPD de Google AI Studio) restent indexées sur des routes et pools distincts avec identités pseudonymisées par HMAC local, sans jamais écrire de jeton, d’adresse e-mail ni de clé API dans SQLite (décision opérateur, #15 ; QUOTA-KNOWLEDGE).
- L’interface `Dashboard.swift` affiche séparément les jauges par groupe de modèles d’`Antigravity.app` (avec plan et reset en heure locale 24h) et l’état dédié `Antigravity CLI · Google AI Studio (Gratuit · Non privé · Pool indépendant)`, sans jamais inventer de pourcentage quand la source n’en expose pas (choix d'agent, à valider).

---

## 3. Découpage en lots

| Lot | Périmètre | Critère de sortie |
|---|---|---|
| **Lot 0** | Sondes lecture seule + cette spécification | Constats vérifiés et `reprise doc-provenance` propre |
| **Lot 1** | `reprise/antigravity_integration.py` + plugin géré | `inspect/plan/apply/verify/remove` testés sur fixtures |
| **Lot 2** | `managed_update.py`, `package_helpers.py`, `setup_check.py`, Ansible, `Integrations.swift` | Release + UI compilée (`swiftc -parse`) + tests verts |
| **Lot 3** | Lecteur `antigravity` dans `handoff_readers.py` + `hooks.json` (+ sonde compaction) | Checkpoint de passage testé sur fixture Antigravity |
| **Lot 4** | Routes `antigravity-app` et `antigravity-cli` + champ `privacy` (`backend_registry`, `routing.dl`) | Tests de non-fusion, fail-closed et politique |
| **Lot 5** | Lecteur quota `GetUserStatus` + suivi AI Studio dans `quota_knowledge.py` + `Dashboard.swift` | Jauges distinctes et fraîcheur vérifiées par tests |

## Relance automatique des conversations agy CLI interrompues (#598)

- **Détection** (lot 1) : les conversations de `~/.gemini/antigravity-cli` sont lues comme celles de l'app. Un 503 « high demand » qui arrête le tour donne `rate_limited` (`retry_source=local_backoff`). Un 429 à échéance donne `quota_confirmed`, avec trois formats d'échéance reconnus : « Resets in », « Please retry in 9h9m11s » et `retryDelay` du palier gratuit AI Studio.
- **Relance** (lot 2, `reprise/agy_continuation.py`, appelée par le tick) : `agy --settings <réglages du projet> -r <conversation> -p <consigne> --output-format stream-json` dans le dossier de la conversation, avec la clé AI Studio de Reprise injectée dans l'environnement seulement.
- **Bornes** (choix d'agent, à valider) :
  - aucune relance tant qu'un client agy tient la conversation (verrou `presence/<id>.lock`) : la session ouverte dans le Terminal reste à l'opérateur ;
  - au plus 3 lancements par conversation et par 24 h, à 10 min, 30 min puis 1 h après l'arrêt ; un quota est relancé à son échéance plus 1 min ;
  - aucune relance d'une interruption de plus de 6 h ;
  - une issue incertaine (délai de 20 min dépassé, tick interrompu) n'est jamais rejouée ;
  - aucun repli : sans clé enregistrée, sans CLI ou sans réglages, l'événement attend et son motif reste visible.
- **Interrupteurs** : le mode automatique global (`auto_enabled`) et `agy_resume_enabled` (vrai par défaut).
- **État** : `reprise agy-continuation-status` (événements, dernier résumé du tick). Journal de chaque relance : `state/agy-continuations/<événement>.log` (0600).
- **Palier gratuit** : 20 requêtes par jour et par modèle. Un tour agentique peut en consommer plusieurs, d'où la limite de 3 relances par jour.
