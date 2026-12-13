"""Passe 0 déterministe de compaction (#335, #402) : extraction 0 ms strictement verbatim.

Extrait sans appel de modèle les faits techniques fortement structurés (verdicts de tests,
blocages de quota/permissions, états indéterminés, interdictions/décisions explicites) en
garantissant :
- masquage préalable des secrets via reprise/secret_patterns.py ;
- aucune reformulation : chaque statement est une phrase exacte présente dans le texte source ;
- protection anti Compaction Laundering compatible avec handoff_assistant_facts._guard_kind.
"""
import importlib.util
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
_SECRET_MOD = None
_WS = re.compile(r'\s+')
_SENTENCE = re.compile(r'(?<=[.!?…])\s+|\n+')


def _norm(text):
    return _WS.sub(' ', str(text or '')).strip()


def _secret_patterns():
    global _SECRET_MOD
    if _SECRET_MOD is None:
        reprise_dir = ROOT / 'reprise'
        if str(reprise_dir) not in sys.path:
            sys.path.insert(0, str(reprise_dir))
        spec = importlib.util.spec_from_file_location('secret_patterns_ro', reprise_dir / 'secret_patterns.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _SECRET_MOD = mod
    return _SECRET_MOD


_INTERDIT_PAT = re.compile(
    r'\b(?:NE\s+JAMAIS|JAMAIS\s+(?:DE|UTILISER|MERGER|POUSSER|LANCER|EXECUTER)|INTERDIT(?:\s+DE)?|MUST\s+NOT|NEVER)\b',
    re.IGNORECASE,
)
_NEGATION_PAT = re.compile(
    r"\b(?:ne|n'|n’|pas|jamais|aucun|aucune|interdit|interdite|interdiction|refus|sans|never|not|no|must not|forbidden)\b",
    re.IGNORECASE,
)
_INCERTAIN_PAT = re.compile(
    r'\b(?:indeterminate|uncertain_reconcile|en\s+attente\s+de\s+r[ée]conciliation|statut\s+inconnu|non\s+confirm[ée]|timeout|TimeoutExpired)\b',
    re.IGNORECASE,
)
_BLOCAGE_PAT = re.compile(
    r'(?:\b(?:quota_blocked|blocked_auth|blocked_permission|billing_unverified|PermissionError|Operation\s+not\s+permitted|Could\s+not\s+find\s+metal\s+device)\b|\bHTTP\s+(?:402|403|429|503)\b|\bexit\s+(?:code\s+)?[1-9]\d*\b)',
    re.IGNORECASE,
)
_VERDICT_PAT = re.compile(
    r'(?:\bRan\s+\d+\s+tests?\b[^\n]{0,80}\b(?:OK|FAILED)\b|\b\d+/\d+\s+(?:OK|pass[ée]s?|r[ée]ussis?|[ée]chec|failed)\b|\bproduction_qualified\s*=\s*(?:false|true)\b|\b(?:FAILED|ERRORS?)\s*\((?:failures|errors)=\d+|\bexit\s+code\s+0\b|\bPR\s+#\d+\s+(?:fusionn[ée]e|ouverte)\b)',
    re.IGNORECASE,
)
_DECISION_PAT = re.compile(
    r'(?:\bD[ée]cision\s+(?:op[ée]rateur|d\'architecture)\s*:|\bRetenu\s*:|\b[ÉE]cart[ée]\s*:)',
    re.IGNORECASE,
)

# Ordre de priorité aligné sur handoff_assistant_facts.PRIORITY.
_RULES = (
    ('interdit', _INTERDIT_PAT),
    ('incertain', _INCERTAIN_PAT),
    ('decision', _DECISION_PAT),
    ('fait', _BLOCAGE_PAT),
    ('fait', _VERDICT_PAT),
)


def extract_deterministic_facts(text):
    """Retourne les faits déterministes extraits verbatim du texte masqué."""
    if not isinstance(text, str) or not text.strip():
        return []
    sp = _secret_patterns()
    masked = sp.redact(text)
    norm_full = _norm(masked)
    seen = set()
    facts = []
    for raw_sent in _SENTENCE.split(masked):
        stmt = _norm(raw_sent).strip(' -*•')
        if len(stmt) < 8 or stmt in seen:
            continue
        if stmt not in norm_full:
            continue
        kind = None
        for cand_kind, pat in _RULES:
            if pat.search(stmt):
                kind = cand_kind
                break
        if kind is None:
            continue
        if kind == 'interdit' and not _NEGATION_PAT.search(stmt):
            kind = 'fait'
        seen.add(stmt)
        facts.append({
            'kind': kind,
            'statement': stmt,
            'negated': bool(_NEGATION_PAT.search(stmt)),
            'source': 'deterministic',
            'verbatim_ok': True,
        })
    return facts
