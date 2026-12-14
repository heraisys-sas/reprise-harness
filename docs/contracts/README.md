# Index des contrats

Point d'entrée des spécifications : chaque contrat, son rôle et son statut.
L'audit d'écart courant est dans [#119](https://github.com/heraisys-sas/reprise-harness/issues/119) ;
le reste à faire vit dans la [ROADMAP](../../ROADMAP.md). Statuts : **livré** (vérifié en conditions
réelles ou simulées avec preuve), **partiel** (une partie livrée, le reste tracé), **cible**
(décision de conception, non implémenté), **référence** (règles courantes, non daté).

| Contrat | Rôle | Statut |
| --- | --- | --- |
| [ARCHITECTURE](ARCHITECTURE.md) | Architecture livrée : composants, chemin d'une délégation, état durable, frontières, écarts connus | Référence courante (brouillon #289) |
| [HARNESS-SUPERVISION-ARCHITECTURE](HARNESS-SUPERVISION-ARCHITECTURE.md) | Architecture cible multi-harness : matrice, chaîne de reprise, registre, livraison progressive | Révisé (audit #119) — matrice à tenir à jour |
| [DELEGATION-PERSISTENCE](DELEGATION-PERSISTENCE.md) | Reçus durables, barrières de dispatch, résultats et incertitude | Référence courante |
| [HARNESS-ROLES-CONTRACT](HARNESS-ROLES-CONTRACT.md) | Rôles, reprise après quota, archivage, routage | Contrat courant ; implémentations partielles |
| [QUOTA-KNOWLEDGE](QUOTA-KNOWLEDGE.md) | Sémantique quota/échéance, classes de facturation | Référence courante |
| [QUOTA-CONTINUATION-CONTRACT](QUOTA-CONTINUATION-CONTRACT.md) | Reconnaître le quota, tenter tôt dans le bon chat et prouver la continuation | **Cible** : généralisation #10 non livrée ; runbook local disponible |
| [CACHE-POLICY](CACHE-POLICY.md) | Cache de préfixe, plafonds retirés, réserve fournisseur | Référence courante |
| [INSTALLATION-CONTRACT](INSTALLATION-CONTRACT.md) | Installation/maintenance autonome `inspect/plan/apply/verify/remove` | Livré composants Reprise ; D3/D4 restants |
| [PROJECT-REGISTRY-CONTRACT](PROJECT-REGISTRY-CONTRACT.md) | Registre projets (UUID ↔ workspaces) | Livré |
| [HANDOFF-CHECKPOINT-CONTRACT](HANDOFF-CHECKPOINT-CONTRACT.md) | Checkpoint de compaction et de passage : tours opérateur verbatim, registre d'identifiants, reçus, fusion idempotente, budget (#335) | Partiel : lots 1 à 4 et classement des tours (#385) livrés (dev) — bibliothèque, outil MCP `reprise_handoff_checkpoint` (lecteurs DSH et Antigravity), pseudo-modèle `reprise-checkpoint`, faits côté assistant ; pré-filtre #405–#407/#452 activé par le superviseur (13/12) ; lecteurs Codex, Claude Code, AutoClaw et registre de projet à venir |
| [VERIFY-CONTRACT](VERIFY-CONTRACT.md) | `reprise_verify` : tests déclarés exécutés par Reprise, sandbox-exec, cache, verdict compact (#327) | Livré (dev) |
| [ORCHESTRATOR-MEMORY-CONTRACT](ORCHESTRATOR-MEMORY-CONTRACT.md) | Mémoire et checkpoints orchestrateur, scoping par work | Livré (scoping récent) ; migration en cours |
| [CODEX-EXECUTION-CONTRACT](CODEX-EXECUTION-CONTRACT.md) | Mode implementation Codex (grant par projet) | Livré (canal) ; validation réelle restante |
| [COORDINATOR-JOBS-CONTRACT](COORDINATOR-JOBS-CONTRACT.md) | Jobs du coordinateur | Livré |
| [HANDOFF-CONTRACT](HANDOFF-CONTRACT.md) | Passation inter-harness | Convention livrée ; socle de réservation #299, passation automatique à venir (#48) |
| [CLARIFICATION-CONTRACT](CLARIFICATION-CONTRACT.md) | Clarifications de mission | Partiel (pilot local ; inter-harness à venir) |
| [APPLE-PILOT-CONTRACT](APPLE-PILOT-CONTRACT.md) | Pilote conversationnel Apple | Prototype expérimental |
| [ASI1-ORCHESTRATION-CONTRACT](ASI1-ORCHESTRATION-CONTRACT.md) | Effort raisonnement asi1 orchestré | Livré |
| [LOCAL-EXECUTION-CONTRACT](LOCAL-EXECUTION-CONTRACT.md) | Courtier Git/GitHub | Cible (évaluateur prototype) |
| [PROCESS-SUPERVISION-DESIGN](PROCESS-SUPERVISION-DESIGN.md) | Supervision des processus (registre PID, relance) | Cible non implémentée (issues #25-#28) |
| [QUICK-ENTRY-CONTRACT](QUICK-ENTRY-CONTRACT.md) | Contrat Quick Entry natif (QTi) — déclenchement Desktop patché | Livré (patch #124) |
| [DELEGATION-CHANNELS](DELEGATION-CHANNELS.md) | Canaux de délégation et faits établis (détail de la table d'AGENTS.md) | Référence courante |
| [APP-CLONES-CONTRACT](APP-CLONES-CONTRACT.md) | Clones d'app à identité propre (ReChatGPT, ReClaude) | Référence courante |
| [APPROVALS-CONTRACT](APPROVALS-CONTRACT.md) | Approbations Codex déléguées (#117) | Référence courante |
| [CODEX-SESSION-OWNERSHIP](CODEX-SESSION-OWNERSHIP.md) | Propriétaires des sessions Codex (#170) | Partiel (inventaire livré) |
| [ROUTEUR-DELEGATION-CONTRACT](ROUTEUR-DELEGATION-CONTRACT.md) | Routeur : vetos, seuils, `quality_index` | Livré (lot ①) |
| [POLICY-ENGINE-CONTRACT](POLICY-ENGINE-CONTRACT.md) | Moteur de politique Datalog en mode ombre, faits incertains, propositions de règles (#325) | Livré en ombre (aucune décision) |
| [E4-TASK-CONTRACT](E4-TASK-CONTRACT.md) | Contrat de tâche E4 et gardes | Cible (spécification) |
| [E4-O1-COMPETENCE-CONTRACT](E4-O1-COMPETENCE-CONTRACT.md) | Profil de compétence O1 | Partiel (modules non branchés) |

Procédure pour les agents disposant de droits locaux : [QUOTA-LOCAL-ACCEPTANCE](../runbooks/QUOTA-LOCAL-ACCEPTANCE.md) (tests, preuves, commits et passation).

Autres familles de documentation : [intégrations par canal](../integrations/),
[runbooks d'opération](../runbooks/), [gabarits](../templates/), [conception](../design/),
[maquette interface : suivi #118](https://github.com/heraisys-sas/reprise-harness/issues/118).
