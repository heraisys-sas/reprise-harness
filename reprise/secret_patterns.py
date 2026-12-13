"""Motifs de secrets partagés (#335) : source unique pour handoff_checkpoint,
reprise_issue_save et reprise_verify.

Stdlib seulement (re) : aucun import réseau (http, ssl, socket), pour que
handoff_checkpoint reste sans dépendance.

Bornes : un secret collé à un mot (« xxxsk-ant-… », « abcrgh_… », « tokenBearer … »)
doit être masqué. Les préfixes distinctifs n'ont donc aucune borne à gauche.
Les formes génériques, qui ressemblent à du texte ordinaire (sk-…, gh?_… lâche),
gardent une borne à gauche qui n'exige pas de frontière de mot : seulement
« pas précédé d'un caractère alphanumérique ». Une variante collée de sk- exige
majuscule, minuscule et chiffre, comme les vraies clés.

Second étage (#335, formats inconnus) : détection par entropie, voir
find_probable. Masquée par redact avec le marqueur distinct PROBABLE ; pour
reprise_issue_save, simple avertissement (scan_probable), jamais bloquant.
"""
import collections
import math
import re

REDACTED = '[REDACTED]'
PROBABLE = '[secret-probable]'
MARKERS = (REDACTED, PROBABLE)
_NOT_ALNUM = r'(?<![A-Za-z0-9])'
_MIXED = r'(?=[A-Za-z0-9_-]{0,255}[A-Z])(?=[A-Za-z0-9_-]{0,255}[a-z])(?=[A-Za-z0-9_-]{0,255}[0-9])'

# Formes strictes, nommées : détection bloquante de reprise_issue_save (scan_line).
NAMED_SOURCES = (
    ('github_token', r'gh[pousr]_[A-Za-z0-9]{36,255}'),
    ('github_pat', r'github_pat_[A-Za-z0-9_]{22,255}'),
    ('reprise_token', r'rgh_[0-9a-f]{16}_[A-Za-z0-9_-]{20,64}'),
    ('private_key', r'-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----'),
    ('aws_access_key', r'(?<![A-Z0-9])(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA)[0-9A-Z]{16}(?![0-9A-Z])'),
    ('slack_token', r'xox[abprs]-[A-Za-z0-9-]{10,}'),
    ('anthropic_key', r'sk-ant-[A-Za-z0-9_-]{20,}'),
    ('openai_key', _NOT_ALNUM + r'sk-(?:proj-)?[A-Za-z0-9_-]{32,}'),
    ('openai_key', r'sk-(?:proj-)?' + _MIXED + r'[A-Za-z0-9_-]{32,}'),
)
# Formes lâches (ex-reprise_verify) et formats supplémentaires : masquage seulement.
LOOSE_SOURCES = (
    _NOT_ALNUM + r'sk-[A-Za-z0-9_-]{12,}',
    _NOT_ALNUM + r'gh[pousr]_[A-Za-z0-9_]{15,}',
    r'github_pat_[A-Za-z0-9_]{20,}',
    r'rgh_[A-Za-z0-9_-]{12,}',                       # jeton Reprise, forme lâche
    r'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9._-]{10,}',    # JWT
    r'AIza[0-9A-Za-z_-]{30,}',
    _NOT_ALNUM + r'hf_[A-Za-z0-9]{30,}',
    r'glpat-[A-Za-z0-9_-]{20,}',
)
NAMED = tuple((name, re.compile(source)) for name, source in NAMED_SOURCES)
SECRET_PATTERNS = tuple(p for _, p in NAMED) + tuple(re.compile(s) for s in LOOSE_SOURCES)
# Préfixe conservé, seule la valeur est masquée. « bearer » sans borne : « tokenBearer … » est couvert.
PREFIXED_SECRET_PATTERNS = (
    re.compile(r'(?i)(authorization\s*[:=]\s*bearer\s+)(?!\[(?:REDACTED|secret-probable)\])\S+'),
    re.compile(r'(?i)(bearer\s+)(?!\[(?:REDACTED|secret-probable)\])[A-Za-z0-9._~+/=-]{12,}'),
    re.compile(r'(?i)((?:api[_-]?key|access[_-]?token|password|secret|token)\s*[:=]\s*)(?!\[(?:REDACTED|secret-probable)\])[^\s,;]+'),
)


# --------------------------------------------------------------------------
# Étage 2 : secrets de format inconnu, par entropie (#335).
#
# Candidat : jeton de 20 caractères ou plus sur [A-Za-z0-9+/_-], suivi d'au plus
# deux « = » de remplissage base64 (« = » n'est pas dans le corps : dans
# « password=VALEUR », seul VALEUR est candidat).
# Mesures par jeton : entropie de Shannon par caractère (H), classes présentes
# parmi majuscule, minuscule, chiffre (C), taux de changement de classe entre
# caractères alphanumériques voisins (T), longueur moyenne des mots lettres
# découpés en camelCase (R). Un identifiant de code (« ContinuationRequiresSha256 »)
# a H et C élevés mais R >= 3 et T faible ; un tirage aléatoire base62 non.
# Seuils calibrés par mesure (contrat HANDOFF-CHECKPOINT, section étage 2) :
#   sans contexte : C = 3, H >= 3.5, T >= 0.35, R < 3 ;
#   avec mot-clé  : C >= 2, H >= 3.0, T >= 0.2, R <= 4.
_CANDIDATE = re.compile(r'(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{20,}={0,2}(?![A-Za-z0-9+/=_-])')
MIN_LEN = 20
MAX_LEN = 200            # au-delà : données manifestement longues (base64 d'image, blob), gardées
CONTEXT_CHARS = 40
STRICT = {'classes': 3, 'entropy': 3.5, 'transitions': 0.35, 'word_len_lt': 3.0}
CONTEXT = {'classes': 2, 'entropy': 3.0, 'transitions': 0.2, 'word_len_le': 4.0}
# Mot-clé borné : pas de lettre avant, pas de minuscule après (« rapid », « keyboard »,
# « article » ou « quickApplyStartupKey » ne comptent pas).
_KEYWORD = re.compile(r'(?<![A-Za-z])(?:key|token|secret|password|passwd|api|auth|credentials?|private'
                      r'|cl[ée]s?|mot de passe)(?![a-z])', re.IGNORECASE)
# Identifiants Reprise par nom de clé (valeur gardée telle quelle, jamais masquée) :
# « request_key=… », « "thread_id": "… », etc.
ID_KEY_NAMES = ('request_key', 'parent_request_key', 'thread_id', 'claim_key', 'idempotency_key',
                'token_id', 'session_id', 'task_id', 'operation_id', 'project_id', 'work_id',
                'attempt_id', 'approval_id', 'grant_id', 'result_sha256', 'sha256', 'sha')
_ID_KEY_NAME = re.compile(r'(?<![A-Za-z0-9_])(?:%s)(?![A-Za-z0-9_])' % '|'.join(ID_KEY_NAMES))
# Guillemets éventuellement échappés (« \"request_key\":\"… » dans un JSONL).
_ID_KEY = re.compile(r'(?<![A-Za-z0-9_])(?:%s)(?:\\?["\'])?\s*[:=]\s*(?:\\?["\'])?$' % '|'.join(ID_KEY_NAMES))
_HEX = re.compile(r'[0-9a-fA-F]{7,64}')
_UUID = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')
_SRI = re.compile(r'(?i)sha(?:1|224|256|384|512)[-_]')           # intégrité npm/pnpm (sha512-<base64>)
_DIGEST_PREFIX = re.compile(r'(?i)(?:sha(?:1|224|256|384|512)|md5)[:=]$|base64,$')  # empreinte SSH, data: URI
# Identifiant composé : segments séparés par - ou _, chacun hexadécimal, numérique,
# mot(s) en camelCase d'au moins 2 lettres, ou court code de version (« V4 », « A1 »).
# (sans quantificateur imbriqué : aucun retour arrière exponentiel)
_ID_SEGMENT = re.compile(r'[0-9a-f]+|[0-9A-F]+|\d+|[A-Za-z]{1,3}\d{1,4}[a-z]?')
_WORDS = re.compile(r'[A-Z]?[a-z]+|[A-Z]+(?![a-z])')


def _id_segment(part):
    if part == '' or _ID_SEGMENT.fullmatch(part):
        return True
    return part.isascii() and part.isalpha() and all(len(w) >= 2 for w in _WORDS.findall(part))


def _class(ch):
    return 'U' if 'A' <= ch <= 'Z' else 'l' if 'a' <= ch <= 'z' else 'd' if '0' <= ch <= '9' else ''


def token_features(token):
    """(H, C, T, R) d'un jeton candidat, remplissage « = » retiré."""
    token = token.rstrip('=')
    n = len(token)
    entropy = -sum(c / n * math.log2(c / n) for c in collections.Counter(token).values()) if n else 0.0
    kinds = [k for k in map(_class, token) if k]
    transitions = sum(a != b for a, b in zip(kinds, kinds[1:])) / max(1, len(kinds) - 1)
    words = _WORDS.findall(token)
    word_len = sum(map(len, words)) / max(1, len(words))
    return entropy, len(set(kinds)), transitions, word_len


def identifier_kind(token, before=''):
    """Raison pour laquelle le jeton est un identifiant à garder (None sinon).

    before : texte qui précède immédiatement le jeton (contexte de clé)."""
    bare = token.rstrip('=')
    if '/' in bare:
        return 'path'
    if _HEX.fullmatch(bare):
        return 'hex'
    if _UUID.fullmatch(bare):
        return 'uuid'
    if _SRI.match(bare) or _DIGEST_PREFIX.search(before[-8:]):
        return 'digest'
    if before.endswith('%'):
        return 'url_encoded'            # « %2F… » : suite d'une URL encodée
    if len(bare) > MAX_LEN:
        return 'long_data'
    if _ID_KEY.search(before[-CONTEXT_CHARS:]):
        return 'reprise_key'
    parts = re.split(r'[-_]+', bare)
    if len(parts) > 1 and all(_id_segment(p) for p in parts):
        return 'composite_id'
    return None


def _has_context(before):
    window = before[-CONTEXT_CHARS:]
    for marker in MARKERS:                  # le marqueur contient « secret » : idempotence
        window = window.replace(marker, ' ')
    window = _ID_KEY_NAME.sub(' ', window)   # « request_key », « token_id » ne sont pas des mots-clés de secret
    return bool(_KEYWORD.search(window))


def is_probable(token, before=''):
    """Vrai si le jeton ressemble à un secret de format inconnu (étage 2)."""
    if len(token.rstrip('=')) < MIN_LEN or identifier_kind(token, before):
        return False
    entropy, classes, transitions, word_len = token_features(token)
    if (classes >= STRICT['classes'] and entropy >= STRICT['entropy']
            and transitions >= STRICT['transitions'] and word_len < STRICT['word_len_lt']):
        return True
    return (_has_context(before) and classes >= CONTEXT['classes'] and entropy >= CONTEXT['entropy']
            and transitions >= CONTEXT['transitions'] and word_len <= CONTEXT['word_len_le'])


def find_probable(text):
    """[(début, fin)] des secrets probables de format inconnu dans text."""
    if not isinstance(text, str):
        return []
    spans = []
    for m in _CANDIDATE.finditer(text):
        start = m.start()
        if start and text[start - 1] == '\\' and m.group(0)[0] in 'ntr':
            start += 1                          # « \n », « \t » échappés (JSONL) : la lettre n'est pas du jeton
        if is_probable(text[start:m.end()], text[max(0, start - 64):start]):
            spans.append((start, m.end()))
    return spans


def redact_probable(text, marker=PROBABLE):
    """Masque les secrets probables (étage 2) par marker. Le contexte est lu sur le texte d'entrée."""
    spans = find_probable(text)
    if not spans:
        return text
    out, pos = [], 0
    for start, end in spans:
        out.append(text[pos:start])
        out.append(marker)
        pos = end
    out.append(text[pos:])
    return ''.join(out)


def scan_probable(text):
    """'secret_probable' si l'étage 2 trouve un jeton dans text, None sinon (avertissement seulement)."""
    return 'secret_probable' if find_probable(text) else None


def is_masked(value):
    """Vrai si value contient un marqueur de masquage (étage 1 ou 2)."""
    return isinstance(value, str) and any(m in value for m in MARKERS)


def redact(text):
    """Masque les secrets : motifs connus ([REDACTED]) puis formats inconnus ([secret-probable]).

    Idempotent ; ne touche ni aux chemins (jeton contenant /), ni aux SHAs, UUID et clés Reprise."""
    if not isinstance(text, str):
        text = '' if text is None else str(text)
    for pattern in SECRET_PATTERNS:
        text = pattern.sub(REDACTED, text)
    for pattern in PREFIXED_SECRET_PATTERNS:
        text = pattern.sub(lambda m: m.group(1) + REDACTED, text)
    return redact_probable(text)


def scan(text):
    """Nom du premier motif strict trouvé dans text, ou None."""
    for name, pattern in NAMED:
        if pattern.search(text):
            return name
    return None
