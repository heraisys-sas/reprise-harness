# dsh-acp dans Apple Containers (#762)

Image qui lance le serveur ACP de DSH en stdio, route `asi-cloud/asi1` pré-appliquée
à la construction (plus de patch runtime — la divergence Mac/conteneur vue en #739
est impossible par construction). Base `node:22-slim` : host cordis JS pur, sans le
binaire Electron macOS du lanceur `dsh` local.

## Construire

    container build --tag dsh-acp-asi1 experiments/acp/container

Le profil pré-composé (`profile/`) réplique `~/.dsh/profiles/reprise-acp` (#739) :
bundles `dsh-base` + `dsh-acp-app`, surcouche `llm-pi-ai` ASI:Cloud et surcharge du
plugin `acp` (le bundle force `deepseek-official` en dur, la surcharge la gagne).

## État et clé (G1/G2)

La clé n'est ni dans l'image ni en env par défaut : le volume d'état du conteneur
porte `~/.dsh`, et le host lit son propre coffre (`.credentials.yaml`), comme sur le
Mac. Préparer l'état une fois :

    mkdir -p ~/dsh-acp-state/profiles
    cp ~/.dsh/.credentials.yaml ~/dsh-acp-state/   # le conteneur lit son propre coffre
    chmod 700 ~/dsh-acp-state
    chmod 600 ~/dsh-acp-state/.credentials.yaml

À la première exécution, l'entrée installe le profil pré-composé dans ce volume
(s'il est absent) puis exécute `dsh --profile acp`. Le volume doit persister pour
que `session/resume` (critère A6) survive au redémarrage du conteneur.

## Lancer l'essai

    REPRISE_ACP_DSH_CONTAINER=dsh-acp-asi1 \
    REPRISE_ACP_DSH_STATE=$HOME/dsh-acp-state \
    python3 experiments/acp/essai_acp.py --agent dsh

`agents.py::_launch_dsh` détecte l'environnement et lance
le conteneur en stdio avec trois montages : l'état sur `/root/.dsh`, le dossier
temporaire de l'essai en lecture-écriture sur `/essai-work`, et
`experiments/mcp-inverse` en lecture seule sur `/opt/essai-mcp`. Le cwd, les
prompts et la commande MCP passée à `session/new` sont remappés en chemins
conteneur (`agents.container_remap`) : le relais tourne dans le conteneur
(`python3 /opt/essai-mcp/relay.py`, serveur `/opt/mcp/bin/mcp-server-git`
installé dans l'image), et son journal `/essai-work/relais.jsonl` est relu côté
hôte par le volume partagé. Les vérifications de fichiers de l'essai restent sur
les chemins hôtes.

## Limites connues

- `container run -i` = une session ACP par exécution (exec -i vise un conteneur
  déjà lancé, pas un one-shot).
- Bufferisation/signaux stdio à travers le runtime Apple : à mesurer (A2/A5).
- Le relais MCP tourne dans le conteneur ; son journal est partagé par le volume
  `/essai-work`, que l'agent peut donc aussi modifier. `experiments/mcp-inverse`
  est monté en lecture seule, son `.venv` macOS y est inutilisé.
- Versions npm épinglées par `package.json` + `package-lock.json` versionnés ici
  (lock généré pour linux/arm64 : `npm install --package-lock-only --ignore-scripts
  --os=linux --cpu=arm64 --libc=glibc`) ; `npm ci` refuse tout écart. Le digest de
  `node:22-slim` reste à épingler par l'opérateur (placeholder commenté du Dockerfile).
- A4/A5 en conteneur : les commandes de l'agent (ex. `sleep 45`) vivent dans le
  conteneur, invisibles depuis `ps` côté hôte. La mesure se base alors sur le
  protocole ACP (`arret_mesure`/`coupure_mesure: acp` dans le rapport) : l'action
  longue est repérée ouverte dans le journal `acp.jsonl`. Cela prouve ce que
  l'agent rapporte, pas l'absence physique du processus dans le conteneur.
  Hors conteneur, la mesure reste `ps`.
- Le coffre copié dans le volume contient aussi les clés des autres providers :
  volume à restreindre (0700) et à supprimer après essai (G2).
