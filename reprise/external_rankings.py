"""Cache de classements LLM externes (anti-injection par construction).

Les sources externes sont des DONNÉES, jamais des instructions : le fetcher
n'ingère que des enregistrements numériques conformes à une structure fermée ;
tout texte libre est rejeté avant SQLite. Le journal local routing_events
(mesures réelles) est censé dominer : l'externe n'est qu'un prior — priorité
NON implémentée à ce jour, voir route_metrics. Le cache
n'élargit jamais l'admissibilité (routing_events.admissible reste la porte) ;
il informe le choix ENTRE routes déjà admissibles.

Métriques : price_per_mtok (USD/Mtokens), latency_ms, ttft_ms, quality_index
(classes de compétences — extensible pour un routage thématique de chat à
terme, non implémenté). latency_ms n'accueille qu'une latence PERÇUE (temps
de réponse mesuré) ; ttft_ms accueille le time-to-first-token publié par une
source externe — un TTFT d'API n'est pas la latence perçue de la route.
Mapping modèle externe → canal : à la lecture via external_model_map, jamais
stocké dupliqué.
"""

import hashlib
import json
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request

VERSION = 6
DEFAULT_TTL_SECONDS = 86400

SOURCES = ('artificial-analysis', 'openrouter', 'lmarena')
METRICS = ('price_per_mtok', 'latency_ms', 'ttft_ms', 'quality_index')

# Classes de tâche acceptées par route_choice (lot ① routeur de délégation).
# None = comportement historique exact : moins cher parmi les admissibles.
TASK_CLASSES = ('rapide', 'exigeant', 'interactif')

# « exigeant » (#728) : qualité suffisante = au moins cette part de celle du meilleur
# modèle relevé. Un seuil fixe devient faux dès que l'échelle de la source change.
# En dessous, la route reste proposée avec un avertissement.
QUALITY_SHARE_EXIGEANT = 0.85
# Seuils (lot ①) en ms (synthèse v3 : TTFT 1000 = réactivité perçue, 2000 = tâche).
# Un candidat au-delà est éliminé, jamais interpolé ni replié payant.
LATENCY_MAX_MS_INTERACTIF = 2000.0
TTFT_MAX_MS_INTERACTIF = 1000.0

# Liste fermée de colonnes ; aucun autre champ n'est jamais ingéré.
_FIELDS = frozenset(('source', 'model', 'metric', 'value', 'fetched_at', 'source_url_hash'))
_MODEL_RE = re.compile(r'^[A-Za-z0-9._-]{1,128}$')

# Les listes fermées des CHECK sont générées depuis SOURCES/METRICS : la
# contrainte SQL et le filtre d'ingest ne peuvent pas diverger.
_RANKINGS_TABLE = (
    'CREATE TABLE IF NOT EXISTS external_rankings ('
    'source TEXT NOT NULL CHECK(source IN ('
    + ','.join(f"'{source}'" for source in SOURCES) + ')), '
    'model TEXT NOT NULL, '
    'metric TEXT NOT NULL CHECK(metric IN ('
    + ','.join(f"'{metric}'" for metric in METRICS) + ')), '
    'value REAL NOT NULL, '
    'fetched_at REAL NOT NULL, '
    'source_url_hash TEXT, '
    'PRIMARY KEY (source, model, metric))')

SCHEMA = (
    _RANKINGS_TABLE,
    'CREATE INDEX IF NOT EXISTS external_rankings_fresh ON external_rankings(metric, fetched_at)',
    'CREATE TABLE IF NOT EXISTS external_model_map ('
    'external_model TEXT NOT NULL, channel TEXT NOT NULL, '
    'PRIMARY KEY (external_model, channel))',
    'CREATE TABLE IF NOT EXISTS external_rankings_meta('
    'key TEXT PRIMARY KEY, value TEXT NOT NULL)',
)


def _recreate_rankings(db):
    """v5 → v6 : ajouter ttft_ms au CHECK(metric) impose de recréer la table.

    Les lignes latency_ms de la source 'artificial-analysis' deviennent ttft_ms :
    cet adaptateur y écrivait median_time_to_first_token_seconds, jamais une
    latence perçue. Les latency_ms des autres sources restent telles quelles :
    elles peuvent publier une vraie latence mesurée, et requalifier une valeur
    non identifiable au hasard serait une perte d'information silencieuse.
    """
    # Pas de DROP préalable de external_rankings_v5 : un résidu ferait échouer le
    # RENAME (visible) plutôt que d'écraser des données existantes en silence.
    db.execute('ALTER TABLE external_rankings RENAME TO external_rankings_v5')
    db.execute(_RANKINGS_TABLE)
    db.execute(
        'INSERT OR REPLACE INTO external_rankings'
        '(source,model,metric,value,fetched_at,source_url_hash) '
        'SELECT source, model, '
        "CASE WHEN metric='latency_ms' AND source='artificial-analysis' "
        "THEN 'ttft_ms' ELSE metric END, "
        'value, fetched_at, source_url_hash FROM external_rankings_v5')
    db.execute('DROP TABLE external_rankings_v5')


def setup(db):
    version = db.execute('PRAGMA user_version').fetchone()[0]
    if version > VERSION:
        raise ValueError(f'Schéma external_rankings inconnu : user_version={version}')
    with db:
        # v5 : external_model_map passe en clé composite (un modèle peut servir
        # plusieurs canaux). Table de correspondance reconstructible → re-création
        # sans perte (les mappings sont déclaratifs, pas mesurés).
        if version == 4:
            existing = {row[1] for row in db.execute('PRAGMA table_info(external_model_map)')}
            if 'channel' in existing:
                db.execute('DROP TABLE IF EXISTS external_model_map')
        # Détection sur le SQL réel de la table, pas sur user_version seul : une
        # table au CHECK périmé est recréée même si la version avait déjà bougé.
        row = db.execute("SELECT sql FROM sqlite_master WHERE type='table' "
                         "AND name='external_rankings'").fetchone()
        if row and 'ttft_ms' not in (row[0] or ''):
            _recreate_rankings(db)
        for statement in SCHEMA:
            db.execute(statement)
        _seed_model_map(db)
        db.execute(f'PRAGMA user_version = {VERSION}')
    return version


def _url_hash(url):
    return hashlib.sha256(url.encode()).hexdigest()[:16]


def ingest(db, source, records, url=''):
    """Ingère des enregistrements déjà parsés ; rejet strict, tout ou rien
    par enregistrement (les conformes sont écrits, les autres ignorés)."""
    if source not in SOURCES:
        raise ValueError(f'Source inconnue : {source}')
    now = time.time()
    accepted = rejected = 0
    for entry in records:
        try:
            if not isinstance(entry, dict) or not _FIELDS.issuperset(entry):
                raise ValueError('champ inattendu')
            model = entry['model']
            metric = entry['metric']
            value = float(entry['value'])
            if not isinstance(model, str) or not _MODEL_RE.match(model):
                raise ValueError('modèle invalide')
            if metric not in METRICS or value != value or value in (float('inf'), float('-inf')):
                raise ValueError('métrique invalide')
        except (KeyError, TypeError, ValueError):
            rejected += 1
            continue
        with db:
            db.execute('INSERT OR REPLACE INTO external_rankings'
                       '(source,model,metric,value,fetched_at,source_url_hash) '
                       'VALUES (?,?,?,?,?,?)',
                       (source, model, metric, value, now, _url_hash(url) if url else None))
        accepted += 1
    return accepted, rejected


MAX_RESPONSE_BYTES = 5 * 1024 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, 'redirect_refused', headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect)
_STDLIB_URLOPEN = urllib.request.urlopen


def fetch_url(url, timeout=10):
    """Télécharge et parse ; retourne la liste brute (le filtrage est dans ingest).
    Aucune donnée n'est écrite ici — la séparation fetch/ingest garantit que le
    réseau n'a jamais accès à SQLite. Réponse bornée en taille ; content-type
    JSON exigé."""
    if urllib.parse.urlsplit(url).scheme != 'https':
        raise ValueError('URL https:// requise')
    opener = urllib.request.urlopen if urllib.request.urlopen is not _STDLIB_URLOPEN else _OPENER.open
    with opener(url, timeout=timeout) as response:
        content_type = response.headers.get('Content-Type', '')
        if 'json' not in content_type:
            raise ValueError(f'Content-Type inattendu : {content_type!r}')
        payload = json.loads(response.read(MAX_RESPONSE_BYTES + 1).decode('utf-8', errors='replace'))
    if not isinstance(payload, list):
        raise ValueError('Structure inattendue : liste attendue')
    return payload


def ttl(db, source):
    row = db.execute('SELECT value FROM external_rankings_meta WHERE key=?',
                     (f'ttl_{source}',)).fetchone()
    return int(row[0]) if row else DEFAULT_TTL_SECONDS


def stale(db, source):
    row = db.execute('SELECT MAX(fetched_at) FROM external_rankings WHERE source=?',
                     (source,)).fetchone()
    return row is None or row[0] is None or time.time() - row[0] > ttl(db, source)


def refresh(db, source, url):
    """Recharge si le TTL est dépassé ; échec réseau → cache inchangé."""
    if not stale(db, source):
        return None
    try:
        records = fetch_url(url)
    except (OSError, ValueError):
        return None
    return ingest(db, source, records, url=url)


# Mappings initiaux canal → IDs externes, relevés sur les flux réels le
# 29/10/2026 (AA : 716 modèles, OpenRouter : 457). Les IDs OpenRouter sont
# déjà normalisés (vendor/model → vendor_model) : c'est la forme que
# l'adaptateur écrit dans le cache. À affiner avec le journal local.
CHANNEL_MODEL_MAP = {
    # openai_gpt-6.2-sol(-pro) : relevés sur openrouter.ai/api/v1/models le
    # 12/12/2026 (#436). Les 6.1 ne figurent plus au flux ; gardés tant que des
    # bases peuvent encore en contenir. L'opérateur corrige la table depuis
    # l'app (rankings-map-set/unset) : ces graines ne sont posées qu'une fois.
    'codex': ('openai_gpt-6.2-sol', 'openai_gpt-6.2-sol-pro',
              'openai_gpt-6.1-sol-pro', 'gpt-6-1-sol',
              'openai_gpt-6.1-terra', 'gpt-6-1-terra'),
    'claude-code': ('anthropic_claude-opus-5', 'claude-opus-5',
                    'anthropic_claude-opus-4.8'),
    # claude-desktop (#292) : AUCUN prix externe. Il est inclus dans
    # l'abonnement Claude (facturation déclarée « included » au registre) ; le
    # prix API d'Opus ne reflète pas son coût et le présentait comme une route
    # tarifée à l'API. Retiré : un prix absent ne vaut jamais zéro, la route
    # n'est simplement pas classée par prix.
    'claude-desktop': (),
    'foundation-models': (),  # local : aucune donnée externe pertinente
    'ironclaw': (),
    'autoclaw-app': (),       # modèle choisi dans l'app
    'remote-ssh': (),         # agent quelconque d'une autre machine
    'super-decider': (),      # classifieur interne : pas de classement public
    'asi1': (),               # pas de classement public fiable
    'asi1-mini': (),
}


SEEDED_KEY = 'model_map_seeded'


def _seed_model_map(db):
    """Graines posées une seule fois par base (#436) : une correspondance retirée
    par l'opérateur n'est jamais recréée au démarrage suivant. Appelée dans la
    transaction de setup()."""
    if db.execute('SELECT 1 FROM external_rankings_meta WHERE key=?', (SEEDED_KEY,)).fetchone():
        return 0
    inserted = 0
    for channel, externals in CHANNEL_MODEL_MAP.items():
        for model in externals:
            inserted += db.execute('INSERT OR IGNORE INTO external_model_map VALUES (?,?)',
                                   (model, channel)).rowcount
    db.execute('INSERT OR REPLACE INTO external_rankings_meta VALUES (?,?)', (SEEDED_KEY, '1'))
    return inserted


def canonical_model(model):
    """Clé de rapprochement entre sources (#436) : minuscules, préfixe fournisseur
    retiré (OpenRouter « openai_gpt-6.2-sol » → « gpt-6.2-sol »), « . » → « - »
    (AA écrit « gpt-6-2-sol »). Les variantes (« _batch », « _free ») restent
    distinctes : elles n'ont pas le même prix."""
    key = str(model).strip().lower()
    if '_' in key:
        key = key.split('_', 1)[1]
    return key.replace('.', '-')


def route_key(channel, model):
    """Entrée de external_model_map propre au modèle d'une route (« autoclaw/GLM-5.3 »)."""
    return f'{channel}/{model}'


def mapped_models(db, channel, model=None):
    """Clés canoniques des modèles externes rattachés à un canal ou à une route.

    Avec un modèle de route : ses correspondances propres, plus son propre nom
    s'il est relevé tel quel par une source (aucune invention : le nom vient de
    la route, la mesure de la source). Sans modèle : correspondances du canal."""
    target = route_key(channel, model) if model else channel
    keys = {canonical_model(row[0]) for row in db.execute(
        'SELECT external_model FROM external_model_map WHERE channel=?', (target,))}
    if model:
        keys.add(canonical_model(model))
    return keys


def map_set(db, target, external_model):
    """Rattache un modèle relevé à un canal ou une route. Le modèle doit avoir été
    relevé par au moins une source : jamais d'identifiant inventé."""
    if not isinstance(target, str) or not re.match(r'^[A-Za-z0-9._-]{1,64}(/[A-Za-z0-9._:-]{1,128})?$', target):
        raise ValueError(f'cible invalide : {target!r}')
    if not isinstance(external_model, str) or not _MODEL_RE.match(external_model):
        raise ValueError(f'modèle externe invalide : {external_model!r}')
    if not db.execute('SELECT 1 FROM external_rankings WHERE model=? LIMIT 1', (external_model,)).fetchone():
        raise ValueError(f'modèle jamais relevé par une source : {external_model!r}')
    with db:
        db.execute('INSERT OR IGNORE INTO external_model_map VALUES (?,?)', (external_model, target))
    return {'target': target, 'external_model': external_model}


def map_unset(db, target, external_model):
    with db:
        removed = db.execute('DELETE FROM external_model_map WHERE channel=? AND external_model=?',
                             (target, external_model)).rowcount
    if not removed:
        raise ValueError('correspondance inexistante')
    return {'target': target, 'external_model': external_model, 'removed': True}


def map_rows(db):
    return [{'target': target, 'external_model': model, 'measured': bool(measured)}
            for target, model, measured in db.execute(
                'SELECT m.channel, m.external_model, '
                'EXISTS(SELECT 1 FROM external_rankings r WHERE r.model=m.external_model) '
                'FROM external_model_map m ORDER BY m.channel, m.external_model')]


def search_models(db, query='', limit=50):
    """Modèles relevés, par clé canonique, avec leurs valeurs par source et métrique."""
    needle = canonical_model(query) if query else ''
    found = {}
    for source, model, metric, value, fetched in db.execute(
            'SELECT source, model, metric, value, fetched_at FROM external_rankings ORDER BY model'):
        key = canonical_model(model)
        if needle and needle not in key:
            continue
        entry = found.setdefault(key, {'key': key, 'ids': set(), 'metrics': {}, 'fetched_at': 0})
        entry['ids'].add(model)
        entry['metrics'].setdefault(metric, {})[source] = value
        entry['fetched_at'] = max(entry['fetched_at'], fetched)
    rows = sorted(found.values(), key=lambda item: item['key'])[:max(1, min(int(limit), 500))]
    return [dict(item, ids=sorted(item['ids'])) for item in rows]


def status(db):
    """État par source pour l'UI : volume, fraîcheur, dernière erreur, échéance."""
    now = time.time()
    sources = {}
    for source in REFRESH_SOURCES:
        count, newest = db.execute('SELECT COUNT(*), MAX(fetched_at) FROM external_rankings WHERE source=?',
                                   (source,)).fetchone()
        meta = refresh_meta(db, source)
        base = ttl(db, source)
        due = (newest or 0) + base
        failures = meta['failures']
        if failures:
            try:
                due = max(due, float(meta['last_attempt'] or 0) + backoff_delay(base, failures))
            except (TypeError, ValueError):
                pass
        sources[source] = {'records': count, 'fetched_at': newest, 'stale': stale(db, source),
                           'next_attempt_at': due if newest or failures else now, **meta}
    mapped = db.execute('SELECT COUNT(*) FROM external_model_map').fetchone()[0]
    return {'sources': sources, 'model_map': mapped, 'checked_at': now}


def populate_model_map(db):
    """Insère les mappings initiaux canal → modèle externe, idempotent.
    Jointure sur le nom de modèle seul : route_metrics agrège déjà toutes
    les sources, et les flux AA/OpenRouter partagent les mêmes identifiants."""
    inserted = 0
    for channel, externals in CHANNEL_MODEL_MAP.items():
        for model in externals:
            row = db.execute('SELECT 1 FROM external_model_map '
                             'WHERE external_model=? AND channel=?',
                             (model, channel)).fetchone()
            if not row:
                db.execute('INSERT INTO external_model_map VALUES (?,?)',
                           (model, channel))
                inserted += 1
    db.commit()
    return inserted


def refresh_by_source(db, source, force=False):
    """Dispatch par source : stale → fetch (adaptateur) → transform → ingest.
    Le réseau n'écrit jamais directement — ingest revalide tout. Retour :
    (accepted, rejected), ou None si pas stale, ou None en échec réseau."""
    if source not in ('openrouter', 'artificial-analysis'):
        raise ValueError(f'Source inconnue : {source}')
    if not force and not stale(db, source):
        return None
    try:
        if source == 'openrouter':
            import openrouter_adapter
            payload = openrouter_adapter.fetch()
            records = openrouter_adapter.transform(payload)
        else:
            import artificial_analysis_adapter
            payload = artificial_analysis_adapter.fetch()
            records = artificial_analysis_adapter.transform(payload)
    except (OSError, ValueError) as exc:
        # Classe seule (jamais le message : urllib y met l'URL) ; lue par
        # refresh_due pour tracer la cause sans exposer de contenu.
        _meta_set(db, f'refresh_error_class_{source}', type(exc).__name__)
        return None
    return ingest(db, source, records)


# Sources réellement rafraîchissables (lmarena figure dans SOURCES mais n'a
# pas d'adaptateur : refresh_by_source lève ValueError, refresh_due l'ignore).
REFRESH_SOURCES = ('artificial-analysis', 'openrouter')
# Backoff : 1×, 2×, 4× l'intervalle de base (ttl de la source), puis plafond 4×.
BACKOFF_CAP_FACTOR = 4
# Bail anti-double écriture : plus long que les timeouts réseau (10–30 s).
REFRESH_LEASE_SECONDS = 120


def _meta(db, key, default=None):
    row = db.execute('SELECT value FROM external_rankings_meta WHERE key=?', (key,)).fetchone()
    return row[0] if row else default


def _meta_set(db, key, value):
    with db:
        db.execute('INSERT OR REPLACE INTO external_rankings_meta VALUES (?,?)', (key, str(value)))


def _failures(db, source):
    try:
        return max(0, int(_meta(db, f'refresh_failures_{source}', '0')))
    except (TypeError, ValueError):
        return 0


def backoff_delay(base, failures):
    """Délai minimal entre deux tentatives après `failures` échecs consécutifs.
    0 sans échec : le TTL reste la seule condition de déclenchement."""
    if not failures:
        return 0
    return int(base) * min(2 ** (failures - 1), BACKOFF_CAP_FACTOR)


def _wait_seconds(db, source, now):
    """Temps restant avant nouvelle tentative, 0 si le backoff est écoulé.
    Un last_attempt ancien (machine en veille, timer arrêté) donne 0 : la
    reprise est immédiate dès que stale() est vrai."""
    failures = _failures(db, source)
    if not failures:
        return 0
    try:
        last = float(_meta(db, f'refresh_attempt_{source}', '0') or 0)
    except (TypeError, ValueError):
        return 0
    return max(0.0, last + backoff_delay(ttl(db, source), failures) - now)


def _claim(db, source, now):
    """Bail atomique : True si ce tick possède le rafraîchissement.

    INSERT OR IGNORE puis UPDATE conditionnel dans une même transaction
    d'écriture ; SQLite sérialise, donc un second tick concurrent voit un bail
    futur et repart en 'skipped' sans doubler le réseau ni les écritures."""
    key = f'refresh_lease_{source}'
    with db:
        db.execute('INSERT OR IGNORE INTO external_rankings_meta VALUES (?,?)', (key, '0'))
        cursor = db.execute(
            'UPDATE external_rankings_meta SET value=? WHERE key=? AND CAST(value AS REAL)<=?',
            (str(now + REFRESH_LEASE_SECONDS), key, now))
        return cursor.rowcount == 1


def _record_failure(db, source, now, code):
    """Trace d'échec anonymisée P0 : type/classe seulement, jamais le message
    (urllib y inclut l'URL) ni un contenu de réponse."""
    failures = _failures(db, source) + 1
    with db:
        db.execute('INSERT OR REPLACE INTO external_rankings_meta VALUES (?,?)',
                   (f'refresh_failures_{source}', str(failures)))
        db.execute('INSERT OR REPLACE INTO external_rankings_meta VALUES (?,?)',
                   (f'refresh_attempt_{source}', str(now)))
        db.execute('INSERT OR REPLACE INTO external_rankings_meta VALUES (?,?)',
                   (f'last_error_{source}', str(code)[:64]))
    return failures


def _record_success(db, source, now):
    with db:
        db.execute('INSERT OR REPLACE INTO external_rankings_meta VALUES (?,?)',
                   (f'last_refresh_{source}', str(now)))
        db.execute('INSERT OR REPLACE INTO external_rankings_meta VALUES (?,?)',
                   (f'refresh_attempt_{source}', str(now)))
        db.execute('INSERT OR REPLACE INTO external_rankings_meta VALUES (?,?)',
                   (f'refresh_failures_{source}', '0'))
        db.execute('DELETE FROM external_rankings_meta WHERE key=?',
                   (f'refresh_error_class_{source}',))
        db.execute('DELETE FROM external_rankings_meta WHERE key=?',
                   (f'last_error_{source}',))


def refresh_due(db, sources=None, now=None, force=False):
    """Rafraîchit les sources dues, avec tolérance de panne intégrale.

    INVARIANT : aucun échec (réseau, 403, clé absente, timeout, valeur,
    exception inattendue) ne remonte à l'appelant et aucun ne vide le cache —
    le cache périmé reste servi, l'échec est seulement tracé. Le TTL (`stale`)
    est la seule condition de déclenchement ; le backoff ne fait que différer
    une tentative. Retour : {source: {'status': 'ok'|'skipped'|'failed',
    'accepted': int, 'rejected': int, 'failures': int, 'reason': str|None}}.

    Appelé à chaque tick par scheduler.refresh_external, sur state/expert.sqlite
    (#436) ; échec et lenteur sont contenus, l'appel est borné par le TTL.

    force=True (demande explicite de l'opérateur depuis l'app) ignore le TTL et
    le backoff, jamais le bail : deux relevés ne se chevauchent pas.
    """
    now = time.time() if now is None else float(now)
    report = {}
    for source in (REFRESH_SOURCES if sources is None else sources):
        entry = {'status': 'skipped', 'accepted': 0, 'rejected': 0,
                 'failures': _failures(db, source), 'reason': None}
        report[source] = entry
        if source not in REFRESH_SOURCES:
            entry['reason'] = 'unknown-source'
            continue
        try:
            if not force and not stale(db, source):
                entry['reason'] = 'fresh'
                continue
            if not force and _wait_seconds(db, source, now) > 0:
                entry['reason'] = 'backoff'
                continue
            if not _claim(db, source, now):
                entry['reason'] = 'concurrent'
                continue
            try:
                result = refresh_by_source(db, source, force=force)
            finally:
                _meta_set(db, f'refresh_lease_{source}', 0)
            if result is None:
                # refresh_by_source a déjà absorbé l'exception : on récupère la
                # classe qu'il a tracée (sans message) pour un diagnostic utile.
                reason = _meta(db, f'refresh_error_class_{source}', 'refresh-unavailable')
                entry.update(status='failed', reason=reason)
                entry['failures'] = _record_failure(db, source, now, reason)
                continue
            accepted, rejected = result
            _record_success(db, source, now)
            entry.update(status='ok', accepted=accepted, rejected=rejected, failures=0)
        except Exception as exc:  # tout échec est contenu et tracé
            entry.update(status='failed', reason=type(exc).__name__)
            try:
                entry['failures'] = _record_failure(db, source, now, type(exc).__name__)
            except Exception:
                pass
    return report


def refresh_meta(db, source):
    """Vue consultable de la trace de rafraîchissement d'une source (test/UI)."""
    return {'last_refresh': _meta(db, f'last_refresh_{source}'),
            'last_attempt': _meta(db, f'refresh_attempt_{source}'),
            'last_error': _meta(db, f'last_error_{source}'),
            'failures': _failures(db, source)}


def route_metrics(db, channel, model=None):
    """Métriques d'un canal, ou du modèle précis d'une route (model), d'après le
    cache externe. Une clé par entrée de METRICS est toujours présente (dont
    ttft_ms) ; None = non mesuré, jamais zéro.

    Les modèles sont rapprochés entre sources par canonical_model (#436) : sans
    cela, AA (« claude-opus-5 ») et OpenRouter (« anthropic_claude-opus-5 »)
    n'étaient jamais comparés et aucune valeur n'était corroborée.

    Le journal local routing_events n'est PAS lu ici (aucune colonne de durée) :
    toute valeur vient de l'externe ; routing_events reste la porte
    d'admissibilité via admissible().

    Divergence >50 % entre sources sur un même modèle : sur quality_index, seule
    la qualité est abandonnée (None) ; sur price_per_mtok, latency_ms, ttft_ms,
    abandon global des valeurs externes — jamais de moyenne, jamais de
    substitution. conflict=True signale le désaccord sans rien décider.
    Plusieurs modèles rattachés : la plus petite valeur l'emporte (inchangé)."""
    result = dict.fromkeys(METRICS)
    result.update(origin=None, conflict=False)
    keys = mapped_models(db, channel, model)
    if not keys:
        return result
    external = {}
    fatal = False
    for metric in METRICS:
        per_model = {}
        for source, raw, value in db.execute(
                'SELECT source, model, value FROM external_rankings WHERE metric=?', (metric,)):
            key = canonical_model(raw)
            if key in keys:
                per_model.setdefault(key, {})[source] = value
        divergent = False
        for by_source in per_model.values():
            corroborated = [v for v in by_source.values() if v is not None]
            if len(corroborated) >= 2:
                spread = max(corroborated) - min(corroborated)
                floor = min(abs(v) for v in corroborated)
                if (floor == 0 and spread > 0) or (floor > 0 and spread / floor > 0.5):
                    divergent = True
                    break
        if divergent:
            result['conflict'] = True
            if metric == 'quality_index':
                continue
            fatal = True
            break
        values = [v for by_source in per_model.values() for v in by_source.values()]
        if values:
            external[metric] = min(values)
    if not fatal and external:
        result.update(external, origin='external-cache')
    return result


def quality_floor(db):
    """Indice de qualité suffisant pour « exigeant » ; None si rien n'est relevé."""
    marks = ','.join('?' * len(REFRESH_SOURCES))    # lmarena : autre échelle
    best = db.execute("SELECT MAX(value) FROM external_rankings WHERE metric='quality_index' "
                      f'AND source IN ({marks})', REFRESH_SOURCES).fetchone()[0]
    return None if best is None else best * QUALITY_SHARE_EXIGEANT


def quality_warning(db, metrics):
    """Avertissement pour une route retenue en « exigeant », ou None si sa qualité suffit."""
    quality, floor = metrics['quality_index'], quality_floor(db)
    if quality is None or floor is None:
        return 'qualité non mesurée pour cette route'
    if quality < floor:
        return 'qualité %.0f, en dessous du niveau conseillé (%.0f)' % (quality, floor)
    return None


def _demanding_choice(db, measured):
    """« exigeant » en automatique : la moins chère des routes de qualité suffisante ;
    sinon la meilleure qualité mesurée ; sinon la première de la liste. Un prix absent
    ne vaut pas zéro : la route passe après celles dont le prix est connu."""
    if not measured:
        return None
    good = [item for item in measured if quality_warning(db, item[1]) is None]
    if good:
        return min(good, key=lambda item: (item[1]['price_per_mtok'] is None,
                                           item[1]['price_per_mtok'] or 0))[0]
    return max(measured, key=lambda item: (item[1]['quality_index'] is not None,
                                           item[1]['quality_index'] or 0))[0]


def route_choice(db, channels, automatic=True, task_class=None):
    """Choix ENTRE routes déjà admissibles uniquement. Pré-filtre par
    routing_events.admissible ; automatic=True ne peut retourner qu'une route
    free/included. Retourne None si aucune route admissible, ou (hors chemin
    automatique sans classe de tâche, #310) aucune route mesurable.

    task_class (lot ①) :
    - None : comportement historique exact (moins cher parmi les survivants).
    - 'exigeant' : préfère une qualité proche du meilleur modèle relevé. En automatique,
      une route admissible est toujours proposée ; quality_warning dit si sa qualité est
      insuffisante ou non mesurée (décision opérateur 26/12, #728).
    - 'interactif' : exige latency_ms et ttft_ms mesurés et sous leurs seuils.
    - 'rapide' : préférence à une route locale free (hors ironclaw) au prix
      corroboré, sinon moins cher.
    Aucun repli payant implicite : un candidat éliminé disparaît, on ne
    retombe jamais dessus. En automatic (défenses en profondeur) : ironclaw
    jamais élu ; pour une classe explicite, les vetos de disponibilité de
    routing_events sont consommés ici (jamais l'inverse : un veto n'élargit
    rien). Le chemin None n'applique pas les vetos ; branchement expert_mcp
    hors périmètre de ce lot."""
    if task_class is not None and task_class not in TASK_CLASSES:
        raise ValueError(f'Classe de tâche inconnue : {task_class!r}')
    import routing_events
    import backend_registry
    # Un candidat peut être un couple (canal, modèle de route) : ses mesures sont
    # alors celles de ce modèle (#436). Le canal reste la valeur retournée.
    models = {}
    names = []
    for item in channels:
        name, model = item if isinstance(item, tuple) else (item, None)
        if name not in models:
            models[name] = model
            names.append(name)
    channels = names
    admissible = [ch for ch in channels if routing_events.admissible(db, ch, automatic)[0]]
    if automatic:
        # Défense en profondeur : jamais élu en auto (registre, auto_route —
        # ironclaw) ; les portes du manifeste restent l'application primaire.
        admissible = [ch for ch in admissible if ch not in backend_registry.NEVER_AUTO_BACKENDS]
        if task_class is not None:
            # Un canal vetôé (disponibilité) disparaît des candidats d'une
            # classe explicite — filtré avant route_metrics (économie de calcul).
            admissible = [ch for ch in admissible if not routing_events.vetos(db, ch)]
    measured = [(ch, route_metrics(db, ch, models.get(ch))) for ch in admissible]
    if task_class == 'rapide':
        # Priorité au local free SANS exigence de prix corroboré (synthèse
        # Meta AI : foundation-models n'a aucune cote externe, exiger un prix
        # rendrait la priorité morte). Hors ironclaw (contractuel) ; en auto,
        # les vetos ont déjà retiré les canaux indisponibles de admissible.
        for ch in admissible:
            if (ch not in backend_registry.NEVER_AUTO_BACKENDS
                    and routing_events.admissible(db, ch, True)[1] == 'free'):
                return ch
    if task_class == 'exigeant' and automatic:
        # Un backend léger n'est jamais servi ici, comme plus bas sans prix (#310).
        return _demanding_choice(db, [(ch, m) for ch, m in measured if not backend_registry.light(ch)])
    scored = []
    for ch, m in measured:
        if m['price_per_mtok'] is None:
            continue
        if task_class == 'exigeant' and quality_warning(db, m):
            continue
        if task_class == 'interactif' and (
                m['latency_ms'] is None or m['ttft_ms'] is None
                or m['latency_ms'] > LATENCY_MAX_MS_INTERACTIF
                or m['ttft_ms'] > TTFT_MAX_MS_INTERACTIF):
            continue
        scored.append((ch, m))
    if not scored:
        if automatic and task_class is None:
            # #310 (arbitrage coordinateur 30/11) : une route free/included
            # (plan à coût fixe) n'a pas besoin d'un prix pour être servie en
            # substitution. Sans aucun candidat au prix corroboré, le premier
            # admissible (free/included, ordre des candidats) est retenu. Le
            # prix absent ne vaut toujours pas zéro : un candidat au prix
            # corroboré reste préféré ; la classe interactif garde ses
            # exigences de mesure. Capacité
            # comparable seulement (arbitrage 30/11) : un backend léger ou
            # local (registre, light : foundation-models) n'est jamais servi
            # sans prix — pas de dégradation silencieuse.
            plans = [ch for ch in admissible if not backend_registry.light(ch)]
            return plans[0] if plans else None
        return None
    return min(scored, key=lambda item: item[1]['price_per_mtok'])[0]
