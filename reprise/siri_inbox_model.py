"""Pure, bounded request-inbox transitions. No storage or system integration.

Version 2 (#314 D4) adds three optional bounded fields per entry (role, reason,
source). A state is written as v2 only once an entry carries one of them, so an
inbox used only for plain text stays readable by v1 helpers; v1 states are
migrated in memory on read. The body stays at most 1024 UTF-8 bytes and no field
triggers any delegation."""
import copy
import hashlib
import json
import math
import re
import uuid

VERSION = 2
VERSIONS = (1, 2)
MAX_TEXT = 1024
MAX_REASON = 280
# Closed vocabularies: a role names who may treat the request later; 'refus'
# is a routing outcome, never a role, so it cannot be deposited.
ROLES = ('chercheur', 'architecte', 'worker', 'relecteur', 'integrateur', 'operateur')
SOURCES = ('rule', 'model', 'operator')
META = ('role', 'reason', 'source')
V1_KEYS = frozenset({'id', 'status', 'created_at', 'dismissed_at', 'digest', 'text'})
V2_KEYS = V1_KEYS | frozenset(META)
MAX_PENDING = 64
MAX_IDENTITIES = 1024
# Unix seconds through 9999-12-31 23:59:59 UTC; compare before float conversion.
MAX_TIMESTAMP = 253402300799


class Conflict(ValueError):
    pass


class NotFound(ValueError):
    pass


class CapacityExceeded(ValueError):
    pass


def empty():
    return {'version': 1, 'entries': []}


def _uuid(value):
    if not isinstance(value, str):
        raise ValueError('Canonical identity required')
    try:
        parsed = str(uuid.UUID(value))
    except (ValueError, AttributeError) as exc:
        raise ValueError('Canonical identity required') from exc
    if parsed != value:
        raise ValueError('Canonical identity required')
    return value


def _text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('Nonempty text required')
    try:
        encoded = value.encode('utf-8', errors='strict')
    except UnicodeError as exc:
        raise ValueError('Invalid text encoding') from exc
    if len(encoded) > MAX_TEXT or any((ord(c) < 32 and c not in '\n\t') or ord(c) == 127 for c in value):
        raise ValueError('Invalid or oversized text')
    return encoded


def _time(value):
    if (type(value) not in (int, float) or value < 0 or value > MAX_TIMESTAMP
            or not math.isfinite(value)):
        raise ValueError('Invalid timestamp')
    return value


def _meta(role=None, reason=None, source=None):
    """Bounded optional routing metadata; all absent means a v1-compatible entry."""
    if role is not None and role not in ROLES:
        raise ValueError('Unknown role')
    if source is not None and source not in SOURCES:
        raise ValueError('Unknown source')
    if (role is None) != (source is None):
        raise ValueError('Role and source go together')
    if reason is not None:
        if role is None or not isinstance(reason, str) or not reason.strip():
            raise ValueError('Reason requires a role')
        try:
            encoded = reason.encode('utf-8', errors='strict')
        except UnicodeError as exc:
            raise ValueError('Invalid reason encoding') from exc
        if len(encoded) > MAX_REASON or any(ord(c) < 32 or ord(c) == 127 for c in reason):
            raise ValueError('Invalid or oversized reason')
    return {'role': role, 'reason': reason, 'source': source}


def _digest(text, meta):
    """sha256(text) for plain entries (v1 identity); metadata is bound otherwise."""
    if all(meta[key] is None for key in META):
        return hashlib.sha256(_text(text)).hexdigest()
    payload = dict(meta, text=text)
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(b'siri-inbox-v2\0' + canonical.encode('utf-8')).hexdigest()


def _migrated(state):
    """In-memory v2 view of a validated state (v1 rows gain empty metadata)."""
    result = copy.deepcopy(state)
    result['version'] = VERSION
    for row in result['entries']:
        for key in META:
            row.setdefault(key, None)
    return result


def _stored(state):
    """Write v1 while no entry uses metadata, so older helpers keep reading it."""
    if any(row[key] is not None for row in state['entries'] for key in META):
        return state
    result = {'version': 1, 'entries': [{k: v for k, v in row.items() if k not in META} for row in state['entries']]}
    return result


def validate(state):
    if (not isinstance(state, dict) or set(state) != {'version', 'entries'}
            or type(state['version']) is not int or state['version'] not in VERSIONS
            or not isinstance(state['entries'], list) or len(state['entries']) > MAX_IDENTITIES):
        raise ValueError('Invalid inbox')
    seen, pending = set(), 0
    for row in state['entries']:
        if not isinstance(row, dict) or set(row) != (V1_KEYS if state['version'] == 1 else V2_KEYS):
            raise ValueError('Invalid entry')
        meta = _meta(*(row.get(key) for key in META))
        ident = _uuid(row['id'])
        if ident in seen:
            raise ValueError('Duplicate identity')
        seen.add(ident)
        _time(row['created_at'])
        if not isinstance(row['digest'], str) or not re.fullmatch(r'[0-9a-f]{64}', row['digest']):
            raise ValueError('Invalid fingerprint')
        if row['status'] == 'pending':
            pending += 1
            if row['dismissed_at'] is not None or _digest(row['text'], meta) != row['digest']:
                raise ValueError('Invalid pending entry')
        elif row['status'] == 'dismissed':
            _time(row['dismissed_at'])
            if row['text'] is not None or meta['reason'] is not None:
                raise ValueError('Dismissed text must be absent')
        else:
            raise ValueError('Unknown entry status')
    if pending > MAX_PENDING:
        raise ValueError('Too many pending requests')
    return state


def put(state, ident, text, *, now, role=None, reason=None, source=None):
    validate(state)
    ident, now = _uuid(ident), _time(now)
    _text(text)
    meta = _meta(role, reason, source)
    digest = _digest(text, meta)
    for row in state['entries']:
        if row['id'] == ident:
            if row['digest'] != digest:
                raise Conflict('Identity already belongs to different content')
            return copy.deepcopy(state), {'id': ident, 'status': row['status']}
    if len(state['entries']) >= MAX_IDENTITIES or sum(r['status'] == 'pending' for r in state['entries']) >= MAX_PENDING:
        raise CapacityExceeded('Inbox capacity reached')
    result = _migrated(state)
    result['entries'].append(dict({'id': ident, 'status': 'pending', 'created_at': now,
                                   'dismissed_at': None, 'digest': digest, 'text': text}, **meta))
    return _stored(result), {'id': ident, 'status': 'pending'}


def dismiss(state, ident, *, now):
    validate(state)
    ident, now = _uuid(ident), _time(now)
    result = copy.deepcopy(state)
    for row in result['entries']:
        if row['id'] == ident:
            if row['status'] == 'pending':
                row.update(status='dismissed', dismissed_at=now, text=None)
                if 'reason' in row:
                    row['reason'] = None  # generated from the text: erased with it
            return result, {'id': ident, 'status': row['status']}
    raise NotFound('Unknown identity')


def list_entries(state):
    validate(state)
    page = []
    for row in state['entries']:
        entry = {key: row[key] for key in ('id', 'status', 'created_at', 'dismissed_at')}
        # Routing labels are listed when present; text and reason never are.
        entry.update({key: row[key] for key in ('role', 'source') if row.get(key) is not None})
        page.append(entry)
    return page


def read(state, ident):
    validate(state)
    ident = _uuid(ident)
    for row in state['entries']:
        if row['id'] == ident and row['status'] == 'pending':
            entry = {'id': ident, 'text': row['text'], 'created_at': row['created_at']}
            entry.update({key: row[key] for key in META if row.get(key) is not None})
            return entry
    raise NotFound('Request not available')
