# Hyperviseur déterministe : inventaire et cibles

Analyse du 29/11/2026 pour #307, base `dev` b276abb. Orchestrateur actuel : DeepSeek Harness (ASI1) en local, en attendant un orchestrateur intégré à l'interface Reprise (fenêtre de terminal). Principe opérateur : Reprise porte en déterministe tout ce qui gagne à l'être ; le modèle garde le jugement (ambiguïté, conception, arbitrage).

## 1. Déjà implémenté (sans modèle)
- **Quotas** : relance Codex unique après quota confirmé (`scheduler.py:77,215`), échéance avant mesure (`:238`), échéance = max(resetsAt)+120 s (`quota.py:53`), pause Claude par bannière (`claude_quota.py`), planificateur LaunchAgent (`scheduler_service.py`).
- **Délégation durable** : admission `indeterminate` avant envoi, jamais rejouée (`delegation_store.py:522`), lignée ≤ 8 (`:552`), réservation par propriétaire et reprise après 120 s (`:440`), file `claim_next` (`desktop_task_store.py:414`), réconciliation et collecte sans renvoi.
- **Routage** : admissibilité par facturation, `unknown` refusé, jamais de payant automatique (`routing_events.py:178`), vetos refus récent / quota périmé, seuils par classe de tâche, substitution free/included journalisée.
- **Travail sur issue (#299)** : registre à états + bail + idempotence + verrou ; take/save/finish ; contrôle de périmètre et de secrets ; PR vers dev seulement ; GC à blanc par défaut.
- **Service gh** : politique par acteur et opération, `OP_PATHS` (#306), audit JSONL, revue croisée par harness distinct.
- **Santé** : observateurs passifs, sockets testés par `connect()`, signatures de journaux (`reprise_health.py`).
- **Intégrations et mises à jour** : bundle adressé par empreinte, inspect/plan/apply/verify, reçus et sauvegardes.

## 2. Prévu, non livré
Machine d'états de continuation multi-harness (#10) ; report sur erreur temporaire (#9) ; registre des résultats non réclamés ; clarifications durables ; chaînes de routes par rôle avec failover `retry_of` ; gardes E4 et `max_cycles` ; génération/claim_id de passation (#48, #302) ; courtier Git (#29) ; registre PID et superviseur hors GUI (#25-#28) ; détection de boucles et budgets ; rétention des builds (#287).

## 3. Contradictions à résoudre
1. `scheduler.confirmed` écarte les interruptions de plus de 24 h ; le contrat quota exige qu'une échéance dépassée reste due.
2. Failover par nouvelle clé `retry_of` absent du code (la substitution sert le même appel).
3. Budgets de tentatives incohérents : 8 essais, « deux échecs comparables », `max_cycles` 3.
4. `ARCHITECTURE.md` périmé (modules « non branchés » désormais branchés ; #292 fermé) — recalé le 29/11 (revue documentaire).

## 4. Cibles souhaitées (proposition)
| # | Fonction déterministe | Décide / fait | Rôle servi | Reste au modèle |
|---|---|---|---|---|
| D1 | **Garde de rôle** (#307) | table rôle → règles gh, outils MCP exposés, consignes ; relue à chaque appel | tous | — |
| D2 | **File des issues prêtes** | issue prête = critères machine (labels, dépendances closes, périmètre déclaré, pas de réservation) ; attribution au worker admissible le moins chargé | orchestrateur | issues ambiguës, découpage |
| D3 | **Porte de fusion vers dev** | conditions vérifiables : revue d'un harness distinct, CI verte, merge-tree propre, base à jour, aucun secret, périmètre respecté → fusion par reprise_gh | orchestrateur | arbitrage d'une revue négative |
| D4 | **Chaîne d'intégration** | build → preuve → installation → relance des services → recette scriptée → retour arrière ; confirmation au début puis automatique | intégrateur | diagnostic d'une recette échouée |
| D5 | **Chien de garde** | bail, absence de progrès (aucun save en N h), signature d'échec répétée → checkpoint et passation ou suspension | tous | cause de l'échec |
| D6 | **Budget unique de tentatives** | une table par classe d'opération, remplace les trois budgets | tous | — |
| D7 | **Failover `retry_of`** | route suivante de la chaîne = nouvelle request_key avec provenance | routeur | — |
| D8 | **Checkpoint généré** | instantané factuel (SHAs, états d'issues, opérations en attente, reçus) servi à l'orchestrateur après compactage ou reprise | orchestrateur | — |
| D9 | **Superviseur de services** | état et relance autorisée de Quick Apply, holder ChatGPT, codexd (lecture seule pour codexd) | intégrateur | — |
| D10 | **Vérification des citations** | sha256 de l'extrait cité relu à la source (`evidence_citations`, à brancher) | chercheur | pertinence |
| D11 | **Dérive documentaire** | liste des modules branchés et backends générée depuis le code, comparée aux contrats | architecte | réécriture |
| D12 | **CHANGELOG et version** | générés depuis les PR fusionnées et leurs labels | intégrateur | rédaction finale |
| D13 | **Rétention** | builds, worktrees, journaux (#287, #60) | intégrateur | — |

## 5. Questions pour l'expert
1. Le découpage rôle = opérations gh + périmètre + actions locales est-il suffisant, ou manque-t-il un axe (budget, facturation, données) ?
2. Ordre de livraison recommandé de D1-D13, et dépendances.
3. Quelles cibles gagneraient à rester au modèle, et lesquelles manquent ?
4. Risques de D3 (fusion automatique vers dev) et de D4 (déploiement automatique sur le Mac qui exécute Reprise).
5. Comment intégrer l'orchestrateur DSH local sans en faire une source de vérité parallèle au registre de Reprise.
