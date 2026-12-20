# fm serve : Private Cloud Compute pour Reprise (#600)

Reprise accède à Private Cloud Compute (PCC) par `fm serve`, le serveur Chat Completions officiel de la Foundation Models CLI, lancé dans une fenêtre Terminal.app. Il remplace le relais zsh/awk de #334, archivé dans [archive/terminal-relay](../../archive/terminal-relay/README.md) (décision opérateur 20/12, #600).

## Pourquoi Terminal.app
`fm` n'accepte PCC que si sa chaîne de processus parents remonte à Terminal.app (`ParentProcessGate`) et que sa sortie d'erreur est le terminal de Terminal (essais opérateur du 02/12, #334). Ce contrôle porte sur le **serveur**, pas sur ses clients.

| Contexte | Voie | PCC |
| --- | --- | --- |
| Terminal.app | `fm models` direct | accepté |
| Terminal.app | pseudo-terminal (`script -q`) | refusé |
| app LaunchServices | API Swift `availability` | « available » (non probant) |
| app LaunchServices | API Swift `respond`, vraie requête | refusé (`LanguageModelError -1`) |
| app LaunchServices, LaunchAgent | `fm` enfant, pseudo-terminal de l'app | refusé |
| **client hors Terminal** | **`fm serve` tenu par Terminal, stderr sur le terminal** | **accepté** (20/12) |
| client hors Terminal | même serveur, fenêtre réduite dans le Dock | accepté (20/12) |
| client hors Terminal | même serveur, Terminal masqué (Cmd-H) | accepté (20/12) |

Sonde : `zsh reprise/relay/probe-pcc-contexts.zsh`, dans Terminal.app. Ses lignes `fm serve` du 19/12 étaient faussées (sortie d'erreur du serveur redirigée vers un fichier) ; corrigé le 20/12.

## Fonctionnement
- **Socket** : `~/.reprise/run/fm.sock` (dossier 0700, convention #323). Un socket orphelin (`connect()` refusé) est retiré avant le lancement ; un lien ou un fichier ordinaire au même chemin bloque le démarrage.
- **Lancement** : `reprise fm-serve start` écrit `~/Library/Application Support/Reprise/fm-serve.command` (0700) et l'ouvre en arrière-plan (`open -g -a Terminal`). La fenêtre porte le titre « Reprise · fm serve ». La sortie standard va dans `~/Library/Logs/reprise/fm-serve.log` ; la sortie d'erreur **reste sur le terminal**, sinon `fm` refuse PCC.
- **Fenêtre invisible** : après le lancement, Reprise rend la fenêtre invisible par AppleScript (`set visible … to false` : ni écran ni Dock), sinon la réduit dans le Dock ; PCC répond fenêtre invisible (essai du 20/12, #602). Au premier usage, macOS demande l'autorisation « Reprise souhaite contrôler Terminal ». Un refus laisse la fenêtre visible, sans effet sur PCC ; le superviseur garde le motif dans `start_detail` (`reprise service-supervisor-status`). `reprise fm-serve show` la remontre, `hide` la masque de nouveau ; `start --show` ne la masque pas (choix d'agent, à valider).
- **Supervision** : le superviseur de services (#338) sonde `fm-serve` à chaque tick et le relance s'il est absent ou orphelin, avec un délai de 300 s après un échec. Un serveur joignable **sans** PCC (lancé hors de Terminal) est signalé `pcc_unavailable` et n'est pas doublé.
- **Santé** : `GET /health` donne la disponibilité de `system` et de `pcc` et l'état du quota PCC (`approaching_limit`, `limit_reached`).
- **Requêtes** : `POST /v1/chat/completions`, `stream: false`, `temperature: 0`, consigne en message `system`, texte en message `user`. Le corps est borné à 1 Mio. Les instructions ne passent plus par argv.

## Limite connue : `response_format` avec `system` (20/12)
Avec le modèle `system`, une requête `response_format: json_schema` envoyée à `fm serve` peut ne jamais se terminer, selon le texte et de façon non déterministe. La génération bloquée n'est pas annulée quand le client abandonne, les requêtes suivantes restent en attente, et `/health` répond toujours `running` (essais du 20/12, #600). Reprise n'emprunte pas ce chemin : `system` passe toujours par `fm respond` en direct, qui répond à chaque fois avec les mêmes textes et le même schéma. **PCC avec schéma via `fm serve`** : 5 requêtes sur 5 en 0,9 à 2,1 s avec la consigne et le schéma des faits du checkpoint, serveur sain après chacune (essai opérateur du 20/12, #600).

Garde-fou : un délai dépassé dans `fm_serve.complete` écrit `fm.sock.wedged` à côté du socket. Pendant `WEDGE_HOLD` (15 min), `health()` rend `wedged` (ok faux) : le mode `auto` repasse au modèle local et `start` ne relance pas de second serveur. La première complétion réussie efface la marque. Un serveur réellement bloqué se relance à la main : fermer sa fenêtre Terminal, puis `reprise fm-serve start` (choix d'agent, à valider).

## Branchement
`fm_serve.respond()` est la seule voie `fm` de Reprise :
- **modèle local par défaut** (`system`) : `fm respond` direct, partout ;
- **`model='pcc'`, serveur joignable avec PCC** : la requête passe par `fm serve` ;
- **`model='pcc'` sans serveur** : `fm respond` direct, qui n'aboutit que depuis Terminal.app.

Consommateurs : faits côté assistant du checkpoint (`handoff_assistant_facts`, mode `auto` = PCC si `fm serve` répond avec PCC), classement des tours (`handoff_turn_rank`, `system` seulement), `experiments/metta-memory/extract.py`.

## Exploitation
```sh
reprise fm-serve status           # running | pcc_unavailable | stopped (orphelin) | absent — code 0 si PCC disponible
reprise fm-serve start            # ouvre la fenêtre Terminal en arrière-plan, puis la rend invisible
reprise fm-serve show             # remontre la fenêtre (hide : la masque de nouveau)
printf 'Bonjour' | reprise fm-serve respond --model pcc --instructions 'Réponds en une phrase.'
```

Quitter Terminal.app (Cmd-Q) arrête le serveur ; Terminal demande confirmation, et le superviseur le relance au tick suivant.
