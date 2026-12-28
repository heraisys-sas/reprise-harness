"""Serveur MCP factice : note chaque appel reçu, puis ne répond jamais (critère C6)."""
import json
import sys

for line in sys.stdin:
    message = json.loads(line)
    if message.get('method') == 'tools/call':
        with open(sys.argv[1], 'a', encoding='utf-8') as out:
            out.write('appel\n')
    elif 'id' in message:
        print(json.dumps({'jsonrpc': '2.0', 'id': message['id'], 'result': {}}), flush=True)
