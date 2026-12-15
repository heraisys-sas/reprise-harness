"""Routes Reprise → Antigravity (#341 lot 4) : antigravity-app (OAuth) et antigravity-cli (AI Studio).

Invariants (#310, #341) :
- antigravity-app (OAuth Google) et antigravity-cli (clé Google AI Studio
  GEMINI_API_KEY, billing=free, privacy=non_private) sont strictement isolés ;
- antigravity-cli s'exécute avec un HOME dédié (agy n'a pas de --gemini-dir) et une
  liste blanche d'environnement : aucun jeton OAuth, aucun plugin global hérité ;
- jamais de substitution silencieuse entre OAuth et Google AI Studio ;
- jamais d'affichage ni de journalisation de la clé API.
"""
import datetime as dt
from email.utils import parsedate_to_datetime
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import stat
import subprocess
import tempfile
import time

import antigravity_integration

DEFAULT_APP = antigravity_integration.DEFAULT_APP
DEFAULT_CLI_HOME = str(Path.home() / '.reprise' / 'antigravity-cli-gemini')
AI_STUDIO_ENV = 'GEMINI_API_KEY'
SAFE_ENV_KEYS = ('PATH', 'USER', 'LOGNAME', 'TMPDIR', 'LANG', 'LC_ALL', 'SSL_CERT_FILE', 'SSL_CERT_DIR')
DISALLOWED_ENV_KEYS = frozenset((
    'ANTIGRAVITY_LS_ADDRESS', 'ANTIGRAVITY_CSRF_TOKEN', 'ANTIGRAVITY_LS_VERSION',
    'ANTIGRAVITY_APP_DATA_DIR', 'ANTIGRAVITY_AGENTAPI_EXE',
    'GOOGLE_APPLICATION_CREDENTIALS', 'CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE',
))
SIGNAL_EXITS = {130: 'SIGINT', 143: 'SIGTERM', 129: 'SIGHUP'}
MAX_OUTPUT = 8 * 1024 * 1024
STDERR_TAIL = 2000
DEFAULT_TIMEOUT, MAX_TIMEOUT = 300, 600
# Route par défaut du CLI agy (décision opérateur 15/12, #540) : Gemini 4 Hydrogen,
# effort medium. agy désigne un modèle par son libellé, effort inclus : c'est la
# valeur de « model » dans ~/.gemini/antigravity-cli/settings.json et celle que
# résout model_resolver dans cli.log. Elle passe par --settings, jamais par --model.
DEFAULT_CLI_MODEL, DEFAULT_CLI_EFFORT = 'Gemini 4 Hydrogen (Medium)', 'medium'
QUOTA_ERROR_RE = re.compile(r'\b429\b|RESOURCE_EXHAUSTED|QuotaFailure|RATE_LIMIT_EXCEEDED', re.IGNORECASE)
AUTH_ERROR_RE = re.compile(r'API_KEY_INVALID|unauthori[sz]ed|\b401\b|\b403\b|login required', re.IGNORECASE)
RETRY_DELAY_RE = re.compile(r'retryDelay\\?["\']?\s*:\s*\\?["\']?(\d+)(?:\.\d+)?s', re.IGNORECASE)
RETRY_AFTER_RE = re.compile(r'retry-after\s*:\s*([^\r\n;]+)', re.IGNORECASE)
ACP_MIN_FLAGS = ('--stdio', '--sandbox')


def _parse_retry_after(text, *, now=None):
    """Extrait retryDelay JSON ou en-tête Retry-After (secondes ou date HTTP)."""
    match = RETRY_DELAY_RE.search(text or '')
    if match:
        val = int(match.group(1))
        return val if val >= 1 else None
    header = RETRY_AFTER_RE.search(text or '')
    if not header:
        return None
    raw = header.group(1).strip()
    try:
        secs = int(float(raw))
        return secs if secs >= 1 else None
    except ValueError:
        pass
    try:
        parsed = parsedate_to_datetime(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        ref = time.time() if now is None else float(now)
        delta = int(parsed.timestamp() - ref)
        return delta if delta >= 1 else None
    except (TypeError, ValueError, OverflowError):
        return None


def default_agy_program(home=None):
    base = Path(home).expanduser() if home else Path.home()
    candidate = base / '.local/bin/agy'
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    if base.resolve() == Path.home().resolve():
        found = shutil.which('agy')
        if found and os.access(found, os.X_OK):
            return found
    return None


def read_ai_studio_key(key_file=None, env=None):
    """Clé GEMINI_API_KEY : fichier explicite, puis fichier géré par Reprise (#552), puis env ; None si absente."""
    if key_file:
        path = Path(key_file).expanduser().absolute()
        if path.is_symlink() or not path.is_file():
            raise ValueError('Fichier clé AI Studio absent ou symbolique : ' + str(path))
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            raise ValueError('Permissions du fichier clé AI Studio trop ouvertes (0600 requis).')
        secret = path.read_text(encoding='utf-8').strip()
        if not secret:
            raise ValueError('Fichier clé AI Studio vide.')
        return secret
    if env is None:
        # #552 : fichier 0600 géré par Reprise, prioritaire sur l'environnement (~/.zshrc).
        import agy_session
        managed = agy_session.read_key()
        if managed:
            return managed
    source = os.environ if env is None else env
    value = str(source.get(AI_STUDIO_ENV, '')).strip()
    return value or None


def preflight_cli(program, cli_home=None, *, key_file=None, env=None, home=None):
    """Contrôle lecture seule de la route antigravity-cli (Gratuit · Non privé)."""
    if not program or not isinstance(program, str) or not Path(program).is_absolute():
        return {'status': 'engine_unavailable', 'reason': 'Chemin absolu vers CLI agy requis.'}, None
    exe = Path(program)
    if not (exe.is_file() and os.access(exe, os.X_OK)):
        return {'status': 'engine_unavailable', 'reason': 'CLI agy absent ou non exécutable : ' + program}, None
    isolated = Path(cli_home or DEFAULT_CLI_HOME).expanduser().absolute()
    base_home = Path(home).expanduser() if home else Path.home()
    app_gemini = (base_home / '.gemini/antigravity').absolute()
    if isolated == app_gemini or isolated.is_relative_to(app_gemini):
        return {'status': 'engine_unavailable',
                'reason': 'Isolation refusée : cli_home ne peut pas recouper ~/.gemini/antigravity (OAuth).'}, None
    try:
        key = read_ai_studio_key(key_file, env)
    except ValueError as exc:
        return {'status': 'auth_required', 'reason': str(exc)}, None
    if not key:
        return {'status': 'auth_required',
                'reason': 'Clé Google AI Studio (GEMINI_API_KEY ou --antigravity-ai-studio-key-file) absente.'}, None
    return None, {'program': str(exe), 'cli_home': str(isolated),
                  'privacy': 'non_private', 'billing': 'free', 'provider': 'google-ai-studio'}


def preflight_app(app_path=None, home=None):
    """Contrôle lecture seule de la route antigravity-app (Google OAuth)."""
    target = Path(app_path or DEFAULT_APP).expanduser().absolute()
    if not (target.is_dir() and (target / 'Contents').is_dir()):
        return {'status': 'engine_unavailable', 'reason': 'Antigravity.app absent : ' + str(target)}, None
    daemon = antigravity_integration.probe_daemon_mcp(home or Path.home())
    if not daemon.get('daemon_alive'):
        return {'status': 'engine_unavailable',
                'reason': 'Daemon local Antigravity.app inactif (aucun hub_<port>.json joignable).'}, daemon
    return None, daemon | {'app_path': str(target), 'privacy': 'standard'}


def probe_acp(program, *, timeout=5):
    """Vérifie sans inférence si `agy acp --stdio` est supporté par le CLI."""
    if not program or not Path(program).is_file():
        return {'acp_supported': False, 'reason': 'CLI agy absent.'}
    try:
        done = subprocess.run([str(program), 'acp', '--help'], capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {'acp_supported': False, 'reason': str(exc)}
    text = (done.stdout or '') + '\n' + (done.stderr or '')
    supported = done.returncode == 0 and all(flag in text for flag in ACP_MIN_FLAGS)
    return {
        'acp_supported': supported,
        'transport': 'stdio' if supported else None,
        'flags': [flag for flag in ('--stdio', '--sandbox', '--process-per-session', '--app-data-dir', '--gemini-dir')
                  if flag in text],
    }


def cli_environment(cli_home, api_key, env=None):
    """Liste blanche stricte : aucun jeton OAuth ni var Antigravity.app hérité."""
    source = os.environ if env is None else env
    clean = {k: source[k] for k in SAFE_ENV_KEYS if k in source and k not in DISALLOWED_ENV_KEYS}
    # agy n'a pas de --gemini-dir (« flags provided but not defined », essai du 15/12) :
    # l'isolement passe par HOME, qui sépare aussi les plugins globaux de
    # ~/.gemini/config/plugins (dont le connecteur Reprise : pas de boucle de délégation).
    clean['HOME'] = str(cli_home)
    clean['ANTIGRAVITY_GEMINI_DIR'] = str(cli_home)
    clean['AUTH_MODE_GEMINI_API_KEY'] = '1'
    clean[AI_STUDIO_ENV] = api_key
    return clean


def cli_command(program, prompt, cli_home, settings_path, *, model=None, effort=None, thread_id=None):
    argv = [
        str(program),
        '--mode', 'plan',
        '--output-format', 'stream-json',
        '--sandbox',
        '--disable-slash-commands',
        '--settings', str(settings_path),
    ]
    if model:
        argv += ['--model', str(model)]
    if effort:
        argv += ['--effort', str(effort)]
    if thread_id:
        argv += ['--resume', str(thread_id)]
    argv += ['-p', str(prompt)]
    return argv


def _run_bounded(argv, cwd, env, timeout):
    with subprocess.Popen(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=True) as process:
        output, errors = bytearray(), bytearray()
        deadline = time.monotonic() + timeout
        try:
            with selectors.DefaultSelector() as streams:
                streams.register(process.stdout, selectors.EVENT_READ, output)
                streams.register(process.stderr, selectors.EVENT_READ, errors)
                while streams.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError
                    for key, _ in streams.select(min(remaining, .25)):
                        chunk = os.read(key.fileobj.fileno(), 65536)
                        if not chunk:
                            streams.unregister(key.fileobj)
                        else:
                            key.data.extend(chunk)
                            if len(output) + len(errors) > MAX_OUTPUT:
                                raise OverflowError('agy output exceeds limit')
            try:
                code = process.wait(timeout=max(deadline - time.monotonic(), 0))
            except subprocess.TimeoutExpired:
                raise TimeoutError from None
            return code, bytes(output).decode('utf-8', 'replace'), bytes(errors).decode('utf-8', 'replace')
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            process.wait()


def parse_cli_outcome(code, stdout, stderr, *, requested_thread_id=None):
    """Analyse stricte stream-json d'agy ; fail-closed sur 429/auth/sortie tronquée."""
    lines = [line for line in (stdout or '').splitlines() if line.strip()]
    tail = (stderr or '')[-STDERR_TAIL:]
    receipt = {'exit_code': code, 'event_lines': len(lines)}
    if code in SIGNAL_EXITS:
        return receipt | {'status': 'failed', 'error': tail,
                          'reason': 'agy interrupted by %s; no automatic retry.' % SIGNAL_EXITS[code]}
    combined_err = (stdout or '') + '\n' + (stderr or '')
    if QUOTA_ERROR_RE.search(combined_err):
        retry_after = _parse_retry_after(combined_err)
        extra = {'retry_after_seconds': retry_after} if retry_after else {}
        return receipt | extra | {
            'status': 'quota_blocked', 'provider': 'google-ai-studio',
            'billing': 'free', 'privacy': 'non_private',
            'reason': 'Google AI Studio quota_blocked (429 RESOURCE_EXHAUSTED); aucune substitution.',
        }
    if AUTH_ERROR_RE.search(combined_err) and code != 0:
        return receipt | {'status': 'auth_required', 'reason': 'Authentification Google AI Studio refusée.', 'error': tail}

    final = None
    chunks = []
    thread_id = requested_thread_id
    invalid = 0
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            invalid += 1
            continue
        if not isinstance(event, dict):
            invalid += 1
            continue
        sid = event.get('session_id') or event.get('conversation_id') or event.get('sessionId')
        if isinstance(sid, str) and sid:
            thread_id = sid
        etype = event.get('type')
        if etype == 'result':
            final = event
        elif etype in ('assistant', 'message') and isinstance(event.get('text'), str):
            chunks.append(event['text'])

    if final is not None:
        if final.get('is_error') or final.get('error'):
            err_msg = str(final.get('error') or final.get('result') or tail)
            if QUOTA_ERROR_RE.search(err_msg):
                retry_after = _parse_retry_after(err_msg)
                extra = {'retry_after_seconds': retry_after} if retry_after else {}
                return receipt | extra | {'status': 'quota_blocked', 'provider': 'google-ai-studio',
                                          'billing': 'free', 'privacy': 'non_private',
                                          'reason': 'Google AI Studio quota_blocked.'}
            return receipt | {'status': 'failed', 'reason': err_msg[:400]}
        text = final.get('result') or final.get('response') or ''.join(chunks)
        if isinstance(text, str) and text.strip():
            return receipt | {
                'status': 'finished',
                'response': text.strip(),
                'thread_id': thread_id,
                'resumable': bool(thread_id),
                'usage': final.get('usage'),
                'billing': 'free',
                'privacy': 'non_private',
                'provider': 'google-ai-studio',
            }
    if code == 0 and chunks and not invalid:
        return receipt | {
            'status': 'finished',
            'response': ''.join(chunks).strip(),
            'thread_id': thread_id,
            'resumable': bool(thread_id),
            'billing': 'free',
            'privacy': 'non_private',
            'provider': 'google-ai-studio',
        }
    return receipt | {'status': 'failed', 'error': tail,
                      'reason': 'Sortie stream-json agy absente ou invalide (exit=%s, invalid=%d).' % (code, invalid)}


def review_cli(program, root, question, *, cli_home=None, key_file=None, env=None, model=None, effort=None,
               thread_id=None, paths=None, timeout=DEFAULT_TIMEOUT):
    """Exécute agy headless isolé sur clé Google AI Studio (Gratuit · Non privé)."""
    refused, info = preflight_cli(program, cli_home, key_file=key_file, env=env)
    if refused:
        return refused
    api_key = read_ai_studio_key(key_file, env)
    isolated = Path(info['cli_home'])
    isolated.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(isolated, 0o700)
    prompt = question
    if paths:
        prompt = 'Context paths (read-only): ' + ', '.join(str(p) for p in paths) + '\n\n' + question
    # « gemini » = fournisseur clé AI Studio (GEMINI_API_KEY), d'après le message d'agy.
    # agy refuse toute clé inconnue de --settings (« telemetry » faisait échouer la route).
    settings_doc = {'modelProvider': 'gemini'}
    if not model:
        settings_doc['model'] = DEFAULT_CLI_MODEL
    fd, tmp_name = tempfile.mkstemp(dir=isolated, prefix='.agy-settings-', suffix='.json')
    settings_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            fh.write(json.dumps(settings_doc))
        argv = cli_command(program, prompt, isolated, settings_path,
                           model=model, effort=effort, thread_id=thread_id)
        child_env = cli_environment(isolated, api_key, env)
        try:
            code, stdout, stderr = _run_bounded(argv, root, child_env, min(timeout, MAX_TIMEOUT))
        except TimeoutError:
            return {'status': 'failed', 'reason': 'Timeout CLI agy dépassé.', 'privacy': 'non_private', 'billing': 'free'}
        except OverflowError:
            return {'status': 'failed', 'reason': 'Sortie CLI agy au-delà de la borne.', 'privacy': 'non_private', 'billing': 'free'}
        return parse_cli_outcome(code, stdout, stderr, requested_thread_id=thread_id) | {
            'requested_model': model or DEFAULT_CLI_MODEL,
            'requested_effort': effort or (None if model else DEFAULT_CLI_EFFORT)}
    finally:
        settings_path.unlink(missing_ok=True)


def review_app(app_path, root, question, *, home=None, agy_program=None, thread_id=None, paths=None, timeout=DEFAULT_TIMEOUT):
    """Route antigravity-app (OAuth Google via Antigravity.app / agentapi) — jamais de clé AI Studio."""
    refused, daemon = preflight_app(app_path, home)
    if refused:
        return refused
    base = Path(home).expanduser() if home else Path.home()
    agentapi = base / '.gemini/antigravity/bin/agentapi'
    if agentapi.is_file() and os.access(agentapi, os.X_OK):
        prompt = question
        if paths:
            prompt = 'Context paths (read-only): ' + ', '.join(str(p) for p in paths) + '\n\n' + question
        argv = [str(agentapi), 'send-message', '--message', prompt]
        if thread_id:
            argv += ['--conversation-id', str(thread_id)]
        safe_env = {k: os.environ[k] for k in SAFE_ENV_KEYS if k in os.environ}
        safe_env.pop(AI_STUDIO_ENV, None)
        safe_env.pop('AUTH_MODE_GEMINI_API_KEY', None)
        try:
            code, stdout, stderr = _run_bounded(argv, root, safe_env, min(timeout, MAX_TIMEOUT))
        except (OSError, TimeoutError, OverflowError) as exc:
            return {'status': 'engine_unavailable', 'reason': 'Canal agentapi indisponible : ' + str(exc)}
        if code == 0 and stdout.strip():
            return {
                'status': 'finished',
                'response': stdout.strip(),
                'thread_id': thread_id,
                'resumable': bool(thread_id),
                'privacy': 'standard',
                'provider': 'google-oauth',
            }
        if QUOTA_ERROR_RE.search(stdout + '\n' + stderr):
            return {'status': 'quota_blocked', 'provider': 'google-oauth', 'privacy': 'standard',
                    'reason': 'Quota Antigravity.app épuisé ; aucune substitution vers Google AI Studio.'}
        return {'status': 'engine_unavailable', 'reason': 'Réponse agentapi incomplète (exit=%s).' % code,
                'error': stderr[-STDERR_TAIL:]}
    return {'status': 'engine_unavailable',
            'reason': 'Binaire ~/.gemini/antigravity/bin/agentapi absent ; impossible de piloter Antigravity.app en headless.'}
