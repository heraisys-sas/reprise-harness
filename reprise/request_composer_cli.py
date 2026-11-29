"""Helper of the "Parler à Reprise" panel (#314 L1): rules, then explicit deposit.

JSON on stdin only (the text may hold a secret: never on argv). No model call,
no service startup, no delegation. A deposit goes through the existing inbox
boundary (siri_inbox_cli.run) in the state directory resolved like the
`reprise` entry point; a text carrying a literal secret is never stored.
"""
import json
from pathlib import Path
import sys

import request_rules
import siri_inbox_cli

MAX_INPUT = siri_inbox_cli.MAX_INPUT
ROOT = Path(__file__).resolve().parent


def _state():
    from app_paths import state_directory
    return str(state_directory(ROOT))


def handle(request, state=_state):
    if not isinstance(request, dict) or not isinstance(request.get('action'), str):
        return 2, {'status': 'invalid_request'}
    action = request['action']
    if action == 'route' and set(request) == {'action', 'text'} and isinstance(request['text'], str):
        return 0, {'status': 'ok', 'result': request_rules.route(request['text'])}
    if action == 'deposit':
        text = request.get('text')
        if isinstance(text, str) and request_rules.contains_secret(text):
            return 1, {'status': 'secret_detected'}
        put = dict(request, action='put')
        try:
            target = state()
        except (RuntimeError, OSError, ValueError):
            return 1, {'status': 'unavailable'}
        return siri_inbox_cli.run(target, json.dumps(put, ensure_ascii=False))
    return 2, {'status': 'invalid_request'}


def main(argv=None, state=_state):
    try:
        raw = sys.stdin.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            raise ValueError('request too large')
        request = json.loads(raw, object_pairs_hook=siri_inbox_cli._object)
    except (ValueError, UnicodeError, RecursionError):
        code, reply = 2, {'status': 'invalid_request'}
    else:
        code, reply = handle(request, state)
    print(json.dumps(reply, ensure_ascii=False))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
