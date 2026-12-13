#!/bin/zsh -f
# Sondes du lot 1 (#334) : PCC accepté ou refusé selon le contexte. À lancer par l'OPÉRATEUR, dans Terminal.app,
# depuis la racine du dépôt (Xcode requis pour swiftc) :
#   zsh reprise/relay/probe-pcc-contexts.zsh
# Écrit seulement dans un dossier mktemp de /tmp, supprimé à la fin. Démarre « fm serve --socket » dans ce dossier,
# charge deux LaunchAgents TEMPORAIRES (launchctl bootstrap depuis /tmp, puis bootout ; rien dans
# ~/Library/LaunchAgents) et ouvre une app sonde sans fenêtre. Envoie environ 5 vraies requêtes PCC d'un mot
# (décision #324 : PCC autorisé).
emulate -R zsh
setopt pipe_fail extended_glob
HERE=${0:A:h} REPRISE=${0:A:h:h} PY=${PYTHON:-/usr/bin/python3}
[[ $TERM_PROGRAM == Apple_Terminal ]] || print -u2 "attention : lancé hors de Terminal.app ($TERM_PROGRAM) ; les lignes « Terminal.app » ne mesurent pas Terminal."
d=$(mktemp -d /tmp/pccprobe.XXXXXX) || exit 1
label=app.reprise.pcc-probe.$$
trap 'for l in $label.fm $label.serve; do launchctl bootout gui/$UID/$l 2>/dev/null; done; kill $relay $serve 2>/dev/null; rm -rf $d' EXIT
typeset -a rows

verdict() {  # $1 : sortie de « fm models », de la sonde Swift ou d'une complétion fm serve (JSON)
  local text="$(<$1)" line=${(M)${(f)"$(<$1)"}:#*pcc*}
  [[ $text == *'"choices"'* || $line == *✓* ]] && { print accepté; return }
  [[ $line == *✗* || $line == *"not available"* ]] && { print refusé; return }
  print indéterminé
}
row() { local -a l=("${(@f)$(<$4)}"); local x=${l[(r)*pcc*]:-$l[1]}; rows+=("$1|$2|$3|${x//$'\e'\[[0-9;]#m/}") }
agent() {  # $1 suffixe du label, $2 fichier de sortie, puis le programme ; LaunchAgent temporaire chargé puis retiré
  local l=$label.$1 out=$2; shift 2
  print -r -- "<?xml version=\"1.0\" encoding=\"UTF-8\"?>
<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">
<plist version=\"1.0\"><dict><key>Label</key><string>$l</string>
<key>ProgramArguments</key><array>${(j::)${(@)${@/#/<string>}/%/</string>}}</array>
<key>StandardOutPath</key><string>$out</string><key>StandardErrorPath</key><string>$out</string>
<key>RunAtLoad</key><true/></dict></plist>" > $d/$l.plist
  : > $out
  launchctl bootstrap gui/$UID $d/$l.plist 2> $out || return
  for i in {1..180}; do [[ -s $out ]] && break; sleep 0.5; done; sleep 0.5
  launchctl bootout gui/$UID/$l 2>/dev/null
}
curl_pcc() { /usr/bin/curl -s --max-time 90 --unix-socket $d/fm.sock http://localhost/v1/chat/completions \
  -H 'Content-Type: application/json' --data-binary @$d/pcc-body.json }

# 1. Terminal.app : fm direct, pseudo-terminal lancé depuis Terminal.
fm models > $d/term-fm.txt 2>&1;                         row "Terminal.app" "fm models direct" "$(verdict $d/term-fm.txt)" $d/term-fm.txt
script -q /dev/null fm models > $d/term-pty.txt 2>&1;   row "Terminal.app" "pseudo-terminal (script -q)" "$(verdict $d/term-pty.txt)" $d/term-pty.txt

# 2. Porte « fm serve » : serveur Chat Completions officiel tenu par Terminal ; le contrôle d'ascendance
#    (ParentProcessGate) porte-t-il sur le serveur ou sur chaque client ? Témoin : un client lancé de Terminal.
print -r -- '{"model":"pcc","stream":false,"messages":[{"role":"user","content":"Réponds par le seul mot : ok."}]}' > $d/pcc-body.json
fm serve --socket $d/fm.sock > $d/serve.txt 2>&1 &
serve=$!
for i in {1..40}; do [[ -S $d/fm.sock ]] && break; sleep 0.25; done
curl_pcc > $d/term-serve.txt 2>&1;                       row "Terminal.app" "fm serve ← curl (témoin)" "$(verdict $d/term-serve.txt)" $d/term-serve.txt

# 3. Sonde Swift : availability, vraie réponse PCC par l'API, fm enfant, pseudo-terminal de l'app, client fm serve.
app=$d/Probe.app/Contents
mkdir -p $app/MacOS
if swiftc -O -target arm64-apple-macos27.0 -module-cache-path $d/cache -o $app/MacOS/probe $HERE/pcc-probe.swift 2> $d/swiftc.txt; then
  $app/MacOS/probe $d direct
  row "Terminal.app" "API Swift availability" "$(verdict $d/direct-swift.txt)" $d/direct-swift.txt
  print -r -- "<?xml version=\"1.0\" encoding=\"UTF-8\"?>
<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">
<plist version=\"1.0\"><dict><key>CFBundleExecutable</key><string>probe</string>
<key>CFBundleIdentifier</key><string>$label</string><key>CFBundlePackageType</key><string>APPL</string>
<key>LSUIElement</key><true/></dict></plist>" > $app/Info.plist
  open -W -n $d/Probe.app --args $d app $d/fm.sock
  row "app LaunchServices" "API Swift availability" "$(verdict $d/app-swift.txt)" $d/app-swift.txt
  row "app LaunchServices" "API Swift respond (PCC réel)" "$(verdict $d/app-respond.txt)" $d/app-respond.txt
  row "app LaunchServices" "fm models (Process)" "$(verdict $d/app-fm.txt)" $d/app-fm.txt
  row "app LaunchServices" "pseudo-terminal de l'app" "$(verdict $d/app-pty.txt)" $d/app-pty.txt
  row "app LaunchServices" "fm serve (Terminal) ← curl" "$(verdict $d/app-serve.txt)" $d/app-serve.txt
else
  print -r -- "swiftc : $(head -c 300 $d/swiftc.txt)" > $d/swift-ko.txt
  row "Swift" "compilation impossible" "non mesuré" $d/swift-ko.txt
fi

# 4. LaunchAgents temporaires (gui/$UID) : fm direct, puis client du fm serve tenu par Terminal.
agent fm $d/agent-fm.txt /usr/bin/fm models;             row "LaunchAgent" "fm models" "$(verdict $d/agent-fm.txt)" $d/agent-fm.txt
agent serve $d/agent-serve.txt /usr/bin/curl -s --max-time 90 --unix-socket $d/fm.sock http://localhost/v1/chat/completions \
  -H 'Content-Type: application/json' --data-binary @$d/pcc-body.json
row "LaunchAgent" "fm serve (Terminal) ← curl" "$(verdict $d/agent-serve.txt)" $d/agent-serve.txt

# 5. Le vrai relais sur un socket temporaire, fm redirigé vers des fichiers, appel par le client Python.
mkdir -m 700 $d/run
REPRISE_RELAY_RECEIPTS=$d/receipts.jsonl /bin/zsh -f $HERE/terminal-relay.zsh $d/run/r.sock > $d/relay.txt 2>&1 &
relay=$!
for i in {1..20}; do [[ -S $d/run/r.sock ]] && break; sleep 0.2; done
print -r -- 'Réponds par le seul mot : ok.' | $PY -E -s -B $REPRISE/terminal_relay.py --socket $d/run/r.sock call pcc.respond --timeout 120 > $d/relay-call.json 2>&1
if grep -qE '"status": ?"ok"' $d/relay-call.json; then v=accepté
elif grep -q 'not available in this context' $d/relay-call.json; then v=refusé; else v=indéterminé; fi
row "Terminal.app" "relais (fm → fichiers) + client Python" $v $d/relay-call.json

print "\ncontexte responsable | voie | PCC | détail"
print -l -- $rows | awk -F'|' '{ printf "%-20s | %-38s | %-11s | %s\n", $1, $2, $3, substr($4, 1, 110) }'
print "\nLecture : « fm serve ← curl » accepté hors Terminal = la porte fm serve est ouverte (voir docs/runbooks/TERMINAL-RELAY.md)."
