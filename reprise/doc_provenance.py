"""Audit de provenance des règles écrites dans les .md du dépôt (#336, #335 lot 6).

Chaque énoncé normatif (doit, ne jamais, interdit, toujours, obligatoire,
MUST, NEVER…) est classé :

- « sourcé » : il cite une décision de l'opérateur (date avec « opérateur »,
  citation « … » attribuée à l'opérateur, lien vers un commentaire d'issue
  de décision, ou marqueur « (décision opérateur JJ/MM, #issue) ») ;
- « choix d'agent » : marqué « (choix d'agent, à valider) » ;
- « non sourcé » : tout le reste.

Les arbitrages de l'opérateur faits dans Reprise (rang 1, #335) sont gardés
dans un registre JSON 0600 de l'état Reprise. Reprise ne modifie jamais le
dépôt : un arbitrage produit seulement un diff unifié, à appliquer par
l'opérateur.

Bibliothèque standard seulement ; aucun réseau, aucun modèle.
"""
import argparse
import datetime as dt
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import shutil
import tempfile

CLASSES = ('sourcé', 'non sourcé', "choix d'agent")
# mine/not_mine/later : « Sans source » ; keep_decision/keep_repo/later :
# « Vous ≠ dépôt » ; confirm_theme : un thème de politique entier (V1.1).
DECISIONS = ('mine', 'not_mine', 'later', 'keep_decision', 'keep_repo', 'confirm_theme')
ITEM_DECISIONS = ('mine', 'not_mine', 'later', 'keep_decision', 'keep_repo')
LATER_DAYS = 7
TEXT_LIMIT = 240
REGISTRY_NAME = 'doc-provenance-decisions.json'

# Énoncés normatifs. Français : insensible à la casse ; anglais : capitales
# seulement (forme RFC 2119), pour ne pas compter la prose ordinaire.
NORMATIVE_FR = re.compile(
    r"(?<![\w-])(doit|doivent|devra|devront|jamais|interdite?s?|toujours|obligatoires?|obligatoirement)(?![\w-])",
    re.IGNORECASE)
NORMATIVE_EN = re.compile(r"(?<![\w-])(MUST|MUST NOT|NEVER|ALWAYS|SHALL|SHALL NOT|REQUIRED|FORBIDDEN)(?![\w-])")

APOSTROPHE = "['’]"
REJECTED = re.compile(r"choix d" + APOSTROPHE + r"agent,\s*rejet[ée] par l" + APOSTROPHE + r"op[ée]rateur", re.IGNORECASE)
AGENT_CHOICE = re.compile(r"\(\s*choix d" + APOSTROPHE + r"agent,\s*[àa] valider\s*\)", re.IGNORECASE)
OPERATOR_MARKER = re.compile(r"\(\s*d[ée]cision (?:de l" + APOSTROPHE + r")?op[ée]rateur\b[^)]*\)", re.IGNORECASE)
OPERATOR_WORD = re.compile(r"op[ée]rat(?:eur|rice)", re.IGNORECASE)
DATE = re.compile(r"(?<!\d)(?:\d{1,2}/\d{1,2}(?:/\d{2,4})?|\d{4}-\d{2}-\d{2})(?!\d)")
QUOTE = re.compile(r"«[^»]{2,}»")
ISSUE_COMMENT = re.compile(r"issuecomment-\d+")
DECISION_LINK = re.compile(r"d[ée]cision[^.;]{0,80}#\d+|#\d+[^.;]{0,80}d[ée]cision", re.IGNORECASE)
# Parenthèses de provenance retirées avant le calcul de l'identifiant : un
# élément garde le même id avant et après l'application du correctif.
PROVENANCE_PAREN = re.compile(
    r"\(\s*(?:d[ée]cision (?:de l" + APOSTROPHE + r")?op[ée]rateur|choix d" + APOSTROPHE + r"agent)[^)]*\)",
    re.IGNORECASE)
INLINE_CODE = re.compile(r"(`+)(.+?)\1")
HTML_COMMENT = re.compile(r"<!--.*?-->")
# Périmètre de la file « À trancher » (#336, V1) : les instructions d'agents
# entières, et ailleurs les seuls énoncés de politique ou de décision de
# produit. Les invariants techniques des contrats (« doit fermer le socket »)
# restent dans l'audit complet (--scope all), hors de la file.
SCOPES = ('queue', 'all')
POLICY = re.compile(
    r"factur|payant|repli"
    r"|(?<![\w-])auto(?:matique(?:ment)?s?|[-_]\w+)?(?![\w])"
    r"|routage|quota|confidentialit|(?<![\w-])priv[ée]e?s?(?![\w-])"
    r"|(?<![\w-])PCC(?![\w-])|(?<![\w-])Siri(?![\w-])|distant"
    r"|merge|(?<![\w-])main(?![\w-])|(?<![\w-])push|(?<![\w-])commit|sandbox|secret",
    re.IGNORECASE)
FENCE = re.compile(r"^\s{0,3}(```|~~~)")

# ------------------------------------------------- décisions de l'opérateur
# Registre sourcé (#336, V1.1) : un .md dont le bloc JSON délimité porte les
# décisions, leurs citations exactes et le réglage de l'heuristique.
DECISIONS_FILE = 'docs/decisions/OPERATOR-DECISIONS.md'
DECISIONS_JSON = re.compile(r"^```json[ \t]*\n(.*?)^```[ \t]*$", re.MULTILINE | re.DOTALL)
# Heuristique de contradiction : marqueurs lus sur la ligne brute (code compris).
OPPOSITION = re.compile(
    r"(?<![\w-])(jamais|interdite?s?|non|sans|aucune?|pas|ni|exclue?s?|refus\w*|cesse|retir\w*|NEVER|NOT)(?![\w-])",
    re.IGNORECASE)
PERMISSION = re.compile(
    r"(?<![\w-])(peut|peuvent|pourra|autoris\w*|admise?s?|permise?s?|libre(?:ment)?|automatiquement|[ée]lue?s?)(?![\w-])",
    re.IGNORECASE)
POLARITIES = ('permits', 'forbids', 'classifies')

# Thèmes des énoncés de politique sans source, par ordre de priorité : la
# première expression trouvée l'emporte ; « Autres principes » reçoit le reste.
THEMES = (
    ('pistes', 'Pistes à valider', r"[àa] valider|(?<![\w-])pistes?(?![\w-])|propos[ée]"),
    ('secrets', 'Secrets et confidentialité',
     r"secret|confidentialit|(?<![\w-])priv[ée]e?s?(?![\w-])|chiffr|jeton|token|credential|masqu|siri"),
    ('git', 'Git, merge et publication',
     r"(?<![\w-])git(?![\w-])|merge|(?<![\w-])main(?![\w-])|(?<![\w-])push|commit|branche|(?<![\w-])(MR|PR)(?![\w-])|publi|release"),
    ('receipts', 'Reçus et réémission', r"re[çc]us?(?![\w-])|r[ée][ée]mi|request_key|idempot|verdict"),
    ('quotas', 'Quotas et facturation',
     r"quota|factur|payant|(?<![\w-])paid|included|repli|co[uû]t|budget|forfait|routage|(?<![\w-])plans?(?![\w-])"),
    ('sandbox', 'Sandbox et exécution',
     r"sandbox|ex[ée]cut|daemon|d[ée]mon|socket|processus|lanc|distant|(?<![\w-])PCC(?![\w-])|(?<![\w-])auto"),
    ('install', 'Installation et intégrations', r"install|int[ée]gration|connecteur|(?<![\w-])MCP|profil|bundle|harness"),
    ('other', 'Autres principes', r"."),
)
THEME_PATTERNS = tuple((key, label, re.compile(source, re.IGNORECASE)) for key, label, source in THEMES)
THEME_LABELS = {key: label for key, label, _ in THEMES}


def excluded(relative):
    """Archive, résultats d'expériences, CHANGELOG et fixtures restent hors audit."""
    parts = relative.split('/')
    name = parts[-1]
    if parts[0] == 'archive' or 'archive' in parts[:-1]:
        return True
    if name.upper().startswith('CHANGELOG'):
        return True
    if relative == DECISIONS_FILE:
        return True  # La source des décisions n'est pas un énoncé à sourcer.
    if any('fixture' in part.lower() for part in parts):
        return True
    for index, part in enumerate(parts[:-1]):
        if part == 'experiments' and 'results' in parts[index + 2:-1]:
            return True
    return False


def instructions_file(relative):
    """AGENTS.md, AGENTS*.md et *.template.md : instructions données aux agents."""
    name = relative.rsplit('/', 1)[-1]
    return bool(re.fullmatch(r'AGENTS[^/]*\.md', name, re.IGNORECASE)) or name.lower().endswith('.template.md')


def perimeter(relative, line):
    """« instructions », « politique » (file À trancher) ou « technique » (audit seul)."""
    if instructions_file(relative):
        return 'instructions'
    return 'politique' if POLICY.search(line) else 'technique'


def prose(line):
    """Texte d'une ligne sans code en ligne ni commentaire HTML."""
    return INLINE_CODE.sub(' ', HTML_COMMENT.sub(' ', line))


def normative(text):
    return bool(NORMATIVE_FR.search(text) or NORMATIVE_EN.search(text))


def classify(text):
    """Classe d'un énoncé, d'après son seul texte (code exclu)."""
    if REJECTED.search(text):
        return 'sourcé'  # Arbitré par l'opérateur : rejeté, donc tranché.
    if AGENT_CHOICE.search(text):
        return "choix d'agent"
    if OPERATOR_MARKER.search(text) or ISSUE_COMMENT.search(text) or DECISION_LINK.search(text):
        return 'sourcé'
    if OPERATOR_WORD.search(text) and (DATE.search(text) or QUOTE.search(text)):
        return 'sourcé'
    return 'non sourcé'


def normalize(text):
    text = PROVENANCE_PAREN.sub(' ', text)
    text = re.sub(r"[*_`>#|]", ' ', text)
    return ' '.join(text.split()).casefold()


def _compile_terms(values, label):
    if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
        raise ValueError(label + ' : liste de motifs attendue')
    return [re.compile(value, re.IGNORECASE) for value in values]


def parse_operator_decisions(content):
    """Décisions du bloc JSON délimité ; ValueError si le registre est mal formé."""
    match = DECISIONS_JSON.search(content)
    if not match:
        raise ValueError('Bloc JSON absent du registre des décisions.')
    data = json.loads(match.group(1))
    decisions = []
    for entry in data.get('decisions', []):
        if not isinstance(entry, dict) or not isinstance(entry.get('id'), str):
            raise ValueError('Décision sans id.')
        detection = entry.get('detection') or {}
        polarity = detection.get('polarity')
        if polarity not in POLARITIES:
            raise ValueError(entry['id'] + ' : polarité inconnue')
        subject = detection.get('subject') or []
        if not isinstance(subject, list) or not subject:
            raise ValueError(entry['id'] + ' : sujet de détection vide')
        compiled = {'subject': [_compile_terms(group, entry['id']) for group in subject],
                    'neutral': _compile_terms(detection.get('neutral') or [], entry['id']),
                    'contrary': _compile_terms(detection.get('contrary') or [], entry['id']),
                    'polarity': polarity}
        decisions.append(dict(entry, _detection=compiled))
    return decisions


def load_operator_decisions(top):
    """Registre du dépôt lu sur disque (même non suivi par Git) ; [] s'il manque."""
    path = Path(top) / DECISIONS_FILE
    try:
        return parse_operator_decisions(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError, ValueError, re.error):
        return []


CLAUSE = re.compile(r"(?<=[.;!?])\s+|\s*\|\s*|\s+[—–]\s+")


def clauses(line):
    """Propositions d'une ligne : phrase, cellule de tableau ou incise."""
    return [part for part in CLAUSE.split(line) if part.strip()]


def contradicts(line, decision):
    """Heuristique déterministe (documentée dans OPERATOR-DECISIONS.md).

    Évaluée proposition par proposition (phrase, cellule, incise) :
    1. chaque groupe du sujet a un terme présent ; 2. un motif « contraire »
    suffit ; 3. sinon aucun terme neutralisant, puis selon la polarité :
    « permits » + opposition, « forbids » + permission sans opposition,
    « classifies » : motifs contraires seuls.
    """
    return any(_clause_contradicts(part, decision) for part in clauses(line))


def _clause_contradicts(line, decision):
    rule = decision['_detection']
    if not all(any(term.search(line) for term in group) for group in rule['subject']):
        return False
    if any(term.search(line) for term in rule['contrary']):
        return True  # Un motif contraire explicite l'emporte sur les neutralisants.
    if any(term.search(line) for term in rule['neutral']):
        return False
    if rule['polarity'] == 'permits':
        return bool(OPPOSITION.search(line))
    if rule['polarity'] == 'forbids':
        return bool(PERMISSION.search(line)) and not OPPOSITION.search(line)
    return False


def theme_of(line):
    for key, _label, pattern in THEME_PATTERNS:
        if pattern.search(line):
            return key
    return 'other'


def public_decision(decision):
    """Champs d'une décision montrés à l'UI (sans réglage de détection)."""
    keys = ('id', 'subject', 'quote', 'quote_url', 'quote_2', 'quote_2_url', 'recorded_text',
            'date', 'issue', 'url', 'source', 'note')
    return {key: decision.get(key) for key in keys if decision.get(key) is not None}


def item_id(relative, normalized, ordinal):
    digest = hashlib.sha256('\0'.join((relative, normalized, str(ordinal))).encode('utf-8'))
    return digest.hexdigest()[:16]


def scan_text(relative, content, decisions=()):
    """Énoncés normatifs d'un fichier : liste de dicts sans date.

    Avec des décisions de l'opérateur, un énoncé non sourcé hors technique
    porte `contredit` (ids des décisions contredites) et, s'il relève de la
    politique, `theme`."""
    items, seen, fenced = [], {}, False
    for number, line in enumerate(content.splitlines(), 1):
        if FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        text = prose(line)
        if not normative(text):
            continue
        normalized = normalize(text)
        if not normalized:
            continue
        ordinal = seen.get(normalized, 0)
        seen[normalized] = ordinal + 1
        shown = ' '.join(line.split())
        if len(shown) > TEXT_LIMIT:
            shown = shown[:TEXT_LIMIT - 1] + '…'
        item = {'fichier': relative, 'ligne': number, 'texte': shown,
                'classe': classify(text), 'perimetre': perimeter(relative, line), 'date_commit': None,
                'id': item_id(relative, normalized, ordinal)}
        if item['classe'] != 'sourcé' and item['perimetre'] != 'technique':
            raw = HTML_COMMENT.sub(' ', line)
            item['contredit'] = [decision['id'] for decision in decisions if contradicts(raw, decision)]
            if item['perimetre'] == 'politique':
                item['theme'] = theme_of(raw)
        items.append(item)
    return items


def _git(top, *args, check=True):
    environment = {key: value for key, value in os.environ.items() if not key.startswith('GIT_') or key in ('GIT_COMMITTER_DATE', 'GIT_AUTHOR_DATE')}
    return subprocess.run(['git', '-C', str(top), *args], capture_output=True, text=True,
                          check=check, env=environment, timeout=60)


def repository(path):
    """(racine Git, préfixe relatif) pour un chemin donné ; ValueError sinon."""
    target = Path(path).expanduser().resolve()
    folder = target if target.is_dir() else target.parent
    result = _git(folder, 'rev-parse', '--show-toplevel', check=False)
    if result.returncode != 0 or not result.stdout.strip():
        raise ValueError('Pas un dépôt Git : ' + str(target))
    top = Path(result.stdout.strip()).resolve()
    prefix = '' if target == top else target.relative_to(top).as_posix()
    return top, prefix


def blame_dates(top, relative):
    """Date de commit (AAAA-MM-JJ, fuseau du commit) de chaque ligne du fichier.

    Un seul « git blame --porcelain » par fichier : « git log -L » par ligne
    est trop lent. Ligne non committée : None.
    """
    result = _git(top, 'blame', '--porcelain', '--', relative, check=False)
    if result.returncode != 0:
        return {}
    dates, commits, current, line_number = {}, {}, None, None
    for raw in result.stdout.splitlines():
        if raw.startswith('\t'):
            if current and line_number is not None:
                dates[line_number] = commits.get(current, {}).get('date')
            continue
        fields = raw.split(' ')
        if len(fields) >= 3 and re.fullmatch(r'[0-9a-f]{40}', fields[0]):
            current, line_number = fields[0], int(fields[2])
            commits.setdefault(current, {})
            continue
        if current is None:
            continue
        if raw.startswith('committer-time '):
            commits[current]['time'] = int(raw.split(' ', 1)[1])
        elif raw.startswith('committer-tz '):
            info = commits[current]
            tz = raw.split(' ', 1)[1]
            if set(current) == {'0'} or 'time' not in info:
                info['date'] = None
                continue
            sign = -1 if tz.startswith('-') else 1
            offset = dt.timedelta(hours=int(tz[1:3]), minutes=int(tz[3:5])) * sign
            stamp = dt.datetime.fromtimestamp(info['time'], dt.timezone(offset))
            info['date'] = stamp.date().isoformat()
    return dates


def tracked_markdown(top, prefix=''):
    names = [name for name in _git(top, 'ls-files', '-z', '--', prefix or '.').stdout.split('\0') if name]
    return sorted(name for name in names if name.lower().endswith('.md') and not excluded(name))


def scan(path):
    """Audit d'un dépôt ou d'un sous-chemin : (racine, éléments)."""
    top, prefix = repository(path)
    items = []
    decisions = load_operator_decisions(top)
    for relative in tracked_markdown(top, prefix):
        try:
            content = (top / relative).read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError):
            continue
        found = scan_text(relative, content, decisions)
        if found:
            dates = blame_dates(top, relative)
            for item in found:
                item['date_commit'] = dates.get(item['ligne'])
        items.extend(found)
    return top, items


# ---------------------------------------------------------------- registre

def _write_private(folder, name, data):
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(dir=folder, prefix='.doc-provenance-', suffix='.tmp')
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, 'wb') as sink:
            sink.write(data)
            sink.flush()
            os.fsync(sink.fileno())
        os.replace(temporary, folder / name)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def load_decisions(state):
    if state is None:
        return {}
    path = Path(state) / REGISTRY_NAME
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return {}
    decisions = data.get('decisions') if isinstance(data, dict) else None
    return decisions if isinstance(decisions, dict) else {}


def record_decision(state, identifier, decision, item, note=None, now=None):
    if decision not in DECISIONS:
        raise ValueError('Décision inconnue : ' + str(decision))
    now = now or dt.datetime.now(dt.timezone.utc)
    decisions = load_decisions(state)
    entry = {'decision': decision, 'date': now.isoformat(timespec='seconds'),
             'fichier': item.get('fichier'), 'texte': item.get('texte')}
    if note:
        entry['note'] = str(note)[:500]
    decisions[identifier] = entry
    payload = json.dumps({'version': 1, 'decisions': decisions}, ensure_ascii=False, indent=1, sort_keys=True)
    _write_private(Path(state), REGISTRY_NAME, payload.encode('utf-8'))
    return entry


def pending(entry, now):
    """Vrai si l'élément reste dans la file malgré l'arbitrage enregistré."""
    if not entry:
        return True
    decision = entry.get('decision')
    if decision in ('mine', 'not_mine', 'keep_decision', 'keep_repo'):
        return False
    if decision == 'later':
        try:
            stamp = dt.datetime.fromisoformat(entry['date'])
        except (KeyError, TypeError, ValueError):
            return True
        return now - stamp >= dt.timedelta(days=LATER_DAYS)
    return True


def theme_key(key):
    return 'theme:' + key


def confirmed_ids(decisions):
    """Éléments couverts par un thème confirmé : seuls les ids enregistrés.

    Un nouvel énoncé du même thème rouvre donc le thème (aucun arbitrage
    silencieux)."""
    result = set()
    for name, entry in decisions.items():
        if name.startswith('theme:') and isinstance(entry, dict) and entry.get('decision') == 'confirm_theme':
            result.update(value for value in entry.get('ids') or [] if isinstance(value, str))
    return result


def _open(item, decisions, confirmed, now):
    return item['classe'] != 'sourcé' and item['id'] not in confirmed and pending(decisions.get(item['id']), now)


def _sorted(rows):
    # Date inconnue (ligne non committée) : la plus récente, donc en fin de file.
    rows.sort(key=lambda row: (row['date_commit'] or '9999-99-99', row['fichier'], row['ligne']))
    return rows


def queue(items, decisions, now=None, scope='queue', operator=None):
    """File « À trancher » : du plus ancien au plus récent.

    - « vous_depot » : énoncé non sourcé qui contredit une décision de
      l'opérateur (`operator` : id → décision publique) ;
    - « sans_source » : scope='queue' (UI) garde les seules instructions
      d'agents, les énoncés de politique allant aux thèmes ; scope='all'
      garde tout, invariants techniques compris."""
    if scope not in SCOPES:
        raise ValueError('Portée attendue : queue ou all.')
    now = now or dt.datetime.now(dt.timezone.utc)
    operator = operator or {}
    confirmed = confirmed_ids(decisions)
    rows = []
    for item in items:
        if not _open(item, decisions, confirmed, now):
            continue
        if item.get('contredit'):
            rows.append(dict(item, type='vous_depot',
                             decisions=[operator[name] for name in item['contredit'] if name in operator]))
        elif scope == 'all' or item['perimetre'] == 'instructions':
            rows.append(dict(item, type='sans_source'))
    return _sorted(rows)


def themes(items, decisions, now=None):
    """Énoncés de politique sans source ni contradiction, regroupés par thème.

    Un thème confirmé sort de la liste ; il revient avec ses seuls nouveaux
    énoncés."""
    now = now or dt.datetime.now(dt.timezone.utc)
    confirmed = confirmed_ids(decisions)
    groups = {}
    for item in items:
        if item['perimetre'] != 'politique' or item.get('contredit') or not _open(item, decisions, confirmed, now):
            continue
        groups.setdefault(item.get('theme') or 'other', []).append(dict(item, type='sans_source'))
    return [{'id': key, 'label': label, 'count': len(groups[key]), 'items': _sorted(groups[key])}
            for key, label, _ in THEMES if groups.get(key)]


# ---------------------------------------------------------------- correctif

def contradiction_marker(operator_decisions):
    """Marque « Garder ma décision » : elle source la ligne (même id après
    application) et signale le passage à corriger."""
    parts = []
    for decision in operator_decisions:
        date = decision.get('date')
        stamp = dt.date.fromisoformat(date).strftime('%d/%m/%Y') if date else None
        where = '#{}'.format(decision['issue']) if decision.get('issue') else decision.get('source')
        parts.append(', '.join(value for value in (decision['id'], stamp, where) if value))
    return '(décision opérateur {} : ce passage la contredit, à corriger)'.format(' ; '.join(parts))


def theme_marker(label, today):
    return '(décision opérateur {:%d/%m/%Y}, principe confirmé : {})'.format(today, label)


def _append_marker(line, marker):
    body = line.rstrip()
    trailing = line[len(body):]
    if body.endswith('|') and body.count('|') >= 2:
        cell = body[:-1].rstrip()
        return cell + ' ' + marker + ' |' + trailing
    return body + ' ' + marker + trailing


def marked_line(line, decision, today, marker=None):
    """Ligne annotée par l'arbitrage. « mine » et « not_mine » ajoutent une
    marque en fin de ligne, en remplaçant un « (choix d'agent, à valider) »
    existant : l'édition reste locale, réversible, et ne casse ni liste ni
    tableau (retirer la phrase pourrait le faire). Une marque explicite
    (`marker`) sert aux contradictions et aux thèmes."""
    if marker is None and decision == 'mine':
        marker = '(décision opérateur {:%d/%m/%Y})'.format(today)
    elif marker is None:
        marker = "(choix d'agent, rejeté par l'opérateur {:%d/%m})".format(today)
    if AGENT_CHOICE.search(line):
        return AGENT_CHOICE.sub(lambda _match: marker, line, count=1)
    return _append_marker(line, marker)


def lines_diff(top, relative, changes):
    """Diff unifié d'un fichier : `changes` = {numéro de ligne: marque}."""
    path = Path(top) / relative
    original = path.read_text(encoding='utf-8')
    lines = original.splitlines(keepends=True)
    changed = list(lines)
    for number, marker in sorted(changes.items()):
        index = number - 1
        if index < 0 or index >= len(lines):
            continue
        line = lines[index]
        ending = line[len(line.rstrip('\r\n')):]
        changed[index] = marked_line(line.rstrip('\r\n'), None, None, marker) + ending
    return ''.join(difflib.unified_diff(lines, changed, 'a/' + relative, 'b/' + relative))


def proposed_diff(top, item, decision, today=None, operator_decisions=None):
    """Diff unifié du correctif ; jamais appliqué par Reprise.

    `keep_decision` annote la ligne qui contredit la décision ; `keep_repo`
    et `later` n'en produisent aucun."""
    today = today or dt.date.today()
    if decision == 'keep_decision':
        if not operator_decisions:
            return ''
        return lines_diff(top, item['fichier'], {item['ligne']: contradiction_marker(operator_decisions)})
    if decision not in ('mine', 'not_mine'):
        return ''
    path = Path(top) / item['fichier']
    original = path.read_text(encoding='utf-8')
    lines = original.splitlines(keepends=True)
    index = item['ligne'] - 1
    if index < 0 or index >= len(lines):
        return ''
    line = lines[index]
    ending = line[len(line.rstrip('\r\n')):]
    changed = list(lines)
    changed[index] = marked_line(line.rstrip('\r\n'), decision, today) + ending
    return ''.join(difflib.unified_diff(lines, changed, 'a/' + item['fichier'], 'b/' + item['fichier']))


def theme_diff(top, rows, label, today):
    """UN diff pour tout un thème : la source est ajoutée à chacune de ses lignes."""
    marker = theme_marker(label, today)
    per_file = {}
    for row in rows:
        per_file.setdefault(row['fichier'], {})[row['ligne']] = marker
    return ''.join(lines_diff(top, relative, per_file[relative]) for relative in sorted(per_file))


# ---------------------------------------------------------------- CLI

def counts(items):
    result = {name: 0 for name in CLASSES}
    for item in items:
        result[item['classe']] += 1
    return result


def default_paths(root, state):
    """Dépôt du code Reprise (développement), sinon dépôts sources des projets enregistrés."""
    try:
        return [str(repository(Path(root).parent)[0])]
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    paths = []
    if state is not None and (Path(state) / 'projects.sqlite').exists():
        try:
            from project_registry import ProjectRegistry
            with ProjectRegistry(state, read_only=True) as registry:
                paths = [row['source_repository'] for row in registry.list()]
        except Exception:  # Registre illisible : aucun dépôt, signalé plus bas.
            paths = []
    return list(dict.fromkeys(paths))


def audit(paths, state, now=None, scope='queue'):
    items, repositories, errors, operator = [], [], [], {}
    for path in paths:
        try:
            top, found = scan(path)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            errors.append(str(error))
            continue
        repositories.append(str(top))
        for decision in load_operator_decisions(top):
            operator.setdefault(decision['id'], public_decision(decision))
        for item in found:
            item['depot'] = str(top)
        items.extend(found)
    decisions = load_decisions(state)
    rows = queue(items, decisions, now, scope, operator)
    groups = themes(items, decisions, now)
    contradictions = sum(1 for row in rows if row['type'] == 'vous_depot')
    instructions = sum(1 for row in rows if row['type'] == 'sans_source' and row['perimetre'] == 'instructions')
    # « À trancher » (UI) : instructions + contradictions + 1 par thème non confirmé.
    return {'status': 'ok' if repositories else 'no_repository', 'repositories': repositories, 'scope': scope,
            'errors': errors, 'counts': counts(items), 'total': len(items),
            'queue_count': len(rows), 'queue': rows, 'themes': groups,
            'contradiction_count': contradictions, 'operator_decisions': len(operator),
            'to_decide_count': instructions + contradictions + len(groups), 'items': items}


def decide(paths, state, identifier, decision, note=None, today=None, now=None):
    if state is None:
        return {'status': 'state_unavailable', 'message': 'État Reprise indisponible : arbitrage non enregistré.'}
    if decision not in ITEM_DECISIONS:
        return {'status': 'invalid_request',
                'message': 'Décision attendue : mine, not_mine, later, keep_decision ou keep_repo.'}
    for path in paths:
        try:
            top, found = scan(path)
        except (ValueError, OSError, subprocess.SubprocessError):
            continue
        for item in found:
            if item['id'] == identifier:
                operator = [public_decision(entry) for entry in load_operator_decisions(top)
                            if entry['id'] in (item.get('contredit') or [])]
                if decision in ('keep_decision', 'keep_repo') and not operator:
                    return {'status': 'invalid_request', 'id': identifier,
                            'message': 'Ce passage ne contredit aucune décision enregistrée.'}
                if decision == 'keep_repo' and not note:
                    # La décision reste ; l'écart est noté dans le registre.
                    note = 'Écart conservé avec ' + ', '.join(entry['id'] for entry in operator)
                entry = record_decision(state, identifier, decision, item, note, now)
                return {'status': 'ok', 'id': identifier, 'decision': decision, 'recorded_at': entry['date'],
                        'fichier': item['fichier'], 'ligne': item['ligne'], 'depot': str(top),
                        'diff': proposed_diff(top, item, decision, today, operator)}
    return {'status': 'not_found', 'id': identifier, 'message': 'Élément introuvable : le passage a changé depuis la lecture.'}


def record_theme(state, key, ids, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    decisions = load_decisions(state)
    previous = decisions.get(theme_key(key)) or {}
    known = [value for value in previous.get('ids') or [] if isinstance(value, str)]
    entry = {'decision': 'confirm_theme', 'date': now.isoformat(timespec='seconds'),
             'theme': THEME_LABELS[key], 'ids': sorted(set(known) | set(ids))}
    decisions[theme_key(key)] = entry
    payload = json.dumps({'version': 1, 'decisions': decisions}, ensure_ascii=False, indent=1, sort_keys=True)
    _write_private(Path(state), REGISTRY_NAME, payload.encode('utf-8'))
    return entry


def decide_theme(paths, state, key, today=None, now=None):
    """« Je confirme ces principes » : un arbitrage pour tout le thème et UN diff."""
    if state is None:
        return {'status': 'state_unavailable', 'message': 'État Reprise indisponible : arbitrage non enregistré.'}
    if key not in THEME_LABELS:
        return {'status': 'invalid_request', 'message': 'Thème inconnu : ' + str(key)}
    today = today or dt.date.today()
    result = audit(paths, state, now)
    group = next((entry for entry in result['themes'] if entry['id'] == key), None)
    if group is None:
        return {'status': 'not_found', 'theme': key, 'message': 'Rien à confirmer dans ce thème.'}
    entry = record_theme(state, key, [row['id'] for row in group['items']], now)
    by_repository = {}
    for row in group['items']:
        by_repository.setdefault(row['depot'], []).append(row)
    diff = ''.join(theme_diff(top, rows, group['label'], today) for top, rows in sorted(by_repository.items()))
    return {'status': 'ok', 'theme': key, 'label': group['label'], 'count': group['count'],
            'recorded_at': entry['date'], 'diff': diff}


def _slug(value, limit=32):
    cleaned = re.sub(r'[^a-z0-9]+', '-', (value or '').lower()).strip('-')
    return (cleaned[:limit].rstrip('-') or 'enonce')


def _find_item(paths, identifier):
    for path in paths:
        try:
            top, found = scan(path)
        except (ValueError, OSError, subprocess.SubprocessError):
            continue
        item = next((entry for entry in found if entry['id'] == identifier), None)
        if item is not None:
            return top, item
    return None, None


def _git_output(top, args, input_text=None):
    return subprocess.run(
        ['git', '-C', str(top), *args],
        input=input_text, text=True, capture_output=True, timeout=60,
    )


def submit_diff(paths, state, identifier, decision, note=None, base='dev',
                confirm_fn=None, pull_fn=None, today=None, now=None):
    """#597 : applique le diff de provenance dans un worktree dédié, pousse la branche et ouvre la PR.

    Garde-fous :
    - aucune écriture Git ni distante sans confirmation de présence (#438, empreinte sha256 du diff) ;
    - `git apply --check` sur un worktree propre avant d'appliquer ;
    - aucune fusion automatique (la revue/CI ou #596 restent requises).
    """
    if state is None:
        return {'status': 'state_unavailable', 'message': 'État Reprise indisponible : soumission annulée.'}
    if decision not in ITEM_DECISIONS:
        return {'status': 'invalid_request',
                'message': 'Décision attendue : mine, not_mine, later, keep_decision ou keep_repo.'}
    top, item = _find_item(paths, identifier)
    if item is None:
        return {'status': 'not_found', 'id': identifier, 'message': 'Élément introuvable : le passage a changé depuis la lecture.'}
    today = today or dt.date.today()
    now = now or dt.datetime.now(dt.timezone.utc)
    operator = load_operator_decisions(top)
    diff = proposed_diff(top, item, decision, today, operator)
    if not diff:
        return {'status': 'no_diff', 'id': identifier, 'message': 'Aucun diff à soumettre pour cette décision.'}
    diff_sha = hashlib.sha256(diff.encode('utf-8')).hexdigest()
    snippet = re.sub(r'\s+', ' ', item.get('texte') or '').strip()
    short_snippet = (snippet[:60] + '…') if len(snippet) > 60 else snippet
    reason = 'Soumettre provenance %s (%s)' % (decision, identifier[:8])
    if confirm_fn is None:
        import operator_presence
        confirm_fn = operator_presence.confirm
    try:
        confirm_fn(diff_sha, reason)
    except Exception as err:
        return {'status': 'presence_refused', 'code': getattr(err, 'code', 'refused'),
                'message': str(err), 'diff_sha256': diff_sha}
    branch = 'lead/provenance-%s-%s' % (_slug(identifier[:8], 8), _slug(Path(item['fichier']).stem, 24))
    start_ref = 'origin/' + base
    if _git_output(top, ['rev-parse', '--verify', start_ref]).returncode != 0:
        start_ref = base
    if _git_output(top, ['rev-parse', '--verify', start_ref]).returncode != 0:
        return {'status': 'base_missing', 'base': base, 'message': 'Branche de base introuvable : ' + base}
    commit_msg = 'docs: provenance %s (%s) sur "%s"' % (decision, today.isoformat(), short_snippet)
    wt = tempfile.mkdtemp(prefix='reprise-provenance-')
    branch_created = False
    try:
        shutil.rmtree(wt, ignore_errors=True)
        add = _git_output(top, ['worktree', 'add', '-b', branch, wt, start_ref])
        if add.returncode != 0:
            return {'status': 'worktree_failed', 'message': (add.stderr or add.stdout).strip()[:300]}
        branch_created = True
        chk = _git_output(wt, ['apply', '--check', '-'], input_text=diff)
        if chk.returncode != 0:
            return {'status': 'apply_failed', 'message': (chk.stderr or chk.stdout).strip()[:300],
                    'diff_sha256': diff_sha}
        app = _git_output(wt, ['apply', '-'], input_text=diff)
        if app.returncode != 0:
            return {'status': 'apply_failed', 'message': (app.stderr or app.stdout).strip()[:300],
                    'diff_sha256': diff_sha}
        _git_output(wt, ['add', '-A'])
        cm = _git_output(wt, ['commit', '-m', commit_msg])
        if cm.returncode != 0:
            return {'status': 'commit_failed', 'message': (cm.stderr or cm.stdout).strip()[:300],
                    'diff_sha256': diff_sha}
        sha = _git_output(wt, ['rev-parse', 'HEAD']).stdout.strip()
        push = _git_output(wt, ['push', '-u', 'origin', branch])
        if push.returncode != 0:
            return {'status': 'push_failed', 'branch': branch, 'commit': sha,
                    'message': (push.stderr or push.stdout).strip()[:300], 'diff_sha256': diff_sha}
    finally:
        _git_output(top, ['worktree', 'remove', '--force', wt])
        if branch_created and os.path.exists(wt):
            shutil.rmtree(wt, ignore_errors=True)
    record_decision(state, identifier, decision, item, note, now)
    pr_body = (
        'Arbitrage de provenance **%s** (%s) sur `%s:%d`.\n\n'
        '> %s\n\nEmpreinte diff sha256 : `%s`\n'
    ) % (decision, today.isoformat(), item['fichier'], item['ligne'], short_snippet, diff_sha)
    if pull_fn is None:
        return {
            'status': 'pushed_no_pr', 'branch': branch, 'commit': sha, 'base': base,
            'title': commit_msg, 'body': pr_body, 'diff_sha256': diff_sha,
            'message': 'Branche poussée ; ouvrir la PR via reprise_gh (aucun acteur gh configuré dans ce contexte).',
        }
    try:
        pr = pull_fn(branch, base, commit_msg, pr_body)
    except Exception as err:
        return {'status': 'pr_failed', 'branch': branch, 'commit': sha,
                'message': str(err)[:300], 'diff_sha256': diff_sha}
    pr_url = pr.get('html_url') or pr.get('url') if isinstance(pr, dict) else str(pr)
    return {'status': 'ok', 'branch': branch, 'commit': sha, 'base': base,
            'pr_url': pr_url, 'diff_sha256': diff_sha}


def text_report(result):
    lines = ['Énoncés normatifs : {}'.format(result['total'])]
    for name, value in result['counts'].items():
        lines.append('  {} : {}'.format(name, value))
    lines.append('À trancher ({}) : {}'.format(result.get('scope', 'queue'), result['queue_count']))
    for row in result['queue']:
        kind = 'contredit ' + ', '.join(row['contredit']) if row['type'] == 'vous_depot' else row['classe']
        lines.append('- {}:{} [{}] {} · {}'.format(row['fichier'], row['ligne'], kind,
                                                  row['date_commit'] or 'non committé', row['texte']))
    for group in result.get('themes', []):
        lines.append('Thème « {} » ({}) : {}'.format(group['label'], group['id'], group['count']))
    for error in result['errors']:
        lines.append('Erreur : ' + error)
    return '\n'.join(lines)


def main(root, state, argv):
    """reprise doc-provenance [--json] [--scope queue|all] [--path P] [P]
    reprise doc-provenance-decide --id ID --decision mine|not_mine|later|keep_decision|keep_repo [--note N] [--path P]
    reprise doc-provenance-decide --theme KEY --decision confirm_theme [--path P]
    reprise doc-provenance-submit --id ID --decision mine|not_mine|keep_decision [--base dev] [--note N] [--path P]"""
    command, rest = argv[0], argv[1:]
    parser = argparse.ArgumentParser(prog='reprise ' + command)
    parser.add_argument('--path', action='append', help='dépôt ou sous-chemin à lire (répétable)')
    if command == 'doc-provenance':
        parser.description = ("Audit de provenance des énoncés normatifs des .md suivis par Git. "
                              "« items » et « counts » couvrent toujours tout l'audit.")
        parser.add_argument('positional', nargs='?', metavar='P', help='dépôt ou sous-chemin (comme --path)')
        parser.add_argument('--json', action='store_true')
        parser.add_argument('--scope', choices=SCOPES, default='queue', help=(
            "file « À trancher » : queue (défaut, UI) = AGENTS.md, AGENTS*.md et *.template.md entiers, "
            "les contradictions avec docs/decisions/OPERATOR-DECISIONS.md, "
            "et ailleurs les seuls énoncés de politique, regroupés en thèmes (facturation, payant, repli, auto, routage, quota, "
            "confidentialité, PCC, Siri, distant, merge, main, push, commit, sandbox, secret) ; "
            "all = aussi les invariants techniques"))
    elif command == 'doc-provenance-submit':
        parser.add_argument('--id', required=True)
        parser.add_argument('--decision', required=True)
        parser.add_argument('--base', default='dev')
        parser.add_argument('--note')
    else:
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument('--id')
        target.add_argument('--theme', choices=sorted(THEME_LABELS))
        parser.add_argument('--decision', required=True)
        parser.add_argument('--note')
    args = parser.parse_args(rest)
    paths = (args.path or []) + ([args.positional] if getattr(args, 'positional', None) else [])
    paths = paths or default_paths(root, state)
    if command == 'doc-provenance':
        result = audit(paths, state, scope=args.scope)
        print(json.dumps(result, ensure_ascii=False) if args.json else text_report(result))
        return 0
    if command == 'doc-provenance-submit':
        result = submit_diff(paths, state, args.id, args.decision, args.note, base=args.base)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get('status') in ('ok', 'pushed_no_pr') else 1
    if args.theme:
        if args.decision != 'confirm_theme':
            result = {'status': 'invalid_request', 'message': 'Décision attendue pour un thème : confirm_theme.'}
        else:
            result = decide_theme(paths, state, args.theme)
    else:
        result = decide(paths, state, args.id, args.decision, args.note)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    # python3 reprise/doc_provenance.py [--json] [--scope queue|all] [P] : même sortie que la CLI.
    import sys
    _root = Path(__file__).resolve().parent
    try:
        from app_paths import state_directory
        _state = state_directory(_root)
    except Exception:  # État absent ou bloqué : audit sans arbitrages.
        _state = None
    _argv = sys.argv[1:]
    if _argv[:1] == ['decide']:
        sys.exit(main(_root, _state, ['doc-provenance-decide', *_argv[1:]]))
    if _argv[:1] == ['submit']:
        sys.exit(main(_root, _state, ['doc-provenance-submit', *_argv[1:]]))
    sys.exit(main(_root, _state, ['doc-provenance', *_argv]))
