"""Sujets explicites on-device pour les fils de discussion (#393).

Cascade : modèle on-device (FoundationExplain, format ``thread-subject-v1``)
→ extractif (top-4 termes discriminants + verbe du 1er message) → titre source.

Invariants :
- aucun appel réseau : seul le helper local ``FoundationExplain`` est invoqué ;
- aucune exception ne remonte à l'appelant (``generate`` / ``refresh_subjects``) ;
- le titre source (colonne ``title``) n'est jamais écrit ;
- clé de cache ``(id, digest, SUBJECT_VERSION)`` : digest inchangé ⇒ 0 spawn ;
- debounce : au plus une régénération toutes les 10 min par fil.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
import time
from pathlib import Path

from app_paths import native_binary

PROMPT_FORMAT = 'thread-subject-v1'
SUBJECT_VERSION = 1
DEADLINE_SECONDS = 20
INPUT_BUDGET = 4000
TITLE_BUDGET = 200
MAX_SUBJECT = 60
DEBOUNCE_SECONDS = 600.0
MAX_PER_CALL = 3
STATUSES = frozenset({'en_cours', 'bloque', 'termine', 'inconnu'})
SOURCES = frozenset({'model', 'extractive', 'raw'})

_VERBS = frozenset(
    'corrige ajoute implémente analyse crée vérifie explique écris lis propose teste '
    'supprime renomme migre documente relis compare cherche trouve fais refactorise '
    'fix add implement refactor debug write create update remove review test build '
    'analyze explain migrate rename document find'.split())
_VERB_SUFFIXES = ('er', 'ir', 're', 'ez')
_NOT_VERBS = frozenset('leur pour notre votre entre après avant hier premier dernier autre'.split())
_SUBJECT_PREFIX = re.compile(r'^\s*(sujet|subject)\s*:\s*', re.IGNORECASE)
_TOKEN = re.compile(r'[a-zàâäéèêëîïôöùûüç0-9]+')


def _stopwords():
    from private_search import STOPWORDS
    return STOPWORDS


def split_messages(text):
    return [m for m in (text or '').split('\n\n') if m.strip()]


def build_payload(title, messages):
    title = (title or '')[:TITLE_BUDGET]
    first = messages[0] if messages else ''
    last = messages[-1] if len(messages) > 1 else ''
    room = max(INPUT_BUDGET - len(title), 0)
    first = first[:max(room // 2, room - len(last))]
    keep = room - len(first)
    last = last[-keep:] if keep > 0 else ''
    return {'prompt_format': PROMPT_FORMAT, 'title': title, 'first_message': first, 'last_message': last}


def helper_binary():
    here = Path(__file__).resolve().parent
    for candidate in (here / 'FoundationExplain', native_binary(here, 'FoundationExplain')):
        if candidate.is_file():
            return candidate
    return None


def _spawn(payload):
    """Appel du helper on-device (point de monkeypatch des tests).

    Lève OSError/FileNotFoundError (helper absent), subprocess.TimeoutExpired
    ou ValueError (réponse illisible) : generate() s'en sert comme signal
    d'échec d'infrastructure et retombe sur l'extractif.
    """
    binary = helper_binary()
    if binary is None:
        raise FileNotFoundError('FoundationExplain absent')
    out = subprocess.run([str(binary), '--deadline-seconds', str(DEADLINE_SECONDS)],
                         input=json.dumps(payload, ensure_ascii=False), capture_output=True,
                         text=True, timeout=DEADLINE_SECONDS)
    if out.returncode != 0:
        raise ValueError('helper a échoué (code %d)' % out.returncode)
    result = json.loads(out.stdout or '{}')
    if not isinstance(result, dict):
        raise ValueError('réponse helper illisible')
    return result


def clip(text, limit=MAX_SUBJECT):
    if not isinstance(text, str):  # contrat « aucune exception remontée » : entrée mal typée
        return ''
    s = ' '.join(text.split()).strip('«»"\'“” ')
    if len(s) <= limit:
        return s
    cut = s[:limit - 1]
    if ' ' in cut:
        cut = cut[:cut.rfind(' ')]
    return cut.rstrip(' ,;:—-') + '…'


def _model_subject(resp):
    if resp.get('available') is not True:
        return None
    if resp.get('format') != PROMPT_FORMAT:
        return None
    if not isinstance(resp.get('subject'), str):
        return None
    subject = clip(_SUBJECT_PREFIX.sub('', resp['subject']))
    if not subject:
        return None
    try:
        conf = float(resp.get('confidence', 0.0))
    except (TypeError, ValueError):
        conf = 0.0
    conf = 0.0 if math.isnan(conf) else min(max(conf, 0.0), 1.0)
    try:
        status = resp.get('status') if resp.get('status') in STATUSES else 'inconnu'  # non hashable => inconnu
    except TypeError:
        status = 'inconnu'
    return {'subject': subject, 'status': status, 'confidence': conf, 'source': 'model'}


def lead_verb(first_message):
    stopwords = _stopwords()
    for m in list(_TOKEN.finditer((first_message or '').lower()))[:12]:
        w = m.group(0)
        if w in stopwords or w in _NOT_VERBS:
            continue
        if w in _VERBS or (len(w) >= 5 and w.endswith(_VERB_SUFFIXES)):
            return w[:1].upper() + w[1:]
    return ''


def discriminant_terms(text, doc_freq=None, n_docs=0, k=4, exclude=''):
    """Top-k termes par tf × idf BM25 (tf seul sans corpus)."""
    from private_search import fold
    tf = {}
    first_pos = {}
    for i, t in enumerate(_TOKEN.findall(fold(text))):
        if t.isdigit() or t == exclude or t in _stopwords():
            continue
        tf[t] = tf.get(t, 0) + 1
        first_pos.setdefault(t, i)

    def weight(t):
        if not doc_freq or n_docs <= 0:
            return float(tf[t])
        df = doc_freq.get(t, 0)
        return tf[t] * math.log(1 + (n_docs - df + 0.5) / (df + 0.5))

    return sorted(tf, key=lambda t: (-weight(t), first_pos[t]))[:k]


def raw(title):
    return {'subject': clip(title or ''), 'status': 'inconnu', 'confidence': 0.0, 'source': 'raw'}


def extractive(title, messages, doc_freq=None, n_docs=0):
    verb = lead_verb(messages[0] if messages else '')
    top = discriminant_terms('\n'.join([title or ''] + messages), doc_freq, n_docs, exclude=verb.lower())
    if not top:
        return raw(title)
    body = ', '.join(top)
    subject = clip(verb + ' : ' + body if verb else body[:1].upper() + body[1:])
    return {'subject': subject, 'status': 'inconnu', 'confidence': 0.0, 'source': 'extractive'}


def generate(title, messages, doc_freq=None, n_docs=0):
    """Sujet d'un fil ; ne lève jamais. ``reason`` renseigné si le modèle n'a pas servi."""
    reason = ''
    resp = {}
    try:
        resp = _spawn(build_payload(title, messages))
        got = _model_subject(resp)
        if got:
            return got
        reason = str(resp.get('reason') or 'invalid_response')
    except subprocess.TimeoutExpired:
        reason = 'timeout'
    except (OSError, ValueError) as exc:
        reason = 'helper:' + str(exc)
    except Exception as exc:  # contrat : aucune exception remontée
        reason = 'error:' + type(exc).__name__
    try:
        out = extractive(title, messages, doc_freq, n_docs)
    except Exception:
        out = raw(title)
    out['reason'] = reason
    return out


def _helper_failed(reason):
    """Échec d'infrastructure : inutile de relancer le helper pour les autres fils.

    Les OSError (helper absent, PermissionError…) sortent de generate() sous le
    préfixe 'helper:' ; les erreurs inconnues ('error:*') ne court-circuitent pas.
    """
    return reason.startswith('helper:') or reason == 'timeout'


def store(db, doc_id, digest, result, now):
    """N'écrit que les colonnes ``subject*`` et ``generated_at`` ; jamais ``title``."""
    source = result.get('source') if result.get('source') in SOURCES else 'raw'
    db.execute('UPDATE documents SET subject=?, subject_source=?, subject_digest=?, subject_version=?, generated_at=? WHERE id=?',
               (result.get('subject') or '', source, digest, SUBJECT_VERSION, now, doc_id))


def needs_refresh(row, now):
    if row['subject_digest'] == row['digest'] and row['subject_version'] == SUBJECT_VERSION:
        return False
    return now - float(row['generated_at'] or 0.0) > DEBOUNCE_SECONDS


def _corpus_df(db):
    from private_search import fold
    df = {}
    n = 0
    for (text,) in db.execute('SELECT text FROM documents').fetchall():
        n += 1
        for t in set(_TOKEN.findall(fold(text or ''))):
            df[t] = df.get(t, 0) + 1
    return df, n


def refresh_subjects(db, ids, max_n=MAX_PER_CALL, force=False, clock=time.time):
    """Régénère au plus ``max_n`` sujets parmi ``ids`` (dans l'ordre). Ne lève jamais.

    ``force`` ignore cache et debounce (CLI ``subjects``). Après un échec
    d'infrastructure du helper, les fils suivants de l'appel passent
    directement en extractif sans spawn : latence bornée à une seule échéance.
    """
    max_n = min(MAX_PER_CALL, max(0, int(max_n)))  # plafond garanti, pas seulement par défaut
    done = []
    try:
        corpus = None
        model_ok = True
        for doc_id in ids:
            if len(done) >= max_n:
                break
            row = db.execute('SELECT id,title,digest,subject_digest,subject_version,generated_at FROM documents WHERE id=?',
                             (doc_id,)).fetchone()
            if row is None:
                continue
            row = {'id': row[0], 'title': row[1], 'digest': row[2], 'subject_digest': row[3],
                   'subject_version': row[4], 'generated_at': row[5]}
            now = clock()
            if not force and not needs_refresh(row, now):
                continue
            if corpus is None:
                corpus = _corpus_df(db)
            messages = split_messages(db.execute('SELECT text FROM documents WHERE id=?', (doc_id,)).fetchone()[0])
            if model_ok:
                result = generate(row['title'], messages, *corpus)
            else:
                result = extractive(row['title'], messages, *corpus)
                result['reason'] = 'skipped_after_helper_failure'
            if _helper_failed(result.get('reason', '')):
                model_ok = False
            current = db.execute('SELECT digest FROM documents WHERE id=?', (doc_id,)).fetchone()
            if current is None or current[0] != row['digest']:
                continue  # le fil a changé pendant la génération : ne pas écraser un résultat plus récent
            store(db, doc_id, row['digest'], result, now)
            done.append({'id': doc_id, **result})
    except Exception:  # jamais bloquant ni levant pour l'appelant
        pass
    return done


def attach(state, sessions):
    """Joint ``subject``/``subject_source`` de l'index aux sessions détectées.

    Clés d'index ``Provider:id`` (même convention que ``private_search.search``).
    Jamais bloquant : toute erreur rend les sessions inchangées.
    """
    try:
        from private_search import encrypted_index
        with encrypted_index(state) as db:
            stored = {r[0]: (r[1], r[2]) for r in db.execute('SELECT id,subject,subject_source FROM documents')}
        for item in sessions:
            key = item.get('provider', '') + ':' + item.get('id', '')
            if key in stored and stored[key][0]:
                item['subject'] = stored[key][0]
                item['subject_source'] = stored[key][1] or 'raw'
    except Exception:
        pass
    return sessions
