"""Registre verbatim : identifiants, reçus et verdicts extraits par regex, jamais par l'AFM."""
import json
import re

from dsh_corpus import redact

REQ = re.compile(r'"(request_key|thread_id|parent_request_key)"\s*:\s*"([^"]{4,120})"')
STATUS = re.compile(r'"request_key"\s*:\s*"([^"]+)"[^{}]{0,200}?"(status|state)"\s*:\s*"([^"]+)"'
                    r'|"(status|state)"\s*:\s*"([^"]+)"[^{}]{0,200}?"request_key"\s*:\s*"([^"]+)"')
SHA = re.compile(r'(?<![0-9A-Za-z/])[0-9a-f]{7,40}(?![0-9A-Za-z])')
ISSUE = re.compile(r'(?<![\w&])#\d{1,4}\b')
BRANCH = re.compile(r'\b(?:codex|claude|harness|feat|fix|chore|ironclaw)/[\w.-]+(?:/[\w.-]+)*')


def extract(units):
    """units : [seq, source, texte masqué]. Rend la liste ordonnée des entrées du registre (verbatim)."""
    seen, out = set(), []

    def add(kind, value):
        value = value.strip().rstrip('.,;:)')
        if '[REDACTED]' in value or (kind, value) in seen:
            return
        seen.add((kind, value))
        out.append((kind, value))

    for seq, src, text in units:
        text = redact(text)
        for m in STATUS.finditer(text):
            key = m.group(1) or m.group(6)
            st = m.group(3) or m.group(5)
            add('verdict', '%s -> %s' % (key, st))
        for m in REQ.finditer(text):
            add(m.group(1), m.group(2))
        for m in SHA.finditer(text):
            s = m.group(0)
            if re.search(r'[a-f]', s) and re.search(r'\d', s):
                add('sha', s)
        for m in ISSUE.finditer(text):
            add('issue', m.group(0))
        for m in BRANCH.finditer(text):
            add('branch', m.group(0))
    order = {'request_key': 0, 'parent_request_key': 0, 'thread_id': 1, 'verdict': 2, 'sha': 3, 'issue': 4, 'branch': 5}
    out.sort(key=lambda kv: (order[kv[0]], kv[1]))
    return ['%s: %s' % kv for kv in out]


def protected(units):
    """Identifiants protégés (critère bloquant) : la valeur brute de chaque entrée du registre."""
    vals = set()
    for line in extract(units):
        kind, value = line.split(': ', 1)
        vals.add(value)
    return vals
