# Premier déploiement de Reprise et des harness

Procédure ordonnée pour un Mac neuf (#322). Elle décrit l'ordre et les gestes opérateur, puis renvoie aux documents de référence sans les recopier. Les commandes et chemins ont été vérifiés dans le code à la base `dev` a4e3fe9. Les mentions « non vérifié en réel » signalent qu'aucune exécution réelle n'a eu lieu.

**Principe.** Reprise prépare des plans et observe. Il ne crée jamais de compte et ne lance ni connexion ni jeton à la place de l'opérateur, et il ne démarre aucun harness tiers. Toute écriture suit le schéma `plan` → relecture → `apply` (plan JSON sur stdin) → `verify`. Chaque harness est facultatif : son absence désactive seulement sa route.

## 0. Point d'état, à relancer après chaque étape

```sh
reprise setup check          # texte lisible
reprise setup check --json   # {status, state, items:[{id, role, state, reason, next_action}], summary}
```

- **Lecture seule.** Aucun harness n'est lancé (ni `claude auth status`, ni `claude mcp get`, ni `codex app-server`). Il n'y a aucune inférence et aucune écriture, aucune base SQLite n'est ouverte, et les jetons comme les identifiants sont testés en présence seulement. Seule interaction : `connect()` puis `close()` sur les sockets codexd et Quick Apply, car un fichier de socket orphelin ne prouve pas un service actif.
- **États.** `ok` = prêt (la preuve réelle reste distincte), `todo` = geste opérateur indiqué dans `next_action`, `blocked` = contrôle refusé ou version non admise, `absent` = harness non installé (ce n'est pas une erreur).
- **Rôles.** `route` = Reprise → harness (destination de `reprise_delegate`) ; `client` = harness → Reprise (pont MCP `reprise-harness`) ; `base` = état Reprise.
- **Option.** `--state DOSSIER` lit un état non standard. Depuis un clone, l'emplacement par défaut est `reprise/state` (`app_paths.state_location`). Pour lire l'installation réelle : `--state "$HOME/Library/Application Support/Reprise/state"`.
- **Code.** [`reprise/setup_check.py`](../../reprise/setup_check.py). Il agrège `dsh_expert.preflight`, `autoclaw_expert.preflight`, `chatgpt_desktop_pipe.inspect`, `apple_expert.configured`, `engines.executable`/`socket_path` et les manifestes gérés, sans dupliquer leur logique.

Dans un bundle, `reprise` désigne `/Applications/Reprise.app/Contents/Resources/runtime/bin/python3 -E -s -B /Applications/Reprise.app/Contents/Resources/helpers/reprise`. Depuis un clone, c'est `python3 reprise/reprise`.

## 1. Socle Reprise

1. **Prérequis.** Suivre [PREREQUISITES](PREREQUISITES.md) : macOS 26+, arm64, SDK 26+, Python ≥ 3.11 pour le build, archive CPython épinglée.
2. **Build et installation.** Construire avec `python3 reprise/release_build.py build --runtime-archive …` ([BUILD-AND-CI](BUILD-AND-CI.md), [RUNTIME-PACKAGING](RUNTIME-PACKAGING.md)). Pour une première installation, poser le bundle seul avec `managed_update.py plan --bundle …` sans `--components` ([MANAGED-UPDATE](MANAGED-UPDATE.md)) : les composants `harness`, `claude` et `codex` exigent des intégrations déjà gérées.
3. **État.** Au premier lancement, l'écran de préparation de l'app (`state-status`/`state-plan`/`state-apply`) crée ou importe l'état. En CLI : `reprise state-init --target "$HOME/Library/Application Support/Reprise/state"` ou `state-import --source … --target … --source-stopped` ([INSTALLATION-CONTRACT](../contracts/INSTALLATION-CONTRACT.md)). **Cette étape vient en premier** : `harness-integration-plan` et `ironclaw-configure` refusent un état non préparé.
4. **Vérification.** `setup check` → `reprise-state ok`.

## 2. Clients (harness → Reprise)

**Ordre.** Le plan du client DSH fige les routes du pont à partir de ce qui existe à ce moment-là : `--dsh-program` et `--autoclaw-program` si les apps sont présentes, `--desktop-socket` si le fichier socket Quick Apply existe, les options Claude passées. D'où cette séquence :

1. Installer les apps retenues (DeepSeek Harness, Claude, Codex/ChatGPT, AutoClaw2, Meta AI).
2. Faire `claude auth login` puis `reprise quick-apply-daemon-start`.
3. Faire **un seul** plan/apply du client DSH, avec les options Claude (§3).
4. Faire les gestes qui ne demandent pas de replanifier : profil `reprise-dsh` et `llm-pi-ai`, `login zai`, jeton worker en TTY, Meta AI.
5. Recharger le client DSH.

On ne replanifie que si `setup check` le demande : app installée après le plan, ou manifeste antérieur à #320/#321.

| Client | Prérequis | Automatique (Reprise) | Geste opérateur | Vérification | Piège connu |
| --- | --- | --- | --- | --- | --- |
| **DSH** (profil client, en général `desktop`) — [HARNESS-INTEGRATION](../integrations/harness/HARNESS-INTEGRATION.md) | DeepSeek Harness installé, profil ouvert une fois (`cordis.patch.yml` présent) | Release immuable `integration-releases/<id>`, bloc géré, consignes, sauvegarde, journal | `reprise harness-integration-plan --home ~/.dsh --profile desktop --project <workspace> --action install > plan.json`, relire, puis `reprise harness-integration-apply < plan.json`. Recharger ensuite le client DSH | `reprise harness-integration-verify --home ~/.dsh --profile desktop` (sonde `initialize`/`tools/list` du pont, pas du client) | Aucun profil n'est créé par Reprise. `reprise-dsh` est refusé (cycle). Une opération partielle (`blocked`) doit être reprise avant toute autre (`harness-integration-inspect`). `harness-integration-release-diagnose` en cas de release refusée |
| **Claude Code** (CLI) — [CLAUDE-INTEGRATION §#295](../integrations/claude/CLAUDE-INTEGRATION.md) | `claude` dans le PATH ou `~/.local/bin/claude` | Écrit uniquement par `claude mcp add-json reprise-harness … -s local`, manifeste `App Support/Reprise/claude-code-integration` | `reprise claude-code-integration-plan --workspace <workspace> > plan.json` puis `… -apply < plan.json` (`--adopt-existing` seulement pour une entrée non gérée, avec consentement) | `reprise claude-code-integration-verify --workspace <workspace>` | **Jamais** d'écriture directe de `~/.claude.json` : uniquement `claude mcp`. Le scope local dépend du cwd |
| **Claude Desktop** (connecteur MCP, retour `get_task`/`submit_result`) — [CLAUDE-CONNECTOR](../integrations/claude/CLAUDE-CONNECTOR.md) | `/Applications/Claude.app` | Entrée `reprise-harness`, sauvegarde privée, manifeste `App Support/Reprise/claude-integration` | Onglet Intégrations, ou `reprise claude-integration-plan --project <workspace> --action install [--replace-probe] > plan.json` puis `… -apply < plan.json`. Recharger Claude soi-même | `reprise claude-integration-verify` | Reprise ne redémarre pas Claude : le chargement effectif est une preuve distincte |
| **Codex** (CLI/Desktop) — [INSTALLATION-CONTRACT](../contracts/INSTALLATION-CONTRACT.md) | Exécutable `codex` | Entrées de `~/.codex/config.toml` écrites par l'API native de Codex (le plan lance `codex` pour lire la config), manifeste `codex-integration/managed.json` | `reprise codex-integration-plan --entry reprise-harness [--gh-access read] > plan.json` puis `… -apply < plan.json` | `reprise codex-integration-inspect` ; `codex-integration-verify < plan.json` | Une entrée non gérée n'est remplacée qu'avec `--adopt-existing` |

`--gh-access read|write` (DSH, Claude, Codex) ajoute le pont `reprise-gh` ; `write` émet un jeton d'acteur à l'apply ([PREREQUISITES](PREREQUISITES.md), jetons d'acteur).

## 3. Routes (Reprise → harness)

| Route | Prérequis | Automatique | Geste opérateur | Vérification | Piège connu |
| --- | --- | --- | --- | --- | --- |
| **codex** (`codexd`) — [DELEGATION-CHANNELS](../contracts/DELEGATION-CHANNELS.md), [DSH-REPRISE-CODEX-ROUTE](../integrations/harness/DSH-REPRISE-CODEX-ROUTE.md) | Codex CLI ou app ChatGPT/Codex connectée | Le pont s'attache au socket `~/.codex/app-server-control/app-server-control.sock` via `codex app-server proxy` | Ouvrir l'app Codex/ChatGPT : `codexd` est **externe**, jamais démarré ni redémarré par Reprise | `reprise server-check` (handshake, aucun tour) ; `reprise_backends` | Un socket présent mais refusé = arrêté |
| **claude-desktop** (Quick Apply aller, MCP retour) — [CLAUDE-CONNECTOR](../integrations/claude/CLAUDE-CONNECTOR.md), [QUICK-ENTRY-CONTRACT](../contracts/QUICK-ENTRY-CONTRACT.md) | Claude.app ; client Claude Desktop installé (§2) | `--desktop-socket` passé au pont si le socket existe au moment du plan DSH | `reprise quick-apply-daemon-start` (démarre sans Claude Desktop) | `reprise quick-apply-daemon-status` ; `setup check` (connect) | Le plan DSH ne déclare `--desktop-socket` que si le socket existe : démarrer `claude-desktopd` **avant** le plan du client DSH, sinon replanifier. Seul `submit_result` vaut retour : Quick Apply ne relit pas la réponse |
| **claude-code** (expertise) — [CLAUDE-INTEGRATION](../integrations/claude/CLAUDE-INTEGRATION.md) | CLI `claude`, connexion native par abonnement, usage payant désactivé dans Claude | Rien sans consentement | `claude auth login` (sans `--console`), puis passer `--claude-program <chemin absolu> --claude-included-quota-confirmed` au plan du client DSH | `reprise_backends` → `claude-code configured: true` ; `claude auth status` (opérateur) | La confirmation de quota est déclarative : Reprise ne lit pas le réglage d'usage payant |
| **claude-code-worker** (implementation, #315) | Route `claude-code` ; outil Apple `container` pour les tests ciblés (sinon `tests: not_run`) | Le plan ajoute `--claude-worker-token-file <App Support>/Reprise/gh-tokens/claude-code-worker.token` | Ajouter `--claude-code-workspace-write` au plan du client DSH, puis **dans un terminal TTY** : `reprise gh actors issue --actor claude-code-worker --harness claude-code-worker --out "<App Support>/Reprise/gh-tokens/claude-code-worker.token"`. Recharger le client DSH | `setup check` → jeton présent ; `reprise_backends` → `writes: true` | Hors TTY : `operator_requires_tty`. Sans jeton, le mode implementation est refusé. Exigence Touch ID (#317) : **non vérifiée**, aucun code correspondant à a4e3fe9 |
| **chatgpt** (holder CDP) — [CODEX-INTEGRATION §#156](../integrations/codex/CODEX-INTEGRATION.md), [APP-CLONES](APP-CLONES.md) | ChatGPT.app connecté (clone ReChatGPT préféré) | Holder démarré à la demande par le dispatch ; état `chatgpt-state` passé par le plan | Relance manuelle uniquement : `reprise chatgpt-holder-start` depuis la release installée | `reprise_backends` (`transport_verified: false` tant qu'aucun dispatch n'a eu lieu) | Jamais `serve` depuis `source/` (#305) ; borne d'insertion non mesurée (#308) |
| **metaai** (metaaid, pont fichiers, consignes v2, #318) — [METAI-INTEGRATION](../integrations/metaai/METAI-INTEGRATION.md), [METAI-QUICKINVOKE](../integrations/metaai/METAI-QUICKINVOKE.md) | `/Applications/Meta AI.app`, identité **Apple Development**, `clang`/`codesign`/`rsync`/`install_name_tool`/`security` | Paquet de revue `inbox/<id>/` et consignes v2 écrits par le dispatch | Depuis le clone : `reprise metaai-integration-plan > plan.json && reprise metaai-integration-apply < plan.json` (copie ReMetaAI), puis `python3 reprise/metaai-install.py` et `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/app.reprise.metaaid.plist`. Partager `bridge_root` au connecteur fichiers de Meta AI, puis recharger le client (le pont lit `connections/metaai.json` à son démarrage) | `reprise metaai-integration-verify < plan.json` ; `setup check` | Redéploiement après chaque mise à jour de Meta AI ; le plist pointe le clone (`metaai-install.py` n'est pas embarqué) |
| **dsh** (#320) — [DELEGATION-CHANNELS](../contracts/DELEGATION-CHANNELS.md) | DeepSeek Harness installé ; clés dans le magasin DSH | Overlay de route généré dans l'état Reprise ; `--dsh-program` ajouté au pont par le plan DSH si `dsh` existe | (1) Créer le profil, **seulement s'il est absent** : `'/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh' --profile reprise-dsh --from-default-profile headless --help`. (2) Copier l'entrée `llm-pi-ai` (voir ci-dessous). (3) Replanifier le client DSH seulement si `setup check` l'indique (DSH installé après le plan) | `setup check` → `dsh ok` ; `reprise_backends` → `dsh configured: true` | **Non vérifié en réel.** `--from-default-profile` remplace un profil existant. `desktop` et les profils livrés sont refusés |
| **autoclaw** (#321) — [DELEGATION-CHANNELS](../contracts/DELEGATION-CHANNELS.md) | `/Applications/AutoClaw2.app` en version **épinglée** (app 2.5.3, zcode 0.17.1 par sha256) | `--autoclaw-program` ajouté par le plan DSH si node et zcode sont présents | Connexion unique, lancée par l'opérateur : `mkdir -p -m 700 ~/.reprise/autoclaw-zcode && cd ~/.reprise/autoclaw-zcode && env HOME=… ZCODE_DATA_BASE_DIR=… ZCODE_STORAGE_DIR=…/.zcode <node> <zcode.cjs> login zai` (commande exacte affichée par `setup check`). Replanifier le client DSH seulement si AutoClaw2 a été installé après le plan | `setup check` → `autoclaw ok` | **Non vérifié en réel.** Une autre version donne `blocked`. Un `.env` ou une config `zcode.json` sur le chemin du projet est refusé |
| **ironclaw** (facultatif, distant payant) — [IRONCLAW-SSH](../integrations/ironclaw/IRONCLAW-SSH.md), [KEYCHAIN-AND-SSH](../integrations/ironclaw/KEYCHAIN-AND-SSH.md) | Conteneur distant, clé SSH dédiée 0600, `known_hosts` strict | Rien | `reprise ironclaw-configure` (état préparé requis) | `reprise ironclaw-probe` | Route explicite seulement, jamais automatique |
| **foundation-models** (Apple, si applicable) — [APPLE-INTELLIGENCE-INTEGRATION](../integrations/apple/APPLE-INTELLIGENCE-INTEGRATION.md) | macOS 27+ (`/usr/bin/fm`), Apple Intelligence activé | Aucune configuration | — | `fm available --model system` | La présence de la CLI ne garantit pas la génération |

### Entrée `llm-pi-ai` du profil `reprise-dsh`

Un profil créé depuis le modèle `headless` ne connaît que `deepseek-official`. Pour les routes `morph/*` ou `asi-cloud/*`, copier dans `~/.dsh/profiles/reprise-dsh/cordis.patch.yml` l'entrée de premier niveau `- id: llm-pi-ai` du profil `desktop`, de cette ligne jusqu'au `- id:` suivant en colonne 0. Elle ne contient que `baseURL` et des **noms** de variables (`apiKeyEnv`). Avant de coller, vérifier qu'elle ne contient ni `apiKey` en clair ni en-tête d'autorisation.

Ne jamais copier le bloc `# BEGIN REPRISE MANAGED INTEGRATION` : il créerait un cycle DSH → Reprise → DSH. Ne jamais toucher non plus `~/.dsh/cordis.patch.yml`, qui s'applique à tous les profils.

## 4. Automatisation : ce qui est automatisé, et pourquoi le reste ne l'est pas

| Étape | Décision | Raison |
| --- | --- | --- |
| Diagnostic de premier déploiement | **Automatisé** : `reprise setup check` | Lecture seule, environ 400 lignes, agrège des contrôles existants et reste testé avec de faux harness. Maintenance faible : chaque contrôle reste dans son module |
| Profil `reprise-dsh` (création et copie de `llm-pi-ai`) | **Non automatisé** | (1) La création passe par `dsh … --from-default-profile headless` : il faudrait lancer le harness, qui écrit `~/.dsh` et **remplace** un profil existant. L'arbitrage #320 consigne que Reprise n'écrit pas dans `~/.dsh` pour la route. (2) Copier `llm-pi-ai` « sans clé » exige une liste blanche de champs qui suit le schéma pi-ai (`apiKey`, `headers` statiques…) et le YAML DSH, qui évalue les tags `!!js`. Ce coût de maintenance revient à chaque version de DSH, pour un geste unique par Mac. `setup check` vérifie le résultat (bundle headless, présence de `llm-pi-ai`) |
| Plans clients (DSH, Claude, Codex) | Déjà automatisés (`plan`/`apply`/`verify`) | Le plan relu reste un consentement explicite ; les options omises conservent les choix enregistrés |
| Connexions, jetons, consentements de facturation | **Opérateur uniquement** | Connexion native (`claude auth login`, `zcode login zai`), jeton worker en TTY, confirmation de quota : aucun secret ne transite par Reprise |
| Redéploiement Meta AI | Plan/apply existant | Signature Apple Development et outils locaux requis ; à refaire après chaque mise à jour |

## 5. Fin du premier déploiement

`setup check` ne montre plus de `todo` sur les harness retenus, et chaque client a passé son `verify`. Reste à faire, hors de ce runbook : un échange supervisé par route (délégation, puis récupération du résultat sans double exécution), conformément aux niveaux de preuve de l'[INSTALLATION-CONTRACT](../contracts/INSTALLATION-CONTRACT.md#niveaux-de-vérification).
