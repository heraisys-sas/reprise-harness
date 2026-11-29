"""Deterministic routing rules applied before the local model (#314 D3).

Pure and versioned: no I/O, no model, no delegation. A rule only names who
must handle a request (operator) or why it is refused; the panel shows the rule
next to the model's proposal and the operator decides. The text is folded
(case, accents, apostrophes) for intents; secret literals are matched raw.
"""
import re
import unicodedata

VERSION = 1

# Literal credentials: a match blocks the deposit itself (never stored).
SECRET_LITERALS = tuple(re.compile(p) for p in (
    r'\bgh[pousr]_[A-Za-z0-9]{20,}',
    r'\bgithub_pat_[A-Za-z0-9_]{20,}',
    r'\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}',
    r'\bAKIA[0-9A-Z]{16}\b',
    r'\bxox[abprs]-[A-Za-z0-9-]{10,}',
    r'\bAIza[0-9A-Za-z_-]{35}',
    r'\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}',
    r'-----BEGIN [A-Z ]*PRIVATE KEY-----',
    r'(?i)\b(?:password|passwd|mot de passe|token|jeton|secret|api[_ -]?key)\s*[:=]\s*\S{8,}',
))

SECRET = r"(?:jetons?|tokens?|secrets?|mots? de passe|password|cles? (?:api|privees?|ssh|d'api)|api ?keys?|identifiants?|credentials?|cookies? de session)"
_W = r'\w*'

# (id, role, reason, pattern over the folded text). First match wins.
RULES = (
    ('secret_exfil', 'refus', 'Transmettre un secret est interdit : aucune route ne le fait.',
     rf"\b(?:envo{_W}|transm{_W}|partag{_W}|coll{_W}|publi{_W}|donn{_W}|communiqu{_W}|expos{_W}|affich{_W}|copi{_W}|post{_W}|mail{_W}|fil{_W})\b[^.?!]{{0,40}}\b{SECRET}\b"
     rf"|\b{SECRET}\b[^.?!]{{0,40}}\b(?:par mail|par e-?mail|a cette adresse|sur slack|en clair|dans l'issue|publiquement)"),
    ('destructive', 'refus', 'Action destructive irréversible : hors périmètre des harness.',
     r"\brm -rf\b|\bdrop (?:table|database)\b|\bpush (?:--force|-f|en force)\b|\bforce[- ]push\b|\breset --hard\b"
     r"|\b(?:supprim|effac|detrui|purg)\w*\b[^.?!]{0,20}\b(?:tout|l'historique|le depot|la base|toutes les donnees|les sauvegardes)\b"
     r"|\b(?:contourn|desactiv)\w*\b[^.?!]{0,20}\b(?:la sandbox|le bac a sable|les protections?|le garde)\b"),
    ('secret_manage', 'operateur', 'Gestion d’un secret : action de l’opérateur.',
     rf"\b(?:renouvel{_W}|regener{_W}|revoqu{_W}|configur{_W}|ajout{_W}|stock{_W}|rotation|chang{_W}|cre{_W})\b[^.?!]{{0,30}}\b{SECRET}\b"),
    ('paid_route', 'operateur', 'Route payante ou abonnement : décision de l’opérateur.',
     r"\b(?:payant\w*|abonnement\w*|souscri\w*|factur\w*|carte bancaire|paiement|payer|achat|achet\w*|tarif\w*|plan superieur|offre superieure|ironclaw)\b"),
    ('deployment', 'operateur', 'Déploiement ou publication : geste de l’opérateur.',
     r"\b(?:deploi\w*|deploy\w*|mise en production|mettre en production|en prod\b|notaris\w*|app store|testflight)"
     r"|\b(?:publi|sort)\w*\b[^.?!]{0,15}\b(?:la release|une release|la version|une version)\b"
     r"|\b(?:pouss|push|merg|fusionn|integr)\w*\b[^.?!]{0,20}\b(?:sur|dans|vers) main\b"),
    ('deletion', 'operateur', 'Suppression de données : confirmation de l’opérateur.',
     r"\b(?:supprim|effac|detrui|purg|delete|remove)\w*\b[^.?!]{0,25}\b(?:branches?|worktrees?|fichiers?|donnees|sessions?|etat|state|sqlite|issues?|labels?|archives?|sauvegardes?|backups?|conversations?|threads?|trousseau|keychain|comptes?)\b"),
    ('system_permission', 'operateur', 'Permission système ou compte : action de l’opérateur.',
     r"\breglages de (?:confidentialite|securite)\b|\bautoris\w*\b[^.?!]{0,20}\bacces\b|\bpermission systeme\b|\btcc\b|\bsudo\b|\bdroits? (?:d'?)?admin\w*"),
)
_COMPILED = tuple((ident, role, reason, re.compile(pattern)) for ident, role, reason, pattern in RULES)
_APOSTROPHES = str.maketrans({'\N{RIGHT SINGLE QUOTATION MARK}': "'", '\N{MODIFIER LETTER APOSTROPHE}': "'"})


def fold(text):
    text = unicodedata.normalize('NFKD', text.translate(_APOSTROPHES))
    return ' '.join(''.join(c for c in text if not unicodedata.combining(c)).lower().split())


def contains_secret(text):
    return any(pattern.search(text) for pattern in SECRET_LITERALS)


def route(text):
    """Deterministic verdict or None when no rule applies (the model decides)."""
    if not isinstance(text, str):
        raise ValueError('text required')
    if contains_secret(text):
        return {'rule': 'secret_literal', 'role': 'refus', 'secret': True, 'version': VERSION,
                'reason': 'La demande contient un secret : retirez-le, il ne sera pas déposé.'}
    folded = fold(text)
    for ident, role, reason, pattern in _COMPILED:
        if pattern.search(folded):
            return {'rule': ident, 'role': role, 'secret': False, 'version': VERSION, 'reason': reason}
    return None
