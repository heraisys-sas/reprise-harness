== dsh (ACP natif, dsh-acp 0.4.0-rc.1, DSH 0.3.0-rc.5)

Mesuré :
- initialize : OK (agentInfo deepseek-harness-acp 0.0.1 ; mcpCapabilities.http ; sessionCapabilities close/list/resume ; authMethods []).
- session/new : OK (sessionId renvoyé).
- session/set_model : absent (-32601).
- session/prompt : ÉCHEC auth : « Authentication Fails, Your api key: ****g5h1 » (DEEPSEEK_API_KEY du coffre, invalide).

Cause racine (vérifiée en sources, paquet dsh-acp) :
- Le bundle dsh-acp-app force en dur provider: deepseek-official / model: deepseek-v4-flash dans son cordis.patch.yml ; cette config explicite du plugin prime sur agent-default-model (asi-cloud/asi1), pourtant correctement composé.
- La clé est résolue par le coffre dsh-credentials (apiKeyEnv = nom de référence) ; « a stored key outranks the launching environment » : injecter ASI_API_KEY dans l'env de l'enfant est sans effet.

Correction (prête, application bloquée par sandbox) :
- Ajouter au patch du profil reprise-acp (~/.dsh/profiles/reprise-acp/cordis.patch.yml) :
    - id: acp
      config:
        provider: asi-cloud
        model: asi1
- Alternative par session : session/set_config_option { configId: "model", value: "[\"asi-cloud\",\"asi1\"]" } (persisté par session, restauré au resume).

Corrections d'essai à retenir pour la suite :
- La voie DSH ACP n'est pas `dsh --profile reprise-dsh` mais le profil dédié `acp` (dsh --from-default-profile acp --profile <nom>), bundle dsh-acp-app.
- dsh-subagent-acp (client de référence) non livré en 0.3.0-rc.5.

## agy en OAuth (27/12, 12:15) — ESSAI AU VERT

Deux voies d'auth annoncées par `agy acp` : `oauth-personal` (« Continue with Google ») et
`gemini-api-key`. Sans `authenticate`, session/new répond « Authentication required ».
`authenticate oauth-personal` réussit **sans interaction** : le CLI réutilise le jeton
unifié de l'app desktop (`~/.gemini/antigravity-cli/antigravity-oauth-token-unified`).

`REPRISE_ACP_AGY_AUTH=oauth-personal python3 -B experiments/acp/essai_acp.py --agent agy` :
**A1–A7 réussis**, A8 partiel, sortie 0 (agy 1.6.4). Le 429/timeout de la veille venait du
provider forcé « gemini » (clé AI Studio quota-bloquée), pas du CLI ni d'ACP.

Implémentation : `AGY_AUTH_ENV` dans agents.py (défaut `gemini-api-key`, comportement
préservé ; `oauth-personal` = env en liste blanche SANS clé, HOME standard pour lire le
jeton desktop) ; `AGENT_DEFAULT_AUTH['agy']` lit `REPRISE_ACP_AGY_AUTH` dans client.py.
Mesure A1 corrigée pour les natifs : pas de journal natif distinct, la couverture ACP
seule fait foi (chaque action vue est journalisée, rien hors journal).

Nota opérateur (27/12) : la route OAuth n'est pas gratuite à ce jour — l'essai valide la
mécanique, pas un coût nul ; la voie clé AI Studio reste le comportement par défaut.

## Résultat final (27/12, 11:40) — SURCHARGE APPLIQUÉE, ESSAI AU VERT

Surcharge `- id: acp / config: provider asi-cloud, model asi1` ajoutée au patch du profil
(approuvée par l'opérateur). dump-config confirme la surcharge du bundle.

`python3 -B experiments/acp/essai_acp.py --agent dsh` : **A1–A7 réussis**, A8 partiel
(route gratuite vérifiée dans la config ; l'ACP n'annonce pas la connexion). Sortie 0.
Rapport des critères : experiments/acp/rapport-session.txt.
