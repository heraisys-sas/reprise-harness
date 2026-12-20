"""Extracteurs déterministes tool/verbatim, repli anti-éviction et budget adaptatif (#407).

Bibliothèque stdlib pure (+ secret_patterns, handoff_prefilter), zéro réseau,
zéro sous-processus, zéro écriture disque. Masque les secrets par secret_patterns.redact()
avant toute extraction.

Garanties principales :
- extract_tool_facts() : extrait verdicts de tests, événements Git/gh et erreurs shell/build
  depuis les entrées role == 'tool' (en ignorant les reçus mcp__reprise_* et simples JSON d'appel) ;
- extract_fallback_facts() : complète les plages non couvertes (LLM absent, échoué ou tronqué) ;
- merge_with_non_eviction() : n'évince JAMAIS un fait LLM au profit d'un fait de repli ;
- adaptive_budget() : paramètre max_chars selon le modèle cible et la redondance réelle.
"""
import json
import re

import handoff_prefilter as prefilter_mod
import secret_patterns

DEFAULT_MAX_CHARS = 81000
DEFAULT_FACTS_SHARE = 0.20
MAX_FACTS_SHARE = 0.45

MODEL_PROFILES = {
    'default': 81000,
    'asi1': 81000,
    'claude-200k': 150000,
    'gpt-128k': 96000,
    'compact-32k': 24000,
}

_WS = re.compile(r'\s+')
_LINE_SPLIT = re.compile(r'[\r\n]+')
_SENT_SPLIT = re.compile(r'(?<=[.!?…])\s+|\n+')

_TOOL_ERROR_JSON_KEYS = frozenset({
    'error', 'errors', 'stderr', 'status', 'exit', 'exitcode', 'exit_code',
    'returncode', 'return_code', 'failures',
})

_TEST_VERDICT_PAT = re.compile(
    r'(?:\bRan\s+\d+\s+tests?\b[^\n]{0,80}\b(?:OK|FAILED)\b'
    r'|\b\d+\s+passed\b(?:[^\n]{0,60}\b(?:failed|skipped|errors?)\b)?'
    r'|\b\d+\s+failed\b(?:[^\n]{0,60}\bpassed\b)?'
    r'|\bExecuted\s+\d+\s+tests?,\s+with\s+\d+\s+failures?\b'
    r'|\b\d+/\d+\s+(?:OK|FAILED|pass[ée]s?|[ée]chec)\b)',
    re.IGNORECASE,
)
_GIT_GH_PAT = re.compile(
    r'(?:\b(?:Merged\s+pull\s+request|Closed\s+issue)\s+[^\n#]*#\d+\b'
    r'|https://github\.com/[^\s]+/(?:pull|issues)/\d+(?:#[^\s]+)?'
    r'|\bCONFLICT\s*\([^)]+\)\s*:'
    r'|\b[0-9a-f]{7,40}\.\.[0-9a-f]{7,40}\s+\S+\s+->\s+\S+'
    r'|\berror:\s+patch\s+failed\b|\bpatch\s+does\s+not\s+apply\b)',
    re.IGNORECASE,
)
_TIMEOUT_PAT = re.compile(
    r'(?:\bTimeoutExpired\b|\btimed\s+out\b|\bd[ée]lai\s+d[ée]pass[ée]\b|\bstatus\s*[=:]\s*timeout\b)',
    re.IGNORECASE,
)
_SHELL_BUILD_ERR_PAT = re.compile(
    r'(?:\bCommand\s+exited\s+with\s+code\s+[1-9]\d*\b'
    r'|\bexit\s+code\s+[1-9]\d*\b'
    r'|\b(?:PermissionError|Operation\s+not\s+permitted)\b'
    r'|\bHTTP\s+(?:400|401|402|403|404|429|500|502|503)\b'
    r'|^\s*fatal:\s+.+'
    r'|^[^:\n]+\.(?:swift|c|cpp|cc|h|hpp|rs|py):\d+(?::\d+)?:\s+error:\s+.+'
    r'|^[A-Za-z_]\w*(?:Error|Exception)\s*:\s+.+)',
    re.IGNORECASE,
)

_INTERDIT_PAT = re.compile(
    r'\b(?:NE\s+JAMAIS|JAMAIS\s+(?:DE|UTILISER|MERGER|POUSSER|LANCER|EXECUTER)|'
    r'INTERDIT(?:\s+DE)?|MUST\s+NOT|NEVER|DO\s+NOT)\b',
    re.IGNORECASE,
)
_NEGATION_PAT = re.compile(
    r"\b(?:ne|n'|n’|pas|jamais|aucun|aucune|interdit|interdite|interdiction|défendu|"
    r"proscrit|refus|sans|never|not|no|don't|do not|must not|mustn't|forbidden)\b",
    re.IGNORECASE,
)
_DECISION_PAT = re.compile(
    r'\b(?:d[ée]cision(?:\s+op[ée]rateur|\s+d\'architecture)?|retenu|arbitrage)\s*:',
    re.IGNORECASE,
)


def _valid_seq(seq):
    return isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0


def _norm(text):
    return _WS.sub(' ', str(text or '')).strip()


def _clip(text, limit):
    text = _norm(text)
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[:limit]
    return text[:limit - 2].rstrip() + ' …'


def _has_tool_error_key(obj, depth=0):
    if depth > 6:
        return False
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and k.lower() in _TOOL_ERROR_JSON_KEYS:
                return True
            if _has_tool_error_key(v, depth + 1):
                return True
    elif isinstance(obj, list):
        for item in obj:
            if _has_tool_error_key(item, depth + 1):
                return True
    return False


def _is_pure_tool_call_args(masked_text):
    """Vrai si l'événement tool n'est qu'un JSON d'arguments d'appel sans verdict/erreur."""
    stripped = masked_text.strip()
    if not (stripped.startswith('{') and stripped.endswith('}')):
        return False
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return False
    if not isinstance(parsed, dict):
        return False
    return not _has_tool_error_key(parsed)


_FREE_TAIL_LIMIT = 140
_FREE_TAIL_ERR_PAT = re.compile(
    r'(?:^\s*fatal:\s+.+|^[A-Za-z_]\w*(?:Error|Exception)\s*:\s+.+)',
    re.IGNORECASE,
)
_STRUCTURAL_TAG_PAT = re.compile(
    r'<\s*/?\s*(?:reprise-checkpoint|operator-turns|system-reminder|requester-turns|assistant-facts|receipts)\b',
    re.IGNORECASE,
)


def _classify_tool_line(line):
    """Retourne kind ∈ {'fait', 'incertain'} si la ligne tool porte un signal strict, sinon None."""
    if len(line) < 6 or line.startswith('Traceback (most recent call last):'):
        return None
    if _STRUCTURAL_TAG_PAT.search(line):
        return None
    if _TIMEOUT_PAT.search(line):
        return 'incertain'
    if _TEST_VERDICT_PAT.search(line) or _GIT_GH_PAT.search(line) or _SHELL_BUILD_ERR_PAT.search(line):
        return 'fait'
    return None


def extract_tool_facts(events, *, max_facts=40, max_item_chars=240):
    """Extrait des faits déterministes depuis les événements role == 'tool'.

    Ignore les reçus mcp__reprise_* (déjà gardés verbatim par handoff_checkpoint) et les simples
    objets JSON d'arguments d'appel. Masque les secrets par secret_patterns.redact() avant parsing.
    """
    out = []
    seen = set()
    for ev in (events or ()):
        if not isinstance(ev, dict) or ev.get('role') != 'tool':
            continue
        seq = ev.get('seq')
        if not _valid_seq(seq):
            continue
        tool_name = _norm(ev.get('tool') or '')[:32]
        if tool_name == 'mcp__reprise' or tool_name.startswith('mcp__reprise_'):
            continue
        masked = secret_patterns.redact(ev.get('text') or '')
        if not masked.strip() or _is_pure_tool_call_args(masked):
            continue
        prefix = '[tool:%s] ' % tool_name if tool_name else '[tool] '
        body_limit = max(24, max_item_chars - len(prefix))

        for raw_line in _LINE_SPLIT.split(masked):
            line = _norm(raw_line)
            if not line:
                continue
            kind = _classify_tool_line(line)
            if kind is None:
                continue
            line_limit = min(body_limit, _FREE_TAIL_LIMIT) if _FREE_TAIL_ERR_PAT.search(line) else body_limit
            formatted = prefix + _clip(line, line_limit)
            key = _norm(formatted)
            if key in seen:
                continue
            seen.add(key)
            out.append({
                'seq': seq,
                'kind': kind,
                'text': formatted,
                'origin': 'tool_deterministic',
            })
            if len(out) >= max_facts:
                return out
    return out


def _extract_verbatim_assistant_line(stmt):
    """Retourne kind si une phrase assistant masquée porte un fait déterministe strict, sinon None."""
    if len(stmt) < 8:
        return None
    if _INTERDIT_PAT.search(stmt) and _NEGATION_PAT.search(stmt):
        return 'interdit'
    if _DECISION_PAT.search(stmt):
        return 'decision'
    if _TIMEOUT_PAT.search(stmt):
        return 'incertain'
    if _TEST_VERDICT_PAT.search(stmt) or _SHELL_BUILD_ERR_PAT.search(stmt) or _GIT_GH_PAT.search(stmt):
        return 'fait'
    return None


def extract_fallback_facts(events, *, uncovered_seqs=None, existing_facts=(),
                           max_facts=30, max_item_chars=240):
    """Extrait des faits de repli verbatim (tool + plages assistant non couvertes).

    uncovered_seqs :
    - None : couvre tous les tours assistant valides (cas LLM absent/échoué) ;
    - itérable de seq : couvre uniquement ces tours assistant (plus tous les role='tool').
    """
    existing_norm = {_norm(f.get('text', '')) for f in (existing_facts or ()) if isinstance(f, dict)}
    seen = set(existing_norm)
    out = []

    def push(seq, kind, text, origin):
        clean = _clip(secret_patterns.redact(text), max_item_chars)
        key = _norm(clean)
        if not key or key in seen or len(out) >= max_facts:
            return False
        seen.add(key)
        out.append({'seq': seq, 'kind': kind, 'text': clean, 'origin': origin})
        return True

    tool_cap = max(1, max_facts // 2)
    for tf in extract_tool_facts(events, max_facts=tool_cap, max_item_chars=max_item_chars):
        push(tf['seq'], tf['kind'], tf['text'], 'tool_deterministic')

    target_seqs = None if uncovered_seqs is None else set(uncovered_seqs)
    prefilter_cands = []
    for ev in (events or ()):
        if not isinstance(ev, dict) or ev.get('role') != 'assistant':
            continue
        seq = ev.get('seq')
        if not _valid_seq(seq):
            continue
        if target_seqs is not None and seq not in target_seqs:
            continue
        masked = secret_patterns.redact(ev.get('text') or '')
        for idx, raw_sent in enumerate(_SENT_SPLIT.split(masked)):
            stmt = _norm(raw_sent).strip(' -*•')
            if not stmt:
                continue
            kind = _extract_verbatim_assistant_line(stmt)
            if kind is not None:
                push(seq, kind, stmt, 'fallback_deterministic')
            elif len(stmt) >= 16:
                prefilter_cands.append({'id': 'fb:%d:%d' % (seq, idx), 'seq': seq, 'text': stmt, 'role': 'assistant'})

    if len(out) < max_facts and prefilter_cands:
        rem_tokens = max(40, (max_facts - len(out)) * 30)
        rep = prefilter_mod.select_candidates(prefilter_cands, budget_tokens=rem_tokens, events=events)
        for row in rep['retained']:
            if len(out) >= max_facts:
                break
            if row['mandatory'] or row['utility'] >= 0.30:
                kind = 'interdit' if row['mandatory_tier'] == 0 else (
                    'decision' if row['mandatory_tier'] == 2 else 'fait'
                )
                push(row['seq'], kind, row['text'], 'fallback_prefilter')

    out.sort(key=lambda f: f['seq'])
    return out


def merge_with_non_eviction(llm_facts, fallback_facts, *, budget_chars, select_fn=None):
    """Fusionne faits LLM et faits de repli en garantissant ZÉRO éviction de fait LLM.

    Les faits LLM sont sélectionnés d'abord jusqu'à budget_chars ; les faits de repli
    n'utilisent strictement que l'espace restant après les faits LLM retenus.
    """
    valid_llm = [f for f in (llm_facts or ()) if isinstance(f, dict) and _valid_seq(f.get('seq'))]
    if select_fn is not None:
        kept_llm = list(select_fn(valid_llm, budget_chars=budget_chars))
    elif budget_chars is None:
        kept_llm = list(valid_llm)
    else:
        kept_llm, used_tmp = [], 0
        for f in valid_llm:
            cost = len(f['text']) + 16
            if used_tmp + cost <= budget_chars:
                kept_llm.append(f)
                used_tmp += cost

    used_llm = sum(len(f['text']) + 16 for f in kept_llm)
    remaining = None if budget_chars is None else max(0, budget_chars - used_llm)

    seen = {_norm(f['text']) for f in kept_llm}
    kept_fb = []
    used_fb = 0
    for fb in (fallback_facts or ()):
        if not isinstance(fb, dict) or not _valid_seq(fb.get('seq')):
            continue
        key = _norm(fb.get('text') or '')
        if not key or key in seen:
            continue
        cost = len(fb['text']) + 16
        if remaining is not None and used_fb + cost > remaining:
            continue
        seen.add(key)
        kept_fb.append({'seq': fb['seq'], 'kind': fb['kind'], 'text': fb['text']})
        used_fb += cost

    merged = [({'seq': f['seq'], 'kind': f['kind'], 'text': f['text']}, 0, i) for i, f in enumerate(kept_llm)]
    merged.extend((fb, 1, i) for i, fb in enumerate(kept_fb))
    merged.sort(key=lambda item: (item[0]['seq'], item[1], item[2]))
    return [item[0] for item in merged]


def adaptive_budget(events, *, model_profile=None, base_max_chars=DEFAULT_MAX_CHARS,
                    min_facts_share=DEFAULT_FACTS_SHARE, max_facts_share=MAX_FACTS_SHARE):
    """Calcule (max_chars, facts_share, facts_budget_chars) selon le modèle et la redondance."""
    if model_profile is not None and model_profile not in MODEL_PROFILES:
        raise ValueError('model_profile inconnu : %r (attendus : %s)' % (
            model_profile, ', '.join(sorted(MODEL_PROFILES)),
        ))
    max_chars = MODEL_PROFILES[model_profile] if model_profile is not None else int(base_max_chars)
    token_sets = []
    for ev in (events or ()):
        if not isinstance(ev, dict) or ev.get('role') not in ('assistant', 'tool'):
            continue
        masked = secret_patterns.redact(ev.get('text') or '')
        toks = prefilter_mod._word_tokens(masked)
        if toks:
            token_sets.append(toks)

    if len(token_sets) <= 1:
        redundancy = 0.0
        share = min_facts_share
    else:
        sims = [prefilter_mod._jaccard(token_sets[i], token_sets[i + 1]) for i in range(len(token_sets) - 1)]
        redundancy = sum(sims) / float(len(sims))
        density_gain = max(0.0, min(1.0, (1.0 - redundancy)))
        # Plus de messages denses et variés -> part dédiée aux faits relevée vers max_facts_share.
        scale = min(1.0, len(token_sets) / 12.0)
        share = min_facts_share + (max_facts_share - min_facts_share) * density_gain * scale
    share = round(max(min_facts_share, min(max_facts_share, share)), 4)
    return {
        'model_profile': model_profile or 'custom',
        'max_chars': max_chars,
        'facts_share': share,
        'facts_budget_chars': int(max_chars * share),
        'redundancy_ratio': round(redundancy, 4),
    }


def extract_instant_prefilter_facts(events, *, budget_chars, max_sentence_chars=500,
                                    min_sentence_chars=20, max_facts=None):
    """Mode secours déterministe instantané (#406/#452, 0 appel LLM) pour build_checkpoint.

    Sélectionne les phrases assistant par score hybride #406 (coût exact en caractères
    ``len(text) + 16``), masque les secrets, garantit strictement
    ``sum(len(f['text']) + 16) <= budget_chars``, puis restitue dans l'ordre chronologique.
    """
    if max_facts is not None:
        if isinstance(max_facts, bool) or not isinstance(max_facts, int) or max_facts <= 0:
            raise ValueError('max_facts : entier > 0 ou None requis')
    if budget_chars is not None:
        if isinstance(budget_chars, bool) or not isinstance(budget_chars, int):
            raise ValueError('budget_chars : entier ou None requis')
        if budget_chars <= 0:
            return []

    cands = []
    idx = 0
    for ev in (events or ()):
        if not isinstance(ev, dict) or ev.get('role') != 'assistant':
            continue
        seq = ev.get('seq')
        if not _valid_seq(seq):
            continue
        masked = secret_patterns.redact(ev.get('text') or '')
        for raw_sent in _SENT_SPLIT.split(masked):
            snt = _norm(raw_sent).strip(' -*•\t\r')
            if len(snt) < min_sentence_chars:
                continue
            clipped = _clip(snt, max_sentence_chars) if len(snt) > max_sentence_chars else snt
            # Re-masquage avant mesure : évite toute ré-expansion si _clip() coupe un marqueur.
            safe_text = secret_patterns.redact(clipped)
            idx += 1
            cands.append({
                'id': '%09d:%09d' % (seq, idx),
                'seq': seq,
                'role': 'assistant',
                'text': safe_text,
                'estimated_tokens': len(safe_text) + 16,
            })
    if not cands:
        return []

    budget_tokens = (
        sum(c['estimated_tokens'] for c in cands)
        if budget_chars is None
        else budget_chars
    )
    rep = prefilter_mod.select_candidates(
        cands, budget_tokens=budget_tokens, events=events,
        noise_floor=prefilter_mod.DEFAULT_NOISE_FLOOR,
    )
    scored = []
    for pos, row in enumerate(rep['retained']):
        kind = 'interdit' if row['mandatory_tier'] == 0 else (
            'decision' if row['mandatory_tier'] == 2 else 'fait'
        )
        scored.append((pos, row, {'seq': row['seq'], 'kind': kind, 'text': row['text']}))

    if budget_chars is not None:
        total_cost = sum(len(item['text']) + 16 for _, _, item in scored)
        if total_cost > budget_chars:
            by_low_priority = sorted(
                scored,
                key=lambda entry: (1 if entry[1]['mandatory'] else 0,
                                   entry[1]['density'], entry[1]['utility'], -entry[0]),
            )
            drop_positions = set()
            for pos, _, item in by_low_priority:
                if total_cost <= budget_chars:
                    break
                drop_positions.add(pos)
                total_cost -= (len(item['text']) + 16)
            scored = [entry for entry in scored if entry[0] not in drop_positions]
            scored = [entry for entry in scored if len(entry[2]['text']) + 16 <= budget_chars]

    if max_facts is not None and len(scored) > max_facts:
        keep_pos = {
            entry[0]
            for entry in sorted(
                scored,
                key=lambda entry: (1 if entry[1]['mandatory'] else 0,
                                   entry[1]['density'], entry[1]['utility'], entry[0]),
                reverse=True,
            )[:max_facts]
        }
        scored = [entry for entry in scored if entry[0] in keep_pos]

    return [item for _, _, item in scored]
