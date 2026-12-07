# Compaction DSH par checkpoint Reprise — pseudo-modèle « reprise-checkpoint » (#335, lot 3)

> Le pseudo-modèle `reprise-checkpoint` remplace le résumé par modèle de la compaction de DeepSeek Harness par le checkpoint déterministe de Reprise (contrat `docs/contracts/HANDOFF-CHECKPOINT-CONTRACT.md`, section « Point d'accès compaction »). Aucune inférence, aucun réseau sortant : le serveur convertit les messages wire et rend le checkpoint balisé `<reprise-checkpoint>`.

## Démarrer le serveur

```
reprise checkpoint-completions-serve [--port 8778] [--token JETON | --token-file CHEMIN] [--max-chars N] [--assistant-facts none|system|pcc|auto] [--turn-rank none|system]
```

Serveur au premier plan ; il imprime une ligne JSON (`listen`, `token` quand il est généré). Écoute loopback seulement (`--host` refusé hors 127.0.0.1/::1) ou `--socket CHEMIN` sous `~/.reprise/run/` (dossier 0700, socket 0600). `--max-chars` (défaut 24 000) borne le checkpoint : DSH streame avec `maxTokens: 8192`, une sortie plus longue serait tronquée et refusée fail-closed côté DSH.

## Ligne de profil DSH (`cordis.patch.yml`)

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
            maxTokens: 8192
```

Dans la policy du plugin `@deepseek-ai/dsh-compaction-basic` (`modelPolicies`), pointer la synthèse sur ce provider pour la session visée :

```yaml
                    - provider: asi-cloud            # provider/model de la session visée
                      model: asi1
                      summarizationProvider: reprise-checkpoint
                      summarizationModel: reprise-checkpoint
                      maxTokens: 8192
```

Puis recharger le profil (une nouvelle session DSH suffit). La compaction n'appelle plus de modèle distant : tout passe par le serveur local.

## Ce que le serveur garantit (résumé)

- Jeton local exigé (`Authorization: Bearer`) ; refus de tout autre modèle ; écoute loopback/socket privé uniquement.
- Tout message `user` du fil est une **consigne du demandeur** (rang 2, `origin: harness:dsh`, plafond 4000 caractères, sans autorité d'interdit ni de décision) : jamais un tour opérateur (rang 1), réservé au lecteur du journal natif (lot 2) et aux arbitrages Reprise — anti « Compaction Laundering ».
- Secrets masqués avant tout traitement ; identifiants (chemins, branches, `request_key`, SHA) restitués verbatim au registre ; checkpoint réinjecté fusionné sans perte (idempotent sur 3 compactions).
- Option `--assistant-facts` (lot 4) : faits côté assistant par AFM local (`system`), PCC par le relais #334 (`pcc`) ou les deux selon la disponibilité (`auto`) ; défaut `none` (aucune inférence). Citations verbatim vérifiées mécaniquement ; échec d'extraction sans effet sur la compaction.
- Option `--turn-rank` (#385) : au-delà du budget, l'AFM local (`system`) classe les tours opérateur candidats à la réduction ; les tours importants sont raccourcis ou retirés après les autres. Défaut `none` (aucune inférence) ; le superviseur passe `system` ; échec sans effet sur la compaction (décision opérateur 07/12, #385).
- Limites : tours wire plafonnés, pas de magasin de pièces jointes (collés en ligne jusqu'à 200 000 caractères), usage estimé. Détail au contrat.
