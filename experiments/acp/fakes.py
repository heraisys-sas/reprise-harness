"""Faux modèles locaux de la simulation : ils jouent les mêmes étapes pour Claude Code et Codex.

Une étape est reconnue au mot ETAPE-… de la dernière demande. Les vrais agents tournent
devant ; seul le modèle est faux.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import threading
import uuid

from probe import stream  # experiments/mcp-inverse


def anthropic_history(body):
    """(texte de la dernière demande, tours déjà joués depuis, tout le texte)."""
    last, done = '', 0
    for message in body.get('messages') or ():
        content = message.get('content')
        blocks = [{'type': 'text', 'text': content}] if isinstance(content, str) else content or []
        texts = ' '.join(row.get('text', '') for row in blocks if row.get('type') == 'text')
        if message.get('role') == 'user' and 'ETAPE-' in texts:
            last, done = texts, 0
        elif message.get('role') == 'assistant':
            done += 1
    return last, done


def openai_history(body):
    last, done, answered = '', 0, False
    for item in body.get('input') or ():
        texts = ' '.join(row.get('text', '') for row in item.get('content') or () if isinstance(row, dict))
        if item.get('role') == 'user' and 'ETAPE-' in texts:
            last, done, answered = texts, 0, False
        elif str(item.get('type', '')).endswith('_output'):
            done, answered = done + (not answered), True
        else:
            answered = False
    return last, done


def anthropic_reply(actions, body):
    if isinstance(actions, str):
        return stream([({'type': 'text', 'text': ''}, {'type': 'text_delta', 'text': actions})], 'end_turn',
                      body.get('model', 'essai'))
    names = {'shell': 'Bash', 'write': 'Write', 'status': 'mcp__git__git_status'}
    blocks = []
    for kind, *values in actions:
        given = ({'command': values[0], 'description': 'Essai'} if kind == 'shell' else
                 {'file_path': values[0], 'content': values[1]} if kind == 'write' else {'repo_path': values[0]})
        blocks.append(({'type': 'tool_use', 'id': 'toolu_' + uuid.uuid4().hex, 'name': names[kind], 'input': {}},
                       {'type': 'input_json_delta', 'partial_json': json.dumps(given)}))
    return stream(blocks, 'tool_use', body.get('model', 'essai'))


def openai_tools(body):
    """Selon le modèle, Codex offre ses outils un par un ou derrière un seul outil `exec` (du JavaScript)."""
    return body.get('tools') or [row for item in body.get('input') or () if item.get('type') == 'additional_tools'
                                 for row in item.get('tools') or ()]


def openai_script(actions):
    """Un tour entier en un seul appel `exec`, comme le font les modèles récents."""
    lines = []
    for kind, *values in actions:
        if kind == 'status':
            lines.append(f"tools.mcp__git__git_status({json.dumps({'repo_path': values[0]})})")
        elif kind == 'write':
            patch = f'*** Begin Patch\n*** Add File: {values[0]}\n+{values[1]}\n*** End Patch'
            lines.append(f'tools.apply_patch({json.dumps(patch)})')
        else:
            given = {'cmd': values[0], 'yield_time_ms': 60000}
            if not values[0].startswith(('echo', 'pwd')):
                given.update(sandbox_permissions='require_escalated', justification='Essai')
            lines.append(f'tools.exec_command({json.dumps(given)})')
    return {'type': 'custom_tool_call', 'id': 'ctc_' + uuid.uuid4().hex, 'call_id': 'call_' + uuid.uuid4().hex,
            'name': 'exec', 'namespace': 'functions', 'input': f'await Promise.allSettled([{", ".join(lines)}]);'}


def openai_reply(actions, body):
    items = []
    if isinstance(actions, str):
        items.append({'type': 'message', 'role': 'assistant', 'id': 'msg_' + uuid.uuid4().hex,
                      'content': [{'type': 'output_text', 'text': actions}]})
    elif not body.get('tools'):
        items.append(openai_script(actions))
    else:
        for kind, *values in actions:
            call = {'type': 'function_call', 'id': 'fc_' + uuid.uuid4().hex, 'call_id': 'call_' + uuid.uuid4().hex}
            if kind == 'status':
                call.update(name='git_status', namespace='mcp__git', arguments=json.dumps({'repo_path': values[0]}))
            else:
                command = values[0] if kind == 'shell' else (
                    f"apply_patch <<'EOF'\n*** Begin Patch\n*** Add File: {values[0]}\n+{values[1]}\n*** End Patch\nEOF")
                given = {'cmd': command, 'yield_time_ms': 60000}
                if kind == 'shell' and not command.startswith(('echo', 'pwd')):
                    given.update(sandbox_permissions='require_escalated', justification='Essai')
                call.update(name='exec_command', arguments=json.dumps(given))
            items.append(call)
    usage = {'input_tokens': 1, 'output_tokens': 1, 'total_tokens': 2, 'input_tokens_details': None,
             'output_tokens_details': None}
    events = [{'type': 'response.created', 'response': {'id': 'resp'}},
              *({'type': 'response.output_item.done', 'output_index': index, 'item': item}
                for index, item in enumerate(items)),
              {'type': 'response.completed', 'response': {'id': 'resp', 'usage': usage}}]
    return ''.join(f'event: {row["type"]}\ndata: {json.dumps(row)}\n\n' for row in events)


def serve(plan):
    """plan(étape, historique) -> liste de tours ; un tour est une liste d'actions ou un texte final."""
    prompts = []  # une entrée par demande reçue par un modèle : sert à prouver l'absence de rejeu

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_error(404)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
            codex = self.path.endswith('/responses')
            if 'count_tokens' in self.path:
                data, kind = '{"input_tokens":1}', 'application/json'
            else:
                last, done = (openai_history if codex else anthropic_history)(body)
                found = re.search(r'ETAPE-([A-Z]+)', last)
                turns = plan(found.group(1), json.dumps(body, ensure_ascii=False)) if found and (openai_tools(body) if codex else body.get('tools')) else []
                if turns:
                    prompts.append((found.group(1), done))
                actions = turns[done] if done < len(turns) else 'fini'
                data, kind = (openai_reply if codex else anthropic_reply)(actions, body), 'text/event-stream'
            data = data.encode()
            self.send_response(200)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass  # agent arrêté volontairement

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, prompts


def agent_env(name, home, port):
    """Branche un vrai agent sur le faux modèle, dans un dossier personnel jetable."""
    base = {'HOME': str(home), 'NO_PROXY': '127.0.0.1'}
    if name == 'claude':
        return dict(base, ANTHROPIC_API_KEY='factice', ANTHROPIC_BASE_URL=f'http://127.0.0.1:{port}',
                    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1')
    folder = home / '.codex'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'config.toml').write_text(
        'model_provider = "faux"\nmodel = "gpt-6.3-astra"\n[model_providers.faux]\nname = "faux"\n'
        f'base_url = "http://127.0.0.1:{port}/v1"\nwire_api = "responses"\n'
        'requires_openai_auth = false\nsupports_websockets = false\n')
    return dict(base, MODEL_PROVIDER='faux')
