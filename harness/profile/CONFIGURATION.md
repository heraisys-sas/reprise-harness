# Configuration DeepSeek Harness — 11 octobre 2026

Configuration de référence pour Harness desktop 0.2.0-rc.2. Installation locale sous `~/.dsh` (ou `DSH_HOME`) ; sauvegardes sous `backups/`. Ce document décrit les vérifications initiales, pas un inventaire garanti du profil actuel. Neuf compétences sont désormais fournies (`harness/skills/`) ; les vérifications historiques ci-dessous portaient sur quatre compétences.

Plugins officiels retenus dans le preset Standard : shell, fichiers et recherche, jobs, compétences, recherche web/lecture, compaction, planification, objectifs et délégation. L'adaptateur multi-fournisseurs `dsh-llm-pi-ai` est maintenant configuré pour `openai-codex`. Aucune nouvelle bibliothèque téléchargée. Quatre compétences locales : code, DevOps, preuves scientifiques et orchestration. L'outil Crossref utilise uniquement Python standard et les certificats système.

Réglages effectifs : raisonnement DeepSeek faible par défaut, huit sous-agents actifs maximum, profondeur de délégation deux, aucun modèle Morph proposé aux sous-agents (décision opérateur 27/12). Sélection des sous-modèles autorisée pour Flash/Pro sur les deux routes DeepSeek et Luna/Sol/Astra sur OpenAI Codex. Les modèles OpenAI sont ceux du catalogue livré; leur présence ne prouve pas leur disponibilité dans le compte. Les règles recommandent une escalade selon la difficulté et deux cycles de correction maximum. Ces deux cycles sont une consigne comportementale; les limites de concurrence/profondeur sont techniques. Aucun plafond monétaire ou compteur global de tokens n'est imposé par cette configuration.

Préférences : français, code concis, commentaires utiles seulement, bibliothèque standard et dépendances existantes en priorité, sources scientifiques vérifiées quand pertinentes, préparation des plans et du rollback DevOps.

## Activation et accès OpenAI

Ouvrir une nouvelle conversation avec le preset Standard après relancement de DeepSeek Harness. Les anciennes sessions peuvent conserver leur sélection de modèle et leurs permissions de délégation.

**Attention : la sélection du fournisseur `openai-codex` dans DSH utilise une route directe Harness, non la délégation MCP Reprise.** Pour la route Reprise, consulter [DSH → Reprise → Codex](../../docs/integrations/harness/DSH-REPRISE-CODEX-ROUTE.md), découvrir `reprise_backends` et appeler explicitement `reprise_delegate(backend="codex", ...)`. Dans les paramètres de modèles/fournisseurs de Harness, se connecter à `openai-codex` via OAuth ChatGPT. La session ChatGPT de cette application n'est pas automatiquement transférée à Harness. Vérifier ensuite les modèles réellement disponibles avec une courte tâche. Ne pas entrer de clé API OpenAI pour utiliser le forfait ChatGPT : l'accès par clé API relève d'une facturation distincte. Voir la [documentation officielle d'authentification](https://learn.chatgpt.com/docs/auth).

OpenRouter reste désactivé. Son ajout nécessitera une clé, un choix de modèles effectivement disponibles et un budget séparé; l'adaptateur multi-fournisseurs installé est prévu pour ce type de route.

## Vérifications

- Composition Cordis avec les overrides : réussie.
- Démarrage du profil temporaire avec le runtime Electron de l'application : réussi; serveur de test arrêté.
- Découverte des quatre compétences par le registre natif : réussie.
- Recherche Crossref réelle du DOI `10.1038/nature14539` : réussie.
- Concordance des sept fichiers installés avec les sources : vérifiée.

Les appels de modèles, l'authentification OpenAI et les économies de tokens ne sont pas encore validés. Le démarrage de test ne prouve pas le chargement dans une ancienne conversation de l'application.

## Retour arrière

La sauvegarde contient le patch desktop original et un manifeste des fichiers créés. Pour revenir à l'état initial, fermer Harness, restaurer le patch original et retirer uniquement les fichiers marqués `previously_existed: false` dans le manifeste. Ne pas supprimer les identifiants ou les sessions.

## État du routage — 14 octobre 2026

La sélection de modèle reste pilotée par les instructions tant que le plugin n’est pas activé. Le test isolé de `dsh-subagent-router` 0.6.0 a réussi sur le plan logiciel, mais a reproduit un classement insuffisant de certaines demandes françaises. Voir [archive/routing-plugins/embeddings/README.md](../../archive/routing-plugins/embeddings/README.md). Le helper Apple de routage est désormais implémenté dans `archive/routing-plugins/embeddings/` (archivé, #326), avec deux moteurs et un test de délégation local ; il reste expérimental et non activé dans le profil quotidien.

## Mode `asi1-orchestrator` — effort bas (25 octobre 2026)

La documentation ASI:One consultée le 26 octobre indique désormais un défaut équilibré pour `asi1`, qui raisonne toujours ; l'ancienne affirmation « maximale » n'est pas retenue. Cela n'atteste pas le défaut du endpoint CUDOS. Sans déclaration `reasoningEfforts` ni capacité de catalogue, `dsh-llm-pi-ai` matérialise le modèle comme non-raisonneur et n'envoie pas ce paramètre. Voir le [contrat ASI1](../../docs/contracts/ASI1-ORCHESTRATION-CONTRACT.md) pour mini, la route directe et les preuves requises.

Le patch déclare `reasoningEfforts` sur `asi1` pour la route directe `asi-cloud`, avec `supportsReasoningEffort: true` et `supportsDeveloperRole: false`. Le plugin [`reprise/asi1-orchestrator-effort.cjs`](../../reprise/asi1-orchestrator-effort.cjs), monté dans le preset `asi1-orchestrator`, force `low` sur toute requête `asi1` de ce mode, y compris si la session avait sélectionné une autre profondeur. Les autres presets, les modèles Flash et les workers ne sont pas modifiés. La route proxy planner n'est pas proposée : son implémentation n'est pas disponible selon la confirmation de CUDOS.

Un preset DSH ne choisit pas le modèle : `agent-default-model` est global et son `reasoningEffort` s'appliquerait à toutes les nouvelles sessions et à leurs sous-agents. Le mode doit donc être ouvert avec `asi-cloud/asi1` sélectionné ; le preset garantit alors l'effort `low` pour ce mode.

Reprise peut déployer cette capacité depuis **Intégrations Harness** avec l’option **Effort bas pour le mode asi1-orchestrator** (`harness-integration-plan --asi1-effort`) : elle installe le plugin sous `PROFIL/.reprise/plugins/`, insère une entrée marquée dans la liste `plugins` du preset `asi1-orchestrator` et n’insère les déclarations `reasoningEfforts`/`compat` que si elles manquent, avec marqueurs et empreintes. Une déclaration déjà présente est conservée et n’est pas retirée. Voir [HARNESS-INTEGRATION.md](../../docs/integrations/harness/HARNESS-INTEGRATION.md#effort-bas-du-mode-asi1-orchestrator-25-octobre-2026).

Sources : [Reasoning](https://docs.asi1.ai/documentation/build-with-asi-one/reasoning), [OpenAI Compatibility](https://docs.asi1.ai/documentation/build-with-asi-one/openai-compatibility), [Models](https://docs.asi1.ai/documentation/models).

## Compaction par `reprise-checkpoint` — 13 décembre 2026

Le préréglage `asi1-orchestrator` compacte `asi-cloud/asi1` et `asi-cloud/asi1-mini` par le pseudo-modèle local `reprise-checkpoint` (#335), déclaré dans `llm-pi-ai`, avec `maxTokens` 27000 (décision opérateur 09/12, #335). Pour asi1, le compactage se déclenche à 80 % de la fenêtre (`thresholdRatio` 0.8, `headroomTokens` 0), DSH garde intacts environ 30 000 tokens de messages récents (`retainTokens` 30000, décision opérateur 26/12, #335) et le plugin [`reprise/asi1-prune-last-resort.cjs`](../../reprise/asi1-prune-last-resort.cjs) réserve l'élagage de DSH au dernier recours (décision opérateur 24/12, #694). DSH lit le jeton du serveur local dans `REPRISE_CHECKPOINT_TOKEN`, à remplir avec le contenu de `~/.reprise/run/checkpoint-completions.token`. La copie de référence n'est donc plus byte-identique au profil live tant que ce dernier n'a pas été comparé et fusionné (`install.py` refuse un patch live divergent). Guide : [REPRISE-CHECKPOINT-COMPACTION](../../docs/integrations/harness/REPRISE-CHECKPOINT-COMPACTION.md).

## Synchronisation de la copie de référence — 27 décembre 2026

`cordis.patch.yml` reprend du profil en service les déclarations de modèles et de fournisseurs (`llm-pi-ai`) : fenêtre d'ASI1, sortie de 16 384 tokens, attentes entre deux essais, délai du checkpoint local, API de Morph. Aucune clé n'y figure, seulement des noms de variables.

Deux éléments propres à chaque Mac n'y sont plus : le bloc `REPRISE MANAGED INTEGRATION`, que Reprise écrit elle-même (`reprise harness-integration-plan` puis `-apply`), et le dossier DSH des plugins, noté `<DSH_HOME>` et rempli par `install.py`.

La copie n'est pas un miroir : les réglages personnels du profil en service (préréglages livrés surchargés, RTK, modèles proposés aux sous-agents) restent sur le Mac. Quand un préréglage livré est surchargé, ASI1 y suit la même politique que `asi1-orchestrator` : compactage à 80 % (décision opérateur 27/12).

## Synchronisation de la copie de référence — 29 octobre 2026

> État du 29/10, dépassé : voir la section du 27 décembre.

`cordis.patch.yml` est redevenu un miroir exact (byte-identique) du patch live `~/.dsh/profiles/desktop/cordis.patch.yml`, vérifié par `cmp`. Il intègre : catalogues Morph (API `openai-responses`, 7 modèles) et Xiaomi (`xiaomi`, `xiaomi-token-plan-ams`), `models: []` sur `llm-deepseek`, `agent-default-model` = `asi-cloud/asi1`, `session-log-deepseek` désactivé, `transcriptView: detailed`, fenêtres de contexte ASI:Cloud corrigées (asi1 300k), suppression des clés `compat` dupliquées et le bloc `# BEGIN REPRISE MANAGED INTEGRATION` (généré par Reprise,chemins absolus — ne pas éditer à la main). Le bundle web Brave ne figure pas ici : il s'applique comme couche bundle, pas dans ce patch de profil. Depuis le 29/10/2026, ce bundle (`dsh-web-search-brave-local`) vit dans le dépôt dédié `heraisys-sas/dsh-customization` (décision opérateur : la personnalisation DSH est hors du dépôt Reprise, issue #88 fermée). `install.py` refuse tout déploiement si le patch live a divergé (`Profile changed since inspection`) : fusion manuelle requise dans ce cas.
