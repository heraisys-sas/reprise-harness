"""Local explicit inbox boundary; no service startup, model call, or implicit import."""
import json
import os
import sys
import time

from siri_inbox_acl import ACLPresent, ACLUnavailable
from siri_inbox_model import META, CapacityExceeded, Conflict, NotFound, _meta, _text, _uuid
from siri_inbox_store import Inbox, MissingRegistry, WriteUncertain

MAX_INPUT = 16 * 1024


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


def _request(raw):
    if len(raw.encode('utf-8')) > MAX_INPUT:
        raise ValueError('request too large')
    value = json.loads(raw, object_pairs_hook=_object)
    if not isinstance(value, dict):
        raise ValueError('object required')
    action = value.get('action')
    fields = {'put': {'action', 'id', 'text'}, 'list': {'action'},
              'read': {'action', 'id'}, 'dismiss': {'action', 'id'}}
    optional = set(META) if action == 'put' else set()
    if (not isinstance(action, str) or action not in fields
            or not fields[action] <= set(value) <= fields[action] | optional):
        raise ValueError('invalid action')
    if action != 'list':
        _uuid(value['id'])
    if action == 'put':
        _text(value['text'])
        _meta(*(value.get(key) for key in META))  # v2 (#314 D4): bounded, optional
    return value


def run(state, raw):
    """One bounded request against an explicit state directory: (exit code, reply)."""
    try:
        if not isinstance(state, str) or not os.path.isabs(state):
            raise ValueError('absolute state directory required')
        if len(raw) > MAX_INPUT:
            raise ValueError('request too large')
        request = _request(raw)
    except (ValueError, UnicodeError, RecursionError):
        return 2, {'status': 'invalid_request'}
    try:
        box = Inbox(state)
        action = request['action']
        if action == 'put':
            result = box.put(request['id'], request['text'], now=time.time(),
                             **{key: request[key] for key in META if key in request})
        elif action == 'dismiss':
            result = box.dismiss(request['id'], now=time.time())
        elif action == 'read':
            result = box.read(request['id'])
        else:
            result = box.list()
        return 0, {'status': 'ok', 'result': result}
    except WriteUncertain:
        status = 'write_uncertain'
    except MissingRegistry:
        status = 'registry_missing'
    except ACLPresent:
        status = 'unsafe_permissions'
    except ACLUnavailable:
        status = 'permissions_unavailable'
    except Conflict:
        status = 'identity_conflict'
    except CapacityExceeded:
        status = 'capacity_exceeded'
    except NotFound:
        status = 'not_found'
    except (ValueError, OSError, TimeoutError):
        status = 'unavailable'
    return 1, {'status': status}


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or not os.path.isabs(args[0]):
        print(json.dumps({'status': 'invalid_request'}))
        return 2
    try:
        raw = sys.stdin.read(MAX_INPUT + 1)
    except (ValueError, UnicodeError):
        print(json.dumps({'status': 'invalid_request'}))
        return 2
    code, reply = run(args[0], raw)
    print(json.dumps(reply, ensure_ascii=False))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
