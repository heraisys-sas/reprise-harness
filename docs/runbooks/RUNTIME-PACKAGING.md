# Prototype du runtime Python embarqué

Incrément D1 de l’issue #6, 21 octobre 2026. Le lancement embarqué utilise exclusivement `Contents/Resources/runtime/bin/python3`. Le mode développement avec chemin source/interpréteur explicites reste disponible. L’installation autonome complète et la distribution publique ne sont pas validées.

## Construction reproductible à partir d’une archive épinglée

`python-runtime.lock.json` épingle CPython **3.13.16**, release python-build-standalone **20261020**, cible **aarch64-apple-darwin**. Seul ARM64 est accepté pour ce prototype ; Intel et universal ne sont pas validés. Le plancher du runtime indiqué par les métadonnées amont est macOS 11.0 : l’application Swift impose explicitement macOS 26.0 et un SDK de build 26+. Ce minimum n’est pas encore validé sur une machine macOS 26.

L’archive officielle `install_only` est fournie explicitement au build. Aucun téléchargement au lancement ni dans `native-install` :

```sh
curl -fL 'https://github.com/astral-sh/python-build-standalone/releases/download/20261020/cpython-3.13.16%2B20261020-aarch64-apple-darwin-install_only.tar.gz' -o /private/tmp/reprise-python.tar.gz
sh reprise/native-install --runtime-archive /private/tmp/reprise-python.tar.gz
```

Le build exige encore Python >= 3.11 et Swift sur le poste développeur ; le lancement du bundle construit utilise son propre Python. Sans archive, un build conserve et vérifie le runtime déjà présent. En son absence, il reste un build de développement dont le manifeste indique `external-python-required` ; le lancement embarqué refuse alors explicitement l’absence du runtime. `--open` conserve le lancement de développement historique ; aucune de ces validations ne l’a utilisé.

Le SHA256 est vérifié **avant extraction et exécution**. L’extraction refuse traversées, destinations non vides, liens sortants, écritures sous liens, doublons et fichiers spéciaux. Par défaut (`REPRISE_RUNTIME_CACHE` non désactivé), `package_runtime.install()` réutilise un cache local vérifié sous `reprise/.runtime-py/packaged` protégé par verrou `fcntl.flock` et cloné en CoW APFS vers le bundle cible (avec sonde de relogeabilité `-I -B`, choix d'agent, à valider). Le runtime est testé en zone temporaire : version, architecture, préfixe relogeable et modules natifs nécessaires (`sqlite3`, SSL, compression, `ctypes`, sockets…). Le manifeste enregistre provenance, empreinte d’archive, versions observées et empreintes/liens des fichiers. Le payload des helpers reprend ces informations ; un rebuild refuse un runtime modifié ou incompatible avec le verrou.

Le remplacement du runtime est préparé avant renommage ; une exception de publication restaure l’ancienne copie. Un marqueur `runtime-installing.json` bloque le rebuild sans archive après une interruption brutale ; reconstruire avec l’archive épinglée permet de reprendre. Des répertoires `.runtime-*` peuvent subsister après interruption : ce ne sont pas des installations actives. Ce mécanisme de build n’est ni une mise à jour transactionnelle du bundle complet ni un mécanisme de restauration des données utilisateur. Construire une copie distribuable séparée avant toute future mise à jour de production.

## Exécution et dépendances

Swift ne cherche plus Homebrew, Python.framework ou `env python3` en mode embarqué. Il lance les helpers avec `-E -s -B`, retire les variables de personnalisation Python et borne les sous-processus comme auparavant. Les imports des helpers voisins restent disponibles ; `-I` est réservé à la sonde de bibliothèque standard. Un runtime absent produit un diagnostic visible. Les helpers continuent d’utiliser `sys.executable` pour leurs enfants : l’interpréteur reste dans le bundle.

L’archive n’est pas élaguée : bibliothèque standard, bibliothèques natives, ressources et notices de pip restent présentes. Aucune dépendance Python supplémentaire de production, aucun `pip install` lors de l’installation utilisateur. Les harness et leurs authentifications restent externes. Les chemins stables pour intégrations/LaunchAgents, la validation visuelle de la préparation graphique d’état, la signature/notarisation et le compte vierge relèvent encore des incréments suivants.

## Licences et sources

- [Documentation des archives python-build-standalone](https://docs.astral.sh/python-build-standalone/distributions/) : format `install_only`, métadonnées de plateforme et licences.
- [Instructions officielles d’exécution](https://github.com/astral-sh/python-build-standalone/blob/main/docs/running.rst) et [release épinglée](https://github.com/astral-sh/python-build-standalone/releases/tag/20261020).
- `PYTHON-THIRD-PARTY-NOTICES.txt` regroupe sans modification les notices désignées par `PYTHON.json` de l’archive complète ARM64 `pgo+lto`, dont le SHA256 est enregistré dans le verrou. Ces notices sont copiées dans le runtime ; les licences déjà présentes dans `install_only`, notamment pip, sont conservées. Les empreintes assurent l’intégrité par rapport au verrou ; elles ne constituent pas une signature/notarisation de Reprise.

La lecture ponctuelle de l’archive complète a utilisé `zstandard` dans un environnement jetable sous `/private/tmp` ; cet outil ne fait partie ni du dépôt ni du runtime livré. La maintenance du verrou et la veille de sécurité du runtime restent nécessaires avant une diffusion publique.

## Validation enregistrée

- Construction `native-install --runtime-archive …` réussie, sans `--open`.
- Suite complète exécutée avec le CPython réellement embarqué : **330 tests OK, 2 ignorés** (dont le test d’archive opt-in sans sa variable).
- Suite ciblée avec `REPRISE_TEST_RUNTIME_ARCHIVE` : **13 tests OK**, intégration réelle incluse. Bundle déplacé dans un chemin avec espaces ; préfixe et interpréteur dans ce bundle, `state-init` et `scheduler-status` dans un HOME temporaire, état hors bundle. Provenance altérée, absence du bit exécutable et interruption simulée refusées ; publication échouée puis reconstruction avec archive testées.
- Environ 67 Mio pour le runtime décompressé ; archive officielle d’environ 25,4 Mo. Machine de validation ARM64, macOS 27.0.1 ; cette mesure ne valide pas les autres versions macOS.
- `py_compile`, analyse syntaxique Swift et `git diff --check` réussis. Avertissements de ressources non fermées préexistants dans les anciennes fixtures ; Ruff/Gitleaks absents, aucun scan revendiqué.

Aucune application lancée, aucun service redémarré, aucune migration de données réelles, aucune inférence externe. Le test en HOME temporaire n’équivaut pas à une validation sur compte macOS vierge sans outils de développement.

## Dépendances natives Apple

`FoundationModels` est un framework Swift système, distinct du runtime Python et du SDK Python Apple FM (non utilisé). La synthèse est facultative et exige un modèle Apple Intelligence disponible ; `FoundationExplain --status` permet une sonde sans génération. `NaturalLanguage` fournit séparément les embeddings. Les modèles ne sont pas embarqués. Le manifeste `native-manifest.json` vérifie et enregistre minimum macOS 26.0, SDK et empreintes des quatre exécutables natifs. Voir le [contrat d’installation](../contracts/INSTALLATION-CONTRACT.md#prérequis-apple--foundation-models).

## Préparation graphique avant utilisation

Le bundle dispose d’un parcours exclusif de création/import explicite des états, sans commande manuelle, fondé sur `state-status`, `state-plan` et `state-apply`. Il utilise ce runtime sans ouvrir de registre avant choix, plan et confirmation. Le paquet de helpers inclut `state_setup.py` ; `StateSetup.swift` est compilé dans Reprise. Les prérequis et refus du runtime restent visibles sur cet écran. Parcours compilé et backend testé, sans lancement GUI : voir [le contrat](../contracts/INSTALLATION-CONTRACT.md#quatrième-incrément-d1--préparation-graphique-des-états).

## Releases MCP en lecture seule (issue #162)

Lors d'une **nouvelle** publication Harness/scheduler/ChatGPT, `stage_release()` retire les bits POSIX d'écriture des fichiers et sous-répertoires du payload avant le renommage atomique. Sur macOS, la racine du staging doit rester inscriptible pendant le renommage ; elle est verrouillée immédiatement après le renommage, avant toute confirmation de publication. Une interruption entre ces deux étapes laisse une release refusée par `release_check()` (format 2), jamais considérée comme installée. Le manifeste `release.json` de format 2 porte `immutability: posix-readonly-v1`; `release_check()` vérifie à la fois les empreintes strictes et l'absence de bits d'écriture. Le runtime, les helpers et les exécutables restent lisibles et exécutables. Les états, sockets, journaux et caches fonctionnels restent hors release.

Les releases de format 1 déjà installées sont vérifiées par leurs empreintes historiques et **ne sont ni modifiées ni converties à chaud**. Pour appliquer cette protection à une release ancienne, préparer et activer une nouvelle publication avec un changement d'identité vérifié ; ne pas supprimer une release tenue par un processus actif. Les permissions POSIX réduisent les écritures accidentelles, mais ne constituent pas une barrière de sécurité contre leur propriétaire (qui peut refaire `chmod`). Une purge explicite doit réautoriser l'écriture sur les répertoires avant suppression ; aucun nettoyage automatique d'une release active n'est effectué.

Le code de Reprise doit être inventorié depuis Git (`git ls-files`) plutôt que via `find` dans `Application Support/Reprise/integration-releases` : la stdlib distribuée n'appartient pas au corpus source de l'agent.

## Diagnostic ciblé d'une release MCP (issue #162)

La commande ci-dessous réalise **uniquement des lectures** sur une release explicitement nommée : elle compare le contenu à `release.json` (formats 1 et 2), relève les permissions inattendues en format 2 et distingue les fichiers et **répertoires vides** `__pycache__` nouvellement créés sans parcourir les autres releases. Les nouvelles releases de format 2 enregistrent les chemins des répertoires ; les anciennes restent lisibles sans cette information (champ `directory_inventory: false`). Aucun `find` global, aucune suppression ni exécution du Python empaqueté. Les listes de chemins sont plafonnées à 30 exemples, les nombres exacts sont conservés.

```sh
python3 -B reprise/reprise harness-integration-release-diagnose --release "/chemin/autorisé/integration-releases/EMPREINTE"
```

Le code retour est 0 pour `clean`, 2 pour `drift` (y compris mode inscriptible), et 1 pour un refus de lecture. Un état `unstable` (entrée disparue en cours d'inventaire) renvoie 2 ; **il ne prouve pas** quel processus a créé ou supprimé le fichier. Les empreintes du manifeste restent une comparaison locale, non une signature indépendante. Le message externe `PRISTINE: False` n'est pas attribué à cette commande sans trace de son producteur.

## Copies CoW APFS des releases (issue #162)

La copie de la bibliothèque Python effectuée dans `stage_release()` (ainsi que la copie de staging du bundle dans `managed_update.py`) tente `clonefile(2)` uniquement sur macOS, pour les fichiers réguliers (sans seuil minimal de taille, choix d'agent, à valider) et lorsque la source et le staging résident sur le même volume. Une plateforme non macOS, des volumes distincts ou un refus `ENOTSUP`/`EXDEV`/`ENOSYS` conservent `shutil.copy2`. Les autres refus (permissions, erreur d'E/S, destination existante) restent des échecs, jamais masqués. Les liens symboliques sont conservés par `copytree(symlinks=True)` et les manifestes vérifient toujours les octets livrés. Il n'y a **aucun hardlink entre releases**.

Le clonage CoW partage des blocs de stockage mais produit des fichiers logiquement indépendants. Le gain de temps et d'espace physique doit être mesuré sur le volume APFS réel avant d'être revendiqué ; les tests de contrat ne valent pas benchmark.

## Déploiement géré du pont Harness

L’onglet Intégrations copie le payload et ce runtime dans un release versionné indépendant du bundle, au voisinage de l’état préparé. Le profil MCP vise ce release plutôt que le bundle mobile ; le retrait garde releases et données. Copie altérée refusée par empreintes, aucun téléchargement/installation Python supplémentaire. La validation directe du pont a fonctionné après déplacement puis suppression du bundle source sur fixtures ; elle ne vaut pas chargement du client. Voir [HARNESS-INTEGRATION.md](../integrations/harness/HARNESS-INTEGRATION.md).
