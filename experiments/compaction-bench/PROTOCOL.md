# Banc comparatif de compaction — protocole v3 (#352)

Statut : **proposition, non gelée**. Aucune mesure n'est lancée avant le gel du protocole. Le gel se fait par un commit hashé, sur le go de l'opérateur (choix d'agent, à valider).

Historique :
- v1 : corps de l'issue #352 ;
- v2 : https://github.com/heraisys-sas/reprise-harness/issues/352#issuecomment-7394565651 ;
- revues croisées de la v2 et arbitrage en dix points : troisième commentaire de #352.

La v3 reprend cet arbitrage et y ajoute les faits établis depuis (#385, 08/12).

## 1. Statut et question

- Le banc est une **étude pilote pré-enregistrée**, jamais un comparatif concluant : avec 5 à 8 sessions, la puissance statistique ne permet pas de conclusion confirmatoire — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider).
- **Contraste primaire, unique** : la compaction native de DSH, avec asi1 comme résumeur (B1), contre `reprise-checkpoint` (B3). Il est jugé sur la réussite de la tâche (décision opérateur 08/12, #352). Toutes les autres comparaisons sont exploratoires, avec une correction de Holm sur les secondaires — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider).
- **Testeur** : DSH, avec asi1 comme orchestrateur (route `asi-cloud/asi1`). Il reçoit le contexte compacté et exécute la tâche (décision opérateur 08/12, #352).
- **Seule différence entre B1 et B3** : le `summarizationProvider` de la politique de compaction du profil DSH (asi1 pour B1, `reprise-checkpoint` pour B3). Seuils, route du testeur et version de DSH sont identiques (choix d'agent, à valider).
- Déclaration d'intérêt : le système testé est développé dans ce dépôt, par les mêmes agents qui exécutent le banc — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider).

## 2. Gel (pré-enregistrement)

Avant tout essai, un seul commit fige :
- ce protocole ;
- les questions et leurs réponses de référence ;
- les scripts ;
- les grilles de notation ;
- la fiche de configuration de chaque bras (§4) ;
- le tokenizer de référence.

Le hash de ce commit est cité dans chaque résultat. Après le gel, aucun réglage du checkpoint n'est permis — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider).

**Condition préalable propre à la v3.** Le checkpoint évolue encore (#385, lots 2 à 4 : secours de PCC, micro-questions côté assistant, fenêtre verbatim récente). B3 est défini comme **un commit épinglé de Reprise plus ses options** :
- `--assistant-facts` ;
- `--turn-rank` ;
- `--max-chars` ;
- version du profil DSH.

Le gel attend que cette configuration soit arrêtée par l'opérateur (choix d'agent, à valider).

## 3. Corpus

### Jeu de test

- Il compte au moins 5 nouvelles sessions DSH réelles, 8 si la collecte le permet. Ces sessions sont postérieures à la conception et n'ont jamais servi à régler l'extraction, les règles ou le format — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider).
- **Cadre d'échantillonnage** :
  - sessions consécutives sur une période déclarée à l'avance ;
  - critères d'inclusion et d'exclusion écrits avant la collecte ;
  - pas de sélection a posteriori ;
  - les sessions qui n'ont déclenché aucune compaction sont comptées, pas écartées — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider).
- **Questions** : l'opérateur, qui n'a pas développé le checkpoint, les rédige à partir des sessions brutes, sans voir aucune sortie de bras. Il fait aussi l'adjudication humaine — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider).

### Jeu de développement

Le banc #328 sert au réglage et à la non-régression (93 % de rappel pour PCC). Il compte 5 sessions, 84 questions, et 15 questions tenues à part.

**Reconstitué le 08/12.** Les données du spike avaient disparu avec le dossier temporaire de la session qui l'avait mené. Elles ont été reconstituées, hors dépôt, dans `workspaces/claude/evidence/corpus-328/` (dossier ignoré par Git) :
- **questions et jeu tenu à part** : 84 et 15 questions, recopiées telles quelles depuis le journal de cette session ;
- **sessions** : les 5 sessions DSH d'origine, relues en lecture seule dans `~/.dsh/sessions`. Chacune a le même nombre de compactions qu'au 30/11 ;
- **unités** : reconstruites par `dsh_corpus`, elles sont identiques à l'original sur 5 sessions sur 5 (nombre d'unités et de caractères, comparés à la sortie du 30/11).

Les caches d'extraction (AFM, PCC) sont perdus. Rejouer le bras PCC coûte donc environ 134 appels de quota.

La non-régression est rejouable telle quelle. Ce jeu reste réservé au développement : il ne sert jamais à la comparaison finale (choix d'agent, à valider).

### Complément optionnel

Les jeux Compact-Bench, si leur licence et leur reproductibilité le permettent (§9).

## 4. Bras

| Bras | Description | Rôle |
|---|---|---|
| B0 | Historique complet, non compacté | référence, borne haute (inclus seulement s'il tient dans la fenêtre du modèle de tâche) |
| B1 | Compaction native de DSH, résumeur asi1 (prompt natif de DSH, version de DSH consignée) | **contraste primaire** |
| B1-libre | Résumé LLM libre (prompt neutre hashé, modèle fixé) | exploratoire |
| B2 | Troncature (garde la fin) | exploratoire |
| B3 | `reprise-checkpoint` (commit et options épinglés, §2) | **contraste primaire** |
| B3-x | Variantes du lot 5 de #385 : PCC seul ; PCC et classement local des tours ; PCC et fenêtre verbatim récente ; micro-questions locales seules (secours) | exploratoire |
| B4 | Compaction native de Claude Code et de Codex CLI | exploratoire, si capturable |
| B5 | Récupération documentaire (RAG) sur les mêmes sources | exploratoire, si spécifié |

Règles des bras :
- **Production de B1, à trancher** (choix d'agent, à valider). Deux voies :
  - (a) **rejouer** : DSH recompacte chaque session au même point de coupure, avec deux profils qui ne diffèrent que par le résumeur. C'est propre, mais ça demande une relance contrôlée de DSH ;
  - (b) **relire** : on réutilise les résumés natifs déjà présents dans les journaux. C'est réel et gratuit, mais le résumeur de l'époque (asi1 ou asi1-mini) et la version de DSH varient d'une session à l'autre, et il faut les consigner.

  - **Sessions passées, dont le corpus #328 : voie (b).** Les résumés natifs de DSH faits par asi1 et présents dans les journaux servent de B1 (décision opérateur 08/12, #352). Le fournisseur et le modèle sont lus dans chaque événement `compaction/summary` (`provider`, `model`) et consignés.
    - Constat du 08/12 sur le corpus #328 : les 5 compactions retenues (la dernière de chaque session) sont toutes `asi-cloud/asi1`.
    - S1, S2, S4 et S5 n'ont que des compactions asi1.
    - La chaîne de S3 contient aussi un résumé `asi1-mini` et un résumé Morph Flash, fusionnés dans les suivants. C'est à signaler dans les résultats de S3.
  - **Nouvelles sessions du jeu de test** : la voie (a) reste recommandée (choix d'agent, à valider).
- **Fiche de configuration par bras**, publiée au gel : versions exactes, prompts hashés, paramètres d'échantillonnage, outils, budgets d'entrée et de sortie, règles de reprise — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider).
- **Règles d'inclusion** des bras B0 et B4, définies avant l'essai :
  - B0 est exclu pour une session qui dépasse la fenêtre du modèle de tâche ;
  - B4 est retenu seulement si sa sortie est capturable et documentée, avec version consignée ;
  - un bras n'est jamais remplacé silencieusement — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider).
- **B5** n'est retenu que si son retriever, son découpage, son top-k et son index sont spécifiés au gel ; sinon il est retiré — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider).
- **Deux comparaisons séparées** : qualité à budget de tokens d'entrée égal (comparaison primaire) ; qualité à budget opérationnel réaliste, avec coût et latence mesurés (exploratoire) — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider).

## 5. Contraintes PCC (propres à la v3)

Faits établis le 08/12 (#385) :
- la fenêtre de contexte de PCC est de 32 768 tokens, contre 8 192 pour le modèle local (`contextSize` du SDK) ;
- le quota PCC est réel, et sa limite est inconnue (environ 140 appels réussis en 24 h avant un refus) ;
- l'indicateur `quotaUsage` du SDK ne signale pas l'épuisement ;
- le message de refus n'apparaît que dans la fenêtre du relais Terminal.

Règles pré-enregistrées (choix d'agent, à valider) :
- **Journal du modèle effectif** : pour chaque passage de B3 et de B3-x, le modèle qui a réellement servi les faits (PCC, local ou aucun) et le nombre d'appels.
- **Un refus de quota est une panne d'infrastructure, pas un échec du bras.** Le passage est replanifié après rétablissement, au plus deux fois. Au-delà, il est compté comme échec et publié comme tel. Cette règle déroge à l'intention de traiter (§7) pour la seule cause « quota PCC », car la compter comme échec pénaliserait B3 pour une raison extérieure à la méthode. La dérogation est déclarée au gel.
- **Budget d'appels PCC estimé et publié avant l'essai** (sessions × bras × répétitions). Le calendrier des essais est étalé pour rester sous le débit observé.
- La taille des morceaux envoyés à PCC (`MORCEAU_CHARS`) fait partie de la configuration épinglée de B3. Tout changement (par exemple des morceaux à la taille de la fenêtre PCC) est réglé sur le jeu de développement, avant le gel, jamais sur le jeu de test (choix d'agent, à valider).

## 6. Déroulé

1. **Production des contextes** : chaque bras compacte chaque session au même point de coupure. L'agent de tâche reçoit le contexte sans aucune indication du bras.
2. **Ordre** : l'ordre des bras est contrebalancé ; l'ordre des réponses présentées aux juges est randomisé — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider).
3. **Répétitions** : 3 passages par cas sur le canal « tâche », pour le bras primaire et la référence seulement ; graines journalisées — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider).
4. **Coûts journalisés** dans les deux comparaisons : versions, dates, tokens, latence et coût de la compaction elle-même — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider).

## 7. Notation et analyse

**Trois canaux séparés** — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider) :
- (a) **déterministe, canal primaire** : présence exacte des chaînes critiques (chemins, SHA, identifiants, clés de décision), vérifiée par script ;
- (b) **sémantique, secondaire** :
  - juges LLM de familles différentes ;
  - grille définie au gel ;
  - les juges notent la réponse, jamais le contexte, car le format du checkpoint est reconnaissable — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider) ;
  - mesure d'accord inter-juges (κ) ;
  - adjudication humaine des désaccords ;
  - scores individuels publiés ;
- (c) **réussite réelle de la tâche**, évaluée par un agent indépendant du système testé.

**Métrique primaire** : la réussite de la tâche, avec une définition opérationnelle fixée au gel (critère de réussite, délai maximal) — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider).

**Métriques secondaires**, jamais agrégées en un score unique — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider) :
- rappel sémantique ;
- exactitude des identifiants ;
- conservation des interdits et des décisions — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider) ;
- inversions de décision ;
- tokens ;
- latence ;
- dépassements de budget (`over_budget`).

**Intention de traiter** : un échec de compaction compte comme un échec du bras, sauf la dérogation « quota PCC » du §5 — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider).

**Analyse** — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider) :
- différences appariées par question ;
- test de permutation stratifié par session, pas de bootstrap en percentiles sur 5 grappes ;
- tailles d'effet affichées par session ;
- dénominateurs publiés ;
- scores recalculables à partir des annotations brutes.

## 8. Publication

Sont publiés quel que soit le résultat :
- les résultats défavorables ;
- les échecs d'extraction ;
- les refus de quota et les replanifications ;
- les dépassements de budget ;
- les désaccords de juges ;
- les intervalles larges.

Sortie d'expérience, reçus et journaux : jamais dans l'arbre (`USAGE.md`), mais dans les commentaires de #352 ou l'espace privé de l'opérateur, selon la règle de placement de `USAGE.md` (choix d'agent, à valider).

## 9. Sources externes (à vérifier sur PDF avant publication)

Chaque chiffre est relu sur la source primaire (version, tableau, figure ou page) avant d'être cité. Les extrapolations propres à Reprise sont marquées comme telles — arbitrage coordinateur 04/12, #352 (choix d'agent, à valider). Références relevées par les revues, **non vérifiées** :

| Référence | Source dans #352 et #335 |
|---|---|
| Compact-Bench, arXiv:2610.31710 | corps de #352 et rapport du 03/12 |
| CompAct-Bench, arXiv:2611.25673 (design apparié, compaction à 10 %) | revue Meta AI |
| CompactionBench (Microsoft et UIUC) | revue Meta AI |
| Harness-Bench, arXiv:2605.27922 (oracles sans juge LLM) | revue Meta AI |
| LongMemEval | revue Meta AI |
| Pré-enregistrement SWE-bench Verified, Zenodo 10.5281/zenodo.20834508 | revue Meta AI |
| Context Rot (Chroma 2025) ; Less Context Better Agents, arXiv:2606.10209 ; Compaction Laundering, arXiv:2610.29869 | rapport du 03/12 |

Compact-Bench et CompAct-Bench pourraient être le même travail sous deux numéros, ou deux travaux distincts : c'est à établir sur les sources.

## 10. Hors périmètre

La compaction latente (Cursor, entraînée par apprentissage par renforcement) n'est pas reproductible à notre échelle : on cite les chiffres publiés avec leur protocole, sans les rejouer.

## 11. Décisions attendues de l'opérateur avant le gel

1. Jeu de développement : corpus #328 reconstitué (§3), à confirmer pour la non-régression.
2. Configuration épinglée de B3, à l'issue des lots 2 à 4 de #385 (§2).
3. Période de collecte et critères d'inclusion des sessions de test (§3).
4. Testeur et B1 tranchés : DSH avec asi1 en orchestrateur ; B1 = compaction native de DSH avec asi1 (décision opérateur 08/12, #352). Reste à choisir comment produire B1 (§4).
5. Validation de la dérogation « quota PCC » (§5).
6. Nombre de sessions visé : 5 ou 8 (§3).
