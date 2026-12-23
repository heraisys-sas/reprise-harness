# Organisation des harness et continuité du travail

Décisions utilisateur du 24 octobre 2026. Contrat de conception ; les capacités ci-dessous ne sont pas déclarées implémentées par ce document. Référence : issue #58. Complète les contrats de [passation](HANDOFF-CONTRACT.md), [clarification](CLARIFICATION-CONTRACT.md) et [supervision](HARNESS-SUPERVISION-ARCHITECTURE.md).

## Rôles configurables par dépôt

| Responsabilité | Affectation initiale souhaitée | Limite |
|---|---|---|
| Supervision et configuration | Reprise | L’application Mac n’est pas un service distant toujours disponible |
| Hyperviseur | DeepSeek Harness / ASI1 | Trie, attribue, suit et demande des précisions ; ne résout pas seul les conflits structurants |
| Référent technique principal | Codex | Privilégié pour expertise, code complexe, conflits et revue sensible ; modèle adapté au lot |
| Worker distant permanent | IronClaw | Traite les issues courtes autorisées et conserve checkpoints/résultats |
| Contre-revue ciblée | Claude | Selon capacité/disponibilité prouvées ; pas une étape systématique |

Le modèle de rôles par dépôt (opérations gh + périmètre + actions locales) est en révision dans #307 (29/11) ; la présente table reste l’affectation initiale jusqu’à cette mise à jour. Depuis le 10/12, ces responsabilités sont tenues par des personas affectés par phase (section suivante).

Le rôle est attribué explicitement au couple harness/profil ; le modèle peut changer sans perdre le rôle. Depuis le 10/12, ce couple est porté par un persona (section suivante) (décision opérateur 10/12, #411 [Q2](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7602759871)). Porter l’abonnement principal motive une préférence économique, pas une compétence garantie ou de nouvelles permissions. Ces affectations sont des valeurs initiales de cette installation, pas des constantes universelles.

Dans l’onglet « Dépôts » attendu par #57 (rouvert le 12/11 : non livré, registre de projets seul en place via project_registry.py), choisir hyperviseur, référent technique et worker, puis afficher capacités, disponibilité et droits séparément. L’installation réutilise inspect/plan/apply/verify/remove et les instructions gérées ; aucun nouveau moteur de politique ou cascade d’orchestrateurs.

## Projets, phases et personas — mise à jour des 10 et 11 décembre 2026

Décisions opérateur Q1 à Q9 de #411, détaillées dans `docs/specs/REPRISE-PROJECTS-UI.md`. Contrat de conception : lots #416–#421 livrés dans `project_registry.py` et `dsh_expert.py` (lots #416 à #421).

- **Deux niveaux de gabarits.** Un *gabarit de projet* définit les phases de vie (par défaut : Cadrage, Prototype, MVP, Stabilisation, Maintenance) ; un *gabarit de cycle* définit les étapes que parcourt chaque livrable, dérivées de `docs/specs/WORKFLOW-REPRISE.md`. Les deux sont modifiables par projet (décision opérateur 10/12, #411 [Q1](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7602694739)).
- **Persona.** Un rôle est tenu par un persona : harness, modèle préféré, spécialité, consignes stables et chaîne ordonnée de routes de secours (section suivante). Le rôle (#307) garde seul les droits : opérations gh, périmètre, actions locales. Les droits d'un persona sont ceux du rôle requis par l'étape qu'il tient, jamais ceux du persona lui-même (décision opérateur 10/12, #411 [Q2](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7602759871)).
- **Un orchestrateur par phase.** Chaque phase peut désigner son orchestrateur. Ce sont des affectations successives dans le temps, pas une cascade d'orchestrateurs : une seule phase est courante pour un projet (décision opérateur 10/12, #411 [Q1](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7602694739)).
- **Héritage avec surcharge.** Le projet porte une table étape → persona par défaut ; chaque phase en hérite et ne surcharge que ce qui change. L'interface affiche l'origine de chaque affectation (hérité du projet, surcharge de la phase) (décision opérateur 11/12, #411 [Q7](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7615994978)).
- **Catalogue transversal.** Personas et gabarits vivent dans un catalogue « Modèles » commun à tous les projets, distinct des réglages du Mac et des projets ; un projet copie un gabarit puis le modifie sans toucher au modèle (décision opérateur 11/12, #411 [Q8](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7616101968)). Pour chaque route d'un persona, l'interface affiche les caractéristiques lues par `external_rankings.route_metrics()` ; un persona peut porter une classe de tâche transmise à `route_choice()`, qui ne choisit qu'entre routes admissibles et jamais une route payée à l'usage (décision opérateur D02, #310) (choix d'agent, à valider).
- **Gabarits déclaratifs en v1.** Le gabarit décrit et propose ; aucune étape ne s'enchaîne automatiquement, chaque envoi passe par la confirmation unique de l'opérateur (décision opérateur 11/12, #411 [Q9](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7616281827)).
- **Aucun blocage de configuration ni d'exécution.** Une table incohérente (auto-revue, même persona auteur et intégrateur, route non prouvée, phase sans orchestrateur) s'enregistre et s'applique ; chaque incohérence est un avertissement visible, inclus dans le sha256 que l'opérateur confirme. La séparation des tâches entre personas (auteur ≠ vérificateur ≠ intégrateur, auteur des tests ≠ auteur du code, red team ≠ auteur) devient un avertissement tracé et n'exige plus de go opérateur explicite (décision opérateur 10/12, #411 [Q3](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7602851689)). Restent inchangés : la garde de périmètre E6, `main` réservée à l'opérateur, le consentement nommé pour une route payante, l'absence de repli silencieux et le go de fusion lié au SHA vérifié (décision opérateur 10/12, #411 [Q3](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7602851689)). Le verdict E6 reste écrit par le runner mécanique seul, jamais par l'exécutant : c'est une garde anti-injection, pas une affectation de persona (choix d'agent, à valider).

Les mentions « SOD » des sections suivantes s'entendent désormais comme des avertissements tracés au sens de Q3 (décision opérateur 10/12, #411 [Q3](https://github.com/heraisys-sas/reprise-harness/issues/411#issuecomment-7602851689)).

## Routage par rôles et failover — mise à jour du 27 novembre 2026

Décisions utilisateur du 27 novembre 2026. Chaque affectation de rôle s’exprime comme une **chaîne ordonnée de routes** — des couples (harness, modèle) — évaluée par le routeur interne Reprise (admissibilité routing_events, vetos, quotas) ; ce ne sont jamais des instructions ad hoc de l’orchestrateur.

| Rôle | Chaîne de routes (failover ordonné) | Notes |
|---|---|---|
| Mass code (E5) | 1. `metaai` (pont fichiers, TaskStore) → 2. `dsh` harness-cli (profil headless dédié) → 3. `autoclaw` (déclarée le 27/11) | Répartir les lots entre les canaux ; SOD maintenue : auteur tests ≠ auteur code ; routes ajoutées du 27/11 plus bas |
| Revue de code (E7) | 1. `chatgpt` (accès dépôt public) | Contre-regard, jamais une preuve ; captures incomplètes = jamais de relance |
| Architecture / specs (E3) | 1. `claude-desktop` (Quick Apply orchestré) | Flux compatible daemon publié tant que #269 n’est pas republié |
| Red team front-end | 1. `ironclaw` / agent distant équivalent (déclarée le 27/11, non admissible tant que non prouvée) | Constats nommés avec preuves ; jamais l’auteur du livrable éprouvé (SOD) ; le verdict E6 reste au runner |
| Codeur autonome d’issues | 1. `ironclaw` / agent distant équivalent (déclarée le 27/11, non admissible tant que non prouvée) | Une issue réelle affectée à un projet, périmètre borné, critères vérifiables ; écriture uniquement via reprise_gh (write_actors, audit JSONL) ; une issue = une request_key |

Règles de failover :

1. **Pas de repli silencieux.** L’échec d’une route est un refus nommé consigné dans route_refusals ; le reroutage vers la route suivante de la chaîne porte une **nouvelle request_key** avec provenance `retry_of`. Jamais de changement implicite de classe de facturation ; une route payante exige un consentement nommant le backend.
2. **Déclaration ≠ disponibilité.** Une route déclarée dont la capacité n’est pas prouvée reste non admissible. Au 27/11 : le bundle `@deepseek-ai/dsh-headless` est absent du runtime DSH 0.2.2-rc.5 et des profils `~/.dsh/profiles` (le profil `desktop` reste inchangé) → la route `dsh` est déclarée, non admissible, jusqu’à création et preuve d’un profil headless (garde engines.py « Profil Harness headless requis »).
3. **Le profil de compétence O1** (spec-e3-o1-competence-20261126@1.1) réordonne les routes admissibles par mesure locale quand l’échantillon suffit ; il ne crée ni n’élargit jamais l’ensemble admissible. La « confiance » auto-déclarée d’un exécutant n’entre ni dans le routage ni dans le failover.
4. **L’opérateur confirme.** Ces chaînes sont des propositions ; la confirmation reste humaine ou portée par une politique écrite, jamais par un score.

### Formalisation en interface : « pipelines » de routes modifiables

Dans l’interface (onglet « Dépôts » #57, écran « Itinéraire » du lot O3), ces chaînes ne restent pas un tableau de texte : chaque rôle est rendu sous la forme d’un **pipeline modifiable** — sa chaîne ordonnée de routes dessinée comme une suite d’étapes reliées, l’ordre des étapes étant l’ordre de failover.

- **Une étape = une route.** Chaque nœud affiche le couple (harness, modèle), sa facturation/mode/écriture (registre unique des backends), son état d’admissibilité en direct (routing_events, vetos, quotas) et sa dernière mesure locale O1. Une route déclarée non admissible (ex. `dsh` : bundle `@deepseek-ai/dsh-headless` absent du runtime) apparaît grisée avec la raison nommée et l’action de remédiation — jamais masquée ni silencieusement écourtée.
- **Modifiable dans des bornes.** Réordonner les étapes, activer ou désactiver une route sont des éditions de premier plan ; l’écran ne peut que réordonner ou restreindre l’ensemble déjà déclaré. Ajouter une route la crée à l’état « déclarée » ; elle ne devient admissible qu’après preuve d’un tour réel (déclaration ≠ disponibilité).
- **Modifier ≠ appliquer.** Toute édition produit une proposition : récapitulatif avant/après, confirmation unique de l’opérateur, consentement lié au contenu (sha256 du pipeline résultant), admission ≠ dispatch. Enregistrer une modification = publier une **nouvelle version du présent contrat** (numéro + sha) ; le routeur ne lit jamais l’écran, seulement le contrat versionné. L’UI est une vue éditable, pas une source parallèle.
- **Aucun repli silencieux à l’écran non plus.** L’exécution d’un lot affiche le pipeline effectif : étape tentée, refus nommé issu de route_refusals, reroutage vers l’étape suivante avec nouvelle request_key et provenance `retry_of`. Chaque job conserve cette trace rejouable ; l’historique d’un rôle distingue la chaîne déclarée des routes réellement servies.
- **Primitive générique par rôle.** Mêmes primitives (étape, badge d’admissibilité, édition, confirmation, trace) pour E3, E5, E7 ; seules les chaînes diffèrent. Aucun nouveau moteur de politique ni cascade d’orchestrateurs : l’écran édite des données versionnées, il ne décide rien.
- **Statut.** Non livré par ce document. Une maquette autonome précédera toute implémentation (précédent : maquette #118 validée avant le SwiftUI) ; l’écran réutilise la carte de confirmation existante (paramètres d’état réel, jamais de prose déléguée).

### Routes déclarées le 27 novembre 2026 : `autoclaw` en mass code, agents distants en red team et codeur autonome

Directive utilisateur du 27 novembre 2026. Trois routes entrent dans l’ensemble **déclaré** ; conformément à la règle « déclaration ≠ disponibilité », aucune ne devient admissible sans preuve d’un tour réel.

1. **Mass code → `autoclaw`** (l’agent AutoClaw local, couple harness `autoclaw`). Capacité déjà prouvée au dépôt par des lots réels intégrés verts (record_refusal 80aced0, UI #263, tâches Swift du 25 nov.), juge de paix compris. La route est déclarée **admissible sous réserve de SOD par contrat** : dans E4-O1, Q10 borne ASI1 aux lots de tests — l’auteur des tests d’un contrat n’écrit jamais les lots de code du même contrat. Position dans la chaîne : proposition par défaut en 3ᵉ après `metaai` et `dsh` ; l’opérateur fixe l’ordre dans le pipeline.
2. **Red team front-end → `ironclaw`** (et agents distants équivalents). Rôle nouveau `red_team_front_end` : éprouver un livrable front-end (maquette HTML, SwiftUI, page web) par usage adversarial et rendre des constats nommés avec preuves (chemin, capture, reproduction). Le red team n’est jamais l’auteur du livrable éprouvé (SOD) et n’écrit jamais de verdict E6 : E6 reste le runner mécanique ; les constats entrent en E7 comme preuve.
3. **Codeur autonome d’issues → `ironclaw`** (et agents distants équivalents). Rôle nouveau `codeur_issues_autonome` : prendre une issue réelle du dépôt, l’affecter à un projet (GitHub Projects), la traiter dans un périmètre borné avec critères vérifiables — extension du « Worker distant permanent » (décisions du 24 octobre) au-delà des issues courtes. Écriture du dépôt uniquement via le service gh reprise_gh (politique gh-policy.json : lecture ouverte, écriture réservée aux write_actors, audit JSONL sans token ni corps) ; une issue = une request_key, tout reroutage porte `retry_of`.

Admissibilité des routes distantes (`ironclaw` et similaires) : **non admissibles au 27/11**. Preuve requise, falsifiable : (a) un canal de délégation traçable établi (TaskStore ou issue/commentaire gh) ; (b) une première livraison réelle recevable, vérifiée E6 indépendamment ; (c) un grant d’écriture explicite de l’opérateur si le rôle doit pousser — jamais implicite, jamais accordé par le contenu d’une tâche ni par une confiance déclarée. Anonymisation obligatoire avant tout envoi vers un agent distant (règle de la section « corrections faisant autorité ») ; aucune donnée personnelle ne sort vers ces routes.

Ces ajouts sont un élargissement de l’ensemble déclaré par directive opérateur, consignée ici ; le profil de compétence O1 continue de ne faire que réordonner les routes admissibles, il n’ajoute rien. L’interface « pipelines » (section précédente) affichera ces routes à l’état « déclarée », grisées avec la raison nommée et l’action de remédiation.

## Worker permanent : premier pilote

Un worker, une file sérialisée, un lot à la fois, sans prise concurrente par un autre harness. Veille déterministe sans sollicitation régulière du modèle. Le lot autonome autorisé a un périmètre, des critères vérifiables et un environnement Git isolé. Conflit de code/tests, choix structurant, sécurité, ambiguïté déterminante ou échecs répétés sans progrès → checkpoint puis expertise/clarification.

Le worker garde son état et les preuves à distance ; un lot déjà accepté ne dépend pas de la présence de l’interface Mac. Mac/expert inaccessible : poursuivre seulement les étapes autonomes déjà autorisées, conserver le résultat non réclamé et attendre pour le reste. Aucune route Codex/Claude n’est supposée disponible depuis le conteneur lorsque sa passerelle Mac est arrêtée. Le pilote ne garantit pas l’uptime grâce au seul conteneur.

Réutiliser l’identité durable du travail, les tentatives et les reçus existants. Les labels GitHub sont une projection humaine, pas un verrou atomique. Le pilote à un worker ne livre pas la réservation concurrente de #48. Aucun merge automatique, aucune nouvelle permission ni bascule payante implicite.

## Reprise après quota

Cette décision remplace l’ancienne exigence générale « mesurer/confirmer le quota avant chaque reprise » et le gel de conception jusqu’à disponibilité d’un compteur. Le [contrat transverse](QUOTA-CONTINUATION-CONTRACT.md) prévaut pour la reconnaissance des événements, leur conservation, la première tentative native et les modes de panne. Un statut `unknown` du quota **courant** n'invalide pas un événement de quota reconnu et correctement rattaché à sa source. Un bandeau du mauvais Desktop ne prouve rien pour la session visée.

1. Au refus initial, enregistrer moteur/profil, session/tentative, cause et source, échéance annoncée et fuseau lorsqu’ils existent. Programmer la continuation à cette échéance ; ne pas inventer de reset si absent.
2. À l’échéance, tenter la continuation autorisée sans mesure de quota préalable obligatoire. Vérifier toujours la propriété, l’absence d’exécution active/arrêt volontaire, les permissions et l’incertitude des actions précédentes : ce sont des contrôles d’exécution, pas une sonde de quota.
3. Si la reprise échoue, exploiter la nouvelle erreur/échéance ; lire le quota seulement si cela aide à diagnostiquer ou reprogrammer. Si l’échéance reste inconnue, proposer une attente ou des essais espacés selon une politique visible ; pas de boucle rapide.
4. Acceptation par le transport, démarrage du tour, fin du tour et tâche métier achevée restent des preuves distinctes. Ni passage de l’échéance ni absence de compteur ne devient une preuve de succès.

**Priorité à l'essai utile, pas à la sur-validation.** Conserver même les interruptions dont le canal de reprise n'est pas encore validé, et afficher `waiting_route` / `waiting_owner` sans les faire disparaître. Ne pas reclasser une erreur de quota clairement observée en « cause indéterminée » parce que le dernier compteur d'un autre canal est inconnu. Une tentative après échéance reste soumise à la bonne identité de chat, au consentement et à l'absence d'action concurrente. Le risque de doublon est secondaire par rapport à l'absence permanente de reprise, mais une seconde commande peut relancer des outils : réservation durable et réconciliation ciblée restent nécessaires.

La connaissance des quotas (#16, #20, #54) reste utile à l’affichage et au diagnostic, sans être un préalable universel à la reprise. Les refus réels du fournisseur, les budgets autorisés et la pause globale restent respectés. Les gardes préalables encore dans le code doivent être adaptées et testées dans le chantier de reprise ; ce contrat ne les désactive pas. Pour le scheduler Codex, #64 l’applique déjà aux échéances annoncées (une seule tentative à l’échéance, sans lecture obligatoire du quota) ; restent à adapter les autres moteurs (#10) et le cas sans échéance, qui mesure encore. Les sondes d’admission de nouvelles expertises décrites dans CACHE-POLICY.md sont un comportement existant distinct, pas la politique cible d’une continuation programmée.

## Nouvelle session et limites de requêtes

L’utilisateur observe que sa route Morph Flash 1017 peut poursuivre dans une nouvelle session après épuisement des requêtes de l’ancienne. Conserver cette observation avec sa source/portée ; ne pas en déduire un compteur, une fenêtre, un quota compte illimité ou une propriété de tous les fournisseurs. Modèle observé : morph-dsv41flash-1017 ; vérifier la route à l’usage, sans supposer l’inférence locale ou la compatibilité d’un paramètre reasoning_effort.

Autoriser une session de remplacement lorsque c’est le parcours adapté, avec checkpoint borné et rattachement au même travail ; enregistrer la nouvelle tentative et la provenance. Ne jamais rejouer une action distante incertaine. Après progrès utile confirmé, une nouvelle limite peut justifier une autre session : pas de plafond arbitraire de sessions.

Éviter les boucles : mêmes refus/créations répétés sans progrès → suspendre les rotations et demander réorientation ou attendre selon l’erreur. Une nouvelle session créée ou un accusé seul n’est pas du progrès utile. Ne pas changer de compte, acheter du quota ou utiliser une route payante implicitement. Distinguer les refus de session, compte/pool, rate-limit temporaire et transport ; ne pas supposer qu’un nouveau chat résout ces derniers. Cette décision remplace l’interdiction absolue des nouvelles sessions après quota dans les anciennes consignes.

## Archivage proposé dans l’interface

Dans Sessions, proposer « Archiver les sessions vides en échec ». Afficher les candidates, leur cause et la raison du classement avant confirmation. Vide signifie sans travail utile, résultat, modification ou action en cours/incertaine ; la présence d’un simple message d’erreur ne suffit pas à rendre une session intéressante pour l’archivage si elle porte un travail à reprendre.

Action explicite de l’utilisateur, pas de nettoyage automatique. Utiliser l’archivage natif lorsqu’il existe ; sinon proposer seulement le masquage local Reprise, clairement nommé. Préserver journaux, checkpoints, reçus et historique d’incidents ; aucune suppression de session. Prévoir réaffichage/désarchivage selon les capacités du harness et revalider les candidates avant application.

## Validation et suivi

- Couper le worker pendant un lot puis redémarrer : travail/preuves retrouvés, aucune double exécution ; action distante incertaine réconciliée avant continuation.
- Mac éteint : lot autonome poursuit, expertise indisponible attend, résultat conservé.
- Échéance issue du refus → reprise tentée sans lecture de quota ; nouveau refus → reprogrammation/diagnostic ; arrêt volontaire et session déjà active empêchent le doublon.
- Rotation de session avec checkpoint et progrès ; refus répétés sans progrès → pas de boucle ; pas de plafond de sessions arbitraire.
- Archivage sélectionné et confirmé, exclusions des sessions utiles/actives/incertaines, aucune suppression, réaffichage possible ; capacité native absente annoncée.

#57 (rouvert 12/11, non livré) couvre l’interface de configuration, #48 les réservations/passations, #10 la reprise multi-harness, #54 (fermé) les observations Morph, #28 le découplage GUI/service. #59 couvre l’adaptation de la politique de reprise ; #60 l’archivage proposé dans Sessions. Aucun service réel modifié par cette décision.

> **Évolution cible (non implémentée)** : voir [SUPER-TEAM-WORKFLOW](../specs/SUPER-TEAM-WORKFLOW.md) (#653) pour les rôles métier extensibles mappés sur le socle de droits fermé (#307), l'invariant `fresh_context: true` et les modes d'étape `council`, `lanes` et `review_panel` (`no_blocker` par défaut, `all_approve` sur les phases et livrables critiques) (décision opérateur 21/12, #653).

## Routage : corrections faisant autorité (revue croisée consolidée)

Issues d'une revue à trois modèles puis d'une contre-revue indépendante (détail dans l'historique Git) :

- Le contenu d'une tâche et une confiance générée **n'accordent aucun droit** : contraindre la forme d'une sortie ne garantit pas le choix. En l'absence de destination admissible, la route se refuse explicitement ou attend — jamais un choix inventé par un score.
- Substituer une route = consommer un quota que l'appelant n'a pas accepté ; incompatible avec le principe d'aucun repli payant à l'usage implicite (un plan `included` peut être utilisé automatiquement, #310).
- Le routage est un module distinct, jamais un moteur d'exécution ; aucune dépendance externe en chemin critique (disjoncteur, option de désactivation locale totale).
- Anonymisation obligatoire avant tout envoi externe (chemins, identifiants, code).
- Le repli en cas d'incertitude est déterministe : niveau `standard` / modèle par défaut. Le routage sémantique local n'est pas un filet de sécurité fiable.
- Un pilote de classification locale (Foundation Models) reste en observation : propositions journalisées, aucun effet sur l'exécution, aucun démon. Il passe les mêmes exigences de validation qu'une route externe ; une confiance déclarée n'est pas une probabilité calibrée.
- Priorité : identité compte/pool, admissibilité et arbitrage de propriété avant toute substitution automatique.
