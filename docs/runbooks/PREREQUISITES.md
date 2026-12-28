# Prérequis de Reprise

Ce qu'il faut sur le Mac pour construire, lancer et brancher Reprise, classé par nécessité. Chaque ligne cite la fonction qui en dépend et le comportement en cas d'absence. Recensement du 29/11/2026, revu le 25/12/2026 d'après le code et la doc du dépôt ; « prévu » = non livré, « à confirmer » = non prouvé par le code.

Ordre d'installation et gestes opérateur par harness : [FIRST-DEPLOYMENT](FIRST-DEPLOYMENT.md) ; état courant : `reprise setup check`.

Principe : seul le socle **Système + build** est obligatoire. Apple Intelligence, isolation, GitHub et chaque harness sont indépendants ; leur absence désactive la fonction concernée, pas la supervision.

## Dans quel ordre installer

| Moment | Quoi | Détail |
| --- | --- | --- |
| **Avant Reprise**, à la main | macOS 26+ sur Apple silicon ; **Xcode complet** avec SDK macOS 27 ; Python ≥ 3.11 ; Ansible | [Obligatoire](#obligatoire) |
| **Avec Reprise**, rien à faire | Python embarqué (`deploy/installer` télécharge et vérifie l'archive) ; programmes natifs ; clé de chiffrement du Trousseau | [Obligatoire](#obligatoire) |
| **Après Reprise**, selon l'usage | Les harness voulus, puis leur intégration depuis Reprise ; l'outil `container` et ses images ; `gh` ; Apple Intelligence | [Recommandé](#recommandé), [Facultatif](#facultatif--apple-isolation-github), [Harness](#facultatif--harness-chacun-indépendant) |

Un harness ou `container` déjà présent avant Reprise convient aussi : l'ordre ne compte que pour les intégrations, qui se posent une fois Reprise installée. Avec `container` et Claude Desktop déjà en place, `deploy/installer` ajoute aussi le connecteur Desktop Commander.

Préparer un Mac neuf, une fois Xcode installé depuis l'App Store et [Homebrew](https://brew.sh) en place :

```sh
sudo xcode-select -s /Applications/Xcode.app
sudo xcodebuild -license accept
brew install python ansible
```

**Première installation** : lancer `deploy/installer` depuis la copie du dépôt. Il pose l'app, laisse de côté ce qui n'est pas encore en place (planificateur, DSH, Claude, Claude Code, Codex, Antigravity) et affiche la suite : [FIRST-DEPLOYMENT §1](FIRST-DEPLOYMENT.md#1-socle-reprise) (décision opérateur 25/12, #679).

## Obligatoire

| Prérequis | Pourquoi | Activer / installer | Vérification | Si absent |
| --- | --- | --- | --- | --- |
| macOS **26.0+** | Plancher fixé dans les six binaires Swift (`-apple-macosx26.0`, `LSMinimumSystemVersion`) par [`native-install`](../../reprise/native-install) et vérifié par [`native_contract.py`](../../reprise/native_contract.py) | Mise à jour macOS | `sw_vers -productVersion` | Le bundle ne se lance pas. Minimum déclaré, **non validé sur une machine macOS 26** ([INSTALLATION-CONTRACT](../contracts/INSTALLATION-CONTRACT.md)) |
| Apple silicon (arm64) | Runtime CPython épinglé `aarch64-apple-darwin` seulement ([RUNTIME-PACKAGING](RUNTIME-PACKAGING.md)) | — | `uname -m` → `arm64` | Intel et universal non validés |
| **Xcode complet** avec **SDK macOS 27** | Compile les six binaires Swift (`Reprise`, `Embedding`, `FoundationExplain`, `Vault`, `Presence`, `RelayKey`) et les actions Siri/Raccourcis : [`app_intents_build.py`](../../reprise/app_intents_build.py) appelle `xcodebuild`, `appintentsmetadataprocessor` et `appintentsnltrainingprocessor`. Le code utilise des API FoundationModels du SDK 27 (#509) ; la CI compile avec Xcode 27.2 | App Store, puis `sudo xcode-select -s /Applications/Xcode.app` | `xcodebuild -version` ; `xcrun --show-sdk-version` ; `xcrun --find appintentsmetadataprocessor` | Build impossible. Les seuls « Command Line Tools » ne suffisent pas. Avec un SDK 26, le contrôle de version passe mais la compilation échoue |
| Python **≥ 3.11** sur le poste de build | Exécute `release_build.py` / `native-install` (le bundle utilise ensuite son propre Python) | `brew install python` ; celui fourni par Apple peut être trop ancien | `python3 --version` | Build impossible. Pour une mise à jour, `deploy/installer` prend d'abord le Python de l'app déjà installée |
| Ansible | `deploy/installer`, `deploy/verifier` et le [playbook de secours](../../deploy/ansible/README.md) (#679) | `brew install ansible` | `ansible-playbook --version` | Ces commandes s'arrêtent en indiquant quoi installer. Reste le parcours manuel de [MANAGED-UPDATE](MANAGED-UPDATE.md) |
| Archive CPython **3.13.16** `install_only` (python-build-standalone 20261020), SHA256 de [`python-runtime.lock.json`](../../reprise/python-runtime.lock.json) | Runtime embarqué des helpers | Automatique avec `deploy/installer` (gardée dans `~/Library/Caches/Reprise`). À la main pour un build direct : commande ci-dessous | SHA256 vérifié par le build avant extraction | Build de développement `external-python-required` ; le lancement embarqué refuse l'absence de runtime |
| Trousseau macOS déverrouillé | Clé `local.reprise.vault.v1` de l'index et du cache chiffrés | — (créée par `Vault`) | Autorisation demandée par macOS après recompilation | Recherche et cache d'analyse indisponibles ; ne jamais réinitialiser la clé |

RAM : aucun minimum exprimé dans le code (**à confirmer**).

Build direct, sans Ansible ([BUILD-AND-CI](BUILD-AND-CI.md)) :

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
| Micro, reconnaissance vocale et modèle de dictée français | Dictée d'une demande (`Composer/DictationEngine.swift`), transcrite sur l'appareil | Autorisations demandées par macOS au premier usage ; Reprise propose de télécharger la dictée si elle manque | Réglages → Confidentialité et sécurité ; état affiché dans le panneau de demande | La demande se saisit au clavier |
| Outil Apple `container` 1.7.1 | Isolation d'exécution (#313) | Paquet signé et notarié de [github.com/apple/container](https://github.com/apple/container) (installeur graphique, mot de passe administrateur), puis `container system start --enable-kernel-install`. Image des tests, depuis la racine du dépôt : `container build -t reprise-worker-tests:97a30f18a56e -f deploy/worker-tests/Containerfile deploy/worker-tests` | `container system status` ; `container image inspect reprise-worker-tests:97a30f18a56e` | À son ouverture, puis avant un test isolé ou une mission `dsh-vm`, Reprise démarre le service s'il est arrêté, noyau par défaut compris (décision opérateur 25/12, #313) ; un échec est signalé dans la page Services, sans rien bloquer. Service arrêté : tests du worker Claude Code `not_run`. Image absente : repli sur Python sans `git`, signalé dans le reçu |
| Image des missions DSH en micro-VM | `reprise dsh-vm run` (#313, désactivé par défaut) | Depuis la racine du dépôt : `container build -t reprise-dsh-vm:2bfc1a3975bf -f deploy/dsh-vm/Containerfile deploy/dsh-vm` | `reprise dsh-vm status` | La commande dit ce qui manque et ne lance rien ; aucune construction implicite |
| Clé du modèle pour ces missions | Relais de `reprise dsh-vm` ([DSH-MICRO-VM](../contracts/DSH-MICRO-VM.md)) | Magasin de DSH par défaut, ou Trousseau : `reprise dsh-vm key-store NOM`, au Terminal | `reprise dsh-vm status` | Mission non lancée ; `status` dit ce qui manque. Configuration par route : `~/Library/Application Support/Reprise/dsh-vm/<route>.json` ; missions : `workspaces/dsh-vm/<route>/state/` (choix opérateur 26/12, #313) |
| Connecteur Desktop Commander en micro-VM | Terminal et fichiers pour Claude Desktop, limités à un dossier et sans réseau ([CLAUDE-CONNECTOR](../integrations/claude/CLAUDE-CONNECTOR.md#desktop-commander-en-micro-vm)) | `deploy/installer` l'ajoute en dernière étape si `container`, Claude Desktop et un dossier (`--gh-workspace`) sont là ; l'image est téléchargée au besoin (environ 500 Mo). Étape seule, depuis `deploy/ansible` : `ansible-playbook deploy.yml --tags desktop_commander`. Redémarrer ensuite Claude Desktop | Connecteur `reprise-desktop-commander-container` présent dans Claude Desktop | Étape ignorée, avec sa raison ; le reste de Reprise n'est pas touché |
| Jetons d'acteur Reprise | Attribution, révocation et politique par harness du courtier `reprise_gh` | `reprise gh actors issue` ; jeton remis au pont par `--token-file` (jamais affiché ni commité) | Refus explicite « Jeton d'acteur refusé » | Accès GitHub du harness à `off`. Source du jeton opérateur : **à confirmer** |

## Facultatif — harness (chacun indépendant)

| Harness | Apporte | Installer | Vérification | Si absent |
| --- | --- | --- | --- | --- |
| Claude Code (`claude`) | Backend `claude-code`, intégration gérée | Installeur Anthropic | `command -v claude` ou `~/.local/bin/claude` | Backend non configuré |
| Claude Desktop | Dispatch Quick Apply / QTi (`claude-desktopd`, socket `~/.reprise/run/quick-entry.sock`), retour MCP `get_task`/`submit_result` ([CLAUDE-CONNECTOR](../integrations/claude/CLAUDE-CONNECTOR.md)) | `/Applications/Claude.app` | Contrôle de présence de `reprise_health` (`app.asar`, additifs natifs) | Canal Claude Desktop indisponible |
| Codex (CLI, `codexd`, app) | Seul canal aller-retour vérifiable ; reprise automatique après quota | `codex` dans le PATH, ou CLI embarquée dans `/Applications/ChatGPT.app` (#547) | `command -v codex` ; `reprise_backends` | Délégation et reprise Codex indisponibles |
| ChatGPT Desktop (holder) | Backend `chatgpt` : holder sur `--remote-debugging-pipe`, profil dédié `~/Library/Application Support/Reprise/chatgpt-cdp-profiles`, socket du holder `~/.reprise/run/chatgpt-cdp.sock` (#323) | `/Applications/ChatGPT.app` | `reprise_backends` | Backend non configuré |
| Meta AI | Backend `metaai` via copie patchée `~/Applications/ReMetaAI.app` (socket `~/.reprise/run/metaai-reprise-trigger.sock`) et LaunchAgent `metaaid` ([METAI-QUICKINVOKE](../integrations/metaai/METAI-QUICKINVOKE.md)) | `/Applications/Meta AI.app` ; build exige `clang`, `codesign`, `rsync`, `install_name_tool`, `security` et une identité **Apple Development** | `security find-identity -p codesigning -v` | Backend non configuré ; re-déploiement après chaque mise à jour de Meta AI |
| DeepSeek Harness (`dsh`) | Profils `~/.dsh/profiles`, onglet Intégrations, route DSH → Reprise → Codex ([HARNESS-INTEGRATION](../integrations/harness/HARNESS-INTEGRATION.md)) | `/Applications/DeepSeek Harness.app` (CLI et Node embarqués) | `command -v dsh` ; `ls ~/.dsh/profiles` | Intégration Harness et routeur embeddings indisponibles |
| Antigravity (app) | Route `antigravity-app` et plugin Reprise ([ANTIGRAVITY-INTEGRATION](../integrations/antigravity/ANTIGRAVITY-INTEGRATION.md)) | `/Applications/Antigravity.app`, connectée à un compte Google | `reprise setup check` | Route absente |
| Antigravity CLI (`agy`) | Route `antigravity-cli`, gratuite et non privée | `~/.local/bin/agy` ou `agy` dans le PATH, puis une clé Google AI Studio : carte Antigravity ou `reprise agy-key-save` | `reprise setup check` | Route absente ; sans clé, route à configurer |
| AutoClaw 2 | Backend `autoclaw` (Node et `zcode` embarqués) | `/Applications/AutoClaw2.app` en version **2.7.1**, épinglée par [`autoclaw_expert.py`](../../reprise/autoclaw_expert.py), puis la connexion affichée par `setup check` | `reprise setup check` | Route absente ; toute autre version est refusée |
| IronClaw | Tâches distantes par SSH (`/usr/bin/ssh`, clé dédiée 0600, `known_hosts` strict) ([IRONCLAW-SSH](../integrations/ironclaw/IRONCLAW-SSH.md)) | Conteneur distant + `state/ironclaw-endpoint.json` | Inspection locale sans réseau | Aucun appel ; route uniquement explicite, coût fournisseur possible |
| Google Chrome (CDP) | Transport historique `claude_desktop_apply` vers claude.ai (port `CLAUDE_CDP_PORT`, défaut 9333) | `/Applications/Google Chrome.app` (`CHROME_BIN`) | `test -x "$CHROME_BIN"` | Transport CDP Chrome indisponible |

Node (avec `zlib.zstdDecompressSync`) sert aussi à lire les sessions DSH et les journaux Codex compressés. Reprise prend celui de DeepSeek Harness, sinon `node` du PATH : ne l'installer que si DSH est absent et que ces journaux sont utiles. pnpm ne sert qu'au routeur archivé [`archive/routing-plugins/embeddings`](../../archive/routing-plugins/embeddings/README.md).

## Tout vérifier

Lecture seule, aucune inférence. Une ligne « absent » n'est un problème que pour une fonction voulue.

```sh
sw_vers -productVersion; uname -m; xcodebuild -version; xcrun --show-sdk-version
python3 --version; ansible-playbook --version | head -1
for c in container gh claude codex dsh agy fm; do command -v "$c" || echo "absent du PATH : $c"; done
container system status
python3 reprise/reprise setup check
```

`setup check` contrôle aussi les apps hors du PATH et l'état des intégrations.
