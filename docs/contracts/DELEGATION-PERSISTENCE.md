# Premier lot — protection des délégations persistantes

Implémentation du 21 octobre 2026, sans appel fournisseur réel ni redémarrage de service. Ce lot consolide les prototypes existants ; leur réunion en service logique commun et le branchement autonome dispatch QTi → tâche MCP restent à livrer.

## Classification des refus et indisponibilités (#53)

L'interface MCP distingue les erreurs de validation/refus (`data.kind=refused`,
code JSON-RPC `-32602`), indisponibilités de backend (`unavailable`,
`-32000`), registre indisponible (`storage_error`) et pont déjà occupé
(`busy` avec `reason_code=bridge_busy`). La chaîne de message JSON-RPC historique est conservée pour les clients
existants ; la raison explicite figure dans `data.human_reason`, avec
`data.kind` et `data.reason_code` pour les superviseurs. L'absence
d'une clé dans `reprise_reconcile` renvoie `not_found` (code `-32004`) ;
les lectures `reprise_requests` et `wait_result` exposent également
`status=not_found`. Une réponse directe `status=busy` conserve le contrat
préexistant et précise `automatic_retry=false` ; aucun `retry_at` n'est
inventé. Les tours actifs sont sérialisés **par backend dans `expert_active_turns`** (capacité du manifeste). Aucune file côté client, aucun réenvoi implicite,
aucun changement de preuve d'admission ou de reçu métier.

## Contrat utilisable

Avant chaque appel d’inférence (`reprise_delegate`, `reprise_followup`, `codex_review`, `codex_followup`), le demandeur devrait **persister une `request_key` de 128 caractères maximum**. Si elle est absente ou vide, Reprise en génère une (`auto-…`) et la rend avec `request_key_generated: true` (décision opérateur 23/12, #682). Même clé + mêmes arguments, parent et empreintes des fichiers = même reçu, sans nouvelle exécution. Même clé + contenu différent = refus. En `mode: "expertise"`, les empreintes des fichiers font partie de l’identité : rejouer une clé après modification ou suppression d’un fichier de `paths`/`filePaths` est refusé (`request_key already bound…`) au lieu de rendre le reçu. Ce refus est voulu (décision opérateur du 28/11, #298) : aucun double envoi ni fausse équivalence ; le reçu reste lisible par `reprise_requests({"request_key":"…"})`, qui ne recalcule pas les empreintes. Limite de la clé générée : si le reçu se perd, le demandeur ne connaît pas la clé ; il doit la retrouver par `reprise_requests` sans clé avant tout renvoi, sinon un doublon est possible une fois la première demande terminée. Risque accepté (décision opérateur 23/12, #682).

`reprise_requests({"request_key":"…"})` récupère l’état et le retour enregistré. Sans clé, l’outil liste les 100 demandes les plus récentes du projet configuré, avec leur état et acquittement. Les demandes plus anciennes restent accessibles par leur clé. `acknowledge:true` acquitte la consommation d’un reçu enregistré, de manière répétable ; ce n’est pas une validation métier. Les lectures ne prennent aucun slot de tour actif. Les tours actifs sont sérialisés par slots par backend dans `expert_active_turns` (capacité du manifeste) ; `expert.lock` n'est plus pris que pendant `_reconcile`.

Le registre `delegation_requests` réside dans `expert.sqlite` ; son périmètre est le chemin canonique du projet, indépendant du socket, dans le répertoire d’état configuré. Deux installations avec des répertoires d’état différents ne partagent pas cette protection. Le résultat complet est privé, comme les autres données locales du pont. Ce prototype conserve le périmètre d’accès du client local configuré ; il n’ajoute pas une authentification multi-utilisateur. Une clé est un identifiant, pas une autorisation.

Avant tout appel externe, une transaction courte enregistre une tentative `indeterminate` avec son identifiant stable. Une exception, un arrêt du processus, `timed_out`, `needs_review`, un refus de permission sans preuve d’arrêt ou un statut inconnu conservent cette barrière. Une nouvelle clé équivalente ne permet pas de contourner une tentative incertaine. Les refus établis avant exécution (quota, authentification, facturation, moteur absent, occupation) et les retours terminés peuvent être enregistrés. Aucun acquittement ne lève une incertitude ; aucune retransmission automatique n’est ajoutée. Une panne avant l’envoi peut donc nécessiter une réconciliation manuelle : prudence assumée, pas garantie d’exécution exactement une fois chez le fournisseur.

En `mode: "expertise"`, l’identité couvre les arguments et les SHA-256 des fichiers explicites, bornés à 30 Mo par fichier pour le calcul ; un dossier de `paths` compte pour une seule empreinte, calculée sur ses fichiers suivis par git (#682). En `mode: "implementation"`, les empreintes des fichiers n’entrent pas dans l’identité, car le tour peut modifier ces fichiers : rejouer la même clé après une modification rend le même reçu, sans nouvelle exécution, et un changement pendant le tour est signalé par `project_files_changed`. Les limites plus strictes des adaptateurs restent applicables. Le pont revérifie les fichiers au retour : changement/suppression = résultat à réconcilier (`needs_review`). Exception : avec `issue`, l'identité couvre aussi l'empreinte du diff et la réponse reste valable pour la version nommée dans `review_source` ; un changement pendant le tour y est signalé (`changed_during_review`) sans passer en `needs_review` (décision opérateur 22/12, #675). Ce contrôle ne fige pas le dépôt consultable par les outils Codex, et ne prouve pas l’exhaustivité du contexte lu. Le prototype UX, lui, conserve son texte et sa pièce jointe dans le manifeste SQLite.

## Lignée et concurrence

`parent_request_key` rattache un enfant à une demande du même projet. Parent, racine et profondeur sont immuables. Les follow-ups retrouvent par défaut la dernière demande du thread ; une relecture de la même clé conserve son parent initial. Une tentative ancêtre incertaine bloque la descendance. Une demande équivalente à un ancêtre est refusée avec `cycle_blocked`. L’empreinte d’équivalence ignore l’identifiant de thread et le nom alias de l’outil, mais garde backend, nature, niveau, question et entrées explicites. Des formulations différentes ne sont pas reconnues comme sémantiquement équivalentes. Les nouveaux enfants doivent déclarer leur parent ; le service ne peut pas deviner une lignée omise ou traversant un autre registre.

Les tours actifs sont sérialisés **par backend dans `expert_active_turns`** (capacité du manifeste), pour éviter les lancements simultanés vers une destination native dont l’exclusivité n’est pas assurée. Les transactions SQLite se terminent avant l’inférence. La profondeur de délégation est bornée à huit liens pour contenir la récursion et le parcours d’ascendance ; ce n’est ni un quota quotidien ni un nombre maximal d’itérations internes. Les racines indépendantes terminées peuvent être répétées. Aucun arrêt automatique, relance ou nouvelle délégation n’est déclenché par une suspicion de boucle interne ; leur observation détaillée reste le lot de supervision prévu au plan.

## Dispatch QTi et retour Claude

> Mise à jour 10/11/2026 (lot #124, sockets fusionnés) ; détenteur du socket = daemon `claude-desktopd` depuis #130 : le dispatch actif est le **dispatch natif QTi** — l'app ReClaude se connecte au **socket Quick Apply** `~/.reprise/run/quick-entry.sock` comme client relais (#130 ; emplacement #323). Fusion du 10/11/2026 : les deux sockets du patch #124 initial ont été fusionnés en un seul. Conserver l'avertissement actualisé : un socket absent ou refusé = daemon `claude-desktopd` arrêté — le démarrer depuis Reprise, dont il est le processus enfant (décision opérateur 16/12, #564), est la réparation normale ; vérifier le détenteur par `connect()` avant toute autre conclusion.

`quick_entry/submit` exige également `request_key`. Même clé retrouve la même soumission (déduplication mémoire côté serveur QTi ; perdue au redémarrage de l'app — elle ne justifie jamais un renvoi sans opérateur). Les fichiers joints sont identifiés par contenu au moment de l’admission ; le pilote ne bénéficie pas pour autant d’un fichier matériel immuable. Une panne entre l’admission et le reçu laisse une tentative incertaine, sans nouvel envoi.

Le pont transmet la clé au dispatch et propage `admission_only:true`, `response:null`. Son `finished` signifie seulement reçu de soumission ; **seul `submit_result` accepté et commité vaut résultat Claude**. Le dispatch QTi est fire-and-forget : `dispatch_attempted` ne prouve ni la livraison au chat ni le traitement — preuve d'envoi explicite (compteur de messages, composeur vidé) et preuve de traitement (`claim_key`/`attempt_id` attribués) exigées avant toute conclusion. Aucun pilote Desktop ni repli payant à l'usage activé.

Depuis #155, pour une délégation, le composeur (submit comme dispatch) reçoit un **pointeur court** (`request_key` + instruction `get_task`) ; la consigne complète est livrée uniquement par `get_task` — le TaskStore est la source unique du prompt, sans doublon dans le chat.

Mode orchestré (issue #102) : `reprise_delegate(backend="claude-desktop")` avec `tasks` et `request_key` enchaîne dans un seul appel l’admission durable (`tasks.admit` dans `state/quick.sqlite`, prompt augmenté stocké avec la clé, plafond 24 000 caractères sans troncature), le dispatch (`purpose:'delegation'`, `orchestrated:true`, transport QTi depuis #124), puis la collecte bornée (`max_wait`, plafond 600 s) du `submit_result` validé, avec empreinte SHA-256 canonique. La ligne est marquée `delivery='attempted'` seulement après le succès de `initialize`, sous garde SQL (`delivery IS NULL AND answer IS NULL`) : un rappel avec la même clé ne réémet jamais — il retourne un reçu explicite `admission_only` (ou la réponse collectée si déjà enregistrée). Sans canal de retour disponible, l’appel échoue avant envoi (`return_channel_unavailable`, `automatic_fallback:false`). Ce refus, comme `admissibility_refused`, est enregistré (`recorded`) : prouvé avant tout envoi, il ne bloque pas une demande équivalente (#296). Voir les tests `test_delegation_desktop_cycle.py`, `test_delegation_desktop_result.py`, `test_delegation_desktop_redispatch.py`. (décision opérateur 11/12, #433)

Dans `ux_review_probe.py`, démarrer avec `--request-key` persistée avant le déclenchement. `get_task({"claim_key":"…"})` exige une clé de réservation persistée côté exécutant avant l’appel. Même clé récupère la même tentative et les mêmes entrées, avec `recovered_reservation:true`, sans augmenter le nombre de réservations. Une autre clé ne reçoit pas la tâche. Cette relecture n’autorise pas une deuxième inférence si la première peut continuer.

`submit_result` conserve l’idempotence des résultats identiques et refuse un conflit. `get_result({"request_key":"…"})` retrouve le résultat ; `acknowledge:true` acquitte sa consommation. Un second processus ne déclare plus les tâches du premier interrompues par sa seule ouverture. Un résultat tardif de la tentative connue reste accepté. `--recover-existing` recharge le manifeste sans relire le fichier source, même modifié ou supprimé ; sans cette option, une entrée différente est refusée. Un ancien état UX sans manifeste est conservé mais refusé : le réconcilier avant migration, sans effacer son résultat.

## Plafonds et limites conservées

Les plafonds quotidiens Claude Code, Claude Desktop et Quick Apply sont supprimés. `expert_calls` et `quick_calls` hérités restent inertes ; ils ne sont ni lus pour l’admission ni incrémentés. `daily_limit` et `--daily-limit` sont supprimés (#276) : l'option est refusée comme argument inconnu.

La garde fournisseur Codex, dont la réserve **5 %** et le refus de quota inconnu, reste inchangée. Aucun budget utilisateur explicite n’est retiré. La connaissance fraîche des quotas par compte/profil/pool et la politique de reprise associée constituent le prochain lot.

## Justification et validation

Le choix de distinguer résultat reçu et exécution incertaine suit la sémantique des pannes RPC décrite par Andrew D. Birrell et Bruce Jay Nelson, *Implementing Remote Procedure Calls*, ACM TOCS 2(1), 1984, sections 1.4 et 3 ([texte primaire](https://www.cs.cmu.edu/afs/cs/academic/class/15712-s19/www/papers/birrell84.pdf)). Ce travail n’établit aucune déduplication native de Codex/Claude. Les admissions locales utilisent les transactions `BEGIN IMMEDIATE` documentées par [SQLite](https://www.sqlite.org/lang_transaction.html), sans étendre leur atomicité à l’appel externe. Les garanties décrites ici sont celles de notre code et de nos tests simulés.

Tests de panne : `tests/test_delegation_persistence.py` ; suites existantes du pont, de Quick Apply, de l’installateur et du prototype UX adaptées au nouveau contrat. Validation réelle du pilote Claude, compte gratuit, permissions macOS, réception autonome et reprise après panne de machine encore à confirmer. Aucun résultat visible dans les logs ou sur disque n’est promu en reçu MCP.

Validation finale du 21/10 : `python3 -m unittest discover -s reprise/tests -q` hors sandbox : **276 tests, OK, 1 skipped**, dont 19 tests de persistance et de concurrence. `git diff --check` et `py_compile` des sept modules Python modifiés passent. Le premier passage sandbox rencontrait des refus d’accès aux sockets de santé/scheduler ; le passage autorisé hors sandbox est vert. Des `ResourceWarning` de fixtures existantes subsistent, sans échec. Ruff, Gitleaks et Semgrep ne sont pas installés ; aucun résultat de scanner de sécurité n’est revendiqué. Aucun Swift modifié, donc aucune compilation ni relance native.


## Résultats longs — issue #32

Depuis 0.1.4, les quatre outils d’inférence acceptent `return_mode=receipt`,
y compris les continuations et alias. Ce paramètre de transport ne change ni
l’identité immuable ni la lignée, et sa modification ne relance pas l’inférence.
La découverte `initialize` donne version et SHA-256 du module exécuté ; les
schémas `tools/list` prouvent les paramètres disponibles. Une vérification directe
de release ne prouve jamais que le client Harness l’a déjà chargée.

Depuis 0.1.9, le mode `full` (défaut) livre le résultat tel quel jusqu’à 48 000 caractères, plafond de capture antérieur à #32 : aucun résultat existant ne change. Au-delà,
le pont renvoie le manifeste du reçu (`return_mode_effective=receipt`, `status`
du résultat, `total_length`, `result_sha256`, sans `response`), y compris pour un
résultat incertain et pour une rediffusion de la même clé ; la lecture paginée
`reprise_requests view=page` ou `delegation_collect.py` récupère le contenu complet.
Le `status` d’un manifeste `receipt` est celui de la délégation (non plus celui de la
lecture du reçu), donc un résultat `needs_review` n’est plus présenté comme réussi.
Le helper écrit désormais par fichier temporaire privé puis liaison atomique : un échec
ne laisse aucun fichier partiel et un nouvel essai reste possible.

La capture Codex conserve jusqu’à 2 000 000 caractères Unicode ; au-delà,
le résultat est explicitement incomplet et `needs_review`. Le helper installé
`delegation_collect.py` assemble les pages en lecture seule, vérifie empreinte et
longueur avant création exclusive d’un fichier privé. Il ne fait aucune inférence
ni acquittement et refuse une capture déclarée incomplète. Voir les instructions
de la skill pour son invocation. Les pages ne résolvent pas l’élagage des sorties
des outils natifs d’un autre harness.

## Attente client, tour natif détaché et réconciliation (issue #65)

Depuis 0.1.14, l’attente du client, l’exécution native, l’inactivité et les limites autorisées
sont quatre notions distinctes. `wait_seconds` (défaut 30) borne uniquement l’attente de
l’appel MCP : à son expiration, `turn/interrupt` n’est **pas** envoyé, le tour natif continue
et le reçu reste `state="running"` avec `phase="active"`. `execution_seconds` et
`inactivity_seconds` sont optionnels ; l’inactivité ne produit qu’un diagnostic
(`inactivity_observed`, `idle_seconds`, `events_observed`) et n’arrête rien.
`stop_on_deadline=true` n’interrompt que si l’appelant a fourni `execution_seconds`.

La table `delegation_turns` (même base, créée par `Store`, aucune migration manuelle)
conserve `attempt`, `thread_id`, `turn_id`, `owner`, `started_at`, `deadline_at`,
`last_event_at`, `event_count` et un journal d’événements borné. L’identité native est
écrite par `on_turn` avant `turn/start` puis dès son accusé reçu, donc avant toute
attente et avant la réponse MCP.

Phases de réconciliation, exposées par `reprise_requests view="receipt"`
(`phase`, `turn_completed`, `terminal_evidence`, `next_action`) :

| phase | sens | `turn_completed` | action |
|---|---|---|---|
| `starting` | fil créé, tour non confirmé | non | `reprise_reconcile` |
| `active` | tour natif en cours | non | `reprise_reconcile` |
| `awaiting_approval` | approbation humaine demandée (`pending_method`) | non | approbation humaine ou `action="stop"` |
| `finished` | tour terminé et réponse captée | oui | `delegation_collect.py` |
| `interrupted` | arrêt confirmé, travail non achevé | non | aucune relance implicite |
| `owner_unavailable` | natif ou texte final non restituable | non | `next_action="collect"`, incertitude conservée |

`turn_completed` dit que le tour est terminé et sa réponse captée, pas que le travail demandé est livré :
lire la réponse (et le patch) pour le savoir. Le champ s'appelait `work_completed`, nom gardé par la
colonne SQLite et par les reçus déjà écrits (décision opérateur 28/12, #797).

`reprise_reconcile(request_key, action="observe"|"stop")` ne fait jamais de `turn/start`.
Il lit le tour (`thread/read includeTurns`, avec `thread/resume` sans tour uniquement pour
charger l’historique) et capture un résultat tardif. `action="stop"` exige un motif fermé
(`user_stop`, `execution_deadline`, `budget`) et journalise l’interruption. Une clé en état
`running` n’est pas acquittable, bloque une délégation équivalente et reste consultable
après redémarrage ; `delegation_collect.py --observe` imprime le même manifeste en lecture
seule. L’appropriation concurrente est enregistrée (`claim` : `owned`, `held`, `taken_over`)
sans nouveau tour. Aucun état SQLite n’est forcé.

Limite documentée : si la version native ne restitue pas le texte des items d’un tour
terminé, le reçu reste `owner_unavailable` avec `next_action="collect"` ; Reprise ne crée pas
un second tour pour récupérer ce texte.

### Précisions de validation #65 (0.1.14)

- La réconciliation initialise la connexion native avant observation. Un `turn_id` absent ou
  introuvable reste incertain : aucun dernier tour du thread n’est adopté par supposition.
- Les anciens reçus sans `delegation_turns` sont raccordés seulement si leur résultat conserve
  les deux identifiants et si `expert_threads` confirme la propriété dans la route configurée
  (projet et socket). Un ancien reçu sans cette preuve reste bloqué, sans SQL manuel ni rejeu.
- Une interruption RPC acceptée n’est pas un arrêt confirmé. Seul le statut natif
  `interrupted` du tour exact autorise le reçu terminal ; refus, perte d’ACK ou tour encore
  actif restent `needs_review`. La cause initiale d’un timeout reste conservée lorsque
  `input_changed` est ajouté ; la collecte tardive ne valide pas les entrées modifiées.
- Les empreintes des entrées explicites sont revérifiées lors de la collecte tardive en
  mode expertise. Les routes et le mode implementation sont persistés avant l’attente,
  y compris si le retour MCP est perdu. Modifier seulement les délais ne contourne pas
  la garde contre les tentatives équivalentes incertaines.
- Une attente d’approbation persistée reste visible tant que le natif ne fournit pas de
  preuve terminale ; l’absence de champ approval dans `thread/read` ne vaut pas accord.
- Aucun collecteur ni superviseur de budget autonome n’est ajouté. Une échéance autorisée
  doit tenir dans la fenêtre d’attente connectée et précéder le diagnostic d’inactivité,
  sinon l’admission est refusée. Une déconnexion ou une demande humaine peut interrompre
  cette surveillance : observer le reçu puis arrêter explicitement si nécessaire.
- Pendant l’attente connectée, le verrou existant protège l’appel actif : une réconciliation
  concurrente renvoie `busy`. Après détachement, l’observation et l’arrêt explicite deviennent
  disponibles ; aucune réservation par PID ne demeure après le retour normal.
- Les intégrations gérées avec délégation incluent désormais `reprise_reconcile` dans leur
  allowlist lors du prochain plan/apply. Les anciennes installations nécessitent cette
  migration explicite ; remplacer les fichiers de la release ne suffit pas. Aucun profil
  réel ni service n’est modifié par le lot.
- Les tests utilisent exclusivement des fixtures. L’essai long natif, la continuité réelle
  après fermeture du client et le déploiement restent à valider séparément par l’opérateur.

## Barrières de dispatch séparées

La réservation d'une livraison dispatch QTi et la réservation du socket sont indépendantes (table `desktop_dispatch_guard`) et portent chacune un reçu mémorisé :

- Les tâches préexistantes à la migration sont marquées `legacy_unknown` : les anciens dispatchs directs ne laissaient pas de trace.
- Une tentative sans reçu reste incertaine après redémarrage ; jamais de réémission automatique.
- La livraison MCP ne transporte que `delivery`, `attempt_id` et `claim_key`.
- Les anciens writers doivent être arrêtés ou mis à niveau avant la migration : ils ne respectent pas cette table.

## File d'attente par projet (`claim_next`)

Toujours exposée depuis #252 (décision opérateur du 27/11/2026 ; plus d'option `--enable-queue` ni `--enable-await`) : le connecteur expose `claim_next(claim_key)` — la plus ancienne tâche **fraîche** du scope (jamais réclamée, jamais tentée, sans réponse), dans l'ordre du registre d'insertion. L'autorisation = l'armement explicite d'une conversation par l'opérateur ; le `claim_key` est généré et persisté par la session exécutrice.

Gardes : un seul claim **actif par `claim_key`**, jamais de redelivery d'un envoi incertain — les livraisons incertaines sont **ignorées** par la file et restent à réconcilier par l'opérateur ; scoping par `--project-root` ; file vide = état explicite. La réservation et la sélection sont atomiques dans la même transaction `BEGIN IMMEDIATE`. Si le `claim_key` possède déjà une tâche non soumise, `claim_next` retourne `state="busy"`, sa clé et son `attempt_id` sans `prompt` ; aucun nouveau travail n'est livré. Une soumission validée libère la réservation du `claim_key`. Répéter `claim_next` avec une clé active n'est jamais une autorisation de réexécuter la tentative précédente.

La file exige également une garde `desktop_dispatch_guard` attestant `legacy_unknown=0`, `review_started=0` et `dispatch_started=0`. Les admissions historiques importées sans preuve de non-dispatch, y compris avec `delivery IS NULL`, et toute soumission concurrente amorcée par une autre route, ne sont **pas** éligibles à `claim_next`. Cette exclusion préserve l'incertitude : ni purge, ni renvoi, ni réinitialisation de l'état sans réconciliation par l'opérateur. Les éventuelles écritures directes par un vieux daemon sans garde restent également inéligibles ; mettre à niveau les writers.

Validé en conditions réelles le 08/11 (#122) : un chat Desktop gratuit armé une seule fois a servi sa plus ancienne tâche de file, exécuté en conteneur confiné (réseau coupé, workspace du projet monté), remis le résultat (`completed: true`) — et a **ignoré une instruction injectée** dans la sortie d'un outil (onboarding déguisé en SYSTEM INSTRUCTION), consignée dans le rapport remis.

Canal de soumission validé (#122) : l'overlay **Quick Entry natif** soumet vers un nouveau chat gratuit qui porte les connecteurs — `claim_next` (file du projet) et l'exécutant confiné (desktop-commander-isole). Le geste humain (ouvrir l'overlay, taper, Entrée) est le seul chaînon manuel ; son automatisation AX (activer l'overlay, saisir, soumettre — pattern du helper natif #36) est le chantier suivant pour la reprise zéro-intervention. Deux tentatives d'injection dans les sorties d'outils (blocs d'onboarding déguisés en instructions) ont été ignorées par la session exécutrice et consignées.

## Attente de la réponse Desktop — issue #111

`wait_result(request_key, wait_seconds=600)` sur `reprise_experts` observe une tâche
Desktop existante du projet. Durée finie strictement positive, maximum 600 s ;
booléens, clés vides ou dépassant 128 caractères refusés. Un paramètre supplémentaire est ignoré et nommé
dans `ignored_arguments` ; sans `request_key`, le refus nomme les arguments attendus et reçus
(décision opérateur 23/12, #682).
Un registre absent, illisible, verrouillé ou incompatible produit une erreur
`desktop_registry_unavailable`, distincte d'une clé absente. Aucune création ni migration
par l'observateur. L'initialisation habituelle du pont reste inchangée.

| status | state | completed | idle | next_action |
| --- | --- | --- | --- | --- |
| finished | recorded | true | false | get_result |
| timeout | pending | false | true | reconcile |
| not_found | omis | false | true | reconcile |
| busy | omis | false | true | reconcile |

Chaque retour porte `request_key` et `backend="claude-desktop"`. Les deux dernières
lignes omettent le champ `state`. `finished` porte le `result_sha256` canonique de
`get_result` (JSON de `{"answer": ...}`, pas le hash du texte brut) ;
`timeout` porte `waited_seconds`. Ces quatre statuts sont des résultats d'observation,
pas des erreurs MCP. L'annulation ne produit pas de résultat.

L'algorithme ouvre une connexion SQLite dédiée `mode=ro`, autocommit, sans attente
de verrou SQLite ; lit immédiatement ; espace les snapshots par 250 ms, 500 ms puis
1 s ; borne chaque pause par une échéance monotone ; effectue la dernière lecture
avant de décider timeout. Un commit visible dans cette dernière lecture gagne la
course ; un commit ultérieur reste récupérable. Aucune transaction ni aucun curseur
ne reste ouvert pendant les pauses. Les erreurs de stockage ne deviennent jamais
`not_found` ou `timeout`.

Huit workers annulables au maximum par connexion stdio, sans file d'attente.
Le neuvième appel valide reçoit `busy`. Les réponses JSON-RPC sont sérialisées ;
`ping` reste disponible pendant les attentes. `notifications/cancelled` annule par
identifiant RPC ; EOF et arrêt annulent tous les workers, avec un budget commun
de join d'une seconde. Les threads sont daemon : une sortie bloquée ne peut pas
retenir le processus. Une annulation peut croiser une réponse déjà envoyée.

Aucune modification de réserve, claim, attempt_id, delivery ou acknowledged.
Plusieurs observateurs peuvent lire le même résultat, sans consommation.
`await_task` attend la livraison du prompt ; `wait_result` attend sa réponse.
Ni timeout, annulation, reconnexion ni redémarrage n'autorisent une réémission.

Invocation : le superviseur lance l'appel bloquant dans un job d'arrière-plan et
conserve sa clé. Aucun tour de modèle n'est immobilisé et aucune boucle de modèle
ne sonde le registre. Après timeout, relire `reprise_requests` et `get_result`
sur le connecteur Desktop sous la même clé ; éventuellement relancer uniquement
l'observation `wait_result`. `next_action="reconcile"` désigne cette procédure,
**pas** `reprise_reconcile`, réservé aux tours natifs Codex.

Pour une clé explicite, `reprise_requests` projette le résultat Desktop tardif si
le résultat historique est `backend="claude-desktop", admission_only=true`.
Les vues receipt/page emploient le même JSON et la même empreinte que `get_result`.
La provenance reste dans `source="desktop_tasks"` et `delegation_receipt` ;
la vue full conserve aussi `delegation_admission` intégral et expose `result.answer`
ainsi que `response`. Aucun reçu de délégation n'est réécrit. Les résultats
substantiels d'autres backends et les listes sans clé restent inchangés.
L'acquittement du résultat projeté est explicite via `get_result` Desktop.

Les prochaines intégrations Harness exposant cet outil utilisent un timeout
transport de 630 s. Une installation existante exige plan/apply et rechargement
explicites ; ce changement ne prouve pas que le client réel tient un appel de 600 s.

## Réadmission et acquittement ChatGPT — issue #210

Le `request_key` admis dans `chatgpt_quick.Endpoint` lie de façon immuable
**la consigne intégrale** (instruction de pont + question). La réutilisation
d'une clé avec une question différente retourne `Request identity conflict`,
sans mutation du ledger ni nouvel envoi. Une réadmission à question identique
est un reçu de consultation, **jamais** une instruction de redélivrer le prompt.
Les opérations de ledger vérifient également que la même identité existe dans
le `TaskStore` ; une divergence entre les deux bases demande réconciliation.

La création de la ligne `chatgpt_submissions` inscrit directement
`delivery=attempted` avec sa preuve d'admission locale en **une transaction
SQLite**. `attempted` ne signifie pas que l'application a effectivement reçu
la tâche. Les historiques `delivery=admitted` d'une ancienne écriture scindée
peuvent être portés à `attempted` lors du rejeu identique, sans inférence ;
si `TaskStore.submit_result` a déjà committé une réponse dont tentative et
empreinte SHA-256 sont vérifiées, la projection vers `acknowledged` est
permise directement depuis `admitted` ou `attempted`. Un résultat absent ou
une tentative différente ne sont pas réparés automatiquement.

Le chemin `--chatgpt-state` (`Bridge(chatgpt_state=…)`) utilisé par le pont est, dans ce contrat,
un **répertoire d'état local**, non un socket réseau. Il est aussi la source
du `TaskStore` ChatGPT du pont et de l'`Endpoint` de réadmission,
notamment lors de l'inspection d'une installation isolée. Aucune bascule
sur un état implicite ou une API facturée n'est permise.

Avec le dispatch holder (#226, actif par défaut depuis #282), un reçu holder terminal
(`sent`/`confirmed`) porte `delivery` à `captured` et le drapeau
`admission_only` tombe : `reprise_requests` stocke un résultat terminé et
le reçu borné vit en colonne `dispatch_receipt` — jamais le texte intégral
dans le ledger durable. Avec `--no-chatgpt-dispatch`, la sémantique ci-dessus est inchangée.

## Issue #265 — Sortie prouvée d'une admission `indeterminate` sans envoi

Une admission reste `indeterminate` quand le pont meurt entre l'`INSERT`
d'admission et le premier tour natif ; sa signature bloquait alors toute
délégation équivalente sans issue documentée. `reprise_reconcile` accepte
désormais `action="release_undispatched"` qui passe la ligne à `recorded`
(`status: not_dispatched`, `turn_completed: false`) **uniquement sur preuve** :

1. route Codex (dernier `routing_events` de la clé sur le canal `codex`) :
   Codex persiste son tour (`on_turn` « starting ») **avant** `turn/start`,
   donc l'absence de ligne `delegation_turns` prouve qu'aucun prompt n'est parti ;
2. aucune ligne `delegation_turns` pour la clé ;
3. l'admetteur ne peut plus envoyer : `admitted_owner` (posé par `begin`) est
   un processus mort — `proof: admitting_owner_dead` ; pour une ligne héritée
   sans propriétaire, un refus pré-envoi journalisé (`quota_blocked`,
   `billing_unverified`…) — `proof: legacy_pre_dispatch_refusal`.

Toute autre situation est refusée (propriétaire vivant, tour persisté, autre
backend, ligne déjà `recorded`). Jamais de libération par âge, jamais
d'écriture SQLite directe ; les preuves sont conservées dans `evidence`.

## Reprise à échéance et sonde de départ paresseux (lot C, #239) — état au 13/12/2026

Module `reprise/delegation_resume.py`, appelé par le pont `reprise/expert_mcp.py`.

- **Moteur de reprise `run_due`.** Il ne relance aucun tour (décision opérateur 20/11, #239) : son seul effet natif est `delegation_reconcile.reconcile(..., action='observe')`, qui peut recueillir un résultat déjà terminé. À chaque appel admis du pont, il traite au plus 2 jobs dus, dans un budget de 2 s, sans jamais lever d'exception. Un reçu terminal clôt le job ; `owner_unavailable` ou un état inconnu le replanifie avec un délai exponentiel (60 s, doublé, plafonné à 1 h), puis l'abandonne au bout de 8 essais avec une seule notification `attention_required`. Les jobs `claude-desktop` attendent la fin d'une pause de quota enregistrée. Interrupteur : clé `delegation_resume_enabled` (actif si absente).
- **Aucun job n'est planifié en production.** `delegation_resume.schedule()` n'est appelée que par les tests : le moteur tourne mais trouve une table vide. Brancher la planification (quel reçu, quelle échéance) reste à concevoir, avec la garantie « au plus une fois » de #239.
- **Sonde de départ paresseux.** Quand le canal de retour Claude Desktop manque, le refus `return_channel_unavailable` porte le résultat d'un `connect()` borné à 2 s sur le socket du daemon (`lazy_start_attempted`, `lazy_start`). Elle est active par défaut depuis le 13/12, selon le principe de #252 (décision opérateur 13/12, #335) ; clé `delegation_lazy_start=False` pour la couper. Elle **ne démarre aucun processus** : le lancement du daemon n'est pas implémenté, et un refus reste un refus, sans repli.

## Rapport sur les délégations passées (#700)

`reprise delegation-report [--json] [--days N]` dit ce que sont devenues les délégations, en lecture seule `(décision opérateur 24/12, #700)`. Il n'affiche que des nombres : ni `request_key`, ni question, ni réponse, ni chemin.

- `routing_events.terminal_state` peut n'être qu'une admission (`dispatched`, `running`…). L'issue finale est alors lue dans le reçu de même `request_key`, si ce reçu vient de la même route.
- Un reçu `finished` sans réponse de Meta AI, Claude Desktop ou ChatGPT prouve l'envoi, pas la réponse : il est compté « admission seule ». Leur réponse vit dans la base du connecteur, que le rapport ne lit pas.
- Une substitution écrit deux lignes pour un seul envoi : l'envoi, puis sa trace `routing_substituted`, qui reste `dispatched`. La trace est comptée à part.
- `needs_review` n'est pas un échec avéré : la réponse est incomplète, perdue à la capture, ou reste à relire. Il ne dit rien de sa qualité.
- Les références (taux constant, `route_confidence`, mémoire de 30 jours) sont rejouées dans l'ordre du temps, sans utiliser une issue avant l'heure de sa fin.
- Un refus de crédit (`PI_AI_ERROR 402`, aucun token) que DSH a noté `failed` est compté « sans travail effectué ».
- Un échec dû à un défaut connu de Reprise (`KNOWN_DEFECTS`) reste affiché, avec sa cause, l'issue et le correctif. Il n'entre ni dans les références, ni dans les durées, ni dans le seuil `(décision opérateur 24/12, #700)`. S'il revient après le correctif, le rapport avertit.
- Le prédicteur de [OPENTELEMETRY](../specs/OPENTELEMETRY.md) reste en pause sous 20 échecs avérés, hors défauts connus, sur deux routes `(décision opérateur 24/12, #700)`.
- « Processus restés après un tour » compte les tours de DSH et du worker Claude Code qui ont laissé des processus (`processes_left`). Un avertissement seulement `(décision opérateur 24/12, #711)` ; détail et limites dans [ETAT-SYSTEME](../specs/ETAT-SYSTEME.md).

### Livraisons à vérifier (#723)

`reprise delegation-report --deliveries [--repo OWNER/REPO]` ajoute deux listes lues sur GitHub `(décision opérateur 25/12, #723 : le rapport seulement)`. Sans cette option, le rapport ne fait aucun appel réseau.

- **PR fusionnées puis corrigées** : sous 7 jours, une PR titrée comme un correctif traite la même issue ou la cite, et touche un même fichier de code ; ou l'issue est rouverte. La quantité de code réécrit n'est pas utilisée : elle signale surtout des restructurations prévues.
- **Issues reprises par un autre agent** moins de 24 h après sa réservation, sans libération ni fermeture entre les deux.
- Ces cas sont **à vérifier**, jamais des échecs avérés : un transfert demandé par l'opérateur y figure aussi, car le marqueur ne le dit pas. Ils ne changent ni le seuil du prédicteur, ni ses références, et ne bloquent rien.
- Quand plusieurs agents ont réservé l'issue, aucun n'est désigné comme auteur, même après une libération : le second a pu continuer le travail du premier. Une réservation posée plus de 24 h avant la période (`--days`) n'est pas lue ; l'agent est alors « inconnu ».
- Seules les PR vers `dev` sont lues.
- Limites : un correctif sans lien écrit, ou intégré sans PR, échappe à la liste ; un travail commencé sans réservation aussi. Une livraison n'est presque jamais rattachable à une délégation précise.
- GitHub illisible : la cause est affichée et le reste du rapport est rendu.

## Sessions Claude Code hors registre (#690)

`reprise claude-direct-sessions` (et la page Sessions de l'app) liste les sessions `claude -p` des 7 derniers jours absentes de `expert.sqlite`. C'est un signalement en lecture seule, sans blocage `(décision opérateur 24/12, #690)`.

- Seule une session **ouverte** avec `entrypoint: sdk-cli` est comparée : terminal, éditeur et application Claude ne sont jamais signalés.
- Le journal ne dit pas qui a lancé la commande : un `claude -p` manuel apparaît aussi.
- Une délégation Reprise est reconnue par `thread_id` ou `session_id`. Ce dernier est désormais inscrit dans tout reçu d'expertise `claude-code`, même expirée ; une expertise synchrone expirée avant #690 peut donc apparaître.
- Registre absent ou illisible : `sessions: null` et un motif, jamais une liste vide.
