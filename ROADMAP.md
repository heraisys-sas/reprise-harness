# Reprise — suites convenues

Le reste à faire vit ici, en quatre sections ; chaque item pointe vers son issue ou son contrat.
L'historique détaillé des lots datés (21/10 → 04/11) reste consultable dans Git et le [CHANGELOG](CHANGELOG.md).
L'audit d'écart de référence : [#119](https://github.com/heraisys-sas/reprise-harness/issues/119) (fermée).

## Livré

- **Aller-retour Claude Desktop gratuit** : Quick Apply → `get_task` → `submit_result`, `await_task` borné, boîte de réception des résultats (0.1.17/0.1.18) — [contrat](docs/contracts/DELEGATION-PERSISTENCE.md).
- **Reprise Codex après quota à l'échéance**, sessions goal incluses (#109) **dans le périmètre du moteur actuellement admissible** ; délégation Codex avec reçus durables — [rôles](docs/contracts/HARNESS-ROLES-CONTRACT.md). Cela ne garantit pas les threads du Desktop privé stdio ni les autres harness.
- **Clones d'app à identité propre et version gelée** : ReChatGPT.app / ReClaude.app gérés par la même logique inspect/plan/apply/verify (contrat [APP-CLONES-CONTRACT](docs/contracts/APP-CLONES-CONTRACT.md), runbook [APP-CLONES](docs/runbooks/APP-CLONES.md)) ; le holder dédié démarre sur la copie quand elle existe.
- **Route ChatGPT de bout en bout** : admission durable → dispatch holder CDP (Entrée, profil dédié, reçus bornés) → capture de réponse (WS `conversation-turn-complete` + MutationObserver + lecture rendue ancrée + sentinel) → résultat livré au délégant — preuve live t1 (17/11/2026), dispatch alors opt-in (`--chatgpt-dispatch`), actif par défaut depuis #252/#282 (`--no-chatgpt-dispatch` pour le couper) ; issues #127/#152/#156/#226 clôturées.
- **Installation/maintenance** `inspect/plan/apply/verify/remove` des composants Reprise (app, scheduler, profils Harness, connecteur), déploiements réels 0.1.13→0.1.18 — [contrat](docs/contracts/INSTALLATION-CONTRACT.md).
- Registre projets (UUID ↔ workspaces), mémoire scoping par projet/work, checkpoints chiffrés.
- Connecteur Claude Desktop unifié, Quick Apply CDP direct (applyd supprimé), barrières de dispatch séparées.
- Restructuration du dépôt (`reprise/`, `docs/`, `tools/`, `harness/`, `routing/` — archivé dans `archive/routing-plugins/`, #326) + charte [USAGE](USAGE.md) ; révision de spec (audit d'écart, index des contrats, #119).
- Suppression des plafonds quotidiens locaux, tous backends — [CACHE-POLICY](docs/contracts/CACHE-POLICY.md).
## En cours

- **Reprise après quota de tout travail interrompu** : reconnaître le signal sur le bon Desktop, conserver la session, tenter la continuation native à l'échéance sans imposer de nouvelle mesure de quota ; #10, [contrat](docs/contracts/QUOTA-CONTINUATION-CONTRACT.md), [tests locaux](docs/runbooks/QUOTA-LOCAL-ACCEPTANCE.md). La généralisation reste **non livrée**.
- **Codex stdio** : index passif #170 intégré (un seul CODEX_HOME sur le Mac testé), écriture par propriétaire non prouvée ; mode partagé socket retiré sur dev par #172 (CLI/RPC Codex indépendant préservé), `codexd` inchangé. `chatgptd` reste une cible, pas un service déjà livré.
- **Pont ChatGPT Desktop** : release et redéploiement des connecteurs gérés (DeepSeek, Claude, ChatGPT) après fermeture de la route ; preuve de coexistence avec l'application opérateur — `operator_isolation_verified` reste `false`.

- Unification des surfaces MCP : attente bornée des résultats Claude (#111) livrée ; réunion des délégations restante. L'ancien connecteur mémoire séparé est retiré (#324, 30/11) ; une mémoire commune, `memory.sqlite`, est exposée par le pont principal depuis D07 (20/12).
- **Mémoire recentrée sur Reprise (#324)** : trois mémoires (état opérationnel, connaissance reconstructible #314, faits privés approuvés). La mémoire privée est traitée par le modèle Apple, sur l'appareil ou sur Private Cloud Compute : PCC est autorisé sans intervention humaine depuis la décision du 01/12/2026, et aucun autre traitement distant n'est admis (correction 30/11 : Siri AI repose sur AFM 3, pas sur Gemini). Le lot L1 retire le connecteur `reprise-memory`, le serveur MCP et les brouillons du volet Apple Pilot, sans perte de données. Lots suivants :
  - L2 : fiche projet (faits proposés, approuvés, purge ; expiration des propositions à 14 jours) ;
  - L3 : résumé d'état opérationnel envoyé à AFM (≤ 2000 tokens sur 8192).
- **Hyperviseur déterministe** ([inventaire archivé](archive/docs-20261220/docs/design/HYPERVISOR-DETERMINISM.md)) : service gh #270 (`OP_PATHS` #306 livré), travail sur issue #299 (take/save/finish et `reprise work gc` livrés), rôles par dépôt #307, pipeline à rôles #268.
- Session goal « Siri 27.2 » : pilot Apple Intelligence, clarification locale, guided generation (#111 et voisins).- Interface : contrat #118 (défauts appliqués + mode avancé) — maquette en itération.

## À faire

- **Work/Cowork déléguable** : pilote réel (une entrée, un livrable, un reçu) — lancement Cowork `unknown` ; [contrat](docs/contracts/HARNESS-SUPERVISION-ARCHITECTURE.md).
- **Détection de boucles** (`loop_signatures`) + budgets parent/sous-agents — calibrage sur traces positives et légitimes.
- **Journal normalisé unique** et `work_id` transverse — étape 1 de la livraison progressive.
- **Compactage natif commandable** (observation seule aujourd'hui).
- **Rattachement générique** des travaux après redémarrage (au-delà de l'inbox Claude).
- **Triage sémantique des journaux** : implémentation du design #118 (NLEmbedding → FM, fenêtre et budget bornés).
- **Synthèse d'activité des paires** : port SwiftUI de la maquette validée (#118).
- **Renommage coordonné des identifiants hérités** (`local.agent-resume` → `local.agent-reprise`, `local.reprise.vault.v1`) — livré (seul le fallback de migration Trousseau reste dans `Vault.swift`).
- **D3** (compte macOS vierge, mises à jour interrompues) et **D4** (signature, notarisation, distribution) — [installation](docs/contracts/INSTALLATION-CONTRACT.md).
- Critère d'entrée des futurs harness : matrice tenue à jour, fixtures par adaptateur.

## Retiré / abandonné

- Plafonds quotidiens locaux (tous backends) — retirés, compteurs inertes ; [CACHE-POLICY](docs/contracts/CACHE-POLICY.md).
- `claude_desktop_applyd` — supprimé ; dispatch CDP direct par `claude_desktop_quick.py` (#102).
- Proxy planner CUDOS — retiré (absence confirmée chez le fournisseur) ; [archive](archive/asi1-planner-proxy/README.md).
- Chaîne de traduction FR→EN et intégration `engines.py` de Super Decider — rejetées par la revue croisée ; consolidé dans [HARNESS-ROLES-CONTRACT](docs/contracts/HARNESS-ROLES-CONTRACT.md).
- Routage heuristique par défaut dans le profil desktop — décision opt-in (asymétrie FR/EN observée).
