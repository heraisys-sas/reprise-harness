# Agent sur une machine SSH

Contrat du backend `remote-ssh` (demande opérateur 27/12, #770 ; conception : choix d'agent, à valider). Il reprend l'idée d'IronClaw, sans dépendre d'un produit : Reprise se connecte par SSH, lance la commande de l'agent et rend sa réponse.

## Essayer sur ce Mac

```sh
reprise remote-agent container
```

La commande construit une image (quelques minutes la première fois), démarre un container Apple avec DSH et ASI1, et écrit la fiche `local`. Aucun port n'est ouvert : la connexion SSH passe par l'outil `container`. Relancée, elle démarre seulement l'existant. `reprise remote-agent remove` supprime ce container, sa fiche et sa clé SSH. `reprise remote-agent status` liste les fiches sans se connecter.

## Ajouter une machine

Une fiche JSON par machine dans `~/Library/Application Support/Reprise/remote-agents/<nom>.json`. Elle reste hors de tout projet, car elle fixe la commande lancée.

| Champ | Défaut | Rôle |
| --- | --- | --- |
| `host`, `user` | requis | machine et compte |
| `port` | `22` | port SSH |
| `identity_file` | `~/.ssh/id_ed25519` | clé SSH, utilisable sans phrase de passe |
| `known_hosts` | `~/.ssh/known_hosts` | la clé d'hôte doit déjà y être |
| `command` | DSH, profil `headless` | commande de l'agent ; elle lit la demande sur l'entrée standard. Chemin absolu conseillé : le `PATH` d'une commande SSH est souvent réduit |
| `output` | `dsh` | `dsh` (flux `--json` de DSH) ou `text` (toute la sortie est la réponse) |
| `billing` | `unknown` | `free`, `included`, `paid` ou `unknown`, rendu dans `billing_class` |
| `relay` | absent | `{}` : le modèle est joint par le Mac, sans clé sur la machine. Champs de [DSH-MICRO-VM](DSH-MICRO-VM.md), sauf `enabled` ; ASI1 par défaut |
| `container` | absent | container Apple à démarrer avant le tour ; SSH passe alors par `container exec … sshd -i`, sans réseau, et `host` et `port` ne servent qu'à retrouver la clé d'hôte |

## Garanties

- **Appel nommé seulement.** Jamais choisi par défaut ni en repli. Si la machine ne répond pas, un autre backend peut répondre à sa place, comme pour toute route ; le reçu le dit et donne la cause (`substitution_warning`). `machine` peut être omise quand il n'y a qu'une fiche.
- **La commande vient de la fiche.** Le modèle demandeur ne choisit que le nom de la machine ; sa demande n'apparaît dans aucune liste de processus.
- **SSH strict.** Clé d'hôte connue d'avance, ni configuration SSH personnelle, ni agent SSH, ni nouvelle tentative du tour.
- **Clé du modèle.** Avec `relay`, elle reste en mémoire dans Reprise. La machine ne peut utiliser que le modèle configuré, et seulement pendant le tour.

## Limites

- Pas de suite de conversation, ni d'accès au projet : la machine reçoit la question, le contenu de `paths` et le diff d'une `issue`.
- Un tour coupé ferme la connexion, mais l'agent distant peut finir seul. La fiche `local` borne sa commande à 900 s.
- Avec `relay`, le port 8900 de la machine sert au relais pendant le tour : un compte présent sur cette machine peut alors utiliser le modèle.
- Le container `local` a accès à Internet, contrairement à `dsh-vm`. Il ne voit aucun fichier du Mac.
