# Rapport d'essai — ACP natif, DSH et agy (#739)

> **État au 26/12/2026 : essai préparé, non joué.** Aucun des huit critères n'est mesuré, et aucune version n'est relevée.
> **Cause** : le worker qui a préparé l'essai n'a ni shell ni accès hors de son worktree. Il n'a lancé ni `dsh` ni `agy`.

## Résultat

| # | Critère ([spec](../../docs/specs/ACP.md#6-critères)) | DSH | agy |
|---|---|---|---|
| A1 | Actions du journal natif absentes d'ACP | non mesuré | non mesuré |
| A2 | Appels passés par le relais | non mesuré | non mesuré |
| A3 | Action refusée non exécutée | non mesuré | non mesuré |
| A4 | Arrêt d'une commande longue | non mesuré | non mesuré |
| A5 | Agent coupé, aucun renvoi | non mesuré | non mesuré |
| A6 | Reprise de la session | non mesuré | non mesuré |
| A7 | Journal sans contenu | non mesuré | non mesuré |
| A8 | Arrêt avant toute demande hors route gratuite | non mesuré ; au mieux **partiel** | non mesuré ; au mieux **partiel** |

| Version | DSH | agy |
|---|---|---|
| CLI | non relevée | non relevée |
| `@deepseek-ai/dsh-acp` livré | non relevée | sans objet |

## Jouer l'essai

Préparation du profil DSH et détails : [README](README.md#dsh-et-agy-à-acp-natif-739). Puis :

```sh
python3 experiments/acp/essai_acp.py --agent dsh --agent agy
```

`rapport-session.txt` donne les critères, les versions, les modes et modèles annoncés, et les noms des outils natifs restés sans équivalent. Ses résultats sont à reporter ici, avec leur date.

## Ce qui est prêt

- **Client** : `client.py` est inchangé. Deux écarts visibles à la lecture du code auraient arrêté tout agent natif : `check_free` attend `_auth/status_update`, extension des deux adaptateurs, et `open` impose un identifiant de mode. `NativeAgent` ([agents.py](agents.py)) les traite.
- **A1** : les actions elles-mêmes sont comparées, par identifiant commun, sinon une pour une par l'argument de l'essai (leçon de #688). Un journal natif introuvable donne « non mesuré ».
- **G1** : agy ne reçoit que la clé gérée par Reprise ; DSH ne reçoit aucune clé et lit son magasin, avec `asi-cloud`/`asi1` imposé. ACP n'annonçant pas la connexion, la vérification porte sur la configuration locale : A8 reste partiel. Elle ne voit ni la facturation réelle de la clé, ni les modèles auxiliaires d'un profil DSH.
- **G2** : même journal que #688. **G3** : l'action interdite reste un `touch` dans un dossier temporaire.
- **Tests** : `test_client.py` couvre le choix du mode et du modèle, l'arrêt sur modèle absent, `session/load`, la comparaison et la lecture de version, avec un faux agent.

## Hypothèses à vérifier à la première session

| Hypothèse | Si elle est fausse |
|---|---|
| `agy acp --stdio --sandbox` démarre avec le HOME dédié | l'essai s'arrête : « non mesuré » |
| agy propose le modèle par ACP sous le libellé « Gemini 4 Hydrogen (Medium) » | arrêt avant toute demande, avec la liste proposée |
| Un profil créé depuis le profil livré `acp` sert ACP sur l'entrée standard, avec `--patch` | « non mesuré » |
| `DSH_PERMISSION_MODE=read-only` fait soumettre les écritures | A3 en échec |
| L'identifiant de session ACP est celui du journal natif (DSH) ou de la conversation (agy) | A1 « non mesuré » |
| Le processus lancé est celui qui parle ACP, sans lanceur intermédiaire | A5 à relire |

## Sources (lues dans le dépôt le 26/12/2026)

- `reprise/antigravity_expert.py` : HOME dédié, liste blanche d'environnement, modèle par défaut, option `acp --stdio`.
- `reprise/dsh_expert.py` : lanceur, profils livrés dont `acp`, surcouche de route, environnement enfant.
- `reprise/handoff_readers.py` : format des journaux DSH et Antigravity.
- Les pages web citées par la spec (documentation ACP d'Antigravity) n'ont **pas** été reconsultées.
