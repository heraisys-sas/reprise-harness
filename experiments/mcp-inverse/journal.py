"""Journal d'essai du MCP inversé (#685) : sans contenu, un fichier par écrivain.

Le relais et le récepteur ajoutent chacun des lignes JSON à leur propre fichier ;
l'état d'un appel et son rapprochement sont calculés à la lecture. Seuls les champs
de FIELDS sont écrits, et seulement si leur valeur a la forme attendue : ni argument,
ni résultat, ni message d'erreur ne peut passer (G2).
"""
import json
import os
from pathlib import Path
import re
import threading

IDENT = re.compile(r'[A-Za-z0-9_-]{1,128}')
FIELDS = {'kind': IDENT, 'call_id': IDENT, 'work_id': IDENT, 'tool_use_id': IDENT, 'session_id': IDENT,
          'server': IDENT, 'tool': IDENT, 'state': IDENT, 'reason': IDENT,
          'at': float, 'duration_ms': float, 'bytes_in': int, 'bytes_out': int}


def clean(row):
    """Liste blanche stricte ; un champ inconnu ou mal formé est jeté, pas journalisé."""
    kept = {}
    for name, shape in FIELDS.items():
        value = row.get(name)
        if shape in (int, float):
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                kept[name] = shape(value)
        elif isinstance(value, str) and shape.fullmatch(value):
            kept[name] = value
    return kept


class Journal:
    def __init__(self, path):
        self._fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        self._lock = threading.Lock()

    def add(self, **row):
        line = (json.dumps(clean(row)) + '\n').encode()
        with self._lock:
            os.write(self._fd, line)
            os.fsync(self._fd)  # l'ouverture doit survivre à un arrêt brutal du relais


def read(path):
    rows = []
    for line in Path(path).read_text().splitlines() if Path(path).exists() else ():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue  # dernière ligne coupée par un arrêt brutal
    return rows


def calls(rows):
    """État final de chaque appel ; une ouverture sans fin prouvée reste indeterminate."""
    result = {}
    for row in rows:
        if row.get('kind') == 'open':
            result[row['call_id']] = dict(row, state='indeterminate', reason='no_outcome')
        elif row.get('kind') == 'close' and row.get('call_id') in result:
            result[row['call_id']].update({key: value for key, value in row.items() if key not in ('kind', 'at')})
    return list(result.values())


def match(relayed, events, server):
    """Rapproche appels et événements ; sans identifiant, seulement un candidat unique."""
    events = [row for row in events if row.get('kind') == 'event']
    by_id = {}
    for row in events:
        by_id.setdefault((row.get('work_id'), row.get('tool_use_id')), []).append(row)
    names = lambda call: {call.get('tool'), f'mcp__{server}__{call.get("tool")}', 'mcp_tool'}

    def near(call, event):
        end = event.get('at', 0)
        start = end - event.get('duration_ms', 0) / 1000
        call_end = call.get('at', 0) + call.get('duration_ms', 0) / 1000
        return start <= call_end + 1 and call.get('at', 0) <= end + 1

    used = {(call.get('work_id'), call['tool_use_id']) for call in relayed if call.get('tool_use_id')}
    free = [row for row in events if (row.get('work_id'), row.get('tool_use_id')) not in used]
    pairs = {}
    for call in relayed:
        if call.get('tool_use_id'):
            found = by_id.get((call.get('work_id'), call['tool_use_id']), [])
            pairs[call['call_id']] = ('identifiant', found[0]) if len(found) == 1 else ('non_rapproche', None)
    orphans = [call for call in relayed if not call.get('tool_use_id')]
    fits = lambda call, event: (call.get('work_id') == event.get('work_id')
                                and event.get('tool') in names(call) and near(call, event))
    for call in orphans:
        found = [row for row in free if fits(call, row)]
        # Le candidat doit être unique dans les deux sens : sinon Reprise ne devine pas.
        alone = len(found) == 1 and sum(1 for other in orphans if fits(other, found[0])) == 1
        pairs[call['call_id']] = ('deduction', found[0]) if alone else ('non_rapproche', None)
    return pairs
