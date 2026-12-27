# Image dsh-acp pour Apple Containers (#762) — host cordis JS pur, sans Electron.
# La surcouche asi-cloud/asi1 est pré-appliquée : aucun patch au runtime.
# La clé n'est pas dans l'image : elle vit dans le volume d'état (~/.dsh du conteneur),
# même mécanisme que le Mac (DSH lit son propre magasin) — G1/G2.
FROM node:22-slim

ARG DSH_VERSION=0.4.0-rc.1
ENV NPM_CONFIG_UPDATE_NOTIFIER=false NPM_CONFIG_FUND=false NPM_CONFIG_AUDIT=false

# Host + bundles dans /opt/dsh (résolution hoisted : le host trouve ses plugins).
RUN mkdir -p /opt/dsh && cd /opt/dsh \
    && echo '{"name":"dsh-host","private":true}' > package.json \
    && npm install --omit=optional --ignore-scripts --no-audit --no-fund \
       @deepseek-ai/dsh@${DSH_VERSION} \
       @deepseek-ai/dsh-base@${DSH_VERSION} \
       @deepseek-ai/dsh-acp-app@${DSH_VERSION} \
       @deepseek-ai/cordis@4.3.0

# Profil acp pré-composé (bundles + surcouche ASI:Cloud).
COPY profile/ /opt/dsh-profile/

# État persistant : volume sur le HOME du conteneur (sessions ACP, coffre de clé).
# À l'exécution : -v <état>:/root/.dsh — le coffre .credentials.yaml doit y être
# déposé une fois (voir README) ; ASI_API_KEY en env est le seul autre canal admis.
COPY entrypoint.sh /entrypoint.sh
RUN chmod 0555 /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
