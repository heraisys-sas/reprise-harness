# Reprise — application

Reprise différée d'une session Codex sur macOS. Python 3.11+ standard, SQLite, launchd. Aucun appel LLM pour vérifier l'horloge. Codex utilise ensuite le quota de votre compte.

## Installation

Décompresser le dossier dans un emplacement durable, puis :

```sh
chmod +x reprise
codex login status
./reprise install
./reprise status
```

Le service vérifie les échéances chaque minute. Le Mac doit être éveillé et connecté ; après veille, une tâche en retard est traitée au prochain passage. Le dossier du programme ne doit pas être déplacé sans réinstallation du service.

## Ajouter une reprise

Prendre l'identifiant exact de la session sauvegardée et l'heure de réinitialisation affichée par Codex. Ajouter deux minutes de marge. Ne pas utiliser une session simultanément dans l'application et le scheduler.

```sh
./reprise add --session UUID --cwd /chemin/du/projet --at '2026-10-14T18:02:00+02:00' --prompt-file prompt.example.txt
./reprise enable IDENTIFIANT_RETOURNE
./reprise status
```

Les tâches sont créées en pause. `pause ID` suspend une tâche qui n'est pas en cours. Chaque tâche activée s'exécute une fois. Une sortie CLI réussie signifie `finished`, pas une preuve que les tests du projet ont réussi. Les journaux sont dans `state/`. Les échecs restent `needs_review` sans boucle automatique. Après un arrêt brutal, `running` reste visible : vérifier la session avant de réactiver.

## Sauvegarder, partager, restaurer

```sh
./reprise backup sauvegarde.zip
./reprise share
./reprise restore sauvegarde.zip
./reprise uninstall
```

`share` exporte uniquement le programme, la documentation et le prompt exemple. `backup` contient les chemins, instructions et états des tâches : sauvegarde privée, sans chiffrement, à ne pas partager publiquement. Il ne contient ni credentials Codex, ni dépôt, ni historique de session ; sauvegarder ceux-ci séparément avec leur dispositif existant. Sur une autre machine, reconnecter Codex, restaurer les projets et sessions, puis importer la sauvegarde. Les nouvelles tâches importées restent en pause ; celles déjà présentes ne sont pas modifiées.

## Limites actuelles

La commande `codex exec resume` a été vérifiée dans le CLI installé. Aucun appel modèle réel n'a été lancé pour tester cette version. Pour une tâche ajoutée par `add`, l'heure de reprise est explicite ; la reprise Codex après quota détecté et le connecteur Harness sont décrits plus bas et dans le [contrat de continuation](../docs/contracts/QUOTA-CONTINUATION-CONTRACT.md). La chaîne de lots validée par outils n'est pas implémentée. Pas de basculement payant. Les variables API OpenAI sont retirées du processus ; une configuration Codex personnalisée peut néanmoins sélectionner un autre fournisseur : vérifier votre configuration avant activation. Aucun contournement des approbations ou du sandbox.

## Panneau local

`./reprise dashboard` ouvre un tableau de bord dans le navigateur : échéances, états, pause et activation. Il écoute uniquement sur 127.0.0.1, sur un port temporaire. Les actions exigent un jeton aléatoire de session ; aucun CDN, télémétrie ou dépendance web. Arrêter avec Ctrl+C. La création et les sauvegardes restent accessibles avec le CLI. Le bouton d'activation autorise une reprise à l'échéance, immédiatement si elle est passée. Le panneau ne détermine pas encore automatiquement l'heure de retour du quota.

## Interface macOS native

`./native-install` compile Reprise.app avec Swift fourni par les outils développeur Apple, puis ouvre une fenêtre native et une icône dans la barre de menus. Aucune permission Accessibilité ou capture d'écran n'est nécessaire. Cliquer sur l'icône affiche les résultats. Le détecteur lit uniquement la base et les événements Codex locaux ; il ne lit pas les credentials et n'analyse pas les messages avec un LLM.

Les sessions non archivées des 30 derniers jours sont examinées (100 maximum). Une fin de tâche exclut la session ; un arrêt explicite est signalé sans reprise ; une étape commencée il y a plus de 15 minutes sans fin est une candidate à vérifier. Un quota enregistré à 100 % permet d'afficher une échéance estimée, pas de prouver la cause d'interruption. Aucun candidat n'est activé automatiquement. Le format interne Codex peut évoluer. La détection Harness est décrite ci-dessous ; le moteur Rust n'est pas implémenté.

### Détection Harness

Le panneau réunit désormais Codex et Harness. Harness est lu depuis ~/.dsh : cache de projection, état des questions et derniers événements turn/start / turn/end. Les journaux Zstandard sont décodés par le runtime Node livré avec Harness, sans installer de librairie. Les codes QUOTA / ACCOUNT_QUOTA, RATE_LIMIT, les erreurs et les arrêts explicites sont distingués. L'absence d'heure de réinitialisation reste explicite. Les sessions archivées sont exclues. La lecture des fichiers est bornée ; un format non reconnu est signalé. Aucune reprise Harness ni modification de ses fichiers n'est effectuée. Aucun quota réel Harness n'a été provoqué pour valider cette version.

### Compteurs et quotas

L'icône et la fenêtre affichent C (Codex) et H (Harness). Le compteur estime les sessions actives : un tour est ouvert et ses données ont été modifiées depuis moins de deux minutes. Une session silencieuse peut donc être sous-comptée ; ce n'est pas une interrogation des agents. Au maximum 100 sessions récentes par application sont examinées. La carte Codex consulte désormais un registre sourcé : **Lire les quotas** interroge explicitement les métadonnées du socket configuré, sans tour de modèle. Les identités compte/pool sont pseudonymes et les données absentes/périmées restent inconnues. Les signaux de journaux restent séparés, avec leur horodatage et sans attribution de compte. Une échéance passée signifie « mesure périmée », jamais épuisement ou reprise garantie ; le reset affiche sa date et son heure locales complètes. Harness affiche une absence de quota chiffré plutôt qu'une estimation à partir des tokens. La détection ordinaire reste passive ; seule la lecture explicite des quotas peut interroger la source native. CLI : `./reprise quota-status --engine codex-server --refresh` ; MCP : `reprise_quotas`. [Contrat et limites](../docs/contracts/QUOTA-KNOWLEDGE.md).

### Claude Code

Lecture passive de ~/.claude/projects/*/*.jsonl (100 sessions récentes maximum, fichiers de moins de 64 Mo). Les sous-agents sidechain ne sont pas comptés comme sessions supplémentaires. Les réponses end_turn et stop_sequence clôturent l'activité ; un échange en attente avec écriture récente est une activité estimée. Les erreurs structurées sont signalées sans analyser le texte de la conversation. Aucune commande /status, hook, clé ou requête API n'est utilisé. Cette lecture ne donne ni le quota restant Claude, observé à part (`reprise claude-quota-status`), ni l'activité Claude Desktop.

### Claude Cowork (Desktop)

Le compteur CW lit uniquement les fichiers de métadonnées local_*.json de ~/Library/Application Support/Claude/local-agent-mode-sessions. Une session compte si sa dernière activité date de moins de deux minutes et si elle n'est ni archivée ni explicitement terminée. L'état de fin étant parfois absent, le résultat représente une activité récente estimée. Les identifiants identiques sont dédupliqués. Aucun contenu de conversation, credential ou navigateur n'est interrogé ; les fichiers ne sont pas modifiés. Le quota chiffré Claude reste indisponible.

### AutoClaw et applications visibles

Les index ~/.openclaw-autoclaw/agents/*/sessions/sessions.json alimentent le compteur AC et la liste des échecs/arrêts récents. Les sessions sont dédupliquées par identifiant. Une activité « running » récente est estimée active ; un état « running » silencieux depuis 15 minutes demande vérification. Les tokens et coûts estimés enregistrés sont affichés par session, sans être assimilés à un quota. Aucune reprise AutoClaw automatique.

La fenêtre et la barre de menus masquent les compteurs des applications macOS fermées via NSWorkspace. Claude Code est associé à VS Code, ou visible lorsqu'une activité CLI récente est détectée ; Codex CLI bénéficie de la même exception. Les anciennes interruptions restent consultables. Les changements d'applications déclenchent une actualisation, en complément du passage chaque minute.

### Analyse Apple Intelligence

Le modèle local Apple est appelé via /usr/bin/fm respond --model system, sans cloud, outil ou nouvelle dépendance. L'application native analyse au plus un compte rendu terminal nouveau par minute ; le bouton permet de lancer le même passage. Codex et Claude Code sont pris en charge pour l'analyse sémantique (comptes rendus terminaux seulement, sept derniers jours). Harness, Cowork et AutoClaw conservent la détection structurée ; leur contenu n'est pas envoyé au modèle par cette version.

Les extraits sont bornés à 6000 caractères. Un hash évite de réanalyser le même contenu ; les résultats consultatifs sont conservés sept jours dans state/analysis.json, avec un extrait justificatif. Une preuve textuelle exacte est exigée pour « échec probable » ou « résultat partiel ». Cela vérifie la présence de la citation, pas la justesse du raisonnement. Les erreurs récupérées ne doivent pas être signalées comme échec final. Aucun verdict n'active une tâche. En cas d'indisponibilité ou de réponse invalide, la détection classique continue et une nouvelle tentative attend une heure. L'analyse consomme des ressources locales et peut occasionnellement signaler un faux positif. Elle fonctionne tant que l'application Reprise est ouverte. Les sauvegardes CLI existantes n'incluent pas ce cache, qui peut être reconstruit.

### Recherche privée avec NLEmbedding

Le bouton « Rechercher dans les sessions… » ouvre une fenêtre native. La recherche hybride combine mots-clés exacts et vecteurs de phrases du framework Apple NaturalLanguage. Les modèles disponibles sont vérifiés à l'usage ; sans modèle, la recherche textuelle reste disponible. Les vecteurs français et anglais sont conservés dans leurs espaces respectifs (aucune comparaison entre modèles/langues ou dimensions différentes). La recherche multilingue croisée n'est pas garantie. Aucun appel LLM ni serveur externe.

Le fichier state/search.noindex/index.sqlite contient les titres, diagnostics récents (20 états exposés par le détecteur) et résultats du cache d'analyse. Ce n'est pas un index complet des conversations. Les entrées absentes de ces sources sont supprimées au prochain lancement d'une recherche. Les vecteurs sont recalculés lorsque le texte change et réutilisés sinon. Le dossier .noindex n'est pas publié à Core Spotlight. Les sauvegardes CLI existantes ne contiennent pas cet index, qui est reconstructible. L'archive de partage contient uniquement les sources, sans les données privées. native-install compile aussi le petit exécutable Embedding avec Swift.

### Nettoyage de l'index

Le service launchd effectue au premier passage, puis au maximum une fois par jour, une purge des entrées dont la source date de plus de sept jours. Si le Mac est éteint ou le service arrêté, la purge attend son prochain passage. Les recherches excluent également ces anciennes sources pour ne pas les réintroduire. Les anciennes entrées sans date sont supprimées lors de la migration. Le bouton « Vider l’index » dans Recherche privée, ou ./reprise clear-index, efface le cache de recherche uniquement. La recherche suivante reconstruit les entrées récentes ; les conversations et le cache d'analyse Apple sont conservés. Nettoyage et recherches sont sérialisés par SQLite. Aucun LLM n'est appelé pour ce nettoyage.

## Chiffrement des données de recherche et d'analyse

L'index est désormais state/search.noindex/index.enc : une base SQLite sérialisée, chiffrée en AES-256-GCM par CryptoKit. Titres, extraits, vecteurs et métadonnées sont chiffrés ensemble. SQLite est utilisé en mémoire, sans base temporaire ni journal en clair. Le cache d'analyse Apple est également chiffré dans state/analysis.enc. Une clé dédiée est créée dans le Trousseau macOS (service local.reprise.vault.v1), non synchronisée, disponible lorsque le Trousseau est déverrouillé. La clé n'est jamais retournée au code Python ni incluse dans les exports.

La migration réutilise l'ancien index, écrit le coffre atomiquement puis retire les anciens fichiers de travail. Une erreur de chiffrement conserve l'ancien index ; une erreur de déchiffrement n'entraîne aucune reconstruction en clair ni remplacement silencieux du coffre. Les purges restent opérationnelles. Les formats/caches de test ne constituent pas des sauvegardes.

Cette protection concerne uniquement l'index et le cache d'analyse Reprise. Les bases d'origine des autres applications, les instructions du scheduler, ses journaux, ses sauvegardes ZIP et les captures de démonstration ne sont pas chiffrés par ce mécanisme. Aucune modification de FileVault, des autres applications ou de leurs réglages. Les anciens snapshots/sauvegardes peuvent conserver les anciennes données en clair. Le Trousseau ne protège pas contre un processus ayant déjà accès au compte et capable d'utiliser le helper déverrouillé. Aucun accès biométrique supplémentaire n'est imposé.

Sur une autre machine, les caches peuvent être reconstruits à partir des sessions disponibles : aucune clé n'est à partager. Le binaire Vault doit être recompilé avec native-install ; macOS peut demander l'autorisation d'accès au Trousseau après une recompilation. Ne jamais réinitialiser la clé pour résoudre un refus d'accès. L'archive share contient seulement les sources.

## Interface macOS

La vue d'ensemble privilégie les interruptions des dernières 24 heures ; les incidents plus anciens restent dans l'historique. Les applications ouvertes sont regroupées dans une liste compacte, avec « Au repos » plutôt qu'un compteur nul. Les quotas distinguent les fenêtres courte et hebdomadaire, avec date de mesure et renouvellement. La recherche distingue son état initial, l'attente et l'absence de résultats. Les menus natifs proposent Copier, Coller et Tout sélectionner.

L'interface native utilise SwiftUI dans une fenêtre AppKit : NavigationSplitView, barre d'outils standard, symboles SF Symbols et couleurs système. Elle suit l'apparence claire/sombre et les réglages d'accessibilité du système. Navigation par vue d'ensemble, sessions à vérifier (filtres et détails repliables), analyse locale, recherche intégrée et confidentialité. Les actions de recherche et d'actualisation sont accessibles par Cmd+F et Cmd+R ; Cmd+Q quitte Reprise. Le nettoyage de l'index est dans Confidentialité. Les dernières données sont conservées à l'écran si une actualisation échoue. La refonte ne modifie pas les mécanismes de collecte, de chiffrement ou de reprise.

### Organisation du code

- **Interface macOS (`swift/`)** : `swift/Native.swift` pilote l’application ; `swift/Dashboard.swift` contient ses vues ; `swift/Composer/` et `swift/Pilotage/` hébergent le panneau vocal et le chat Pilotage. Voir [`swift/README.md`](swift/README.md).
- **Sous-dossiers** : [`policy/`](policy/README.md) (règles Datalog `routing.dl` en mode ombre), [`relay/`](relay/README.md) (sondes PCC), [`tools/`](tools/README.md) (patch Quick Entry), [`tests/`](tests/README.md) (suite `unittest` et fixtures), `vendor/yaml/` (copie figée de PyYAML, contenu exact vérifié par `test_package_helpers.py` et `test_release_build.py` — ne pas y ajouter de fichier).
- **Planificateur et détection locaux** : `scheduler.py`, `run_status.py`, `runtime.py`, `detect.py`, `local_analysis.py`, `private_search.py`, `vault.py`.
- **Pont MCP, délégation et observabilité** : `expert_mcp.py`, `expert_readonly.py`, `expert_schemas.py`, `expert_router.py`, `expert_slots.py`, `expert_queue.py` (file FIFO bornée et `expert_queue_waits`), `delegation_store.py`, `delegation_stream.py` (streaming rédigé G2), `delegation_report.py` (rapport lecture seule), `codex_expert.py`, `codex_session_pool.py`, `dsh_expert.py`, `dsh_jobs.py`, `autoclaw_expert.py`, `autoclaw_app.py`, `antigravity_expert.py`, `claude_expert.py`, `claude_worker.py`, `chatgpt_*.py`, `metaai_*.py`, `remote_agent.py`.
- **GitHub, vérification, politique et checkpoints** : `reprise_gh_mcp.py`, `reprise_gh_metaai.py`, `reprise_gh_autoreview.py`, `reprise_verify.py`, `policy_engine.py`, `handoff_checkpoint.py`, `checkpoint_completions.py`, `backend_registry.py`, `experts-manifest.json`.

Vérification : `python3 -W error::ResourceWarning -m unittest discover -s reprise/tests` (ou `python3 reprise/ci_test.py --guard-skips --parallel 4`). L’installation native compile les sources `swift/` de l’interface ; l’export `reprise share` inclut tous les modules nécessaires. Aucune bibliothèque supplémentaire.

### Prérequis du prototype macOS

macOS 26.0+ sur Apple silicon, Xcode complet (SDK macOS 27), Python ≥ 3.11 et Ansible pour le build et l’installation, archive CPython épinglée pour le runtime embarqué. Apple Intelligence, `container`, GitHub et les harness sont facultatifs et indépendants. Liste complète, vérifications et comportement en cas d'absence : [PREREQUISITES.md](../docs/runbooks/PREREQUISITES.md). Diagnostic sans génération : `Reprise.app/Contents/MacOS/FoundationExplain --status` ; minimums produits dans `Contents/Resources/native-manifest.json`.

### Préparer les états depuis le bundle

Sans arguments de développement, Reprise présente le parcours de préparation avant sa supervision :

1. Choisir **Importer un état existant** et sélectionner le dossier contenant `tasks.sqlite`, ou choisir une création neuve volontaire.
2. Prévisualiser les sources, destinations et sauvegardes. Le dossier Quick Apply associé, s’il est reconnu, figure dans le plan ; les états UX séparés restent hors de ce parcours.
3. Arrêter les applications/services qui écrivent dans ces états, puis confirmer l’attestation et appliquer. Reprise ne les arrête pas.
4. Vérifier le reçu et les sauvegardes, puis choisir **Continuer**. Une interruption retrouve le plan conservé et les étapes publiées ; un conflit bloque sans écrasement.

Un ancien état principal seul peut être conservé et son dossier Quick préparé séparément par ce même écran. Le mode développement (`native-install --open`) conserve son état historique explicite. Les commandes CLI `state-init`/`state-import` restent disponibles ; `state-status`/`state-plan` sont sans écriture. Interface compilée, parcours visuel et compte vierge non encore validés : voir [INSTALLATION-CONTRACT.md](../docs/contracts/INSTALLATION-CONTRACT.md).

### Installer les outils dans Harness

Après préparation des états, **Intégrations** permet de sélectionner un profil Harness existant et son projet, prévisualiser l’installation/réparation ou le retrait puis appliquer explicitement le plan. Les skills sont isolées au profil ; observations/reçus sont exposés par défaut, délégation en option. La vérification directe du pont ne prouve pas son chargement dans Harness. Aucun redémarrage ni inférence automatique. Chemins du runtime installés hors du bundle et registre durable conservé : voir [HARNESS-INTEGRATION.md](../docs/integrations/harness/HARNESS-INTEGRATION.md) pour garanties, refus et niveaux de preuve.
