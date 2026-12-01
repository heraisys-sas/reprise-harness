"""Checkpoint de compaction et de passage (#335, lot 1) : bibliothèque pure, déterministe.

Contrat : docs/contracts/HANDOFF-CHECKPOINT-CONTRACT.md.

Entrée neutre vis-à-vis du harness : une liste d'événements
{seq, role: operator|assistant|tool|receipt, text, tool?, ts?}. Sortie : un
bloc texte balisé <reprise-checkpoint v=1> relisible par parse() et fusionnable
sans perte par merge(). Stdlib seulement ; aucun réseau, aucun modèle, aucun
sous-processus.

Garanties principales :
- masquage des secrets de motifs connus AVANT toute extraction ;
- tours de l'opérateur gardés verbatim (après masquage), en entrées à
  longueur préfixée : aucun échappement, le texte reste cherchable tel quel ;
- registre des identifiants par regex (jamais par un modèle) ;
- reçus mcp__reprise_* verbatim, tronqués à une borne ;
- fusion idempotente (merge(x, []) == x), déduplication, ordre stable par seq ;
- un checkpoint réinjecté dans les événements (cas de DSH, qui renvoie le
  résumé précédent en tête de la plage suivante) est reconnu et fusionné,
  jamais imbriqué ;
- budget max_chars : seuls les plus anciens tours opérateur non protégés, puis
  les plus anciens reçus, sont réduits ; interdits, décisions, corrections et
  identifiants ne le sont jamais ; le résultat compte ce qui a été réduit.
"""
import hashlib
import re
import unicodedata

VERSION = 1
OPEN_TAG = '<reprise-checkpoint'
CLOSE_TAG = '</reprise-checkpoint>'
DEFAULT_RECEIPT_CHARS = 600
SHORTENED_CHARS = 160
ELLIPSIS = ' […]'
ROLES = ('operator', 'assistant', 'tool', 'receipt')
REPRISE_TOOL_PREFIX = 'mcp__reprise'

# --------------------------------------------------------------------------
# Masquage. Les motifs reprennent à l'identique ceux de reprise_issue_save
# (SECRET_PATTERNS) et de reprise_verify (_SECRET_PATTERNS) ; un test vérifie
# la parité. On ne les importe pas : ces modules tirent http/ssl/socket.
# La substitution HOME -> ~ de reprise_verify.redact n'est PAS reprise : les
# chemins absolus sont des identifiants à garder verbatim.

REDACTED = '[REDACTED]'
_ISSUE_SAVE_PATTERNS = (
    r'\bgh[pousr]_[A-Za-z0-9]{36,255}\b',
    r'\bgithub_pat_[A-Za-z0-9_]{22,255}\b',
    r'\brgh_[0-9a-f]{16}_[A-Za-z0-9_-]{20,64}',
    r'-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----',
    r'\b(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA)[0-9A-Z]{16}\b',
    r'\bxox[abprs]-[A-Za-z0-9-]{10,}',
    r'\bsk-ant-[A-Za-z0-9_-]{20,}',
    r'\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}',
)
_VERIFY_PATTERNS = (
    r'\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{15,}|github_pat_[A-Za-z0-9_]{20,}'
    r'|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})',
)
_EXTRA_PATTERNS = (
    r'\brgh_[A-Za-z0-9_-]{12,}',                     # jeton Reprise, forme lâche
    r'\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9._-]{10,}',  # JWT
    r'\b(?:AIza[0-9A-Za-z_-]{30,}|hf_[A-Za-z0-9]{30,}|glpat-[A-Za-z0-9_-]{20,})',
)
SECRET_PATTERNS = tuple(re.compile(p) for p in _ISSUE_SAVE_PATTERNS + _VERIFY_PATTERNS + _EXTRA_PATTERNS)
# Motifs à préfixe conservé (repris de reprise_verify) : seule la valeur est masquée.
PREFIXED_SECRET_PATTERNS = (
    re.compile(r'(?i)(authorization\s*[:=]\s*bearer\s+)\S+'),
    re.compile(r'(?i)(\bbearer\s+)(?!\[REDACTED\])[A-Za-z0-9._~+/=-]{12,}'),
    re.compile(r'(?i)((?:api[_-]?key|access[_-]?token|password|secret|token)\s*[:=]\s*)[^\s,;]+'),
)


def redact(text):
    """Masque les secrets de motifs connus. Idempotent ; ne touche pas aux chemins."""
    if not isinstance(text, str):
        text = '' if text is None else str(text)
    for pattern in SECRET_PATTERNS:
        text = pattern.sub(REDACTED, text)
    for pattern in PREFIXED_SECRET_PATTERNS:
        text = pattern.sub(lambda m: m.group(1) + REDACTED, text)
    return text


# --------------------------------------------------------------------------
# Registre des identifiants (sur-ensemble des regex du spike #328, ledger.py)

_REQ = re.compile(r'"(request_key|thread_id|parent_request_key)"\s*:\s*"([^"]{4,120})"'
                  r'|\b(request_key|thread_id|parent_request_key)\s*[=:]\s*([A-Za-z0-9][\w.:-]{3,119})')
_STATUS = re.compile(r'"request_key"\s*:\s*"([^"]+)"[^{}]{0,200}?"(status|state)"\s*:\s*"([^"]+)"'
                     r'|"(status|state)"\s*:\s*"([^"]+)"[^{}]{0,200}?"request_key"\s*:\s*"([^"]+)"')
_SHA = re.compile(r'(?<![0-9A-Za-z/])[0-9a-f]{7,40}(?![0-9A-Za-z])')
_ISSUE = re.compile(r'(?<![\w&])#\d{1,6}\b')
_BRANCH = re.compile(r'\b(?:codex|claude|harness|feat|fix|chore|ironclaw|dev|release)/[\w.-]+(?:/[\w.-]+)*')
_ABS_PATH = re.compile(r'(?<![\w.:/~-])(?:~|/(?=[\w.@-]))[\w.@~+-]*(?:/[\w.@~+-]+)+')
_REL_PATH = re.compile(r'(?<![\w./~-])(?:[\w.-]+/)+[\w.-]*\.[A-Za-z][A-Za-z0-9]{0,7}\b')

KIND_ORDER = ('request_key', 'parent_request_key', 'thread_id', 'verdict', 'sha', 'issue', 'branch', 'path')
TERMINAL_STATUSES = frozenset((
    'recorded', 'passed', 'failed', 'error', 'timeout', 'completed', 'complete', 'done', 'cancelled',
    'canceled', 'flaky', 'refused', 'rejected', 'succeeded', 'success', 'closed', 'merged', 'answered',
    'delivered', 'expired', 'abandoned', 'not_configured', 'ok'))


def extract_identifiers(text):
    """[(kind, value)] dans l'ordre d'apparition, sans doublon ; valeurs verbatim, jamais masquées."""
    seen, out = set(), []

    def add(kind, value):
        value = value.strip().rstrip('.,;:)')
        if not value or REDACTED in value or (kind, value) in seen:
            return
        seen.add((kind, value))
        out.append((kind, value))

    for m in _STATUS.finditer(text):
        add('verdict', '%s -> %s' % (m.group(1) or m.group(6), m.group(3) or m.group(5)))
    for m in _REQ.finditer(text):
        add(m.group(1) or m.group(3), m.group(2) or m.group(4))
    for m in _SHA.finditer(text):
        s = m.group(0)
        if re.search(r'[a-f]', s) and re.search(r'\d', s):
            add('sha', s)
    for m in _ISSUE.finditer(text):
        add('issue', m.group(0))
    for m in _BRANCH.finditer(text):
        add('branch', m.group(0))
    for rx in (_ABS_PATH, _REL_PATH):
        for m in rx.finditer(text):
            if len(m.group(0)) > 2:
                add('path', m.group(0))
    return out


# --------------------------------------------------------------------------
# Tours protégés du budget : interdits, décisions, corrections (motifs lexicaux FR/EN)

_PROTECT = re.compile(
    r"\bne\s+(?:\w+\s+){0,2}(?:pas|jamais|plus)\b|\bn'\w+\s+(?:pas|jamais|plus)\b|\bjamais\b|\binterdi|"
    r"\bpas\s+de\b|\bsurtout\s+pas\b|\bdecision|\bdecide|\bon\s+garde\b|\bon\s+conserve\b|\bgarde[rz]?\b|"
    r"\bcorrig|\bcorrection|\bcorrect\w*\b|\bplutot\b|\bau\s+lieu\b|\bstop\b|\barrete|"
    r"\bnever\b|\bdon't\b|\bdo\s+not\b|\bmust\s+not\b|\bforbid|\bnot\s+allowed\b|\bdecided\b|\bdecision\b|"
    r"\bwe\s+keep\b|\bkeep\b|\binstead\b|\bwrong\b|\bfaux\b|\berreur\b")


def _fold(text):
    text = unicodedata.normalize('NFKD', text.replace('’', "'"))
    return ''.join(c for c in text if not unicodedata.combining(c)).lower()


def is_protected(text):
    """Vrai si le tour porte un interdit, une décision ou une correction (jamais réduit)."""
    return bool(_PROTECT.search(_fold(text)))


# --------------------------------------------------------------------------
# Modèle interne

def _digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]


def _clean_attr(value):
    return re.sub(r'[\s"<>=]+', '_', str(value)).strip('_') or '_'


def _empty_state(source):
    return {'version': VERSION, 'source': _clean_attr(source), 'last_seq': None, 'turns': [],
            'identifiers': [], 'receipts': [], 'assistant_facts': [], 'open_items': [],
            'truncated': {}, 'over_budget': False}


def _int_seq(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError('seq entier requis : %r' % (value,))


# --------------------------------------------------------------------------
# Rendu canonique

def _attrs(pairs):
    return ' '.join('%s=%s' % (k, ('"%s"' % v) if k in ('source', 'ts', 'tool') else v)
                    for k, v in pairs if v is not None and v != '')


def _entry(tag, pairs, text):
    return '<%s %s len=%d>\n%s\n</%s>\n' % (tag, _attrs(pairs), len(text), text, tag)


def _truncation(state):
    shortened = sum(1 for t in state['turns'] if t.get('reduced') == 'shortened')
    dropped = sum(1 for t in state['turns'] if t.get('reduced') == 'dropped')
    rdropped = sum(1 for r in state['receipts'] if r.get('reduced') == 'dropped')
    removed = sum(t['orig'] - len(t['text']) for t in state['turns'] + state['receipts'] if t.get('reduced'))
    return {'operator_turns_shortened': shortened, 'operator_turns_dropped': dropped,
            'receipts_dropped': rdropped, 'chars_removed': removed}


def render(state):
    """Sérialisation canonique : render(parse(x)) == x."""
    head = [('v', VERSION), ('source', state['source'])]
    if state['last_seq'] is not None:
        head.append(('last_seq', state['last_seq']))
    if state.get('over_budget'):
        head.append(('over_budget', 1))
    out = ['<reprise-checkpoint %s>\n' % _attrs(head)]
    tr = _truncation(state)
    out.append('<truncated %s/>\n' % _attrs(sorted(tr.items())))
    out.append('<operator-turns>\n')
    for t in state['turns']:
        out.append(_entry('turn', [('seq', t['seq']), ('source', t['source']), ('h', t['h']), ('ts', t.get('ts')),
                                   ('protected', 1 if t.get('protected') else None),
                                   ('reduced', t.get('reduced')), ('orig', t.get('orig'))], t['text']))
    out.append('</operator-turns>\n<identifiers>\n')
    for i in state['identifiers']:
        out.append('- [%d] %s: %s\n' % (i['seq'], i['kind'], i['value']))
    out.append('</identifiers>\n<receipts>\n')
    for r in state['receipts']:
        out.append(_entry('receipt', [('seq', r['seq']), ('source', r['source']), ('h', r['h']),
                                      ('tool', r.get('tool')), ('ts', r.get('ts')),
                                      ('reduced', r.get('reduced')), ('orig', r.get('orig'))], r['text']))
    out.append('</receipts>\n<assistant-facts>\n')
    for f in state['assistant_facts']:
        out.append('- %s\n' % f)
    out.append('</assistant-facts>\n<open-items>\n')
    for o in state['open_items']:
        out.append('- [%d] %s\n' % (o['seq'], o['text']))
    out.append('</open-items>\n%s' % CLOSE_TAG)
    return ''.join(out)


# --------------------------------------------------------------------------
# Lecture

class CheckpointError(ValueError):
    pass


_ATTR = re.compile(r'(\w+)=(?:"([^"]*)"|([^\s>/]+))')


def _parse_attrs(s):
    return {m.group(1): m.group(2) if m.group(2) is not None else m.group(3) for m in _ATTR.finditer(s)}


class _Reader:
    def __init__(self, text, pos):
        self.text, self.pos = text, pos

    def line(self):
        end = self.text.find('\n', self.pos)
        if end < 0:
            raise CheckpointError('checkpoint tronqué')
        line, self.pos = self.text[self.pos:end], end + 1
        return line

    def expect(self, literal):
        if not self.text.startswith(literal, self.pos):
            raise CheckpointError('attendu %r à %d' % (literal, self.pos))
        self.pos += len(literal)

    def entries(self, tag, closing):
        items = []
        while True:
            line = self.line()
            if line == closing:
                return items
            m = re.fullmatch(r'<%s ([^\n]*) len=(\d+)>' % tag, line)
            if not m:
                raise CheckpointError('entrée %s invalide : %r' % (tag, line[:80]))
            n = int(m.group(2))
            body = self.text[self.pos:self.pos + n]
            if len(body) != n:
                raise CheckpointError('entrée %s tronquée' % tag)
            self.pos += n
            self.expect('\n</%s>\n' % tag)
            a = _parse_attrs(m.group(1))
            item = {'seq': _int_seq(a.get('seq')), 'source': a.get('source', '_'), 'h': a.get('h', _digest(body)),
                    'text': body}
            for k in ('ts', 'tool', 'reduced'):
                if a.get(k):
                    item[k] = a[k]
            if a.get('orig'):
                item['orig'] = int(a['orig'])
            if a.get('protected') == '1':
                item['protected'] = True
            items.append(item)

    def lines(self, closing):
        items = []
        while True:
            line = self.line()
            if line == closing:
                return items
            items.append(line)


def _parse_at(text, pos):
    """(état, fin) d'un checkpoint v1 commençant à pos ; CheckpointError sinon."""
    r = _Reader(text, pos)
    head = r.line()
    m = re.fullmatch(r'<reprise-checkpoint ([^\n]*)>', head)
    if not m:
        raise CheckpointError('en-tête invalide')
    a = _parse_attrs(m.group(1))
    if a.get('v') != str(VERSION):
        raise CheckpointError('version non prise en charge : %r' % a.get('v'))
    state = _empty_state(a.get('source', '_'))
    state['last_seq'] = _int_seq(a['last_seq']) if a.get('last_seq') else None
    state['over_budget'] = a.get('over_budget') == '1'
    tline = r.line()
    if not re.fullmatch(r'<truncated [^\n]*/>', tline):
        raise CheckpointError('bloc truncated absent')
    state['truncated'] = {k: int(v) for k, v in _parse_attrs(tline).items()}
    r.expect('<operator-turns>\n')
    state['turns'] = r.entries('turn', '</operator-turns>')
    r.expect('<identifiers>\n')
    for line in r.lines('</identifiers>'):
        m = re.fullmatch(r'- \[(-?\d+)\] (\w+): (.+)', line)
        if not m:
            raise CheckpointError('identifiant invalide : %r' % line[:80])
        state['identifiers'].append({'seq': int(m.group(1)), 'kind': m.group(2), 'value': m.group(3)})
    r.expect('<receipts>\n')
    state['receipts'] = r.entries('receipt', '</receipts>')
    r.expect('<assistant-facts>\n')
    state['assistant_facts'] = [ln[2:] if ln.startswith('- ') else ln for ln in r.lines('</assistant-facts>')]
    r.expect('<open-items>\n')
    for line in r.lines('</open-items>'):
        m = re.fullmatch(r'- \[(-?\d+)\] (.+)', line)
        if not m:
            raise CheckpointError('élément ouvert invalide : %r' % line[:80])
        state['open_items'].append({'seq': int(m.group(1)), 'text': m.group(2)})
    r.expect(CLOSE_TAG)
    return state, r.pos


def parse(text):
    """Relit un checkpoint v1 (le premier bloc bien formé du texte). CheckpointError sinon."""
    found = find_checkpoints(text)
    if not found:
        raise CheckpointError('aucun checkpoint v1 bien formé')
    return found[0][0]


def find_checkpoints(text):
    """[(état, début, fin)] des checkpoints v1 bien formés du texte, sans chevauchement."""
    out, pos = [], 0
    while True:
        start = text.find(OPEN_TAG + ' ', pos)
        if start < 0:
            return out
        try:
            state, end = _parse_at(text, start)
        except CheckpointError:
            pos = start + 1
            continue
        out.append((state, start, end))
        pos = end


# --------------------------------------------------------------------------
# Fusion

def _absorb(state, other):
    """Fusionne l'état other dans state, sans perte ni doublon."""
    turns = {(t['source'], t['seq'], t['h']): t for t in state['turns']}
    for t in other['turns']:
        key = (t['source'], t['seq'], t['h'])
        cur = turns.get(key)
        if cur is None:
            turns[key] = dict(t)
            state['turns'].append(turns[key])
        elif cur.get('reduced') and not t.get('reduced'):
            cur.update(text=t['text'], reduced=None, orig=None)   # le texte complet revient
    rec = {(r['source'], r['seq'], r['h']): r for r in state['receipts']}
    for r in other['receipts']:
        key = (r['source'], r['seq'], r['h'])
        cur = rec.get(key)
        if cur is None:
            rec[key] = dict(r)
            state['receipts'].append(rec[key])
        elif cur.get('reduced') and not r.get('reduced'):
            cur.update(text=r['text'], reduced=None, orig=None)
    ids = {(i['kind'], i['value']): i for i in state['identifiers']}
    for i in other['identifiers']:
        cur = ids.get((i['kind'], i['value']))
        if cur is None:   # sinon : la première apparition reste (ordre stable)
            ids[(i['kind'], i['value'])] = dict(i)
            state['identifiers'].append(ids[(i['kind'], i['value'])])
    for f in other['assistant_facts']:
        if f not in state['assistant_facts']:
            state['assistant_facts'].append(f)
    if other['last_seq'] is not None:
        state['last_seq'] = other['last_seq'] if state['last_seq'] is None else max(state['last_seq'],
                                                                                  other['last_seq'])


def _canonical_order(state):
    rank = {}
    for t in state['turns'] + state['receipts']:
        rank.setdefault(t['source'], len(rank))
    key = lambda t: (rank[t['source']], t['seq'], t['h'])
    state['turns'].sort(key=key)
    state['receipts'].sort(key=key)
    korder = {k: n for n, k in enumerate(KIND_ORDER)}
    state['identifiers'].sort(key=lambda i: (korder.get(i['kind'], len(korder)), i['seq'], i['value']))


def _open_items(state):
    """Dérivé sans modèle : request_key dont le dernier statut connu n'est pas terminal."""
    last = {}
    for i in state['identifiers']:
        if i['kind'] != 'verdict':
            continue
        key, _, status = i['value'].rpartition(' -> ')
        if key and (key not in last or i['seq'] >= last[key][0]):
            last[key] = (i['seq'], status, i['value'])
    items = [{'seq': s, 'text': '%s (statut non terminal)' % v} for s, st, v in last.values()
             if st.lower() not in TERMINAL_STATUSES]
    return sorted(items, key=lambda o: (o['seq'], o['text']))


def _redact_state(state):
    """Masque chaque champ d'un checkpoint relu (ancien jeu de motifs, édition manuelle). h est conservé."""
    for item in state['turns'] + state['receipts']:
        item['text'] = redact(item['text'])
    state['identifiers'] = [i for i in state['identifiers']
                            if redact(i['value']) == i['value'] and REDACTED not in i['value']]
    state['assistant_facts'] = [redact(f) for f in state['assistant_facts']]
    state['open_items'] = [dict(o, text=redact(o['text'])) for o in state['open_items']]
    return state


def _events_state(events, source, receipt_chars):
    """État issu d'événements bruts, plus les checkpoints réinjectés qu'ils contiennent."""
    state, embedded = _empty_state(source), []
    src = state['source']
    for ev in events or ():
        if not isinstance(ev, dict):
            raise ValueError('événement dict requis')
        seq = _int_seq(ev.get('seq'))
        role = ev.get('role')
        if role not in ROLES:
            raise ValueError('rôle inconnu : %r' % (role,))
        tool = ev.get('tool') or ''
        text = ev.get('text') or ''
        if not isinstance(text, str):
            text = str(text)
        found = find_checkpoints(text)      # structure lue sur le texte brut (len exact), puis masquée
        if found:
            rest, pos = [], 0
            for cp, start, end in found:
                embedded.append(_redact_state(cp))
                rest.append(text[pos:start])
                pos = end
            rest.append(text[pos:])
            text = ''.join(rest)
            residue = re.sub(r'</?[\w-]+(?:\s[^<>]*)?>', '', text)
            if not residue.strip():
                text = ''
        text = redact(text)
        state['last_seq'] = seq if state['last_seq'] is None else max(state['last_seq'], seq)
        if not text.strip():
            continue
        is_receipt = role == 'receipt' or (role == 'tool' and tool.startswith(REPRISE_TOOL_PREFIX))
        if role == 'tool' and not is_receipt:
            continue   # sorties d'outils de travail (bash, read…) : non lues (préfiltre #328)
        for kind, value in extract_identifiers(text):
            state['identifiers'].append({'seq': seq, 'kind': kind, 'value': value})
        ts = _clean_attr(ev['ts']) if ev.get('ts') else None
        if role == 'operator':
            state['turns'].append({'seq': seq, 'source': src, 'h': _digest(text), 'ts': ts, 'text': text,
                                   'protected': is_protected(text)})
        elif is_receipt:
            body = text if len(text) <= receipt_chars else text[:receipt_chars] + ELLIPSIS
            r = {'seq': seq, 'source': src, 'h': _digest(text), 'text': body}
            if tool:
                r['tool'] = _clean_attr(tool)
            if ts:
                r['ts'] = ts
            state['receipts'].append(r)
    dedup = _empty_state(source)
    _absorb(dedup, state)
    dedup['last_seq'] = state['last_seq']
    return dedup, embedded


def _apply_budget(state, max_chars):
    if max_chars is None or len(render(state)) <= max_chars:
        state['over_budget'] = False
        return
    for t in state['turns']:                       # 1. plus anciens tours non protégés : raccourcis
        if t.get('protected') or t.get('reduced') or len(t['text']) <= SHORTENED_CHARS + len(ELLIPSIS):
            continue
        t.update(orig=len(t['text']), text=t['text'][:SHORTENED_CHARS] + ELLIPSIS, reduced='shortened')
        if len(render(state)) <= max_chars:
            state['over_budget'] = False
            return
    for r in state['receipts']:                    # 2. plus anciens reçus retirés (identifiants déjà au registre)
        if r.get('reduced') == 'dropped':
            continue
        r.update(orig=r.get('orig') or len(r['text']), text='', reduced='dropped')
        if len(render(state)) <= max_chars:
            state['over_budget'] = False
            return
    for t in state['turns']:                       # 3. puis tours retirés (talon gardé pour la déduplication)
        if t.get('protected') or t.get('reduced') == 'dropped':
            continue
        t.update(orig=t.get('orig') or len(t['text']), text='', reduced='dropped')
        if len(render(state)) <= max_chars:
            state['over_budget'] = False
            return
    state['over_budget'] = True                    # le contenu protégé dépasse seul le budget


def build(events, *, source, previous=None, max_chars=None, receipt_chars=DEFAULT_RECEIPT_CHARS):
    """Checkpoint v1 des événements, fusionné avec previous et avec tout checkpoint réinjecté."""
    fresh, embedded = _events_state(events, source, receipt_chars)
    state = _empty_state(source)
    bases = ([_redact_state(parse(previous))] if previous else []) + embedded
    if bases:
        state['source'] = bases[0]['source']
    for base in bases:
        _absorb(state, base)
    _absorb(state, fresh)
    _canonical_order(state)
    state['open_items'] = _open_items(state)
    _apply_budget(state, max_chars)
    state['truncated'] = _truncation(state)
    return render(state)


def merge(previous_text, new_events, *, max_chars=None, receipt_chars=DEFAULT_RECEIPT_CHARS):
    """Fusion idempotente : merge(x, []) == x pour x issu de build/merge avec le même budget."""
    prev = parse(previous_text)
    return build(new_events, source=prev['source'], previous=previous_text, max_chars=max_chars,
                 receipt_chars=receipt_chars)
