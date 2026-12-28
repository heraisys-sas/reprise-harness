#!/bin/sh
# Entrée dsh-acp conteneurisée (#762) : installe le profil pré-composé dans l'état
# persistant s'il est absent (l'état /root/.dsh est un volume qui survit aux redémarrages
# — condition de session/resume, critère A6), puis exécute le host cordis en stdio.
set -eu
STATE=/root/.dsh
PROF="$STATE/profiles/acp"
# Le profil pré-composé est réinstallé (via dossier temporaire et renommages par fichier)
# à chaque démarrage : une initialisation interrompue ou un patch corrompu dans le volume
# persistant est réparé, et l'image mise à jour gagne au redémarrage suivant.
# Les sessions ACP vivent hors de profiles/acp : le resume (A6) n'est pas touché.
if [ -L "$STATE/profiles" ] || [ -L "$PROF" ]; then
    echo "Refus : $STATE/profiles ou $PROF est un lien symbolique." >&2
    exit 1
fi
mkdir -p "$PROF"
TMP="$(mktemp -d "$PROF/.install.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT
cp /opt/dsh-profile/package.json "$TMP/package.json"
cp /opt/dsh-profile/cordis.patch.yml "$TMP/cordis.patch.yml"
printf '# dsh profile root — composé par patches\n[]\n' > "$TMP/cordis.yml"
printf 'packages:\n  - .\n\nnodeLinker: hoisted\nautoInstallPeers: false\n' > "$TMP/pnpm-workspace.yaml"
mv "$TMP/package.json" "$PROF/package.json"
mv "$TMP/cordis.patch.yml" "$PROF/cordis.patch.yml"
mv "$TMP/cordis.yml" "$PROF/cordis.yml"
mv "$TMP/pnpm-workspace.yaml" "$PROF/pnpm-workspace.yaml"
rmdir "$TMP"
trap - EXIT
exec /opt/dsh/node_modules/.bin/dsh --profile acp "$@"
