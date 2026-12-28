# Intégration Meta AI — pont fichiers (dossier partagé), TaskStore partagé, daemon metaaid

Validée live le **23 novembre 2026** (`tache-20261123-124609-84bf` : 17 × 23 = 391, `confiance=1`, `source=metaai`). Répondre en français ; identifiants techniques en anglais (convention [AGENTS.md](../../../AGENTS.md)).

> **Bascule du 24/11/2026 — transport direct par dossier.** Meta AI partage désormais le dossier du pont **directement** (TCC connecteur fichiers) : le serveur WebDAV embarqué (wsgidav/cheroot, port 9770) et le mount webdavfs ont été **retirés** de metaaid — le seul client réel du serveur était le volume monté, et le partage direct du dossier rend les deux inutiles (plus de webdavfs : zombies de mount, creds d'URL, AppleDouble). Le watcher scrute le dossier en poll local, latence inchangée. L'historique WebDAV est conservé ci-dessous (leçons § webdavfs) pour référence.

> **Arbitrage #277 (27/11/2026) — WebDAV vs fichiers JSON :** le transport fichiers est retenu (décision opérateur du 24/11 ci-dessus, validée en réel par le roundtrip du 26/11 `tache-20261126-avise7-202712`) ; aucune justification de conservation WebDAV n'existe — les mentions résiduelles « pont WebDAV » dans le code et le registre `reprise_backends` ont été nettoyées (`dispatch: files_inbox`, la clé `dav_root` est refusée depuis #276 : la renommer `bridge_root`).

## Circuit du harness demandeur (#277)

La délégation metaai est **asynchrone** : le reçu de `reprise_delegate` est une **admission**, jamais une réponse. Le contrat est encodé dans `metaai_taskstore.CIRCUIT_DEMANDEUR` (versionné), **attaché à chaque reçu** (champ `circuit`) :

1. `reprise_delegate` → admission (`response=null`, `admission_only=true`) + inbox écrite avec le bloc `consignes` versionné (`metaai_taskstore.CONSIGNES_ECHANGE`) ;
2. injection du prompt d'instruction dans la session ReMetaAI par le **pont metaaid seul** (dispatcher UI + markers `.ui-state` idempotents — décision opérateur du 27/11 : Reprise n'injecte pas lui-même, metaaid est aussi le seul consommateur de l'outbox donc détenteur du roundtrip) ;
3. le demandeur appelle **`wait_result`** avec la même `request_key` jusqu'à `status=finished` (attente réentrante, un timeout se reprend, jamais re-dispatché) ; en `return_mode=receipt`, le reçu porte `next_action: wait_result` et `next_call` (#682) ;
4. réponse finale = `result.reponse` + `result.confiance` (0–1) ; watcher metaaid a fait `record_result`.

Tests de régression : `reprise/tests/test_metaai_consignes.py` (présence + format consignes, cohérence prompt/consignes, `CIRCUIT_DEMANDEUR` sur le reçu, config `bridge_root`, refus de `dav_root`).

## Ce qu'est Meta AI Desktop

`/Applications/Meta AI.app` = app **native** SwiftUI/AppKit (`com.meta.endo.vanilla`, team V9WTTPBFK9, v14.0) : pas d'Electron → **pas de CDP** (la recette ChatGPT #156 inapplicable) ; route AX écartée (décision opérateur) ; historique serveur-side (capture obligatoirement par UI) ; tokens en Keychain (`V9WTTPBFK9.com.meta.endo`) — ne pas extraire. Le seul canal d'entrée/sortie exploitable **sans Accessibilité ni CDP** est le **connecteur fichiers natif** (`connectorAppleFinder`) : actions `list, read, write, mkdir, move, copy, trash` sur des dossiers partagés, remplacement de fichier et Trash toujours confirmés, rien supprimé définitivement, grants révoqués au logout.

## Architecture

```
TaskStore SQLite (reprise/metaai_taskstore.py — seul état, WAL)
├── pont MCP (reprise/metaai_mcp_server.py, stdio JSON-RPC newline, zéro dépendance)
│     enqueue_task · dispatch_task (→ inbox) · get_task (sans inbox) ·
│     submit_result · get_status · list_tasks
└── daemon metaaid (reprise/metaaid.py, LaunchAgent app.reprise.metaaid)
      watcher (reprise/metaai_bridge_watch.py) sur le dossier du pont
      → Meta AI via son connecteur fichiers (dossier partagé en TCC)
```

Cycle : `pending → dispatched → answered` (+ `answered_orphan`). Aller : `dispatch_task` écrit `inbox/<id>.json` (JSON, Meta AI le lit sans problème). Retour : Meta AI écrit `outbox/<id>.txt` en **clé/valeur sans JSON** — le watcher consomme, `record_result` (source `metaai`), et archive le roundtrip (`processed/`).

## Contrat de pont (issues réelles, ne pas re-découvrir)

- **Bug tool-call Meta AI** : tout contenu JSON dans le paramètre `contents` du connecteur d'écriture est rejeté (« A write needs a `contents` string holding the COMPLETE new text of the file. Nothing was written. ») — extension innocente, c'est le contenu. L'outbox est donc en **clé/valeur** (`task_id:` / `reponse:` / `confiance:` par ligne), parseur tolérant dans `parse_kv`.
- **`get_task` ≠ `dispatch_task`** : `get_task` réserve une tâche pour l'agent MCP appelant lui-même **sans** écriture inbox (sinon Meta AI traiterait en double) ; `dispatch_task` matérialise l'inbox pour Meta AI.
- **webdavfs (historique, serveur retiré le 24/11)** : `/Volumes` est root-only → point de montage sous home ; **ne jamais stat-er un mount zombie** (serveur mort = tout accès au chemin bloque au timeout FS → crash loop) ; le mount CLI ne transmet pas les creds d'URL (exit 22 sur serveur auth-required) ; fichiers `._*` AppleDouble dans les listings = bruit à ignorer. Ces leçons ne s'appliquent plus au pont (partage direct du dossier), elles restent valables pour tout futur montage webdavfs (inspections manuelles, curl).
- **metaaid** : LaunchAgent utilisateur (grants TCC appartiennent à la session) ; `RunAtLoad`+`KeepAlive` (différence assumée avec quick-entry : pont long-durée) ; config = **connexion Reprise** `~/Library/Application Support/Reprise/connections/metaai.json` (convention JSON plat) — champs `bridge_root` (dossier du pont), `poll_s`, `taskstore`, `ui_bridge`/`ui_socket`/`ui_app` ; `metaaid` refuse de démarrer tant que d'anciennes clés `dav_*`/`mount_point` restent dans ce fichier (#276) : les retirer ; Reprise écrit le config puis `launchctl kickstart -k gui/$(id -u) app.reprise.metaaid`.
- **Déclencheur du tour** : automatisé par le pont UI (cf. METAI-QUICKINVOKE.md) ; sinon manuel ou « Programmé » natif de l'app (aucun push possible sans AX ni CDP).
- **Share/grant** : lié au chemin partagé — changer `bridge_root` impose un re-partage du nouveau dossier dans l'app.

## Revue de PR (#663)

`reprise gh request-review --number N` dépose le diff masqué de la PR dans le pont. Reprise n'enregistre la revue que si la réponse porte `Verdict : APPROVE` ou `REQUEST_CHANGES`, et `Commit : <sha>` du commit demandé ; relancer la même commande relève la réponse. Une PR qui touche un fichier sensible est refusée (décision opérateur 26/12, #663). Détail : [HARNESS-INTEGRATION](../harness/HARNESS-INTEGRATION.md).

## Paquet de revue (#318)

Pour relire une branche en cours, passer `issue` (et `paths` si besoin) : le diff et les fichiers sont joints à la question de la tâche (décision opérateur 22/12, #675, voir [DELEGATION-CHANNELS](../../contracts/DELEGATION-CHANNELS.md)). `bundle` reste la voie des fichiers complets d'un commit. `paths` accepte aussi des dossiers, joints à la question dans la limite de 120 Kio (décision opérateur 23/12, #682).

`reprise_delegate` (backend `metaai` seulement) accepte `bundle = {commit: <sha hex complet>, paths: [≤ 60 chemins relatifs]}`. La question reste limitée à 24 000 caractères ; les fichiers du paquet ne comptent pas dans cette limite. (décision opérateur 11/12, #433)

- **Contenu** : `git archive <commit> -- <paths>` lancé dans le `project_root` du pont (`metaai_bundle.py`). Seuls les fichiers suivis de ce commit sont pris, jamais la copie de travail. Les appels git passent par `GIT_CONFIG_NOSYSTEM=1`, `GIT_LITERAL_PATHSPECS=1`, `-c core.fsmonitor=false` et `-c core.hooksPath=/dev/null`.
- **Refus, avant toute tâche ou écriture dans l'inbox** :
  - commit inconnu ou abrégé ;
  - chemin absolu, contenant `..` ou absent du commit ;
  - plus de 60 chemins ;
  - lien symbolique ou fichier non régulier ;
  - binaire (NUL ou non UTF-8) ;
  - nom sensible (`.env`, `*.pem`…) ;
  - secret (motifs `reprise_issue_save.SECRET_PATTERNS`, le message nomme le motif et le fichier, jamais la valeur) ;
  - total supérieur à 2 Mio ou plus de 500 fichiers.
- **Écriture atomique** : le paquet est préparé dans `<bridge_root>/.bundle-staging/`, que Meta AI ne voit pas, puis renommé d'un coup en `inbox/<task_id>/`. Ce renommage a lieu avant l'enfilement et avant `inbox/<task_id>.json`, si bien que le dispatcher ne voit jamais un paquet partiel.
- **Manifeste et empreinte** : `inbox/<task_id>/MANIFEST.txt` contient `commit: <sha>`, puis une ligne `<sha256> <chemin>` par fichier, triées par chemin. L'empreinte `bundle_sha256` est le sha256 des octets de ce fichier, recalculable par quiconque. Elle figure dans le payload, dans `inbox/<id>.json` et dans le reçu. Le bloc `bundle` (commit, dossier, nombre de fichiers, octets) est aussi transmis.
- **Prompt et consignes** : quand la tâche porte `bundle`, `metaai_ui_dispatch.BUNDLE_PROMPT` est ajouté au prompt, y compris avec un gabarit personnalisé. Il demande de lire `inbox/<id>.json`, puis `inbox/<id>/` en commençant par `MANIFEST.txt`, et de citer `chemin:ligne`. Les consignes passent en version 2, avec une étape 6. Sans paquet, le prompt est identique à l'existant.
- **Cycle de vie** : un résultat valide archive `inbox/<id>/` dans `processed/bundle-<horodatage>-<id>`. Le task_id vient de l'outbox, que Meta AI écrit, et n'est donc pas fiable : il est filtré par une regex stricte et un dossier en lien symbolique n'est jamais déplacé.
- **Purge automatique et manuelle** : `metaaid.py` lance `metaai_bridge_watch.purge()` au démarrage puis toutes les 24 h par défaut (`purge_retention_days: 30`, `purge_interval_s: 86400` ; `0` sur l'une ou l'autre clé désactive la purge automatique). `watch_loop` ne purge jamais. La commande manuelle reste disponible :

  ```bash
  python3 reprise/metaai_bridge_watch.py --root <bridge_root> --purge [--retention-days 30] [--dry-run]
  ```

  Elle supprime les entrées de premier niveau de `processed/` et `archived/` dont le mtime (`lstat`) dépasse la rétention, 30 jours par défaut. `shutil.move` conserve le mtime : la rétention compte donc depuis l'écriture d'origine. La purge ne suit aucun lien : un lien est retiré lui-même et la suppression récursive ne suit pas les liens. Elle refuse `processed/` ou `archived/` s'il s'agit d'un lien symbolique ou d'un dossier hors de `bridge_root`. Code de sortie 2 en cas de refus.
- **À vérifier en conditions réelles** :
  - la limite de lecture de Meta AI sur un sous-dossier de plusieurs fichiers ;
  - la qualité des citations `chemin:ligne` ;
  - une réponse de revue longue (`parse_kv` lit `reponse:` sur plusieurs lignes).

  Les attributs `export-subst` et `export-ignore` de `.gitattributes` peuvent faire différer l'archive du blob.

## Installation (opérateur)

```bash
python3 reprise/metaai-install.py            # déploye modules + connexion (si absente) + plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/app.reprise.metaaid.plist
```

Le plist pointe **ce checkout** (`reprise/metaaid.py`) et des chemins sous le domicile uniquement ; écriture atomique chmod 600 ; refuse l'écrasement sans `--force`. Étape manuelle : partager le dossier `bridge_root` au connecteur fichiers de Meta AI (Paramètres → Applications). Désinstallation : `launchctl bootout gui/$(id -u) app.reprise.metaaid` + suppression plist/modules.

## Tests

`python3 -m unittest discover -s reprise/tests -q -p "test_metaai_*.py"` — 93 tests au 30/11/2026, dont 27 pour le paquet de revue #318 (`test_metaai_bundle.py` : refus, manifeste, atomicité, prompt, archivage, purge) ; historiquement : TaskStore : ordre de claim, écriture inbox atomique, answered/orphan/fail ; serveur MCP réel en subprocess : initialize/tools, roundtrip dispatch+submit, `get_task` sans écriture inbox, dispatch sans pending). Référence live : cycle complet `enqueue → dispatch → Meta AI réel → watcher → get_status` du 23/11/2026.

## Perspectives (backlog, non implémenté)

**Couche outils « desktop-commander »** (idée Olivier du 24/11/2026, à chiffrer après la refonte UI #263) : donner à Meta AI un accès exécution à la machine réelle par-dessus le pont dossier — sans serveur ni MCP (le binaire n'a aucun client MCP, vérifié le 22/11). Mécanique : Meta AI écrit une requête clé/valeur dans le dossier partagé (ex. `tools/run.txt` : `cmd:` / `args:` / `cwd:`), le watcher de `metaaid` l'interprète comme un tool-call, exécute localement (hors du dossier partagé) et écrit le résultat à côté. Pré-requis de sécurité avant toute implémentation : allowlist de commandes (même modèle que desktop-commander), aucun secret dans le rayon du pont, quota/rate, validation opérateur par catégorie (lecture seule d'abord, exec ensuite).
