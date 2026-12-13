#!/bin/zsh
# Extraction AFM PCC sans Python entre le shell et fm (fm refuse PCC lancé depuis Python).
# À lancer par l'OPÉRATEUR dans Terminal.app :
#   zsh run_extract_pcc.zsh CORPUS_DIR --i-approve-pcc
# Python découpe (--dump) puis vérifie et range (--ingest) ; zsh appelle fm. Reprenable (cache par morceau).
# Règle #324 : rien n'est envoyé sans --i-approve-pcc.
set -eu
zmodload zsh/datetime
HERE=${0:A:h}
PY=${PYTHON:-/usr/bin/python3}
corpus=${1:?CORPUS_DIR}
[[ "${2:-}" == "--i-approve-pcc" ]] || { print "refus : ajouter --i-approve-pcc après accord (#324)"; exit 2 }
for u in "$corpus"/units_S*.json; do
  s=${${u:t:r}#units_}
  cache="$corpus/cache/pcc/$s"; work="$corpus/pcc-work/$s"
  mkdir -p "$cache"; rm -rf "$work"
  "$PY" -I -B "$HERE/extract.py" --units "$u" --cache "$cache" --backend pcc --i-approve-pcc --chunk-tokens 2200 --dump "$work"
  instr=$(<"$work/instructions.txt")
  errors=0
  for f in "$work"/*.txt(N); do
    [[ ${f:t} == instructions.txt ]] && continue
    key=${f:t:r}
    if fm quota-usage 2>/dev/null | grep -E '^PCC' | grep -qiE 'exhaust|épuis|0 remaining|limit reached'; then
      print "quota PCC épuisé : arrêt (relancer reprend au même point)"; exit 3
    fi
    t0=$EPOCHREALTIME
    if fm respond --model pcc --greedy --no-stream --schema "$HERE/facts.schema.json" --instructions "$instr" "$(<$f)" > "$work/$key.out"; then
      print -r -- $(( EPOCHREALTIME - t0 )) > "$work/$key.dt"; errors=0
    else
      rm -f "$work/$key.out"; errors=$(( errors + 1 )); print "erreur morceau ${key[1,12]}"
      (( errors >= 3 )) && { print "3 erreurs PCC consécutives : arrêt"; "$PY" -I -B "$HERE/extract.py" --units "$u" --cache "$cache" --backend pcc --i-approve-pcc --chunk-tokens 2200 --ingest "$work"; exit 4 }
    fi
  done
  "$PY" -I -B "$HERE/extract.py" --units "$u" --cache "$cache" --backend pcc --i-approve-pcc --chunk-tokens 2200 --ingest "$work"
  rm -rf "$work"
done
