"""Adaptateur source Artificial Analysis -> external_rankings.

Endpoint reel valide le 29/10/2026 : GET /api/v2/data/llms/models (tier free,
x-api-key requise - la cle est stockee hors depot, permissions 600 ; la route
/language/models exige Pro, a ne pas utiliser). Structure verifiee : dict a
racine liste de 716 modeles, name/slug, pricing.price_1m_input_tokens et
price_1m_output_tokens (USD/Mtokens, pas de conversion),
median_time_to_first_token_seconds, evaluations.artificial_analysis_
intelligence_index.

Correspondance declarative uniquement : ingest() revalide tout.
"""

import hashlib
import json
import os
import re
import stat
import urllib.error
import urllib.request

import filesystem_guards

# #548 : /api/v2/data/llms/models répond 410 Gone depuis le 04/11/2026 (migration V2).
# La liste complète (/api/v2/language/models) exige l'offre Pro (403) ; la liste
# gratuite est paginée (200 modèles par page, 100 requêtes par 24 h).
MODELS_URL = 'https://artificialanalysis.ai/api/v2/language/models/free'
MAX_PAGES = 20
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
_SLUG_RE = re.compile(r'^[A-Za-z0-9._-]{1,128}$')


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse toute redirection afin de ne jamais recopier x-api-key vers un tiers."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, 'redirect_refused', headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect)
_STDLIB_URLOPEN = urllib.request.urlopen


def _urlopen(req, timeout):
    if urllib.request.urlopen is not _STDLIB_URLOPEN:
        return urllib.request.urlopen(req, timeout=timeout)
    return _OPENER.open(req, timeout=timeout)


def key_path():
    root = os.environ.get('REPRISE_SUPPORT') or os.path.expanduser(
        '~/Library/Application Support/Reprise')
    return os.path.join(root, 'credentials', 'artificial-analysis.key')


def load_key(path=None):
    """Cle depuis le stockage hors depot ; ValueError si absente, lien ou trop ouverte."""
    path = path or key_path()
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    except OSError as exc:
        raise ValueError(f'Cle Artificial Analysis introuvable : {exc}') from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or (info.st_mode & 0o077):
            os.close(fd)
            raise ValueError('Cle Artificial Analysis : fichier regulier 0600 proprietaire requis')
        with os.fdopen(fd, encoding='utf-8') as handle:
            key = handle.read().strip()
    except OSError as exc:
        raise ValueError(f'Cle Artificial Analysis introuvable : {exc}') from exc
    if not key:
        raise ValueError('Cle Artificial Analysis vide')
    return key


def save_key(value, path=None):
    """Ecrit la cle hors depot (0600, sauvegarde .bak 0600 atomique avant ecrasement) et
    retourne l'empreinte SHA-256 ; la valeur n'est jamais retournee."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError('Cle Artificial Analysis vide')
    path = path or key_path()
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    os.chmod(directory, 0o700)
    if os.path.lexists(path):
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError('Cle Artificial Analysis : fichier regulier proprietaire requis')
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        with os.fdopen(fd, encoding='utf-8') as handle:
            previous = handle.read().strip()
        if previous:
            filesystem_guards.atomic_write_0600(path + '.bak', (previous + '\n').encode('utf-8'))
    filesystem_guards.atomic_write_0600(path, (value.strip() + '\n').encode('utf-8'))
    fingerprint = hashlib.sha256(value.strip().encode('utf-8')).hexdigest()[:12]
    return {'saved': True, 'fingerprint': fingerprint, 'path': path}


def _get_page(page, key, timeout):
    request = urllib.request.Request(
        f'{MODELS_URL}?page={int(page)}', headers={'Accept': 'application/json'})
    request.add_unredirected_header('x-api-key', key)
    try:
        with _urlopen(request, timeout=timeout) as response:
            content_type = response.headers.get('Content-Type', '')
            if 'json' not in content_type:
                raise ValueError(f'Content-Type inattendu : {content_type!r}')
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError('Reponse Artificial Analysis trop volumineuse')
            return json.loads(raw.decode('utf-8', errors='replace'))
    except urllib.error.HTTPError as exc:
        # Code lisible sans l'URL ni la clé : 401 clé refusée, 403 offre insuffisante,
        # 410 point d'accès retiré, 429 quota de 24 h épuisé.
        raise ValueError(f'Artificial Analysis HTTP {exc.code}') from None


def fetch(timeout=30, max_pages=MAX_PAGES):
    """Telecharge toutes les pages de la liste gratuite ; retourne la liste
    brute. La separation reseau/SQLite reste integrale : rien n'est
    ecrit ici - ingest() revalide tout."""
    key = load_key()
    models = []
    for page in range(1, max_pages + 1):
        payload = _get_page(page, key, timeout)
        if isinstance(payload, list):   # forme ancienne : liste nue
            return models + payload
        data = payload.get('data') if isinstance(payload, dict) else None
        if not isinstance(data, list):
            raise ValueError('Structure inattendue : liste attendue')
        models.extend(data)
        if not (payload.get('pagination') or {}).get('has_more'):
            return models
    raise ValueError(f'Pagination non terminée après {max_pages} pages')


def _model_id(entry):
    """slug -> identifiant conforme au fetcher (^[A-Za-z0-9._-]{1,128}$) ;
    None si le slug est absent ou non normalisable."""
    slug = str(entry.get('slug') or (entry.get('name') or '').replace(' ', '_'))
    return slug if _SLUG_RE.match(slug) else None


def _blended_price(pricing):
    """Prix mixte 3:1 publié (offre Pro) ; sinon (3 × entrée + sortie) / 4, la
    définition d'Artificial Analysis (déjà appliquée à OpenRouter, #436)."""
    blended = pricing.get('price_1m_blended_3_to_1')
    if blended not in (None, ''):
        return float(blended)
    entree, sortie = pricing.get('price_1m_input_tokens'), pricing.get('price_1m_output_tokens')
    if entree in (None, '') or sortie in (None, ''):
        return None
    return (3 * float(entree) + float(sortie)) / 4


def _ttft_seconds(entry):
    """TTFT : performance_v3 (moyenne, depuis le 10/12/2026), puis l'ancienne
    médiane (performance.* ou champ de premier niveau des réponses antérieures)."""
    for value in ((entry.get('performance_v3') or {}).get('mean_time_to_first_token_seconds'),
                  (entry.get('performance') or {}).get('median_time_to_first_token_seconds'),
                  entry.get('median_time_to_first_token_seconds')):
        if value not in (None, ''):
            return value
    return None


def transform(payload, fetched_at=None):
    """Entrees AA -> enregistrements conformes a ingest(). Les valeurs
    absentes sont ignorees (on n'invente jamais)."""
    records = []
    for entry in payload:
        model = _model_id(entry)
        if not model:
            continue
        stamp = {'fetched_at': fetched_at} if fetched_at else {}
        try:
            blended = _blended_price(entry.get('pricing') or {})
            if blended is not None:
                records.append({'model': model, 'metric': 'price_per_mtok',
                                'value': blended, **stamp})
            # TTFT AA -> ttft_ms, jamais latency_ms : le temps jusqu'au premier
            # token n'est pas la latence perçue de la route (un modèle de
            # raisonnement à 139 s de TTFT reste un problème de TTFT).
            ttft = _ttft_seconds(entry)
            if ttft not in (None, ''):
                records.append({'model': model, 'metric': 'ttft_ms',
                                'value': float(ttft) * 1000.0, **stamp})
            index = ((entry.get('evaluations') or {})
                     .get('artificial_analysis_intelligence_index'))
            if index not in (None, ''):
                records.append({'model': model, 'metric': 'quality_index',
                                'value': float(index), **stamp})
        except (KeyError, TypeError, ValueError):
            continue
    return records
