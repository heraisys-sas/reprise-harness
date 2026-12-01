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
"""
import re

REDACTED = '[REDACTED]'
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
    re.compile(r'(?i)(authorization\s*[:=]\s*bearer\s+)(?!\[REDACTED\])\S+'),
    re.compile(r'(?i)(bearer\s+)(?!\[REDACTED\])[A-Za-z0-9._~+/=-]{12,}'),
    re.compile(r'(?i)((?:api[_-]?key|access[_-]?token|password|secret|token)\s*[:=]\s*)(?!\[REDACTED\])[^\s,;]+'),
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


def scan(text):
    """Nom du premier motif strict trouvé dans text, ou None."""
    for name, pattern in NAMED:
        if pattern.search(text):
            return name
    return None
