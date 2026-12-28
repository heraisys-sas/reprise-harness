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
import http.client
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import socket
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
TRANSCRIPT_TAIL = 256 * 1024
DEFAULT_TIMEOUT, MAX_TIMEOUT = 300, 600
# Route par défaut du CLI agy (décision opérateur 24/12, #698 — remplace Helium 20/12) :
# Gemini 4 Hydrogen, effort medium.
DEFAULT_CLI_MODEL, DEFAULT_CLI_EFFORT = 'Gemini 4 Hydrogen (Medium)', 'medium'
EFFORT_LABELS = {'low': 'Low', 'medium': 'Medium', 'high': 'High', 'xhigh': 'XHigh'}
LABEL_RE = re.compile(r'(.+?) \((low|medium|high|xhigh)\)', re.IGNORECASE)
HELIUM_RE = re.compile(r'gemini(?:[ -]4)?[ -]helium(?:-(low|medium|high|xhigh))?', re.IGNORECASE)
# Le catalogue d'agy en mode clé API ne contient pas Helium (relevé 1.5.22 et 1.6.3) ;
# l'URL de modèle l'atteint avec la même clé.
HELIUM_URL = 'gemini-api://gemini-helium'
QUOTA_ERROR_RE = re.compile(r'\b429\b|RESOURCE_EXHAUSTED|QuotaFailure|RATE_LIMIT_EXCEEDED', re.IGNORECASE)
AUTH_ERROR_RE = re.compile(r'API_KEY_INVALID|unauthori[sz]ed|\b401\b|\b403\b|login required', re.IGNORECASE)
RETRY_DELAY_RE = re.compile(r'retryDelay\\?["\']?\s*:\s*\\?["\']?(\d+)(?:\.\d+)?s', re.IGNORECASE)
RETRY_AFTER_RE = re.compile(r'retry-after\s*:\s*([^\r\n;]+)', re.IGNORECASE)
# Droits du tour (décision opérateur 28/12) : écrire et exécuter, dans le seul dossier du projet.
# Un refus d'agy arrête le tour sans réponse : ces limites sont donc dites au modèle.
CLI_NOTICE = ('You may edit files and run shell commands inside %s only. Commands run in a sandbox: .git is read-only '
              'and the network may be blocked. Never set BypassSandbox and never touch paths outside this folder: '
              'such a call is refused and ends your turn. If something is out of reach, say so in your answer.\n\n')
DENIED_FOLLOWUP = ('The last action was refused (%s) because it goes outside the project folder or its sandbox. '
                   'Do not try it again. Finish the request without it and give your full answer now.')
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


def cli_model(model=None, effort=None):
    """(--model, --effort) pour agy ; défaut Hydrogen (Medium).

    Le modèle passe toujours par --model : un nom inconnu y fait échouer l'appel, alors que
    « model » dans --settings est remplacé en silence par un autre modèle. « /model <nom> »
    en tête de prompt est refusé par agy -p. Un libellé porte déjà son effort : agy refuse
    --effort en plus, et l'effort demandé remplace donc celui du libellé."""
    if not model:
        model, effort = DEFAULT_CLI_MODEL, effort or DEFAULT_CLI_EFFORT
    model = str(model).strip()
    label = LABEL_RE.fullmatch(model)
    base, own = (label[1], label[2].lower()) if label else (model, None)
    helium = HELIUM_RE.fullmatch(base)
    if helium:
        return HELIUM_URL, effort or own or (helium[1] or DEFAULT_CLI_EFFORT).lower()
    if label:
        return '%s (%s)' % (base, EFFORT_LABELS.get(effort or own, effort)), None
    return model, effort


def cli_settings(root):
    """Réglages d'un tour : commandes dans le bac à sable d'agy, écriture dans le dossier du projet.

    La règle write_file ouvre aussi ce dossier aux commandes ; sans elle, le bac à sable le garde en
    lecture seule. Une règle deny « unsandboxed(*) » bloquerait toutes les commandes.
    « gemini » = fournisseur clé AI Studio (GEMINI_API_KEY), d'après le message d'agy.
    agy refuse toute clé inconnue de --settings (« telemetry » faisait échouer la route)."""
    return {'modelProvider': 'gemini', 'toolPermission': 'proceed-in-sandbox',
            'permissions': {'allow': ['write_file(%s)' % root]}}


def cli_command(program, prompt, cli_home, settings_path, *, model=None, effort=None, thread_id=None):
    argv = [
        str(program),
        '--mode', 'accept-edits',
        '--output-format', 'stream-json',
        '--sandbox',
        '--disable-slash-commands',
        '--settings', str(settings_path),
    ]
    model, effort = cli_model(model, effort)
    argv += ['--model', model]
    if effort:
        argv += ['--effort', str(effort)]
    if thread_id:
        argv += ['--resume', str(thread_id)]
    argv += ['-p', str(prompt)]
    return argv


class TurnTimeout(TimeoutError):
    """Délai atteint, groupe tué ; `stdout` garde ce qu'agy avait déjà écrit."""

    def __init__(self, stdout=''):
        super().__init__('agy turn deadline reached')
        self.stdout = stdout


def _report_stream(line, on_stream):
    try:
        import delegation_stream
        for kind, text in delegation_stream.parse_jsonl_stream_event(line, 'antigravity-cli'):
            on_stream(kind, text)
    except Exception:
        pass


def _run_bounded(argv, cwd, env, timeout, on_stream=None):
    with subprocess.Popen(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=True) as process:
        output, errors, told = bytearray(), bytearray(), 0
        deadline = time.monotonic() + timeout
        try:
            with selectors.DefaultSelector() as streams:
                streams.register(process.stdout, selectors.EVENT_READ, output)
                streams.register(process.stderr, selectors.EVENT_READ, errors)
                while streams.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TurnTimeout(bytes(output).decode('utf-8', 'replace'))
                    for key, _ in streams.select(min(remaining, .25)):
                        chunk = os.read(key.fileobj.fileno(), 65536)
                        if not chunk:
                            streams.unregister(key.fileobj)
                        else:
                            key.data.extend(chunk)
                            if on_stream and key.data is output and (end := output.rfind(b'\n', told)) >= 0:
                                for line in output[told:end].split(b'\n'):
                                    _report_stream(line, on_stream)
                                told = end + 1
                            if len(output) + len(errors) > MAX_OUTPUT:
                                raise OverflowError('agy output exceeds limit')
            try:
                code = process.wait(timeout=max(deadline - time.monotonic(), 0))
            except subprocess.TimeoutExpired:
                raise TurnTimeout(bytes(output).decode('utf-8', 'replace')) from None
            return code, bytes(output).decode('utf-8', 'replace'), bytes(errors).decode('utf-8', 'replace')
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            process.wait()


def _denied_actions(final):
    """Noms des actions qu'agy a refusées pendant le tour (« command », « write_file »…)."""
    items = final.get('denied_actions') if final else None
    return [str(item.get('action'))[:40] for item in (items if isinstance(items, list) else [])[:10]
            if isinstance(item, dict) and item.get('action')]


def parse_cli_outcome(code, stdout, stderr, *, requested_thread_id=None):
    """Analyse stricte stream-json d'agy ; fail-closed sur 429/auth/sortie tronquée."""
    lines = [line for line in (stdout or '').splitlines() if line.strip()]
    tail = (stderr or '')[-STDERR_TAIL:]
    receipt = {'exit_code': code, 'event_lines': len(lines)}
    if code in SIGNAL_EXITS:
        return receipt | {'status': 'failed', 'error': tail,
                          'reason': 'agy interrupted by %s; no automatic retry.' % SIGNAL_EXITS[code]}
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
        # agy 1.5.22 et 1.6.3 : {"event": "result", "result": {...}} ; l'ancienne forme plate
        # {"type": "result", "result": "..."} reste lue.
        etype = event.get('event') or event.get('type')
        if isinstance(event.get(etype), dict):
            event = event[etype]
        sid = event.get('session_id') or event.get('conversation_id') or event.get('sessionId')
        if isinstance(sid, str) and sid:
            thread_id = sid
        if etype == 'result':
            final = event
        elif etype in ('assistant', 'message') and isinstance(event.get('text'), str):
            chunks.append(event['text'])
    denied = _denied_actions(final)
    if denied:
        receipt['denied_actions'] = denied

    # Une réponse aboutie peut citer « 429 » ou « 401 » : ces motifs ne valent que pour un échec.
    succeeded = code == 0 and final is not None and final.get('status') == 'SUCCESS'
    combined_err = (stdout or '') + '\n' + (stderr or '')
    if not succeeded and QUOTA_ERROR_RE.search(combined_err):
        retry_after = _parse_retry_after(combined_err)
        extra = {'retry_after_seconds': retry_after} if retry_after else {}
        return receipt | extra | {
            'status': 'quota_blocked', 'provider': 'google-ai-studio',
            'billing': 'free', 'privacy': 'non_private',
            'reason': 'Google AI Studio quota_blocked (429 RESOURCE_EXHAUSTED); aucune substitution.',
        }
    if AUTH_ERROR_RE.search(combined_err) and code != 0:
        return receipt | {'status': 'auth_required', 'reason': 'Authentification Google AI Studio refusée.', 'error': tail}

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
        if denied:
            return receipt | {
                'status': 'failed', 'thread_id': thread_id,
                'reason': 'Antigravity a été arrêté sans réponse : action refusée (%s), hors du dossier du projet '
                          'ou de son bac à sable.' % ', '.join(denied)}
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


def _conversation_id(stdout):
    """Identifiant annoncé par agy dès son premier événement (racine ou objet de l'événement)."""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            for item in (event, event.get(event.get('event'))):
                found = item.get('conversation_id') if isinstance(item, dict) else None
                if isinstance(found, str) and re.fullmatch(r'[A-Za-z0-9-]{1,128}', found):
                    return found
    return None


def _last_error_code(cli_home, conversation):
    """Code HTTP de l'erreur sur laquelle le tour est resté, d'après le journal d'agy ; None sinon.

    agy réessaie en silence quand Google refuse : le code n'est que dans ce journal, jamais sur sa sortie."""
    path = (Path(cli_home) / '.gemini/antigravity-cli/brain' / conversation
            / '.system_generated/logs/transcript.jsonl')
    try:
        with path.open('rb') as handle:
            handle.seek(max(path.stat().st_size - TRANSCRIPT_TAIL, 0))
            lines = handle.read(TRANSCRIPT_TAIL).splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            step = json.loads(line)
        except ValueError:
            continue
        if isinstance(step, dict):
            return step.get('error_code') if step.get('type') == 'ERROR_MESSAGE' else None
    return None


def _timed_out(stdout, cli_home):
    conversation = _conversation_id(stdout)
    code = _last_error_code(cli_home, conversation) if conversation else None
    base = {'privacy': 'non_private', 'billing': 'free', 'provider': 'google-ai-studio'}
    if code == 503:
        return base | {'status': 'engine_unavailable', 'provider_error_code': 503,
                       'reason': 'Serveurs gratuits de Google saturés (503) : aucune réponse dans le délai. '
                                 'Réessayer plus tard ou choisir une autre route.'}
    if code == 429:
        return base | {'status': 'quota_blocked', 'provider_error_code': 429,
                       'reason': 'Google AI Studio quota_blocked (429) : aucune réponse dans le délai.'}
    return base | {'status': 'failed', 'reason': "Google n'a pas répondu dans le délai ; agy arrêté."}


def review_cli(program, root, question, *, cli_home=None, key_file=None, env=None, model=None, effort=None,
               thread_id=None, paths=None, timeout=DEFAULT_TIMEOUT, evidence='', on_stream=None):
    """Exécute agy headless isolé sur clé Google AI Studio (Gratuit · Non privé)."""
    refused, info = preflight_cli(program, cli_home, key_file=key_file, env=env)
    if refused:
        return refused
    api_key = read_ai_studio_key(key_file, env)
    isolated = Path(info['cli_home'])
    isolated.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(isolated, 0o700)
    workspace = Path(root).resolve()
    prompt = question + evidence
    if paths:
        prompt = 'Context paths: ' + ', '.join(str(p) for p in paths) + '\n\n' + prompt
    prompt = CLI_NOTICE % workspace + prompt
    settings_doc = cli_settings(workspace)
    fd, tmp_name = tempfile.mkstemp(dir=isolated, prefix='.agy-settings-', suffix='.json')
    settings_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            fh.write(json.dumps(settings_doc))
        child_env = cli_environment(isolated, api_key, env)
        extra_run = {'on_stream': on_stream} if on_stream is not None else {}
        deadline = time.monotonic() + min(timeout, MAX_TIMEOUT)

        def turn(text, thread):
            argv = cli_command(program, text, isolated, settings_path, model=model, effort=effort, thread_id=thread)
            code, stdout, stderr = _run_bounded(argv, workspace, child_env, max(deadline - time.monotonic(), 0),
                                                **extra_run)
            return parse_cli_outcome(code, stdout, stderr, requested_thread_id=thread)

        try:
            result = turn(prompt, thread_id)
            denied = result.get('denied_actions')
            if denied and result.get('thread_id'):
                # Le tour s'est arrêté au refus, parfois après un début de texte. Une seule relance :
                # le travail déjà fait dans la conversation n'est pas perdu.
                result = turn(DENIED_FOLLOWUP % ', '.join(denied), result['thread_id'])
                result['denied_actions'] = denied + result.get('denied_actions', [])
        except TurnTimeout as error:
            return _timed_out(error.stdout, isolated)
        except OverflowError:
            return {'status': 'failed', 'reason': 'Sortie CLI agy au-delà de la borne.', 'privacy': 'non_private', 'billing': 'free'}
        return result | {
            'requested_model': model or DEFAULT_CLI_MODEL,
            'requested_effort': effort or (None if model else DEFAULT_CLI_EFFORT)}
    finally:
        settings_path.unlink(missing_ok=True)


AGENTAPI_POLL_S = 1.0
LS_CALL_TIMEOUT = 10.0
LS_MAX_BODY = 8 * 1024 * 1024
RESET_IN_RE = re.compile(r'Resets in (?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?', re.IGNORECASE)
TERMINAL_STEP_TYPES = ('CORTEX_STEP_TYPE_PLANNER_RESPONSE', 'CORTEX_STEP_TYPE_ERROR_MESSAGE',
                       'CORTEX_STEP_TYPE_NOTIFY_USER', 'CORTEX_STEP_TYPE_FINISH')


def ls_endpoint(home=None):
    """Language Server local d'Antigravity.app (#530) : {'address', 'csrf'} joignable, sinon None.

    Lit ~/.gemini/antigravity/daemon/hub_<port>.json (httpPort, csrfToken), comme
    antigravity_integration.probe_daemon_mcp, et vérifie le port par connect()."""
    daemon_dir = (Path(home).expanduser() if home else Path.home()) / '.gemini/antigravity/daemon'
    if daemon_dir.is_symlink() or not daemon_dir.is_dir():
        return None
    for candidate in sorted(daemon_dir.glob('hub_*.json')):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        try:
            info = json.loads(candidate.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        port, csrf = info.get('httpPort'), info.get('csrfToken')
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535 \
                or not isinstance(csrf, str) or not csrf:
            continue
        try:
            socket.create_connection(('127.0.0.1', port), timeout=0.4).close()
        except OSError:
            continue
        return {'address': '127.0.0.1:%d' % port, 'csrf': csrf}
    return None


def ls_call(endpoint, path, body):
    """POST Connect JSON vers le Language Server local ; rend le JSON ou lève OSError/ValueError."""
    host, _, port = endpoint['address'].rpartition(':')
    conn = http.client.HTTPConnection(host, int(port), timeout=LS_CALL_TIMEOUT)
    try:
        conn.request('POST', path, body=json.dumps(body).encode('utf-8'),
                     headers={'Content-Type': 'application/json', 'Connect-Protocol-Version': '1',
                              'x-antigravity-csrf-token': endpoint['csrf']})
        resp = conn.getresponse()
        raw = resp.read(LS_MAX_BODY + 1)
        if len(raw) > LS_MAX_BODY:
            raise ValueError('réponse Language Server au-delà de la borne')
        if resp.status != 200:
            raise ValueError('Language Server HTTP %d' % resp.status)
        return json.loads(raw.decode('utf-8'))
    except http.client.HTTPException as exc:
        raise OSError(str(exc)) from exc
    finally:
        conn.close()


def _reset_seconds(text):
    match = RESET_IN_RE.search(text or '')
    if not match or not any(match.groups()):
        return None
    hours, minutes, seconds = (int(g or 0) for g in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def _turn_steps(steps, prompt):
    """Étapes après la dernière saisie utilisateur égale au prompt (le tour en cours)."""
    start = None
    for index, step in enumerate(steps):
        if step.get('type') == 'CORTEX_STEP_TYPE_USER_INPUT':
            text = ((step.get('userInput') or {}).get('userResponse')
                    or ''.join(i.get('text', '') for i in (step.get('userInput') or {}).get('items') or ()))
            if text == prompt:
                start = index
    return None if start is None else steps[start + 1:]


def turn_outcome(steps, prompt):
    """Lecture d'un tour agentapi terminé : (statut, détail) ou None si le tour n'est pas conclu."""
    turn = _turn_steps(steps, prompt)
    if not turn or not any(s.get('type') in TERMINAL_STEP_TYPES for s in turn):
        return None
    for step in turn:
        if step.get('type') == 'CORTEX_STEP_TYPE_ERROR_MESSAGE':
            error = (step.get('errorMessage') or {}).get('error') or {}
            message = str(error.get('shortError') or error.get('userErrorMessage') or error.get('modelErrorMessage') or '')
            if QUOTA_ERROR_RE.search(message):
                return 'quota_blocked', {'message': message[:400], 'retry_after_seconds': _reset_seconds(message)}
            return 'failed', {'message': message[:400] or 'erreur Antigravity sans message'}
    texts = []
    for step in turn:
        if step.get('type') == 'CORTEX_STEP_TYPE_PLANNER_RESPONSE':
            planner = step.get('plannerResponse') or {}
            text = planner.get('modifiedResponse') or planner.get('response')
            if isinstance(text, str) and text.strip():
                texts.append(text.strip())
        elif step.get('type') == 'CORTEX_STEP_TYPE_NOTIFY_USER':
            text = (step.get('notifyUser') or {}).get('notificationContent')
            if isinstance(text, str) and text.strip():
                texts.append(text.strip())
    if texts:
        return 'finished', {'response': texts[-1]}
    return 'failed', {'message': 'tour Antigravity conclu sans réponse texte'}


def review_app(app_path, root, question, *, home=None, agy_program=None, thread_id=None, paths=None,
               timeout=DEFAULT_TIMEOUT, call=None, sleep=time.sleep, evidence=''):
    """Route antigravity-app (OAuth Google via Antigravity.app / agentapi) — jamais de clé AI Studio.

    Contrat agentapi d'Antigravity 2.40 (#530) : ANTIGRAVITY_LS_ADDRESS et ANTIGRAVITY_CSRF_TOKEN
    pris du hub local ; `new-conversation <prompt>` (asynchrone) puis lecture bornée des étapes
    (GetCascadeTrajectorySteps) jusqu'à la conclusion du tour ; suivi par `send-message --as-user`.
    Un quota épuisé arrive comme étape ERROR_MESSAGE (429) et donne quota_blocked."""
    refused, _daemon = preflight_app(app_path, home)
    if refused:
        return refused
    base = Path(home).expanduser() if home else Path.home()
    agentapi = base / '.gemini/antigravity/bin/agentapi'
    if not (agentapi.is_file() and os.access(agentapi, os.X_OK)):
        return {'status': 'engine_unavailable',
                'reason': 'Binaire ~/.gemini/antigravity/bin/agentapi absent ; impossible de piloter Antigravity.app en headless.'}
    endpoint = ls_endpoint(base)
    if endpoint is None:
        return {'status': 'engine_unavailable',
                'reason': 'Language Server Antigravity.app injoignable (hub_<port>.json sans port ou jeton CSRF valides).'}
    call = call or ls_call
    prompt = question + evidence
    if paths:
        prompt = 'Context paths (read-only): ' + ', '.join(str(p) for p in paths) + '\n\n' + prompt
    env = {k: os.environ[k] for k in SAFE_ENV_KEYS if k in os.environ}
    env.update(ANTIGRAVITY_LS_ADDRESS=endpoint['address'], ANTIGRAVITY_CSRF_TOKEN=endpoint['csrf'])
    if thread_id:
        argv = [str(agentapi), 'send-message', '--as-user', str(thread_id), prompt]
    else:
        argv = [str(agentapi), 'new-conversation', prompt]
    deadline = time.monotonic() + min(timeout, MAX_TIMEOUT)
    try:
        code, stdout, stderr = _run_bounded(argv, root, env, min(timeout, MAX_TIMEOUT))
    except (OSError, TimeoutError, OverflowError) as exc:
        return {'status': 'engine_unavailable', 'reason': 'Canal agentapi indisponible : ' + str(exc)}
    try:
        sent = json.loads(stdout) if stdout.strip() else {}
    except ValueError:
        sent = {}
    if code != 0 or not isinstance(sent, dict) or sent.get('error'):
        detail = (sent.get('error') if isinstance(sent, dict) else None) or stderr[-STDERR_TAIL:]
        return {'status': 'engine_unavailable', 'reason': 'agentapi a refusé l\'envoi (exit=%s).' % code,
                'error': str(detail)[:STDERR_TAIL]}
    conversation = thread_id or ((sent.get('response') or {}).get('newConversation') or {}).get('conversationId')
    if not isinstance(conversation, str) or not conversation:
        return {'status': 'engine_unavailable', 'reason': 'agentapi sans identifiant de conversation.',
                'error': stdout[-STDERR_TAIL:]}
    receipt = {'thread_id': conversation, 'privacy': 'standard', 'provider': 'google-oauth'}
    while True:
        try:
            state = call(endpoint, '/product.v1.ConversationService/GetConversation',
                         {'conversationId': conversation})
            steps = call(endpoint, '/exa.language_server_pb.LanguageServerService/GetCascadeTrajectorySteps',
                         {'cascadeId': conversation}).get('steps') or []
        except (OSError, ValueError) as exc:
            return receipt | {'status': 'engine_unavailable', 'resumable': False,
                              'reason': 'Lecture du tour Antigravity impossible : ' + str(exc)[:200]}
        idle = ((state or {}).get('state') or {}).get('runState') == 'RUN_STATE_IDLE'
        outcome = turn_outcome(steps, prompt) if idle else None
        if outcome is not None:
            break
        if time.monotonic() + AGENTAPI_POLL_S > deadline:
            return receipt | {'status': 'failed', 'resumable': False,
                              'reason': 'Tour Antigravity non conclu avant le délai ; conversation conservée.'}
        sleep(AGENTAPI_POLL_S)
    status, detail = outcome
    if status == 'quota_blocked':
        extra = {'retry_after_seconds': detail['retry_after_seconds']} if detail['retry_after_seconds'] else {}
        return receipt | extra | {'status': 'quota_blocked', 'resumable': False, 'error': detail['message'],
                                  'reason': 'Quota Antigravity.app épuisé ; aucune substitution vers Google AI Studio.'}
    if status == 'failed':
        return receipt | {'status': 'failed', 'resumable': False, 'reason': detail['message']}
    # Suivi : send-message --as-user est réservé aux sidecars selon l'aide d'agentapi ; non
    # vérifié en réel (quota épuisé au 14/12), donc pas annoncé reprenable (#530).
    return receipt | {'status': 'finished', 'response': detail['response'], 'resumable': False}
