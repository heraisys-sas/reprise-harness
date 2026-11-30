"""Faux « node » d'AutoClaw2 pour les tests #321 (jamais de réseau, jamais d'inférence).

Invoqué comme <app>/Contents/Resources/app/vendor/node/bin/node zcode.cjs <args>.
Comportement lu dans <app>/behavior.json ; chaque appel est consigné dans
<app>/calls.jsonl (argv, cwd, environnement) pour les assertions.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

APP = Path(__file__).resolve().parents[6]
behavior = json.loads((APP / 'behavior.json').read_text(encoding='utf-8'))
with open(APP / 'calls.jsonl', 'a', encoding='utf-8') as log:
    log.write(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd(), 'env': dict(os.environ)}) + '\n')
mode = behavior.get('mode', 'success')
resume = next((arg.split('=', 1)[1] for arg in sys.argv if arg.startswith('--resume=')), None)
session = behavior.get('force_session') or resume or 'sess_' + str(uuid.uuid4())
result = {'type': 'result', 'sessionId': session, 'traceId': 't', 'turnId': 'turn_1',
          'response': behavior.get('response', 'Réponse AutoClaw.'),
          'usage': {'inputTokens': 10, 'outputTokens': 5}, 'eventCount': 1,
          'projection': {'status': behavior.get('status', 'idle'), 'turnCount': 1, 'totalTokenCount': 15,
                         'contextUsed': None, 'contextWindow': None}}
if mode == 'timeout':
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
    (APP / 'child.pid').write_text(str(child.pid))
    time.sleep(60)
if mode == 'exit1':
    sys.stderr.write('Error: ' + behavior.get('error', 'boom') + '\n')
    sys.exit(1)
if mode == 'signal':
    sys.exit(143)
print(json.dumps({'type': 'session.event', 'sessionId': session}))
if mode == 'two_results':
    print(json.dumps(result))
if mode == 'wrong_type':
    result['type'] = 'summary'
if mode == 'json_summary':
    del result['type']
if mode == 'touch_config':
    personal = Path(os.environ['ZCODE_PERSONAL_PROVIDER_CONFIG_FILE'])
    personal.write_text(personal.read_text() + ' ')
print(json.dumps(result))
sys.exit(0)
