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

## Résultat final (27/12, 11:40) — SURCHARGE APPLIQUÉE, ESSAI AU VERT

Surcharge `- id: acp / config: provider asi-cloud, model asi1` ajoutée au patch du profil
(approuvée par l'opérateur). dump-config confirme la surcharge du bundle.

`python3 -B experiments/acp/essai_acp.py --agent dsh` : **A1–A7 réussis**, A8 partiel
(route gratuite vérifiée dans la config ; l'ACP n'annonce pas la connexion). Sortie 0.
Rapport des critères : experiments/acp/rapport-session.txt.
