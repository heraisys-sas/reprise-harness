# Spécification — Prédire l'issue d'une délégation, en mode ombre

> **Version** : 0.8 (brouillon évolutif, 24/12/2026).
> **Statut** : étape 1 acceptée et codée, `reprise delegation-report` ; prédicteur en pause `(décision opérateur 24/12, #700)`. Le reste est à valider.
> **Origine** : idée de l'opérateur (24/12) d'expérimenter un « modèle du monde » de l'orchestration, inspiré de JEPA. OpenTelemetry (v0.1) en est le support, pas le but.
> **Suivi** : #700.

Sauf mention contraire, les choix ci-dessous sont des choix d'agent, à valider.

**Couleurs des schémas** : vert = déjà en place, orange = à ajouter, violet = décision, gris = plus tard.

## 1. En bref

**L'idée.** Avant chaque délégation, Reprise écrit ce qu'il en attend : chances de réussite et durée, pour chaque route possible. Après, il compare avec ce qui s'est passé. Il ne change aucun choix.

**Ce que disent les données réelles** : les échecs avérés sont rares et presque tous sur une seule route. Une fois écartés les défauts corrigés de Reprise et les refus de crédit, il n'en reste presque aucun : un prédicteur n'a rien à apprendre pour l'instant.

**Position finale**, après les avis de DSH et de ChatGPT : l'idée est bonne, mais elle commence trop tôt. **Première étape : un rapport en lecture seule**, qui retrouve aussi des issues manquantes sans rien changer à l'écriture. Le prédicteur suit seulement si ce rapport montre assez d'échecs, sur plus d'une route.

**Ce que l'expérience ne prouvera pas seule** : qu'un autre choix aurait mieux réussi. Il faut pour cela des [tâches jumelles](#7-les-autres-choix-auraient-ils-été-meilleurs-).

```mermaid
flowchart TB
    O["Observations sans contenu<br/>tâche, tests, quota,<br/>agent, historique"] --> Z["État explicite<br/>champs lisibles"]

    subgraph reel["Routage actuel : décide et exécute"]
        direction TB
        C["Choix actuel<br/>inchangé"] --> G{"Garde déterministe<br/>irréversible, secret, coût"}
        G -->|"permis"| X["Exécution"]
        G -->|"veto"| V["Refus"]
        X --> I["État réel observé<br/>issue, durée"]
    end

    subgraph ombre["Mode ombre : observe et écrit"]
        direction TB
        A["Actions candidates<br/>routes possibles"] --> P["Prédicteur<br/>conditionné par l'action"]
        P --> E["Énergie, risque,<br/>incertitude par route"]
        E --> J[("Prédiction écrite<br/>avant l'exécution")]
        J --> S["Surprise<br/>prédit / réel"]
    end

    O --> reel
    Z --> P
    I --> S
    S -->|"boucle fermée :<br/>historique mis à jour"| P

    classDef ok fill:#dcfce7,stroke:#16a34a,color:#052e16,stroke-width:2px
    classDef ajout fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    class C,G,X,V,I ok
    class O,Z,A,P,E,J,S ajout
```

Ce schéma reprend la boucle dessinée par l'opérateur (24/12), avec trois adaptations : l'encodeur appris devient un état explicite, la meilleure action prédite n'est pas exécutée, et la garde reste hors du prédicteur. Aucune flèche ne va du mode ombre vers le choix ou la garde. Le prédicteur n'autorise jamais rien, même plus tard (proposition de l'opérateur, 24/12).

**Actions candidates.** Le schéma d'origine en compte cinq sortes : router vers un agent ou un autre, demander un avis, bac à sable, escalader à l'humain. La première version ne compare que les **routes**, seules actions dont Reprise enregistre déjà l'issue.

## 2. Est-ce vraiment un JEPA ?

**Non, et le dire évite une fausse promesse.** Un JEPA apprend sa propre représentation de l'état et prédit dans cet espace. Ici, l'état est une liste de champs choisis à la main. C'est un **prédicteur d'issue conditionné par l'action**. On garde la démarche, pas l'architecture :

| Dans JEPA | Ici |
|---|---|
| Représentation apprise | Champs structurés, lisibles |
| Prédiction de l'état suivant, selon l'action | Chances de réussite et durée, selon la route |
| Distance à l'état but | Chances d'atteindre le but |
| Hiérarchie de niveaux | Un seul niveau : la **tâche** |

Les niveaux « projet » et « action d'outil » sont reportés : le premier donne trop peu d'exemples, le second n'est pas visible depuis Reprise pour toutes les routes.

### Les quatre sorties

Une seule grandeur est prédite pour l'issue, `p` : la probabilité que la délégation réussisse dans le délai. Le reste s'en déduit.

| Sortie | Calcul | Lecture |
|---|---|---|
| Énergie d'une route | −log2(`p`) | 0 = réussite certaine ; 1 = une chance sur deux |
| Marge | Écart d'énergie entre les deux meilleures routes | Proche de 0 = choix indifférent |
| Incertitude | Largeur de l'intervalle à 80 % autour de `p` | Large = trop peu d'exemples |
| Surprise | −log2(probabilité donnée à ce qui est arrivé) | Haute = inattendu |

**Une surprise isolée n'est pas une dérive.** À `p` = 0,9, un échec sur dix est normal. Seule une série de surprises mérite un avertissement, et jamais un refus.

Les durées médiane et longue (90e centile) sont prédites à part. Elles permettraient de dire « plus long que prévu » avant la coupure.

## 3. Une trajectoire

L'opérateur a fourni un schéma complet, `reprise.trajectory/1`, avec sa spécification, un exemple et un validateur (24/12). Il suit chaque **pas** d'une tâche en cours. La première version ne prédit qu'un pas, le lancement : elle garde la structure et la réduit. Schéma : [reprise.trajectory-1.schema.json](reprise.trajectory-1.schema.json). Le détail, champ par champ, est en [annexe C](#annexe-c--le-schéma-dorigine-champ-par-champ).

```mermaid
sequenceDiagram
    participant A as Agent appelant
    participant R as Reprise
    participant J as Journal
    participant E as Expert
    A->>R: Demande une délégation
    R->>J: decision : état, candidats, prédictions, choix
    R->>E: Envoie la tâche
    E-->>R: Réponse, échec ou coupure
    R->>J: completion : issue, durée, modèle, tests
    Note over J: Plus tard, si quelqu'un tranche
    R->>J: label : acceptée ou non
```

**Ce qui est gardé** : deux enregistrements séparés, reliés par `transition_id` ; la prédiction figée avant l'envoi ; aucun champ de texte libre ; les candidats bloqués et leur motif ; une décision sans fin comptée, jamais effacée ; un seuil d'échantillon fixé d'avance ; le taux d'accord qui n'est pas un objectif ; aucun passage en mode actif depuis ce seul journal.

**Ce qui change**

| Problème du schéma d'origine | Correction |
|---|---|
| `adapter`, `liaison_type`, `capability_mask`, version et quota sont dans l'état commun, alors qu'ils diffèrent selon la route | Déplacés dans chaque candidat |
| `prediction` ne dit pas quelle action elle décrit. Si l'action prédite et l'action réelle diffèrent, la surprise n'a plus de sens | Une prédiction par candidat ; la surprise utilise celle de la route réellement choisie |
| Aucune référence à côté du prédicteur | `baseline_p` par candidat, figée au même moment |
| Modèle demandé et modèle utilisé absents | `model_requested` par candidat, `model_used` et sa source à la fin |
| 30 champs d'état pour quelques centaines d'exemples, dont beaucoup sans valeur au moment du choix | 8 champs |
| Énergie, marge, accord, Brier, surprise écrits dans le journal, puis recalculés par le validateur pour les vérifier | Seulement calculés par le rapport : rien à vérifier, et une formule corrigée s'applique à tout l'historique |
| Surprise faite de cinq composantes pondérées | Réduite à l'issue, voir ci-dessous |
| `energy`, `reward_proxy` et `success` sans formule, bornes de l'horizon non fixées | Formules ci-dessous, délai en secondes, `reward_proxy` retiré |
| 8 candidats au plus, alors que Reprise déclare 13 backends | 16 |
| État recopié trois fois, `$defs.state` jamais utilisé | Un `$ref` |
| Une acceptation arrive des jours après la fin | Troisième type, `label`, facultatif |

`reward_proxy` mélangerait succès, coût et risque avec des poids arbitraires. `predicted_risk_score` est retiré aussi : le risque appartient à la garde, pas au prédicteur.

### Exemples inventés, valides selon le schéma

```json
{"record_version": "reprise.trajectory/1", "record_type": "decision",
 "transition_id": "3f0c9a52-7b1e-4c3d-9a60-1f2e3d4c5b6a",
 "recorded_at": "2026-12-24T03:20:00Z",
 "task_id": "a1b2c3d4-0000-4000-8000-000000000001",
 "attempt_id": "a1b2c3d4-0000-4000-8000-000000000001",
 "step_index": 0, "mode": "shadow", "source": "live",
 "versions": {"reprise": "dev-6bad4d7", "predictor": "m3", "baseline": "m2"},
 "state": {"action": "delegate", "kind": "batch", "mode": "expertise", "level": "deep",
           "question_bucket": 2, "paths_bucket": 2, "depth": 0, "previous_outcome": "none"},
 "candidates": [
   {"route": "dsh", "model_requested": "asi1", "harness_version": "0.3.0-rc.4",
    "allowed": true, "blocked_reason": null, "quota_status": "unknown",
    "active_turns": 1, "deadline_s": 900, "observations": 31, "consecutive_failures": 2,
    "prediction": {"p": 0.55, "low": 0.44, "high": 0.66, "p50_s": 240, "p90_s": 900},
    "baseline_p": 0.70},
   {"route": "claude-code", "model_requested": "opus", "harness_version": "2.1.357",
    "allowed": true, "blocked_reason": null, "quota_status": "ok",
    "active_turns": 0, "deadline_s": 300, "observations": 24, "consecutive_failures": 0,
    "prediction": {"p": 0.90, "low": 0.82, "high": 0.96, "p50_s": 120, "p90_s": 280},
    "baseline_p": 0.88}],
 "chosen_route": "dsh", "selected_by": "caller"}
```

```json
{"record_version": "reprise.trajectory/1", "record_type": "completion",
 "transition_id": "3f0c9a52-7b1e-4c3d-9a60-1f2e3d4c5b6a",
 "recorded_at": "2026-12-24T03:35:00Z",
 "outcome": "timed_out", "duration_s": 900,
 "model_used": null, "model_source": "none", "tests": "not_applicable"}
```

```json
{"record_version": "reprise.trajectory/1", "record_type": "label",
 "transition_id": "3f0c9a52-7b1e-4c3d-9a60-1f2e3d4c5b6a",
 "recorded_at": "2026-12-26T09:00:00Z",
 "accepted": false, "label_source": "operator"}
```

Lecture : énergie de 0,86 pour DSH et de 0,15 pour Claude Code. La coupure surprend un peu le prédicteur (1,15 bit) et davantage la référence (1,74 bit) : sur ce cas, le prédicteur fait mieux.

### Formules

Pour la route choisie, `y` = 1 si `returned` ; 0 si `failed`, `timed_out` ou `interrupted` ; exclu si `needs_review`, `quota_blocked`, `refused` ou `uncertain`. Seule différence avec `route_confidence.py` : une réponse à relire n'y compte pas comme un échec.

| Grandeur | Formule |
|---|---|
| Énergie | −log2(`p`) |
| Marge | Différence d'énergie entre les deux meilleures routes permises |
| Incertitude | `high` − `low`, intervalle à 80 % |
| Surprise, qui est aussi la perte logarithmique | −log2(`p`) si `y` = 1 ; −log2(1 − `p`) si `y` = 0 |
| Brier | (`p` − `y`)² |

`p` reste entre 0,001 et 0,999, pour qu'un seul cas ne puisse pas donner une surprise infinie.

### Pourquoi une surprise réduite à l'issue

La surprise d'origine additionne issue, phase, preuve, espace de travail et quota. Trois problèmes :
- **Un quart du poids mesure un changement, pas une surprise.** Ni les tests, ni les fichiers, ni le quota futurs ne sont prédits. Des tests qui passent de « non lancés » à « réussis » augmentent donc la surprise, alors que c'est attendu.
- **Le total change d'échelle quand une composante manque.** Une même issue donne 0,38 ou 0,90 selon ce qui a pu être observé.
- **L'exemple fourni ne suit pas ses propres règles**, et le validateur ne le voit pas, car il ne recalcule que la composante « issue » :

| Composante | Exemple | Selon la règle |
|---|---|---|
| Phase : prédite `submitted`, observée `verified` | 0,0 | Plus de 0 |
| Espace de travail : tests `not_run` puis `pass`, fichiers inchangés | 0,1 | 0,5 |
| Quota : 0,72 puis 0,68 | 0,05 | 0,04 |

La durée et l'état des tests sont affichés à part, sans entrer dans le score. Une composante n'y reviendra que si elle est prédite avant l'envoi.

### Règles du journal

- **Aucun contenu** (G2, décision opérateur 20/12) : ni question, ni réponse, ni chemin, ni nom de dépôt, ni embedding, ni empreinte d'un vecteur latent. Un embedding calculé depuis du contenu peut le révéler ([Morris et al., 2023](https://arxiv.org/abs/2310.06816)).
- **Identifiants sans signification** : `attempt_id` est l'identifiant aléatoire déjà tenu par `delegation_requests`. `request_key`, texte choisi par l'agent, n'est jamais copiée.
- **Jamais gênant** : si l'écriture échoue ou tarde, la délégation part quand même, et la trajectoire est comptée comme manquante.
- **Ajout seulement** : une ligne écrite n'est jamais modifiée. Le journal est local et à part ; `policy-shadow.jsonl` ne convient pas, car sa rotation ne garde qu'un seul ancien fichier.
- **Champ inconnu en usage réel** : retiré et compté, comme dans la spécification d'origine. En test, il fait échouer l'écriture.

### Le validateur

Le script fourni par l'opérateur (24/12) a la bonne idée : contrôler ce que JSON Schema n'exprime pas. Ses défauts, reproduits ou lus dans le code, et la règle proposée :

| Défaut | Règle proposée |
|---|---|
| Une liste de noms interdits : hors de l'état, un champ inconnu passe | Liste blanche partout : tout champ absent du schéma est refusé |
| Les valeurs ne sont pas contrôlées | Tout texte suit un format court, sans espace, ou une liste fermée. Un canari planté dans la question ne doit jamais ressortir |
| `NaN` accepté : un enregistrement aux scores `NaN` passe | `NaN` et infini refusés à la lecture |
| Un `transition_id` en double écrase le premier | Doublon refusé |
| Une fin peut précéder sa décision | Ordre du fichier et des dates vérifié |
| Composante « issue » supérieure à 1 dès que la probabilité est sous 1/8, alors que le schéma limite à 1 : une vraie surprise est rejetée | Surprise en bits, bornée par `p` et non écrite |
| `log_loss` et quatre composantes sur cinq jamais vérifiés | Non écrits |

Il vérifie aussi que la route choisie figure parmi les candidats et que `low` ≤ `p` ≤ `high`. Une décision sans fin n'est pas une erreur : elle est comptée. Le validateur contrôle le journal après coup ; il ne bloque jamais une délégation.

## 4. Ce qui est déjà connu, ce qu'il faut enregistrer

| Donnée | Rejouable aujourd'hui ? | Source ou manque |
|---|---|---|
| Route demandée, route servie, niveau, début | Oui | `routing_events` |
| Issue | En grande partie | `routing_events`, complété par le reçu de `delegation_requests` |
| Fin, donc durée | En grande partie | `notification_events`, par `request_key`. Attention : `turn_terminal` ne prouve pas une réponse ; pour Meta AI, il peut suivre une simple admission. Le statut se lit dans le reçu |
| Suite, profondeur dans la chaîne | Oui | `delegation_requests` |
| Échecs récents, nombre d'exemples | Oui | Recalculés à la date du choix |
| Modèle utilisé | En partie | [Annexe A](#annexe-a--le-modèle-réellement-utilisé) |
| Candidats et vetos | En partie | `policy-shadow.jsonl`, tant qu'il n'a pas tourné |
| Genre, taille, nombre de chemins, risque | **Non** | Seule une empreinte est gardée |
| Quota au moment du choix | **Non** | `quota_observations` est daté, mais ses clés opaques ne se rattachent pas à un nom de route |
| Tours actifs au moment du choix | **Non** | Seul l'état courant est gardé |
| Version de l'agent | **Non** | À noter à l'envoi |
| Prédiction | **Non** | N'existe pas |

**Conséquence** : l'historique permet d'essayer un prédicteur par route, mais pas l'effet du genre ou de la taille d'une tâche. C'est la seule raison d'ajouter un journal.

**Point d'accroche** : `expert_mcp.py`, là où `policy_shadow.observe_bridge` observe déjà chaque délégation sans pouvoir la bloquer.

**Qui choisit ?** Le plus souvent l'agent appelant, qui nomme la route (`mode: explicit`). Reprise ne choisit que par sa chaîne par défaut ou après un refus. Le prédicteur juge donc surtout les choix des agents ; `mode` sépare les deux cas.

## 5. Qu'est-ce qu'une réussite ?

« Soumis » ne veut pas dire « bon ». Trois étiquettes, jamais mélangées :

| Étiquette | Signal | Disponible pour |
|---|---|---|
| **Rendue** | L'agent a répondu dans le délai | Toutes les délégations |
| **Vérifiée** | Tests réellement lancés et réussis | Une partie des implémentations |
| **Acceptée** | PR fusionnée, ou note explicite de l'opérateur | Peu de cas |

- La première version ne prédit que **« rendue »**. Elle parle de fiabilité, pas de qualité, et le rapport l'écrit.
- Lire ou acquitter une réponse n'est pas l'accepter.
- Quota épuisé, refus et admission ne sont ni des réussites ni des échecs, comme dans `route_confidence.py`.
- Une absence d'étiquette reste « inconnue ».
- Une livraison corrigée ou rouverte sous 7 jours est affichée « à vérifier » par `reprise delegation-report --deliveries` `(décision opérateur 25/12, #723)`. Elle n'entre ni dans le seuil, ni dans les références : elle juge le travail d'un agent sur une issue, presque jamais une délégation.

**Piège** : optimiser « rendue » favoriserait les réponses rapides et creuses. Aucun routage ne doit s'appuyer sur cette étiquette seule.

## 6. Combien de délégations faut-il ?

### Ce que montre l'historique réel

Constats tirés de `reprise delegation-report`, lancé en lecture seule sur la base de l'opérateur. Les nombres exacts ne sont pas publiés : ils décrivent un usage personnel, sans valeur scientifique `(décision opérateur 24/12, #700)`. Le rapport les donne en local.

- **Une ligne n'est pas une délégation.** Une substitution écrit deux lignes pour un seul envoi, et la seconde reste `dispatched` pour toujours (vérifié en rejouant une substitution avec le vrai pont). Ces doublons sont écartés.
- **Un envoi n'est pas une réponse.** Un reçu `finished` sans réponse de Meta AI, Claude Desktop ou ChatGPT dit seulement que la demande est partie. La v0.5 en comptait à tort comme des réussites.
- **Une part notable des issues reste inconnue.** Le plus souvent, la réponse, s'il y en a une, est dans la base du connecteur, que le rapport ne lit pas. D'autres délégations anciennes n'ont pas de clé.
- **Les échecs avérés sont rares**, et presque tous sur une seule route.

**Trois conséquences**
- **Corriger rapporte plus que prédire.** Quelques causes communes expliquent presque tous les échecs.
- **Le vrai manque à gagner est avant l'envoi.** Bien plus de délégations n'aboutissent à aucun travail (refus, agent indisponible, quota, crédit) qu'il n'y a d'échecs. Un contrôle de disponibilité y répond mieux qu'un prédicteur.
- **Le taux de bonnes réponses ne vaut rien ici** : prédire toujours « réussite » a presque toujours raison.

### Les échecs de mise au point

Un échec dû à un défaut de Reprise décrit une ancienne version du produit, pas l'agent. Appris tel quel, il ferait éviter DSH pour une limite qui n'existe plus. La règle `(décision opérateur 24/12, #700)` :
- **on le garde**, avec sa cause, l'issue, le correctif et l'état du défaut ;
- **il n'entre pas dans l'apprentissage du routage**, ni dans le seuil de 20 échecs avérés ;
- **sa fréquence passée ne sert jamais de taux attendu** : une panne corrigée peut revenir par régression, mais pas dans ce volume ;
- **s'il revient après le correctif, le rapport avertit**, et il reste hors du compte de l'agent.

Il sert donc à repérer une régression, à rejouer l'historique pour voir si la surprise aurait signalé la panne assez tôt, et à reconnaître les causes.

Choix d'agent, à valider :
- un défaut n'est inscrit dans la table du rapport (`KNOWN_DEFECTS`) que si sa cause est **établie**. Un échec non diagnostiqué reste compté ;
- la version de Reprise n'est pas enregistrée avec les délégations passées. Le rapport compare donc l'heure de l'échec à celle du correctif dans `dev`, qui peut précéder son installation. Les trajectoires, elles, notent la version (`versions.reprise`).

| Genre d'échec | Compte dans le seuil |
|---|---|
| Ancienne limite de 300 s de DSH, corrigée (#696) | Non |
| Refus de crédit d'un fournisseur, noté `failed` sans aucun token | Non : compté « sans travail effectué », comme un quota |
| Échec sans cause établie, ou propre à l'agent | Oui |

Après ce tri, il ne reste presque aucun échec. Il n'y a donc rien à apprendre pour l'instant, et aucune référence ne peut être départagée.

### Le seuil de 200 par liaison

Le texte joint au schéma propose d'attendre 200 délégations terminées par liaison. Au rythme observé, **ce seuil n'est réaliste que pour les routes les plus utilisées**. Ailleurs, l'agent changerait plusieurs fois de version avant la fin. Le bilan se fait donc sur l'ensemble des routes, et une route sous 20 issues affiche « inconnu ».

### Les références à battre

| Modèle | Principe |
|---|---|
| M0 | Même probabilité pour toutes les routes |
| M1 | `route_confidence.py`, tel quel |
| M2 | Fiabilité par route, mémoire de 30 jours, ramenée vers la moyenne quand les exemples manquent |
| **M3**, candidat | M2, affiné par genre de tâche et par mode ; oubli partiel à chaque nouvelle version de l'agent |

M1 oublie trop vite pour servir de référence seule. Après 14 réussites à une par jour, il ne donne que 67 % le lendemain, et classe la route `unknown`. Le battre ne prouverait rien : M3 doit battre **le meilleur des trois**, sur chacune des deux mesures ci-dessous.

**Le meilleur Brier peut ne repérer aucun échec.** C'est ce que montre le premier rejeu : M2 avait le meilleur Brier et la surprise la plus basse, mais seul M1 repérait des échecs. Ce score seul ne suffit donc pas pour choisir la référence : M2 est la barre pour le Brier et la surprise, M1 pour le repérage.

**L'avance de M2 venait surtout d'un défaut corrigé.** Sans les échecs de mise au point, il ne devance presque plus M0.

Quand c'est Reprise qui choisit, la chaîne par défaut est la vraie référence : c'est elle qu'un meilleur choix devrait battre.

**Mesures**, calculées dans l'ordre du temps, chaque prédiction n'utilisant que le passé :
- score de Brier et perte logarithmique, soit la surprise moyenne ;
- **échecs repérés** : part des échecs qui tombent dans les 10 % de délégations jugées les plus risquées ;
- le taux d'accord avec le choix réel est affiché, mais n'est **jamais un objectif** : un prédicteur qui copie le routage aurait 100 % d'accord et aucune valeur.

### Simulation

300 historiques fictifs par case, 6 routes d'usage inégal, 3 genres de tâches, 5 délégations par jour. Part des historiques où le gain est démontré (seuil unilatéral de 5 %) :

| Délégations | M2 bat M0, routes assez proches | M2 bat M0, routes très différentes | M3 bat M2, routes très différentes |
|---|---|---|---|
| 100 | 18 % | 53 % | 27 % |
| 200 | 31 % | 74 % | 51 % |
| 400 | 40 % | 83 % | 71 % |
| 800 | 68 % | 95 % | 89 % |

Sans aucune différence entre routes, aucun faux gain n'est apparu. Ces chiffres dépendent des hypothèses : ils donnent un ordre de grandeur, pas une promesse.

**Leçon** : « quelques centaines de trajectoires » suffisent seulement pour de gros écarts. Mais un écart trop petit pour être vu en 400 délégations change aussi peu de choses au routage.

### Éviter un prédicteur qui dit toujours pareil

Un prédicteur peut sembler bien calibré en répondant la même probabilité partout. Deux contrôles :
- **Résolution** (terme du score de Brier) : elle vaut 0 si toutes les prédictions sont égales.
- **Paires d'états canaris** : quota presque épuisé ou sain, petite question ou grosse implémentation. Si les données montrent une différence, les prédictions doivent différer. Ce sont des calculs, sans appel à un agent.

C'est la leçon utile de [SADL](https://arxiv.org/abs/2611.21596) : une sortie de belle allure ne garantit pas que les distinctions utiles à la décision ont survécu.

## 7. Les autres choix auraient-ils été meilleurs ?

Le mode ombre ne voit que la route choisie. Si une route ne reçoit que des tâches faciles, elle paraîtra fiable à tort. Trois moyens, du moins cher au plus fort :

| Moyen | Coût | Ce qu'il prouve |
|---|---|---|
| Comparer des tâches semblables | Nul | Un indice seulement : les agents choisissent selon des critères non enregistrés |
| **Tâches jumelles** : même question en lecture seule sur deux routes gratuites | Environ 20 paires, lancées à la main | Un gros écart, sur ces tâches |
| Tirage au sort entre routes jugées équivalentes, probabilité notée | Change le routage : accord séparé | L'effet réel, sur l'usage courant |

**Règles des jumelles** : lancement explicite ; aucune route payante (G1, décision opérateur 20/12) ; pas de code privé vers `antigravity-cli`, route non privée ; réponses jugées par l'opérateur sans voir la route.

**Limite** : avec 20 paires départagées, il faut au moins 15 victoires pour conclure. Une route réellement meilleure 8 fois sur 10 serait reconnue dans 80 % des cas ; 7 fois sur 10, dans 42 % seulement.

## 8. Étapes et arrêt

```mermaid
flowchart TB
    E1["Étape 1<br/>Retrouver les issues<br/>et faire le rapport"] --> Q1{"20 échecs avérés,<br/>hors défauts connus,<br/>sur 2 routes<br/>ou plus ?"}
    Q1 -->|"non"| W["Pause<br/>le rapport reste utile"]
    Q1 -->|"oui"| E2["Étape 2<br/>Mode ombre"]
    W -.->|"nouvelles données"| Q1
    E2 --> Q2{"Bilan à 200,<br/>puis 400 issues"}
    Q2 -->|"aucun gain"| S["Arrêt"]
    Q2 -->|"gain démontré"| E3["Étape 3<br/>Tâches jumelles"]
    E3 --> Q3{"Meilleur choix<br/>et accord de<br/>l'opérateur ?"}
    Q3 -->|"non"| S
    Q3 -->|"oui"| E4["Étape 4<br/>Conseil sur les choix<br/>réversibles"]

    classDef ajout fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    classDef choix fill:#ede9fe,stroke:#7c3aed,color:#2e1065,stroke-width:2px
    classDef tard fill:#f3f4f6,stroke:#6b7280,color:#111827,stroke-width:2px
    class E1 ajout
    class Q1,Q2,Q3 choix
    class S,W,E2,E3,E4 tard
```

**Étape 1 : `reprise delegation-report`, en lecture seule** (#700). Elle retrouve l'issue finale dans le reçu de même clé, puis affiche par route les issues, les coupures et les durées, et compare M0, M1 et M2. Le modèle utilisé viendra après : il demande de lire les journaux des agents. Elle ne modifie aucune base, et **aucun changement d'écriture n'est nécessaire** : les issues perdues faute de clé appartiennent au passé. Seul Meta AI pourrait justifier une correction, dans une issue à part.

| # | Critère de l'étape 1 |
|---|---|
| T1 | Les issues rattrapables sont retrouvées, les autres sont comptées avec leur cause, et les doublons sont écartés |
| T2 | Les coupures de DSH à 300 s (#696) et le remplacement d'`agy` par ChatGPT ressortent |
| T3 | Les délégations terminées sans durée sont listées |
| T4 | Un faux prompt, un faux secret et une `request_key` parlante n'apparaissent nulle part |
| T5 | Les bases sont inchangées |
| T6 | Aucune prédiction rejouée n'utilise une donnée connue seulement après le choix. L'issue compte à l'heure de la **fin** |

**Règles d'arrêt**, fixées avant l'expérience :

| Moment | On s'arrête si |
|---|---|
| Fin de l'étape 1 | Moins de 20 échecs avérés, hors défauts connus de Reprise, ou tous sur une seule route. **Avec si peu d'échecs, cette règle met aujourd'hui le prédicteur en pause** `(décision opérateur 24/12, #700)` |
| 200 issues en mode ombre | M3 ne fait pas mieux que la meilleure référence, même de peu |
| 400 issues | Le gain n'est toujours pas démontré |
| À tout moment | Plus de 5 % de trajectoires manquantes sans cause corrigée, ou un contenu trouvé dans le journal |

**Si l'étape 2 a lieu**
- **Écrivain en Python**, dans le helper : le choix, l'envoi, SQLite et le mode ombre existant y sont déjà. Swift ne voit pas le moment de l'envoi ; il pourra lire et afficher.
- **Première liaison : DSH.** C'est la seule qui réunit des échecs et un rythme suffisant. Elle est gratuite, son issue est déjà corrigée après coup, et son journal donne le modèle utilisé. Codex est mieux typé, mais trop peu sollicité et presque sans échec.

## 9. La place d'OpenTelemetry

Le journal suffit à l'expérience. OpenTelemetry devient un **format d'export**, ajouté si un outil doit lire les trajectoires : un span par délégation, de l'envoi à l'issue, avec les sorties en attributs `reprise.prediction.*`. Les [conventions GenAI](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/CHANGELOG.md) seraient épinglées à `v0.1.0`, car elles changent encore.

| Retiré de la v0.1 | Raison | Reviendrait si |
|---|---|---|
| Collecteur | Un programme à tenir à jour, sans lecteur | Plusieurs sources à réunir |
| Émission en direct partout | L'issue est écrite à 19 endroits dans `expert_mcp.py` : un oubli créerait une seconde vérité | Un besoin en temps réel |
| Catalogue de spans, 80 attributs | L'expérience n'utilise que les champs de la section 3 | Le niveau « action d'outil » commence |
| Propagation `traceparent` | Claude Code n'envoie rien en stdio ([mesure](MCP-INVERSE.md)) | Une liaison le transmet |
| Autonomie réduite en cas de panne de mesure | Une panne de mesure ne doit pas gêner un travail légitime | — |

**Décisions ouvertes de la v0.1**

| Question | Réponse proposée |
|---|---|
| Rétention | 180 jours pour les trajectoires, durée déjà déclarée pour `routing_events` (sa purge n'est appelée que dans les tests) |
| Seuil de surprise | Aucun avant l'étape 2 ; il se règle sur une série, pas sur un cas |
| Nom de modèle | Oui, en local |
| `reprise.project.id` | Non : inutile au premier prédicteur |
| Collecteur | Aucun |
| Format | JSONL local ; OTLP/JSON à l'export |

### Recoupement du 27/12/2026 (ChatGPT et Claude) — export différé (#783)

Après la fusion de la PR #782 (`codex_session_pool`, `expert_queue`, `delegation_stream`), une double consultation indépendante de ChatGPT (`agy-otel-chatgpt-20261227-01`) et de Claude (`claude-sonnet-5-6`, `agy-otel-claude-20261227-01`) converge sur un report `(décision opérateur 27/12, #783)` :

- **Pas de récepteur OTLP natif dans Reprise** : le journal natif et ACP (#685, #688, #739) couvrent l'observation locale `(décision opérateur 27/12, #783)`.
- **Mesure locale d'abord** : `reprise delegation-report` agrège `reused_session` (pool Codex), `queue_wait_ms` (file FIFO) et `stream_truncated` (flux rédigés), en lecture seule et sans contenu (G2) `(décision opérateur 27/12, #783)`.
- **Déclencheurs cumulatifs avant tout exporteur OTLP/JSON** : (1) `#782` stabilisé avec des métriques locales fiables, (2) un collecteur ou une interface OTLP réellement utilisé, (3) un besoin mal couvert par SQLite + `delegation-report` (ex. visualiser les chaînes `#754`) `(choix d'agent, à valider)`.
- **Design minimal de réserve (si déclenché)** : exporteur désactivé par défaut (opt-in propre à Reprise), stdlib HTTP uniquement vers `127.0.0.1:4318/v1/traces` (`ProxyHandler({})`, sans redirection, sans hériter de `OTEL_EXPORTER_OTLP_*`), file bornée `put_nowait()` + thread daemon sans retry ni blocage à l'arrêt, un span `reprise.delegation` par délégation au format OTLP/JSON Protobuf (`resourceSpans`/`scopeSpans`, `traceId`/`spanId` hex, int64 en chaînes), attributs fermés `reprise.*` (`indeterminate` distinct avec statut OTel `UNSET`), aucun prompt/réponse/chunk/chemin/secret (G2) ; OTel ne lève jamais une barrière d'incertitude `(choix d'agent, à valider)`.

## 10. Sources de l'idée

| Référence du texte d'origine | État |
|---|---|
| JEPA conditionné par l'action | [V-JEPA 2](https://arxiv.org/abs/2506.09985), résumé lu : 62 heures de vidéos de robot après un long pré-entraînement. Reprise n'a rien de comparable, d'où l'absence de réseau de neurones |
| Hiérarchie de niveaux | [H-JEPA](https://arxiv.org/abs/2610.06805), lu en partie : les prédictions d'un niveau servent de sous-buts au niveau inférieur |
| SADL | [SADL, 2026](https://arxiv.org/abs/2611.21596), résumé et page de synthèse lus. Porte sur des encodeurs appris, en robotique : seule la mise en garde se transpose |
| JEPA et texte (vues appariées) | [LLM-JEPA](https://arxiv.org/abs/2509.14252) (Hai Huang, Yann LeCun, Randall Balestriero, ICLR 2026), résumé consulté : aligne deux vues appariées (texte naturel et code/format structuré) dans un espace de représentation commun en complément de la prédiction autorégressive (NTP) |
| Marques `8f4b`, `1d11`, `ee27` | **Non vérifiées** : renvois internes à la conversation d'origine, illisibles hors d'elle |

### Transpositions architecturales sans entraînement neuronal (#790)

Aucun réseau de neurones ni boucle d'entraînement n'est introduit (faute de corpus et sous le seuil des 20 échecs de `#700`) ; seules les 4 idées de conception ci-dessous s'appliquent directement à Reprise `(décision opérateur 28/12, #790)` :

1. **V-JEPA 2 — prédire l'effet abstrait d'une action, jamais le contenu** : estimer l'issue opérationnelle (`success`, `failure`, `timed_out`, `needs_review`, durée, attente) à partir des seules **variables connues avant dispatch** (`route`, `kind`, `mode`, `reused_session` vérifié avant l'envoi), sans fuite du futur ; les **signaux observés pendant l'exécution** (`queue_wait_ms`, connu après la sortie de file ; `stream_truncated`, connu à la fin du flux) sont strictement exclus des prédicteurs au lancement et réservés à l'observateur méso/micro et à l'analyse post-hoc, en cohérence avec G2 et `reprise.transition/1` (`#763`) `(choix d'agent, à valider)`.
2. **H-JEPA — séparation stricte de 3 échelles et sous-buts vérifiables** : macro (issue / PR : `plan validé` → `diff vérifié` → `tests verts` → `CI verte` → `review approve`), méso (délégation / `reprise_verify` / `reprise_reconcile`), micro (transport : `codex_session_pool`, `expert_queue`, `delegation_stream`). Un estimateur ou observateur d'échelle méso ne consomme pas les chunks micro, et le coordinateur ne micro-pilote pas chaque appel d'outil `(choix d'agent, à valider)`.
3. **SADL — anti-effondrement « à la demande »** : n'ajouter une distinction d'état que lorsqu'un vrai cas échoue à se séparer (ex. `failed` DSH vs refus `402`, admission vs réponse reçue, défaut connu `dsh-limite-300s` vs échec agent, `indeterminate` vs `finished`), au lieu d'empiler 80 champs spéculatifs ; suivre la séparation effective (`failures_in_riskiest`) plutôt que le seul Brier global quand les succès dominent `(choix d'agent, à valider)`.
4. **LLM-JEPA — alignement de deux vues appariées (intention vs preuve)** : conserver côte à côte la **vue A** (références d'intention : numéro d'issue, chemin du plan, empreinte/hash de la consigne opérateur — jamais une copie brute non rédigée dans la trajectoire, conformément à G2 et au principe « sans contenu » du point 1) et la **vue B** (SHAs, `request_key`, diff Git, statuts `reprise_verify`, verdicts `gh_reviews`, signaux `transport_metrics`), sans jamais remplacer la vue B par un résumé purement génératif (NTP). À terme, vérifier par alignement déterministe que ce qu'annonce la vue A correspond à la vue B (`reprise.transition/1`), et évaluer un éventuel index/routeur bi-vue sur `tools/eval/search-eval/` ou `#11` si un corpus suffisant émerge `(choix d'agent, à valider)`.

## 11. Recoupement avec les avis de DSH et de ChatGPT

### DSH

DSH a jugé la v0.1 et l'idée du prédicteur sans voir cette analyse (24/12).

| Sujet | DSH | Position finale |
|---|---|---|
| Niveau à modéliser | La tâche seulement | **Accord** |
| Réseau, état latent, trois niveaux appris | À écarter | **Accord** |
| OpenTelemetry | Inutile à l'expérience ; export plus tard | **Accord** |
| Première étape | Lecture seule des bases et rapport des références | **Accord**, complété : lire aussi l'issue dans le reçu |
| Surprise | À calibrer, puis à suivre en moyenne glissante, par route et par version | **Accord** |
| Données manquantes | Version de l'agent, classe de tâche, quota au moment du choix | **Accord**, plus la taille de la question et les tours actifs |
| Écrire dans le journal du mode ombre existant | Oui | **Désaccord** : sa rotation efface l'historique. Même mécanisme, fichier séparé |
| Mesure du gain | 5 points de précision | **Désaccord** : quand presque tout réussit, la précision récompense celui qui ne prévoit aucun échec |
| « Tout se déduit des bases » | Oui | **Désaccord** : ni la taille, ni la version, ni les tours actifs ; et une part des issues reste inconnue |
| Abandon si moins de 50 % d'issues classables | Atteint à la lettre | **Nuance** : beaucoup sont écartées à raison, d'autres étaient des doublons ou se rattrapent. Pause, pas abandon |
| Référence à battre | L'estimateur actuel | **Désaccord** : il fait moins bien qu'un taux constant, et ne pilote pas le routage réel |

### ChatGPT

ChatGPT a reçu l'idée, la spécification de l'opérateur et les faits mesurés, mais ni le schéma JSON ni le validateur (24/12).

| Sujet | ChatGPT | Position finale |
|---|---|---|
| Première étape | Rapprocher les délégations sans issue de leurs reçus | **Accord** : c'est le rapport |
| Réseau, champs latents, `reward_proxy`, poids fixes | À retirer | **Accord** |
| Surprise réduite à l'issue | Oui, phase et preuve mesurées à part plus tard | **Accord** |
| Les routes ne reçoivent pas les mêmes tâches | Un taux d'échec plus haut ne prouve pas qu'un agent est moins bon | **Accord** : le rapport l'écrit sous les échecs |
| Référence à battre | Le taux par route, jugé au score de Brier | **Nuance** : M2 a le meilleur Brier, mais ne repère aucun échec. Il faut aussi juger le repérage |
| Tâches jumelles | Pas au départ : quota doublé, agents non déterministes | **Accord sur le moment** : elles sont à l'étape 3. **Désaccord sur le fond** : sans elles, rien ne prouve qu'un autre agent aurait fait mieux |
| Commencer à enregistrer sans attendre | Des issues bien définies suffisent | **Désaccord** : avec si peu d'échecs, le journal n'apprendrait rien de plus que le rapport |
| Premier usage | Repérer une délégation qui dérive, juger une reprise après coupure | **À garder pour la suite** : plus utile que le choix de route, mais il faut observer la tâche en cours |

## Annexe A — Le modèle réellement utilisé

Une prédiction par route n'a de sens que si l'on sait quel modèle a travaillé. La v0.2 disait l'information hors de portée pour DSH et `agy` : c'était faux. Essai du 24/12 avec les vrais programmes Linux et un faux fournisseur local :

| Agent | Source | Force de la preuve |
|---|---|---|
| DSH 0.3.0-rc.4 | Journal de session, champ `responseModel` | Nom annoncé par le fournisseur. Absent si identique ou non donné : à noter « aucun écart signalé » |
| `agy` 1.6.3 | `transcript.jsonl`, étape `PLANNER_RESPONSE`, champ `model` | Modèle appelé. Le remplacement silencieux de Helium (#698) y est visible |
| Claude Code | Reçu : `model` ou `effective_model` | Lu dans le code, non rejoué |
| Codex | Réponse du serveur à l'ouverture | Lu dans le code, non rejoué ; seulement si un modèle est demandé |
| ChatGPT, Meta AI, AutoClaw | Non cherchée | « Non vérifié » |

Ces champs ne sont pas documentés : s'ils disparaissent, la valeur devient « non vérifié ». Un écart avertit, il ne bloque rien.

## Annexe B — Les sessions hors Reprise

Les sessions `claude -p` directes, trouvées par `claude_direct_sessions.py` (#690), sont **comptées mais exclues** des trajectoires : Reprise n'a vu ni l'état ni le choix. Leur nombre dit quelle part du travail échappe à l'expérience. Limites : Claude Code seulement, 7 jours.

## Annexe C — Le schéma d'origine, champ par champ

Lu le 24/12 face au code de `dev`, pour une prédiction faite **au lancement** de la tâche. **Enregistré** : déjà dans une base. **Connu** : Reprise l'a au moment utile, mais ne le garde pas sous forme lisible. **Inconnu** : aucune source commune aux routes.

### Au moment du choix

| Champ d'origine | Statut | Devient |
|---|---|---|
| `task_id`, `attempt_id` | Enregistré (`attempt`, `root`) | Gardés |
| `transition_id`, `step_index`, `recorded_at` | Connu | Gardés |
| `project_id`, `trace_id`, `span_id` | Projet connu ; traces inexistantes | Retirés ; les identifiants de trace se déduisent à l'export |
| `mode: shadow` | Constant | Gardé : aucune décision active ne peut être journalisée par erreur. `source` s'y ajoute : en direct ou rejoué |
| `versions.*` | Reprise : connu. Harnais : connu pour certains agents seulement | Réduit à trois ; version du harnais par candidat |
| `task_class` | Connu, gardé seulement en empreinte. Reprise ne distingue que `expertise`, `review`, `batch` | `kind`. Les huit classes demanderaient de lire la question ou de croire l'agent |
| `risk_class` | Connu en partie : lecture ou écriture | `mode` |
| `autonomy_level` | Inconnu | Retiré |
| `horizon_bucket` | Connu | `deadline_s` par candidat, en secondes |
| `phase`, `process_status`, `permission_pending`, `permission_wait_bucket` | Sans information : la tâche n'a pas commencé | Retirés |
| `elapsed_bucket`, `tool_calls_bucket`, `checkpoints_bucket`, `last_event_age_bucket`, `diff_files_bucket`, `tests_status` | Sans information au lancement, sauf lors d'une suite | Retirés ; ils reviendront si l'on prédit en cours de tâche, avec les tranches déjà définies par l'opérateur |
| `attempt_index` | Enregistré sous une autre forme : la profondeur de la chaîne | `depth` |
| `adapter` | Enregistré | `route` par candidat |
| `liaison_type`, `capability_mask` | Connu : se déduit de la route | Retirés, car redondants |
| `quota_status`, `quota_remaining_ratio`, `quota_age_bucket`, `quota_source` | Enregistré pour Codex, Claude et Antigravity ; inconnu ailleurs | `quota_status` par candidat, avec `not_exposed` quand l'agent ne publie pas son quota |
| `sensor_confidence`, `state_confidence`, `receipt_completeness`, `evidence_level` | Inconnu : aucune règle de calcul donnée | Retirés |
| `missing_ratio`, `harness_version_known` | Calculable | Retirés : une valeur absente est déjà visible |
| `previous_outcome`, `consecutive_failures_bucket` | Enregistré, à recalculer | Gardés ; les échecs passent par candidat |
| `candidates[].action` | Au lancement, identique pour toutes les routes comparées | `action` dans l'état, réduite à `delegate` et `continue`. Les neuf autres concernent une tâche en cours |
| `allowed_by_policy`, `blocked_reason` | En partie dans `policy-shadow.jsonl` | Gardés |
| `predicted_success_prob`, `uncertainty`, `predicted_duration_bucket` | N'existe pas : produit par l'expérience | `p`, `low`, `high`, `p50_s`, `p90_s` |
| `predicted_uncertain_prob`, `outcome_probs`, `predicted_next_phase`, `predicted_evidence_level` | N'existe pas | Retirés : trop d'issues rares pour si peu d'exemples |
| `predicted_quota_cost_ratio` | Inconnu pour la plupart des routes | Retiré |
| `predicted_risk_score` | Rôle de la garde | Retiré |
| `predicted_surprise`, `latent_*` | Sans objet sans représentation apprise | Retirés |
| `actual_adapter`, `selection_source` | Enregistré ou connu | `chosen_route`, `selected_by` |
| `would_select_*`, `agreement`, `energy_margin`, `decision_confidence` | Calculable | Retirés |
| `safety.*` | Rôle de la garde | Retiré ; `allowed` suffit |

### Après l'exécution

| Champ d'origine | Statut | Devient |
|---|---|---|
| `outcome` | Enregistré | Gardé, huit valeurs alignées sur les états de Reprise |
| `duration_bucket` | Enregistré par différence | `duration_s`, plus précis et sans contenu |
| `tests_status_after` | Connu pour les implémentations seulement | `tests` |
| `evidence_level`, `dispatch_outcome`, `receipt_received`, `reconciliation_required` | Se déduit de l'issue et des tests | Retirés |
| `tool_calls_delta_bucket`, `permission_requests_delta_bucket`, `quota_delta_ratio` | Inconnu pour la plupart des routes | Retirés |
| `diff_files_delta_bucket` | Connu pour le worker seulement | Retiré : ne dit rien de la réussite |
| `observed_next_state` | Répète l'état et l'issue | Retiré |
| `scoring.*` | Calculable | Retiré du journal, calculé par le rapport |
| `provenance.*` | `sampling_probability` ne servirait qu'avec un tirage au sort | Retiré ; à reprendre si le tirage au sort est accepté |

## Journal des versions

| Version | Date | Changement |
|---|---|---|
| 0.1 | 24/12/2026 | Proposition de l'opérateur : principes, catalogue de spans, liste blanche, métriques, phases, six décisions ouvertes. |
| 0.2 | 24/12/2026 | Confrontation au code et aux conventions : lecture des bases au lieu d'émetteurs, règles assouplies. |
| 0.3 | 24/12/2026 | Recentrage sur le but donné par l'opérateur : un prédicteur d'issue en mode ombre. Trajectoire, étiquettes, références, simulation, tâches jumelles et règles d'arrêt ajoutées. Boucle reprise du schéma de l'opérateur . Modèle utilisé et sessions hors Reprise en annexes. Collecteur et catalogue de spans retirés. Trois schémas. |
| 0.4 | 24/12/2026 | Schéma de trajectoire de l'opérateur et validateur confrontés au code et réduits : prédiction et référence par candidat, 8 champs d'état, type `label`, formules et tranches définies. Recoupement avec l'avis de DSH et mesures réelles : la première étape est un rapport en lecture seule, et le prédicteur est mis en pause tant que les échecs avérés sont trop rares. |
| 0.5 | 24/12/2026 | Étape 1 acceptée par l'opérateur et codée (#700), prédicteur en pause. Correction : des lignes de substitution étaient comptées comme des délégations sans issue. Avis de ChatGPT recoupé. |
| 0.6 | 24/12/2026 | Correction : des « réussites » de Meta AI, Claude Desktop et ChatGPT n'étaient que des envois. Le Brier seul ne suffit pas pour choisir la référence. |
| 0.7 | 24/12/2026 | Les échecs de mise au point sont gardés avec leur cause, mais exclus de l'apprentissage et du seuil `(décision opérateur 24/12, #700)`. Les refus de crédit ne comptent plus comme des échecs. |
| 0.8 | 24/12/2026 | Nombres d'usage, scores et état des comptes retirés : trop précis et sans valeur scientifique `(décision opérateur 24/12, #700)`. |
| 0.9 | 27/12/2026 | Recoupement ChatGPT + Claude : export OTLP/JSON différé, aucun récepteur natif ; métriques `pool_hit`, `queue_wait_ms` et `stream_truncated` exposées en local dans `reprise delegation-report` `(décision opérateur 27/12, #783)`. |
| 0.9.1 | 28/12/2026 | Ajout de [LLM-JEPA](https://arxiv.org/abs/2509.14252) (ICLR 2026) et des 4 transpositions architecturales sans entraînement neuronal (`V-JEPA 2`, `H-JEPA`, `SADL`, `LLM-JEPA`) `(décision opérateur 28/12, #790)`. |
