# Mémoire locale expérimentale : contrat v1

> **Portée.** Ce contrat ne couvre que le registre chiffré `memory.enc`. La mémoire commune aux harness (`memory.sqlite`, outils `reprise_memory_*`, décision opérateur 20/12, D07) est décrite dans [ARCHITECTURE](ARCHITECTURE.md).

Ce module est une API locale pour les futurs composants Reprise. Il **n’active pas d’orchestrateur**, n’expose ni interface MCP ni outils au modèle, ne lance aucune inférence et n’effectue aucune action distante. Il ne constitue pas une authentification : un futur adaptateur doit déterminer l’identité et les droits du client indépendamment des arguments proposés par un modèle.

## Décision #324 (30/11/2026) : mémoire recentrée sur Reprise

La mémoire de Reprise sert **Reprise lui-même**. Elle n'est plus une mémoire partagée entre harness. Trois mémoires distinctes :

1. **État opérationnel** : délégations, quotas, sessions, projets, gh-work, routing_events. Ces registres font foi et restent déterministes. Le modèle local (AFM) les reçoit sous forme de résumé compact, en tant qu'aiguilleur. Le budget du résumé est fixé à **2000 tokens au plus** sur un contexte de 8192 (valeur validée par l'opérateur le 30/11, à implémenter en L3).
2. **Connaissance pour le modèle local** : un index reconstructible (recherche hybride, #314) construit à partir des issues, checkpoints, docs et registres. Ce n'est pas une seconde source de vérité.
3. **Faits privés approuvés par l'opérateur** : ils restent dans ce registre chiffré (`memory.enc`), réduit à cet usage. Les propositions, y compris vocales, sont approuvées par empreinte dans la future fiche projet (L2). Une proposition expire au bout de **14 jours** (valeur validée le 30/11, à implémenter en L2).

**Règle de confidentialité** (corrigée le 30/11/2026 : Siri AI repose sur AFM 3, pas sur Gemini) : la mémoire privée est traitée par le modèle Apple : AFM on-device, ou **Private Cloud Compute (PCC)**, autorisé sans intervention humaine par décision de l'opérateur du 01/12/2026, qui annule la restriction du 30/11. PCC est **considéré comme sûr**, au même titre que le modèle local. Par préférence d'autonomie, le modèle local reste le défaut, et PCC est utilisé quand la tâche le justifie (qualité, contexte long). Elle n'est transmise à aucun autre traitement distant (fournisseurs tiers, Siri avec extension tierce). PCC est désormais servi par `fm serve` (`fm_serve.py`, #600/#602, tenu par Terminal.app). **Note 20/12 (D07)** : la décision opérateur D07 (`OPERATOR-DECISIONS.md`) réactive la mémoire partagée inter-harness via la base alimentée par le compactage (révise le retrait du 30/11) ; c'est livré, dans `memory.sqlite`.

**Lot L1 (retrait)** :
- Le connecteur `reprise-memory` n'est plus proposé ni installé par `harness_integration` et `claude_integration`. Les options `--memory-access`, `--memory-project-id` et `--memory-scope-id` sont supprimées.
- Le serveur `reprise_memory_mcp.py` et son adaptateur `reprise_memory_adapter.py` sont retirés du dépôt et du bundle. Aucun composant de Reprise ne les appelait : le Pilote Apple passe directement par `MemoryService`.
- Les brouillons de faits et de checkpoints du volet Apple Pilot sont retirés.
- Restent disponibles : le stockage `orchestrator_memory.py`, `MemoryService`, les commandes d'inspection (`memory-inspect`, `memory-scope-list`), le rappel #151 (`coordinator_recall.py`) et la vérification d'une opération en lecture seule.
- **Aucune donnée n'est supprimée** : un `memory.enc` existant reste lisible.

**Migration des installations existantes.** `memory_integration.py` ne sert plus qu'à reconnaître l'entrée et le manifeste écrits par les versions antérieures.
- Une installation qui contient encore le connecteur apparaît comme une dérive : `memory_connector_legacy` dans `*-integration-inspect`, et un refus de `*-integration-verify` (« refaire le plan puis l'apply »).
- Le plan suivant porte `retired_memory_connector`, puis retire l'entrée gérée et les clés `memory` et `memory_entry_sha256` du manifeste. Rien n'est retiré hors du couple plan/apply.
- Une entrée `reprise-memory` personnalisée ou non gérée reste refusée sans écrasement : l'opérateur la retire lui-même.
- L'adoption (`harness-integration-reconcile-*`) est refusée tant que le connecteur hérité est actif.
- Une ancienne release sous `integration-releases/` garde sa copie du serveur tant qu'une configuration la cite. Une entrée non encore retirée continue donc de fonctionner jusqu'au prochain apply.

**Constat du 30/11** (revue de l'expert UI, #324, non revérifié par ce lot) : aucun `memory.enc` en production ; seul `memory.lock` existe, daté du 3/11. Le retrait ne concerne donc aucune donnée réelle connue.

## Portée et données

L’appelant choisit explicitement un UUID de projet existant dans `projects.sqlite`. Le registre est contrôlé dans un sous-processus distinct, puis lu par SQLite en mode lecture seule sur son chemin réel, sans constructeur de registre, `chmod` ni migration. Cette séparation évite que la fermeture des descripteurs de vérification ne libère les verrous SQLite du processus appelant ; les formats WAL et la présence d’un journal de récupération sont refusés pour éviter une lecture ambiguë. Une validation de schéma détecte notamment les bases incomplètes. Le dossier d’état privé est supposé fiable vis-à-vis des processus du même compte : les contrôles d’identité avant/après ne constituent pas une protection atomique contre un remplacement malveillant entre les contrôles. Chaque opération exige ce UUID ; les requêtes sur les faits et checkpoints le filtrent toujours. Pour les checkpoints, l’hôte crée un `work_id` UUID distinct de tout identifiant natif. L’API vérifie sa forme, pas la propriété ou l’existence d’un travail dans un autre service. Le projet identifié n’est pas en soi une autorisation d’accès ; ne pas exposer cette API sans contrôle d’accès par l’hôte.

Un fait comporte un UUID, un texte, une révision, deux dates locales de stockage et une provenance déclarée (`kind`, `reference`, `producer`, `observed_at` et éventuellement `sha256`). Les champs de provenance et l’empreinte sont **déclaratifs**, non vérifiés. La lecture présente toujours le statut `asserted` ; aucun statut `verified` ne peut être créé en v1. Les faits sont des données, jamais des instructions ou autorisations. La mise à jour remplace texte et provenance en exigeant la révision courante ; la suppression exige aussi cette révision.

Un checkpoint immuable, associé à un projet et à un `work_id`, comporte un numéro de version, une copie des faits choisis et de leurs provenances à cet instant, des décisions, contraintes, prochaine action, effets incertains et provenance déclarée. Il ne réconcilie pas les reçus et ne vérifie aucun effet externe. Le prochain numéro exige le numéro précédent attendu, ou zéro pour la première version. La suppression d’un fait ne supprime pas sa copie dans un checkpoint antérieur : celle-ci est conservée pour la reprise. Aucun transcript brut n’est collecté automatiquement. Une prochaine couche devra définir comment sélectionner, vérifier et éventuellement supprimer des checkpoints.

## Protection de l'initialisation des registres (#158)

Une première écriture de mémoire crée et synchronise le marqueur privé vide
`orchestrator-memory.noindex/initialized` **avant** de publier `memory.enc`.
Le marqueur est lu sous le même verrou que le snapshot. Si le marqueur
existe mais que `memory.enc` manque, la lecture et l'écriture refusent toute
réinitialisation silencieuse. Un échec entre la publication du marqueur
et la première publication du snapshot peut exiger une récupération
manuelle : ne jamais supprimer le marqueur pour contourner ce refus.

Un snapshot historique chiffré qui ne possède pas le marqueur reste
lisible, mais les mutations sont bloquées jusqu'à son adoption
**explicitement décidée par l'opérateur**. Après quiescence des clients,
l'opérateur utilise `registry_adopt.py --state <état privé absolu>
--registry memory --confirm-existing-registry`. La commande charge
l'ancien snapshot, vérifie la version, les tables et l'intégrité SQLite,
puis synchronise le marqueur sans réécrire ni migrer le chiffré. Une
installation historique ne doit pas déployer ce changement sans prévoir
cette étape avant ses nouvelles écritures. L'adoption est idempotente.

Ce marqueur ne détecte pas la suppression simultanée de lui-même et du
snapshot, le rejeu d'un ancien snapshot authentifié, ni un processus
hostile du même utilisateur. La publication sur cette branche ne
constitue ni test de durabilité en conditions réelles ni autorisation
de déployer sans validation par l'agent local.

## Accès et cohérence

- `Memory(state_directory)` exige un dossier d’état existant, privé, appartenant à l’utilisateur local, et un registre de projets existant. Elle crée le sous-dossier privé de stockage à la première construction.
- Opérations de faits : `create_fact`, `get_fact`, `list_facts`, `update_fact`, `delete_fact`. Opérations de checkpoints : `create_checkpoint`, `get_checkpoint`, `list_checkpoints`. Les lectures sont paginées ; les entrées et le stockage sont bornés.
- Chaque mutation exige un `operation_id` UUID fourni et conservé par l’appelant. Sa première exécution enregistre résultat et empreinte de la demande chiffrés. Un rejeu identique retrouve le même résultat seulement après nouvelle synchronisation du répertoire mémoire ; la consultation du reçu exige la même synchronisation. Un échec reste incertain. La réutilisation du même identifiant dans le même projet avec d’autres paramètres échoue. Après résultat incertain, rejouer **avec le même identifiant et la même demande**, jamais en créer un autre avant réconciliation. La suppression et les conflits de révision obéissent aux mêmes règles.
- Les connexions SQLite emploient aussi `temp_store=MEMORY` pour les opérations temporaires. Les mutations synchronisent le dossier d’état parent avant d’admettre une écriture, même après un précédent échec, et chargent SQLite en mémoire sous un verrou interprocessus local borné à cinq secondes, puis sérialisent et chiffrent avant écriture dans un fichier privé temporaire, `fsync` et remplacement atomique. Aucun verrou n’est conservé pendant une inférence ou un appel réseau : l’API n’en exécute pas. Une erreur après remplacement peut signaler une opération déjà enregistrée ; la réconciliation par `operation_id` reste nécessaire. Ces mesures supposent que le dossier d’état préexistant est lui-même durable et ne garantissent pas le comportement d’une panne matérielle au-delà de `fsync` et du système de fichiers macOS.
- L’état est sous `orchestrator-memory.noindex/memory.enc` et est chiffré avec `Vault` et le purpose authentifié `orchestrator-memory-v1`. Il faut un binaire `Vault` construit avec ce purpose. Le stockage doit rester distinct des helpers et ne doit pas entrer dans le payload de l’application. La consultation d’une mémoire absente n’appelle pas le coffre et ne crée pas de fichier chiffré. Pour une première écriture, le `Vault` existant peut créer sans interaction une clé Trousseau absente si le système le permet ; une indisponibilité du coffre ne crée pas de base en clair ni ne déclenche d’autorisation interactive. Aucun essai sur le Trousseau utilisateur n’a été effectué. L’API ne remplace pas les règles de sauvegarde ou de protection du Mac.
- Le stockage chiffré est rejeté en cas de corruption ou de version inconnue, sans réinitialisation automatique. La migration v1 vers v2 exige la procédure explicite décrite ci-dessous. Les requêtes n’établissent pas la fraîcheur des sources ou la validité des autorisations lors d’une reprise.

La suppression est **logique** ; aucune garantie d’effacement physique des snapshots APFS, sauvegardes, copies précédentes ou des faits déjà intégrés à un checkpoint n’est avancée. Conservation sans purge automatique. Il n’y a ni recherche sémantique, ni sélection automatique de souvenirs, ni gestion d’un catalogue de skills, ni contrôle de cycle ou de budget dans ce lot.

## Preuves et limites de validation

`python3 -m unittest discover -s reprise/tests -p 'test_orchestrator_memory.py' -v` utilise un faux coffre, jamais le trousseau utilisateur. Les essais couvrent isolation des projets, conflits et rejeu, écriture concurrente, snapshots, provenance, erreur du coffre, corruption, échec de remplacement et arrêt brutal autour du remplacement. Le faux coffre sert uniquement à tester le protocole d’appel et ne prouve pas la cryptographie ; le chiffrement réel et la disponibilité du Trousseau restent à vérifier dans un environnement de test approprié.

## Connecteur MCP inter-harness — retiré (#324)

De novembre au 30/11/2026, `reprise_memory_mcp.py` exposait cette mémoire aux harness (DSH, Claude Desktop) par un connecteur stdio `reprise-memory`. Ce connecteur offrait la recherche, la lecture et, avec `--allow-write`, la capture, la correction, la suppression et les checkpoints. Il était installé par `harness_integration` et `claude_integration`. Ce partage a été abandonné par la décision #324 : le serveur, son adaptateur et les options d'installation ont été retirés (voir plus haut pour la migration). L'historique de ce frontend reste dans Git.

Les règles de provenance qu'il appliquait restent valables pour le service :
- `source` est déclarative et non vérifiée ;
- `recorded_by` est injecté par l'hôte (`trust=local_host_profile`) et refusé s'il vient du client ;
- la suppression ne porte que sur le fait courant ;
- les checkpoints gardent leurs copies historiques.

Pour un fait trop volumineux, `MemoryService` renvoie `item_too_large` avec `retrieval=get_fact_chunk`, c'est-à-dire l'opération du service, et non plus un outil MCP.

L'[évaluation historique de Claude-Mem](../../archive/docs-20261220/docs/integrations/CLAUDE-MEM-EVALUATION.md) est archivée (caduc depuis #324).

## Extension explicite des scopes — schéma v2

Le noyau accepte les schémas v1 et v2. Les lectures et l'initialisation normale
ne migrent jamais implicitement le stockage.
La méthode administrative hôte `Memory.migrate_scopes_v2()` réalise seule cette
transition, sous le verrou du stockage. Elle conserve les clés de namespace projet,
identifiants, révisions, signatures et reçus d'opérations, ainsi que les payloads
historiques. Les noms internes de colonnes `project_id` désignent désormais aussi
la clé du namespace dans les tables v2 ; ils ne confèrent aucune autorité.

Si un fichier v1 existe, ses octets chiffrés sont conservés dans le fichier privé
`memory.v1-backup.enc`, synchronisé avant le remplacement atomique du stockage.
Une sauvegarde existante différente bloque la migration plutôt que de l'écraser.
Un état neuf peut être migré explicitement sans inventer de sauvegarde ; une base
v1 vide est également persistée en v2. Aucune clé Trousseau ni purpose de chiffrement
supplémentaire n'est introduit. La sauvegarde contient des données historiques
potentiellement supprimées depuis ; sa présence ne constitue pas une purge.

Les releases ne comprenant que v1 refusent le schéma v2. Revenir à une telle
release exige un arrêt coordonné des accès et une procédure de restauration
explicite. Restaurer la sauvegarde v1 après des écritures v2 perdrait ces écritures ;
ce n'est donc pas un rollback transparent. Après un échec incertain, inspecter le
stockage et les reçus avant toute nouvelle action.

`Memory.register_scope` est une API administrative locale, qui n'est exposée à aucun modèle.
Elle enregistre explicitement un espace `user` associé à un UUID de sujet déclaré
par l'hôte, un espace `project` associé à un projet du registre, ou un espace `work`
associé à un projet et un UUID de travail déclarés par l'hôte. L'association travail
est une déclaration hôte, pas une preuve d'existence dans un service externe.
L'enregistrement est idempotent et les projets sans historique restent enregistrables.
Aucun espace utilisateur global, identité de compte ou héritage entre scopes n'est
créé automatiquement.

`ScopedMemory` lie un service à un seul scope existant, choisi par l'hôte (Pilote Apple, rappel #151). Un scope `project` ou `work` reste attaché à son projet, et la sélection `work` fixe aussi le `work_id`. Les arguments d'une requête ne permettent jamais de changer de scope. Avant #324, les installateurs DSH et Claude pouvaient transmettre ce choix au connecteur par `--memory-scope-id`. Cette option est retirée, et les anciens manifestes n'ont plus d'effet que dans la détection de dérive. La sélection multi-scopes et l'injection automatique de souvenirs ne sont pas disponibles.

La recherche, la correction, la suppression et les reçus sont isolés par namespace.
Les faits lus via un service lié portent les métadonnées de scope et conservent
`source` déclarative, `status=asserted` et l'attribution hôte. La création de checkpoint
est refusée pour un scope utilisateur ou un autre travail avant toute réservation
d'intention ; un refus déterministe ne devient pas une mutation indéterminée.
Les checkpoints conservent les copies historiques après correction ou suppression
du fait courant. Aucun effacement physique des fichiers, reçus, snapshots ou
sauvegardes n'est promis.

Ces bindings sont une limite d'autorité entre clients locaux coopératifs. Ils ne
constituent pas une authentification des produits ou des processus du même UID :
un processus ayant les mêmes droits sur les configurations, le stockage et le
coffre peut invoquer les API administratives. Le sujet utilisateur, le travail et
le profil d'hôte demeurent déclarés localement. Aucun transport distant authentifié
ni protection contre un processus hostile du même compte n'est ajouté.

### Frontend administratif explicite

Les commandes locales `memory-inspect`, `memory-migration-plan`,
`memory-migration-apply`, `memory-scope-plan`, `memory-scope-apply` et
`memory-scope-list` exposent l'administration hôte sans ajouter d'outil au modèle.
Elles exigent un chemin d'état absolu canonique, existant, privé et appartenant
à l'utilisateur. Les fichiers symboliques, partagés par liens physiques ou non
privés sont refusés. Le registre existant doit être en mode rollback, sans journal
actif ; aucun projet n'est créé par ces commandes.

L'inspection, la liste et les plans lisent les fichiers via des descripteurs privés,
déchiffrent uniquement en mémoire si nécessaire et désérialisent SQLite en mémoire.
Ils ne construisent pas `Memory`, ne créent ni répertoire, ni verrou, ni stockage,
et ne demandent aucune autorisation interactive au coffre. Leurs sorties ordinaires
ne comprennent aucun texte de fait ; les identités de projets/scopes restent des
métadonnées privées à protéger lors du partage d'un plan.

Un plan comporte les identités et empreintes du registre, du stockage, de la
sauvegarde éventuelle et des répertoires, ainsi que la version du schéma et la
sélection administrative explicite. Son empreinte détecte une modification ;
elle n'est ni une signature ni une authentification. L'application recalcule le
plan, puis revalide ses préconditions sous l'unique verrou natif du stockage avant
de transmettre la base à la mutation. Une création de scope exige v2 et une
association projet valide ; elle ne migre jamais implicitement. Un plan périmé
est refusé avant admission. Un échec pendant une mutation peut laisser un effet
enregistré et est annoncé `indeterminate`, sans rejeu automatique.

Les applications administratives contrôlent d'abord l'accès non interactif à une
clé existante et le recontrôlent avant chiffrement ; elles n'appellent jamais
`authorize`. Une absence de clé ne déclenche donc pas volontairement sa création.
Comme les autres API locales, ces contrôles ne protègent pas contre un processus
hostile du même UID qui changerait le Trousseau ou les fichiers simultanément.
Aucune commande d'administration ne recharge un client, n'installe une intégration,
n'injecte de souvenir ou ne lance d'inférence. Les indicateurs de chargement client
et d'échange restent inconnus après une simple inspection.

## Copies de faits approuvées pour une analyse native

La GUI peut rechercher littéralement les faits du projet sélectionné et proposer
une copie bornée pour une analyse native. La sélection, l’aperçu et l’approbation
sont des actions humaines distinctes. Le contrat détaillé est dans
[APPLE-PILOT-CONTRACT.md](APPLE-PILOT-CONTRACT.md), section rappel explicitement
approuvé. Cette fonction ne crée pas de scope implicite, n’écrit pas de souvenir
et n’ajoute aucun outil de recherche au modèle.

La relecture des révisions avant copie détecte les modifications déjà visibles
au contrôle ; elle n’est pas une transaction commune mémoire/Jobs. La copie
historique datée et versionnée peut précéder une modification ou suppression du
fait courant. La suppression reste limitée au fait courant : elle ne purge pas
les snapshots, requêtes et reçus déjà approuvés. Cette conservation est affichée
avant confirmation, et aucun verrou n’est gardé pendant le modèle.

### Socle interne du rappel qualifié (#151)

`Memory.recall_scopes(project_id, work_id)` résout en lecture seule le namespace
projet historique et l'éventuel scope du travail courant. Une base v1 ou un scope
travail absent est signalé sans migration ni création. Une association contradictoire,
un doublon de scope travail ou une collision avec un UUID de projet est refusé.
Cette résolution n'est pas une autorisation : le service doit valider le contexte
hôte avant son utilisation.

`coordinator_recall.read_scoped_snapshot` et `validate_v2` sont **raccordés** au
service du Pilote Apple : opérations `job_memory_search`, `job_memory_fact`,
`job_memory_preview_v2` et `job_memory_attach_v2` (`apple_pilot_service.py`,
lignes 119-122 pour la liste des champs et 411-454 pour le traitement), ainsi qu'au `recallPanel` de la GUI. La
mention antérieure « socle non raccordé » était fausse (constat #324 du 30/11). Le snapshot
`reprise-memory-selection-v2` conserve les clés racines `schema`, `project_id`,
`work_id`, `facts`. Chaque fait conserve les champs v1 et ajoute `scope`, copie
du descripteur `{id, kind, subject_id, project_id, work_id}`. Seuls le projet
sélectionné et l'unique scope du travail courant sont admissibles ; aucun scope
utilisateur ou héritage implicite n'est autorisé. La sélection porte des références
`{scope_id, fact_id}`, triées par ce couple, sans doublon. Deux faits portant le
même UUID dans deux namespaces restent distincts. Les limites cumulées restent
huit faits et 12 Kio. La validation historique ne relit jamais les scopes vivants.

Le lecteur, validateur et parcours d'approbation v1 restent inchangés ; le lecteur
v2 ne les remplace pas implicitement. `attach_scoped` revalide la copie avant
mutation et conserve les références qualifiées dans l'identité d'approbation.
Un rejeu déjà accepté retrouve sa copie historique sans relire la mémoire ; un
même identifiant avec une autre identité est refusé. Le CAS de révision Jobs
reste applicable aux approbations concurrentes.

Le SHA-256 du snapshot v2 participe au consentement et au manifeste comme celui
de v1. Le format `preparation-analysis-v4-recall` reste exclusivement associé au
snapshot v1 ; `preparation-analysis-v5-scoped-recall` exige v2. Un helper qui
n'annonce pas v5 est refusé avant réservation d'une tentative. Le payload contient
la copie approuvée exacte ; sa reconstruction ne recherche pas de faits vivants.
Le helper valide le contexte et les scopes de v2 avant de sérialiser les souvenirs
comme données non fiables, sans leur conférer d'autorité. La liaison service/GUI existe ;
le parcours opérateur complet reste à confirmer en conditions réelles (Trousseau et AFM réels).
