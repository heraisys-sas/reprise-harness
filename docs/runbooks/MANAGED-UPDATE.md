# Installer et mettre à jour une installation locale

Premier incrément CLI, issue #77. Il compose les adaptateurs gérés existants ;
ce n’est ni un téléchargement automatique ni l’installation des harness eux-mêmes.
Le bundle source est choisi explicitement, construit par `release_build.py` et
vérifié intégralement avant toute publication. Les preuves locales ne remplacent
pas signature, notarisation ou confiance dans la provenance du paquet.

Pour installer une version du dépôt sans paramètre : `deploy/installer`
(voir [le playbook](../../deploy/ansible/README.md), décision opérateur 23/12, #679).
Les commandes ci-dessous en sont le détail.

```sh
/Applications/Reprise.app/Contents/Resources/runtime/bin/python3 -E -s -B /Applications/Reprise.app/Contents/Resources/helpers/managed_update.py inspect
# Passe 1 : bundle et composants indépendants du socket Quick Apply.
/Applications/Reprise.app/Contents/Resources/runtime/bin/python3 -E -s -B /Applications/Reprise.app/Contents/Resources/helpers/managed_update.py plan \
  --bundle /chemin/du/build/Reprise.app \
  --components app,scheduler,harness,claude,codex,claude-code,antigravity \
  --codex-entry reprise-harness \
  --activate-scheduler --relaunch-app > /tmp/reprise-update-plan.json
# Lire le plan. Fermer normalement Reprise avant son remplacement.
/Applications/Reprise.app/Contents/Resources/runtime/bin/python3 -E -s -B /Applications/Reprise.app/Contents/Resources/helpers/managed_update.py apply --plan /tmp/reprise-update-plan.json
/Applications/Reprise.app/Contents/Resources/runtime/bin/python3 -E -s -B /Applications/Reprise.app/Contents/Resources/helpers/managed_update.py verify --receipt /chemin/affiché/receipt.json
# Passe 2, app relancée : socket Quick Apply vivant (connect()), puis pont DSH.
reprise quick-apply-daemon-status
/Applications/Reprise.app/Contents/Resources/runtime/bin/python3 -E -s -B /Applications/Reprise.app/Contents/Resources/helpers/managed_update.py plan \
  --bundle /chemin/du/build/Reprise.app \
  --components harness --profile desktop > /tmp/reprise-update-harness.json
/Applications/Reprise.app/Contents/Resources/runtime/bin/python3 -E -s -B /Applications/Reprise.app/Contents/Resources/helpers/managed_update.py apply --plan /tmp/reprise-update-harness.json
/Applications/Reprise.app/Contents/Resources/runtime/bin/python3 -E -s -B /Applications/Reprise.app/Contents/Resources/helpers/managed_update.py verify --receipt /chemin/affiché/receipt.json
# Après vérification et observation des nouveaux logs : suppression explicite
# des seules sauvegardes enregistrées dans chaque reçu.
/Applications/Reprise.app/Contents/Resources/runtime/bin/python3 -E -s -B /Applications/Reprise.app/Contents/Resources/helpers/managed_update.py cleanup --receipt /chemin/affiché/receipt.json
```

Le canal par reçu ci-dessus est le seul qui purge les sauvegardes
`app-before.app` d'une mise à jour `applied` ou `verified`.
`bash tools/disk-cleanup.sh` les conserve, comme celles dont le reçu est absent
ou illisible : il ne vise que d'éventuels restes d'opérations déjà `cleaned`
(dont `cleanup` a normalement supprimé la sauvegarde), sauf le plus récent.
Ces copies sont indexées par Spotlight comme « Reprise ». Mesure du 22/12/2026,
avant purge manuelle : 30 sauvegardes ≈ 2,5 Go. (choix d'agent, à valider)

### Ordre : une seule passe suffit (décision opérateur 20/12)

Depuis le 20/12, `--desktop-socket` pointe toujours vers le chemin standard `~/.reprise/run/quick-entry.sock` même si `claude-desktopd` est arrêté pendant le plan ; la contrainte de double passe de #456 est levée.
`claude-desktopd`, processus enfant de Reprise (décision opérateur 16/12, #564), peut donc démarrer après le plan ;
il doit tourner au moment d'une délégation.
Composants recommandés pour une version d'app : `app,scheduler` ensemble (décision opérateur 16/12, #564).
Contrôle : `reprise delegate-profiles` doit donner `desktop_socket: true` (décision opérateur 11/12, #456).

Sans `--components`, seul le bundle est installé. `--home`, `--app` et `--state`
permettent de choisir explicitement une installation ; ils ne déplacent ni
n’initialisent ses données. Les intégrations DSH et Claude sélectionnées doivent
déjà être gérées, sinon le plan est refusé. Avec `--managed-only`, les composants pas
encore en place sont écartés et listés avec leur raison dans `skipped`, à côté du plan ;
sans registre préparé, seul `app` est gardé. `deploy/installer` l’utilise toujours, donc
aussi pour une première installation ; préparer ensuite l’état puis les intégrations dans
l’app. Un manifeste illisible reste un refus. (décision opérateur 25/12, #679)
Le code est aussi embarqué : utiliser le Python du paquet avec `-E -s -B`
et le chemin `Contents/Resources/helpers/managed_update.py`.

Le plan conserve projets, scopes, rôle, droits d’implémentation, options de
continuation DSH, option de raisonnement ASI1 du preset, PATH et intervalle du scheduler. L’activation du scheduler
est explicite : sans `--activate-scheduler`, son remplacement le laisse arrêté.
La pause d’automatisation enregistrée dans SQLite n’est jamais modifiée.
Un changement implicite du registre principal ou Quick Apply du connecteur
Claude est refusé. Un rattachement de daemon observé contradictoire empêche
la validation et le nettoyage, même si les outils MCP sont découverts.
Une activation peut exécuter les travaux déjà autorisés au prochain tick.

`apply` recalcule le plan et refuse s'il ne correspond plus au poste, en nommant ce qui a
changé. Un journal qui a seulement grossi n'est pas un écart (choix d'agent, à valider, #679).

Les étapes et empreintes sont enregistrées sous
`Application Support/Reprise/maintenance/updates/UUID/receipt.json`.
Une reprise utilise le même plan ; elle reconnaît une publication déjà achevée,
refuse une dérive et conserve les sauvegardes. Elle ne réinitialise pas de
résultat, de tentative ou de barrière incertaine. En cas de conflit, ne pas éditer
le reçu pour forcer l’avancement. Inspecter la situation et préparer un nouveau
lot ; les journaux propres aux adaptateurs restent l’autorité de leur reprise.

`verify` contrôle la release réellement chargée et exige un tick postérieur au
début de l’opération lorsqu’un scheduler actif est sélectionné. Si ce tick n’a
pas encore eu lieu, refaire uniquement `verify` après le passage planifié, ou
passer `--wait-tick 65` (entre 0 et 300 s, choix d'agent, à valider) à `verify`
pour attendre la progression du seul scheduler sans relancer les empreintes ni
les sondes MCP des autres composants.
Les ponts sont sondés directement avec initialize/tools/list, sans inférence.
La vérification Harness signale maintenant `bridge_capabilities.delegation`
(`configured`, `advertised`, `mode`, outils manquants) et
`update_required=true` pour un pont OBSERVE seul, même si la release est à jour.
Le reçu de mise à jour propage `connector_update_required` et
`connector_updates` par profil ; une capacité absente bloque la validation
et le nettoyage. Aucun outil n'est activé automatiquement par vérification.
Le chargement par les clients ouverts reste `unknown`. Le contrôle des logs
porte sur les nouveaux octets depuis le plan (64 Kio maximum) ; rotation,
volume supérieur ou signature d’erreur conserve les sauvegardes pour examen.
Aucun contenu de journal n’est imprimé dans le résultat public.

### Services enfants de Reprise après apply

`claude-desktopd` (Quick Apply), `checkpoint-completions` (compaction DSH), le holder
ChatGPT (et sa copie ReChatGPT) et `codexd` sont des processus enfants de Reprise.app (décision opérateur 16/12, #564 ; codexd :
décision opérateur 15/12, #545). Reprise les lance à son ouverture avec **son propre
runtime** (`reprise service-run quick-apply`, `reprise service-run checkpoint-completions`,
`reprise service-run chatgpt-holder`, `reprise service-run codexd`),
les relance s'ils s'arrêtent et les arrête en se fermant ; ils sortent d'eux-mêmes si elle
plante (garde-fou kqueue `REPRISE_PARENT_PID`) ; l'intermédiaire de codexd arrête codex
avant de sortir (décision opérateur 17/12, #564).

- **Leur code suit celui de l'app** : seul un apply qui inclut `app`, suivi de la relance
  de Reprise (`--relaunch-app`), les fait tourner sur la nouvelle release. Un apply
  `scheduler,claude` sans `app` ne change pas leur code (décision opérateur 16/12, #564).
- **Connecteurs MCP à réappliquer pour le holder ChatGPT** : `send()` (dispatch ChatGPT) s'exécute
  dans les ponts `expert_mcp`/`claude_mcp`, servis depuis `integration-releases/<id>`. Tant qu'un
  client garde un pont d'avant le lot 2, ce pont peut encore lancer un holder détaché (ppid 1)
  quand Reprise est fermée : réappliquer les intégrations Claude, Claude Code, Codex et DSH,
  recharger les clients, puis vérifier qu'aucun
  `chatgpt_desktop_pipe.py serve` de père `launchd` ne subsiste (choix d'agent, à valider, #564).
- **`app` et `scheduler` dans le même plan** : tant que le scheduler est un LaunchAgent
  (lot 4 de #564), un tick d'une release antérieure à #564 relancerait checkpoint-completions
  hors de Reprise (décision opérateur 16/12, #564).
- **Aucun lancement manuel** : `reprise service-run` refuse sans `REPRISE_PARENT_PID`,
  `quick-apply-daemon-start`/`-startup` et `desktop-server-start` répondent
  `managed_by_reprise`. Pour relancer un service : Reprise › Services ›
  Démarrer ou Redémarrer (décision opérateur 17/12, #576) ; à défaut, quitter puis rouvrir Reprise (`ansible-playbook deploy.yml --tags services`).
- **Arrêt par la CLI** : `reprise quick-apply-daemon-stop` refuse (`managed_by_reprise`) un
  daemon enfant d'une Reprise vivante, qu'elle relancerait aussitôt ; il reste l'arrêt
  authentifié d'un daemon détaché d'avant #564.
- **Bascule depuis une version d'avant #564** : un daemon détaché (père `launchd`, ppid 1)
  apparaît « actif hors de Reprise ». « Arrêter » dans la page Quick Apply l'arrête par jeton,
  « Démarrer » lance l'enfant de Reprise. checkpoint-completions détaché est repris par
  Reprise à son prochain arrêt. Un holder ChatGPT détaché (`chatgpt_desktop_pipe.py serve`,
  ppid 1) aussi : un SIGTERM l'arrête, Reprise lance le sien et ferme l'ancienne instance
  ReChatGPT restée sans père (décision opérateur 16/12, #564).

Preuve de chargement : `lsof -t ~/.reprise/run/quick-entry.sock` donne le PID du daemon ;
`ps -o ppid= -p <pid>` doit donner le PID de Reprise, et `lsof -p <pid> | grep bin/python3`
le runtime `Reprise.app/Contents/Resources/runtime`. Contrôle de checkpoint-completions :
`lsof -nP -iTCP:8778 -sTCP:LISTEN`, même père.

Socket orphelin : un fichier `quick-entry.sock` dont `connect()` est refusé signale un daemon
arrêté (diagnostic par connexion, jamais par existence du fichier). Le daemon enfant de
Reprise le retire lui-même au démarrage, **verrou `<socket>.lock` tenu** (aucun daemon vivant
ne le possède) et `connect()` refusé (choix d'agent, à valider, #564). Hors de ce cas,
`claude_desktop_quick` ne remplace jamais un socket existant. Ne jamais supprimer un socket
tenu par un daemon vivant.

### Contrôle post-déploiement des outils de délégation (#216)

Pour chaque profil Harness déjà géré :

```sh
python3 -B reprise/reprise harness-integration-verify --home ~/.dsh --profile desktop
# Si update_required=true ou bridge_capabilities.delegation.configured=false :
python3 -B reprise/reprise harness-integration-plan \
  --home ~/.dsh --profile desktop --project /projet/autorisé \
  --action install > /chemin/prive/harness-plan.json
# Après examen et consentement explicite :
python3 -B reprise/reprise harness-integration-apply < /chemin/prive/harness-plan.json
python3 -B reprise/reprise harness-integration-verify --home ~/.dsh --profile desktop
```

Après application, recharger manuellement Harness et confirmer dans le
client `reprise_delegate`, `reprise_followup`, `reprise_reconcile`.
Le probe des outils ne prouve pas que le profil ouvert les a chargés ;
seul un aller-retour métier `get_task/submit_result` accepté le prouve.
Pas d'installation silencieuse ni de repli payant à l'usage.

Limites explicites : pas de redémarrage de Codex, DSH ou Claude Desktop,
pas d’arrêt implicite de Reprise, pas d’arrêt d’un daemon à partir d’un simple
fichier PID. L’option `codex` met à jour uniquement les entrées MCP explicitement sélectionnées
(`--codex-entry`), avec leurs scopes et arguments existants. Le plan lit le bundle
sans le publier ; l’application vérifie et prépare la release après avoir écrit
une intention durable, puis utilise `config/batchWrite` avec la version native
attendue et sans rechargement. La sauvegarde de configuration est conservée dans
`maintenance/codex-config/UUID`, séparément des sauvegardes nettoyées ici. Le
numéro de version natif reflète la configuration sémantique, pas les commentaires.
Une réponse perdue laisse l’opération indéterminée ; la conformité actuelle ne
prouve pas que cette opération a écrit. Les commandes `reprise
codex-integration-inspect` et `reprise codex-integration-verify-operation --id UUID`
permettent de retrouver et vérifier l’état courant sans réémettre d’écriture. Le remplacement authentifié de
l’app Claude (ReClaude, canal dispatch natif QTi depuis #124) demeure séparé (#25/#27). Un reformatage YAML sans changement
sémantique d’un bloc DSH ne bloque plus la mise à jour (#76, fermée) ; cet updater
ne contourne pas les contrôles de propriété des adaptateurs. Aucun téléchargement, credential
transféré, nouvelle permission de modèle ou appel payant n’est ajouté.

Les sauvegardes personnalisées après création, chemins symboliques et chemins
hors de l’opération sont refusés au nettoyage. Les registres,
reçus, sauvegardes d’autres opérations et clones de développement ne sont jamais
purgés par cette commande. Après `cleanup`, le retour arrière correspondant
n’est plus disponible ; le reçu et les preuves de vérification sont conservés.

## Anciennes releases d'intégration

Reprise ne garde que la dernière copie de `integration-releases/` (décision opérateur 26/12).
Le nettoyage passe à la fin d'un `apply` réussi, puis au plus une fois par heure avec le tick.
Une ancienne release reste en place, et sera supprimée plus tard, tant que :

- une configuration ou un manifeste d'intégration la cite (cas d'une installation interrompue) ;
- un processus l'exécute ;
- DSH, Claude, Codex, ChatGPT ou Antigravity est ouvert depuis avant qu'elle ait cessé d'être
  citée : l'app peut encore relancer un pont avec l'ancienne configuration ;
- elle est inutilisée depuis moins d'une heure (choix d'agent, à valider).

Si une configuration est illisible ou si la liste des processus manque, rien n'est supprimé.
Les suppressions sont notées dans `maintenance/release-cleanup/state.json`.
Restaurer à la main une ancienne configuration sauvegardée demande donc de réappliquer
l'intégration : la release qu'elle cite peut avoir disparu.

```sh
reprise release-cleanup           # aperçu : gardées, avec la raison, et supprimables
reprise release-cleanup --apply   # passage immédiat, mêmes conditions
```


## Variante app seule sans sauvegarde (irréversible)

Lancer depuis un build/runtime indépendant de l’application cible. Pour les tests
sur ce poste, employer le CPython embarqué choisi par l’opérateur avec `-B` ; pour
remplacer ce même bundle, employer le runtime du build vérifié indépendant, car
l’updater refuse de supprimer son propre runtime. Aucun Python système implicite.

```sh
/chemin/build/Reprise.app/Contents/Resources/runtime/bin/python3 -B \
  /chemin/build/Reprise.app/Contents/Resources/helpers/managed_update.py plan \
  --bundle /chemin/build/Reprise.app --app /Applications/Reprise.app \
  --components app --no-app-backup > /chemin/prive/plan-app.json
# Appliquer le plan relu par le même CLI indépendant : apply --plan /chemin/prive/plan-app.json
# Vérifier ensuite par verify --receipt /chemin/affiché/receipt.json.
```

Cette variante n’a pas de rollback : un arrêt peut laisser l’app absente ou
partiellement supprimée. Fermer normalement Reprise et arrêter les autres écrivains
ou relanceurs avant application. Sans `--relaunch-app`, aucun lancement n’est demandé.
Si l’opération s’interrompt, conserver reçu et stage et reprendre le même plan ; ne
pas créer une nouvelle tentative pour contourner un refus. Le diagnostic distingue
l’interruption et l’absence possible de cible. Stage perdu/altéré ou ancien bundle
restant divergent : arrêt pour examen, aucune restauration supposée depuis le dépôt.
Le dépôt reconstruit les composants gérés, pas des données personnelles ajoutées.
