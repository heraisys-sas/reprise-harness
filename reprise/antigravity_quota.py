"""Observation en lecture seule des quotas Antigravity (#341 lot 5).

Séparation stricte des deux sources et pools :
1) Antigravity.app (compte Google OAuth) via LanguageServerService/GetUserStatus
   sur le hub local (~/.gemini/antigravity/daemon/hub_<port>.json) ;
2) CLI agy sur Google AI Studio (GEMINI_API_KEY, billing=free, privacy=non_private) :
   aucun pourcentage global exposé ; suivi par présence clé/binaire et refus 429
   observés (avec opt-in zéro-jeton optionnel pour `agy usage --json` s'il existe).

Aucune inférence ; aucune adresse email, aucun jeton ni aucune clé API conservés.
"""
import datetime as dt
import http.client
import json
import os
from pathlib import Path
import subprocess

import antigravity_integration

CONNECT_TIMEOUT = 2.0
USAGE_TIMEOUT = 5.0


def _parse_iso_epoch(value):
    if isinstance(value, (int, float)):
        val = float(value)
        return val if val > 0 else None
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(('Z', 'z')):
        text = text[:-1] + '+00:00'
    try:
        return dt.datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def _hub_candidates(home):
    daemon_dir = Path(home) / '.gemini/antigravity/daemon'
    try:
        if not daemon_dir.is_dir():
            return [], 'daemon_absent'
        hubs = sorted(daemon_dir.glob('hub_*.json'), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return [], 'source_unavailable'
    return (hubs, None) if hubs else ([], 'daemon_absent')


def fetch_user_status(home=None, *, timeout=CONNECT_TIMEOUT):
    """Lit LanguageServerService/GetUserStatus sur le hub local Antigravity.app (sans PII)."""
    base = Path(home) if home else Path.home()
    hubs, err = _hub_candidates(base)
    if not hubs:
        return None, err or 'daemon_absent'
    last_failure = 'source_unavailable'
    for hub in hubs[:4]:
        try:
            if hub.is_symlink() or not hub.is_file():
                continue
            meta = json.loads(hub.read_text(encoding='utf-8'))
            port = int(meta.get('httpPort') or 0)
            csrf = meta.get('csrfToken')
            if port <= 0 or not isinstance(csrf, str) or not csrf:
                continue
        except (OSError, ValueError, TypeError):
            continue
        conn = None
        try:
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
            conn.request(
                'POST',
                '/exa.language_server_pb.LanguageServerService/GetUserStatus',
                body='{}',
                headers={
                    'Content-Type': 'application/json',
                    'x-antigravity-csrf-token': csrf,
                },
            )
            resp = conn.getresponse()
            raw_bytes = resp.read(512 * 1024)
            if resp.status != 200:
                last_failure = 'http_%d' % resp.status
                continue
            payload = json.loads(raw_bytes.decode('utf-8'))
            if isinstance(payload, dict) and isinstance(payload.get('userStatus'), dict):
                return payload, None
            last_failure = 'invalid_payload'
        except (OSError, ValueError, http.client.HTTPException):
            last_failure = 'source_unavailable'
        finally:
            if conn is not None:
                conn.close()
    return None, last_failure


def normalize_user_status(payload, *, opaque):
    """Extrait uniquement plan, crédits, groupes de modèles et identité HMAC (jamais d'email)."""
    if not isinstance(payload, dict) or not isinstance(payload.get('userStatus'), dict):
        return None
    status = payload['userStatus']
    plan_status = status.get('planStatus') if isinstance(status.get('planStatus'), dict) else {}
    plan_info = plan_status.get('planInfo') if isinstance(plan_status.get('planInfo'), dict) else {}
    tier = status.get('userTier') if isinstance(status.get('userTier'), dict) else {}
    tier_id = tier.get('id') if isinstance(tier.get('id'), str) and tier.get('id').strip() else None
    account_key = opaque('account', ['antigravity-app', tier_id]) if tier_id else None

    cascade = status.get('cascadeModelConfigData') if isinstance(status.get('cascadeModelConfigData'), dict) else {}
    configs = cascade.get('clientModelConfigs') if isinstance(cascade.get('clientModelConfigs'), list) else []
    models = []
    seen = set()
    for cfg in configs:
        if not isinstance(cfg, dict):
            continue
        quota = cfg.get('quotaInfo')
        if not isinstance(quota, dict) or not quota:
            continue
        frac = quota.get('remainingFraction')
        # #536 : en JSON proto3, un float nul est omis. quotaInfo avec resetTime
        # mais sans remainingFraction = 0 % restant (quota épuisé), pas « inconnu ».
        omitted = 'remainingFraction' not in quota and _parse_iso_epoch(quota.get('resetTime')) is not None
        if omitted:
            frac = 0.0
        if isinstance(frac, bool) or not isinstance(frac, (int, float)) or not (0.0 <= float(frac) <= 1.0):
            continue
        label = cfg.get('label') if isinstance(cfg.get('label'), str) and cfg.get('label').strip() else None
        alias_obj = cfg.get('modelOrAlias') if isinstance(cfg.get('modelOrAlias'), dict) else {}
        model_id = alias_obj.get('model') or alias_obj.get('alias') or label
        if not isinstance(model_id, str) or not model_id or model_id in seen:
            continue
        seen.add(model_id)
        remaining = round(float(frac) * 100.0, 1)
        models.append({
            'model_id': model_id,
            'label': label or model_id,
            'pool': model_pool(cfg),
            'fraction_omitted': omitted,
            'remaining_percent': remaining,
            'used_percent': round(100.0 - remaining, 1),
            'resets_at': _parse_iso_epoch(quota.get('resetTime')),
        })

    return {
        'account_key': account_key,
        'plan_name': plan_info.get('planName') if isinstance(plan_info.get('planName'), str) else None,
        'teams_tier': plan_info.get('teamsTier') if isinstance(plan_info.get('teamsTier'), str) else None,
        'user_tier_name': tier.get('name') if isinstance(tier.get('name'), str) else None,
        'available_prompt_credits': plan_status.get('availablePromptCredits')
        if isinstance(plan_status.get('availablePromptCredits'), (int, float)) else None,
        'monthly_prompt_credits': plan_info.get('monthlyPromptCredits')
        if isinstance(plan_info.get('monthlyPromptCredits'), (int, float)) else None,
        'available_flow_credits': plan_status.get('availableFlowCredits')
        if isinstance(plan_status.get('availableFlowCredits'), (int, float)) else None,
        'models': models,
    }


# #536 : dans Antigravity.app, les modèles Anthropic partagent un même quota et
# tous les modèles Gemini (Orchestrator compris) en partagent un autre
# (décision opérateur 14/12). Le fournisseur se lit dans modelId, puis dans
# l'icône, puis dans le libellé ; jamais deviné au-delà.
POOL_ORDER = ('anthropic', 'gemini', 'other')
POOL_LABELS = {'anthropic': 'Modèles Anthropic', 'gemini': 'Modèles Gemini', 'other': 'Autres modèles'}


def _provider_hint(text):
    text = text.lower() if isinstance(text, str) else ''
    if text.startswith('claude') or '/claude' in text or 'claude.svg' in text:
        return 'anthropic'
    if text.startswith('gemini') or '/gemini' in text or 'gemini-model-icon' in text:
        return 'gemini'
    return None


def model_pool(cfg):
    """Pool de quota d'un modèle Antigravity.app : anthropic, gemini ou other."""
    if not isinstance(cfg, dict):
        return 'other'
    icon = cfg.get('iconDetails') if isinstance(cfg.get('iconDetails'), dict) else {}
    for hint in (cfg.get('modelId'), icon.get('uri'), cfg.get('label')):
        pool = _provider_hint(hint)
        if pool:
            return pool
    return 'other'


def _family(label):
    label = label if isinstance(label, str) else ''
    head = label.split(' (', 1)[0].strip()
    return head or label


def group_pools(models):
    """Regroupe les modèles par pool partagé ; une divergence entre membres est
    signalée (consistent=False), jamais moyennée : la jauge prend le minimum."""
    buckets = {}
    for model in models or []:
        if not isinstance(model, dict):
            continue
        pool = model.get('pool') if model.get('pool') in POOL_ORDER else None
        if pool is None:
            pool = _provider_hint(model.get('label')) or 'other'
        buckets.setdefault(pool, []).append(model)
    pools = []
    for key in POOL_ORDER:
        members = buckets.get(key)
        if not members:
            continue
        remaining = [m['remaining_percent'] for m in members if isinstance(m.get('remaining_percent'), (int, float))]
        resets = [m.get('resets_at') for m in members]
        known_resets = sorted({r for r in resets if isinstance(r, (int, float))})
        families = []
        for m in members:
            family = _family(m.get('label'))
            if family and family not in families:
                families.append(family)
        pools.append({
            'pool': key,
            'label': POOL_LABELS[key],
            'families': families,
            'model_count': len(members),
            'remaining_percent': min(remaining) if remaining else None,
            'used_percent': round(100.0 - min(remaining), 1) if remaining else None,
            'resets_at': known_resets[0] if known_resets else None,
            'consistent': len(set(remaining)) <= 1 and len(known_resets) <= 1,
            'fraction_omitted': any(m.get('fraction_omitted') for m in members),
            'reset_elapsed': any(m.get('reset_elapsed') for m in members),
        })
    return pools


def fetch_agy_usage(program, *, timeout=USAGE_TIMEOUT):
    """Lit `agy usage --json` (0 jeton) uniquement si demandé explicitement ; None sur erreur."""
    if not program or not Path(program).is_file():
        return None
    try:
        done = subprocess.run([str(program), 'usage', '--json'], capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)
        if done.returncode != 0 or not done.stdout.strip():
            return None
        doc = json.loads(done.stdout)
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def read_cli_surface(home=None, env=None):
    base = Path(home) if home else Path.home()
    return antigravity_integration.surface_status(base, env=env)
