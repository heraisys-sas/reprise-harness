"""Journal borné du mode ombre du moteur de politique (#325) : déplacement pur.

Contenu déplacé tel quel depuis policy_shadow.py (section « Journal borné ») :
journal_path, append, read_journal, JOURNAL_NAME, MAX_JOURNAL_BYTES.
Aucune reformulation de logique : append borne, rotation .1, O_APPEND 0600,
read_journal lit .1 puis le journal, ignore les lignes illisibles.
policy_shadow.py ré-exporte ces noms pour compatibilité (tests, setup_check).
"""
import json
import os
from pathlib import Path

JOURNAL_NAME = 'policy-shadow.jsonl'
MAX_JOURNAL_BYTES = 4 * 1024 * 1024


def journal_path(state_dir):
    return Path(state_dir) / JOURNAL_NAME


def append(state_dir, entry, max_bytes=MAX_JOURNAL_BYTES):
    path = journal_path(state_dir)
    line = (json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n').encode('utf-8')
    if len(line) > max_bytes // 4:
        entry = {k: v for k, v in entry.items() if k not in ('proof', 'facts')}
        entry['truncated'] = True
        line = (json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n').encode('utf-8')
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        size = 0
    if size + len(line) > max_bytes:
        os.replace(path, path.with_name(path.name + '.1'))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def read_journal(state_dir, since=None):
    entries = []
    base = journal_path(state_dir)
    for path in (base.with_name(base.name + '.1'), base):
        try:
            with open(path, encoding='utf-8') as fh:
                for line in fh:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict) and (since is None or entry.get('ts', 0) >= since):
                        entries.append(entry)
        except FileNotFoundError:
            continue
    return entries
