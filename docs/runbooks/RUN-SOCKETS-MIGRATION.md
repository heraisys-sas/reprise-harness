# Migration des sockets vers `~/.reprise/run/` (#323)

Procédure ordonnée de l'opérateur pour passer à une release qui contient #323. Décision du 30/11/2026 : l'arrêt complet est accepté, donc la migration est **directe**. Il n'y a ni lien symbolique ni repli sur l'ancien chemin ; les anciens emplacements ne servent plus qu'à la détection (`reprise setup check`) et au nettoyage.

| Socket | Avant | Après |
| --- | --- | --- |
| Quick Apply (`claude-desktopd`) | `~/.claude-desktop/quick-entry.sock` (+ `.lock`) | `~/.reprise/run/quick-entry.sock` (+ `.lock`) |
| Meta AI (dylib ReMetaAI, client `metaaid`) | `~/.reprise/metaai-reprise-trigger.sock` | `~/.reprise/run/metaai-reprise-trigger.sock` |
| ChatGPT (holder CDP pipe) | `~/Library/Application Support/Reprise/chatgpt-cdp-profiles/dedicated.pipe.sock` | `~/.reprise/run/chatgpt-cdp.sock` |
| fm serve (#600, remplace le relais Terminal #334, archivé) | `~/.reprise/run/terminal-relay.sock` (+ `.lock`) | `~/.reprise/run/fm.sock` |
| Journal du relais ReClaude | `~/.claude-desktop/relay-diag.log` | `~/Library/Logs/reprise/claude-relay-diag.log` |

Reste en place : le socket de `fm`. Celui de `codexd` est passé de `~/.codex/app-server-control/app-server-control.sock` (démon officiel) à `~/.reprise/run/codex-app-server.sock` quand Reprise est devenue son père (décision opérateur 15/12, #545) : réappliquer les intégrations Claude Desktop, Claude Code et DSH pour que leurs connecteurs pointent vers le nouveau socket. Le socket `fm` reste (dossier privé éphémère). Le profil ChatGPT dédié, son verrou et `dedicated.holder.json` restent dans `chatgpt-cdp-profiles` : seul le socket du holder se déplace.

**Règles du dossier.** Source unique : [`reprise/runtime_paths.py`](../../reprise/runtime_paths.py) (Swift : `RuntimePaths` dans `Dashboard.swift` ; dylib : macro passée à la compilation par `metaai_reprise_build.py`). Le démon qui `bind()` crée `~/.reprise/run` en 0700 s'il manque, puis le contrôle par `lstat` : il refuse un lien symbolique, un propriétaire autre que l'utilisateur ou des permissions ouvertes, et ne corrige jamais ces permissions en silence. Les sockets sont créés sous umask 0o077 puis passés en 0600. Un chemin trop long pour `sun_path` (104 octets) est refusé avec un message explicite.

Notation : `reprise` désigne le CLI de la release **installée à ce moment-là** (voir [FIRST-DEPLOYMENT](FIRST-DEPLOYMENT.md) §0). Les étapes 1 et 2 utilisent l'ancienne release ; à partir de l'étape 3, c'est la nouvelle.

## 0. État initial

```sh
reprise setup check
```

Noter les routes et clients `ok` : ils doivent l'être de nouveau à la fin.

## 1. Tout arrêter, avec l'ancienne release

Le CLI de la nouvelle release ne connaît plus les anciens sockets : l'arrêt se fait **avant** l'installation.

1. **Clients du pont.** Quitter DeepSeek Harness, Claude Code et Claude Desktop/ReClaude (leurs ponts `expert_mcp` portent encore `--desktop-socket` à l'ancien chemin).
2. **`claude-desktopd`.** `reprise quick-apply-daemon-stop` (arrêt authentifié par jeton). Preuve : `reprise quick-apply-daemon-status`, ou `lsof ~/.claude-desktop/quick-entry.sock` vide.
3. **Holder ChatGPT.** Envoyer SIGTERM au PID enregistré : il ferme son socket et laisse Chrome vivant. Quitter ensuite l'instance ChatGPT dédiée (ReChatGPT).
   ```sh
   kill -TERM "$(python3 -c 'import json, pathlib; print(json.loads((pathlib.Path.home() / "Library/Application Support/Reprise/chatgpt-cdp-profiles/dedicated.holder.json").read_text())["pid"])')"
   ```
4. **Meta AI.** `launchctl bootout gui/$(id -u)/app.reprise.metaaid`, puis quitter ReMetaAI et Meta AI (l'originale doit être arrêtée pour le redéploiement).
5. **Reprise.app.** Quitter l'app. Le scheduler est repointé par la mise à jour gérée (étape 2).

## 2. Installer le nouveau bundle

Suivre [MANAGED-UPDATE](MANAGED-UPDATE.md) (`inspect` → `plan` → `apply` → `verify`) avec **`--components app,scheduler` seulement**. Les composants `harness`, `claude` et `claude-code` sont réappliqués à l'étape 6 : le plan DSH ne déclare `--desktop-socket` que si le socket existe déjà, donc `claude-desktopd` doit d'abord tourner à son nouvel emplacement.

## 3. Repatcher ReClaude

L'asar patché porte le marqueur `REPRISE-TRIGGER v1 (#124)` et vise l'ancien chemin. La nouvelle release le signale périmé (`desktop_patch.status()` → `stale_patch: true`) et `patch()` refuse de l'empiler : il faut **restaurer, puis repatcher**. ReClaude doit être quitté.

```sh
cd /Applications/Reprise.app/Contents/Resources/helpers
/Applications/Reprise.app/Contents/Resources/runtime/bin/python3 -E -s -B -c 'import json, desktop_patch as d; print(json.dumps(d.restore())); print(json.dumps(d.patch())); print(json.dumps(d.status()))'
```

Attendu : `restored`, puis `patched`, puis `status` avec `patched: true` et `stale_patch: false`. Finaliser l'identité et le gel du clone : `python3 reprise/app_clones.py apply reclaude` puis `verify` ([APP-CLONES](APP-CLONES.md)).

## 4. Démarrer `claude-desktopd`, puis ReClaude

```sh
open -a Reprise                       # lance claude-desktopd, son enfant (#564) ; crée ~/.reprise/run en 0700
reprise quick-apply-daemon-status
ls -ld ~/.reprise/run                 # drwx------, propriétaire = vous
```

Lancer ensuite ReClaude : son relais se connecte à `~/.reprise/run/quick-entry.sock`. Si le démon refuse de démarrer avec « Dossier de socket refusé », corriger le dossier (`chmod 700 ~/.reprise/run`, ou le supprimer s'il est un lien) puis relancer.

## 5. Reconstruire ReMetaAI et relancer `metaaid`

La dylib reçoit le chemin du socket à la compilation : une copie construite avant #323 écoute encore l'ancien chemin. `metaai-integration-inspect` la signale non à jour (`socket_current: false`).

```sh
reprise metaai-integration-plan > plan.json
reprise metaai-integration-apply < plan.json
reprise metaai-integration-verify < plan.json
```

Corriger la connexion opérateur : dans `~/Library/Application Support/Reprise/connections/metaai.json`, remplacer `ui_socket` par `"~/.reprise/run/metaai-reprise-trigger.sock"`. Sinon, `metaaid` remplace la valeur périmée au démarrage et le signale dans son journal. Redéployer ensuite les modules du service, qui embarquent désormais `runtime_paths.py`, puis relancer l'agent :

```sh
python3 reprise/metaai-install.py --force
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/app.reprise.metaaid.plist
```

Au premier dispatch, `metaaid` lance ReMetaAI, qui crée son socket dans `~/.reprise/run`.

## 6. Réappliquer les intégrations

Les manifestes existants contiennent l'ancien chemin. `setup check` les signale comme dérive (`todo`, avec la commande).

- **DSH** : `reprise harness-integration-plan --home ~/.dsh --profile desktop --project <workspace> --action install > plan.json`, relire, puis `reprise harness-integration-apply < plan.json` et `reprise harness-integration-verify --home ~/.dsh --profile desktop`. Répéter pour chaque profil client.
- **Claude Code** : `reprise claude-code-integration-plan --workspace <workspace> > plan.json`, puis `reprise claude-code-integration-apply < plan.json` et `reprise claude-code-integration-verify --workspace <workspace>`.
- **Claude Desktop** : l'entrée MCP ne contient pas le socket Quick Apply. `reprise claude-integration-verify` contrôle la liaison du démon sur le nouveau chemin.
- **Codex** : non concerné.
- **Holder ChatGPT** : enfant de Reprise.app depuis #564 ; relancer Reprise (crée `~/.reprise/run/chatgpt-cdp.sock`).

Recharger ensuite DeepSeek Harness, Claude Code et Claude Desktop.

## 7. Nettoyer les anciens emplacements

Uniquement après l'étape 1 : un ancien socket qui répond encore à `connect()` appartient à un démon non arrêté. `setup check` distingue les deux cas.

```sh
rm -f ~/.claude-desktop/quick-entry.sock ~/.claude-desktop/quick-entry.sock.lock
rm -f ~/.reprise/metaai-reprise-trigger.sock
rm -f ~/"Library/Application Support/Reprise/chatgpt-cdp-profiles/dedicated.pipe.sock"
rm -f ~/.claude-desktop/relay-diag.log   # facultatif : ancien journal du relais
rmdir ~/.claude-desktop 2>/dev/null || ls -la ~/.claude-desktop   # seulement s'il est vide
```

## 8. Vérification finale

```sh
reprise setup check     # aucune ligne legacy-socket, reclaude-patch, remetaai-copy, metaai-connection ; clients ok
ls -l ~/.reprise/run    # sockets srw-------
```

Une délégation réelle par backend (`claude-desktop`, `chatgpt`, `metaai`) reste la preuve de bout en bout. La procédure a été vérifiée dans le code et par les tests, **pas encore en exécution réelle**.

## Fichiers hors dépôt à revoir

Reprise ne les modifie pas. L'opérateur les relit :

- `~/.dsh/AGENTS.md` et les profils DSH (mentions de `~/.claude-desktop`) ;
- `~/Library/Application Support/Reprise/connections/metaai.json` (`ui_socket`) ;
- les LaunchAgents personnels dérivés de `quick-entry-com.example.reprise.plist` (argument `--socket`) ;
- la liste des chemins autorisés de la sandbox des agents (`~/.reprise/run`).
