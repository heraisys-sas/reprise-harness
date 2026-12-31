# Prototype ACP (#688)

Reprise ouvre elle-même une session de Claude Code et de Codex par l'Agent Client Protocol, suit leurs actions, en refuse une, les arrête et les reprend. Conception et critères : [spécification](../../docs/specs/ACP.md). Résultats : [rapport](REPORT.md).

## Lancer l'essai

```sh
python3 experiments/acp/essai_acp.py
```

Rien à taper ensuite : le rapport s'affiche et s'enregistre dans `rapport-session.txt`, à côté du script (non suivi par git, sans contenu).

- **Prérequis** : Node.js 22 ou plus récent, et au moins un agent installé et connecté (`claude`, `codex` ou celui de ChatGPT.app).
- **Consommation** : quatre courtes demandes par agent, sur l'abonnement connecté. Aucune clé API n'est transmise, et l'essai s'arrête avant toute demande si la connexion n'est pas un abonnement (G1).
- **Effets** : tout se passe dans un dossier temporaire, supprimé à la fin. Les réglages ne changent pas. Une session d'essai par agent reste dans son historique. Au premier lancement, les deux adaptateurs sont installés dans `node_modules/`, ici même (environ 90 Mo).
- **`--agent claude`** ou **`--agent codex`** : un seul agent.
- **`--simulate`** : vrais agents devant un faux modèle local, sans compte ni quota.

## DSH et agy, à ACP natif (#739)

```sh
python3 experiments/acp/essai_acp.py --agent dsh --agent agy
```

État au 30/12/2026, sur Mac : **DSH réussit A1 à A7**, A8 partiel (ACP n'annonce pas la connexion). **agy reste à rejouer d'une traite** : A2 à A7 réussis lors d'un passage, A1 lors du suivant, interrompu par le quota. Ces deux agents ne sont essayés que sur demande, sans Node.js ni mode `--simulate`.

- **agy** : `~/.local/bin/agy acp --stdio --sandbox`, HOME dédié `~/.reprise/antigravity-cli-gemini`, clé AI Studio gratuite gérée par Reprise (la variable `GEMINI_API_KEY` du shell n'est pas lue). L'essai s'arrête si la session ne propose pas « Gemini 4 Hydrogen (Medium) ». La clé gratuite est limitée à 20 requêtes par jour pour ce modèle : compter un seul essai complet par jour. Quota vide, l'essai affiche « quota épuisé (429) ».
- **DSH** : profil dédié `reprise-acp` (autre nom : `REPRISE_ACP_DSH_PROFILE`), surcouche `asi-cloud`/`asi1`. À préparer une fois, **seulement s'il est absent** :
  1. `"/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh" --profile reprise-acp --from-default-profile acp --help`
  2. recopier le bloc `- id: llm-pi-ai` de `~/.dsh/profiles/reprise-dsh/cordis.patch.yml` dans le `cordis.patch.yml` du nouveau profil.

## Demander l'avis de Meta AI

```sh
python3 experiments/acp/avis_metaai.py
```

La question ([question-metaai.md](question-metaai.md)) passe par la voie opérateur de Reprise (`reprise delegate`), avec la connexion Meta AI déjà installée. La réponse s'affiche et s'enregistre dans `rapport-metaai.txt`, non suivi par git. Relancer la commande reprend l'attente sans reposer la question.

## Fichiers

| Fichier | Rôle |
|---|---|
| `client.py` | Client ACP, commun à tous les agents |
| `agents.py` | Tout ce qui est propre à un agent |
| `essai_acp.py` | Mesure de A1 à A8 |
| `fakes.py` | Faux modèles de la simulation |
| `avis_metaai.py`, `question-metaai.md` | Demande d'avis à Meta AI |
| `test_client.py` | Tests, sans Node, réseau ni compte |

Le relais, le journal et le serveur git viennent de [`mcp-inverse/`](../mcp-inverse/README.md).

| Essai | Date | Résultat |
|---|---|---|
| Simulation, Claude Code 2.1.357 et Codex, Linux | 23/12/2026 | A1 à A8 réussis pour les deux |
| Vraie session, Claude Code, Mac | 23/12/2026 | A1 à A8 réussis |
| Vraie session, Codex, Mac | 23/12/2026 | A2 et A4 à A8 réussis ; A1 mal mesuré et A3 non concluant, essai corrigé |
| Relance, Codex, Mac | 23/12/2026 | A1 à A8 réussis |
