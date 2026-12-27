"""Profil DSH « reprise-dsh » initialisé par Reprise (#380) : plan → apply → verify.

Route Reprise → DSH (dsh_expert). Reprise prépare le profil dédié reprise-dsh
(décision opérateur 07/12, #380, arbitrage #320 renversé sur ce seul point) :

- create-profile : seulement si le dossier du profil est ABSENT (le lanceur
  « dsh --from-default-profile headless » remplace un profil existant) ;
- write-llm-pi-ai / update-llm-pi-ai : seul le bloc de premier niveau
  « - id: llm-pi-ai » du patch du profil est écrit ou remplacé (sauvegarde
  .bak-<horodatage> 0600 avant remplacement) ;
- retire-tool-executor-ptc : retire, avec la même sauvegarde, la seule entrée exacte
  « tool-executor » que DSH 0.3 ne connaît plus (#570) ; le mode PTC est désormais porté
  par l'overlay de dsh_expert. Le reste du patch n'est jamais modifié.

Le bloc vient du profil desktop, extrait TEXTUELLEMENT (jamais de parseur YAML
générique : le YAML de DSH évalue les tags !!js) puis filtré par une liste
blanche par chemin. Toute construction non comprise est refusée (fail-closed).
Providers copiés : morph, asi-cloud, xiaomi, xiaomi-token-plan-ams,
reprise-checkpoint ; openai-codex exclu (décision opérateur 07/12, #380 ;
exclusion v1 : choix d'agent, à valider).

Le plan relu vaut consentement : apply recalcule le plan sous verrou et exige
l'égalité exacte. Aucun nettoyage à l'aveugle : un échec après création donne
« blocked ». verify est en lecture seule (aucun verrou, aucun dossier créé).
"""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse

import dsh_expert
import secret_patterns
from app_paths import state_location

FORMAT = 1
PROFILE = dsh_expert.DEFAULT_PROFILE
SOURCE_PROFILE = 'desktop'
PATCH_NAME = 'cordis.patch.yml'
HEADER = '- id: llm-pi-ai'
TOP_ENTRY = '- id:'
LAUNCH_TIMEOUT = 60
LOCK_DIR = 'dsh-profile'
KEPT_PROVIDERS = ('morph', 'asi-cloud', 'xiaomi', 'xiaomi-token-plan-ams', 'reprise-checkpoint')
EXCLUDED_PROVIDERS = ('openai-codex',)
# Ancienne activation du mode PTC (DSH 0.2), ignorée par DSH 0.3 : retirée si elle est intacte.
OBSOLETE_PTC = ("- id: tool-executor\n  replace:\n    id: tool-executor-ptc\n"
                "    name: '@deepseek-ai/dsh-tool-executor-ptc'\n")
RETIRE = 'retire-tool-executor-ptc'
STALE = 'Plan périmé ; refaire le plan.'
# Premier caractère interdit d'un scalaire simple : tag, ancre, alias, bloc, flux…
SCALAR_INDICATORS = '!&*|>{[%@\x60,?#:-'

# Liste blanche par chemin. dict = mapping (clés admises), list = séquence dont
# l'élément suit le schéma donné, str = type de scalaire.
_SCALAR, _INT, _URL, _ENV, _INPUT, _ID = 'scalar', 'int', 'url', 'env', 'input', 'entry-id'
_MODEL = {'id': _SCALAR, 'name': _SCALAR, 'contextWindow': _SCALAR, 'maxTokens': _SCALAR,
          'streamIdleTimeoutMs': _INT, 'input': [_INPUT],
          'reasoningEfforts': {k: _SCALAR for k in ('off', 'low', 'medium', 'high', 'xhigh', 'max')}}
_PROVIDER = {'displayName': _SCALAR, 'api': _SCALAR, 'baseURL': _URL, 'apiKeyEnv': _ENV,
             'models': [_MODEL],
             'retryPolicy': {'mode': _SCALAR, 'maxRetries': _SCALAR,
                             'backoff': {'initialDelayMs': _SCALAR, 'maxDelayMs': _SCALAR,
                                         'jitterRatio': _SCALAR}},
             'compat': {k: _SCALAR for k in ('supportsUsageInStreaming', 'supportsStore',
                                             'supportsReasoningEffort', 'supportsDeveloperRole')},
             'reasoning': _SCALAR}
_PROVIDERS = {name: _PROVIDER for name in KEPT_PROVIDERS + EXCLUDED_PROVIDERS}
SCHEMA = {'id': _ID, 'config': {'providers': _PROVIDERS}}

KEY = re.compile(r'([A-Za-z][A-Za-z0-9_-]*):(?: (.*))?')
INT = re.compile(r'[0-9]+')
ENV_NAME = re.compile(r'[A-Z][A-Z0-9_]+')
URL = re.compile(r'https?://[^\s"\'#]+')
INPUTS = ('text', 'image')  # Valeurs de models[].input (choix d'agent, à valider).
FORBIDDEN_KEYS = ('apikey', 'authorization', 'headers', 'token', 'secret', 'password')
FORBIDDEN_MARKER = 'REPRISE MANAGED INTEGRATION'


class Refused(ValueError):
    """Refus avant tout effet de bord."""


# --- Extraction et filtrage textuels -----------------------------------------

def _entries(lines):
    """Span (début, fin) de « - id: llm-pi-ai » jusqu'au prochain « - id: » en colonne 0, ou None."""
    spans = []
    for index, line in enumerate(lines):
        if line.rstrip('\r\n').rstrip() == HEADER:
            end = next((j for j in range(index + 1, len(lines)) if lines[j].startswith(TOP_ENTRY)), len(lines))
            spans.append((index, end))
    if len(spans) > 1:
        raise Refused('Plusieurs entrées llm-pi-ai : bloc ambigu, refusé.')
    if not spans:
        return None
    start, end = spans[0]
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1  # Les lignes vides finales n'appartiennent pas au bloc.
    return start, end


def _scalar(value, where):
    if not value:
        raise Refused('Valeur vide non comprise (%s).' % where)
    if '!!' in value or value[0] in SCALAR_INDICATORS:
        raise Refused('Construction YAML refusée (tag, ancre, alias, bloc ou flux) : %s.' % where)
    if value[0] in '"\'':
        quote = value[0]
        if not re.fullmatch(r'%s[^%s\\]*%s' % (quote, quote, quote), value):
            raise Refused('Guillemets non fermés ou échappement non compris : %s.' % where)
        return
    if ': ' in value or ' #' in value or value.endswith(':'):
        raise Refused('Scalaire simple attendu : %s.' % where)


def _tokens(lines):
    tokens = []
    for number, raw in enumerate(lines):
        line = raw.rstrip('\n')
        if '\t' in line or '\r' in line:
            raise Refused('Tabulation ou retour chariot refusé (ligne %d du bloc).' % (number + 1))
        if not line.strip():
            continue
        if FORBIDDEN_MARKER in line:
            raise Refused('Bloc géré Reprise refusé dans llm-pi-ai (cycle DSH → Reprise → DSH).')
        stripped = line.lstrip(' ')
        indent = len(line) - len(stripped)
        if stripped.startswith('#'):
            # Ignorer les commentaires YAML ordinaires (décision opérateur 20/12).
            continue
        item = stripped.startswith('- ')
        body = stripped[2:] if item else stripped
        if item and body.startswith('- '):
            raise Refused('Séquence imbriquée non comprise (ligne %d du bloc).' % (number + 1))
        match = KEY.fullmatch(body.rstrip())
        if match:
            tokens.append({'n': number, 'indent': indent, 'item': item, 'key': match.group(1),
                           'value': (match.group(2) or '').strip() or None})
        elif item:
            tokens.append({'n': number, 'indent': indent, 'item': True, 'key': None, 'value': body.rstrip()})
        else:
            raise Refused('Construction non comprise (ligne %d du bloc).' % (number + 1))
    return tokens


def _parse_mapping(tokens, pos, indent, total):
    """Mapping à l'indentation donnée -> ({clé: (valeur, première ligne, ligne de fin)}, pos)."""
    mapping = {}
    while pos < len(tokens) and tokens[pos]['indent'] == indent and not tokens[pos]['item']:
        token = tokens[pos]
        if token['key'] is None:
            raise Refused('Clé attendue (ligne %d du bloc).' % (token['n'] + 1))
        if token['key'] in mapping:
            raise Refused('Clé dupliquée : %s.' % token['key'])
        pos += 1
        if token['value'] is not None:
            value = token['value']
        else:
            if pos >= len(tokens) or tokens[pos]['indent'] <= indent:
                raise Refused('Valeur vide non comprise : %s.' % token['key'])
            child = tokens[pos]['indent']
            if tokens[pos]['item']:
                value, pos = _parse_sequence(tokens, pos, child, total)
            else:
                value, pos = _parse_mapping(tokens, pos, child, total)
        end = tokens[pos]['n'] if pos < len(tokens) else total
        mapping[token['key']] = (value, token['n'], end)
    if pos < len(tokens) and tokens[pos]['indent'] > indent:
        raise Refused('Indentation non comprise (ligne %d du bloc).' % (tokens[pos]['n'] + 1))
    return mapping, pos


def _parse_sequence(tokens, pos, indent, total):
    sequence = []
    while pos < len(tokens) and tokens[pos]['indent'] == indent and tokens[pos]['item']:
        token = tokens[pos]
        if token['key'] is None:
            sequence.append(token['value'])
            pos += 1
            continue
        tokens[pos] = dict(token, item=False, indent=indent + 2)  # « - k: v » ouvre un mapping à indent+2.
        element, pos = _parse_mapping(tokens, pos, indent + 2, total)
        sequence.append(element)
    if pos < len(tokens) and tokens[pos]['indent'] > indent:
        raise Refused('Indentation non comprise (ligne %d du bloc).' % (tokens[pos]['n'] + 1))
    return sequence, pos


def _validate(node, schema, where, *, allow_unknown_providers=False):
    if isinstance(schema, dict):
        if not isinstance(node, dict):
            raise Refused('Mapping attendu : %s.' % where)
        for key, (value, _, _) in node.items():
            lowered = key.lower()
            if lowered != 'apikeyenv' and any(word == lowered or (word != 'token' and word in lowered)
                                              for word in FORBIDDEN_KEYS):
                raise Refused('Clé interdite (secret possible) : %s.%s.' % (where, key))
            if key not in schema:
                if schema is _PROVIDERS:
                    if allow_unknown_providers:
                        continue
                    raise Refused('Provider non admis : %s.' % key)
                raise Refused('Clé non admise : %s.%s.' % (where, key))
            _validate(value, schema[key], where + '.' + key, allow_unknown_providers=allow_unknown_providers)
    elif isinstance(schema, list):
        if not isinstance(node, list):
            raise Refused('Liste attendue : %s.' % where)
        for index, element in enumerate(node):
            _validate(element, schema[0], '%s[%d]' % (where, index), allow_unknown_providers=allow_unknown_providers)
    else:
        if not isinstance(node, str):
            raise Refused('Valeur scalaire attendue : %s.' % where)
        _scalar(node, where)
        plain = node[1:-1] if node[0] in '"\'' else node
        if (secret_patterns.scan(plain) or any(p.search(plain) for p in secret_patterns.SECRET_PATTERNS)
                or secret_patterns.find_probable(plain) or re.search(r'(?i)\bbearer\s|authorization', plain)):
            raise Refused('Valeur ressemblant à un secret refusée : %s.' % where)
        if schema == _INT and not INT.fullmatch(plain):
            raise Refused('Entier positif ou nul attendu : %s.' % where)
        if schema == _URL and (not URL.fullmatch(plain) or _url_has_credentials(plain)):
            raise Refused('baseURL http(s) requis : %s.' % where)
        if schema == _ENV and not ENV_NAME.fullmatch(plain):
            raise Refused('apiKeyEnv doit être un nom de variable : %s.' % where)
        if schema == _INPUT and plain not in INPUTS:
            raise Refused('Valeur input non admise : %s.' % where)
        if schema == _ID and plain != 'llm-pi-ai':
            raise Refused('Entrée llm-pi-ai attendue.')


def _url_has_credentials(url):
    """baseURL sans identifiants, requête ni fragment : aucun secret porté par l'URL (#380, revue Meta AI)."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return True
    return bool(parts.username or parts.password or parts.query or parts.fragment)


def _parse_block(lines, *, allow_unknown_providers=False):
    """Bloc llm-pi-ai (lignes, en-tête compris) -> mapping de l'entrée, validé."""
    tokens = _tokens(lines)
    if not tokens or tokens[0]['indent'] != 0 or not tokens[0]['item']:
        raise Refused('En-tête llm-pi-ai non compris.')
    sequence, pos = _parse_sequence(tokens, 0, 0, len(lines))
    if pos != len(tokens) or len(sequence) != 1 or not isinstance(sequence[0], dict):
        raise Refused('Bloc llm-pi-ai non compris (une seule entrée de premier niveau attendue).')
    entry = sequence[0]
    _validate(entry, SCHEMA, 'llm-pi-ai', allow_unknown_providers=allow_unknown_providers)
    if 'config' not in entry or 'providers' not in entry['config'][0]:
        raise Refused('llm-pi-ai sans config.providers.')
    return entry


def _normalize(lines):
    return ''.join(line.rstrip('\r\n').rstrip(' ') + '\n' for line in lines)


def expected_block(desktop_text):
    """Texte du desktop -> (bloc filtré déterministe, providers exclus présents, providers gardés)."""
    lines = desktop_text.splitlines(keepends=True)
    span = _entries(lines)
    if span is None:
        raise Refused('Profil desktop sans entrée llm-pi-ai : rien à copier, aucun profil créé.')
    block = lines[span[0]:span[1]]
    entry = _parse_block(block, allow_unknown_providers=True)
    providers = entry['config'][0]['providers'][0]
    drop, excluded = set(), []
    for name in providers:
        if name in EXCLUDED_PROVIDERS or name not in KEPT_PROVIDERS:
            _, first, end = providers[name]
            drop.update(range(first, end))
            excluded.append(name)
    kept = [line for index, line in enumerate(block)
            if index not in drop and not line.lstrip().startswith('#')]
    text = _normalize(kept)
    filtered = _parse_block(text.splitlines(keepends=True))  # Défense : la sortie repasse le filtre strict.
    remaining = filtered['config'][0]['providers'][0]
    if any(name in remaining for name in EXCLUDED_PROVIDERS):
        raise Refused('Provider exclu encore présent après filtrage.')
    return text, excluded, sorted(remaining)


# --- Lecture du profil cible -------------------------------------------------

def _sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode('utf-8')).hexdigest()


def _no_symlink(path, home):
    for candidate in (path, *path.parents):
        if candidate.is_symlink():
            raise Refused('Lien symbolique refusé : %s.' % candidate)
        if candidate == home:
            return
    raise Refused('Chemin hors du dossier DSH : %s.' % path)


def _read(path, home, required=True):
    _no_symlink(path, home)
    if not path.exists():
        if required:
            raise Refused('Fichier absent : %s.' % path)
        return None
    if not path.is_file():
        raise Refused('Fichier régulier requis : %s.' % path)
    try:
        return path.read_bytes().decode('utf-8')
    except UnicodeDecodeError:
        raise Refused('Fichier non UTF-8 : %s.' % path) from None


def paths(home=None):
    home = Path(home).expanduser().absolute() if home else dsh_expert.dsh_home().expanduser().absolute()
    if home.is_symlink():
        raise Refused('Dossier DSH symbolique refusé.')
    profiles = home / 'profiles'
    return {'home': home, 'desktop': profiles / SOURCE_PROFILE / PATCH_NAME,
            'profile': profiles / PROFILE, 'manifest': profiles / PROFILE / 'package.json',
            'patch': profiles / PROFILE / PATCH_NAME}


def _headless(p):
    text = _read(p['manifest'], p['home'], required=False)
    try:
        bundles = json.loads(text)['dsh']['profile']['bundles'] if text is not None else None
    except (ValueError, KeyError, TypeError):
        bundles = None
    return isinstance(bundles, list) and dsh_expert.HEADLESS_BUNDLE in bundles


def _target(p):
    """État du profil cible : (présent, texte du patch ou None, span llm-pi-ai ou None)."""
    _no_symlink(p['profile'], p['home'])
    if not os.path.lexists(p['profile']):
        return False, None, None
    if not p['profile'].is_dir():
        raise Refused('Profil %s : dossier attendu.' % PROFILE)
    if not _headless(p):
        raise Refused('Profil %s présent sans bundle %s (ou package.json illisible) : non géré par '
                      'Reprise, aucune modification ; le supprimer ou le renommer manuellement.'
                      % (PROFILE, dsh_expert.HEADLESS_BUNDLE))
    text = _read(p['patch'], p['home'], required=False)
    span = _entries(text.splitlines(keepends=True)) if text is not None else None
    return True, text, span


def _target_block(text, span):
    return _normalize(text.splitlines(keepends=True)[span[0]:span[1]])


def _obsolete_ptc(text):
    """Position de l'entrée obsolète, seule et complète, ou None (retouchée : laissée en place)."""
    match = re.search(r'(?m)^' + re.escape(OBSOLETE_PTC) + r'(?=- |#|\n|\Z)', text or '')
    return match.span() if match else None


# --- Plan ----------------------------------------------------------------------

def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def fingerprint(public):
    return _sha(_canonical({k: v for k, v in public.items() if k != 'fingerprint'}))


def _program_ok(program):
    try:
        return (isinstance(program, str) and Path(program).is_absolute() and Path(program).is_file()
                and os.access(program, os.X_OK))
    except OSError:
        return False


def plan(home=None, program=None):
    """Sans effet de bord : lectures sous le dossier DSH seulement."""
    p = paths(home)
    program = program or dsh_expert.DEFAULT_PROGRAM
    desktop = _read(p['desktop'], p['home'])
    block, excluded, kept = expected_block(desktop)  # Refus AVANT toute opération : jamais de profil orphelin.
    present, text, span = _target(p)
    if not present:
        if not _program_ok(program):
            raise Refused('Lanceur dsh absolu et exécutable requis pour créer le profil.')
        operations = ['create-profile', 'write-llm-pi-ai']
    elif span is None:
        operations = ['write-llm-pi-ai']
    elif _target_block(text, span) == block:
        operations = []
    else:
        operations = ['update-llm-pi-ai']
    if _obsolete_ptc(text):
        operations.append(RETIRE)
    public = {'format': FORMAT, 'profile': PROFILE, 'dsh_program': str(program), 'dsh_home': str(p['home']),
              'desktop_sha256': _sha(desktop), 'block_sha256': _sha(block),
              'excluded_providers': excluded, 'kept_providers': kept,
              # État figé de la cible : une modification manuelle entre plan et apply rend le plan périmé.
              'target': {'profile_present': present, 'patch_sha256': _sha(text) if text is not None else None},
              'operations': operations, 'changed': bool(operations)}
    public['fingerprint'] = fingerprint(public)
    return public


# --- Apply ---------------------------------------------------------------------

@contextmanager
def locked(state):
    folder = Path(state) / LOCK_DIR
    for candidate in (folder, folder / 'lock'):
        if candidate.is_symlink():
            raise Refused('Lien symbolique refusé : %s.' % candidate)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(folder / 'lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused('Une initialisation du profil DSH est déjà active.') from None
        yield


def _atomic(path, text):
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name + '.', suffix='.tmp')
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, 'wb') as sink:
            descriptor = None
            sink.write(text.encode('utf-8'))
            sink.flush()
            os.fsync(sink.fileno())
        os.replace(temporary, path)
    except BaseException:
        if descriptor is not None:
            os.close(descriptor)
        Path(temporary).unlink(missing_ok=True)
        raise


def _backup(path, data):
    stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
    for suffix in [''] + ['-%d' % n for n in range(1, 100)]:
        target = path.with_name('%s.bak-%s%s' % (path.name, stamp, suffix))
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, 'wb') as sink:
            sink.write(data)
            sink.flush()
            os.fsync(sink.fileno())
        return target
    raise OSError('Aucun nom de sauvegarde libre.')


def _launch(program, home):
    """dsh --profile reprise-dsh --from-default-profile headless --help ; code de sortie."""
    # DSH_HOME = dossier du plan : jamais un autre ~/.dsh que celui relu. L'environnement
    # garde DSH_PERMISSION_MODE=read-only de child_environment : il ne régit que les
    # outils d'un tour d'agent, --help n'en lance aucun (choix d'agent, à valider).
    env = dsh_expert.child_environment() | {'DSH_HOME': str(home)}
    command = [program, '--profile', PROFILE, '--from-default-profile', 'headless', '--help']
    with tempfile.TemporaryDirectory() as neutral:  # cwd neutre : aucune config projet lue (choix d'agent).
        process = subprocess.Popen(command, cwd=neutral, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   start_new_session=True)
        try:
            return process.wait(timeout=LAUNCH_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise TimeoutError('dsh --from-default-profile a dépassé %d s.' % LAUNCH_TIMEOUT) from None
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            process.wait()


def _append_block(p, block, expected_sha=None):
    text = _read(p['patch'], p['home'], required=False)
    if expected_sha is not None and (_sha(text) if text is not None else None) != expected_sha:
        raise ValueError('Patch du profil modifié depuis le plan ; aucune écriture, refaire le plan.')
    if text is None:
        _atomic(p['patch'], block)
        return
    meaningful = [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith('#')]
    if [line.strip() for line in meaningful] == ['[]']:
        # Patch créé par dsh --from-default-profile headless : liste vide « [] » sous
        # des commentaires (constaté le 07/12 sur le Mac opérateur, #380). Les commentaires
        # sont gardés, « [] » est remplacé par le bloc (liste à un élément).
        kept = ''.join(line for line in text.splitlines(keepends=True) if line.strip() != '[]')
        _atomic(p['patch'], kept + ('' if not kept or kept.endswith('\n') else '\n') + block)
        return
    if meaningful and not meaningful[0].startswith('- '):
        raise ValueError('Patch du profil hors du format liste « - id: » ; ajout refusé.')
    if _entries(text.splitlines(keepends=True)) is not None:
        raise ValueError('llm-pi-ai déjà présent dans le patch du profil.')
    _atomic(p['patch'], text + ('' if not text or text.endswith('\n') else '\n') + block)


def _replace_block(p, block, expected_sha):
    text = _read(p['patch'], p['home'])
    if _sha(text) != expected_sha:
        raise ValueError('Patch du profil modifié depuis le plan ; aucune écriture, refaire le plan.')
    lines = text.splitlines(keepends=True)
    span = _entries(lines)
    if span is None:
        raise ValueError('Bloc llm-pi-ai disparu du patch du profil ; aucune écriture, refaire le plan.')
    start, end = span
    backup = _backup(p['patch'], text.encode('utf-8'))
    _atomic(p['patch'], ''.join(lines[:start]) + block + ''.join(lines[end:]))
    return backup


def _retire_ptc(p, expected_sha=None):
    text = _read(p['patch'], p['home'])
    if expected_sha is not None and _sha(text) != expected_sha:
        raise ValueError('Patch du profil modifié depuis le plan ; aucune écriture, refaire le plan.')
    span = _obsolete_ptc(text)
    if span is None:
        raise ValueError('Entrée tool-executor disparue du patch du profil ; aucune écriture, refaire le plan.')
    backup = _backup(p['patch'], text.encode('utf-8'))
    _atomic(p['patch'], text[:span[0]] + text[span[1]:])
    return backup


def apply(public, root=None, state=None, home=None, program=None):
    """home/program viennent de l'appelant (défauts : $DSH_HOME ou ~/.dsh, DeepSeek Harness.app),
    jamais du seul plan : un plan forgé ne peut ni lancer un autre programme ni viser un autre
    dossier (l'empreinte n'est qu'un sha256 sans secret ; #380, revue Meta AI)."""
    if not isinstance(public, dict) or public.get('format') != FORMAT or public.get('profile') != PROFILE:
        raise Refused('Plan incompatible.')
    if public.get('dsh_home') != str(paths(home)['home']):
        raise Refused('Dossier DSH du plan différent de celui de cette commande (--dsh-home).')
    if public.get('dsh_program') != str(program or dsh_expert.DEFAULT_PROGRAM):
        raise Refused('Lanceur dsh du plan différent de celui de cette commande (--dsh-program).')
    if fingerprint(public) != public.get('fingerprint'):
        raise Refused('Plan modifié (empreinte invalide) ; refaire le plan.')
    state = Path(state) if state else state_location(root or Path(__file__).resolve().parent)
    with locked(state):
        try:
            current = plan(public['dsh_home'], public['dsh_program'])
        except Refused as error:
            raise Refused('%s %s' % (STALE, error)) from None
        if current != public:
            raise Refused(STALE)
        p = paths(public['dsh_home'])
        operations = public['operations']
        if not operations:
            return {'status': 'completed', 'operations': [], 'changed': False, 'verify': verify(p['home'])}
        block = expected_block(_read(p['desktop'], p['home']))[0]
        if _sha(block) != public['block_sha256']:
            raise Refused(STALE)
        if 'create-profile' in operations and os.path.lexists(p['profile']):
            raise Refused(STALE + ' Le profil est apparu ; aucune exécution de dsh.')
        done, backup = [], None
        try:
            for operation in operations:
                done.append(operation)
                if operation == 'create-profile':
                    code = _launch(public['dsh_program'], p['home'])
                    if code != 0:
                        raise ValueError('dsh --from-default-profile a échoué (code %s).' % code)
                    _no_symlink(p['profile'], p['home'])
                    if not p['profile'].is_dir() or not _headless(p):
                        raise ValueError('Profil créé sans package.json ni bundle %s.' % dsh_expert.HEADLESS_BUNDLE)
                elif operation == 'write-llm-pi-ai':
                    _append_block(p, block, None if 'create-profile' in operations
                                  else public['target']['patch_sha256'])
                elif operation == 'update-llm-pi-ai':
                    backup = _replace_block(p, block, public['target']['patch_sha256'])
                elif operation == RETIRE:
                    first = _retire_ptc(p, public['target']['patch_sha256'] if operations == [RETIRE] else None)
                    backup = backup or first  # La première sauvegarde porte l'état d'avant l'apply.
                else:
                    raise ValueError('Opération inconnue : %s.' % operation)
        except (OSError, ValueError, TimeoutError, subprocess.SubprocessError) as error:
            # Aucun nettoyage à l'aveugle : ce qui a été créé reste en place.
            return {'status': 'blocked', 'operations': operations, 'attempted': done, 'changed': True,
                    'reason': str(error) or type(error).__name__,
                    'backup': str(backup) if backup else None, 'verify': verify(p['home'])}
        result = verify(p['home'])
        return {'status': 'applied' if result['ok'] else 'blocked', 'operations': operations, 'changed': True,
                'backup': str(backup) if backup else None, 'verify': result}


# --- Verify (lecture seule) ------------------------------------------------------

def verify(home=None):
    """Lecture seule : aucun verrou, aucun dossier créé, aucun lancement."""
    action = dsh_expert.PROFILE_ACTION
    base = {'profile': PROFILE, 'ok': False}
    try:
        p = paths(home)
        try:
            block = expected_block(_read(p['desktop'], p['home']))[0]
            desktop_error = None
        except Refused as error:
            block, desktop_error = None, str(error)
        _no_symlink(p['profile'], p['home'])
        if not os.path.lexists(p['profile']):
            reason = 'Profil %s absent.' % PROFILE + (' ' + desktop_error if desktop_error else '')
            return base | {'status': 'absent', 'reason': reason, 'next_action': None if desktop_error else action}
        try:
            _, text, span = _target(p)
        except Refused as error:
            return base | {'status': 'not-headless', 'reason': str(error), 'next_action': None}
        if desktop_error:
            return base | {'status': 'refused', 'reason': desktop_error, 'next_action': None}
        if span is None:
            return base | {'status': 'missing-block', 'reason': 'Profil %s sans entrée llm-pi-ai.' % PROFILE,
                           'next_action': action}
        current = _target_block(text, span)
        try:
            entry = _parse_block(current.splitlines(keepends=True))
            leaked = [n for n in EXCLUDED_PROVIDERS if n in entry['config'][0]['providers'][0]]
        except Refused as error:
            return base | {'status': 'drift', 'reason': 'llm-pi-ai du profil non conforme : %s' % error,
                           'next_action': action}
        if leaked:
            return base | {'status': 'drift', 'reason': 'Provider exclu présent : %s.' % ', '.join(leaked),
                           'next_action': action}
        if current != block:
            return base | {'status': 'drift', 'reason': 'llm-pi-ai du profil différent du bloc filtré du desktop.',
                           'next_action': action}
        if _obsolete_ptc(text):
            return base | {'status': 'drift', 'reason': 'Entrée tool-executor du profil : nom retiré par DSH 0.3, '
                           'sans effet.', 'next_action': action}
        return base | {'status': 'ok', 'ok': True, 'reason': 'Profil %s headless, llm-pi-ai conforme.' % PROFILE,
                       'next_action': None}
    except Refused as error:
        return base | {'status': 'refused', 'reason': str(error), 'next_action': None}
    except OSError as error:
        return base | {'status': 'refused', 'reason': 'Lecture impossible : %s.' % type(error).__name__,
                       'next_action': None}


# --- CLI -----------------------------------------------------------------------

def main(root, argv=None):
    parser = argparse.ArgumentParser(prog='reprise', description='Profil DSH reprise-dsh (#380).')
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('dsh-profile-plan', 'dsh-profile-verify'):
        command = sub.add_parser(name)
        command.add_argument('--dsh-home', help='Dossier DSH ; défaut : $DSH_HOME ou ~/.dsh')
        if name.endswith('-plan'):
            command.add_argument('--dsh-program', help='Lanceur dsh absolu ; défaut : DeepSeek Harness.app')
    command = sub.add_parser('dsh-profile-apply')
    command.add_argument('--dsh-home', help='Doit égaler celui du plan ; défaut : $DSH_HOME ou ~/.dsh')
    command.add_argument('--dsh-program', help='Doit égaler celui du plan ; défaut : DeepSeek Harness.app')
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if args.command == 'dsh-profile-plan':
            result = plan(args.dsh_home, args.dsh_program)
        elif args.command == 'dsh-profile-apply':
            result = apply(json.loads(sys.stdin.read(1024 * 1024)), root=root,
                           home=args.dsh_home, program=args.dsh_program)
        else:
            result = verify(args.dsh_home)
    except (ValueError, KeyError, TypeError, OSError) as error:
        reason = str(error) if isinstance(error, ValueError) else 'Refusé (%s).' % type(error).__name__
        print(json.dumps({'status': 'refused', 'reason': reason}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.command == 'dsh-profile-plan':
        return 0
    return 0 if result.get('status') in ('applied', 'completed', 'ok') else 1
