#!/bin/sh
# Extraction (b) AFM PCC et (c) Morph Flash : à lancer par l'OPÉRATEUR depuis Terminal.app.
# Rien n'est envoyé sans drapeau explicite. Reprenable : le cache est indexé par morceau.
#
#   sh run_extract_pcc.sh pcc   CORPUS_DIR --i-approve-pcc
#   MORPH_AUTH_HEADER='Authorization: Bearer ...' sh run_extract_pcc.sh morph CORPUS_DIR https://api.morphllm.com/v1 --i-approve-remote
#
# CORPUS_DIR contient units_S*.json (hors dépôt) ; résultats dans CORPUS_DIR/cache/<backend>/S*.
# PCC : arrêt automatique si `fm quota-usage` indique un quota épuisé ; relancer reprend au même point.
# Règle #324 : aucune donnée privée vers le cloud Apple sans accord explicite (drapeau --i-approve-pcc).
# Morph : les transcriptions DSH sont déjà passées par ce fournisseur (pas d'exposition nouvelle),
# mais l'envoi reste soumis à --i-approve-remote ; le jeton est lu dans MORPH_AUTH_HEADER, jamais en argument.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
PY=${PYTHON:-/usr/bin/python3}
mode=${1:?pcc|morph}; corpus=${2:?CORPUS_DIR}
case "$mode" in
  pcc)
    [ "${3:-}" = "--i-approve-pcc" ] || { echo "refus : ajouter --i-approve-pcc après accord (#324)"; exit 2; }
    for u in "$corpus"/units_S*.json; do
      s=$(basename "$u" .json | sed 's/units_//')
      "$PY" -I -B "$HERE/extract.py" --units "$u" --cache "$corpus/cache/pcc/$s" --backend pcc --i-approve-pcc --chunk-tokens 2200
    done ;;
  morph)
    url=${3:?URL Chat Completions}
    [ "${4:-}" = "--i-approve-remote" ] || { echo "refus : ajouter --i-approve-remote"; exit 2; }
    [ -n "${MORPH_AUTH_HEADER:-}" ] || { echo "MORPH_AUTH_HEADER absent"; exit 2; }
    for u in "$corpus"/units_S*.json; do
      s=$(basename "$u" .json | sed 's/units_//')
      # fenêtre large : morceaux plus grands possibles, mais même découpage que (a) pour comparer le rappel
      "$PY" -I -B "$HERE/extract.py" --units "$u" --cache "$corpus/cache/morph/$s" --backend provider \
        --provider-url "$url" --provider-model morph-dsv41flash-1017 --provider-header-env MORPH_AUTH_HEADER --chunk-tokens 2200
    done ;;
  *) echo "mode inconnu"; exit 2 ;;
esac
