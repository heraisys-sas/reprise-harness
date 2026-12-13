# Archive des plugins de routage DSH — 30 novembre 2026

Ce dossier contient deux plugins DSH optionnels, retirés de l'arbre actif (#326) :

- `embeddings/` : RouteEmbedding, routeur local par embeddings Apple (helper Swift, deux moteurs, banc d'évaluation, patchs de reproduction, jeux d'entrée).
- `roles/` : routage par rôles planner/executor.

**Pourquoi archivés** : aucun profil DSH ne les utilisait au 30/11/2026, ils n'ont jamais été embarqués dans l'application et la CI ne les teste pas. Le routage réel de Reprise est dans `reprise/`.

**Réinstallation** : depuis la racine du dépôt, `archive/routing-plugins/embeddings/bootstrap`, `build` puis `install NOM_DU_PROFIL` (idem pour `roles/`) ; ils installent le paquet `file:` local via `dsh plugin add`. Les chemins internes des README sont relatifs à `routing/` avant l'archivage : remplacer `routing/` par `archive/routing-plugins/`.

Les JSON de résultats d'évaluation ne sont plus suivis ; ils se régénèrent par les scripts de `embeddings/` (voir son README) et restent dans l'historique Git.
