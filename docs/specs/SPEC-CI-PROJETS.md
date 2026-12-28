# Spécification : CI des projets via MCP (#431)

Statut : **validée** : instantané APFS avec repli `git archive`, instantané partagé par les lots avec `isolated` en option, ordre instantané → lots → onglet CI (décision opérateur 11/12, #431, https://github.com/heraisys-sas/reprise-harness/issues/431).
Sources : besoin et options dans l'issue #431 ; revue de conception ASI1 du 11/12 dans le premier commentaire de #431 ; contrat existant dans [VERIFY-CONTRACT](../contracts/VERIFY-CONTRACT.md).

## 1. Objectif

Reprise exécute le « ci_test » de chaque projet enregistré à la place des harness, et leur rend un verdict fiable par MCP (décision opérateur 11/12, #431). L'opérateur voit ces verdicts dans l'onglet « CI » de la fiche projet.

Le verdict est réussi quand trois conditions sont réunies :
- **identité exacte** : le `tree_hash` du verdict décrit l'arbre réellement testé ;
- **aucune pollution** : le worktree du harness n'est jamais écrit par une vérification ;
- **parallélisme** : un projet peut découper sa suite en N lots, sans que Reprise importe son code.

Utilisateurs :
- les harness, par l'outil MCP `reprise_verify` et `wait_result` ;
- l'opérateur, par l'onglet CI et la CLI `reprise verify`.

## 2. Ce qui change, et ce qui ne change pas

| Sujet | Aujourd'hui | Proposé |
|---|---|---|
| Lieu d'exécution | Le worktree lui-même | Un **instantané** du worktree dans `rv-*` (TMPDIR de la sandbox) |
| `tree_hash` et sélection targeted | Calculés sur la source avant l'exécution (course possible) | Calculés **sur l'instantané**, qui est l'état testé |
| Écritures des tests | Dans le worktree | Dans l'instantané, supprimé après le verdict |
| Parallélisme | Aucun pour les projets tiers | Champ `shards` ; la commande reçoit `--shard i/N` et `--durations <fichier>` |
| Verdict MCP | Inchangé | Ajouts : `snapshot` (`apfs_clone` ou `git_archive`) et `shards` |
| Commande | Déclarée au registre, jamais fournie par un modèle | **Inchangé** |
| Sandbox | `sandbox-exec`, réseau loopback, HOME jetable | **Inchangé** ; écriture permise dans l'instantané seulement |

## 3. Instantané (décision opérateur 11/12, #431)

1. **Clone APFS** du worktree, `.git` compris, dans `rv-<clé>/tree`, avec `clonefile(2)` (équivalent de `cp -c -R`) : copie sur écriture, quasi gratuite.
2. **Retrait des caches déclarés** du clone. Le champ `snapshot.exclude` liste par exemple `["**/__pycache__", ".pytest_cache"]`. Chacun doit être ignoré par Git, sinon la configuration est refusée : c'est ce qui garde l'égalité `tree_hash = HEAD^{tree}` après `reprise_issue_save` (revue ASI1, point 2).
3. **`tree_hash`, `merge_base` et la sélection targeted sont calculés sur le clone**, avec un index temporaire, comme aujourd'hui sur la source. Le cache se consulte ensuite avec ce hash. En cas de hit, le clone est supprimé et le verdict en cache est rendu.
4. **Exécution dans le clone**, sous la sandbox actuelle. `allow_read` couvre toujours `git_common`, car le `.git` du worktree lié pointe hors du clone (revue ASI1, point 3).
5. **Suppression** du clone après le verdict ; le journal reste dans `logs/` comme aujourd'hui.

**Repli `git_archive`** : il s'applique si `clonefile` échoue (`EXDEV`, `EOPNOTSUPP`, volume non APFS).
- On exporte par `git archive` l'arbre calculé avec l'index temporaire. C'est le mécanisme déjà utilisé par `_base_failures`, et il n'écrit aucun objet dans le dépôt partagé (revue ASI1, point 4).
- Cet export ne contient pas les dépendances ignorées (venv, node_modules). **Amendement du lot 1** : le projet déclare dans `snapshot.deps` les dossiers ignorés indispensables, par exemple `[".venv"]`. Si l'un d'eux manque à l'export, le verdict est `error: snapshot_without_deps`. Un projet sans `deps` s'exécute normalement. `snapshot.prepare` est abandonné : sous la sandbox (réseau refusé), une préparation ne pourrait rien installer, et le repli Linux de la CI échouerait toujours (choix d'agent, à valider).
- Le mode d'instantané est **toujours nommé** dans le verdict. Le repli n'est jamais silencieux.

**Options écartées** (issue #431) :
- `git worktree add` et `commit-tree` écrivent des objets dans le dépôt partagé ;
- l'instantané de volume APFS exige root ou un entitlement ;
- le conteneur ou la VM est trop lourd en v1 ;
- l'overlay n'existe pas sur macOS ;
- `git stash create` écrit des objets.

## 4. Lots parallèles (décision opérateur 11/12, #431)

- Le registre accepte `shards: {"count": N, "argv_suffix": ["--shard", "{i}/{n}", "--durations", "{durations}"]}`, avec N entre 2 et 16.
- Reprise lance N processus **dans le même instantané** : un seul clone, et les tests ne doivent pas se gêner. Si le projet ne peut pas le garantir, il déclare `"isolated": true`, et Reprise fait alors un clone par lot.
- `{durations}` est un fichier JSON en lecture seule, `{"module": secondes}`, tiré de `verify_observations`. Le **projet** équilibre lui-même ses lots. Reprise n'importe jamais le code du projet pour le découper (revue ASI1, Q3).
- Le verdict est l'union des lots. Il est rouge si un lot est rouge ou a dépassé son délai, et chaque lot est nommé dans `shards[]`.
- `ci_test.py` (reprise-harness) devient le premier client : il accepte déjà la partition pondérée, et l'on ajoute `--shard i/N`.

## 5. Vue pour les harness et pour l'opérateur

- **MCP** : la réponse de `reprise_verify` et de `wait_result` reste compatible. Elle gagne `snapshot`, `shards` (état et durée de chaque lot) et `log` (chemin du journal).
- **CLI** : `reprise verify` affiche les mêmes ajouts.
- **Onglet « CI »** de la fiche projet (#411 L5, `CIView`) :
  - dernier verdict par worktree, avec l'heure, la durée, le mode d'instantané et les lots ;
  - bouton « Relancer » (targeted ou full) ;
  - lien vers le journal.

  Chaque terme a son explication courte pour un informaticien débutant (objectif UI du 11/12).

## 6. Commandes

```
reprise project-verify-set --project-id <id> --config '<json>'   # déclarer full, targeted, snapshot, shards
reprise verify --project-root <racine> --level targeted|full     # voie opérateur (inchangée)
python3 -B <scratchpad>/run-skip.py reprise/tests python3 test_resume,test_quota_state   # suite de Reprise
python3 -m unittest discover -s tools/tests -q
```

## 7. Structure

- `reprise/reprise_verify.py` : instantané (`snapshot_clone`, `snapshot_archive`), plan calculé sur l'instantané, lots, verdict.
- `reprise/tests/test_reprise_verify_snapshot.py` (prévu) : clone, repli, exclusions, identité, non-écriture de la source.
- `reprise/tests/test_reprise_verify_shards.py` (prévu) : union des verdicts, délai d'un lot, fichier de durées.
- `reprise/swift/ProjectsUI.swift` : `CIView` enrichi.
- `docs/contracts/VERIFY-CONTRACT.md` : contrat mis à jour, chaque règle sourcée.

## 8. Tests et critères d'acceptation

| Critère | Test |
|---|---|
| La source n'est jamais écrite | Empreinte (mtime et contenu) de la source avant et après une exécution qui écrit des fichiers |
| Identité exacte | Une écriture dans la source pendant l'exécution ne change pas le `tree_hash` du verdict, qui reste celui du clone |
| Le cache ne ment pas | Un hit n'a lieu que sur le hash du clone ; une source modifiée entre deux appels produit un nouveau hash |
| Repli nommé | `clonefile` simulé en échec (`EXDEV`) donne `snapshot: git_archive` ; sans `prepare` ni dépendances, `snapshot_without_deps` |
| Exclusions sûres | Un cache déclaré mais non ignoré par Git fait refuser la configuration |
| Lots | 3 lots dont un rouge donnent un verdict rouge qui nomme le lot ; un délai dépassé est nommé `timeout` |
| Compatibilité | Les tests actuels de `test_reprise_verify` passent sans modification de leurs attentes |
| Mesure | Durée d'un clone APFS de reprise-harness relevée et notée dans la PR (aucun seuil inventé) |

## 9. Limites

- **Toujours** : commande issue du registre ; sandbox inchangée ; mode d'instantané nommé ; aucun nouvel essai automatique.
- **Demander d'abord** :
  - tout élargissement de la sandbox (réseau, écriture hors `rv-*`) ;
  - toute nouvelle dépendance ;
  - un conteneur ou une VM.
- **Jamais** :
  - écrire dans le worktree source ou dans le dépôt partagé (objets Git) ;
  - importer le code d'un projet pour le découper ;
  - exécuter une commande fournie par un modèle.

## 10. Plan par lots (décision opérateur 11/12, #431)

1. **Lot 1, instantané** : clone APFS, exclusions, plan calculé sur le clone, exécution dans le clone, repli `git_archive` et `prepare`, `snapshot` dans le verdict. Contrat mis à jour. Critère : lignes 1 à 5 et 7 du tableau 8.
2. **Lot 2, lots parallèles** : `shards`, fichier de durées, union des verdicts ; `ci_test.py --shard`. Critère : ligne 6.
3. **Lot 3, vue** : enrichissement de `CIView` (verdict par worktree, mode, lots, relance, journal) et de la sortie CLI. Critère : captures du banc, puis essai dans l'app installée par l'opérateur.

Chaque lot fait l'objet de sa propre PR vers `dev`, avec la suite parallèle et `tools/tests`.

## 11. Décisions

Les trois questions ont été tranchées par l'opérateur le 11/12 en faveur des recommandations : clone APFS avec repli `git archive`, instantané partagé avec `isolated` en option, et l'ordre instantané → lots → onglet CI (décision opérateur 11/12, #431).
