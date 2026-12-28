# Mission DSH en micro-VM

Contrat de `reprise dsh-vm` (#313, choix d'agent, à valider). La route `dsh` de `reprise_delegate` ne change pas.

DSH travaille dans une micro-VM Apple `container` sans carte réseau. Sa seule sortie est une socket Unix vers un relais, qui tourne sur le Mac dans le processus de la mission et garde la clé du modèle.

## Utiliser

```sh
reprise dsh-vm status
reprise dsh-vm run --project CHEMIN --timeout 900 < mission.txt
```

La commande est désactivée tant que la configuration de la route ne contient pas `{"enabled": true}`. `status` donne son chemin et ce qui manque.

**Emplacements (choix opérateur 26/12, #313).** `--route` choisit la route (défaut `cyber`) ; chacune a sa configuration, ses missions et ses journaux :

| Contenu | Emplacement par défaut |
| --- | --- |
| Missions et journaux | `~/Projets/reprise-harness/workspaces/dsh-vm/<route>/state/` |
| Configuration | `~/Library/Application Support/Reprise/dsh-vm/<route>.json` |

- La configuration reste hors de tout projet : elle fixe l'adresse qui reçoit la clé, et un agent peut écrire dans un projet (accord opérateur 26/12, PR #730). Un `dsh-vm.json` resté dans le dossier des missions n'est pas lu ; `status` le signale et dit où le copier.
- `<route>` suit `^[a-z0-9][a-z0-9_-]{0,63}$` ; traversée de dossier, chemin absolu, nom vide et lien symbolique sont refusés.
- `REPRISE_STATE`, si elle est posée, garde la priorité : `dsh-vm.json` et `dsh-vm/` y sont lus tous les deux, et un `--route` explicite est ignoré avec un avertissement.
- Aucune migration automatique. Avant la PR #730, la configuration était `~/Library/Application Support/Reprise/state/dsh-vm.json` et les missions `state/dsh-vm/`, au même endroit. `status` ne cherche pas à cet emplacement : une route activée avant la mise à jour apparaît donc désactivée. Relire l'ancien fichier, puis le copier vers `~/Library/Application Support/Reprise/dsh-vm/cyber.json`.
- La micro-VM ne voit que le dossier de sa mission (`/work`) et son home jetable (`/dshhome`).

| Champ | Défaut | Rôle |
| --- | --- | --- |
| `enabled` | `false` | Active la commande |
| `provider`, `model` | `asi-cloud`, `asi1` | Seul modèle accepté par le relais |
| `base_url` | API d'ASI1 | Adresse https compatible Chat Completions |
| `key` | `{"dsh_credential": "ASI_API_KEY"}` | Nom dans le magasin de DSH, `{"keychain": "NOM"}` pour le Trousseau, ou `{"file": "/chemin"}` : fichier 0600 hors du dossier DSH |
| `context_window`, `max_tokens` | `108000`, `16384` | Limites déclarées à DSH |
| `repos` | `[]` | Dépôts GitHub publics lisibles, `propriétaire/dépôt` |

## Garder la clé dans le Trousseau

```sh
reprise dsh-vm key-store NOM
reprise dsh-vm key-delete NOM
```

`key-store` se lance dans le Terminal : la saisie est invisible et la clé ne passe par aucun argument ni fichier. Il faut ensuite `"key": {"keychain": "NOM"}` dans la configuration de la route.

- **Seul le programme natif `RelayKey` est autorisé.** `/usr/bin/security`, Python et DSH ne lisent pas la clé en silence. `RelayKey` est signé avec le runtime durci, ce qui empêche d'y injecter une bibliothèque.
- **Chaque lecture demande Touch ID ou le mot de passe macOS.** N'importe quel programme peut lancer `RelayKey` : c'est cette confirmation qui protège la clé. La boîte cite la clé et le projet. Refuser toute demande que l'on n'a pas lancée.
- **`status` ne demande rien** et ne montre jamais la clé.

**Mises à jour.** L'autorisation suit l'empreinte exacte de `RelayKey`. Elle survit aux nouvelles versions de Reprise tant que `RelayKey.swift` et les outils Apple de compilation ne changent pas ; sinon `status` demande de redéposer la clé. `RelayKey` reste volontairement signé sans certificat, même avec `REPRISE_SIGNING_IDENTITY` : tout programme signé avec le même certificat pourrait lire la clé sans confirmation.

Un autre programme du compte peut supprimer la clé ou la remplacer, sans pouvoir la lire.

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

Les dossiers des missions restent dans `dsh-vm/` du dossier d’état (`workspaces/dsh-vm/<route>/state/dsh-vm/` par défaut, voir ci-dessus) ; aucun n’est supprimé automatiquement.

## Limites

- Tout ce qui entre dans la VM peut être envoyé au fournisseur du modèle.
- Le relais et la virtualisation de macOS forment la frontière : une faille de l'un ou de l'autre la percerait.
- Un fichier de clé en 0600 reste lisible par tout programme du même compte, donc par un DSH lancé hors micro-VM. Pour une clé à réserver à cette route, utiliser le Trousseau.
- Le Trousseau protège la clé au repos. Après confirmation, elle est dans la mémoire du processus de la mission : un programme du même compte capable de l'inspecter, ou de modifier les fichiers de Reprise, pourrait la prendre.
- Pas de suite de conversation, d'interface, de dépôt privé ni d'appel par `reprise_delegate`.
- Pas de plafond de disque : une mission peut remplir le volume du Mac par sa copie de travail.
