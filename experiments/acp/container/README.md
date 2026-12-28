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

La clé n'est ni dans l'image ni en env : le volume d'état dédié du conteneur porte
`/home/node/.dsh` (utilisateur non-root `node`, uid=1000, #809), avec un coffre
`.credentials.yaml` **dédié contenant uniquement la clé ASI:Cloud** (ne jamais
copier tout `~/.dsh/.credentials.yaml`, qui exposerait les clés des autres
fournisseurs). Préparer l'état une fois :

    mkdir -p ~/dsh-acp-state/profiles
    # Créer ~/dsh-acp-state/.credentials.yaml avec la seule clé asi-cloud
    chmod 700 ~/dsh-acp-state
    chmod 600 ~/dsh-acp-state/.credentials.yaml

`agents.py::_launch_dsh` refuse `$HOME`, `~/.dsh`, leurs ancêtres et tout descendant de
`~/.dsh` (G3). À la première exécution, l'entrée réinstalle le profil pré-composé dans
ce volume (sous verrou exclusif `flock`, libéré avant `exec dsh`) puis exécute
`dsh --profile acp`. Le volume doit persister pour que `session/resume` (critère A6)
survive au redémarrage du conteneur.

## Lancer l'essai

    REPRISE_ACP_DSH_CONTAINER=dsh-acp-asi1 \
    REPRISE_ACP_DSH_STATE=$HOME/dsh-acp-state \
    python3 experiments/acp/essai_acp.py --agent dsh

`agents.py::_launch_dsh` détecte l'environnement et lance
le conteneur en stdio avec trois montages : l'état sur `/home/node/.dsh`, le dossier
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
  --os=linux --cpu=arm64 --libc=glibc`) ; `npm ci` refuse tout écart.
- Image de base `node:22-slim` épinglée par digest (`sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e`,
  relevé via `container image inspect node:22-slim` le 28/12/2026), exécution sous
  `USER node`, `git config safe.directory /essai-work`, dépendances Python épinglées
  avec `--require-hashes --only-binary=:all:` (`requirements-mcp.lock`), verrou `flock`
  sur `profiles/acp` (#809).
- A4/A5 en conteneur : les commandes de l'agent (ex. `sleep 45`) vivent dans le
  conteneur, invisibles depuis `ps` côté hôte. Tant qu'une observation `ps` côté
  conteneur n'est pas branchée, le rapport affiche explicitement `non mesuré`
  pour A4 et A5 (au lieu de croire le seul protocole ACP).
- Le volume d'état doit contenir un coffre dédié à la seule clé ASI:Cloud (0700 /
  0600) et être supprimé après essai (G2).
- CVEs npm amont (#809) : `npm audit` relève 0 critique, 6 `high` et 15 `moderate`
  (28/12/2026) via `tar@7.5.24` (correctif `>=8.0.2`, rupture majeure) et
  `@modelcontextprotocol/server@2.2.0` (épinglé en dur par `@deepseek-ai/dsh-cua-mcp`).
  Aucune version plus récente que `@deepseek-ai/dsh@0.4.0-rc.1` n'est publiée ;
  aucun `overrides` majeur non vérifié n'est forcé. Le risque est réduit par `USER node`
  et `/opt/dsh` en lecture seule ; à mettre à jour dès qu'une release amont est publiée.
