# Image dsh-acp pour Apple Containers (#762) — host cordis JS pur, sans Electron.
# La surcouche asi-cloud/asi1 est pré-appliquée : aucun patch au runtime.
# La clé n'est pas dans l'image : elle vit dans le volume d'état (~/.dsh du conteneur),
# même mécanisme que le Mac (DSH lit son propre magasin) — G1/G2.
# Base épinglée par digest vérifié via `container image inspect node:22-slim` (2026-12-28, linux/arm64, Node 22.24.0, user node uid=1000).
FROM docker.io/library/node:22-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e

ARG DSH_VERSION=0.4.0-rc.1
ENV NPM_CONFIG_UPDATE_NOTIFIER=false NPM_CONFIG_FUND=false NPM_CONFIG_AUDIT=false \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/home/node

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
# seule sur /opt/essai-mcp, le serveur git vient de ce venv. Versions et hashes
# sha256 vérifiés dans requirements-mcp.lock (#809).
COPY requirements-mcp.lock /opt/mcp/requirements-mcp.lock
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git python3 python3-venv \
    && python3 -m venv /opt/mcp \
    && /opt/mcp/bin/pip install --no-cache-dir --disable-pip-version-check \
        --require-hashes --only-binary=:all: -r /opt/mcp/requirements-mcp.lock \
    && git config --system --add safe.directory /essai-work \
    && test -x /opt/mcp/bin/mcp-server-git \
    && chmod 0444 /opt/mcp/requirements-mcp.lock \
    && rm -rf /var/lib/apt/lists/*

# État persistant : volume sur /home/node/.dsh (sessions ACP, coffre de clé).
# Exécution non-root via l'utilisateur `node` (uid=1000, gid=1000) fourni par node:22-slim (#809).
# /opt/dsh, /opt/dsh-profile et /opt/mcp restent propriété de root (lecture seule).
RUN mkdir -p /home/node/.dsh && chown -R node:node /home/node/.dsh && chmod 0700 /home/node/.dsh
COPY entrypoint.sh /entrypoint.sh
RUN chmod 0555 /entrypoint.sh
USER node
ENTRYPOINT ["/entrypoint.sh"]
