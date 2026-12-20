# Archive du relais Terminal (#334) — 20 décembre 2026

Ce dossier garde le relais Terminal de Reprise : un serveur de socket Unix écrit en **zsh** (`zsh/net/socket`) et en **awk** du système, sans aucune dépendance. De décembre 2026 au 20/12, c'était la seule voie de Reprise vers Private Cloud Compute.

## Pourquoi archivé
`fm` n'accepte PCC que si sa chaîne de processus parents remonte à Terminal.app et que sa sortie d'erreur est le terminal de Terminal (#334, essais opérateur du 02/12). Le relais tournait donc dans une fenêtre Terminal et exécutait `fm respond` pour le compte de Reprise.

Le 20/12 (#600), on a établi que `fm serve --socket`, le serveur Chat Completions officiel d'Apple, lancé dans Terminal avec sa sortie d'erreur sur le terminal, sert PCC à des clients **extérieurs** à Terminal, même fenêtre réduite ou Terminal masqué. Reprise passe désormais par ce serveur (`reprise/fm_serve.py`, [runbook FM-SERVE](../../docs/runbooks/FM-SERVE.md)). Le protocole maison, le manifeste de scripts déclarés et les actions `fm.quota`/`script.run`, qui n'avaient pas d'autre consommateur, deviennent inutiles.

## Ce qui valait le détour
- **Un parseur JSON en awk, sans récursion.** La requête est un objet plat dont toutes les valeurs sont des chaînes, sous-ensemble exact de ce que produit `json.dumps(…, ensure_ascii=False, separators=(',', ':'))`. Chaque paire se reconnaît avec une seule expression régulière, `"clé":"([^"\\]|\\.)*"`, et la désérialisation tient en un `split` sur la barre oblique inverse. L'awk BWK de macOS (20200816, sans UTF-8) traite les octets sans les interpréter. Une ligne hors format est refusée en bloc : aucune donnée n'est jamais interprétée à moitié.
- **Une requête à la fois, sans file.** `zsocket` écoute avec une file d'attente d'une seule place. Quand le socket est saturé, `connect()` est refusé alors que le verrou `fcntl` est tenu : le client conclut « occupé », pas « arrêté », et réessaie (`held()` lit le verrou par `F_GETLK`, sans le prendre).
- **Aucune commande construite à partir d'une donnée reçue** : pas d'`eval`, valeurs écrites dans des fichiers 0600 d'un dossier 0700 détruit après chaque requête, liste fermée d'actions, délais bornés (TERM puis KILL), reçus sans contenu.

Le détail du protocole et des garde-fous est dans [TERMINAL-RELAY.md](TERMINAL-RELAY.md), le runbook d'origine, conservé tel quel.

## Contenu
| Fichier | Rôle |
| --- | --- |
| `terminal-relay.zsh` | le relais (zsh + awk) |
| `terminal-relay.manifest`, `pcc-context.zsh` | scripts déclarés de `script.run` |
| `terminal_relay.py` | client et CLI (`status`, `call`, `start`) |
| `test_terminal_relay.py` | 18 tests : vrai relais zsh, faux `fm` |
| `TERMINAL-RELAY.md` | runbook d'origine |

## Le relancer depuis l'archive
Le client importe `runtime_paths` depuis `reprise/` ; le socket par défaut reste `~/.reprise/run/terminal-relay.sock`.

```sh
cd archive/terminal-relay && python3 -B -m unittest test_terminal_relay -q          # 18 tests, sans Terminal
/bin/zsh -f archive/terminal-relay/terminal-relay.zsh                                # dans Terminal.app
printf 'Bonjour' | python3 -B archive/terminal-relay/terminal_relay.py call pcc.respond --instructions 'Réponds en une phrase.'
```

La CI ne teste plus ce dossier ; il n'est plus embarqué dans l'application.
