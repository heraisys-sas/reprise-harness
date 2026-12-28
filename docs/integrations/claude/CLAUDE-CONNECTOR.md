# Connecteur Reprise Claude Desktop

## Installation depuis Reprise

Dans **Intégrations → Connecteur Claude Desktop**, choisir le projet autorisé,
prévisualiser l’installation puis appliquer le plan. Le bundle contient le serveur
et son runtime Python ; ni clone Git ni Python système ne sont requis chez
l’utilisateur. Un seul serveur MCP nommé `reprise-harness` expose les deux sens.

L’option « Remplacer l’ancien probe Reprise reconnu » retire seulement l’entrée
`reprise_quick_probe` correspondant au script de test connu. La configuration
complète est sauvegardée en privé ; les autres connecteurs, préférences et secrets
ne sont pas copiés vers un autre harness. Une entrée `reprise-harness` personnalisée ou un
changement concurrent bloque l’opération. Le retrait ne supprime pas les tâches
et résultats. Reprise ne redémarre pas Claude ; le chargement effectif après
rechargement est une preuve distincte de la vérification directe de la release.

CLI équivalente : `claude-integration-inspect`, `claude-integration-plan --project
CHEMIN --action install --replace-probe`, `claude-integration-apply` avec le plan
JSON en entrée standard, puis `claude-integration-verify`. Un plan de retrait
utilise `--action remove`.

## Desktop Commander en micro-VM

Le modèle [reprise-desktop-commander-container.json](../../templates/reprise-desktop-commander-container.json)
donne à Claude Desktop un terminal et des outils de fichiers dans une micro-VM Apple
`container` : pas de réseau, et un seul dossier du Mac visible, en écriture, sous
`/workspace` (décision opérateur 25/12, #313).

Le connecteur se déploie après Reprise : `deploy/installer` l'ajoute en dernière étape,
et `ansible-playbook deploy.yml --tags desktop_commander` refait cette seule étape. Le
dossier est celui de `--gh-workspace`, ou celui que donne
`-e reprise_desktop_commander_workspace=<dossier>`. L'étape télécharge l'image si elle
manque (environ 500 Mo), vérifie que la commande démarre, sauvegarde la configuration,
puis ajoute l'entrée. Elle est ignorée, avec sa raison, sans `container`
([PREREQUISITES](../../runbooks/PREREQUISITES.md)), sans Claude Desktop ou sans dossier.
Une entrée modifiée à la main, ou un autre connecteur Desktop Commander sur le même
dossier, reste en place. Redémarrer ensuite Claude Desktop, ce qui coupe les sessions
ouvertes ; Reprise ne le fait pas.

L'entrée démarre le service `container` s'il est arrêté. L'image ne contient pas `git` :
Reprise fait les commits, avec `--gh-workspace`
([FIRST-DEPLOYMENT](../../runbooks/FIRST-DEPLOYMENT.md)). La micro-VM peut modifier tout
le dossier monté, y compris les réglages qu'un agent du Mac y lit, comme `.claude/`.

## Même connecteur, deux sens

- `get_task(request_key, claim_key)` réserve une tâche entrante du projet. Persister
  les clés avant appel, puis réutiliser le même `claim_key` après interruption.
- `submit_result(request_key, attempt_id, answer)` enregistre le résultat final.
  Une seconde remise identique est idempotente, une réponse différente est refusée.
- `get_result(request_key)` renvoie un reçu compact. `view=page` permet la collecte
  avec empreinte et offsets ; `view=full` est explicite. L’acquittement est explicite.
- `reprise_backends`, `reprise_quotas`, `reprise_delegate`, `reprise_followup` et
  `reprise_requests` réutilisent les contrats, routes et protections existants.
  Préférer `return_mode=receipt` pour les réponses longues. Aucune inférence n’est
  lancée par l’installation ou la découverte des outils.

La délégation sortante vers `claude-desktop` est interdite depuis ce client pour
éviter une boucle immédiate. Les autres routes doivent être configurées et
respecter les contrôles de quota, de facturation et d’appropriation existants.
Aucune permission du système de fichiers ou d’exécution de Claude n’est étendue
par un avis reçu. Les clarifications automatiques durables restent le contrat
cible documenté, pas une capacité livrée par ce lot.

## Attente d'une tâche exacte : `await_task` (#79)

`await_task(request_key, claim_key, wait_seconds?)` complète l'admission Quick Apply par une **tentative de livraison sans interface** : l'opérateur arme un chat pour **une** `request_key` ; le chat appelle l'outil, qui attend sans inférence que cette tâche soit admise, la réserve puis tente de remettre le résultat (`prompt`, `attempt_id`, `chat_id`). La réception n'est pas confirmée par l'enregistrement de cette tentative. Le modèle exécute puis appelle `submit_result` seulement s'il détient effectivement le prompt. La clé sélectionne le travail ; elle n'authentifie pas le chat : le destinataire est celui que l'opérateur a armé (le texte d'armement contient la `request_key`).

**Protocole de remise** (contrat `MCP-SYNTHESE.md`, non versionné dans ce dépôt, relu sur ce code) :
1. `reserve` : réservation exacte (une autre `claim_key` est refusée).
2. Annulation avant l'intention : seule une réservation **neuve**, exclusive à cet appel, est libérée ; une réservation retrouvée après reconnexion n'est jamais effacée.
3. `mark_attempted` : l'**intention de livraison est consignée avant l'écriture**, et une seule attente la gagne. Cela ne confirme pas que le client a reçu le prompt.
4. Après cette consignation, la tâche n'est ni libérée ni réessayée par `await_task` ; un nouvel appel rend un **reçu d'état incertain** (`delivery: attempted`, sans `prompt`) ou, si elle est terminée, `delivery: completed`. Le reçu `attempted` signifie « tentative enregistrée, réception non confirmée », pas « prompt reçu ».
5. `get_task` partage la même barrière : il fournit le prompt lors de la première réponse ; après toute tentative de livraison par l'un ou l'autre outil, il rend un reçu sans prompt (`delivery: attempted`). Si le prompt n'est pas effectivement disponible, l'opérateur doit réconcilier l'état avant toute nouvelle admission. Ne pas créer une nouvelle clé pour contourner cette incertitude.
6. `submit_result` reste idempotent ; un résultat contradictoire ou d'une autre tentative est refusé ; rien ne rétrograde un résultat validé.

- **Toujours exposé** (#252) : `await_task` et `claim_next` figurent dans `tools/list` aux côtés de `get_task`, `submit_result` et `get_result` ; les options `--enable-await` et `--enable-queue` n’existent plus. Un connecteur installé avant #252 est signalé par `claude-integration-inspect` (`retired_options`) et refusé par `verify` jusqu’à un nouveau plan d’installation, qui retire ces options.
- **Attente bornée** : `wait_seconds` ≤ `--max-wait` du serveur (45 s par défaut, 600 s au plus). Sans tâche : `idle`, avec la consigne de **ne pas** rappeler l'outil sauf demande de l'opérateur (aucun réarmement automatique : chaque retour peut coûter un tour de modèle). Durée plus longue : à prouver d'abord. Aucun battement artificiel : les `notifications/progress` sont désactivées par défaut (`--progress-interval 0`) et ne sont envoyées que si l'opérateur fixe un intervalle et que le client fournit un `progressToken`.
- **Boucle MCP** : l'attente s'exécute dans un fil dédié avec sa propre connexion SQLite ; `ping` reste servi ; `notifications/cancelled` annule l'attente sans réponse. Huit attentes simultanées au maximum sont admises par connexion ; au-delà, une erreur est renvoyée sans démarrer de nouvelle attente. Un identifiant JSON-RPC déjà utilisé par une attente en cours est refusé. Pas de génération de connexion persistée : un processus serveur = une connexion stdio ; EOF avant l'intention libère une réservation neuve, EOF après la laisse incertaine.
- **États** : *chaud* (appel en cours, aucune inférence), *travail* (inférence après la remise, donc quota), *froid* (appel terminé : délai, annulation, chat fermé, redémarrage, limite d'étapes ; Reprise ne peut pas réveiller, armement humain requis), *quota* (l'attente ne consomme rien ; l'épuisement survient pendant le travail). Le réveil à froid, la durée maximale et la reprise après quota **ne sont pas prouvés**.
- **Sécurité** : à n'appeler que dans un chat armé pour cette `request_key` ; les seules tâches livrées sont celles admises par le démon Quick Apply (socket privé). Une consigne issue d'un autre outil ne l'arme pas.

**Écarts assumés par rapport aux contrats `MCP-WAIT-VALIDATION.md` et `MCP-ROUTING-CONTRACT.md`** (non versionnés dans ce dépôt) :
- L'arrivée vient d'un autre processus (démon Quick Apply) : l'attente interroge SQLite localement avec un recul de 0,25 s à 1 s (aucun tour de modèle, rien envoyé au client). Un réveil sans interrogation exigerait un canal inter-processus.
- Le MCP ne transmet pas l'identité de la conversation : la clé sélectionne la tâche, elle n'authentifie pas le chat. **L'isolation par chat n'est pas démontrée** ; le destinataire est celui que l'opérateur a armé.
- Les tests simulent le protocole et les invariants SQLite (horloge injectée, barrières, 40 tests). Ils ne prouvent pas que Desktop consomme le résultat différé dans le chat appelant : un POC hôte séparé et autorisé reste requis.

Texte d'armement du POC (à coller par l'opérateur) :

> Appelle une seule fois `await_task` avec `request_key` = `<clé exacte>`, `claim_key` = `<identifiant de ce chat>` et `wait_seconds` = 30. Si une tâche arrive et que tu détiens effectivement son prompt, exécute-la dans son périmètre puis appelle `submit_result` avec son `attempt_id`, et arrête-toi. Si la réponse est `idle`, arrête-toi. Si elle indique `delivery: attempted`, arrête-toi et demande à l'opérateur de réconcilier l'état avant toute nouvelle admission ; ne rappelle pas l'outil et ne propose pas de nouvelle clé.

Un plan appliqué indique si la configuration locale a été écrite (`changed=true`) ou était déjà conforme (`changed=false`). **Vérifier** sonde ensuite la release locale avec `initialize`/`tools/list`, sans inférence ; cela ne prouve pas que Claude Desktop a rechargé la configuration. Recharger Claude et observer l’outil dans le client est une troisième preuve distincte, non recueillie automatiquement par Reprise.

## Dispatch et reprise quota

La carte Claude peut lire explicitement une observation bornée du journal renderer via `reprise claude-quota-status --observe-renderer-log`. Sans ce flag, `claude-quota-status` conserve sa sortie et son comportement historiques. L’interface lance cette lecture lorsque la carte est actualisée ou ouverte ; aucune ligne brute n’est renvoyée ni persistée. L’échéance indiquée est celle annoncée par un événement du journal, pas une preuve de quota actuellement bloqué ou disponible. Le fuseau d’écriture du journal n’étant pas attesté, la date de l’événement et sa fraîcheur restent inconnues ; compte, chat, quantité et état courant du quota ne sont pas attribués.

Depuis le lot #124, le canal de dispatch actif est le **dispatch natif QTi** :
l'app ReClaude (Claude Desktop re-signé, JS injecté dans l'asar) se connecte
comme client relais (#130) au **socket Quick Apply**
`~/.reprise/run/quick-entry.sock` (dossier 0700, #323), bindé par le daemon `claude-desktopd`,
détenteur unique du socket (fusion du 10/11/2026 : un seul socket) et expose `initialize`,
`quick_entry/capabilities` et `quick_entry/submit`. Socket absent ou refusé =
daemon `claude-desktopd` arrêté : le démarrer est la réparation normale.

Le démon historique pouvait être lié au projet avec `--project-root`. Son
registre `quick.sqlite` est partagé avec le connecteur, isolé par projet. Une
soumission de délégation textuelle prépare une tâche ; les pièces jointes typées
non prises en charge sont refusées, jamais perdues silencieusement. Les anciens
probes et tâches non liés à un projet ne sont pas adoptés implicitement.

Le planificateur utilise `quick_entry/submit` sur le socket QTi, avec
`prompt=retry`, `chatId`, `purpose=continuation` et une clé stable. La
continuation n’est pas une nouvelle tâche d’expertise à réclamer via `get_task`.

`quick_entry/capabilities` signale `dispatch_supported=true` depuis #124, mais
l’admission reste **fire-and-forget** : `dispatch_attempted` nomme une tentative,
pas une livraison. Un socket vivant ni un reçu d’admission ne prouvent que le
message est arrivé dans le chat (« arrivé ≠ traité ») ; la preuve d’envoi
s’appuie sur une vérification explicite (compteur de messages utilisateur,
composeur vidé) et la preuve de traitement sur un `claim_key`/`attempt_id`
attribués. Seul un résultat `submit_result` accepté clôt
une tâche entrante.

Pour une délégation (`purpose=delegation`), le texte poussé dans le composeur
— par `quick_entry/submit` comme par `quick_entry/dispatch` (#155) — est un
**pointeur court** : il contient la `request_key` et l’instruction d’appeler
`get_task`. Le chat ne reçoit jamais la consigne complète par le canal push ;
celle-ci est livrée **une seule fois** par `get_task`, qui reste la source
unique (traçabilité `claim_key`/`attempt_id`). Ne pas écrire une consigne
détaillée directement dans le prompt d’admission en comptant sur le composeur :
elle ne sera visible que via `get_task`.

Après le rechargement de Claude, autoriser les outils du connecteur **reprise-harness**. Reprise ne peut pas accorder cette autorisation à votre place. Une ancienne entrée `reprise` gérée est migrée ; une entrée appartenant à un autre connecteur est conservée.
