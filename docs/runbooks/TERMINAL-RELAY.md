# Relais Terminal (#334)

Donne à Reprise un accès automatique à Private Cloud Compute (PCC) et à des actions shell **déclarées**. `fm` n'accepte PCC que si Terminal.app est l'application responsable (#324). Le relais tourne donc dans une fenêtre Terminal et sert un socket Unix privé.

| Élément | Fichier |
| --- | --- |
| Relais : zsh, `zsh/net/socket`, awk du système | `reprise/relay/terminal-relay.zsh` |
| Scripts déclarés | `reprise/relay/terminal-relay.manifest` (+ fichiers du même dossier) |
| Client et CLI : `health()`, `call()`, `respond()`, `start()` | `reprise/terminal_relay.py`, `reprise terminal-relay …` |
| Sondes du lot 1 | `reprise/relay/probe-pcc-contexts.zsh`, `pcc-probe.swift` |

## Garde-fous, par construction

- **Socket** : `~/.reprise/run/terminal-relay.sock`. Le dossier est en 0700 et contrôlé comme en #323 : un lien, un autre propriétaire ou des permissions ouvertes entraînent un refus, jamais une correction. Le socket est en 0600, sans port TCP. Le relais tient un verrou `fcntl`, `terminal-relay.sock.lock`, que le noyau relâche à la mort du processus. Un socket existant n'est remplacé que s'il est **orphelin**, c'est-à-dire verrou libre et `connect()` refusé. Un socket vivant ou un fichier ordinaire au même chemin est laissé intact, et le démarrage est refusé.
- **Une requête à la fois.** `zsocket` écoute avec une file d'attente d'une seule place. Quand le socket est saturé, le client voit son `connect()` refusé alors que le verrou est tenu : il conclut que le relais est occupé (`busy`), pas arrêté, et réessaie jusqu'à son délai.
- **Liste fermée** :
  - `pcc.respond` (`instructions`, `text`, `schema` facultatif, `model` égal à `pcc` par défaut ou à `system`) ;
  - `fm.quota` ;
  - `script.run` (`name` déclaré dans le manifeste, `text` sur stdin, sans argument).
  
  Toute autre action ou clé est refusée. Aucun `eval`, aucune commande construite à partir d'une donnée reçue.
- **Données** : l'awk écrit les valeurs dans des fichiers 0600 d'un dossier de travail 0700, supprimé après chaque requête. Le texte arrive à `fm` sur stdin, et le schéma passe par un fichier. **Exception imposée par `fm`** : il n'accepte les instructions que par argv (`--instructions`, ni fichier ni stdin). Elles passent donc en un seul mot, `--instructions=…`. Elles ne sont jamais interprétées par un shell ni lues comme une option, mais restent visibles par `ps` pour le même utilisateur.
- **Délais.** Chaque action a un délai maximal : 300 s pour `pcc.respond`, 30 s pour `fm.quota` et 120 s pour `script.run`. La requête peut le réduire. Au dépassement, le relais envoie TERM, puis KILL 2 s plus tard, et répond `timeout`. La lecture d'une requête est bornée à 10 s, la taille à 1 Mio. Les enfants n'héritent d'aucun descripteur du relais.
- **Refus PCC** : le stderr de `fm` est renvoyé **tel quel** au client (`status: failed`, `stderr`). Il n'apparaît ni dans les reçus ni dans la fenêtre, car `fm` peut y recopier le prompt.
- **Reçus** : `~/Library/Logs/reprise/terminal-relay.jsonl` (0600), recopiés dans la fenêtre. Ils contiennent `ts`, `action`, `model`, `status`, une `reason` éventuelle et `ms`, jamais de contenu.

## Protocole

Une ligne JSON par requête, puis une ligne JSON par réponse, sur la même connexion.

- **Requête** : sous-ensemble strict de JSON, celui que produit `json.dumps(…, ensure_ascii=False, separators=(',', ':'))` sur un objet plat de chaînes.
- **Échappements admis** : `\" \\ \/ \n \t \r \b \f` et `\u0001` à `\u001f`. Le reste du texte est en UTF-8 brut.
- **Pourquoi ce format** : un objet sans imbrication, avec des valeurs toutes de type chaîne, se reconnaît avec **une seule expression régulière** par paire, `"clé":"([^"\\]|\\.)*"`. La désérialisation tient en un `split` sur la barre oblique inverse, linéaire et sans récursion. L'awk BWK du système (20200816, sans UTF-8) traite les octets sans les interpréter. Toute ligne hors de ce format est refusée en bloc (`bad_request`), et aucune donnée n'est interprétée à moitié.
- **Réponse** : `{"status":"ok|failed|timeout|refused|error","action":…,"model":…,"ms":…, ["reason"], ["exit","output","stderr"]}`.

## Exploitation

```sh
reprise terminal-relay start      # écrit ~/Library/Application Support/Reprise/terminal-relay.command (0700) et l'ouvre : open -a Terminal
reprise terminal-relay status     # running | busy | stopped (orphelin) | absent — code 0 si vivant
printf 'Bonjour' | reprise terminal-relay call pcc.respond --instructions 'Réponds en une phrase.'
reprise terminal-relay call fm.quota
```

Hors d'un contexte qui accepte PCC, `fm quota-usage` et `fm models` sortent avec le code 1 : `fm.quota` et `script.run pcc-context` répondent alors `failed` avec leur sortie intacte. Ce comportement a été vérifié avec le vrai `fm`, comme la voie `system` avec un schéma et le refus PCC recopié tel quel.

`start` n'ouvre rien si le relais répond. **Rien n'est installé à l'ouverture de session sans geste de l'opérateur.** Pour lancer le relais à l'ouverture de session, ajouter le fichier `.command` dans **Réglages Système › Général › Ouverture › +**, ou utiliser la commande suivante :

```sh
osascript -e 'tell application "System Events" to make login item at end with properties {path:(POSIX path of (path to application support folder from user domain)) & "Reprise/terminal-relay.command", hidden:true}'
```

**Branchement** : `terminal_relay.respond()` est la seule voie `fm` de Reprise.
- **Modèle local par défaut** : `fm` est appelé directement.
- **`model='pcc'` avec un relais vivant** : la requête passe par le relais.
- **`model='pcc'` sans relais** : appel direct à `fm`, qui n'aboutit que depuis Terminal.app.

Premier consommateur : l'extraction de faits PCC de `experiments/metta-memory/extract.py` (#328), prototype du bloc « côté assistant » de #335.

## Portes examinées (lecture seule, 02/12)

Ces constats ont été établis en lecture seule, sans rien contourner. Le relais zsh reste la voie sûre tant qu'aucune porte n'est confirmée par la sonde.

| Porte | Preuve | Verdict |
| --- | --- | --- |
| Droits de `fm` | `codesign -d --entitlements - /usr/bin/fm` : `com.apple.modelmanager.inference`, comptes, Biome, hors sandbox. Aucun droit propre à Terminal. | Le refus ne vient pas de TCC : c'est une règle de `fm` lui-même. |
| Contrôle de `fm` | Chaînes de `/usr/bin/fm` : `ParentProcessGate`, `ProcessSnapshot` (`pid`, `tdev`, `path`, `auditToken`), `WalkError` (`ancestorUnclassified`, `ancestorUnverifiable`, `deniedAncestor`, `noBoundaryFound`). Le message « … Please use the Terminal app. » est dans `fm`, pas dans le framework. | `fm` remonte l'ascendance jusqu'à Terminal. Un ancêtre classé interdit (Python, `script`) fait refuser la requête, ce qui explique les refus de #334. Les chaînes ne permettent pas d'établir le rôle exact de `tdev`. |
| `.command`, profil Terminal, restauration de fenêtres, `open -a Terminal` | Ces quatre voies produisent la même ascendance : Terminal, puis le shell, puis le relais. | Aucune ne fait mieux que le `.command` actuel. |
| **`fm serve --socket`** | C'est le serveur Chat Completions officiel de `fm`. Ici, `/health` affiche `pcc` indisponible avec le même motif. En `system`, `POST /v1/chat/completions` avec `response_format: json_schema` renvoie un JSON valide. | **À trancher par la sonde.** Si un client hors Terminal (app, LaunchAgent) obtient une complétion `pcc` d'un `fm serve` tenu par Terminal, ce serveur remplace `pcc.respond` du relais. Les instructions passeraient alors dans le corps de la requête, plus par argv. Si seul le témoin lancé depuis Terminal est accepté, le contrôle porte sur chaque client (`pccCallerNotTrusted`, `auditToken`) et cette porte est fermée. |
| API Swift dans une app | `PrivateCloudComputeLanguageModel` et `LanguageModelSession(model:instructions:)` sont publics (SDK macOS 27). Le contrôle d'ascendance est dans `fm`, pas forcément dans le framework. | **À trancher par la sonde**, qui fait une vraie réponse PCC depuis une app LaunchServices. Si elle est acceptée, Reprise.app peut appeler PCC sans Terminal. |
| Écartées (effractions) | Injection dans Terminal, ascendance usurpée, `fm` patché ou re-signé, `DYLD_*`. | Interdites : contournement de signatures et des protections de macOS. |

## Preuve PCC réelle (lot 1)

Dans **Terminal.app** :

```sh
zsh reprise/relay/probe-pcc-contexts.zsh
```

La sonde imprime un tableau `contexte responsable | voie | PCC accepté/refusé`. Les lignes couvertes :
- Terminal.app avec `fm` direct ;
- un pseudo-terminal ;
- l'API Swift `PrivateCloudComputeLanguageModel().availability` (SDK macOS 27, vérifiée) ;
- une app lancée par LaunchServices, en trois voies : l'API, `fm` comme processus enfant et le pseudo-terminal de l'app ;
- un LaunchAgent temporaire, chargé par `launchctl bootstrap` depuis `/tmp` puis retiré par `bootout` ;
- la porte **`fm serve`** : un serveur tenu par Terminal, interrogé par trois clients (Terminal en témoin, l'app sonde et un LaunchAgent) ;
- l'**API Swift `respond`** dans l'app sonde, avec une vraie requête PCC ;
- le **vrai relais** avec `fm` redirigé vers des fichiers, appelé par le client Python. C'est la seule inconnue du lot 2.

La sonde envoie environ 5 requêtes PCC d'un mot.

Si l'une des lignes qui ne dépendent pas de Terminal accepte PCC, le relais peut y être logé (#334, lot 1).
