#!/bin/sh
# Entrée dsh-acp conteneurisée (#762) : installe le profil pré-composé dans l'état
# persistant s'il est absent (l'état /root/.dsh est un volume qui survit aux redémarrages
# — condition de session/resume, critère A6), puis exécute le host cordis en stdio.
set -eu
STATE=/root/.dsh
PROF="$STATE/profiles/acp"
if [ ! -f "$PROF/package.json" ]; then
    mkdir -p "$PROF"
    cp /opt/dsh-profile/package.json "$PROF/"
    cp /opt/dsh-profile/cordis.patch.yml "$PROF/"
    printf '# dsh profile root — composé par patches\n[]\n' > "$PROF/cordis.yml"
    printf 'packages:\n  - .\n\nnodeLinker: hoisted\nautoInstallPeers: false\n' > "$PROF/pnpm-workspace.yaml"
fi
exec /opt/dsh/node_modules/.bin/dsh --profile acp "$@"
