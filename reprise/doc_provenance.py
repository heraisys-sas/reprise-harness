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
import tempfile

CLASSES = ('sourcé', 'non sourcé', "choix d'agent")
DECISIONS = ('mine', 'not_mine', 'later')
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


def excluded(relative):
    """Archive, résultats d'expériences, CHANGELOG et fixtures restent hors audit."""
    parts = relative.split('/')
    name = parts[-1]
    if parts[0] == 'archive' or 'archive' in parts[:-1]:
        return True
    if name.upper().startswith('CHANGELOG'):
        return True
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


def item_id(relative, normalized, ordinal):
    digest = hashlib.sha256('\0'.join((relative, normalized, str(ordinal))).encode('utf-8'))
    return digest.hexdigest()[:16]


def scan_text(relative, content):
    """Énoncés normatifs d'un fichier : liste de dicts sans date."""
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
        items.append({'fichier': relative, 'ligne': number, 'texte': shown,
                      'classe': classify(text), 'perimetre': perimeter(relative, line), 'date_commit': None,
                      'id': item_id(relative, normalized, ordinal)})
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
    for relative in tracked_markdown(top, prefix):
        try:
            content = (top / relative).read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError):
            continue
        found = scan_text(relative, content)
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
    if decision in ('mine', 'not_mine'):
        return False
    if decision == 'later':
        try:
            stamp = dt.datetime.fromisoformat(entry['date'])
        except (KeyError, TypeError, ValueError):
            return True
        return now - stamp >= dt.timedelta(days=LATER_DAYS)
    return True


def queue(items, decisions, now=None, scope='queue'):
    """File « Sans source » : non sourcé et choix d'agent, du plus ancien au plus récent.

    scope='queue' (UI) garde les instructions d'agents et les énoncés de
    politique ; scope='all' garde aussi les invariants techniques."""
    if scope not in SCOPES:
        raise ValueError('Portée attendue : queue ou all.')
    now = now or dt.datetime.now(dt.timezone.utc)
    rows = [dict(item, type='sans_source') for item in items
            if item['classe'] != 'sourcé' and pending(decisions.get(item['id']), now)
            and (scope == 'all' or item['perimetre'] != 'technique')]
    # Date inconnue (ligne non committée) : la plus récente, donc en fin de file.
    rows.sort(key=lambda row: (row['date_commit'] or '9999-99-99', row['fichier'], row['ligne']))
    return rows


# ---------------------------------------------------------------- correctif

def marked_line(line, decision, today):
    """Ligne annotée par l'arbitrage. « mine » et « not_mine » ajoutent une
    marque en fin de ligne, en remplaçant un « (choix d'agent, à valider) »
    existant : l'édition reste locale, réversible, et ne casse ni liste ni
    tableau (retirer la phrase pourrait le faire)."""
    if decision == 'mine':
        marker = '(décision opérateur {:%d/%m/%Y})'.format(today)
    else:
        marker = "(choix d'agent, rejeté par l'opérateur {:%d/%m})".format(today)
    if AGENT_CHOICE.search(line):
        return AGENT_CHOICE.sub(lambda _match: marker, line, count=1)
    body = line.rstrip()
    trailing = line[len(body):]
    if body.endswith('|') and body.count('|') >= 2:
        cell = body[:-1].rstrip()
        return cell + ' ' + marker + ' |' + trailing
    return body + ' ' + marker + trailing


def proposed_diff(top, item, decision, today=None):
    """Diff unifié du correctif ; jamais appliqué par Reprise."""
    if decision not in ('mine', 'not_mine'):
        return ''
    today = today or dt.date.today()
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
            with ProjectRegistry(state) as registry:
                paths = [row['source_repository'] for row in registry.list()]
        except Exception:  # Registre illisible : aucun dépôt, signalé plus bas.
            paths = []
    return list(dict.fromkeys(paths))


def audit(paths, state, now=None, scope='queue'):
    items, repositories, errors = [], [], []
    for path in paths:
        try:
            top, found = scan(path)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            errors.append(str(error))
            continue
        repositories.append(str(top))
        for item in found:
            item['depot'] = str(top)
        items.extend(found)
    decisions = load_decisions(state)
    rows = queue(items, decisions, now, scope)
    return {'status': 'ok' if repositories else 'no_repository', 'repositories': repositories, 'scope': scope,
            'errors': errors, 'counts': counts(items), 'total': len(items),
            'queue_count': len(rows), 'queue': rows, 'items': items}


def decide(paths, state, identifier, decision, note=None, today=None, now=None):
    if state is None:
        return {'status': 'state_unavailable', 'message': 'État Reprise indisponible : arbitrage non enregistré.'}
    if decision not in DECISIONS:
        return {'status': 'invalid_request', 'message': 'Décision attendue : mine, not_mine ou later.'}
    for path in paths:
        try:
            top, found = scan(path)
        except (ValueError, OSError, subprocess.SubprocessError):
            continue
        for item in found:
            if item['id'] == identifier:
                entry = record_decision(state, identifier, decision, item, note, now)
                return {'status': 'ok', 'id': identifier, 'decision': decision, 'recorded_at': entry['date'],
                        'fichier': item['fichier'], 'ligne': item['ligne'], 'depot': str(top),
                        'diff': proposed_diff(top, item, decision, today)}
    return {'status': 'not_found', 'id': identifier, 'message': 'Élément introuvable : le passage a changé depuis la lecture.'}


def text_report(result):
    lines = ['Énoncés normatifs : {}'.format(result['total'])]
    for name, value in result['counts'].items():
        lines.append('  {} : {}'.format(name, value))
    lines.append('À trancher ({}) : {}'.format(result.get('scope', 'queue'), result['queue_count']))
    for row in result['queue']:
        lines.append('- {}:{} [{}] {} · {}'.format(row['fichier'], row['ligne'], row['classe'],
                                                  row['date_commit'] or 'non committé', row['texte']))
    for error in result['errors']:
        lines.append('Erreur : ' + error)
    return '\n'.join(lines)


def main(root, state, argv):
    """reprise doc-provenance [--json] [--scope queue|all] [--path P] [P]
    reprise doc-provenance-decide --id ID --decision mine|not_mine|later [--note N] [--path P]"""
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
            "et ailleurs les seuls énoncés de politique (facturation, payant, repli, auto, routage, quota, "
            "confidentialité, PCC, Siri, distant, merge, main, push, commit, sandbox, secret) ; "
            "all = aussi les invariants techniques"))
    else:
        parser.add_argument('--id', required=True)
        parser.add_argument('--decision', required=True)
        parser.add_argument('--note')
    args = parser.parse_args(rest)
    paths = (args.path or []) + ([args.positional] if getattr(args, 'positional', None) else [])
    paths = paths or default_paths(root, state)
    if command == 'doc-provenance':
        result = audit(paths, state, scope=args.scope)
        print(json.dumps(result, ensure_ascii=False) if args.json else text_report(result))
        return 0
    print(json.dumps(decide(paths, state, args.id, args.decision, args.note), ensure_ascii=False))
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
    sys.exit(main(_root, _state, ['doc-provenance', *_argv]))
