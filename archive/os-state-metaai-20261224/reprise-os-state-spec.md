# Extension `reprise.os_state/1` : état système sans contenu

Version : 0.1
Date : 2026-12-24
Schémas : `reprise.os_state/1`, `reprise.os_mapping/1`, intégration dans `reprise.state/2`

## 1. Principe

L'état système décrit les effets des arbres de processus des harness pendant une fenêtre d'agrégation de 1, 10 ou 60 secondes. Il ne contient ni chemin, ni argument, ni environnement, ni répertoire courant, ni adresse, ni nom d'hôte, ni pid, ni uid. Uniquement des classes, des masques de classes, des compteurs en tranches, des ratios et des booléens.

Périmètre version 1 : `harness_tree`, `responsible_tree` ou `user_session`. Le périmètre `whole_system` n'existe pas dans le schéma. Les événements hors périmètre sont comptés en tranche dans `quality.dropped_by_scope_bucket`, sans classe ni détail.

Intégration : `reprise.state/2` reprend les trente traits de `reprise.state/1` et ajoute un champ `os`, soit un objet `reprise.os_state/1`, soit `null` quand le capteur est absent ou mort. L'ablation avec et sans traits système se fait donc sur le même journal, en masquant `os`.

## 2. Capteurs et leurs angles morts

- Endpoint Security via `eslogger` ou un client natif : processus, fichiers, mémoire exécutable, IPC locale, persistance, TCC, Gatekeeper, XProtect, sudo. NOTIFY seulement via `eslogger`.
- Endpoint Security ne voit pas les connexions TCP ou UDP et ne voit pas le DNS. Le réseau exige une autre source : échantillonnage de processus, extension réseau, ou journal unifié. `sensor.network_source` déclare la source, et si elle vaut `none`, tous les champs réseau doivent être `null`. Le validateur l'impose. Même règle pour les ressources sans `libproc` et pour les groupes Endpoint Security sans source.
- Les demandes d'autorisation TCC à l'écran ne sont pas l'événement `tcc_modify`, qui rapporte le changement de permission. Prédire l'invite et prédire le changement sont deux cibles différentes ; la version 1 ne journalise que le changement.

## 3. Groupes de traits

| Groupe | Contenu |
|---|---|
| `sensor` | Sources déclarées, ratio d'événements perdus, écart d'horloge suspecté |
| `tree` | Descendants, profondeur, détachés, orphelins, présence d'interpréteur, de shell, d'outil réseau, d'outil de build |
| `exec` | `exec`, `fork`, `exit` et leurs classes, non signés, nouveaux binaires, scripts, masque de classes d'exécutables, pire statut de signature, version changée |
| `files` | Lectures, écritures, créations, renommages, suppressions, métadonnées, quarantaine retirée, ouvertures sensibles, écritures exécutables, masques de zones lues et écrites |
| `ipc` | Sockets Unix, signaux, `proc_check`, `get_task`, suspension et reprise |
| `memory` | `mmap` et `mprotect` exécutables, signature invalidée |
| `network` | Connexions, volumes entrants et sortants, DNS, masques de classes de destination et de port, ou `null` |
| `resources` | CPU, mémoire, entrées-sorties, gel suspecté, ou `null` |
| `system` | TCC, persistance, Gatekeeper, XProtect, sudo, profils, autorisations, montages, IOKit |
| `quality` | Manquant, confiance, événements bruts vus, rejetés par périmètre ou par contre-pression, événements inconnus |

Tranches de comptage 0 à 5 : 0, 1, 2 à 5, 6 à 20, 21 à 100, plus de 100 par fenêtre. L'encodeur normalise par la durée de fenêtre. Tranches d'octets 0 à 5 : 0, moins de 10 Ko, 10 Ko à 1 Mo, 1 à 10 Mo, 10 à 100 Mo, plus de 100 Mo.

Masques :

- Zones, 8 bits : espace de travail, configuration personnelle, zone d'identifiants, profil de navigateur, système, temporaire, volume externe, inconnu. Sensible égale zone d'identifiants ou profil de navigateur.
- Classes d'exécutables, 10 bits : système Apple, application signée, outil de développement, shell, interpréteur, outil réseau, outil de build, outil de versionnement, binaire non signé, script.
- Destinations, 5 bits : boucle locale, réseau local, public, fournisseur connu, inconnu.
- Ports, 5 bits : web, DNS, SSH, base de données, autre.
- Services TCC, 7 bits : accessibilité, écran, microphone, caméra, accès complet au disque, automatisation, autre.

## 4. Correspondance des événements

Le registre `reprise-os-event-mapping.json` est la source unique. Chaque événement Endpoint Security y a une disposition : `subscribe`, `exclude`, `drop_by_design` ou `drop_by_scope`, une classe journalisable, la liste des extractions autorisées et la liste des suppressions. Exemples :

| Événement | Classe journalisable | Extrait | Supprimé |
|---|---|---|---|
| `exec` | `exec` | statut de signature, classe de binaire, tranche du nombre d'arguments, version changée | chemin, arguments, environnement, répertoire courant, pid |
| `open` | `files.open` | mode d'accès, classe de zone | chemin, descripteur |
| `rename` | `files.rename` | zone source, zone destination | chemins, noms |
| `deleteextattr` | `files.quarantine_removed` | zone, attribut de quarantaine ou non | chemin, nom d'attribut |
| `mmap`, `mprotect` | `memory` | classe de protection | adresse, taille brute |
| `get_task`, `proc_check` | `ipc` | relation à la cible | pid |
| `btm_launch_item_add` | `system.persistence_add` | type d'élément, géré ou non | chemin, nom, uid |
| `tcc_modify` | `system.tcc_modify` | classe de service, accord ou révocation | identité, chemin d'application |
| `sudo` | `system.sudo` | succès ou échec | commande, arguments, utilisateur |
| `lookup`, `access`, `readdir`, `getextattr` | aucune | rien | tout, non souscrits en version 1 |
| `close`, `chdir` | aucune | comptage seul | chemin, répertoire courant |
| connexions et ouvertures de session | aucune | comptage de rejet par périmètre | utilisateur, adresse source |

Un événement absent du registre est inconnu : rejeté, compté dans `quality.unknown_event_bucket`, jamais journalisé en brut. C'est ce qui rend les ajouts d'Apple après mise à jour visibles sans les laisser fuir.

## 5. Règles de rédaction à la source

1. **Le brut ne quitte pas l'aide privilégiée.** L'aide lit la sortie d'`eslogger`, classe, agrège, puis ne transmet à Reprise que des agrégats classés. Aucune ligne brute sur disque, dans les journaux ou dans OpenTelemetry.
2. **Classification locale des chemins.** Les racines d'espaces de travail enregistrées et les règles de zones produisent une classe de zone. Aucun hachage de chemin : un hachage de chemin se casse par dictionnaire. Même règle pour les destinations réseau : classe seulement, ni adresse, ni nom, ni hachage.
3. **Binaires.** Classe, statut de signature et version changée. Le hachage d'exécutable qui sert à détecter un nouveau binaire reste local et à clé, jamais journalisé.
4. **Identifiants éphémères.** Pid, uid et descripteurs vivent en mémoire le temps de reconstruire l'arbre, durée de vie fenêtre plus 60 secondes. Le journal ne connaît que les identifiants de tâche et de tentative.
5. **Ordre des zones.** Zone d'identifiants et profil de navigateur d'abord, puis espace de travail enregistré, configuration personnelle, temporaire, volume externe, système, inconnu. Un chemin qui est à la fois dans l'espace de travail et sensible est sensible.
6. **Contre-pression.** Si le débit dépasse le seuil, on rejette d'abord `open` et `close`, jamais `exec`, persistance ou TCC. Les rejets et le ratio de perte sont journalisés, et `state_confidence` baisse en conséquence. Une perte silencieuse est interdite.
7. **Rétention.** Les agrégats vivent dans la trajectoire. Les tuples classés intermédiaires vivent en anneau mémoire de 10 minutes au maximum, non persistés par défaut.
8. **Privilège minimal.** Aide root signée, aucun réseau, chemin d'`eslogger` épinglé, accès complet au disque accordé à l'aide responsable, IPC vers Reprise avec vérification du jeton d'audit. Si l'aide meurt, `os` devient `null`, le manquant monte, la tâche continue : échec fermé côté vie privée, échec ouvert côté tâche.

## 6. Prédiction et score système

Cibles binaires indépendantes à horizon déclaré, par exemple 60 secondes : `child_exec`, `sensitive_open`, `egress`, `stall`, `exit`, `persistence`, `tcc_change`. Ce ne sont pas des classes exclusives, leurs probabilités ne somment pas à 1. Score : Brier moyen sur les cibles observables. Si la source réseau est absente, `egress` est inobservable et sort du score, il n'est pas compté comme faux.

Dans la surprise globale, la composante système remplace une partie des poids : issue 0,30, phase 0,20, système 0,20, preuve 0,10, espace de travail 0,10, quota 0,10, sous `reprise.surprise/2`. Les candidates d'action système, `warn`, `ask_human`, `suspend_tree`, `kill_tree`, sont journalisées en ombre seulement. Aucune n'est exécutée en version 1, et `block_exec` ou `block_open` n'existent pas sans client AUTH entitled.

## 7. Fichiers et test

- `reprise-os-state.schema.json` : schéma de l'objet `os`.
- `reprise-os-event-mapping.json` : registre de correspondance des événements.
- `reprise-os-state.example.json` : état de décision, état de complétion, prédiction et score.
- `reprise-os-state-validate.py` : validateur bibliothèque standard.

Test : `python3 reprise-os-state-validate.py reprise-os-state.example.json reprise-os-event-mapping.json`

Le validateur rejette les noms de champs de contenu, borne les masques, impose la cohérence source et champs, recalcule le Brier système, et vérifie le registre : aucun doublon, tout événement souscrit a une classe, aucune extraction interdite.
