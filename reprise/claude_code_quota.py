"""Quotas Claude lus dans le cache local de Claude Code (#15) — lecture seule.

Source retenue (décision opérateur du 30/11) : '~/.claude.json', écrit par
Claude Code lui-même, lisible même quand aucune application Claude ne tourne.

- 'cachedUsageUtilization' : 'fetchedAtMs' (ms epoch), 'accountUuid' et
  'utilization.five_hour' / 'utilization.seven_day' ->
  {utilization: 0..100, resets_at: ISO 8601 avec décalage} ;
- 'oauthAccount' : 'accountUuid', 'organizationUuid', 'organizationType',
  'billingType' (plan).

Règles :
- jamais d'écriture de '~/.claude.json' ni de 'settings.json' ; aucune
  lecture de Keychain, token OAuth, '.credentials.json' ni du 'config.json'
  de Desktop (il porte un cache de tokens) ;
- observe() ne lance jamais le CLI 'claude' ; seul request_usage() le fait, sans
  tour de modèle (#612), car ce cache n'est rafraîchi que lorsque Claude Code
  affiche lui-même '/usage' ;
- les identifiants bruts ne sortent jamais de ce module : l'appelant fournit
  opaque(kind, value) (HMAC local du registre quota_knowledge) ;
- l'âge d'un relevé se calcule sur 'fetchedAtMs', jamais sur le mtime ;
- états par fenêtre : 'fresh' (< 10 min), 'stale_lower_bound' (relevé
  périmé mais échéance future : l'usage ne fait que croître dans une fenêtre,
  la valeur est un minimum), 'reset_elapsed' (échéance passée : usage depuis
  inconnu, jamais l'ancienne valeur), 'unknown'.
"""
from __future__ import annotations

from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import stat
import time

CLAUDE_JSON = Path.home() / '.claude.json'
CLAUDE_PROJECTS = Path.home() / '.claude' / 'projects'
DESKTOP_PLAN_USAGE = Path.home() / 'Library/Application Support/Claude/plan-usage-history.json'
MAX_AGE = 600.0           # fraîcheur : 10 min (décision opérateur)
CLOCK_SKEW = 60.0         # tolérance d'horloge pour un relevé daté du futur
MAX_BYTES = 32 * 1024 * 1024
RETRIES = 2
RETRY_DELAY = 0.05
WINDOWS = (('five_hour', 300), ('seven_day', 10080))
SOURCE = 'claude_code.local_cache'
SOURCE_LABEL = 'Claude Code · cache local'
DESKTOP_SOURCE_LABEL = 'Claude Desktop · journal'

# Valeurs observées localement le 30/11 : claude_pro / stripe_subscription.
# Les autres entrées suivent la même convention de nommage mais n'ont pas été
# observées sur ce poste : plan_verified False.
PLANS = {'claude_pro': ('pro', True), 'claude_max': ('max', False),
         'claude_team': ('team', False), 'claude_enterprise': ('enterprise', False)}
SUBSCRIPTION_BILLING = {'stripe_subscription', 'apple_subscription', 'google_play_subscription'}
# Présence de NOMS de clés uniquement ; les valeurs ne sont jamais lues.
API_KEY_FIELDS = ('primaryApiKey', 'customApiKeyResponses')
_UUID = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')


def _number(value, low=0.0, high=float('inf')):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and low <= value <= high)


def _uuid(value):
    return value.lower() if isinstance(value, str) and _UUID.fullmatch(value) else None


def iso_epoch(value):
    """ISO 8601 avec décalage explicite -> epoch ; une date sans fuseau est refusée."""
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    try:
        epoch = parsed.timestamp()
    except (OverflowError, OSError, ValueError):
        return None
    return epoch if math.isfinite(epoch) and epoch > 0 else None


def read_json(path, *, retries=RETRIES, delay=RETRY_DELAY, sleep=time.sleep):
    """Lecture bornée et tolérante : (status, document|None).

    Le fichier est réécrit souvent par Claude Code : un JSON tronqué est relu
    brièvement, puis déclaré 'truncated' (quota inconnu), jamais réparé.
    """
    attempts = max(1, int(retries) + 1)
    status = 'unreadable'
    for attempt in range(attempts):
        descriptor = None
        try:
            descriptor = os.open(str(path), os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_CLOEXEC', 0))
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                return 'unreadable', None
            if info.st_size > MAX_BYTES:
                return 'too_large', None
            with os.fdopen(descriptor, 'rb') as handle:
                descriptor = None
                raw = handle.read(MAX_BYTES + 1)
                if len(raw) > MAX_BYTES:
                    return 'too_large', None
        except FileNotFoundError:
            return 'absent', None
        except OSError:
            return 'unreadable', None
        finally:
            if descriptor is not None:
                os.close(descriptor)
        try:
            document = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, ValueError, RecursionError):
            status = 'truncated'
            if attempt + 1 < attempts:
                sleep(delay)
            continue
        return ('readable', document) if isinstance(document, dict) else ('invalid', None)
    return status, None


def plan_of(account):
    """(plan, verified) depuis oauthAccount ; valeurs hors liste -> unknown."""
    if not isinstance(account, dict):
        return 'unknown', False
    org_type = account.get('organizationType')
    plan, verified = PLANS.get(org_type, ('unknown', False)) if isinstance(org_type, str) else ('unknown', False)
    billing = account.get('billingType')
    if plan == 'unknown' and isinstance(billing, str) and billing in SUBSCRIPTION_BILLING:
        plan = 'subscription'
    return plan, verified


def window_state(name, duration, used, resets_at, fetched_at, now, max_age=MAX_AGE):
    """État d'une fenêtre à l'instant now ; ne restitue jamais une valeur obsolète."""
    base = {'name': name, 'duration_minutes': duration, 'resets_at': resets_at,
            'used_percent': None, 'used_percent_min': None, 'remaining_percent': None}
    if not _number(used, 0, 100) or not _number(fetched_at, 1):
        return dict(base, state='unknown')
    age = now - fetched_at
    if age < -CLOCK_SKEW:
        return dict(base, state='clock_skew')
    if resets_at is not None and resets_at <= now:
        return dict(base, state='reset_elapsed')
    if age <= max_age:
        return dict(base, state='fresh', used_percent=float(used), remaining_percent=100.0 - float(used))
    if resets_at is not None:
        return dict(base, state='stale_lower_bound', used_percent_min=float(used))
    return dict(base, state='unknown')


def extract(document):
    """Champs autorisés seulement ; les identifiants restent bruts (à hacher par l'appelant)."""
    if not isinstance(document, dict):
        return None
    account = document.get('oauthAccount')
    account = account if isinstance(account, dict) and _uuid(account.get('accountUuid')) else None
    if account is None:
        auth = 'api_key' if any(field in document for field in API_KEY_FIELDS) else 'none'
        plan, verified = 'unknown', False
    else:
        auth = 'claude_ai'
        plan, verified = plan_of(account)
    cache = document.get('cachedUsageUtilization')
    cache = cache if isinstance(cache, dict) else None
    fetched_ms = cache.get('fetchedAtMs') if cache else None
    fetched_at = fetched_ms / 1000.0 if _number(fetched_ms, 1) else None
    utilization = cache.get('utilization') if cache else None
    windows = []
    issues = []
    if cache is None:
        issues.append('cache_absent')
    elif not isinstance(utilization, dict):
        issues.append('utilization_absent')
    else:
        for name, duration in WINDOWS:
            value = utilization.get(name)
            if not isinstance(value, dict):
                continue
            used = value.get('utilization')
            if not _number(used, 0, 100):
                issues.append('invalid_utilization')
                used = None
            reset = iso_epoch(value.get('resets_at'))
            if value.get('resets_at') is not None and reset is None:
                issues.append('invalid_reset')
            windows.append({'name': name, 'duration_minutes': duration, 'used': used, 'resets_at': reset})
        if not windows:
            issues.append('no_window')
    if cache is not None and fetched_at is None:
        issues.append('fetched_at_invalid')
    return {'auth': auth, 'plan': plan, 'plan_verified': verified,
            'account': _uuid(account.get('accountUuid')) if account else None,
            'organization': _uuid(account.get('organizationUuid')) if account else None,
            'cache_account': _uuid(cache.get('accountUuid')) if cache else None,
            'fetched_at': fetched_at, 'windows': windows, 'issues': sorted(set(issues))}


def desktop_organization(path=DESKTOP_PLAN_USAGE):
    """Organisation la plus récente de l'historique d'usage de Desktop (fichier sans credentials).

    Ce fichier ne contient que des échantillons {t, org, u} ; il prouve une
    ORGANISATION, pas un compte. Le 'config.json' de Desktop n'est pas lu :
    il porte un cache de tokens OAuth.
    """
    status, document = read_json(path, retries=0)
    if status != 'readable':
        return None
    samples = document.get('samples')
    if not isinstance(samples, list):
        return None
    best = None
    for sample in samples[-2000:]:
        if not isinstance(sample, dict) or not _number(sample.get('t'), 1):
            continue
        org = _uuid(sample.get('org'))
        if org and (best is None or sample['t'] > best[0]):
            best = (sample['t'], org)
    return best[1] if best else None


DESKTOP_USAGE_SOURCE = 'claude_desktop.plan_usage_history'
DESKTOP_USAGE_LABEL = 'Claude Desktop · historique d’usage'
DESKTOP_USAGE_WINDOWS = (('fh', 'five_hour', 300), ('sd', 'seven_day', 10080))

# --- #612 : relevé demandé à Claude Code, sans tour de modèle ---------------------
REFRESH_KEY = 'claude_usage_refresh'    # scheduler_meta : dernière tentative et son statut
REFRESH_INTERVAL = 420.0                # MAX_AGE moins les 60 s du tick et les 60 s de relecture de l'app
REFRESH_FORCED_INTERVAL = 30.0          # bouton « Lire les quotas »
REFRESH_RETRY = 1800.0                  # après un échec, sans insister auprès du fournisseur
REFRESH_TIMEOUT = 20
USAGE_REQUEST = json.dumps({'type': 'control_request', 'request_id': 'reprise-usage',
                            'request': {'subtype': 'get_usage', 'skip_behaviors': True}}) + '\n'
# Liste blanche : aucune clé API héritée (G1), seule la connexion claude.ai native sert.
USAGE_ENV = ('HOME', 'USER', 'LOGNAME', 'PATH', 'TMPDIR', 'LANG', 'LC_ALL', 'SSL_CERT_FILE', 'SSL_CERT_DIR')


def usage_status(output):
    """Statut de la réponse 'get_usage' ; les valeurs se lisent ensuite dans le cache."""
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        answer = event.get('response') if isinstance(event, dict) and event.get('type') == 'control_response' else None
        if not isinstance(answer, dict) or answer.get('request_id') != 'reprise-usage':
            continue
        data = answer.get('response')
        if answer.get('subtype') != 'success' or not isinstance(data, dict):
            return 'refused'
        if data.get('rate_limits_available') is not True:
            return 'not_applicable'  # clé API, fournisseur tiers ou CLI déconnecté
        return 'observed' if isinstance(data.get('rate_limits'), dict) else 'unavailable'
    return 'no_answer'


def request_usage(program=None, *, runner=None):
    """Fait relever à Claude Code ses limites d'abonnement (les données de '/usage').

    Requête de contrôle seule, puis fin de l'entrée : aucun message utilisateur,
    donc aucun tour de modèle, aucun coût, aucune session enregistrée. Claude Code
    garde ses identifiants et réécrit lui-même 'cachedUsageUtilization' dans
    '~/.claude.json' (constaté le 28/12, Claude Code 2.1.357). L'API est déclarée
    expérimentale : une forme inattendue donne un statut d'échec, jamais une valeur.
    """
    import tempfile
    import claude_expert
    program = program or claude_expert.default_program()
    if not program:
        return 'cli_absent'
    env = {key: os.environ[key] for key in USAGE_ENV if key in os.environ} | {'DISABLE_AUTOUPDATER': '1'}
    command = [program, '--print', '--verbose', '--input-format', 'stream-json', '--output-format', 'stream-json',
               '--no-session-persistence', '--setting-sources', '', '--strict-mcp-config', '--tools', '']
    try:
        with tempfile.TemporaryDirectory(prefix='reprise-usage-') as folder:
            _, output, _ = (runner or claude_expert.run)(command, folder, env, USAGE_REQUEST, REFRESH_TIMEOUT)
    except TimeoutError:
        return 'timed_out'
    except (OSError, ValueError, OverflowError):
        return 'failed'
    return usage_status(output)


def refresh_usage(db, *, now=None, force=False, path=None, requester=None):
    """Rafraîchit le cache de Claude Code s'il vieillit ; ne lève jamais. Renvoie le statut."""
    import scheduler
    now = time.time() if now is None else now
    try:
        status, document = read_json(path or CLAUDE_JSON)
        data = extract(document) if status == 'readable' else None
        if data is None or data['auth'] != 'claude_ai':
            return 'not_applicable'
        interval = REFRESH_FORCED_INTERVAL if force else REFRESH_INTERVAL
        if (data['fetched_at'] is not None and data['cache_account'] == data['account']
                and 0 <= now - data['fetched_at'] < interval):
            return 'recent'
        last = scheduler.get(db, REFRESH_KEY)
        last = last if isinstance(last, dict) else {}
        wait = interval if force or last.get('status') == 'observed' else REFRESH_RETRY
        if _number(last.get('attempted_at'), 1) and 0 <= now - last['attempted_at'] < wait:
            return 'throttled'
        with db:  # Avant l'appel : un arrêt en cours de route ne provoque pas de rafale.
            scheduler.put(db, REFRESH_KEY, {'status': 'running', 'attempted_at': now})
        outcome = (requester or request_usage)()
        with db:
            scheduler.put(db, REFRESH_KEY, {'status': outcome, 'attempted_at': now})
        return outcome
    except Exception:  # Un relevé manqué ne bloque ni le tick ni l'affichage.
        return 'failed'


def desktop_usage(path=DESKTOP_PLAN_USAGE, *, now=None, max_age=MAX_AGE):
    """#612 : jauges 5 h / 7 j depuis l'historique d'usage de Claude Desktop (choix d'agent, à valider).

    Le cache de Claude Code ('~/.claude.json', source retenue le 30/11) n'est
    rafraîchi que par Claude Code et peut avoir plusieurs jours ; Desktop
    échantillonne son usage dans 'plan-usage-history.json' : {t (ms), org,
    u: {fh, sd}} (pourcentages utilisés des fenêtres 5 h et 7 j ; 'sd' retombe
    à 0 à l'échéance hebdomadaire, constaté le 20/12). Dernier échantillon
    seulement, âge calculé sur 't', même fraîcheur que le cache Claude Code ;
    aucune échéance n'est inventée (le fichier n'en donne pas). Un relevé périmé
    mais plus jeune que sa fenêtre est 'last_known' : sa valeur est rendue à
    part ('used_percent_last'), jamais comme valeur actuelle ; au-delà, 'unknown'.
    L'organisation n'est jamais renvoyée.
    """
    now = time.time() if now is None else now
    result = {'source': DESKTOP_USAGE_SOURCE, 'source_label': DESKTOP_USAGE_LABEL, 'source_status': None,
              'fetched_at': None, 'age_seconds': None, 'max_age_seconds': float(max_age), 'windows': []}
    status, document = read_json(path, retries=0)
    result['source_status'] = status
    samples = document.get('samples') if status == 'readable' else None
    if not isinstance(samples, list):
        return result
    best = None
    for sample in samples[-2000:]:
        if (isinstance(sample, dict) and _number(sample.get('t'), 1e11) and isinstance(sample.get('u'), dict)
                and (best is None or sample['t'] > best['t'])):
            best = sample
    if best is None:
        return result
    fetched = best['t'] / 1000.0
    result['fetched_at'] = fetched
    result['age_seconds'] = now - fetched
    for key, name, duration in DESKTOP_USAGE_WINDOWS:
        used = best['u'].get(key)
        if _number(used, 0, 100):
            window = window_state(name, duration, used, None, fetched, now, max_age)
            if window['state'] == 'unknown' and now - fetched <= duration * 60:
                window.update(state='last_known', used_percent_last=float(used))
            result['windows'].append(window)
    return result


def observe(path=CLAUDE_JSON, *, now=None, opaque, desktop_org=None, max_age=MAX_AGE, sleep=time.sleep):
    """Observation normalisée, sans identifiant brut ni texte du fichier."""
    now = time.time() if now is None else now
    if not _number(now, 1):
        raise ValueError('Finite clock required')
    status, document = read_json(path, sleep=sleep)
    result = {'schema_version': 1, 'engine': 'claude-code', 'source': SOURCE,
              'source_label': SOURCE_LABEL, 'source_status': status, 'observed_at': float(now),
              'auth': None, 'plan': 'unknown', 'plan_verified': False,
              'account_key': None, 'organization_key': None, 'account_status': 'unknown',
              'fetched_at': None, 'age_seconds': None, 'max_age_seconds': float(max_age),
              'windows': [], 'raw_windows': [], 'issues': [], 'usable': False,
              'desktop_correspondence': 'unproven'}
    data = extract(document) if status == 'readable' else None
    if data is None:
        result['issues'].append('source_' + status)
        return result
    account_key = opaque('account', ['anthropic', data['account']]) if data['account'] else None
    cache_key = opaque('account', ['anthropic', data['cache_account']]) if data['cache_account'] else None
    org_key = opaque('organization', ['anthropic', data['organization']]) if data['organization'] else None
    result.update(auth=data['auth'], plan=data['plan'], plan_verified=data['plan_verified'],
                  account_key=account_key, organization_key=org_key, issues=list(data['issues']))
    if data['auth'] != 'claude_ai':
        # Clé API / Console : pool payant distinct, jamais présenté comme quota Desktop.
        result['issues'].append('not_claude_ai_subscription' if data['auth'] == 'api_key' else 'not_signed_in')
        return result
    if desktop_org is not None and org_key is not None:
        desktop_key = opaque('organization', ['anthropic', desktop_org])
        result['desktop_correspondence'] = 'same_organization' if desktop_key == org_key else 'different_organization'
    if cache_key is None:
        return result
    if cache_key != account_key:
        # Relevé d'un autre compte (changement de connexion) : jamais présenté comme courant.
        result['account_status'] = 'mismatch'
        result['issues'].append('cache_account_mismatch')
        return result
    result['account_status'] = 'matched'
    fetched = data['fetched_at']
    result['fetched_at'] = fetched
    result['age_seconds'] = now - fetched if fetched is not None else None
    result['windows'] = [window_state(w['name'], w['duration_minutes'], w['used'], w['resets_at'], fetched, now, max_age)
                         for w in data['windows']]
    # Valeurs persistables (liste blanche) : pourcentage brut + échéance.
    result['raw_windows'] = [{'name': w['name'], 'duration_minutes': w['duration_minutes'],
                              'utilization': w['used'], 'resets_at': w['resets_at']} for w in data['windows']]
    result['usable'] = any(w['state'] in ('fresh', 'stale_lower_bound', 'reset_elapsed') for w in result['windows'])
    return result


def refusal_from_record(record):
    """Refus fournisseur structuré d'une ligne de transcript Claude Code, ou None.

    Format constaté (Claude Code 2.1.x, 30/11) : type 'assistant',
    isApiErrorMessage true, error 'rate_limit', apiErrorType
    'rate_limit_error', apiErrorStatus 429 et quotaLimits = {status:
    'rejected', resetsAt: <epoch en secondes>, rateLimitType: 'five_hour', ...}.
    """
    if not isinstance(record, dict):
        return None
    limits = record.get('quotaLimits')
    if not isinstance(limits, dict) or limits.get('status') != 'rejected':
        return None
    reset = limits.get('resetsAt')
    if not _number(reset, 1) or reset > 1e11:  # secondes, pas millisecondes
        return None
    kind = limits.get('rateLimitType')
    return {'resets_at': float(reset),
            'rate_limit_type': kind if isinstance(kind, str) and re.fullmatch(r'[a-z_]{1,40}', kind) else None}


def latest_refusal(projects=CLAUDE_PROJECTS, *, now=None, max_files=20, tail_bytes=262144):
    """Dernier 429 de transcript dont l'échéance est encore future ; lecture bornée des fins de fichiers."""
    now = time.time() if now is None else now

    def mtime(path):
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0
    try:
        files = sorted(Path(projects).glob('*/*.jsonl'), key=mtime, reverse=True)[:max_files]
    except OSError:
        return None
    best = None
    for path in files:
        descriptor = None
        try:
            descriptor = os.open(
                str(path),
                os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_CLOEXEC', 0),
            )
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                continue
            with os.fdopen(descriptor, 'rb') as handle:
                descriptor = None
                size = info.st_size
                offset = max(0, size - tail_bytes)
                if offset > 0:
                    handle.seek(offset)
                raw_tail = handle.read(tail_bytes)
                if offset > 0 and b'\n' in raw_tail:
                    raw_tail = raw_tail.split(b'\n', 1)[1]
                lines = raw_tail.decode('utf-8', 'replace').splitlines()
        except OSError:
            continue
        finally:
            if descriptor is not None:
                os.close(descriptor)
        for line in lines:
            if 'quotaLimits' not in line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            refusal = refusal_from_record(record)
            if refusal is None or refusal['resets_at'] <= now:
                continue
            refusal['observed_at'] = iso_epoch(record.get('timestamp'))
            if best is None or (refusal['observed_at'] or 0) > (best['observed_at'] or 0):
                best = refusal
    if best:
        best['source'] = 'claude_code.transcript_429'
        best['source_label'] = 'Claude Code · refus 429 (transcript)'
    return best
