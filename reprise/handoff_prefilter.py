"""Pré-filtre déterministe de compaction v2 (#406) : scoreur hybride, auto-supervision et BM25+MMR.

Bibliothèque stdlib pure (aucun sous-processus, aucun réseau, aucune écriture disque),
compatible sandbox-exec, avec masquage préalable des secrets via secret_patterns.redact().

Remplace la coupure en pourcentage fixe (20 %) par :
1. Extraction et normalisation d'identifiants (casse, ponctuation, chemins, SHA 7–40 car.) ;
2. Signal auto-supervisé intra-session à provenance stricte (identifiant introduit par
   l'assistant puis repris par l'opérateur ; jamais d'écho opérateur, aucun not_reused_yet=drop) ;
3. Scoreur hybride (P_text + signaux structurels + réutilisation - redondance plafonnée)
   et allowlist stricte d'impératifs protégés hors densité avec expiration des blocages résolus ;
4. Baseline frugale stdlib BM25 + MMR + récence (comparaison d'ablation A..G).
"""
from collections import Counter
import math
import re

import secret_patterns

SCORER_VERSION = 'prefilter-v2'
DEFAULT_MANDATORY_SHARE = 0.35
DEFAULT_REDUNDANCY_CAP = 0.35
DEFAULT_RECENCY_HALF_LIFE = 12.0
DEFAULT_NOISE_FLOOR = 0.12

DEFAULT_WEIGHTS = {
    'text': 0.35,
    'structural': 0.50,
    'reuse': 0.30,
    'redundancy': 0.45,
}

_STOPWORDS = frozenset({
    'les', 'des', 'une', 'est', 'sont', 'dans', 'pour', 'avec', 'sur', 'par', 'pas', 'plus',
    'qui', 'que', 'quoi', 'dont', 'mais', 'donc', 'comme', 'tout', 'tous', 'cette', 'cet',
    'the', 'and', 'for', 'with', 'that', 'this', 'from', 'are', 'was', 'were', 'not',
    'have', 'has', 'had', 'will', 'can', 'could', 'into', 'about', 'then', 'than',
    'true', 'false', 'none', 'null', 'test', 'tests', 'file', 'line', 'error', 'data',
})

_WORD_RE = re.compile(r'[a-z0-9_]{3,}', re.IGNORECASE)
_ISSUE_RE = re.compile(r'(?<![\w&])#(\d{1,6})\b')
_REQ_RE = re.compile(
    r'"?(request_key|thread_id|parent_request_key)"?\s*[:=]\s*"?([A-Za-z0-9][\w.:-]{3,119})"?',
    re.IGNORECASE,
)
_SHA_RE = re.compile(r'(?<![0-9A-Za-z/_.-])([0-9a-fA-F]{7,40})(?![0-9A-Za-z_-]|\.[A-Za-z0-9])')
_PATH_RE = re.compile(
    r'(?<![\w.:/~-])'
    r'(?:~(?:/[\w.@~+-]+)+|/(?:[\w.@~+-]+/)+[\w.@~+-]+|(?:[\w.-]+/)+[\w.-]+\.[A-Za-z][A-Za-z0-9]{0,7})'
    r'(?![\w./-])'
)
_BACKTICK_RE = re.compile(r'`([^`\r\n]{2,120})`')
_SNAKE_RE = re.compile(r'(?<![\w./-])([A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+)(?![\w])')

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
    r'(?:\b(?:d[ée]cision(?:\s+op[ée]rateur|\s+d\'architecture)?|retenu|arbitrage|correction)\s*:'
    r'|\b(?:corriger|corrig[ée]|appliqu[ée])\s+dans\b)',
    re.IGNORECASE,
)
_BLOCKER_PAT = re.compile(
    r'(?:\b(?:quota_blocked|blocked_auth|blocked_permission|billing_unverified|'
    r'PermissionError|Operation\s+not\s+permitted|TimeoutExpired|FAILED|ERRORS?|'
    r'bloquant|blocage|bloqu[ée]e?|injoignable|interrompu|refused|unavailable)\b'
    r'|\bHTTP\s+(?:402|403|429|503)\b|\bexit\s+(?:code\s+)?[1-9]\d*\b)',
    re.IGNORECASE,
)
_RESOLUTION_PAT = re.compile(
    r'(?:\b(?:r[ée]solu|corrig[ée]|fix[ée]|fixed|resolved|d[ée]bloqu[ée]|unblocked|'
    r'fusionn[ée]|merged|r[ée]tabli|passent|passed)\b'
    r'|\bRan\s+\d+\s+tests?\b[^\n]{0,60}\bOK\b'
    r'|\b\d+/\d+\s+OK\b|\bexit\s+code\s+0\b)',
    re.IGNORECASE,
)
_VERDICT_PAT = re.compile(
    r'(?:\bRan\s+\d+\s+tests?\b[^\n]{0,60}\b(?:OK|FAILED)\b'
    r'|\b\d+/\d+\s+(?:OK|pass[ée]s?|r[ée]ussis?|[ée]chec|failed)\b'
    r'|\b(?:PASS|PASSED|FAIL|FAILED|MERGED|REJECTED|ACCEPTED|COMPLETE|INCOMPLETE)\b'
    r'|\b(?:status|statut)\s*[=:]\s*[\'"]?(?:ok|failed|finished|admitted|needs_review)\b)',
    re.IGNORECASE,
)
_QUESTION_PAT = re.compile(
    r'(?:\?\s*$|\?\s+|\b(?:[àa]\s+trancher|reste\s+[àa]\s+confirmer|'
    r'en\s+attente\s+de|souhaites-tu|faut-il|on\s+passe\s+[àa])\b)',
    re.IGNORECASE,
)
_ANSWER_PAT = re.compile(
    r'(?:\b(?:oui|non|go|ok|retenu|valid[ée]|d\'accord|on\s+(?:garde|fait|lance|prend))\b)',
    re.IGNORECASE,
)


def _valid_seq(seq):
    return isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0


def _estimated_tokens(text):
    return max(1, (len(text or '') + 2) // 3)


def _word_tokens(text):
    masked = secret_patterns.redact(text or '')
    return frozenset(
        w for w in _WORD_RE.findall(masked.lower())
        if w not in _STOPWORDS and w not in ('redacted', 'secret', 'probable')
    )


def _clean_token(value):
    return value.strip('`"\'.,;:!?()[]{}<> ')


def extract_normalized_identifiers(text):
    """Extrait [(kind, key, raw)] sur texte préalablement masqué ; zéro fuite de secret.

    Normalisation :
    - issue : #NNN
    - sha : préfixe 7 car. en minuscules (reconcilie SHA 7 et 40 car.)
    - path : minuscules, séparateurs '/', ponctuation finale retirée
    - req : request_key/thread_id/parent_request_key normalisé
    - symbol : identifiant code (casse conservée, ponctuation retirée)
    """
    if not isinstance(text, str) or not text.strip():
        return []
    masked = secret_patterns.redact(text)
    seen = set()
    out = []

    def add(kind, norm_val, raw_val):
        raw_clean = _clean_token(raw_val)
        norm_clean = _clean_token(norm_val)
        if not norm_clean or secret_patterns.is_masked(raw_clean) or secret_patterns.is_masked(norm_clean):
            return
        if kind == 'symbol' and (len(norm_clean) < 4 or norm_clean.lower() in _STOPWORDS):
            return
        key = '%s:%s' % (kind, norm_clean)
        if key in seen:
            return
        seen.add(key)
        out.append((kind, key, raw_clean))

    for m in _REQ_RE.finditer(masked):
        k, v = m.group(1).lower(), m.group(2)
        add('req', '%s=%s' % (k, v.lower()), v)
    for m in _ISSUE_RE.finditer(masked):
        add('issue', '#' + m.group(1), '#' + m.group(1))
    for m in _PATH_RE.finditer(masked):
        p = m.group(0).replace('\\', '/').rstrip('.,;:)')
        add('path', p.lower(), p)
    for m in _SHA_RE.finditer(masked):
        raw_sha = m.group(1)
        if raw_sha.isdigit():
            continue
        add('sha', raw_sha[:7].lower(), raw_sha)
    for m in _SNAKE_RE.finditer(masked):
        sym = m.group(1)
        if not secret_patterns.is_masked(sym):
            add('symbol', sym, sym)
    for m in _BACKTICK_RE.finditer(masked):
        bt = _clean_token(m.group(1))
        if not bt or ' ' in bt or secret_patterns.is_masked(bt):
            continue
        if _ISSUE_RE.fullmatch(bt):
            add('issue', bt, bt)
        elif _SHA_RE.fullmatch(bt) and not bt.isdigit():
            add('sha', bt[:7].lower(), bt)
        elif '/' in bt or ('.' in bt and not bt.endswith('.')):
            p = bt.replace('\\', '/').rstrip('.,;:)')
            add('path', p.lower(), p)
        elif '_' in bt or any('A' <= c <= 'Z' for c in bt[1:]):
            add('symbol', bt, bt)
    return out


def detect_operator_reuse(events, *, candidates=None):
    """Détecte les reprises d'identifiants par l'opérateur avec provenance stricte.

    Invariant : un identifiant n'étiquette une phrase/candidat assistant (`positive_weak`)
    que s'il a été INTRODUIIT par l'assistant à ce tour et n'avait PAS déjà paru dans un
    tour opérateur antérieur. Les éléments non repris restent `'unknown'` (jamais `'drop'`).

    Rend (reuse_by_id, reuse_events) où :
    - reuse_by_id : {candidate_id_or_seq: {'label': 'positive_weak'|'unknown', 'score': float, 'identifiers': [...]}}
    - reuse_events : [{'source_seq', 'reuse_seq', 'target_id', 'identifier', 'label'}]
    """
    ordered = sorted(
        (ev for ev in (events or ()) if isinstance(ev, dict) and _valid_seq(ev.get('seq'))),
        key=lambda ev: ev['seq'],
    )
    cand_by_seq = {}
    if candidates is not None:
        for idx, cand in enumerate(candidates):
            cseq = cand.get('seq')
            if _valid_seq(cseq):
                cid = cand.get('id', idx)
                cand_by_seq.setdefault(cseq, []).append((cid, cand.get('text', '')))

    operator_seen = set()
    introduced = {}  # identifier_key -> [(source_seq, target_id)]
    reuse_map = {}
    reuse_events = []

    for ev in ordered:
        seq = ev['seq']
        role = ev.get('role')
        text = ev.get('text') or ''
        ev_ids = [key for _, key, _ in extract_normalized_identifiers(text)]

        if role == 'operator':
            for key in ev_ids:
                if key in introduced:
                    for src_seq, target_id in introduced[key]:
                        if src_seq < seq:
                            rec = reuse_map.setdefault(
                                target_id, {'label': 'positive_weak', 'score': 0.0, 'identifiers': []}
                            )
                            if key not in rec['identifiers']:
                                rec['identifiers'].append(key)
                            rec['score'] = min(1.0, 0.60 + 0.20 * (len(rec['identifiers']) - 1))
                            reuse_events.append({
                                'source_seq': src_seq,
                                'reuse_seq': seq,
                                'target_id': target_id,
                                'identifier': key,
                                'label': 'positive_weak',
                            })
                operator_seen.add(key)
            continue

        if role != 'assistant':
            continue

        targets = cand_by_seq.get(seq) or [(seq, text)]
        for target_id, target_text in targets:
            for _, key, _ in extract_normalized_identifiers(target_text):
                if key in operator_seen:
                    continue
                bucket = introduced.setdefault(key, [])
                if (seq, target_id) not in bucket:
                    bucket.append((seq, target_id))

    if candidates is not None:
        for idx, cand in enumerate(candidates):
            cid = cand.get('id', idx)
            reuse_map.setdefault(cid, {'label': 'unknown', 'score': 0.0, 'identifiers': []})
    return reuse_map, reuse_events


def _detect_resolutions(items, id_sets, word_sets, events=None):
    """Détecte quels indices sont des blocages actifs expirés ou questions résolues."""
    n = len(items)
    blocker_flags = [bool(_BLOCKER_PAT.search(it['masked'])) for it in items]
    question_flags = [bool(_QUESTION_PAT.search(it['masked'])) for it in items]
    resolved_blocker = [False] * n
    resolved_question = [False] * n

    observations = [
        (items[k]['seq'], items[k]['role'], items[k]['masked'], id_sets[k], word_sets[k])
        for k in range(n)
    ]
    for ev in (events or ()):
        if not isinstance(ev, dict) or not _valid_seq(ev.get('seq')):
            continue
        masked_ev = secret_patterns.redact(ev.get('text') or '')
        ids_ev = frozenset(key for _, key, _ in extract_normalized_identifiers(masked_ev))
        words_ev = _word_tokens(masked_ev)
        observations.append((ev['seq'], ev.get('role', 'assistant'), masked_ev, ids_ev, words_ev))
    observations.sort(key=lambda obs: obs[0])

    for i in range(n):
        if not blocker_flags[i] and not question_flags[i]:
            continue
        seq_i = items[i]['seq']
        ids_i = id_sets[i]
        words_i = word_sets[i]
        for obs_seq, obs_role, obs_masked, obs_ids, obs_words in observations:
            if obs_seq <= seq_i:
                continue
            shared = bool(ids_i & obs_ids) if (ids_i and obs_ids) else False
            no_id_match = (not ids_i) and (obs_seq == seq_i + 1 or len(words_i & obs_words) >= 2)
            if blocker_flags[i] and _RESOLUTION_PAT.search(obs_masked):
                if shared or no_id_match:
                    resolved_blocker[i] = True
            if question_flags[i] and obs_role == 'operator':
                if shared or (no_id_match and _ANSWER_PAT.search(obs_masked)):
                    resolved_question[i] = True
            if resolved_blocker[i] and resolved_question[i]:
                break
    return blocker_flags, resolved_blocker, question_flags, resolved_question


def _mandatory_tier(masked_text, is_blocker, is_resolved):
    """Retourne un niveau de priorité (0, 1, 2) selon l'allowlist stricte, sinon None."""
    if _INTERDIT_PAT.search(masked_text) and _NEGATION_PAT.search(masked_text):
        return 0
    if is_blocker and not is_resolved:
        return 1
    if _DECISION_PAT.search(masked_text):
        return 2
    return None


def _jaccard(a, b):
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    return inter / float(len(a | b))


def _normalize_candidates(candidates):
    norm = []
    for idx, cand in enumerate(candidates or ()):
        text = cand.get('text') or ''
        seq = cand.get('seq', idx)
        if not _valid_seq(seq):
            seq = idx
        toks = cand.get('estimated_tokens')
        est = toks if isinstance(toks, int) and not isinstance(toks, bool) and toks > 0 else _estimated_tokens(text)
        norm.append({
            'orig_idx': idx,
            'id': cand.get('id', idx),
            'seq': seq,
            'role': cand.get('role', 'assistant'),
            'text': text,
            'masked': secret_patterns.redact(text),
            'estimated_tokens': est,
        })
    return norm


def _compute_structural_features(items, events=None, recency_half_life=DEFAULT_RECENCY_HALF_LIFE):
    n = len(items)
    if n == 0:
        return {}
    id_lists = [extract_normalized_identifiers(it['masked']) for it in items]
    id_sets = [frozenset(key for _, key, _ in lst) for lst in id_lists]
    word_sets = [_word_tokens(it['masked']) for it in items]

    df = Counter()
    for s in id_sets:
        for key in s:
            df[key] += 1
    log_denom = math.log(n + 1.0)
    idf_map = {
        key: math.log((n + 1.0) / (freq + 0.5)) / max(log_denom, 1e-6)
        for key, freq in df.items()
    }

    sorted_order = sorted(range(n), key=lambda i: (items[i]['seq'], str(items[i]['id'])))
    rank_from_end = {idx: (n - 1 - pos) for pos, idx in enumerate(sorted_order)}

    blocker_flags, resolved_blockers, question_flags, resolved_questions = _detect_resolutions(
        [items[i] for i in sorted_order],
        [id_sets[i] for i in sorted_order],
        [word_sets[i] for i in sorted_order],
        events=events,
    )
    blocker_by_idx = {sorted_order[pos]: blocker_flags[pos] for pos in range(n)}
    res_blocker_by_idx = {sorted_order[pos]: resolved_blockers[pos] for pos in range(n)}
    question_by_idx = {sorted_order[pos]: question_flags[pos] for pos in range(n)}
    res_question_by_idx = {sorted_order[pos]: resolved_questions[pos] for pos in range(n)}

    reuse_map, reuse_events = detect_operator_reuse(events, candidates=items) if events else ({}, [])

    feats = {}
    prev_words = frozenset()
    for pos, idx in enumerate(sorted_order):
        it = items[idx]
        dist = rank_from_end[idx]
        recency = math.exp(-dist * math.log(2.0) / max(recency_half_life, 0.5))
        id_rarity = min(1.0, sum(idf_map[k] for k in id_sets[idx]) / 2.2) if id_sets[idx] else 0.0
        has_verdict = 1.0 if _VERDICT_PAT.search(it['masked']) else 0.0
        is_blocker = blocker_by_idx[idx]
        is_resolved_b = res_blocker_by_idx[idx]
        blocker_s = (0.20 if is_resolved_b else 1.0) if is_blocker else 0.0
        is_q = question_by_idx[idx]
        is_res_q = res_question_by_idx[idx]
        question_s = (0.15 if is_res_q else 0.85) if is_q else 0.0
        topic_shift = (1.0 - _jaccard(word_sets[idx], prev_words)) if pos > 0 and word_sets[idx] else 0.35
        prev_words = word_sets[idx] or prev_words
        has_substance = bool(id_sets[idx] or has_verdict or is_blocker or is_q or len(word_sets[idx]) >= 6)

        tier = _mandatory_tier(it['masked'], is_blocker, is_resolved_b)
        reuse_rec = reuse_map.get(it['id'], {'label': 'unknown', 'score': 0.0, 'identifiers': []})
        structural = (
            0.14 * recency
            + 0.32 * id_rarity
            + 0.24 * has_verdict
            + 0.38 * blocker_s
            + 0.28 * question_s
            + (0.10 * topic_shift if has_substance else 0.0)
        )
        feats[idx] = {
            'recency': round(recency, 4),
            'identifier_score': round(id_rarity, 4),
            'verdict_score': has_verdict,
            'blocker_score': blocker_s,
            'blocker_resolved': is_resolved_b,
            'question_score': question_s,
            'topic_transition': round(topic_shift, 4),
            'structural_score': round(structural, 4),
            'reuse_score': round(float(reuse_rec['score']), 4),
            'reuse_label': reuse_rec['label'],
            'mandatory_tier': tier,
            'words': word_sets[idx],
            'id_count': len(id_sets[idx]),
        }
    return {'by_idx': feats, 'reuse_events': reuse_events}


def _pack_report(items, feats_by_idx, selected_indices, budget_tokens, noise_dropped, weights,
                 *, scorer_version=SCORER_VERSION):
    selected_set = set(selected_indices)
    chrono_selected = sorted(selected_indices, key=lambda i: (items[i]['seq'], str(items[i]['id'])))
    chrono_dropped = sorted(
        (i for i in range(len(items)) if i not in selected_set),
        key=lambda i: (items[i]['seq'], str(items[i]['id'])),
    )

    def row(i, decision):
        it = items[i]
        f = feats_by_idx[i]
        return {
            'id': it['id'],
            'seq': it['seq'],
            'text': it['masked'],
            'estimated_tokens': it['estimated_tokens'],
            'text_score': f['text_score'],
            'structural_score': f['structural_score'],
            'reuse_score': f['reuse_score'],
            'reuse_label': f['reuse_label'],
            'redundancy_penalty': f['redundancy_penalty'],
            'mandatory': f['mandatory_tier'] is not None,
            'mandatory_tier': f['mandatory_tier'],
            'utility': f['utility'],
            'density': f['density'],
            'decision': decision,
            'reason': f['reason'],
        }

    retained = [row(i, 'keep') for i in chrono_selected]
    dropped = [row(i, 'drop') for i in chrono_dropped]
    used_tokens = sum(items[i]['estimated_tokens'] for i in chrono_selected)
    mandatory_count = sum(1 for i in chrono_selected if feats_by_idx[i]['mandatory_tier'] is not None)
    return {
        'scorer_version': scorer_version,
        'budget_tokens': budget_tokens,
        'used_tokens': used_tokens,
        'retained_count': len(retained),
        'dropped_count': len(dropped),
        'mandatory_count': mandatory_count,
        'noise_dropped_count': len(noise_dropped),
        'retained': retained,
        'dropped': dropped,
    }


def select_candidates(candidates, *, budget_tokens, events=None, p_text_map=None,
                      noise_floor=DEFAULT_NOISE_FLOOR,
                      mandatory_budget_share=DEFAULT_MANDATORY_SHARE,
                      redundancy_cap=DEFAULT_REDUNDANCY_CAP,
                      recency_half_life=DEFAULT_RECENCY_HALF_LIFE,
                      weights=None):
    """Sélectionne les candidats sous contrainte de budget en tokens (sans % fixe).

    - Impératifs (allowlist stricte, blocages non expirés) protégés jusqu'à mandatory_budget_share.
    - Aucune réduction artificielle si tous les candidats éligibles tiennent dans budget_tokens.
    - Sinon, sélection gloutonne par gain marginal / coût en tokens avec pénalité de redondance
      plafonnée à redundancy_cap, puis restitution dans l'ordre chronologique.
    """
    if isinstance(budget_tokens, bool) or not isinstance(budget_tokens, int) or budget_tokens < 0:
        raise ValueError('budget_tokens : entier >= 0 requis')
    items = _normalize_candidates(candidates)
    if not items:
        return _pack_report(items, {}, [], budget_tokens, set(), DEFAULT_WEIGHTS)

    w = dict(DEFAULT_WEIGHTS)
    if weights:
        w.update(weights)
    p_map = p_text_map or {}
    comp = _compute_structural_features(items, events=events, recency_half_life=recency_half_life)
    feats = comp['by_idx']

    eligible = []
    noise_dropped = set()
    for i, it in enumerate(items):
        f = feats[i]
        t_score = float(p_map.get(it['id'], 0.0))
        utility = w['text'] * t_score + w['structural'] * f['structural_score'] + w['reuse'] * f['reuse_score']
        f['text_score'] = round(t_score, 4)
        f['utility'] = round(utility, 4)
        f['redundancy_penalty'] = 0.0
        f['density'] = round(max(0.0, utility) / it['estimated_tokens'], 6)
        if f['mandatory_tier'] is None and utility < noise_floor:
            noise_dropped.add(i)
            f['reason'] = 'noise_below_floor'
        else:
            eligible.append(i)
            f['reason'] = 'eligible'

    eligible_tokens = sum(items[i]['estimated_tokens'] for i in eligible)
    if eligible_tokens <= budget_tokens:
        for i in eligible:
            tier = feats[i]['mandatory_tier']
            feats[i]['reason'] = 'fits_budget_mandatory' if tier is not None else 'fits_budget'
        return _pack_report(items, feats, eligible, budget_tokens, noise_dropped, w)

    selected = []
    selected_set = set()
    used_tokens = 0
    mandatory_cap = int(budget_tokens * mandatory_budget_share)

    mandatory_pool = sorted(
        (i for i in eligible if feats[i]['mandatory_tier'] is not None),
        key=lambda i: (feats[i]['mandatory_tier'], -items[i]['seq'], -feats[i]['utility'], str(items[i]['id'])),
    )
    for i in mandatory_pool:
        cost = items[i]['estimated_tokens']
        if used_tokens + cost <= mandatory_cap:
            selected.append(i)
            selected_set.add(i)
            used_tokens += cost
            feats[i]['reason'] = 'mandatory_allowlist'

    # Mise à jour incrémentale de la similarité max envers les déjà sélectionnés : O(N * K).
    max_sim = {i: 0.0 for i in eligible if i not in selected_set}
    for s_idx in selected:
        w_s = feats[s_idx]['words']
        for i in max_sim:
            sim = _jaccard(w_s, feats[i]['words'])
            if sim > max_sim[i]:
                max_sim[i] = sim

    while True:
        best_i = None
        best_key = None
        for i, sim in max_sim.items():
            cost = items[i]['estimated_tokens']
            if used_tokens + cost > budget_tokens:
                continue
            red = min(redundancy_cap, sim)
            marg = max(0.0, feats[i]['utility'] - w['redundancy'] * red)
            dens = marg / cost
            # Départage déterministe par densité, utilité, récence puis id (invariant par permutation).
            key = (dens, feats[i]['utility'], items[i]['seq'])
            cid_i = str(items[i]['id'])
            if best_key is None or key > best_key or (key == best_key and cid_i < str(items[best_i]['id'])):
                best_key = key
                best_i = i
        if best_i is None:
            break
        red_best = min(redundancy_cap, max_sim[best_i])
        feats[best_i]['redundancy_penalty'] = round(red_best, 4)
        feats[best_i]['density'] = round(best_key[0], 6)
        feats[best_i]['reason'] = (
            'mandatory_density' if feats[best_i]['mandatory_tier'] is not None else 'density_selected'
        )
        selected.append(best_i)
        selected_set.add(best_i)
        used_tokens += items[best_i]['estimated_tokens']
        del max_sim[best_i]
        w_best = feats[best_i]['words']
        for j in max_sim:
            sim = _jaccard(w_best, feats[j]['words'])
            if sim > max_sim[j]:
                max_sim[j] = sim

    for i in max_sim:
        cost = items[i]['estimated_tokens']
        red = min(redundancy_cap, max_sim[i])
        feats[i]['redundancy_penalty'] = round(red, 4)
        feats[i]['density'] = round(max(0.0, feats[i]['utility'] - w['redundancy'] * red) / cost, 6)
        feats[i]['reason'] = 'over_budget' if used_tokens + cost > budget_tokens else 'lower_density'

    return _pack_report(items, feats, selected, budget_tokens, noise_dropped, w)


def rank_bm25_mmr(candidates, *, budget_tokens, query_terms=None, lambda_mmr=0.7,
                  recency_half_life=DEFAULT_RECENCY_HALF_LIFE):
    """Baseline frugale stdlib : BM25 lexical + recency + MMR (Maximal Marginal Relevance).

    Sélectionne sous budget_tokens et restitue dans l'ordre chronologique.
    """
    if isinstance(budget_tokens, bool) or not isinstance(budget_tokens, int) or budget_tokens < 0:
        raise ValueError('budget_tokens : entier >= 0 requis')
    items = _normalize_candidates(candidates)
    if not items:
        return _pack_report(items, {}, [], budget_tokens, set(), DEFAULT_WEIGHTS, scorer_version='bm25-mmr')

    n = len(items)
    doc_lists = [
        [w for w in _WORD_RE.findall(it['masked'].lower()) if w not in _STOPWORDS]
        for it in items
    ]
    doc_sets = [frozenset(dl) for dl in doc_lists]
    avgdl = sum(len(dl) for dl in doc_lists) / float(n) if n else 1.0
    avgdl = max(avgdl, 1.0)

    df = Counter()
    for ds in doc_sets:
        for tok in ds:
            df[tok] += 1

    sorted_order = sorted(range(n), key=lambda i: (items[i]['seq'], str(items[i]['id'])))
    if query_terms is None:
        tail_tokens = []
        for idx in sorted_order[-3:]:
            tail_tokens.extend(doc_lists[idx])
        q_counts = Counter(tail_tokens)
        q_terms = [tok for tok, _ in q_counts.most_common(24)]
    else:
        q_terms = [str(t).lower() for t in query_terms if str(t).strip()]
    q_set = frozenset(q_terms)

    k1, b = 1.5, 0.75
    raw_bm25 = []
    for i in range(n):
        tf = Counter(doc_lists[i])
        dl = max(len(doc_lists[i]), 1)
        score = 0.0
        for term in q_set:
            f = tf.get(term, 0)
            if f == 0:
                continue
            idf = math.log(1.0 + (n - df.get(term, 0) + 0.5) / (df.get(term, 0) + 0.5))
            score += idf * (f * (k1 + 1.0)) / (f + k1 * (1.0 - b + b * dl / avgdl))
        raw_bm25.append(score)

    max_bm25 = max(raw_bm25) if raw_bm25 else 0.0
    rank_from_end = {idx: (n - 1 - pos) for pos, idx in enumerate(sorted_order)}
    feats = {}
    for i in range(n):
        bm_norm = (raw_bm25[i] / max_bm25) if max_bm25 > 0.0 else 0.0
        recency = math.exp(-rank_from_end[i] * math.log(2.0) / max(recency_half_life, 0.5))
        rel = 0.65 * bm_norm + 0.35 * recency
        feats[i] = {
            'text_score': round(bm_norm, 4),
            'structural_score': round(recency, 4),
            'reuse_score': 0.0,
            'reuse_label': 'unknown',
            'redundancy_penalty': 0.0,
            'mandatory_tier': None,
            'utility': round(rel, 4),
            'density': round(rel / items[i]['estimated_tokens'], 6),
            'reason': 'bm25_candidate',
            'words': doc_sets[i],
        }

    total_tokens = sum(it['estimated_tokens'] for it in items)
    if total_tokens <= budget_tokens:
        for i in range(n):
            feats[i]['reason'] = 'fits_budget'
        return _pack_report(items, feats, list(range(n)), budget_tokens, set(), DEFAULT_WEIGHTS, scorer_version='bm25-mmr')

    selected = []
    used_tokens = 0
    max_sim = {i: 0.0 for i in range(n)}
    while max_sim:
        best_i = None
        best_key = None
        for i, sim in max_sim.items():
            cost = items[i]['estimated_tokens']
            if used_tokens + cost > budget_tokens:
                continue
            mmr = lambda_mmr * feats[i]['utility'] - (1.0 - lambda_mmr) * sim
            dens = max(0.0, mmr) / cost
            key = (dens, feats[i]['utility'], items[i]['seq'])
            cid_i = str(items[i]['id'])
            if best_key is None or key > best_key or (key == best_key and cid_i < str(items[best_i]['id'])):
                best_key = key
                best_i = i
        if best_i is None:
            break
        feats[best_i]['redundancy_penalty'] = round(max_sim[best_i], 4)
        feats[best_i]['density'] = round(best_key[0], 6)
        feats[best_i]['reason'] = 'bm25_mmr_selected'
        selected.append(best_i)
        used_tokens += items[best_i]['estimated_tokens']
        del max_sim[best_i]
        w_best = feats[best_i]['words']
        for j in max_sim:
            sim = _jaccard(w_best, feats[j]['words'])
            if sim > max_sim[j]:
                max_sim[j] = sim

    for i in max_sim:
        feats[i]['redundancy_penalty'] = round(max_sim[i], 4)
        feats[i]['reason'] = 'over_budget'
    return _pack_report(items, feats, selected, budget_tokens, set(), DEFAULT_WEIGHTS, scorer_version='bm25-mmr')


def prioritize_jobs(jobs, events=None, *, mode='hybrid', p_text_map=None, noise_floor=0.08):
    """Ordonne les jobs d'extraction AFM local sans coupure fixe en %.

    mode ∈ {'hybrid', 'bm25_mmr'}.
    Rend (ordered_kept_jobs, filtered_out_jobs) où les morceaux à bruit franc
    (non impératifs et utility < noise_floor) sont isolés sans être perdus silencieusement.
    """
    if mode not in ('hybrid', 'bm25_mmr'):
        raise ValueError('mode prefilter inconnu : %r' % (mode,))
    if not jobs:
        return [], []
    candidates = []
    for idx, (morceau, parts) in enumerate(jobs):
        seqs = [s for s, _ in parts if _valid_seq(s)]
        candidates.append({
            'id': 'job:%d' % idx,
            'seq': max(seqs) if seqs else idx,
            'text': morceau,
            'role': 'assistant',
        })

    items = _normalize_candidates(candidates)
    huge_budget = sum(it['estimated_tokens'] for it in items) + 1
    if mode == 'hybrid':
        report = select_candidates(
            candidates,
            budget_tokens=huge_budget,
            events=events,
            p_text_map=p_text_map,
            noise_floor=noise_floor,
        )
    else:
        report = rank_bm25_mmr(candidates, budget_tokens=huge_budget)

    by_id = {row['id']: row for row in report['retained'] + report['dropped']}
    kept_ranked = []
    filtered_out = []
    for idx, job in enumerate(jobs):
        cid = 'job:%d' % idx
        row = by_id[cid]
        if mode == 'hybrid' and not row['mandatory'] and row['utility'] < noise_floor:
            filtered_out.append(job)
            continue
        tier_rank = row['mandatory_tier'] if row['mandatory'] else 9
        kept_ranked.append((
            0 if row['mandatory'] else 1,
            tier_rank,
            -row['density'],
            -row['utility'],
            -row['seq'],
            str(row['id']),
            job,
        ))
    kept_ranked.sort(key=lambda t: t[:6])
    return [t[6] for t in kept_ranked], filtered_out
