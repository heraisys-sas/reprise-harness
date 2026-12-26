# Administrer explicitement les scopes mémoire


> **Note 20/12 (décision opérateur D07)** : la réactivation de la mémoire partagée inter-harness via la base alimentée par le compactage a été décidée le 20/12/2026 (`docs/decisions/OPERATOR-DECISIONS.md`) et livrée dans `memory.sqlite` ([ARCHITECTURE](../contracts/ARCHITECTURE.md)). Ce runbook ne concerne que l'ancien registre chiffré.
> **Décision #324 (30/11/2026).** La mémoire de Reprise sert Reprise lui-même et n'est plus partagée entre harness. Le connecteur `reprise-memory` et son serveur MCP sont retirés des installations gérées, sans suppression de données. Les commandes de lecture de ce runbook (`memory-inspect`, `memory-scope-list`) restent la manière d'inspecter un registre existant. Constat de la revue du 30/11 : aucun `memory.enc` en production, seul `memory.lock` (3/11) existe. Les faits privés approuvés par l'opérateur seront gérés dans la fiche projet (lot L2). Ils sont traités par le modèle Apple, sur l'appareil ou sur Private Cloud Compute (autorisé sans intervention humaine depuis la décision du 01/12/2026), et jamais par un autre traitement distant. Voir [ORCHESTRATOR-MEMORY-CONTRACT](../contracts/ORCHESTRATOR-MEMORY-CONTRACT.md).

Ces commandes administrent le stockage local choisi par l'opérateur. Elles ne
configurent aucun harness. Utiliser un état existant privé et son chemin absolu
canonique : un alias symbolique est refusé. Les plans et listes contiennent des
métadonnées privées ; conserver leurs fichiers hors dépôt dans un dossier `0700`.

Le frontend est `reprise/reprise`. Les commandes ci-dessous sont des syntaxes,
avec des chemins et UUID à remplacer par les valeurs réelles de l'installation.
La clé du coffre doit déjà être accessible sans interaction pour une application.
Les commandes n'autorisent pas le Trousseau et ne lancent aucune inférence.

## Adopter les registres historiques avant d'écrire (#158)

Après livraison du correctif, si `memory.enc` ou `jobs.enc` existe
déjà sans marqueur `initialized`, le registre reste lisible mais
refuse les mutations. Rendre les clients concernés quiescents,
inspecter les fichiers existants sans les modifier, puis exécuter
depuis le runtime et les modules du bundle validé :

```sh
python3 reprise/registry_adopt.py --state /absolute/private/state --registry memory --confirm-existing-registry
python3 reprise/registry_adopt.py --state /absolute/private/state --registry jobs --confirm-existing-registry
```

Chaque commande porte sur un registre distinct. L'adoption vérifie et
déchiffre l'ancien snapshot sous verrou, synchronise le marqueur
`initialized`, mais ne réécrit ni ne restaure les données. Une réponse
`refused` exige une inspection ; elle ne justifie jamais la suppression
d'un marqueur ou d'un snapshot. Lors d'un premier démarrage, aucun
appel d'adoption n'est nécessaire. Un snapshot absent après création
du marqueur exige une procédure de récupération séparée.

Cette adoption n'est pas une migration v1 vers v2 des scopes mémoire
et ne remplace aucune étape de cette procédure.

## Inspecter et préparer la migration

```sh
reprise/reprise memory-inspect --state /absolute/private/state
reprise/reprise memory-migration-plan --state /absolute/private/state > /absolute/private/plans/migration.json
```

Inspecter le plan : état, version, empreintes, identité des fichiers et avertissement
de rollback. Le plan ne crée ni stockage, ni répertoire, ni verrou. S'il existe des
clients mémoire actifs, coordonner leur arrêt avant migration ; le frontend ne les
arrête pas. Une release v1 refuse le stockage v2.

Appliquer seulement le plan retenu :

```sh
reprise/reprise memory-migration-apply < /absolute/private/plans/migration.json
```

Une réussite annonce `effect=recorded`, le résultat de migration et le nom de la
sauvegarde chiffrée lorsqu'un fichier v1 existait. Un état neuf ne reçoit pas de
fausse sauvegarde. Le stockage v1, ses identifiants et reçus sont conservés lors
de la migration ; la sauvegarde n'est pas une garantie d'effacement des anciennes données.

Un refus de plan périmé impose une nouvelle inspection et un nouveau plan ; ne
modifier aucun champ pour contourner le refus. Un résultat `indeterminate` exige
d'inspecter stockage, version et sauvegarde avant toute reprise. Aucun échec ne
prouve qu'une mutation n'a pas eu lieu. Ne restaurer aucune sauvegarde par défaut.

## Enregistrer un scope

La migration doit être terminée. Les projets existent déjà dans le registre.
Le sujet utilisateur et le travail sont des UUID explicitement choisis par l'hôte ;
ils n'authentifient aucun compte ni aucun service de travail externe.

```sh
reprise/reprise memory-scope-plan --state /absolute/private/state --kind user --subject-id SUBJECT-UUID > /absolute/private/plans/scope.json
reprise/reprise memory-scope-plan --state /absolute/private/state --kind project --project-id PROJECT-UUID > /absolute/private/plans/scope.json
reprise/reprise memory-scope-plan --state /absolute/private/state --kind work --project-id PROJECT-UUID --work-id WORK-UUID > /absolute/private/plans/scope.json
```

Choisir une seule de ces commandes, examiner son plan puis appliquer :

```sh
reprise/reprise memory-scope-apply < /absolute/private/plans/scope.json
reprise/reprise memory-scope-list --state /absolute/private/state
```

Le résultat fournit `scope_id`. L'enregistrement est idempotent, mais un plan
périmé reste refusé : produire un nouveau plan après une autre mutation. Enregistrer
un scope ne donne aucun droit à un client. Depuis #324, aucun installateur ne
transmet plus de scope à un harness. Le scope sert au service local de Reprise
(Pilote Apple, rappel #151).

## Restauration et conservation

La sauvegarde `memory.v1-backup.enc` est chiffrée. Revenir à une release v1 exige
une procédure coordonnée distincte ; restaurer cette sauvegarde après des écritures
v2 perdrait ces écritures. Les scopes et reçus v2 ne sont pas rétroconvertis par ce
frontend. Il n'existe ni commande de purge physique ni garantie d'effacement des
snapshots, sauvegardes ou contenus déjà remis à un client.

Le module `memory_admin.py` et ce runbook figurent dans le payload vérifié
(`package_helpers.py`). Leur présence dans le checkout ne prouve pas leur
distribution dans une release installée : vérifier le manifeste de la release.
