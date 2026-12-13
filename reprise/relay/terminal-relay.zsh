#!/bin/zsh -f
# Relais Terminal Reprise (#334) : Private Cloud Compute et actions shell déclarées, sur socket Unix.
# zsh tient le socket et exécute l'action déclarée ; l'awk du système analyse la requête et met en forme la réponse.
# Lancement (Terminal.app) : /bin/zsh -f terminal-relay.zsh [SOCKET]   défaut ~/.reprise/run/terminal-relay.sock
# (même valeur que runtime_paths.TERMINAL_RELAY_SOCKET, source unique côté Python, #323).
# Protocole, garde-fous et démarrage : docs/runbooks/TERMINAL-RELAY.md.
emulate -R zsh
setopt extended_glob no_multibyte
zmodload zsh/net/socket zsh/system zsh/zselect zsh/datetime zsh/stat || exit 70
zmodload -F zsh/files b:zf_chmod b:zf_mkdir b:zf_rm || exit 70
trap '' PIPE                                   # un client parti ne tue pas le relais
umask 077

HERE=${0:A:h} AWK=/usr/bin/awk
SOCK=${${1:-$HOME/.reprise/run/terminal-relay.sock}:a}; RUN=${SOCK:h}
RECEIPTS=${REPRISE_RELAY_RECEIPTS:-$HOME/Library/Logs/reprise/terminal-relay.jsonl}
integer MAX_BYTES=1048576 GRACE=2 READ_S=${REPRISE_RELAY_READ_S:-10} RC=0 TIMED=0
typeset -A CAP=(pcc.respond 300 fm.quota 30 script.run 120)   # délai maximal par action, en secondes
typeset L= A= LOCK= W=

die() { print -ru2 -- "terminal-relay : $*"; exit 1 }

# Dossier 0700 (#323) : créé s'il manque, contrôlé par lstat, jamais corrigé en silence.
[[ -e $RUN || -L $RUN ]] || zf_mkdir -p -m 700 $RUN || die "création de $RUN impossible."
[[ -L $RUN ]] && die "$RUN est un lien symbolique ; refusé."
[[ -d $RUN ]] || die "$RUN existe sans être un dossier ; refusé."
[[ -O $RUN ]] || die "$RUN n'appartient pas à l'utilisateur courant ; refusé."
zstat -L -A mode +mode $RUN
(( mode & 8#077 )) && die "$RUN a les permissions $(( [#8] mode & 8#777 )) ; 0700 requis (chmod 700 $RUN)."
(( ${#SOCK} < 104 )) || die "chemin de socket trop long (${#SOCK} octets, maximum 103) : $SOCK"

# Preuve d'orphelinat = verrou libre (le noyau le relâche à la mort du détenteur) ET connect() refusé.
{ : >> $SOCK.lock && zsystem flock -t 0 -f LOCK $SOCK.lock } 2>/dev/null || die "un autre relais tient $SOCK.lock ; refusé."
if [[ -e $SOCK || -L $SOCK ]]; then
  [[ -S $SOCK && ! -L $SOCK ]] || die "$SOCK existe sans être un socket ; laissé intact, refusé."
  if zsocket $SOCK 2>/dev/null; then exec {REPLY}>&-; die "un processus répond déjà sur $SOCK ; laissé intact, refusé."; fi
  zf_rm -f $SOCK && print -r -- "socket orphelin remplacé (verrou libre, connect() refusé)"
fi
zsocket -l $SOCK || die "bind() impossible sur $SOCK."
L=$REPLY; zf_chmod 600 $SOCK
trap 'zf_rm -f $SOCK' EXIT; trap 'exit 0' INT TERM HUP
[[ -d ${RECEIPTS:h} ]] || zf_mkdir -p -m 700 ${RECEIPTS:h}

# Format : sous-ensemble strict de JSON sur une ligne — objet plat, clés d'une liste fermée par action,
# valeurs chaînes, échappements \" \\ \/ \n \t \r \b \f et \u0001-\u001f seulement (UTF-8 brut ailleurs).
# Les valeurs libres partent directement dans des fichiers 0600 ; seuls des jetons validés sortent sur stdout.
PARSE='
function fail(r) { print "!" r " " act; failed = 1; exit }
function hex(h) { return (index(HX, tolower(substr(h, 1, 1))) - 1) * 16 + index(HX, tolower(substr(h, 2, 1))) - 1 }
function emit(v, f,   n, p, k, c, x) {
  printf "" > f; n = split(v, p, "\\"); printf "%s", p[1] > f
  for (k = 2; k <= n; k++) {
    if (p[k] == "") { printf "\\%s", p[++k] > f; continue }
    c = substr(p[k], 1, 1); x = substr(p[k], 2)
    if (c == "u") { if (x !~ /^00[01][0-9a-fA-F]/ || hex(substr(x, 3, 2)) == 0) fail("bad_request"); c = sprintf("%c", hex(substr(x, 3, 2))); x = substr(x, 5) }
    else if (c == "n") c = "\n"; else if (c == "t") c = "\t"; else if (c == "r") c = "\r"
    else if (c == "b") c = sprintf("%c", 8); else if (c == "f") c = sprintf("%c", 12)
    else if (c != "\"" && c != "/") fail("bad_request")
    printf "%s%s", c, x > f
  }
  close(f)
}
BEGIN { HX = "0123456789abcdef"; act = "-"; W = ENVIRON["RELAY_WORK"]
  KEYS["pcc.respond"] = " model instructions text schema timeout "; KEYS["fm.quota"] = " timeout "; KEYS["script.run"] = " name text timeout " }
NR == 1 {
  s = $0; if (substr(s, 1, 1) != "{") fail("bad_request"); s = substr(s, 2)
  for (;;) {
    if (!match(s, /^"[a-z]+":"([^"\\]|\\.)*"/)) fail("bad_request")
    k = substr(s, 2, index(s, "\":") - 2); v = substr(s, length(k) + 5, RLENGTH - length(k) - 5); s = substr(s, RLENGTH + 1)
    if (k in raw) fail("bad_request"); raw[k] = v
    c = substr(s, 1, 1); s = substr(s, 2); if (c == "}") break; if (c != ",") fail("bad_request")
  }
  if (s != "") fail("bad_request")
}
END {
  if (failed) exit; if (NR != 1) fail("bad_request")
  if (!(raw["action"] in KEYS)) fail("unknown_action"); act = raw["action"]
  for (k in raw) if (k != "action" && !index(KEYS[act], " " k " ")) fail("bad_request")
  m = ("model" in raw) ? raw["model"] : (act == "pcc.respond" ? "pcc" : "-")
  if (act == "pcc.respond" && m != "pcc" && m != "system") fail("bad_model")
  t = ("timeout" in raw) ? raw["timeout"] : "-"; if (t != "-" && t !~ /^[1-9][0-9]?[0-9]?$/) fail("bad_request")
  nm = ("name" in raw) ? raw["name"] : "-"
  if (act == "script.run" && (nm !~ /^[a-z0-9][a-z0-9._-]*$/ || length(nm) > 64)) fail("undeclared_script")
  emit(raw["text"], W "/text")
  if ("instructions" in raw) emit(raw["instructions"], W "/instructions")
  if ("schema" in raw) emit(raw["schema"], W "/schema")
  print act; print m; print nm; print t; print (("instructions" in raw) ? 1 : 0) (("schema" in raw) ? 1 : 0)
}'

# Réponse : une ligne JSON ; sortie et stderr de l'action recopiées telles quelles (refus PCC compris).
RESPOND='
function esc(s,   i) { gsub(/\\/, "\\\\", s); gsub(/"/, "\\\"", s); gsub(/\t/, "\\t", s); gsub(/\r/, "\\r", s)
  for (i = 1; i < 32; i++) if (i != 9 && i != 13) gsub(sprintf("%c", i), sprintf("\\u%04x", i), s); return s }
function slurp(f,   l, s, n) { while ((getline l < f) > 0) s = s (n++ ? "\\n" : "") esc(l); close(f); return s }
BEGIN { st = ENVIRON["STATUS"]
  printf "{\"status\":\"%s\",\"action\":\"%s\",\"model\":%s,\"ms\":%d", st, ENVIRON["ACTION"], (ENVIRON["MODEL"] == "-" ? "null" : "\"" ENVIRON["MODEL"] "\""), ENVIRON["MS"]
  if (ENVIRON["REASON"] != "") printf ",\"reason\":\"%s\"", ENVIRON["REASON"]
  if (st == "ok" || st == "failed") printf ",\"exit\":%d,\"output\":\"%s\",\"stderr\":\"%s\"", ENVIRON["EXIT"], slurp(ENVIRON["RELAY_WORK"] "/out"), slurp(ENVIRON["RELAY_WORK"] "/err")
  print "}" }'

# Enfant propre : aucun descripteur du relais (écoute, connexion, verrou) n'est hérité.
child() { exec {L}>&- {LOCK}>&-; [[ -n $A ]] && exec {A}>&-; exec "$@" }

finish() {  # $1 statut, $2 raison facultative ; réponse au client puis reçu sans contenu
  integer ms=$(( (EPOCHREALTIME - t0) * 1000 ))
  local mj=null r; [[ $model != - ]] && mj="\"$model\""
  r="{\"ts\":\"$(strftime %Y-%m-%dT%H:%M:%S%z $EPOCHSECONDS)\",\"action\":\"$action\",\"model\":$mj,\"status\":\"$1\"${2:+,\"reason\":\"$2\"},\"ms\":$ms}"
  print -r -- $r; print -r -- $r >> $RECEIPTS
  ( export STATUS=$1 REASON=${2:-} ACTION=$action MODEL=$model MS=$ms EXIT=$RC RELAY_WORK=$W; child $AWK -- $RESPOND ) >&$A
}

bounded() {  # $1 délai ; stdin = texte, stdout et stderr dans des fichiers ; TERM puis KILL après GRACE
  local pid; float t1=$EPOCHREALTIME; TIMED=0
  # fm refuse PCC si stderr n'est pas le terminal de Terminal.app (constat opérateur 02/12 : 2> fichier refusé, > fichier accepté).
  if [[ -n $TTYFD && $cmd[1] == fm ]]; then
    print -r -- "(stderr de fm affiché dans la fenêtre du relais)" > $W/err
    ( child "${cmd[@]}" ) < $W/text > $W/out 2>&$TTYFD &
  else
    ( child "${cmd[@]}" ) < $W/text > $W/out 2> $W/err &
  fi
  pid=$!
  while kill -0 $pid 2>/dev/null; do
    (( EPOCHREALTIME - t1 > $1 )) && { TIMED=1; kill -TERM $pid 2>/dev/null; break }
    zselect -t 5
  done
  if (( TIMED )); then
    t1=$EPOCHREALTIME
    while kill -0 $pid 2>/dev/null && (( EPOCHREALTIME - t1 < GRACE )); do zselect -t 5; done
    kill -KILL $pid 2>/dev/null
  fi
  wait $pid 2>/dev/null; RC=$?
}

serve() {
  local buf= chunk action=- model=- name=- tmo=- flags file n p; local -a f cmd; integer lim
  float t0=$EPOCHREALTIME; RC=0
  while [[ $buf != *$'\n'* ]]; do
    (( EPOCHREALTIME - t0 < READ_S )) || { [[ -n $buf ]] && finish refused read_timeout; return }
    sysread -t $(( READ_S - (EPOCHREALTIME - t0) )) -i $A chunk || { [[ -n $buf && $? == 4 ]] && finish refused read_timeout; return }
    buf+=$chunk
    (( ${#buf} <= MAX_BYTES + 1 )) || { finish refused too_large; return }
  done
  W=${TMPDIR:-/tmp}; W=${W%/}/terminal-relay.$$.${EPOCHREALTIME/./}
  zf_mkdir -m 700 $W 2>/dev/null || { W=; finish error workdir; return }
  print -rn -- ${buf%%$'\n'*} > $W/req
  f=( ${(f)"$( ( export RELAY_WORK=$W; child $AWK -- $PARSE ) < $W/req )"} )
  [[ $f[1] == '!'* ]] && { action=${f[1]#* }; finish refused ${${f[1]#!}%% *}; return }
  action=$f[1] model=$f[2] name=$f[3] tmo=$f[4] flags=$f[5]
  lim=$CAP[$action]; [[ $tmo != - ]] && (( tmo < lim )) && lim=$tmo
  case $action in
    pcc.respond)
      cmd=(fm respond --model=$model --greedy --no-stream)
      [[ $flags[2] == 1 ]] && cmd+=(--schema=$W/schema)
      [[ $flags[1] == 1 ]] && cmd+=("--instructions=$(<$W/instructions)") ;;   # fm n'a pas d'autre voie : argv, un seul mot
    fm.quota) cmd=(fm quota-usage) ;;
    script.run)
      while read -r n p; do [[ $n == $name ]] && { file=$p; break }; done < $HERE/terminal-relay.manifest
      [[ $file == [A-Za-z0-9._-]##.(zsh|awk) && -f $HERE/$file ]] || { finish refused undeclared_script; return }
      [[ $file == *.zsh ]] && cmd=(/bin/zsh -f $HERE/$file) || cmd=($AWK -f $HERE/$file) ;;
  esac
  bounded $lim
  if (( TIMED )); then finish timeout; elif (( RC )); then finish failed; else finish ok; fi
}

# stderr d'origine conservé s'il s'agit d'un terminal : seule voie acceptée par fm pour PCC.
TTYFD=; [[ -t 2 ]] && exec {TTYFD}>&2
print -r -- "relais Terminal prêt : $SOCK (pid $$) — une requête à la fois ; reçus : $RECEIPTS"
while :; do
  zsocket -a $L || { zselect -t 10; continue }
  A=$REPLY; serve; exec {A}>&-; A=
  [[ -n $W ]] && zf_rm -rf -- $W; W=
done
