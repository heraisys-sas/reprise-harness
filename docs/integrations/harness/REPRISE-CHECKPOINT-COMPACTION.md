# Compaction DSH par checkpoint Reprise — pseudo-modèle « reprise-checkpoint » (#335, lot 3)

> Le pseudo-modèle `reprise-checkpoint` remplace le résumé par modèle de la compaction de DeepSeek Harness par le checkpoint déterministe de Reprise (contrat `docs/contracts/HANDOFF-CHECKPOINT-CONTRACT.md`, section « Point d'accès compaction »). Aucun réseau sortant. Par défaut, il ne fait aucune inférence : le serveur convertit les messages wire et rend le checkpoint balisé `<reprise-checkpoint>`. Les options `--assistant-facts` et `--turn-rank` ajoutent une inférence locale (AFM) ou passent par le relais PCC.

## Démarrer le serveur

```
reprise checkpoint-completions-serve [--port 8778] [--token JETON | --token-file CHEMIN] [--max-chars N] [--assistant-facts none|system|pcc|auto] [--turn-rank none|system]
    [--prefilter none|hybrid|bm25_mmr] [--local-narrow] [--fact-ranker spread|density_quartiles]
    [--instant-prefilter] [--fallback-facts] [--model-profile default|asi1|claude-200k|gpt-128k|compact-32k]
    [--pcc-prefilter-share PART]
```

Serveur au premier plan ; il imprime une ligne JSON (`listen`, `token` quand il est généré). Écoute loopback seulement (`--host` refusé hors 127.0.0.1/::1) ou `--socket CHEMIN` sous `~/.reprise/run/` (dossier 0700, socket 0600). `--max-chars` (défaut 81 000, décision opérateur 09/12, #335) est la cible de taille du checkpoint. C'est un seuil souple : quand le contenu protégé le dépasse, le checkpoint sort plus gros, avec `over_budget=1`.

**Trois limites distinctes** (constat du 08/12, #335) :
- **`--max-chars` (Reprise)** : cible souple, décrite ci-dessus. En 4 jours de production, 7 compactions sur 21 l'ont dépassée, toutes acceptées par DSH.
- **`maxTokens` (DSH)** : il se règle dans le profil (provider et `modelPolicies`) et DSH l'envoie avec chaque demande. Le serveur Reprise **ne le lit pas**. DSH semble ne tronquer que sur un `finish_reason: "length"` du fournisseur, alors que le serveur renvoie toujours `stop`. Vérifié côté serveur le 08/12 : 94 657 caractères (23 664 tokens annoncés) rendus en entier avec `stop`. **L'acceptation par DSH d'une sortie au-delà de 8192 tokens reste à confirmer en conditions réelles** (choix d'agent, à valider).
- **Règle de DSH « summary is not smaller than the shadowed content »** : DSH refuse un résumé qui n'est pas plus petit que la plage qu'il remplace. Ce cas a été observé une fois ; la compaction suivante a réussi. C'est un report, pas une perte.

Garder `--max-chars` cohérent avec le `maxTokens` du profil : environ 3 caractères par token en français, d'où au moins 27 000 tokens pour 81 000 caractères (décision opérateur 09/12, #335).

**Lancement automatique.** Le superviseur de services de Reprise (#338, `reprise/service_supervisor.py`) démarre ce serveur lui-même sur `127.0.0.1:8778`, avec `--assistant-facts auto --turn-rank system --prefilter hybrid --fact-ranker density_quartiles --instant-prefilter --fallback-facts --model-profile asi1` (détail au contrat, section « État du code ») et le jeton `~/.reprise/run/checkpoint-completions.token` (créé en 0600 s'il manque) ; journal : `checkpoint-completions.log` dans l'état privé de Reprise. Il le relance au tick s'il ne répond plus à `connect()` ; un serveur qui répond est laissé en place (docstring du module, #338). Le lancement manuel ci-dessus sert aux essais.

## Ligne de profil DSH (`cordis.patch.yml`)

Le profil de référence `harness/profile/cordis.patch.yml` contient déjà ces deux blocs pour le préréglage `asi1-orchestrator`. DSH lit le jeton dans la variable `REPRISE_CHECKPOINT_TOKEN`, à remplir avec le contenu de `~/.reprise/run/checkpoint-completions.token`.

Dans le bloc `llm-pi-ai` (providers), ajouter le provider local :

```yaml
      reprise-checkpoint:
        displayName: Reprise — checkpoint de compaction (local)
        api: openai-completions
        baseURL: http://127.0.0.1:8778/v1
        apiKey: <jeton imprimé au démarrage>   # ou apiKeyEnv: REPRISE_CHECKPOINT_TOKEN
        models:
          - id: reprise-checkpoint
            contextWindow: 200000
            maxTokens: 27000          # >= 81 000 car. / 3 (décision opérateur 09/12, #335)
```

Dans la policy du plugin `@deepseek-ai/dsh-compaction-basic` (`modelPolicies`), pointer la synthèse sur ce provider pour la session visée :

```yaml
                    - provider: asi-cloud            # provider/model de la session visée
                      model: asi1
                      summarizationProvider: reprise-checkpoint
                      summarizationModel: reprise-checkpoint
                      maxTokens: 27000
```

Puis recharger le profil (une nouvelle session DSH suffit). La compaction n'appelle plus de modèle distant : tout passe par le serveur local.

## Ce que le serveur garantit (résumé)

- Jeton local exigé (`Authorization: Bearer`) ; refus de tout autre modèle ; écoute loopback/socket privé uniquement.
- Tout message `user` du fil est une **consigne du demandeur** (rang 2, `origin: harness:dsh`, plafond 4000 caractères, sans autorité d'interdit ni de décision) : jamais un tour opérateur (rang 1), réservé au lecteur du journal natif (lot 2) et aux arbitrages Reprise — anti « Compaction Laundering ».
- Secrets masqués avant tout traitement ; identifiants (chemins, branches, `request_key`, SHA) restitués verbatim au registre ; checkpoint réinjecté fusionné sans perte (idempotent sur 3 compactions).
- Option `--assistant-facts` (lot 4) : faits côté assistant par AFM local (`system`), PCC par le relais #334 (`pcc`) ou les deux selon la disponibilité (`auto`) ; défaut `none` (aucune inférence). Citations verbatim vérifiées mécaniquement ; échec d'extraction sans effet sur la compaction.
- Option `--turn-rank` (#385) : au-delà du budget, l'AFM local (`system`) classe les tours opérateur candidats à la réduction ; les tours importants sont raccourcis ou retirés après les autres. Défaut `none` (aucune inférence) ; le superviseur passe `system` ; échec sans effet sur la compaction (décision opérateur 07/12, #385).
- Options #405–#407 et #452 (`--prefilter`, `--fact-ranker`, `--instant-prefilter`, `--fallback-facts`, `--model-profile`, `--local-narrow`) : ordre des morceaux de l'AFM local, tri des faits au budget, faits sans modèle et repli déterministe, budget adaptatif. Défauts neutres ; le superviseur active tout sauf `--local-narrow`. `--pcc-prefilter-share` (essai #402) reste désactivé : le texte envoyé à PCC n'est pas réduit (décision opérateur 10/12, #402). Règles de sélection : contrat, section « Sélection au budget ».
- Limites : tours wire plafonnés, pas de magasin de pièces jointes (collés en ligne jusqu'à 200 000 caractères), usage estimé. Détail au contrat.
