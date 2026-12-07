"""Classement local des tours opérateur pour le budget du checkpoint (#385).

Micro-questions du spike #328 (experiments/metta-memory/microq.py, bras e/f) : l'AFM local
(`terminal_relay.respond(model='system')`, schéma TurnClass) dit si un tour opérateur porte
un interdit, une décision, une consigne, une correction ou un effet incertain. Il CLASSE,
jamais ne reformule : le tour reste verbatim dans le checkpoint, seul l'ordre de réduction
du budget change (handoff_checkpoint._apply_budget, paramètre turn_priority).

Règles (décision opérateur 07/12, #385) :
- appel seulement quand le checkpoint dépasse son budget, pour les tours candidats à la
  réduction (non protégés, non réduits, should_classify vrai) — la bibliothèque filtre ;
- modèle 'system' (AFM local) seulement : PCC reste réservé aux faits côté assistant ;
- cache en mémoire par sha256 du texte (LRU borné, partagé entre requêtes du processus) ;
- plafond d'appels et de durée par requête ; au premier échec (exception, JSON invalide),
  plus aucun appel pour la requête : le tour est « inconnu » (None) et l'ordre actuel tient.

Stdlib seulement ; terminal_relay n'est importé qu'au premier appel réel (la bibliothèque
pure handoff_checkpoint importe ce module pour should_classify).
"""
from collections import OrderedDict
import hashlib
import json
from pathlib import Path
import threading
import time

SCHEMA = str(Path(__file__).resolve().parent / 'turn-class.schema.json')
IMPORTANT_KINDS = ('interdit', 'decision', 'consigne', 'correction', 'incertain')
ACKS = frozenset({'go', 'ok', 'oui', 'non', 'retry', 'rettry', 'continue', 'done', "c'est fait", 'reprends',
                  'alors?', 'ok?'})                 # repris du spike (microq.ACKS)
CLASSIFY_I = ("Tu lis un seul tour d'un opérateur qui pilote un agent de code. Coche ce que CE tour contient. "
              "Ne réponds pas à la demande.")       # repris du spike (microq.CLASSIFY_I)
SEG_CHARS = 1200
MIN_CHARS = 15
CACHE_MAX = 2048
MODELS = ('system',)

_CACHE = OrderedDict()                              # sha256(texte) -> bool (important)
_LOCK = threading.Lock()


def should_classify(text):
    """Tour non trivial : au moins MIN_CHARS caractères après strip, pas un simple acquiescement."""
    if not isinstance(text, str):
        return False
    t = text.strip()
    return len(t) >= MIN_CHARS and t.lower() not in ACKS


def clear_cache():
    with _LOCK:
        _CACHE.clear()


def _key(text):
    return hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()


def _cache_get(key):
    with _LOCK:
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
    return None


def _cache_put(key, value):
    with _LOCK:
        _CACHE[key] = value
        _CACHE.move_to_end(key)
        while len(_CACHE) > CACHE_MAX:
            _CACHE.popitem(last=False)


def parse_answer(raw):
    """True/False si la réponse est un objet JSON aux booléens attendus ; None sinon."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        return None
    if not isinstance(data, dict) or not all(isinstance(data.get(k), bool) for k in IMPORTANT_KINDS):
        return None
    return any(data[k] for k in IMPORTANT_KINDS)


class Ranker:
    """turn_priority pour handoff_checkpoint : text -> True (important), False, ou None (inconnu).

    Une instance par requête de compaction ; le cache est partagé au niveau du module.
    N'élève jamais d'exception à l'appelant."""

    def __init__(self, respond=None, model='system', max_calls=40, deadline_s=60, call_timeout=20):
        if model not in MODELS:
            raise ValueError("turn rank : modèle %r refusé (seul 'system', AFM local)" % (model,))
        self.respond, self.model = respond, model
        self.max_calls, self.deadline_s, self.call_timeout = max_calls, deadline_s, call_timeout
        self.calls = self.hits = self.classified = self.important = self.failures = 0
        self.reason = None
        self.disabled = False
        self._started = None

    def counters(self):
        return {'calls': self.calls, 'hits': self.hits, 'classified': self.classified,
                'important': self.important, 'failures': self.failures, 'reason': self.reason}

    def _count(self, value):
        self.classified += 1
        self.important += value is True
        return value

    def _stop(self, reason):
        self.disabled = True
        if self.reason is None:
            self.reason = reason

    def __call__(self, text):
        if not should_classify(text):
            return None
        key = _key(text)
        cached = _cache_get(key)
        if cached is not None:
            self.hits += 1
            return self._count(cached)
        if self.disabled:
            return None
        now = time.monotonic()
        if self._started is None:
            self._started = now
        if self.calls >= self.max_calls:
            self._stop('max_calls')
            return None
        if now - self._started >= self.deadline_s:
            self._stop('deadline')
            return None
        self.calls += 1
        try:
            responder = self.respond
            if responder is None:
                import terminal_relay           # paresseux : sous-processus fm, jamais au chargement
                responder = terminal_relay.respond
            raw = responder(CLASSIFY_I, text[:SEG_CHARS], schema_path=SCHEMA, model=self.model,
                            timeout=self.call_timeout)
        except Exception as exc:                # noqa: BLE001 — le classement ne casse jamais la compaction
            self.failures += 1
            self._stop('échec : %s' % type(exc).__name__)   # jamais le message : il peut citer le tour
            return None
        value = parse_answer(raw)
        if value is None:
            self.failures += 1
            self._stop('json invalide')
            return None
        _cache_put(key, value)
        return self._count(value)
