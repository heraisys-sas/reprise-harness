#!/usr/bin/env python3
"""Faux lanceur dsh (#320) : rejoue un scénario NDJSON, journalise argv/stdin/env/cwd."""
import json, os, subprocess, sys, time
from pathlib import Path
here = Path(__file__).resolve().parent
scenario = json.loads((here / 'scenario.json').read_text())
argv = sys.argv[1:]
if '--dump-config' in argv:  # contrôle avant le tour : DSH signale ici les entrées qu'il ignore
    overlay = argv[argv.index('--patch') + 1]
    for source, entry in scenario.get('ignored', []):
        sys.stderr.write('dsh: [%s] patch: entry "%s" not found\n' % (overlay if source == 'overlay' else source, entry))
    sys.exit(scenario.get('dump_code', 0))
stdin = sys.stdin.read()
log = here / 'calls.jsonl'
with log.open('a') as sink:
    sink.write(json.dumps({'argv': argv, 'stdin': stdin, 'env': dict(os.environ), 'cwd': os.getcwd()}) + '\n')
sessions = here / 'sessions.json'
known = json.loads(sessions.read_text()) if sessions.exists() else {}
requested = argv[argv.index('--session-id') + 1] if '--session-id' in argv else None
cwd = os.getcwd()
def emit(event):
    sys.stdout.write(json.dumps(event) + '\n')
    sys.stdout.flush()
if requested is not None:
    if requested not in known:
        emit({'type': 'error', 'message': 'session "%s" does not exist; omit --session-id to start a new Session' % requested})
        sys.exit(1)
    if known[requested] != cwd:
        emit({'type': 'error', 'message': 'session "%s" was recorded in "%s", not "%s"' % (requested, known[requested], cwd)})
        sys.exit(1)
kind = scenario['kind']
time.sleep(scenario.get('delay', 0))  # #646 : tour lent sans blocage définitif
if kind == 'error_no_final':
    emit({'type': 'error', 'message': 'headless --permission-mode requires the permissionPresets service'})
    sys.stderr.write('dsh: boom\n')
    sys.exit(1)
ident = requested or scenario.get('session', 'session-11111111-2222-3333-4444-555555555555')
known[ident] = cwd
sessions.write_text(json.dumps(known))
emit({'type': 'session', 'sessionId': ident, 'cwd': cwd})
emit({'type': 'status', 'phase': 'turn_start', 'turn': 1})
emit({'type': 'status', 'phase': 'step_end', 'turn': 1, 'step': 1, 'usage': {'inputTokens': 10, 'outputTokens': 4}})
emit({'type': 'status', 'phase': 'step_end', 'turn': 1, 'step': 2, 'usage': {'inputTokens': 5, 'outputTokens': 1, 'reasoningTokens': 2}})
if kind == 'hang':
    emit({'type': 'text', 'text': 'CONSTAT PARTIEL'})
    child = subprocess.Popen(['sleep', '60'])
    (here / 'child.pid').write_text(str(child.pid))
    time.sleep(60)
if kind == 'completed':
    emit({'type': 'text', 'text': 'ANSWER'})
    emit({'type': 'final', 'sessionId': scenario.get('final_session', ident), 'reason': {'kind': 'completed'}, 'text': scenario.get('text', 'ANSWER ' + 'x' * 9000)})
    sys.exit(0)
if kind == 'lingering':  # dsh a fini, un descendant garde ses tuyaux ouverts (et peut encore écrire)
    emit({'type': 'final', 'sessionId': ident, 'reason': {'kind': 'completed'}, 'text': scenario['text']})
    child = subprocess.Popen(['/bin/sh', '-c', scenario['child']])
    (here / 'child.pid').write_text(str(child.pid))
    sys.exit(0)
if kind == 'raw':  # comme JSON.stringify : U+2028 et U+0085 non échappés ; octet invalide possible
    final = {'type': 'final', 'sessionId': ident, 'reason': {'kind': 'completed'}, 'text': scenario['text']}
    sys.stdout.buffer.write(bytes.fromhex(scenario.get('noise', '')) + json.dumps(final, ensure_ascii=False).encode() + b'\n')
    sys.stdout.flush()
    sys.exit(0)
if kind == 'aborted':
    emit({'type': 'final', 'sessionId': ident, 'reason': {'kind': 'aborted'}, 'text': ''})
    sys.exit(1)
if kind == 'credit':  # refus d'un fournisseur (#706)
    emit({'type': 'final', 'sessionId': ident, 'reason': {'kind': 'error', 'error': {'code': 'PI_AI_ERROR', 'message':
          '402 {"detail":"This API key\'s account has no API allowance. Add a billing method or buy credits."}'}}, 'text': ''})
    sys.exit(1)
if kind == 'quota':
    emit({'type': 'final', 'sessionId': ident, 'reason': {'kind': 'error', 'error': {'code': 'PROVIDER_HTTP', 'message': '429 rate limit exceeded'}}, 'text': ''})
    sys.exit(1)
sys.exit(2)
