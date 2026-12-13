"""Confiance par route (#325) : FIABILITÉ estimée depuis l'historique de routage.

Seule la fiabilité (le tour servi aboutit-il ?) est estimée. La disponibilité
CONNUE (quota_blocked avec cause et échéance, R05 ; vetos) n'est jamais
estimée : elle vient des refus observés (policy_facts).

Modèle : Beta(α, β) avec prior (1, 1) et décroissance exponentielle des
observations (poids 0,5^(âge/demi-vie)). L'état compare la BORNE BASSE (quantile
10 % par défaut) au seuil, avec hystérésis : entrée « reliable » si borne ≥ 0,7,
sortie si borne < 0,6 ; « unreliable » si borne < 0,6 ; entre les deux depuis
un état non établi : « uncertain ». n effectif < 5 : « unknown » (aucune
invention sans données). L'hystérésis est rejouée chronologiquement depuis
l'historique : calcul sans état persistant, déterministe à horloge donnée.

Demi-vie par défaut 24 h : valeur PROVISOIRE, à caler sur les fenêtres réelles
des fournisseurs (5 h, hebdomadaire).

Correspondance terminal_state -> observation (routing_events.finalize) :
- succès : finished, completed, succeeded ;
- échec  : failed, error, timed_out, timeout, interrupted, needs_review,
  captured_incomplete, apple_process_failed ;
- ignoré (pas une mesure de fiabilité) : dispatched (défaut et admission
  asynchrone), admitted, busy, unknown, dispatch_refused, et les statuts de
  disponibilité quota_blocked, billing_unverified, engine_unavailable,
  return_channel_unavailable, admissibility_refused, blocked_*.
"""
import math

SUCCESS = frozenset({'finished', 'completed', 'succeeded'})
FAILURE = frozenset({'failed', 'error', 'timed_out', 'timeout', 'interrupted', 'needs_review',
                     'captured_incomplete', 'apple_process_failed'})
DEFAULT_HALF_LIFE_S = 24 * 3600.0   # provisoire (voir docstring)
DEFAULT_MIN_N_EFF = 5.0
DEFAULT_QUANTILE = 0.10
DEFAULT_ENTER = 0.7
DEFAULT_EXIT = 0.6
HORIZON_HALF_LIVES = 10             # au-delà, poids < 0,1 %
MAX_ROWS = 5000
STATES = ('reliable', 'unreliable', 'uncertain', 'unknown')


def classify(terminal_state):
    """True (succès), False (échec) ou None (ignoré)."""
    if terminal_state in SUCCESS:
        return True
    if terminal_state in FAILURE:
        return False
    return None


def _betacf(a, b, x):
    # Fraction continue de Lentz (Numerical Recipes, betacf).
    tiny, qab, qap, qam = 1e-300, a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-12:
            break
    return h


def betainc(a, b, x):
    """Fonction bêta incomplète régularisée I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    ln = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x)
    front = math.exp(ln)
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def beta_quantile(a, b, q):
    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2.0
        if betainc(a, b, mid) < q:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def _state(previous, lower, n_eff, min_n_eff, enter, exit_):
    if n_eff < min_n_eff:
        return 'unknown'
    if previous == 'reliable':
        return 'reliable' if lower >= exit_ else 'unreliable'
    if lower >= enter:
        return 'reliable'
    if lower < exit_:
        return 'unreliable'
    return 'unreliable' if previous == 'unreliable' else 'uncertain'


def estimate(observations, *, now, half_life_s=DEFAULT_HALF_LIFE_S, min_n_eff=DEFAULT_MIN_N_EFF,
             quantile=DEFAULT_QUANTILE, enter=DEFAULT_ENTER, exit=DEFAULT_EXIT):
    """observations : itérable de (ts, succès bool). Retourne un dict déterministe.

    Comptes bruts (successes, trials) non pondérés, n_eff pondéré, last_seen,
    mean et lower (borne basse) ; lower/mean None si aucune observation."""
    if half_life_s <= 0 or not 0 < quantile < 1 or exit > enter:
        raise ValueError('Paramètres de confiance invalides')
    # Tri stable par horodatage seulement : l'ordre d'arrivée départage les égalités.
    obs = sorted(((float(ts), bool(ok)) for ts, ok in observations if ts is not None and ts <= now),
                 key=lambda item: item[0])
    s_w = f_w = 0.0
    successes = trials = 0
    last = None
    state = 'unknown'
    decay = math.log(2.0) / half_life_s

    def advance(to):
        nonlocal s_w, f_w
        if last is not None and to > last:
            factor = math.exp(-decay * (to - last))
            s_w, f_w = s_w * factor, f_w * factor

    for ts, ok in obs:
        advance(ts)
        if ok:
            s_w += 1.0
            successes += 1
        else:
            f_w += 1.0
        trials += 1
        last = ts
        state = _state(state, beta_quantile(1.0 + s_w, 1.0 + f_w, quantile), s_w + f_w,
                       min_n_eff, enter, exit)
    advance(now)
    n_eff = s_w + f_w
    if trials:
        lower = beta_quantile(1.0 + s_w, 1.0 + f_w, quantile)
        mean = (1.0 + s_w) / (2.0 + n_eff)
        state = _state(state, lower, n_eff, min_n_eff, enter, exit)
    else:
        lower = mean = None
        state = 'unknown'
    return {'state': state, 'successes': successes, 'trials': trials, 'n_eff': round(n_eff, 4),
            'last_seen': last, 'mean': None if mean is None else round(mean, 4),
            'lower': None if lower is None else round(lower, 4), 'quantile': quantile,
            'half_life_s': half_life_s, 'thresholds': {'enter': enter, 'exit': exit, 'min_n_eff': min_n_eff}}


def history(db, backends, *, now, half_life_s=DEFAULT_HALF_LIFE_S):
    """Observations par canal depuis routing_events (connexion lecture seule)."""
    names = sorted(set(backends))
    out = {name: [] for name in names}
    if db is None or not names:
        return out
    marks = ','.join('?' * len(names))
    rows = db.execute('SELECT ts, channel, terminal_state FROM routing_events WHERE ts > ? AND channel IN (%s) '
                      'ORDER BY ts DESC, id DESC LIMIT ?' % marks,
                      (now - HORIZON_HALF_LIVES * half_life_s, *names, MAX_ROWS)).fetchall()
    for ts, channel, terminal in reversed(rows):
        ok = classify(terminal)
        if ok is not None:
            out[channel].append((ts, ok))
    return out


def fact(name, est):
    """Fait reliability/7 : (B, état, succès, essais, n_eff, last_seen|none, lower|none)."""
    return ('reliability', name, est['state'], est['successes'], est['trials'], est['n_eff'],
            'none' if est['last_seen'] is None else round(est['last_seen'], 3),
            'none' if est['lower'] is None else est['lower'])


def uncertain(f):
    """Annotation de preuve d'un fait incertain (proof_tree), sinon None."""
    if f and f[0] == 'reliability' and len(f) == 8:
        return {'state': f[2], 'successes': f[3], 'trials': f[4], 'n_eff': f[5],
                'last_seen': None if f[6] == 'none' else f[6], 'lower': None if f[7] == 'none' else f[7]}
    return None
