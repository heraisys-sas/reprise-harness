"""Lecture des journaux de session DSH v4 (déjà décompressés en JSONL), hors dépôt.

Aucune donnée n'est versionnée : ce module ne contient que du code. Les chemins
d'entrée sont fournis en argument par l'opérateur.
"""
import json
import re

# Motifs de secrets masqués avant toute lecture humaine, extraction ou registre.
SECRET_PATTERNS = [re.compile(p) for p in (
    r'sk-[A-Za-z0-9_-]{12,}', r'gh[pousr]_[A-Za-z0-9]{20,}', r'(?i)bearer\s+[A-Za-z0-9._-]{12,}',
    r'(?i)(api[_-]?key|token|secret|password)\s*[=:]\s*\S{8,}', r'eyJ[A-Za-z0-9._-]{20,}',
    r'\b[a-z]{2,4}_[A-Za-z0-9]{24,}\b')]
MIXED = re.compile(r'\b[A-Za-z0-9_-]{24,}\b')


def redact(text):
    for pat in SECRET_PATTERNS:
        text = pat.sub('[REDACTED]', text)
    def mixed(m):
        s = m.group(0)
        if re.fullmatch(r'[0-9a-f-]+', s):        # SHA, UUID : identifiants, pas des secrets
            return s
        if any(c.isupper() for c in s) and any(c.islower() for c in s) and any(c.isdigit() for c in s):
            return '[REDACTED]'
        return s
    return MIXED.sub(mixed, text)


def load(path):
    ev, order, header = {}, [], None
    with open(path, encoding='utf-8') as fh:
        for line in fh:
            if not line.strip():
                continue
            e = json.loads(line)
            if 'seq' in e:
                ev[e['seq']] = e
                order.append(e['seq'])
            else:
                header = e
    return header, ev, order


def compactions(ev, order):
    out = []
    for i, s in enumerate(order):
        if ev[s]['type'] != 'compaction/summary':
            continue
        rep = next((s2 for s2 in order[i + 1:i + 6] if ev[s2]['type'] == 'user/message'
                    and isinstance(ev[s2].get('surfaceOp'), dict)), None)
        out.append({'seq': s, 'replacement': rep, 'data': ev[s]['data']})
    return out


def expand(ev, comps, seqs):
    """Résumé antérieur -> seqs d'origine ; tool/result élagué -> original (sourceEventSeqs)."""
    by_rep = {c['replacement']: c for c in comps if c['replacement'] is not None}
    res = []
    for s in seqs:
        if s in by_rep:
            res.extend(expand(ev, comps, by_rep[s]['data']['shadowedSeqs']))
        elif s in ev:
            src = ev[s].get('sourceEventSeqs')
            res.extend(expand(ev, comps, src) if ev[s]['type'] == 'tool/result' and src else [s])
    return sorted(set(res))


def text_of(e):
    d, t = e.get('data', {}), e['type']
    if t == 'user/message':
        blocks = d.get('content', [])
    elif t in ('assistant/message', 'tool/result'):
        blocks = d.get('message', {}).get('content', [])
    elif t == 'tool/call':
        return d.get('name', '') + ' ' + d.get('arguments', '')
    else:
        return ''
    return ''.join(b.get('text', '') for b in blocks if isinstance(b, dict) and b.get('type') == 'text')


def dialog_layer(ev, span, assistant_chars=1500, receipt_chars=400):
    """Couche dialogue : messages opérateur entiers, textes assistant tronqués, appels/reçus reprise_*.

    Rend une liste d'unités (seq, source, texte masqué). Les sorties d'outils de travail
    (bash, read...) sont exclues : c'est la règle de préfiltrage commune aux deux compacteurs.
    """
    units, receipts = [], set()
    for s in span:
        e = ev[s]
        t, x = e['type'], text_of(e)
        if t == 'user/message' and e['data'].get('source', {}).get('kind') == 'user':
            units.append((s, 'operateur', redact(x.strip())))
        elif t == 'assistant/message' and x.strip():
            units.append((s, 'assistant', redact(x.strip()[:assistant_chars])))
        elif t == 'tool/call' and e['data'].get('name', '').startswith('mcp__reprise'):
            receipts.add(e['data'].get('callId'))
            units.append((s, 'appel', redact(x[:receipt_chars])))
        elif t == 'tool/result' and e['data'].get('message', {}).get('toolCallId') in receipts:
            units.append((s, 'recu', redact(x[:receipt_chars])))
    return units


def toks(text):
    """Tokenizer de référence du spike : heuristique du token meter DSH (4 caractères par token)."""
    return (len(text) + 3) // 4
