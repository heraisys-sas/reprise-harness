#!/bin/sh
# Entrée dsh-acp conteneurisée (#762/#809) : installe le profil pré-composé dans l'état
# persistant /home/node/.dsh (utilisateur non-root `node`, survit aux redémarrages —
# condition de session/resume, critère A6), sous verrou flock (#10), puis exécute le
# host cordis en stdio.
set -eu
STATE=/home/node/.dsh
PROF="$STATE/profiles/acp"
LOCK="$STATE/.profiles-acp.lock"
if [ -L "$STATE" ] || [ -L "$STATE/profiles" ] || [ -L "$PROF" ] || [ -L "$LOCK" ]; then
    echo "Refus : $STATE, $STATE/profiles, $PROF ou $LOCK est un lien symbolique." >&2
    exit 1
fi
mkdir -p "$STATE"
# Le profil pré-composé est réinstallé (via dossier temporaire et renommages par fichier)
# à chaque démarrage, sous verrou exclusif libéré avant `exec dsh` (#10).
# Les sessions ACP vivent hors de profiles/acp : le resume (A6) n'est pas touché.
(
    flock -x -w 30 9 || {
        echo "Refus : impossible d'acquérir le verrou $LOCK." >&2
        exit 1
    }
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
) 9>"$LOCK"
exec /opt/dsh/node_modules/.bin/dsh --profile acp "$@"
