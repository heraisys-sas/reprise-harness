# Installation autonome et intégrations maintenables

Décision du 21 octobre 2026. **D1 partiellement implémenté ; premier prototype D2 livré ; installation autonome non validée**. Ce contrat complète le [service bidirectionnel](HARNESS-SUPERVISION-ARCHITECTURE.md) ; il ne change ni les autorisations d’inférence ni les politiques de reprise/quota.

## Objectif et périmètre

Installer Reprise sur un compte macOS vierge, sans clone Git, Swift ni Python fourni par l’utilisateur, puis rendre les outils Reprise accessibles dans un profil DeepSeek Harness depuis l’application. Le harness cible est déjà installé et son authentification reste native. L’installation des harness eux-mêmes est un chantier séparé.

L’écran « Intégrations » doit permettre de détecter, choisir, installer, vérifier, réparer, mettre à jour et désinstaller les intégrations. Commencer par un parcours complet Harness avant de généraliser aux autres clients. Les outils exposés correspondent aux capacités choisies et permissions nécessaires ; une installation n’autorise pas leur utilisation automatique.

## État de départ vérifié

- `native-install` compile dans le dépôt et lance, avec `--open`, en transmettant le chemin du dépôt et le Python de l’environnement.
- `install-expertise.py` installe le pont MCP et la skill dans un profil Harness, avec sauvegarde et détection de contenu identique ; les chemins du pont et de son état dépendent du clone.
- `install-quick-entry.py` prépare le LaunchAgent de Quick Apply, sans activation implicite ; son helper doit actuellement rester dans le dépôt.

Ces scripts sont des briques existantes, pas encore un installateur autonome transactionnel.

## Usage inter-harness depuis Codex et les autres clients

Exigence utilisateur du 21/10 : une intégration installée doit rendre les outils Reprise découvrables et fournir des consignes adaptées au harness pour les employer efficacement et économiquement. Codex doit pouvoir solliciter un autre harness via le même service ; la disponibilité des outils propres à Desktop ne conditionne pas ce parcours. Cette exigence ne signifie pas que tous les adaptateurs soient déjà opérationnels.

Reprise installe/configure son pont MCP et, selon les mécanismes supportés du client, une skill ou des instructions ciblées et versionnées. Il ne modifie ni le binaire Codex ni les fichiers internes du plugin Desktop. Préserver les instructions et permissions utilisateur ; activation et autorisation restent distinctes. Vérifier sur un profil neuf la découverte effective des outils et la disponibilité des consignes, puis séparer cet examen sans inférence d’un échange supervisé.

Les consignes doivent enseigner : découverte des backends/capacités réellement disponibles ; tâche bornée et critères de réussite ; entrées minimales et chemins autorisés ; identité persistante, lignée et récupération d’un résultat avant tout nouvel envoi. Réutiliser une session utile et envoyer les seuls changements, sans supposer un cache partagé entre modèles ou fournisseurs. Pas de délégation systématique lorsque le traitement local déterministe suffit, ni cascade automatique d’experts.

Le choix doit chercher le coût total de la tâche validée : capacité et qualité requises, coût connu, contexte transféré, latence et probabilité de reprise. Ces éléments restent des observations ou heuristiques tant qu’ils ne sont pas mesurés ; ne pas annoncer un routage optimal. Escalade pour difficulté concrète ou échec borné, revue indépendante quand utile, contrôle des doublons/cycles et respect des budgets utilisateur. Les modèles ne sont pas figés dans le contrat ; disponibilité et facturation sont vérifiées au moment du choix. Quota inconnu reste inconnu ; aucun repli payant à l'usage implicite (plans `included` utilisables automatiquement, #310). Pour une reprise, enregistrer l’échéance au refus et tenter à cette échéance sans exiger une nouvelle mesure préalable ; voir [le contrat actualisé](HARNESS-ROLES-CONTRACT.md).

Acceptation à ajouter au parcours D2/D3 : sur profil Codex neuf et autorisé, outils Reprise et consignes installables/réparables/retirables ; découverte sans inférence ; test supervisé d’une délégation vers un backend validé puis récupération de son résultat sans double exécution. Une admission Quick Apply seule ne valide pas ce test. Les adaptateurs non validés restent signalés comme tels.

## Paquet et données

Le paquet contient les helpers versionnés et un runtime Python maîtrisé. Le mécanisme de packaging reste à choisir par prototype, en vérifiant architectures/macOS supportés, dépendances, licences et taille. Aucun composant installé ne dépend du chemin du clone ni d’un interpréteur de développement.

Les données durables vont dans `~/Library/Application Support/Reprise/`, séparées du bundle ; les journaux dans `~/Library/Logs/Reprise/`. Les emplacements exacts des sockets, profils et services sont inventoriés et stabilisés par l’adaptateur, sans déplacer arbitrairement une ressource appartenant au harness. Choisir un chemin d’exécution stable pour les clients et LaunchAgents ; un déplacement ou remplacement du bundle ne doit pas laisser de référence morte.

L’import des états existants est explicite, sauvegardé et vérifié : conserver identités, résultats non réclamés et barrières de tentatives incertaines. Prévoir compatibilité app/helpers/schémas SQLite, sauvegarde cohérente (y compris WAL) et récupération après mise à jour interrompue. Ne pas proposer de rétrogradation d’un binaire sur un schéma incompatible ; restauration seulement avec compatibilité vérifiée et sans effacer des travaux nouveaux.

### Clones d'app (ReChatGPT/ReClaude)

Les clones à identité propre et version gelée sont des artefacts gérés du même
moule (inspect/plan/apply/verify) décrits dans
[APP-CLONES-CONTRACT](APP-CLONES-CONTRACT.md) et opérés via le
[runbook APP-CLONES](../runbooks/APP-CLONES.md) (CLI `app_clones.py`, manifeste
`~/Library/Application Support/Reprise/app-clones.json`). Ils vivent dans
`~/Applications`, ne dépendent d’aucun chemin de clone dans le paquet (le
holder résout la copie au démarrage), et leur branchement comme composant
natif `managed_update` accompagne la release v0.1.20. L’originale
`/Applications` reste l’app à mettre à jour normalement ; le clone est gelé et
se rafraîchit par re-clone/patch documenté.

## Contrat commun des adaptateurs

| Opération | Garantie |
|---|---|
| `inspect` | Lecture seule ; version, profils, mécanismes supportés, preuves et inconnus ; aucun secret collecté |
| `plan` | Modifications exactes, préconditions, empreintes des entrées, versions et autorisations nécessaires |
| `apply` | Revalidation avant écriture, sauvegarde, étapes journalisées et récupération d’un échec partiel |
| `verify` | Résultats distincts pour configuration, chargement, découverte et échange ; versions effectivement observées |
| `remove` | Retrait des seuls éléments gérés par Reprise ; données durables conservées par défaut |

Chaque plan cible explicitement le harness, son profil et son projet autorisé. Les mutations passent par les mécanismes supportés vérifiés pour la version du client ; une capacité inconnue reste inconnue. Revalidation, verrou coopératif et remplacement atomique réduisent les conflits ; ils ne garantissent pas l’exclusion d’un client non coopératif. Tout conflit détecté suspend l’opération plutôt que d’écraser une personnalisation.

Un manifeste local versionné inventorie les fichiers/blocs gérés, leurs empreintes, sauvegardes, versions et étapes. Une seconde installation identique est sans effet. Réparation et désinstallation comparent aussi l’état courant : un contenu personnalisé depuis l’installation exige réconciliation, jamais suppression aveugle. Plusieurs profils utilisent le même contrat et conservent des périmètres explicites.

L’activation d’un service est une action identifiée du plan ; ne pas interrompre une session active ni redémarrer un harness silencieusement. Aucun credential n’est copié entre clients. Permissions macOS demandées au besoin et avec une explication ciblée. Les diagnostics exportables sont expurgés.

## Niveaux de vérification

1. Configuration écrite et syntaxiquement valide.
2. Intégration chargée par le client cible (un redémarrage nécessaire est affiché).
3. Outils et versions réellement découverts, sans inférence.
4. Échange de bout en bout borné, lancé explicitement, avec résultat durable vérifié.

Un socket accessible ne prouve pas la découverte des outils ni la réception d’un résultat. Le niveau 4 peut consommer le quota du compte : aucune inférence implicite ni repli payant à l'usage. Pour Claude Desktop, Quick Apply reste un déclencheur ; seul `submit_result` vaut retour pour un job MCP Reprise. Work/Cowork reste une capacité distincte à démontrer.

## Lots et critères d’acceptation

- [ ] **D1 — paquet autonome** : runtime/helpers embarqués, chemins stables, données séparées et import sauvegardé ; lancer la copie distribuable sans clone ni outils de développement.
- [ ] **D2 — première intégration Harness** : exposer le parcours `inspect → plan → apply → verify → remove` depuis Reprise, puis réparation/mise à jour ; outils limités aux capacités sélectionnées.
- [ ] **D3 — validation sur compte macOS vierge** : harness préinstallé ; installation répétée sans effet, profils isolés, configuration personnalisée préservée, conflit détecté, échec partiel récupérable, mise à jour interrompue réconciliable, résultats/identités conservés après retrait et réinstallation. Vérifier réellement les niveaux 1–3 puis un échange supervisé de niveau 4.
- [ ] **D4 — autres clients et distribution** : ajouter les adaptateurs selon interfaces supportées et preuves ; préparer signature, notarisation, installation Gatekeeper et procédure de mise à jour/restauration testée avant diffusion publique.

Le chantier peut avancer indépendamment de l’observation des quotas Claude. Il ne remplace pas la priorité fonctionnelle de l’aller-retour Claude Desktop ; l’installateur ne doit pas présenter le parcours autonome comme déjà validé.

## Suivi et preuves

[Issue de suivi #6](https://github.com/heraisys-sas/reprise-harness/issues/6).

La roadmap porte l’ordre/priorité ; ce contrat porte les garanties ; l’issue GitHub porte l’avancement et les preuves. Les PR/commits référencent l’issue. Ne cocher un critère qu’avec une validation enregistrée, en distinguant tests simulés, compte vierge et distribution réelle. Une issue par incrément seulement lorsqu’il devient actionnable ; pas de duplication de toute cette spécification.

### Premier incrément D1 — 21/10

`native-install` embarque maintenant une liste explicite de helpers/assets dans `Contents/Resources/helpers`, avec manifeste de version et empreintes. Sans arguments de développement, l’application cherche ce payload ; Vault/Embedding sont résolus dans `Contents/MacOS`. Le CLI déplacé utilise `Application Support/Reprise/state` et le daemon Quick Apply un sous-dossier séparé. Le lancement `native-install --open` conserve explicitement le mode développement et son état historique. Aucun état utilisateur n’est copié dans le paquet.

Une garde refuse un état vierge lorsqu’un dossier historique voisin du bundle contient des bases SQLite. Cette détection est locale : un bundle déplacé loin du clone ne peut pas découvrir tout ancien état. Pour éviter un registre vierge silencieux, toute première initialisation embarquée sans état cible existant est aussi refusée ; seules une sélection explicite `REPRISE_STATE` ou une création neuve volontaire `REPRISE_ALLOW_NEW_STATE=1` permettent le prototype. **Cet état décrit le premier incrément ; l’import hors ligne explicite est ajouté ci-dessous.** L’installation de production reste non validée. Aucun registre réel déplacé ou modifié par ce lot.

Deux tests sur copies temporaires couvrent payload déplacé, CLI sans chemin source, état hors bundle, garde historique, chemins binaires et remplacement des ressources obsolètes. Compilation `sh reprise/native-install` sans lancement réussie ; suite complète avec accès aux sockets : **299 tests, OK, 1 ignoré** (avertissement SQLite non fermé préexistant). En sandbox restreinte : 6 échecs et 8 erreurs dus aux permissions des sockets, 3 ignorés. `git diff --check` réussi. Le runtime reste externe (`external-python-required` dans le manifeste) : ni autonomie Python, architectures/macOS distribuables, licences du futur runtime ni compte vierge ne sont validés. Aucun téléchargement ni nouvelle dépendance. Le redémarrage groupé est explicitement indisponible dans ce prototype embarqué ; installation des services/clients, export des sources et chemins d’exécution stables restent à adapter. D1 reste décoché.

### Deuxième incrément D1 — import hors ligne et initialisation explicite

Les commandes suivantes fonctionnent avant toute ouverture du registre courant, y compris depuis les helpers déplacés :

```sh
python3 /chemin/helpers/reprise state-init --target "/chemin/nouvel-etat"
python3 /chemin/helpers/reprise state-import --source "/chemin/ancien-etat" --target "/chemin/nouvel-etat" --source-stopped
```

`state-init` crée un manifeste `.reprise-state.json` reconnu par le lancement embarqué, sans base ni activation de service. Une cible existante est refusée, même vide. Le chemin par défaut embarqué est `~/Library/Application Support/Reprise/state` ; les flags de chemin ne servent qu'à surcharger les emplacements standards (décision opérateur 20/12). L’état historique du développement reste inchangé. `REPRISE_STATE` demeure une sélection explicite, et l’ancienne variable de prototype reste compatible.

`state-import` exige que l’opérateur ait arrêté tous les écrivains de la source ; la commande ne les arrête pas. Elle vérifie une copie privée par empreintes, puis utilise SQLite `backup()` et `integrity_check` sur cette copie, WAL compris. Elle vérifie de nouveau la source avant publication. Aucun schéma n’est migré, aucune identité n’est régénérée, aucun statut n’est réarmé, aucun acquittement n’est ajouté. Les versions SQLite `user_version` non nulles sont refusées : aucune compatibilité future ou rétrogradation n’est présumée. Les schémas historiques sans version sont conservés tels quels ; leur compatibilité fonctionnelle relève encore des helpers correspondants.

Une sauvegarde indépendante `CIBLE.backup-UUID` vérifiée est conservée à côté de la cible avant publication par renommage. Son manifeste contient empreintes, identifiant d’opération et chemin de sauvegarde, sans contenu des résultats. Fichiers et répertoires sont synchronisés avant publication. Un échec avant sauvegarde laisse la cible absente ; un échec ensuite conserve la sauvegarde complète. Une nouvelle tentative utilise une nouvelle cible, sans écrasement. La restauration automatique et la fusion sont exclues : ne pas effacer des travaux nouveaux en recopiant une sauvegarde. Les fichiers temporaires d’un processus tué peuvent rester sous `.reprise-import-*` ; ils ne valent pas état installé. Seuls la cible publiée et son manifeste `ready` signalent la fin de l’opération.

L’import couvre exactement le dossier sélectionné, récursivement : `state`, `quick-state` voisin et dossiers UX arbitraires nécessitent chacun une sélection explicite. Les liens symboliques et types spéciaux inconnus sont refusés ; sockets, verrous, PID et journaux SQLite auxiliaires ne sont pas publiés. Les autres fichiers réguliers sont privés et conservés, sans réécriture de leurs chemins internes. L’identité persistante Quick Apply est retrouvée depuis ses reçus historiques puis conservée dans `quick_identity` ; plusieurs identités contradictoires bloquent l’ouverture plutôt que rendre des tentatives invisibles.

La cohérence entre plusieurs bases exige l’arrêt effectif des écrivains : l’attestation et la détection par empreintes ne constituent pas un verrou contre un autre processus. Ne pas publier simultanément vers la même cible ; le remplacement atomique ne fournit pas d’exclusion contre un acteur non coopératif. Aucun état réel n’a été importé pendant le développement. Le runtime Python embarqué, l’interface graphique d’installation et la validation sur compte macOS vierge restent à livrer ; D1 reste décoché.

Validation de cet incrément : **317 tests, OK, 1 ignoré**, dont 17 tests d’import/initialisation sur copies temporaires et 3 tests du payload déplaçable. `py_compile`, `git diff --check` et `sh reprise/native-install` hors sandbox réussis, sans `--open`. Les avertissements de ressources non fermées dans les anciennes fixtures restent présents. Ruff/Gitleaks absents, aucun scan de ces outils revendiqué. Aucun redémarrage, aucune migration de données réelles.

### Troisième incrément D1 — runtime Python ARM64

Le prototype embarque maintenant CPython 3.13.16 (python-build-standalone 20261020) via une archive locale officielle épinglée par SHA256. `native-install --runtime-archive FILE` vérifie, extrait et teste le runtime avant de l’intégrer ; aucun téléchargement implicite. Le lancement embarqué utilise exclusivement ce runtime, sans repli système, avec environnement Python assaini. Provenance, empreintes et notices tierces sont conservées. Les rebuilds refusent un runtime modifié et un remplacement interrompu sans archive explicite. Détails, commande de build et limites : [RUNTIME-PACKAGING.md](../runbooks/RUNTIME-PACKAGING.md).

Le runtime est ARM64 seulement ; Intel, universal, compte macOS vierge, parcours graphique d’initialisation et chemins stables d’intégrations restent non validés. L’application n’a pas été lancée. D1 reste décoché : ce prototype n’établit ni distribution complète ni mise à jour transactionnelle/signée du bundle.

Preuves du troisième incrément : **330 tests OK, 2 ignorés** avec CPython embarqué ; **13 tests ciblés OK** avec archive réelle, dont déplacement, initialisation temporaire, altération et reprise après échec de publication. Compilation sans lancement réussie. Aucun service ni état réel modifié.

### Prérequis Apple — Foundation Models

Recensement complet des prérequis (système, build, Apple Intelligence, isolation, GitHub, harness) : [PREREQUISITES.md](../runbooks/PREREQUISITES.md).

Le prototype fixe désormais **macOS 26.0 minimum** dans les six binaires Swift et `LSMinimumSystemVersion`, au lieu d’hériter du minimum du poste de compilation (27.0 auparavant). Le contrôle de build accepte un **SDK macOS 26+**, mais le code compile désormais avec le **SDK 27** (#509). `native-manifest.json` enregistre pour chaque binaire minimum effectif Mach-O, SDK observé et empreinte ; une incohérence bloque la construction. Ce minimum déclaré ne remplace pas une validation sur machine macOS 26.

Reprise utilise directement le framework Swift `FoundationModels` via `FoundationExplain`, **pas le SDK Python `apple_fm_sdk`**. Le Python embarqué ne fournit ni ce framework ni le modèle Apple. Le modèle demeure une ressource système : disponibilité conditionnée par l’appareil, l’activation d’Apple Intelligence et un modèle prêt. La synthèse générative est facultative ; supervision, registres et diagnostics déterministes ne dépendent pas de sa disponibilité. `Embedding` utilise séparément `NaturalLanguage` ; aucun modèle Apple n’est copié dans le bundle.

`Contents/MacOS/FoundationExplain --status` produit un diagnostic JSON sans lire de faits ni lancer de génération. Il distingue `device_not_eligible`, `apple_intelligence_not_enabled`, `model_not_ready` et motif futur inconnu. Ces motifs sont également renvoyés par la synthèse et affichés dans l’interface ; une erreur du helper conserve un résultat indisponible structuré. Pas de téléchargement, activation ou repli cloud automatique.

Source d’API : [Apple — disponibilité de SystemLanguageModel](https://developer.apple.com/documentation/foundationmodels/systemlanguagemodel/availability-swift.enum/unavailablereason). SDK local observé 27.0 ; cible produite 26.0 pour Reprise, Embedding, FoundationExplain et Vault. L’ancien plancher 11.0 mentionné pour CPython concerne seulement ce runtime, pas Reprise.

Validation : **336 tests OK, 1 ignoré**, avec CPython embarqué, archive réelle et sonde FM opt-in. Les quatre minos Mach-O et le plist sont vérifiés à 26.0 ; SDK observé 27.0. Parse Swift séparé (app et helper), py_compile et diff-check réussis. Construction finale avec archive épinglée pour éliminer les caches créés par certains sous-processus de tests. Aucun lancement GUI ni génération FM ; macOS 26 réel et cas d’indisponibilité sur plusieurs appareils restent à confirmer.

### Quatrième incrément D1 — préparation graphique des états

Le bundle sans arguments de développement affiche maintenant une préparation exclusive avant la supervision. `state-status` détermine les chemins sélectionnés sans ouvrir de registre ; la fenêtre propose un import ou une création volontaire, puis une prévisualisation en lecture seule par `state-plan`. Le plan expose source, destination, sauvegarde `DESTINATION.backup-UUID` pour chaque import et empreinte des entrées. Les destinations de ce premier parcours restent les chemins stables sélectionnés par Reprise (`Application Support/Reprise/state` et `quick-state`, ou la variable explicite existante) ; elles ne sont pas éditables dans l’écran.

Le sélecteur de dossier cible l’état principal historique contenant `tasks.sqlite`. Un état Quick Apply voisin ou imbriqué est inclus explicitement dans les étapes présentées ; deux candidats sont refusés. Si aucun n’existe, le plan indique un dossier Quick neuf. Les états UX arbitraires hors de l’arbre sélectionné ne sont pas recherchés ni déplacés : leur import CLI reste séparé. Un ancien état principal seul est conservé octet pour octet ; un plan de création peut préparer uniquement son dossier Quick manquant. Un état Quick déjà préparé puis disparu, devenu symbolique ou incompatible est un conflit, jamais une invitation à remettre ses barrières à zéro.

`state-apply` réutilise `state_install.initialize` et `import_state`. L’interface exige une création neuve volontaire lorsque nécessaire et l’attestation d’arrêt des écrivains ; cette déclaration n’est pas une preuve d’arrêt et Reprise n’arrête aucun service. L’empreinte source et la disposition des états Quick associés sont revalidées avant publication ; le schéma et l’intégrité SQLite/WAL le sont dans les copies privées du mécanisme existant. Toute destination existante conflictuelle est refusée, sans fusion ni suppression.

Un journal versionné privé `.reprise-setup-EMPREINTE.json`, écrit atomiquement avant la première étape, bloque l’accès normal tant que la préparation est incomplète. Un verrou coopératif évite deux préparations concurrentes via cette API ; les écrivains non coopératifs ne sont pas exclus. Chaque marqueur publié porte un `setup_id` lié au plan et au rôle. Une reprise reconnaît ces publications et ne les réimporte pas, même si une panne survient avant la clôture du journal. Les étapes restantes et leurs sources sont revérifiées. Les sauvegardes restent séparées et affichables ; aucune restauration automatique sur des travaux nouveaux. Si la source d’une étape manquante change ou disparaît, la reprise refuse et conserve tout pour réconciliation. Après échec ou délai, la fenêtre relit le statut et propose le plan conservé ; un processus dont l’arrêt n’est pas confirmé bloque une nouvelle opération.

La fenêtre affiche les refus, les chemins de sauvegarde et le résultat. Le bouton **Continuer** n’est disponible après opération que si le backend confirme les états prêts. Les commandes normales, actualisations, analyses et préférences de démarrage des services sont bloquées avant cet état ; la sortie de préparation ne rejoue pas les anciennes préférences de démarrage. Le mode développement explicite garde son comportement antérieur. Aucun registre métier n’est créé pendant le statut, la prévisualisation ou la simple ouverture de cette fenêtre ; la création des bases après préparation relève du fonctionnement normal explicitement ouvert par l’utilisateur.

Cet incrément est compilé et contrôlé par tests backend/payload sur copies temporaires ; l’interface n’a pas été lancée et son parcours visuel n’est donc pas déclaré validé. Compte macOS vierge, chemins stables des intégrations et distribution restent à démontrer. **D1 demeure incomplet ; D2 (outils MCP et consignes économiques Harness/Codex) est l’étape fonctionnelle suivante.**

Preuves du quatrième incrément : **356 tests OK, 1 ignoré**, dont **19 tests de préparation** et **4 tests de payload** ; suite exécutée avec une copie temporaire du CPython embarqué, archive réelle et sonde FM sans génération. Préservation SQLite/WAL, reçus/identités/incertitude Quick, panne entre étapes, panne avant clôture, sources modifiées, conflits et statut sans écriture couverts. Parse/typecheck Swift, compilation sans `--open`, py_compile et diff-check réussis. Avertissements de ressources non fermées préexistants ; aucun scan Ruff/Gitleaks (outils absents). Aucun lancement GUI, arrêt/redémarrage de service, inférence ou migration réelle.

### Premier incrément D2 — profil Harness géré

L’onglet **Intégrations** livre `inspect → plan → apply → verify → remove` pour un profil Harness existant et un projet explicite. Installation/réparation/mise à jour et retrait passent par sauvegarde, ownership et journal de reprise ; aucune personnalisation non gérée n’est écrasée. Le provider de skills est isolé au profil, avec les consignes économiques et les quatre contrats/documents nécessaires. La clarification concerne tous les modèles ; son protocole automatique cible reste non implémenté.

Le pont utilise une copie versionnée du payload/runtime hors du bundle et le registre Reprise déjà préparé. Une allowlist limite les outils réellement exposés : observations/reçus par défaut, délégation/follow-up seulement sur sélection explicite. Aucune activation ni inférence n’est autorisée par l’installation seule. Retrait sélectif conservant releases, sauvegardes et états ; anciens blocs non gérés à réconcilier manuellement. Détails et limites : [HARNESS-INTEGRATION.md](../integrations/harness/HARNESS-INTEGRATION.md).

La vérification distingue les empreintes de configuration, la sonde directe MCP et les trois niveaux client non observés : chargement, découverte par Harness, échange. Le bloc produit a été analysé par le js-yaml du Harness installé sur fixture ; le profil complet, ses surcharges et sa configuration active ne sont pas déclarés validés. Référence statique : Harness 0.2.1-rc.2. Aucun lancement d’application/client, redémarrage de service, profil réel modifié ni appel payant. D2 reste à confirmer dans le client et sur compte vierge ; Codex client sera une extension séparée.

Validation du premier incrément D2 : suite complète **379 tests OK, 1 ignoré**, avec copie temporaire du runtime, archive réelle et sonde FM sans génération ; **22 tests ciblés Harness** rejoués après les derniers ajustements du retour de reprise. Sonde MCP réelle après déplacement puis suppression du bundle source, état SQLite fixture inchangé. Idempotence, personnalisation, conflits, réparation, panne/reprise, fin de journal interrompue, retrait sélectif et isolation des profils couverts. Parse/typecheck Swift, compilation sans `--open`, py_compile et diff-check réussis. Avertissements de ressources non fermées préexistants ; aucun scan Ruff/Gitleaks (absents). Aucun profil réel, config Codex, service ou état réel modifié ; aucun client/application lancé ni inférence. Interface visuelle et compte vierge restent à valider.

## Planificateur de reprise installable et vérifiable

Exigence utilisateur du 22/10, issue #6 et correctif [#7](https://github.com/heraisys-sas/reprise-harness/issues/7) : le parcours d’installation doit couvrir tout le nécessaire à la reprise après quota, pas seulement les outils MCP. Depuis Reprise, proposer inspection, plan, installation, réparation, mise à jour et retrait du planificateur utilisateur, sans commande manuelle obligatoire. Un premier parcours graphique géré est maintenant implémenté, décrit dans [SCHEDULER-SERVICE.md](../runbooks/SCHEDULER-SERVICE.md) ; il est testé sur copies temporaires et launchctl simulé. Activation launchd réelle et tick du nouveau parcours ont depuis été vérifiés sur ce poste (voir SCHEDULER-SERVICE.md) ; parcours visuel et compte vierge restent à confirmer. Un crash de lecture de l’accessibilité est suivi en issue #8 ; la preuve du service ne clôt pas ce défaut graphique.

Montrer séparément : état préparé ; runtime/helpers installés et intègres ; configuration du service ; service effectivement chargé ; mode automatique actif ou volontairement en pause ; dernier tick, dernière erreur et travaux en attente. Un plist présent n’est pas un service chargé ; un service chargé peut être inactif entre deux passages. La disponibilité du quota et le résultat d’une reprise restent des preuves distinctes. Une absence de tick doit donner un diagnostic et une action de réparation explicites.

Le plan doit préciser le registre choisi, les chemins exécutables indépendants du clone/bundle mobile, l’intervalle, les fichiers et autorisations, les effets dès activation et la restauration possible. Réutiliser les releases versionnées ; après mise à jour, vérifier que le service utilise le release attendu plutôt qu’une ancienne copie. Sauvegarder les réglages précédents, refuser les conflits, ne pas remplacer silencieusement un service d’un autre propriétaire et ne pas arrêter codexd ou les chats actifs.

Activer les reprises après accord explicite, en respectant une pause existante. Après import/restauration, afficher clairement la pause conservée et proposer sa réactivation ; ne pas la masquer derrière une installation « réussie ». Ne pas remettre automatiquement en file une tentative consommée ou incertaine. Désinstaller uniquement le service Reprise et conserver registres/résultats.

Acceptation sur profil/compte d’essai : installation répétée sans effet, fichier absent/service non chargé/pause/runtime manquant/release périmé distingués, réparation depuis l’application, mise à jour et récupération après échec sans perte d’identité, retrait sélectif. Vérifier un tick avec registre temporaire sans travail exécutable, puis séparer l’essai fonctionnel de reprise autorisée. Aucun test ne doit activer les tâches réelles par défaut.


### IronClaw distant — transport explicite

Le payload embarque la configuration, la sonde SSH directe et un adaptateur expérimental submit/poll/reçus. Les fichiers de clé et d’URL privée sont référencés sur le poste, jamais copiés dans le bundle ou le dépôt. La configuration et la vérification sont disponibles dans Connexions ; elles ne créent aucun service ni tâche distante. Les commandes de soumission exigent une action distincte explicite et ne sont ni exposées automatiquement en MCP ni ajoutées au planificateur. Preuves et limites de retour/billing : [IRONCLAW-SSH.md](../integrations/ironclaw/IRONCLAW-SSH.md).

## Instructions d’agent distribuées

Le payload embarque `REPRISE-AGENTS.template.md`, profil optionnel réservé aux modèles choisis par l’opérateur pour leur spécialisation en orchestration (ex. ASI1). Sa distribution ne vaut pas activation pour tous les agents. L’installation Harness gérée le copie à côté de `skills/reprise-delegation/SKILL.md`, le référence depuis la skill et le suit dans le manifeste (mise à jour, conflit de personnalisation et retrait sélectif). L’ancien installateur le copie aussi. Le payload embarque aussi `ASI1-ORCHESTRATOR.template.md`, complément orchestrateur ASI1 distribué et suivi de la même façon ; il ne se lit que quand le rôle coordinator est actif et que le moteur de la session est ASI1. Aucun `AGENTS.md`/`CLAUDE.md` personnel n’est écrasé. Pour les futurs harness, l’adaptateur devra exposer ces instructions par le mécanisme natif démontré (skill, plugin ou bloc fusionné avec ownership) et distinguer fichier distribué, instructions chargées et comportement observé. Les fournisseurs et budgets restent propres à l’installation.

Le plan Harness accepte `--agent-role standard|coordinator` (défaut `standard`) ; l’interface expose le même choix. Le rôle coordinateur est enregistré dans le plan et le manifeste et insère les instructions dans la skill gérée. Repasser au rôle standard retire cette activation sans modifier les instructions personnelles. L’absence du champ dans les anciennes installations signifie standard ; le rôle ne déduit ni ne change le modèle et n’expose aucun outil supplémentaire. La prise en compte par le contexte actif du client demeure non observée.

Le plan Harness accepte aussi `--asi1-effort` (interface : **Effort bas pour le mode asi1-orchestrator**). Cette option exige une route `asi-cloud/asi1` déjà déclarée ; elle installe le plugin profil sous `.reprise/plugins/`, insère une entrée marquée dans le preset `asi1-orchestrator` et n’insère les déclarations `reasoningEfforts`/`compat` que si elles manquent, avec blocs marqués et empreintes. Une déclaration préexistante n’est ni adoptée ni retirée. Le retrait enlève le plugin, l’entrée et les seuls blocs marqués intacts. Le modèle par défaut et les autres presets ne sont pas modifiés. Voir [HARNESS-INTEGRATION.md](../integrations/harness/HARNESS-INTEGRATION.md#effort-bas-du-mode-asi1-orchestrator-25-octobre-2026).

## Clients Codex CLI et Desktop — extension planifiée

Le déploiement Reprise doit aussi proposer son point d’entrée MCP au harness Codex demandeur : découverte, demandes Claude/autres harness, clarification, suivi et lecture/acquittement des retours, et futures recettes locales compatibles. Cibler explicitement host/CODEX_HOME, projet et profil d’autorisation ; préserver les serveurs existants et revalider la configuration avant publication. Ne pas confondre l’installation du client MCP avec le contrôle app-server ni avec une inférence Claude réussie. Vérifier tools/list côté pont puis découverte réelle côté client ; essai aller-retour distinct autorisé, sans credential partagé ni repli payant. La configuration partagée documentée pour les clients Codex d’un même host reste à vérifier sur l’installation cible. Statut : planifié, aucun client Codex installé par ce lot.

## Organisation et configuration des dépôts — 24/10

L’onglet « Dépôts » attendu par #57 (rouvert le 12/11 : la fonctionnalité n’est pas livrée, voir l’issue) doit guider la configuration du dépôt et appliquer un plan explicite lorsque les droits le permettent. Les rôles hyperviseur, référent technique principal et worker sont configurables selon [HARNESS-ROLES-CONTRACT.md](HARNESS-ROLES-CONTRACT.md). Même contrat pour nouvelles sessions sans boucle et archivage proposé ; aucune de ces capacités n’est annoncée installée par cette documentation.


## Remplacement explicite du seul bundle app sans sauvegarde

Le plan CLI de mise à jour accepte `--no-app-backup` uniquement pour `app`, sans
autre composant, profil, entrée Codex ou activation scheduler. Le comportement
historique avec sauvegarde reste le défaut et les anciens plans restent lisibles.
Cette option ne modifie aucun état/session ni configuration d’intégration.

Le bundle source et le stage sibling sont vérifiés intégralement. Le stage et ses
répertoires sont synchronisés avant qu’une intention durable autorise la première
suppression de l’ancienne app. Le reçu contient les empreintes de l’inventaire et
les chemins des anciens fichiers/répertoires, jamais leurs contenus. Cet inventaire
sert seulement à reconnaître une suppression partielle appartenant au même plan :
un fichier restant modifié ou un nouvel élément observé avant reprise bloque toute
suppression supplémentaire. La suppression itère exclusivement sur les chemins et
empreintes possédés du reçu ; les parents internes sont ouverts par descripteurs
sans suivre les liens symboliques, et les répertoires sont retirés uniquement par
`rmdir`, qui refuse un enfant inattendu. Un ajout concurrent peut donc laisser une
suppression partielle, mais n’est pas adopté comme fichier à détruire. La fenêtre
ultime entre contrôle et unlink reste soumise à l’exclusivité opérationnelle ; aucun
CAS contre un auteur non coopératif n’est promis. Les types spéciaux sont refusés.

L’ancien bundle est supprimé, sans copie ni renommage en sauvegarde. Une interruption
peut laisser la destination absente ou partielle, même durablement si le stage est
perdu ou altéré. Aucune restauration ni rollback n’est disponible. Le même reçu
permet de publier le stage vérifié après réconciliation ; une source de build
jetable n’est plus requise après l’intention de remplacement enregistrée. Une app
publiée puis modifiée n’est jamais réinstallée automatiquement par ce reçu.
L’inventaire des répertoires du nouveau bundle est également lié au plan : un
dossier vide ajouté au stage ou à la cible publiée est une divergence. Le reçu est
validé avant le raccourci reconnaissant une cible déjà conforme. Ce raccourci ne
supprime pas un stage survivant ; aucun nettoyage récursif implicite n’est autorisé.

L’updater, son runtime Python, son répertoire courant et ses chemins d’import doivent
être indépendants de la cible supprimée ; l’updater refuse les dépendances évidentes
situées dans celle-ci. Reprise est observé avant préparation, suppression et
publication ; s’il est ouvert, aucune fermeture ni arrêt forcé n’est tenté. Ces
observations et le verrou coopératif ne prouvent pas l’absence de tout écrivain
externe : tous les auteurs et relanceurs de la cible doivent rester arrêtés pendant
l’opération. Aucun CAS atomique contre un auteur non coopératif n’est promis.

La publication et les reçus sont synchronisés ; une reprise resynchronise leur état
survivant avant de le reconnaître. Le lancement reste une option distincte. Son
intention est enregistrée et synchronisée avant `open` ; une réponse perdue ou un
crash ne provoque jamais une seconde demande automatique de lancement. Un reçu et
une empreinte conforme prouvent l’état des fichiers, pas le chargement de la nouvelle
version ni le succès de son initialisation. Les sauvegardes d’autres opérations
restent intactes ; un reçu sans sauvegarde ne peut en réclamer au nettoyage.
