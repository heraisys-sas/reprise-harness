#!/bin/zsh -f
# Sondes du lot 1 (#334) : PCC accepté ou refusé selon le contexte. À lancer par l'OPÉRATEUR, dans Terminal.app :
#   zsh reprise/relay/probe-pcc-contexts.zsh
# Écrit seulement dans un dossier mktemp de /tmp (supprimé à la fin). Charge un LaunchAgent TEMPORAIRE
# (launchctl bootstrap depuis /tmp, puis bootout ; rien dans ~/Library/LaunchAgents) et ouvre une app sonde
# sans fenêtre. La ligne « relais » envoie une vraie requête PCC d'un mot (décision #324 : PCC autorisé).
emulate -R zsh
setopt pipe_fail extended_glob
HERE=${0:A:h} REPRISE=${0:A:h:h} PY=${PYTHON:-/usr/bin/python3}
[[ $TERM_PROGRAM == Apple_Terminal ]] || print -u2 "attention : lancé hors de Terminal.app ($TERM_PROGRAM) ; les lignes « Terminal.app » ne mesurent pas Terminal."
d=$(mktemp -d /tmp/pccprobe.XXXXXX) || exit 1
label=app.reprise.pcc-probe.$$
trap 'launchctl bootout gui/$UID/$label 2>/dev/null; [[ -n $relay ]] && kill $relay 2>/dev/null; rm -rf $d' EXIT
typeset -a rows

verdict() {  # $1 fichier de sortie de « fm models » ou de la sonde Swift
  local line=${(M)${(f)"$(<$1)"}:#*pcc*}
  [[ $line == *✓* ]] && { print accepté; return }
  [[ $line == *✗* || $line == *"not available"* ]] && { print refusé; return }
  print indéterminé
}
row() { local -a l=("${(@f)$(<$4)}"); local x=${l[(r)*pcc*]:-$l[1]}; rows+=("$1|$2|$3|${x//$'\e'\[[0-9;]#m/}") }

# 1. Terminal.app : fm direct, pseudo-terminal lancé depuis Terminal.
fm models > $d/term-fm.txt 2>&1;                         row "Terminal.app" "fm models direct" "$(verdict $d/term-fm.txt)" $d/term-fm.txt
script -q /dev/null fm models > $d/term-pty.txt 2>&1;   row "Terminal.app" "pseudo-terminal (script -q)" "$(verdict $d/term-pty.txt)" $d/term-pty.txt

# 2. Sonde Swift : API PrivateCloudComputeLanguageModel().availability (SDK macOS 27), binaire direct puis app.
app=$d/Probe.app/Contents
mkdir -p $app/MacOS
if swiftc -O -target arm64-apple-macos27.0 -module-cache-path $d/cache -o $app/MacOS/probe $HERE/pcc-probe.swift 2> $d/swiftc.txt; then
  $app/MacOS/probe $d direct
  row "Terminal.app" "API Swift availability" "$(verdict $d/direct-swift.txt)" $d/direct-swift.txt
  cat > $app/Info.plist <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>probe</string><key>CFBundleIdentifier</key><string>$label</string>
<key>CFBundlePackageType</key><string>APPL</string><key>LSUIElement</key><true/>
</dict></plist>
EOF
  open -W -n $d/Probe.app --args $d app
  row "app LaunchServices" "API Swift availability" "$(verdict $d/app-swift.txt)" $d/app-swift.txt
  row "app LaunchServices" "fm models (Process)" "$(verdict $d/app-fm.txt)" $d/app-fm.txt
  row "app LaunchServices" "pseudo-terminal de l'app" "$(verdict $d/app-pty.txt)" $d/app-pty.txt
else
  print -r -- "swiftc : $(head -c 300 $d/swiftc.txt)" > $d/swift-ko.txt
  row "Swift" "compilation impossible" "non mesuré" $d/swift-ko.txt
fi

# 3. LaunchAgent temporaire (gui/$UID), plist dans /tmp.
cat > $d/agent.plist <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>$label</string>
<key>ProgramArguments</key><array><string>/usr/bin/fm</string><string>models</string></array>
<key>StandardOutPath</key><string>$d/agent.txt</string><key>StandardErrorPath</key><string>$d/agent.txt</string>
<key>RunAtLoad</key><true/>
</dict></plist>
EOF
: > $d/agent.txt
if launchctl bootstrap gui/$UID $d/agent.plist 2> $d/agent-err.txt; then
  for i in {1..40}; do [[ -s $d/agent.txt ]] && break; sleep 0.5; done; sleep 0.5
  launchctl bootout gui/$UID/$label 2>/dev/null
  row "LaunchAgent" "fm models" "$(verdict $d/agent.txt)" $d/agent.txt
else
  row "LaunchAgent" "bootstrap refusé" "non mesuré" $d/agent-err.txt
fi

# 4. Le vrai relais sur un socket temporaire, fm redirigé vers des fichiers, appel par le client Python.
mkdir -m 700 $d/run
REPRISE_RELAY_RECEIPTS=$d/receipts.jsonl /bin/zsh -f $HERE/terminal-relay.zsh $d/run/r.sock > $d/relay.txt 2>&1 &
relay=$!
for i in {1..20}; do [[ -S $d/run/r.sock ]] && break; sleep 0.2; done
print -r -- 'Réponds par le seul mot : ok.' | $PY -E -s -B $REPRISE/terminal_relay.py --socket $d/run/r.sock call pcc.respond --timeout 120 > $d/relay-call.json 2>&1
if grep -q '"status":"ok"' $d/relay-call.json 2>/dev/null || grep -q '"status": "ok"' $d/relay-call.json; then v=accepté
elif grep -q 'not available in this context' $d/relay-call.json; then v=refusé; else v=indéterminé; fi
row "Terminal.app" "relais (fm → fichiers) + client Python" $v $d/relay-call.json

print "\ncontexte responsable | voie | PCC | détail"
print -l -- $rows | awk -F'|' '{ printf "%-20s | %-38s | %-11s | %s\n", $1, $2, $3, substr($4, 1, 110) }'
