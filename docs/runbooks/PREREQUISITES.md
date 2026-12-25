# Prérequis de Reprise

Ce qu'il faut sur le Mac pour construire, lancer et brancher Reprise, classé par nécessité. Chaque ligne cite la fonction qui en dépend et le comportement en cas d'absence. Recensement du 29/11/2026 d'après le code et la doc du dépôt ; « prévu » = non livré, « à confirmer » = non prouvé par le code.

Ordre d'installation et gestes opérateur par harness : [FIRST-DEPLOYMENT](FIRST-DEPLOYMENT.md) ; état courant : `reprise setup check`.

Principe : seul le socle **Système + build** est obligatoire. Apple Intelligence, isolation, GitHub et chaque harness sont indépendants ; leur absence désactive la fonction concernée, pas la supervision.

## Obligatoire

| Prérequis | Pourquoi | Activer / installer | Vérification | Si absent |
| --- | --- | --- | --- | --- |
| macOS **26.0+** | Plancher fixé dans les quatre binaires Swift (`-apple-macosx26.0`, `LSMinimumSystemVersion`) par [`native-install`](../../reprise/native-install) et vérifié par [`native_contract.py`](../../reprise/native_contract.py) | Mise à jour macOS | `sw_vers -productVersion` | Le bundle ne se lance pas. Minimum déclaré, **non validé sur une machine macOS 26** ([INSTALLATION-CONTRACT](../contracts/INSTALLATION-CONTRACT.md)) |
| Apple silicon (arm64) | Runtime CPython épinglé `aarch64-apple-darwin` seulement ([RUNTIME-PACKAGING](RUNTIME-PACKAGING.md)) | — | `uname -m` → `arm64` | Intel et universal non validés |
| Xcode ou outils développeur avec **SDK macOS 26+** (`swiftc`, framework `FoundationModels`) | Compilation de `Reprise`, `Embedding`, `FoundationExplain`, `Vault` | App Store (Xcode) puis `xcode-select -s` | `xcrun --show-sdk-version` ; `swiftc --version` | Build impossible ; une incohérence de SDK/minimum bloque la construction |
| Python **≥ 3.11** sur le poste de build | Exécute `release_build.py` / `native-install` (le bundle utilise ensuite son propre Python) | Python système ou installé | `python3 --version` | Build impossible |
| Archive CPython **3.13.16** `install_only` (python-build-standalone 20261020), SHA256 de [`python-runtime.lock.json`](../../reprise/python-runtime.lock.json) | Runtime embarqué des helpers ; aucun téléchargement implicite | Voir la commande ci-dessous | SHA256 vérifié par le build avant extraction | Build de développement `external-python-required` ; le lancement embarqué refuse l'absence de runtime |
| Trousseau macOS déverrouillé | Clé `local.reprise.vault.v1` de l'index et du cache chiffrés | — (créée par `Vault`) | Autorisation demandée par macOS après recompilation | Recherche et cache d'analyse indisponibles ; ne jamais réinitialiser la clé |

RAM : aucun minimum exprimé dans le code (**à confirmer**).

Build autonome ([BUILD-AND-CI](BUILD-AND-CI.md)) :

```sh
curl -fL 'https://github.com/astral-sh/python-build-standalone/releases/download/20261020/cpython-3.13.16%2B20261020-aarch64-apple-darwin-install_only.tar.gz' -o /private/tmp/reprise-python.tar.gz
python3 reprise/release_build.py build --runtime-archive /private/tmp/reprise-python.tar.gz
sh reprise/relaunch
```

## Recommandé

| Prérequis | Pourquoi | Activer / installer | Vérification | Si absent |
| --- | --- | --- | --- | --- |
| Apple Intelligence activé (appareil éligible, langue et région prises en charge) | Synthèse locale `FoundationExplain` (framework Swift `FoundationModels`, pas `apple_fm_sdk`) | Réglages Système → Apple Intelligence et Siri ; modèle téléchargé | `Reprise.app/Contents/MacOS/FoundationExplain --status` (sans génération) : `device_not_eligible`, `apple_intelligence_not_enabled`, `model_not_ready` | Diagnostics déterministes conservés ; aucune activation ni repli cloud automatique |
| CLI `/usr/bin/fm` (macOS 27+) | Route `reprise_delegate` `backend: foundation-models`, `model: system` ([APPLE-INTELLIGENCE-INTEGRATION](../integrations/apple/APPLE-INTELLIGENCE-INTEGRATION.md)) ; pilote Apple (`fm serve`) | Livrée avec macOS 27 | `fm models` ; `fm available --model system` | Route indisponible. Présence de la CLI ≠ génération garantie ; échec = reçu `apple_process_failed` |
| `gh` authentifié | Workflow des agents (issues, branches liées, PR) — [AGENT-WORKFLOW](AGENT-WORKFLOW.md) | `brew install gh` puis `gh auth login` | `gh auth status` | Coordination GitHub manuelle. Le courtier `reprise_gh` parle directement à `api.github.com`, sans la CLI |

## Facultatif — Apple, isolation, GitHub

| Prérequis | Pourquoi | Activer / installer | Vérification | Si absent |
| --- | --- | --- | --- | --- |
| PCC (`fm --model pcc`) | Modèle distant Apple | Terminal uniquement | `fm available --model pcc` | Disponible via `fm serve` tenu par Terminal.app (`docs/runbooks/FM-SERVE.md`, #600/#602). Sûr (décision du 01/12) ; `system` reste le défaut par préférence d'autonomie, `pcc` est admis quand la tâche le justifie ([PROVIDERS](../../tools/eval/local-routing-eval/PROVIDERS.md)) |
| Raccourcis (`shortcuts`, action « Use Model ») | Piste d'appel du modèle via Raccourcis | — | `shortcuts list` | **Prévu**, aucun code |
| `appintentsmetadataprocessor` (Xcode) | Sonde App Intents/Siri ([APPLE-SIRI-PROBE](../integrations/apple/APPLE-SIRI-PROBE.md)), futur #144/#314 | Inclus dans Xcode | `xcrun --find appintentsmetadataprocessor` | Sonde impossible ; Reprise inchangé |
| Permissions TCC micro et reconnaissance vocale | Entrée vocale | Demandées par macOS au premier usage | Réglages → Confidentialité | **Prévu**, non livré |
| Outil Apple `container` 1.7.1 | Isolation d'exécution (#313) | Paquet signé et notarié de [github.com/apple/container](https://github.com/apple/container) (installeur graphique, mot de passe administrateur), puis `container system start --enable-kernel-install`. Image des tests, depuis la racine du dépôt : `container build -t reprise-worker-tests:97a30f18a56e -f deploy/worker-tests/Containerfile deploy/worker-tests` | `container system status` ; `container image inspect reprise-worker-tests:97a30f18a56e` | À son ouverture, Reprise démarre le service s'il est arrêté, noyau par défaut compris (décision opérateur 25/12, #313) ; un échec est signalé dans la page Services, sans rien bloquer. Service arrêté : tests du worker Claude Code `not_run`. Image absente : repli sur Python sans `git`, signalé dans le reçu |
| Image des missions DSH en micro-VM | `reprise dsh-vm run` (#313, désactivé par défaut) | Depuis la racine du dépôt : `container build -t reprise-dsh-vm:2bfc1a3975bf -f deploy/dsh-vm/Containerfile deploy/dsh-vm` | `reprise dsh-vm status` | La commande dit ce qui manque et ne lance rien ; aucune construction implicite |
| Jetons d'acteur Reprise | Attribution, révocation et politique par harness du courtier `reprise_gh` | `reprise gh actors issue` ; jeton remis au pont par `--token-file` (jamais affiché ni commité) | Refus explicite « Jeton d'acteur refusé » | Accès GitHub du harness à `off`. Source du jeton opérateur : **à confirmer** |

## Facultatif — harness (chacun indépendant)

| Harness | Apporte | Installer | Vérification | Si absent |
| --- | --- | --- | --- | --- |
| Claude Code (`claude`) | Backend `claude-code`, intégration gérée | Installeur Anthropic | `command -v claude` ou `~/.local/bin/claude` | Backend non configuré |
| Claude Desktop | Dispatch Quick Apply / QTi (`claude-desktopd`, socket `~/.reprise/run/quick-entry.sock`), retour MCP `get_task`/`submit_result` ([CLAUDE-CONNECTOR](../integrations/claude/CLAUDE-CONNECTOR.md)) | `/Applications/Claude.app` | Contrôle de présence de `reprise_health` (`app.asar`, additifs natifs) | Canal Claude Desktop indisponible |
| Codex (CLI, `codexd`, app) | Seul canal aller-retour vérifiable ; reprise automatique après quota | `codex` dans le PATH, ou CLI embarquée dans `/Applications/ChatGPT.app` / `/Applications/Codex.app` | `command -v codex` ; `reprise_backends` | Délégation et reprise Codex indisponibles |
| ChatGPT Desktop (holder) | Backend `chatgpt` : holder sur `--remote-debugging-pipe`, profil dédié `~/Library/Application Support/Reprise/chatgpt-cdp-profiles`, socket du holder `~/.reprise/run/chatgpt-cdp.sock` (#323) | `/Applications/ChatGPT.app` | `reprise_backends` | Backend non configuré |
| Meta AI | Backend `metaai` via copie patchée `~/Applications/ReMetaAI.app` (socket `~/.reprise/run/metaai-reprise-trigger.sock`) et LaunchAgent `metaaid` ([METAI-QUICKINVOKE](../integrations/metaai/METAI-QUICKINVOKE.md)) | `/Applications/Meta AI.app` ; build exige `clang`, `codesign`, `rsync`, `install_name_tool`, `security` et une identité **Apple Development** | `security find-identity -p codesigning -v` | Backend non configuré ; re-déploiement après chaque mise à jour de Meta AI |
| DeepSeek Harness (`dsh`) | Profils `~/.dsh/profiles`, onglet Intégrations, route DSH → Reprise → Codex ([HARNESS-INTEGRATION](../integrations/harness/HARNESS-INTEGRATION.md)) | `/Applications/DeepSeek Harness.app` (CLI et Node embarqués) | `command -v dsh` ; `ls ~/.dsh/profiles` | Intégration Harness et routeur embeddings indisponibles |
| IronClaw | Tâches distantes par SSH (`/usr/bin/ssh`, clé dédiée 0600, `known_hosts` strict) ([IRONCLAW-SSH](../integrations/ironclaw/IRONCLAW-SSH.md)) | Conteneur distant + `state/ironclaw-endpoint.json` | Inspection locale sans réseau | Aucun appel ; route uniquement explicite, coût fournisseur possible |
| Google Chrome (CDP) | Transport historique `claude_desktop_apply` vers claude.ai (port `CLAUDE_CDP_PORT`, défaut 9333) | `/Applications/Google Chrome.app` (`CHROME_BIN`) | `test -x "$CHROME_BIN"` | Transport CDP Chrome indisponible |

Node et pnpm ne servent qu'au routeur expérimental [`archive/routing-plugins/embeddings`](../../archive/routing-plugins/embeddings/README.md) (archivé ; le Node de DSH convient).

## Exemple de vérification

Constat du 29/11/2026 sur le Mac de l'opérateur, pas une vérité générale : macOS 27.2.1, Apple M3 16 Go ; `fm` OK (AFM 3 Core Advanced, `pcc` indisponible hors Terminal) ; `container` 1.7.1 installé, démarré par `container system start --enable-kernel-install` (noyau par défaut installé, environ 1 min) ; `gh`, `claude`, Xcode présents ; `codex`, `dsh`, `node`, `pnpm` absents du PATH.

```sh
sw_vers -productVersion; uname -m; xcrun --show-sdk-version
fm models; container --version; container system status
gh auth status; for c in claude codex dsh node pnpm; do command -v "$c" || echo "absent: $c"; done
```
