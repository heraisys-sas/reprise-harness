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
- plafond d'appels et de durée par requête ; chaque appel ne reçoit que le temps restant ;
- un échec (exception, JSON invalide) laisse ce tour « inconnu » (None) et le classement continue
  sur les tours suivants ; les tours déjà classés le restent ; plus aucun appel après
  MAX_FAILURES échecs consécutifs (décision opérateur 08/12, #385) ;
- au plus PARALLEL appels simultanés pour tout le processus (sémaphore partagé entre requêtes),
  un seul calcul par texte en cours (les autres l'attendent) : mesure du 08/12, réponses
  identiques à 1, 2 et 4 appels simultanés, gain nul au-delà de 2 (décision opérateur 08/12, #385).

Stdlib seulement ; terminal_relay n'est importé qu'au premier appel réel (la bibliothèque
pure handoff_checkpoint importe ce module pour should_classify).
"""
from collections import OrderedDict
import hashlib
import json
from pathlib import Path
import threading
from concurrent.futures import ThreadPoolExecutor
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
PARALLEL = 2                    # appels AFM simultanés, tout le processus
MAX_FAILURES = 3                # échecs consécutifs avant arrêt du classement de la requête
MIN_CALL_S = 1.0                # en deçà, pas de nouvel appel

_CACHE = OrderedDict()                              # sha256(texte) -> bool (important)
_LOCK = threading.Lock()
_SLOTS = threading.BoundedSemaphore(PARALLEL)
_INFLIGHT = {}                  # clé -> _Flight, calcul en cours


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


class _Flight:
    """Calcul en cours pour un texte : les requêtes qui l'attendent lisent son issue."""
    __slots__ = ('event', 'failure')

    def __init__(self):
        self.event, self.failure = threading.Event(), None


class Ranker:
    """turn_priority pour handoff_checkpoint : text -> True (important), False, ou None (inconnu).

    Une instance par requête de compaction ; le cache, les créneaux d'appel et les calculs en
    cours sont partagés au niveau du module. rank_many classe une liste en parallèle (au plus
    PARALLEL). N'élève jamais d'exception à l'appelant."""

    def __init__(self, respond=None, model='system', max_calls=40, deadline_s=60, call_timeout=20):
        if model not in MODELS:
            raise ValueError("turn rank : modèle %r refusé (seul 'system', AFM local)" % (model,))
        self.respond, self.model = respond, model
        self.max_calls, self.deadline_s, self.call_timeout = max_calls, deadline_s, call_timeout
        self.calls = self.hits = self.classified = self.important = self.failures = 0
        self.reason = None
        self.disabled = False
        self._started = None
        self._fail_run = 0
        self._mu = threading.Lock()

    def counters(self):
        with self._mu:
            return {'calls': self.calls, 'hits': self.hits, 'classified': self.classified,
                    'important': self.important, 'failures': self.failures, 'reason': self.reason}

    def _count(self, value, hit=False):
        with self._mu:
            self.hits += hit
            self.classified += 1
            self.important += value is True
        return value

    def _stop(self, reason):                     # appelé sous self._mu
        self.disabled = True
        if self.reason is None:
            self.reason = reason

    def _remaining(self):
        return self.deadline_s - (time.monotonic() - self._started)

    def _admit(self):
        """Réserve un appel : temps restant (s) ou None si la requête est épuisée."""
        with self._mu:
            if self.disabled:
                return None
            if self._started is None:
                self._started = time.monotonic()
            if self.calls >= self.max_calls:
                self._stop('max_calls')
                return None
            remaining = self._remaining()
            if remaining < MIN_CALL_S:
                self._stop('deadline')
                return None
            self.calls += 1
            return remaining

    def _failed(self, reason):
        with self._mu:
            self.failures += 1
            self._fail_run += 1
            if self._fail_run >= MAX_FAILURES:
                self._stop(reason)

    def __call__(self, text):
        if not should_classify(text):
            return None
        key = _key(text)
        with _LOCK:
            cached = _CACHE.get(key)
            flight = None if cached is not None else _INFLIGHT.get(key)
            owner = cached is None and flight is None
            if owner:
                flight = _INFLIGHT[key] = _Flight()
        if cached is not None:
            _cache_get(key)                      # rafraîchit l'ordre LRU
            return self._count(cached, hit=True)
        if not owner:                            # même texte en cours ailleurs : l'attendre
            with self._mu:
                if self._started is None:
                    self._started = time.monotonic()
                wait = max(0.0, self._remaining())
            flight.event.wait(wait)
            cached = _cache_get(key)
            if cached is not None:
                return self._count(cached, hit=True)
            if flight.failure is not None:       # l'échec partagé compte aussi pour cette requête
                self._failed(flight.failure)
            return None
        try:
            value, flight.failure = self._classify(key, text)
            return value
        finally:
            with _LOCK:
                _INFLIGHT.pop(key, None)
            flight.event.set()

    def _classify(self, key, text):
        """(verdict, cause d'échec ou None)."""
        remaining = self._admit()
        if remaining is None:
            return None, None
        if not _SLOTS.acquire(timeout=remaining):
            with self._mu:
                self._stop('deadline')
            return None, None
        try:
            remaining = self._remaining()        # l'attente du créneau a pu consommer le délai
            if remaining < MIN_CALL_S:
                with self._mu:
                    self._stop('deadline')
                return None, None
            timeout = min(self.call_timeout, remaining)
            responder = self.respond
            if responder is None:
                import terminal_relay           # paresseux : sous-processus fm, jamais au chargement
                responder = terminal_relay.respond
            raw = responder(CLASSIFY_I, text[:SEG_CHARS], schema_path=SCHEMA, model=self.model,
                            timeout=timeout)
        except Exception as exc:  # noqa: BLE001 — le classement ne casse jamais la compaction
            reason = 'échec : %s' % type(exc).__name__          # jamais le message : il peut citer le tour
            self._failed(reason)
            return None, reason
        finally:
            _SLOTS.release()
        value = parse_answer(raw)
        if value is None:
            self._failed('json invalide')
            return None, 'json invalide'
        with self._mu:
            self._fail_run = 0
        _cache_put(key, value)
        return self._count(value), None

    def rank_many(self, texts):
        """Classe texts (liste) en parallèle ; renvoie les verdicts dans le même ordre."""
        texts = list(texts)
        if len(texts) < 2:
            return [self(t) for t in texts]
        with ThreadPoolExecutor(max_workers=PARALLEL) as pool:
            return list(pool.map(self, texts))
