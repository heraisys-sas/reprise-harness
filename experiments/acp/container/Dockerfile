# Image dsh-acp pour Apple Containers (#762) — host cordis JS pur, sans Electron.
# La surcouche asi-cloud/asi1 est pré-appliquée : aucun patch au runtime.
# La clé n'est pas dans l'image : elle vit dans le volume d'état (~/.dsh du conteneur),
# même mécanisme que le Mac (DSH lit son propre magasin) — G1/G2.
# Digest à récupérer par l'opérateur puis à décommenter (épinglage de la base) :
#   container image pull node:22-slim && container image inspect node:22-slim
# ARG NODE_IMAGE=node:22-slim@sha256:<digest>
# FROM ${NODE_IMAGE}
FROM node:22-slim

ARG DSH_VERSION=0.4.0-rc.1
ENV NPM_CONFIG_UPDATE_NOTIFIER=false NPM_CONFIG_FUND=false NPM_CONFIG_AUDIT=false \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

# Host + bundles dans /opt/dsh (résolution hoisted : le host trouve ses plugins).
# Versions épinglées par package.json + package-lock.json versionnés ici même,
# lock généré pour la plateforme cible linux/arm64 : npm ci refuse tout écart.
COPY package.json package-lock.json /opt/dsh/
RUN mkdir -p /opt/dsh && cd /opt/dsh && npm ci --ignore-scripts --no-audit --no-fund
# Le host charge un addon natif optionnel par plateforme ; sans les optionnels
# (build croisé depuis macOS), dsh refusait de démarrer (node-addon-require-builtin-linux-arm64-gnu).
RUN test -f /opt/dsh/node_modules/@deepseek-ai/dsh-base/package.json \
    && test -f /opt/dsh/node_modules/@deepseek-ai/dsh-acp-app/package.json \
    && test -f /opt/dsh/node_modules/node-addon-require-builtin-linux-arm64-gnu/package.json \
    && test -x /opt/dsh/node_modules/.bin/dsh

# Profil acp pré-composé (bundles + surcouche ASI:Cloud).
COPY profile/ /opt/dsh-profile/

# Relais MCP de l'essai dans le conteneur (#762) : relay.py est monté en lecture
# seule sur /opt/essai-mcp, le serveur git vient de ce venv. safe.directory : le
# dépôt de l'essai appartient à l'utilisateur hôte, git tourne en root ici.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git python3 python3-venv \
    && python3 -m venv /opt/mcp \
    && /opt/mcp/bin/pip install --no-cache-dir --disable-pip-version-check mcp-server-git==2026.12.18 \
    && git config --system --add safe.directory '*' \
    && test -x /opt/mcp/bin/mcp-server-git \
    && rm -rf /var/lib/apt/lists/*

# État persistant : volume sur le HOME du conteneur (sessions ACP, coffre de clé).
# À l'exécution : -v <état>:/root/.dsh — le coffre .credentials.yaml doit y être
# déposé une fois (voir README) ; ASI_API_KEY en env est le seul autre canal admis.
COPY entrypoint.sh /entrypoint.sh
RUN chmod 0555 /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
