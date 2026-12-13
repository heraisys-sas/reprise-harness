"""Faits côté assistant (#335, lot 4) : extraction classée par AFM local, PCC en relais (#334).

Le bloc <assistant-facts> du checkpoint complète les tours opérateur verbatim et le
registre : verdicts de tests, blocages et effets incertains énoncés par l'assistant
(banc #328 : 0/15 sans ce bloc ; 93 % de rappel par PCC contre 49 % par l'AFM local).

Principe : l'AFM/PCC CLASSE, jamais ne reformule. Chaque fait est une citation exacte
d'une phrase du texte source — vérifiée mécaniquement (sous-chaîne de l'espace
normalisé du morceau) ; un énoncé non verbatim est écarté, compté dans `dropped`,
jamais stocké. Les secrets sont masqués (handoff_checkpoint.redact) avant tout retour ;
la bibliothèque re-déduit (idempotent) à l'insertion.

Préférence d'autonomie (#324) : modèle local `system` (fm respond, direct) par défaut ;
PCC seulement si le relais Terminal (#334) répond — le relais vivant est le signal de
consentement de l'opérateur, qui l'a lancé. 'auto' choisit ainsi. Un seul appel par
morceau, en série ; pas de thread, pas de file. Avec PCC, les tours courts consécutifs
sont regroupés dans des morceaux de MORCEAU_CHARS (24 000 car.), consigne et schéma propres
(PCC_MAX_ITEMS faits, PCC_CALL_TIMEOUT_S) ; l'AFM local garde un appel par tour
(regrouper y dégrade les citations exactes, mesure du 08/12). La citation reste
vérifiée tour par tour.

Échec d'extraction : status 'failed' avec la cause nommée ; le checkpoint reste sain
(tours opérateur, registre et reçus sont déterministes), le bloc faits est simplement
absent. Aucun repli implicite entre modèles : 'auto' le fait une fois, avant l'appel.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import time

import handoff_checkpoint as hc
import handoff_prefilter as prefilter_mod
import terminal_relay

SCHEMA = str(Path(__file__).resolve().parent / 'assistant-facts.schema.json')          # AFM local : 12 faits
LOCAL_NARROW_SCHEMA = str(Path(__file__).resolve().parent / 'assistant-facts-local-narrow.schema.json')  # AFM local étroit (#405)
PCC_SCHEMA = str(Path(__file__).resolve().parent / 'assistant-facts-pcc.schema.json')  # PCC : PCC_MAX_ITEMS
MORCEAU_CHARS = 24000           # PCC : ~8 000 tokens par appel (fenêtre 32 768 avec consigne, schéma et
                                # jusqu'à PCC_MAX_ITEMS faits en sortie) ; 6 600 au spike, taille de l'AFM
                                # gardée par défaut (décision opérateur 09/12, #335)
PCC_MAX_ITEMS = 100             # PCC : plafond de garde seulement, le tri se fait dans select() ; 84 réponses
                                # sur 103 touchaient l'ancien plafond de 12 (banc #352, 09/12)
PCC_CALL_TIMEOUT_S = 240        # PCC : délai par appel, sous le plafond de 300 s du relais (CAPS)
LOCAL_MORCEAU_CHARS = 2000      # AFM local : morceaux courts coupés entre phrases (mesure du 08/12, #335)
LOCAL_SHORT_MORCEAU_CHARS = 800 # AFM local étroit (#405) : segments plus courts contre les délais 180 s
_PHRASE = re.compile(r'(?<=[.!?…])\s+|\n+')
FACTS_BUDGET_CHARS = 16200      # 20 % de max_chars=81000 (plancher du service : FACTS_MIN_SHARE) (#335, 09/12)
# Verdicts, blocages et états (fait, incertain) d'abord : c'est la vocation du bloc ; interdits et
# décisions viennent surtout de l'opérateur, déjà verbatim dans le checkpoint. L'ancien ordre
# (interdit d'abord) ne gardait aucun 'fait' au budget : jeu tenu à part 1/9 → 4/9 sur le cache
# du banc #352 (S1-S3, 09/12) (décision opérateur 09/12, #335).
PRIORITY = {'fait': 0, 'incertain': 1, 'interdit': 2, 'decision': 3, 'correction': 4,
            'question_ouverte': 5, 'consigne': 6}
LOCAL_CALL_TIMEOUT_S = 30       # AFM local : délai par appel (normal 4-7 s ; boucle de répétition sinon)
SPLIT_MIN_CHARS = 400           # en dessous, pas de reprise coupée en deux
LOCAL_TIME_S = 480              # AFM local : temps maximal d'extraction (décision opérateur 08/12, #335)
LOCAL_PARALLEL = 2              # AFM local : concurrence bornée (#405, même plafond validé que #385)
MAX_FAILURES = 3                # échecs consécutifs (délai, JSON invalide) qui arrêtent l'extraction
MAX_SKIPPED_DETAILS = 20        # nombre maximal de détails d'échec retournés (#405)
SPREAD = 4                      # tranches de la plage, servies à tour de rôle (récente d'abord)
KINDS = ('interdit', 'decision', 'consigne', 'correction', 'question_ouverte', 'incertain', 'fait')
NARROW_KINDS = ('fait', 'incertain')
MODELS = ('none', 'system', 'pcc', 'auto')
PREFILTERS = ('none', 'hybrid', 'bm25_mmr')
SELECT_RANKERS = ('spread', 'density_quartiles')
_LOCAL_SLOTS = threading.BoundedSemaphore(LOCAL_PARALLEL)
INSTRUCTIONS = (
    "Tu extrais des faits d'un extrait de session d'agent de code, pour un checkpoint de "
    "passage. Ne garder que l'utile au reprise du travail : verdicts de tests et leur "
    "statut, blocages et erreurs bloquantes, effets incertains, décisions, corrections et "
    "interdits énoncés. Rends au plus 12 objets {kind, statement, negated, source}. "
    "kind ∈ interdit|decision|consigne|correction|question_ouverte|incertain|fait. "
    "statement = citation EXACTE d'une phrase du texte, jamais reformulée, dans sa langue "
    "d'origine, termes techniques, chemins et valeurs intacts. source = \"assistant\". "
    "negated = true si la phrase énonce une interdiction ou une négation. "
    "Rien d'utile : liste vide. Réponds uniquement avec le JSON du schéma."
)
LOCAL_NARROW_INSTRUCTIONS = (
    "Tu extrais des faits d'un court extrait de session d'agent de code, pour un checkpoint "
    "de passage. Garde uniquement : verdicts de tests et leur statut, blocages et erreurs "
    "bloquantes (kind=\"fait\"), ou effets incertains (kind=\"incertain\"). Rends au plus "
    "6 objets {kind, statement, source}. kind ∈ fait|incertain. statement = citation EXACTE "
    "d'une phrase du texte, jamais reformulée, dans sa langue d'origine, termes techniques, "
    "chemins et valeurs intacts. source = \"assistant\". Rien d'utile : liste vide. "
    "Réponds uniquement avec le JSON du schéma."
)
# AFM local : INSTRUCTIONS inchangée (clés de cache et mesures du 08/12 conservées). PCC : tous les
# faits utiles, sans le plafond de 12 hérité de l'AFM.
PCC_INSTRUCTIONS = INSTRUCTIONS.replace(
    "Rends au plus 12 objets", "Rends tous les faits utiles du texte, au plus %d objets" % PCC_MAX_ITEMS)
assert PCC_INSTRUCTIONS != INSTRUCTIONS
_WS = re.compile(r'\s+')


def _norm(text):
    return _WS.sub(' ', text).strip()


def _sanitize_reason(reason):
    if reason is None:
        return 'inconnu'
    text = hc.redact(str(reason)).strip()
    return text[:200] or 'inconnu'


def _safe_relay_reason(exc):
    """Cause normalisée sans exposer stderr ni reason brut du relais (#405, revue #410)."""
    if isinstance(exc, terminal_relay.Timeout):
        return 'délai dépassé'
    if isinstance(exc, terminal_relay.Unavailable):
        return 'relais injoignable'
    if isinstance(exc, terminal_relay.Refused):
        return 'refus du relais'
    if isinstance(exc, terminal_relay.ActionFailed):
        code = (exc.response or {}).get('exit')
        if isinstance(code, int) and not isinstance(code, bool):
            return 'action échouée (code %d)' % code
        return 'action échouée'
    return 'erreur relais'


def morceaux(text, limit=MORCEAU_CHARS):
    """Découpe ≤ limit caractères, en fin de ligne quand il en existe une."""
    text = text.strip()
    if len(text) <= limit:
        return [text] if text else []
    out, pos = [], 0
    while pos < len(text):
        cut = min(pos + limit, len(text))
        if cut < len(text):
            newline = text.rfind('\n', pos, cut)
            if newline > pos:
                cut = newline
        piece = text[pos:cut].strip()
        if piece:
            out.append(piece)
        pos = cut
    return out


_now = time.monotonic
CACHE_DIR = None                # faits validés et masqués par morceau (forks, reprises) ; posé par le serveur
CACHE_DAYS = 14                 # rétention (#335, 08/12)
CACHE_FORMAT = 2                # v2 : faits déjà validés (verbatim) et masqués, jamais la réponse brute
PRUNE_EVERY_S = 3600            # purge de rétention aussi en fonctionnement continu (revue #392 I-06)
_prune_state = {'at': None}
_prune_lock = threading.Lock()


def _cache_dir():
    """Dossier privé du cache, ou None s'il n'est pas sûr (lien symbolique, autre propriétaire) :
    créé en 0700 ; un dossier existant est ramené à 0700 (revue #392 I-03)."""
    if CACHE_DIR is None:
        return None
    path = Path(CACHE_DIR)
    try:
        if path.is_symlink():
            return None
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        info = path.stat()
        if info.st_uid != os.getuid():
            return None
        if stat.S_IMODE(info.st_mode) != 0o700:
            os.chmod(path, 0o700)
        return path
    except OSError:
        return None


def _instructions(model, local_narrow=False):
    if model == 'pcc':
        return PCC_INSTRUCTIONS
    return LOCAL_NARROW_INSTRUCTIONS if local_narrow else INSTRUCTIONS


def _cache_key(model, morceau, parts, local_narrow=False):
    shape = ','.join(str(len(part)) for _, part in parts)
    blob = '%s\0%s\0%s\0%s\0%s' % (
        CACHE_FORMAT, model, _instructions(model, local_narrow=local_narrow), shape, morceau)
    return hashlib.sha256(blob.encode('utf-8')).hexdigest() + '.json'


def _cache_get(model, morceau, parts, local_narrow=False):
    """Entrée {'facts': [{'part', 'kind', 'text'}], 'dropped'} ou None ; lecture sans suivre de lien."""
    folder = _cache_dir()
    if folder is None:
        return None
    try:
        fd = os.open(
            str(folder / _cache_key(model, morceau, parts, local_narrow=local_narrow)),
            os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0),
        )
    except OSError:
        return None
    try:
        with os.fdopen(fd, 'r', encoding='utf-8') as handle:
            entry = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(entry, dict) or entry.get('v') != CACHE_FORMAT or not isinstance(entry.get('facts'), list):
        return None
    return entry


def _cache_put(model, morceau, parts, entry, local_narrow=False):
    """Écriture atomique (fichier temporaire 0600 puis os.replace) ; un échec est sans effet."""
    folder = _cache_dir()
    if folder is None:
        return
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(dir=str(folder), prefix='.tmp-', suffix='.json')
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(dict(entry, v=CACHE_FORMAT), handle, ensure_ascii=False)
        os.replace(tmp, str(folder / _cache_key(model, morceau, parts, local_narrow=local_narrow)))
        tmp = None
    except OSError:
        pass
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def cache_prune(now=None):
    """Retire les entrées plus vieilles que CACHE_DAYS (et les temporaires orphelins) ; rend le nombre."""
    folder = _cache_dir()
    if folder is None:
        return 0
    limit = (now or time.time()) - CACHE_DAYS * 86400
    removed = 0
    for path in list(folder.glob('*.json')) + list(folder.glob('.tmp-*')):
        try:
            if path.lstat().st_mtime < limit:
                path.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def _maybe_prune():
    """Purge au plus une fois par PRUNE_EVERY_S, même sans redémarrage du serveur."""
    with _prune_lock:
        now = time.time()
        if _prune_state['at'] is not None and now - _prune_state['at'] < PRUNE_EVERY_S:
            return
        _prune_state['at'] = now
    cache_prune(now)


def _valid_seq(seq):
    return isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0


def spread_order(n, spread=SPREAD):
    """Ordre de lecture de n morceaux : SPREAD tranches servies à tour de rôle, chacune de sa fin
    vers son début, la plus récente d'abord — un arrêt au temps maximal laisse une couverture
    répartie sur toute la plage au lieu de son seul début."""
    size = -(-n // spread) if n else 0
    tranches = [list(range(min(n, (k + 1) * size) - 1, k * size - 1, -1)) for k in range(spread)][::-1]
    out = []
    for step in range(size):
        out.extend(t[step] for t in tranches if step < len(t))
    return out


def morceaux_phrases(text, limit=LOCAL_MORCEAU_CHARS):
    """Découpe ≤ limit caractères entre deux phrases ; la dernière phrase d'un morceau ouvre le
    suivant, pour qu'aucune phrase (donc aucun fait) ne soit coupée. Une phrase seule plus longue
    que limit est découpée par morceaux() (cas inévitable)."""
    sentences = []
    for sentence in _PHRASE.split(text.strip()):
        sentence = sentence.strip()
        if sentence:
            sentences.extend(morceaux(sentence, limit) if len(sentence) > limit else [sentence])
    out, cur = [], []
    for sentence in sentences:
        if cur and len(' '.join(cur + [sentence])) > limit:
            out.append(' '.join(cur))
            last = cur[-1]
            cur = [last] if len(last) + len(sentence) + 1 <= limit else []
        cur.append(sentence)
    if cur:
        out.append(' '.join(cur))
    return out


def groupes(texts, limit=MORCEAU_CHARS, grouper=True):
    """Morceaux d'appel : tours assistant consécutifs concaténés jusqu'à limit caractères ; un tour
    plus long est découpé par morceaux(). Rend [(texte, [(seq, partie)])] : chaque partie garde son
    seq pour attribuer le fait au bon tour (#335, décision opérateur 08/12)."""
    out, cur, size = [], [], 0
    for seq, text in texts:
        for part in (morceaux(text, limit) if grouper else morceaux_phrases(text, limit)):
            if cur and (not grouper or size + len(part) + 2 > limit):
                out.append(cur)
                cur, size = [], 0
            cur.append((seq, part))
            size += len(part) + 2
    if cur:
        out.append(cur)
    return [('\n\n'.join(p for _, p in group), group) for group in out]


_NEGATION = re.compile(r"\b(ne|n'|n’|pas|jamais|aucun|aucune|interdit|interdite|interdiction|défendu|"
                       r"proscrit|refus|refuser|sans|never|not|no|don't|do not|must not|mustn't|forbidden)\b",
                       re.IGNORECASE)


def _guard_kind(kind, statement, negated):
    """« interdit » exige une négation déclarée ET présente dans la citation ; sinon le fait
    est gardé comme simple « fait » (une consigne cachée ne fabrique pas d'interdit, #395 09/12)."""
    if kind == 'interdit' and not (negated is True and _NEGATION.search(statement)):
        return 'fait'
    return kind


_MARKUP = re.compile(r'[*_`]+')


def _norm_quote(text):
    """Comparaison verbatim insensible aux marques Markdown (*, _, `) que l'AFM retire souvent :
    les mots restent exigés à l'identique (mesure du 09/12 : 1 rejet sur 4 venait de là)."""
    return _WS.sub(' ', _MARKUP.sub('', text)).strip()


def _validate(batch, parts, allowed_kinds=KINDS):
    """Faits d'une réponse : type, source, citation exacte d'UN tour (index de partie) ;
    texte aplati puis masqué. Rend ([{'part', 'kind', 'text'}], écartés)."""
    out, dropped = [], 0
    normed = [_norm_quote(part) for _, part in parts]
    for fact in batch:
        statement, kind = fact.get('statement'), fact.get('kind')
        if kind not in allowed_kinds or fact.get('source') != 'assistant' \
                or not isinstance(statement, str) or not statement.strip():
            dropped += 1
            continue
        needle = _norm_quote(statement)
        index = next((i for i, text in enumerate(normed) if needle in text), None)
        if index is None:                       # garde verbatim mécanique, par tour
            dropped += 1
            continue
        clean = re.sub(r'[\r\n]+', ' ', statement).strip()
        out.append({'part': index, 'kind': _guard_kind(kind, clean, fact.get('negated', False)),
                    'text': hc.redact(clean)})
    return out, dropped


def _parse_batch(raw):
    """Batch de faits depuis la sortie fm (JSON direct ou objet noyé dans du texte)."""
    if isinstance(raw, dict):
        batch = raw
    elif isinstance(raw, str):
        try:
            batch = json.loads(raw)
        except ValueError:
            start, end = raw.find('{'), raw.rfind('}')
            if start < 0 or end <= start:
                return None, 'sortie fm non JSON'
            try:
                batch = json.loads(raw[start:end + 1])
            except ValueError:
                return None, 'sortie fm non JSON'
    else:
        return None, 'sortie fm de type inattendu'
    facts = batch.get('facts') if isinstance(batch, dict) else None
    if not isinstance(facts, list):
        return None, 'batch sans liste facts'
    return [f for f in facts if isinstance(f, dict)], None


def pcc_prefilter_texts(texts, events, share):
    """Pré-filtre avant PCC (essai #402 du 10/12, option désactivée par défaut) : ne garde que les
    phrases assistant les mieux notées par le scoreur #406 (hybride, sans modèle), à hauteur de
    `share` des caractères, dans leur ordre d'origine. Chaque phrase reste une sous-chaîne exacte de
    son tour, donc la garde verbatim est inchangée. Rend (textes [(seq, texte)], statistiques)."""
    if isinstance(share, bool) or not isinstance(share, (int, float)) or not 0 < share <= 1:
        raise ValueError('pcc_prefilter_share : nombre dans ]0, 1]')
    phrases = []
    for seq, text in texts:
        for k, sentence in enumerate(_PHRASE.split(text.strip())):
            sentence = sentence.strip()
            if sentence:
                phrases.append({'id': '%d:%d' % (seq, k), 'seq': seq, 'text': sentence,
                                'role': 'assistant', 'estimated_tokens': len(sentence)})
    total = sum(p['estimated_tokens'] for p in phrases)
    stats = {'share': share, 'phrases': len(phrases), 'chars_total': total,
             'chars_sent': total, 'phrases_kept': len(phrases)}
    if share >= 1 or not phrases:
        return list(texts), stats
    report = prefilter_mod.select_candidates(phrases, budget_tokens=int(total * share), events=events)
    kept_ids = {r['id'] for r in report['retained']}
    by_seq, order = {}, []
    for p in phrases:                                   # ordre d'origine des tours et des phrases
        if p['id'] in kept_ids:
            if p['seq'] not in by_seq:
                by_seq[p['seq']] = []
                order.append(p['seq'])
            by_seq[p['seq']].append(p['text'])
    out = [(seq, '\n'.join(by_seq[seq])) for seq in order]
    stats.update(chars_sent=sum(len(t) for _, t in out), phrases_kept=len(kept_ids),
                 seqs_dropped=sorted({seq for seq, _ in texts} - set(by_seq)))
    return out, stats


def extract(events, *, model='system', respond=None, morceau_chars=MORCEAU_CHARS, max_facts=None,
            local_chars=None, budget_chars=FACTS_BUDGET_CHARS, time_s=LOCAL_TIME_S,
            parallel=None, local_narrow=False, prefilter='none', pcc_prefilter_share=None):
    """Extraction depuis les tours assistant des événements neutres du checkpoint.

    model : 'system' (AFM local), 'pcc' (relais #334), 'auto' (pcc si le relais répond,
    sinon system). respond : injection de test (même signature que terminal_relay.respond).
    parallel : concurrence locale (défaut LOCAL_PARALLEL=2 pour 'system', forcé à 1 pour 'pcc').
    local_narrow : schéma étroit (fait|incertain, max 6) et morceaux courts (LOCAL_SHORT_MORCEAU_CHARS).
    prefilter : pré-filtre v2 opt-in sur AFM local ('none', 'hybrid', 'bm25_mmr').
    pcc_prefilter_share : PCC seulement, part des caractères assistant envoyée, choisie par
    pcc_prefilter_texts() (défaut None : tout est envoyé, décision opérateur 10/12, #402).
    Rend {'facts', 'dropped', 'calls', 'model', 'failures', 'total_chunks', 'processed_chunks',
    'skipped_chunks', 'unread_chunks', 'prefiltered_chunks', 'incomplete', 'skipped_details',
    'status', 'reason'}.
    """
    if model not in MODELS or model == 'none':
        raise ValueError('model : l un de %s, jamais none' % (', '.join(MODELS[1:]),))
    if prefilter not in PREFILTERS:
        raise ValueError('prefilter : l un de %s' % (', '.join(PREFILTERS),))
    if parallel is not None and (isinstance(parallel, bool) or not isinstance(parallel, int) or parallel < 1):
        raise ValueError('parallel : entier >= 1 ou None')
    candidates = [ev for ev in events or ()
                  if isinstance(ev, dict) and ev.get('role') == 'assistant' and (ev.get('text') or '').strip()]
    texts = [(ev['seq'], ev['text']) for ev in candidates if _valid_seq(ev.get('seq'))]
    malformed = len(candidates) - len(texts)    # seq absent ou non entier : tour ignoré (revue #392 I-05)
    if not texts:
        return {'facts': [], 'dropped': 0, 'calls': 0, 'model': 'none', 'failures': 0,
                'total_chunks': 0, 'processed_chunks': 0, 'skipped_chunks': 0,
                'unread_chunks': 0, 'prefiltered_chunks': 0, 'uncovered_seqs': [],
                'incomplete': False, 'skipped_details': [], 'status': 'ok',
                'reason': 'aucun tour assistant' + (' valide (%d sans seq entier)' % malformed if malformed else '')}
    effective = model
    if model == 'auto':
        effective = 'pcc' if terminal_relay.health()['ok'] else 'system'
    pcc = effective == 'pcc'
    use_narrow = bool(local_narrow) and not pcc
    workers = 1 if pcc else (LOCAL_PARALLEL if parallel is None else min(parallel, LOCAL_PARALLEL))
    effective_local_chars = local_chars if local_chars is not None else (
        LOCAL_SHORT_MORCEAU_CHARS if use_narrow else LOCAL_MORCEAU_CHARS)
    _maybe_prune()
    pcc_prefilter_stats = None
    if pcc and pcc_prefilter_share is not None:
        texts, pcc_prefilter_stats = pcc_prefilter_texts(texts, events, pcc_prefilter_share)
    elif pcc_prefilter_share is not None:
        pcc_prefilter_texts([], events, pcc_prefilter_share)      # validation seulement

    if pcc:
        instructions, schema, allowed_kinds = PCC_INSTRUCTIONS, PCC_SCHEMA, KINDS
    elif use_narrow:
        instructions, schema, allowed_kinds = LOCAL_NARROW_INSTRUCTIONS, LOCAL_NARROW_SCHEMA, NARROW_KINDS
    else:
        instructions, schema, allowed_kinds = INSTRUCTIONS, SCHEMA, KINDS

    def call_model(text, timeout):
        if respond is not None:
            return respond(instructions, text, schema_path=schema, model=effective)
        if pcc:
            return terminal_relay.respond(instructions, text, schema_path=schema, model=effective,
                                          timeout=PCC_CALL_TIMEOUT_S)
        return terminal_relay.respond(instructions, text, schema_path=schema, model=effective, timeout=timeout)

    # PCC : tours regroupés (quota ; 93 % de rappel au spike #328). AFM local : un appel par tour,
    # le regroupement y fait chuter les citations exactes (mesure du 08/12, #335).
    all_jobs = groupes(texts, morceau_chars if pcc else effective_local_chars, grouper=pcc)
    prefiltered_chunks = 0
    if pcc:
        jobs = all_jobs
    elif prefilter != 'none':
        jobs, filtered_out = prefilter_mod.prioritize_jobs(all_jobs, events, mode=prefilter)
        prefiltered_chunks = len(filtered_out)
    else:                                         # temps borné : toute la plage, la plus récente d'abord
        jobs = [all_jobs[i] for i in spread_order(len(all_jobs))]
    total_chunks = len(jobs)
    deadline = None if pcc or time_s is None else _now() + time_s     # échéance globale (revue #392 I-02)
    counts = {'calls': 0, 'hits': 0, 'late': 0}
    counts_lock = threading.Lock()

    def remaining():
        return None if deadline is None else deadline - _now()

    def query(text, parts):
        """([{'part', 'kind', 'text'}], écartés, cause, splittable, pre_deadline)."""
        entry = _cache_get(effective, text, parts, local_narrow=use_narrow)
        if entry is not None:
            with counts_lock:
                counts['hits'] += 1
            return entry['facts'], int(entry.get('dropped') or 0), None, False, False
        left = remaining()
        if left is not None and left <= 0:
            with counts_lock:
                counts['late'] += 1
            return None, 0, 'temps maximal atteint', False, True
        acquired = False
        if not pcc:
            acquired = _LOCAL_SLOTS.acquire(timeout=left) if left is not None else _LOCAL_SLOTS.acquire()
            if not acquired:
                with counts_lock:
                    counts['late'] += 1
                return None, 0, 'temps maximal atteint', False, True
        try:
            left = remaining()
            if left is not None and left <= 0:
                with counts_lock:
                    counts['late'] += 1
                return None, 0, 'temps maximal atteint', False, True
            with counts_lock:
                counts['calls'] += 1
            call_timeout = LOCAL_CALL_TIMEOUT_S if left is None else max(1.0, min(LOCAL_CALL_TIMEOUT_S, left))
            try:
                raw = call_model(text, call_timeout)
            except terminal_relay.RelayError as exc:
                # PCC : seul un refus de fm (garde-fous, code non nul) vaut une reprise en deux moitiés ;
                # relais absent, délai ou refus du relais coûteraient deux appels de plus pour rien.
                return None, 0, _safe_relay_reason(exc), isinstance(exc, terminal_relay.ActionFailed), False
        finally:
            if acquired:
                _LOCAL_SLOTS.release()
        batch, why = _parse_batch(raw)
        if batch is None:
            return None, 0, why, True, False
        valid, rejected = _validate(batch, parts, allowed_kinds=allowed_kinds)
        _cache_put(effective, text, parts, {'facts': valid, 'dropped': rejected}, local_narrow=use_narrow)
        return valid, rejected, None, False, False

    def run_job(job):
        morceau, parts = job
        found, rejected, reason, splittable, pre_deadline = query(morceau, parts)
        partial_failures, partial_deadline = [], []
        if found is None and not pre_deadline and len(morceau) > SPLIT_MIN_CHARS and (not pcc or splittable):
            # AFM : boucle de répétition (greedy) ou délai ; PCC : refus des garde-fous ou JSON invalide sur
            # un gros morceau (24 000 car.) — une reprise, morceau coupé en deux (#335, 08/12 et 09/12)
            split_pieces = morceaux_phrases(morceau, len(morceau) // 2 + 1)
            halves = [(half, query(half, parts)) for half in split_pieces]
            good = [(f, r) for _, (f, r, _, _, _) in halves if f is not None]
            bad_err = [(half, rsn) for half, (f, _, rsn, _, pd) in halves if f is None and not pd]
            bad_pd = [(half, rsn) for half, (f, _, rsn, _, pd) in halves if f is None and pd]
            if good:
                found = [x for f, _ in good for x in f]
                rejected = sum(r for _, r in good)
                reason = None
                partial_failures = [(half, parts, rsn) for half, rsn in bad_err]
                partial_deadline = [(half, parts, rsn) for half, rsn in bad_pd]
            else:
                if bad_err:
                    reason = bad_err[-1][1]
                if bad_pd:
                    partial_deadline = [(half, parts, rsn) for half, rsn in bad_pd]
        return morceau, parts, found, rejected, reason, pre_deadline, partial_failures, partial_deadline

    def _chunk_detail(morceau, parts, reason, partial=False):
        detail = {
            'seqs': sorted({s for s, _ in parts if _valid_seq(s)}),
            'chars': len(morceau),
            'reason': _sanitize_reason(reason),
        }
        if partial:
            detail['partial'] = True
        return detail

    def _integrity(processed_chunks, failures, skipped_details, partial_deadline_chunks=0, uncovered_seqs=()):
        unread = total_chunks - processed_chunks
        return {
            'total_chunks': total_chunks,
            'processed_chunks': processed_chunks,
            'skipped_chunks': failures,
            'unread_chunks': unread,
            'prefiltered_chunks': prefiltered_chunks,
            'pcc_prefilter': pcc_prefilter_stats,
            'uncovered_seqs': sorted(uncovered_seqs),
            'incomplete': bool(failures or unread or partial_deadline_chunks),
            'skipped_details': skipped_details,
        }

    facts, dropped, seen = [], 0, set()
    failures, run, last_reason, processed = 0, 0, None, 0
    succeeded_any, partial_deadline_chunks = False, 0
    skipped_details = []
    uncovered_seqs = set()
    index = 0
    while index < total_chunks:
        left = remaining()
        if left is not None and left <= 0:
            for _, rem_parts in jobs[index:]:
                uncovered_seqs.update(s for s, _ in rem_parts if _valid_seq(s))
            break
        batch_jobs = jobs[index:index + workers]
        index += len(batch_jobs)
        if len(batch_jobs) == 1:
            outcomes = [run_job(batch_jobs[0])]
        else:
            with ThreadPoolExecutor(max_workers=len(batch_jobs)) as pool:
                outcomes = list(pool.map(run_job, batch_jobs))
        stop_deadline = False
        stop_failures = False
        for morceau, parts, found, rejected, reason, pre_deadline, partial_failures, partial_deadline in outcomes:
            if pre_deadline and found is None:
                stop_deadline = True
                uncovered_seqs.update(s for s, _ in parts if _valid_seq(s))
                continue
            processed += 1
            if found is None:                   # morceau sauté ; MAX_FAILURES de suite arrêtent
                failures += 1
                run += 1
                last_reason = _sanitize_reason(reason)
                uncovered_seqs.update(s for s, _ in parts if _valid_seq(s))
                if len(skipped_details) < MAX_SKIPPED_DETAILS:
                    skipped_details.append(_chunk_detail(morceau, parts, last_reason))
                if partial_deadline:
                    stop_deadline = True
                if run >= MAX_FAILURES:
                    stop_failures = True
                continue
            succeeded_any = True
            dropped += rejected
            for fact in found:
                part = fact.get('part')
                if not isinstance(part, int) or isinstance(part, bool) or not 0 <= part < len(parts):
                    dropped += 1
                    continue
                key = _norm(fact['text'])
                if key in seen:                 # phrase répétée entre deux morceaux
                    continue
                seen.add(key)
                facts.append({'seq': parts[part][0], 'kind': fact['kind'], 'text': fact['text']})
            if partial_failures:
                failures += 1
                run += 1
                last_reason = _sanitize_reason(partial_failures[-1][2])
                uncovered_seqs.update(s for s, _ in parts if _valid_seq(s))
                for half_text, half_parts, half_reason in partial_failures:
                    if len(skipped_details) < MAX_SKIPPED_DETAILS:
                        skipped_details.append(_chunk_detail(half_text, half_parts, half_reason, partial=True))
                if run >= MAX_FAILURES:
                    stop_failures = True
            else:
                run = 0
            if partial_deadline:
                stop_deadline = True
                partial_deadline_chunks += 1
                uncovered_seqs.update(s for s, _ in parts if _valid_seq(s))
                for half_text, half_parts, half_reason in partial_deadline:
                    if len(skipped_details) < MAX_SKIPPED_DETAILS:
                        skipped_details.append(_chunk_detail(half_text, half_parts, half_reason, partial=True))
        if stop_failures:
            for _, rem_parts in jobs[index:]:
                uncovered_seqs.update(s for s, _ in rem_parts if _valid_seq(s))
            return {
                'facts': select(facts, budget_chars=budget_chars, max_facts=max_facts),
                'dropped': dropped, 'calls': counts['calls'], 'model': effective,
                'failures': failures, 'status': 'failed', 'reason': last_reason,
                **_integrity(processed, failures, skipped_details, partial_deadline_chunks, uncovered_seqs),
            }
        if stop_deadline:
            for _, rem_parts in jobs[index:]:
                uncovered_seqs.update(s for s, _ in rem_parts if _valid_seq(s))
            break
    calls, hits = counts['calls'], counts['hits']
    integrity = _integrity(processed, failures, skipped_details, partial_deadline_chunks, uncovered_seqs)
    unread = integrity['unread_chunks']
    kept = select(facts, budget_chars=budget_chars, max_facts=max_facts)
    notes = ['%d morceau(x) repris du cache' % hits] if hits else []
    if prefiltered_chunks:
        notes.append('%d morceau(x) écarté(s) par pré-filtre (%s)' % (prefiltered_chunks, prefilter))
    if pcc_prefilter_stats and pcc_prefilter_stats['chars_sent'] < pcc_prefilter_stats['chars_total']:
        notes.append('pré-filtre PCC : %d/%d caractères envoyés' % (pcc_prefilter_stats['chars_sent'],
                                                                   pcc_prefilter_stats['chars_total']))
    if unread:
        notes.append('%d morceau(x) non lu(s) : temps maximal de %d s' % (unread, time_s)
                     if time_s is not None else '%d morceau(x) non lu(s)' % unread)
    if partial_deadline_chunks:
        notes.append('%d morceau(x) partiel(s) : temps maximal atteint' % partial_deadline_chunks)
    if failures:
        notes.append('%d morceau(x) sauté(s) : %s' % (failures, last_reason))
    if malformed:
        notes.append('%d tour(s) sans seq entier ignoré(s)' % malformed)
    if len(kept) < len(facts):
        notes.append('sélection %d/%d' % (len(kept), len(facts)))
    if failures and not succeeded_any:          # aucun morceau abouti : échec nommé
        return {'facts': [], 'dropped': dropped, 'calls': calls, 'model': effective, 'failures': failures,
                'status': 'failed', 'reason': last_reason, **integrity}
    return {'facts': kept, 'dropped': dropped, 'calls': calls, 'model': effective, 'failures': failures,
            'status': 'ok', 'reason': ' ; '.join(notes) or None, **integrity}


def _density_scores(facts, order, events):
    """Score (density, utility) via #406 pour trier à l'intérieur des tranches SPREAD."""
    cands = [
        {'id': str(i), 'seq': facts[i]['seq'], 'role': 'assistant',
         'text': facts[i]['text'], 'estimated_tokens': len(facts[i]['text']) + 16}
        for i in order
    ]
    total_cost = max(1, sum(c['estimated_tokens'] for c in cands))
    rep = prefilter_mod.select_candidates(
        cands, budget_tokens=total_cost, events=events, p_text_map=None, noise_floor=0.0,
    )
    return {int(r['id']): (r['density'], r['utility']) for r in rep['retained']}


def select(facts, budget_chars=FACTS_BUDGET_CHARS, max_facts=None, *, ranker='spread', events=None):
    """Tout est extrait, puis choisi : priorité au type (fait, incertain, puis interdit…), à
    priorité égale les SPREAD tranches de la plage servies à tour de rôle, la plus récente
    d'abord ; arrêt au budget de caractères (et à max_facts s'il est donné). Rendu par seq.

    ranker : 'spread' (défaut historique, recommandé pour PCC) ou 'density_quartiles'
    (#406/#452, tri par densité intra-tranche validé pour AFM local)."""
    if ranker not in SELECT_RANKERS:
        raise ValueError('ranker : l un de %s' % (', '.join(SELECT_RANKERS),))
    if not facts:
        return []
    facts = [f for f in facts if _valid_seq(f.get('seq'))]     # seq entier obligatoire (revue #392 I-05)
    if not facts:
        return []
    order = sorted(range(len(facts)), key=lambda i: (facts[i]['seq'], i))
    pos = {i: rank for rank, i in enumerate(order)}
    size = -(-len(order) // SPREAD)
    bucket = {i: rank // size for rank, i in enumerate(order)}
    dens_map = _density_scores(facts, order, events) if ranker == 'density_quartiles' else None
    rounds, seen_per = {}, {}
    iter_order = sorted(
        order,
        key=(lambda i: (PRIORITY.get(facts[i]['kind'], 9),
                        -dens_map.get(i, (0.0, 0.0))[0],
                        -dens_map.get(i, (0.0, 0.0))[1],
                        -pos[i]))
        if dens_map is not None
        else (lambda i: (PRIORITY.get(facts[i]['kind'], 9), -pos[i])),
    )
    for i in iter_order:
        key = (PRIORITY.get(facts[i]['kind'], 9), bucket[i])
        seen_per[key] = seen_per.get(key, 0) + 1
        rounds[i] = seen_per[key]
    if dens_map is not None:
        ranked = sorted(
            order,
            key=lambda i: (PRIORITY.get(facts[i]['kind'], 9), rounds[i], -bucket[i],
                           -dens_map.get(i, (0.0, 0.0))[0]),
        )
    else:
        ranked = sorted(order, key=lambda i: (PRIORITY.get(facts[i]['kind'], 9), rounds[i], -bucket[i]))
    kept, used = [], 0
    for i in ranked:
        cost = len(facts[i]['text']) + 16
        if budget_chars is not None and used + cost > budget_chars:
            continue
        if max_facts is not None and len(kept) >= max_facts:
            break
        kept.append(i)
        used += cost
    return [facts[i] for i in sorted(kept, key=pos.get)]


def to_lines(facts):
    """Lignes '[seq] kind: texte' pour handoff_checkpoint.build_detailed(assistant_facts=...)."""
    return ['[%s] %s: %s' % (fact['seq'], fact['kind'], fact['text']) for fact in facts]
