# Mission DSH en micro-VM

Contrat de `reprise dsh-vm` (#313, choix d'agent, à valider). La route `dsh` de `reprise_delegate` ne change pas.

DSH travaille dans une micro-VM Apple `container` sans carte réseau. Sa seule sortie est une socket Unix vers un relais, qui tourne sur le Mac dans le processus de la mission et garde la clé du modèle.

## Utiliser

```sh
reprise dsh-vm status
reprise dsh-vm run --project CHEMIN --timeout 900 < mission.txt
```

La commande est désactivée tant que `dsh-vm.json`, dans le dossier d'état de Reprise, ne contient pas `{"enabled": true}`. `status` donne son chemin et ce qui manque.

| Champ | Défaut | Rôle |
| --- | --- | --- |
| `enabled` | `false` | Active la commande |
| `provider`, `model` | `asi-cloud`, `asi1` | Seul modèle accepté par le relais |
| `base_url` | API d'ASI1 | Adresse https compatible Chat Completions |
| `key` | `{"dsh_credential": "ASI_API_KEY"}` | Nom dans le magasin de DSH, ou `{"file": "/chemin"}` : fichier 0600 hors du dossier DSH |
| `context_window`, `max_tokens` | `108000`, `16384` | Limites déclarées à DSH |
| `repos` | `[]` | Dépôts GitHub publics lisibles, `propriétaire/dépôt` |

## Ce que la VM reçoit

- une copie neuve du dernier commit du projet, sans historique, autre branche, stash ni changement non validé ; aucun objet Git partagé, aucune adresse contenant un identifiant ;
- un dossier DSH neuf, sans outils web ni gestion de plugins ;
- la socket du relais, ouverte par root ; DSH tourne en uid 1000, sans gain de privilège possible.

## Ce que le relais transmet

- `POST /v1/chat/completions` pour le modèle configuré. Le corps est relu puis réécrit. Un champ inconnu est retiré et noté ; une image distante ou un outil exécuté par le fournisseur est refusé.
- `git-upload-pack` (clone et lecture) pour les dépôts de `repos`, sans jeton.
- Rien d'autre : le reste reçoit 403. Les redirections ne sont pas suivies.

Le journal `relay.jsonl` garde destinations, tailles et statuts, sans corps ni en-tête.

## Ce que la commande rend

Un reçu JSON : réponse, fichiers changés, `changes.patch`, journal et `vm_removed`. Le patch n'est jamais appliqué. Il est à relire, comme la réponse : les deux viennent de la VM.

La VM peut écrire dans le `.git` de sa copie. Le patch est donc calculé avec un dépôt de référence resté hors de la VM, et seulement quand la VM a disparu. Ne pas lancer `git` directement dans le dossier `work` d'une mission.

Les dossiers des missions restent dans `dsh-vm/` de l'état de Reprise ; aucun n'est supprimé automatiquement.

## Limites

- Tout ce qui entre dans la VM peut être envoyé au fournisseur du modèle.
- Le relais et la virtualisation de macOS forment la frontière : une faille de l'un ou de l'autre la percerait.
- Un fichier de clé en 0600 reste lisible par tout programme du même compte, donc par un DSH lancé hors micro-VM. Pour une clé à réserver à cette route, ce point reste à régler avant de la déposer.
- Pas de suite de conversation, d'interface, de dépôt privé, de Trousseau ni d'appel par `reprise_delegate`.
- Pas de plafond de disque : une mission peut remplir le volume du Mac par sa copie de travail.
