"""Route Reprise → AutoClaw v2 (#321) : expertise en lecture seule via zcode headless.

AutoClaw2.app (com.zhipuai.autoclaw2) embarque le moteur zcode
(Contents/Resources/app/vendor/zcode/zcode.cjs) et son propre node. Reprise
lance un tour sans interface, application fermée :

  node zcode.cjs --prompt=<tâche> --output-format stream-json --cwd <projet>
      --mode plan --workflow-mode disabled --disallowed-tools=<liste> [--resume=<sess_…>]

Constats de l'étude statique du bundle (zcode 0.17.1, AutoClaw2 2.5.3, 30/11) :
- --prompt est une chaîne : « -p - » soumettrait le texte « - » (aucune
  lecture de stdin). La tâche passe donc en UN argument « --prompt=… » (forme
  « = » : un texte commençant par « - » n'est jamais pris pour une option) ;
- un prompt commençant par « / » est une commande slash (/login, /logout…) :
  la tâche est toujours précédée d'une ligne fixe ;
- « --output-format json » imprime un objet SANS champ type ; seul
  « stream-json » termine par une ligne {type:"result", sessionId, turnId,
  response, usage, projection{status, turnCount, totalTokenCount…}}. Les deux
  sorties rendent exit 0 même si le tour échoue : seul le contrôle strict de la
  dernière ligne fait foi ;
- --mode plan : outils en lecture seule admis, toute demande d'approbation est
  REFUSÉE par le broker headless (pas de blocage) — sauf CreateWorkflow et
  AmendWorkflow, auto-approuvés : retirés par --disallowed-tools avec les
  outils d'écriture et d'interaction ;
- aucune option --model : le modèle vient de defaultModelSelection de la
  configuration personnelle de provider ; la PAIRE
  ZCODE_BUILTIN_PROVIDER_CONFIG_FILE + ZCODE_PERSONAL_PROVIDER_CONFIG_FILE la
  remplace. Sans ZCODE_BUILTIN_PROVIDER_BUNDLED_CONFIG_FILE, aucun
  rafraîchissement CDN du builtin ;
- ZCODE_HOME n'est lu que pour la télémétrie : les identifiants sont sous
  $ZCODE_DATA_BASE_DIR/.zcode/v2/credentials.json, le stockage sous
  $ZCODE_STORAGE_DIR, la config utilisateur sous $HOME/.zcode/cli. Le
  « home AutoClaw » de Reprise fixe donc les trois (HOME compris) ;
- zcode charge le premier .env trouvé depuis --cwd en remontant (sans
  écraser l'existant) : contournerait la liste blanche d'environnement, donc
  refus si un tel fichier existe (présence testée, jamais lue).

Succès = exit 0 ET dernière ligne type == "result" (unique) ET sessionId
valide (égal à celui demandé en reprise) ET response non vide ET
projection.status final. Aucune relance, aucun repli.
"""
from delegation_limits import QUESTION_MAX_CHARS
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import selectors
import shlex
import signal
import subprocess
import tempfile
import time

import backend_registry
import claude_expert

DEFAULT_PROGRAM = '/Applications/AutoClaw2.app'
NODE = 'Contents/Resources/app/vendor/node/bin/node'
ZCODE = 'Contents/Resources/app/vendor/zcode/zcode.cjs'
BUILTIN = 'Contents/Resources/app/vendor/zcode/provider/zcode-builtin.json'
# Version épinglée (étude du bundle) : toute autre version est refusée tant
# que son comportement headless n'a pas été relu.
# #493 (décision opérateur 12/12) : 2.7.1 relue statiquement ; zcode affiche
# toujours 0.17.1 mais c'est un autre build : seul le sha256 l'identifie.
PINNED_APP_VERSION = '2.7.1'
PINNED_ZCODE_VERSION = '0.17.1'
PINNED_ZCODE_SHA256 = '80081453c862847d51197f20418823c8585212644f7ca5feeeefe323bb770769'
HOME_ENV = 'REPRISE_AUTOCLAW_HOME'
CONFIG_DIR = 'autoclaw-config'
PROMPT_HEADER = 'Reprise delegated task (AutoClaw, read-only expertise):'
# Écriture, shell, workflows (CreateWorkflow/AmendWorkflow sont auto-approuvés
# en headless), changement de mode/worktree, planification et interaction
# humaine (AskUserQuestion est « lecture seule » en plan, sans humain derrière).
DISALLOWED_TOOLS = ('Write', 'Edit', 'ApplyPatch', 'NotebookEdit', 'Bash', 'js',
                    'Workflow', 'CreateWorkflow', 'AmendWorkflow',
                    'AskUserQuestion', 'EnterPlanMode', 'ExitPlanMode',
                    'EnterWorktree', 'ExitWorktree',
                    'CronCreate', 'CronUpdate', 'CronDelete', 'CronPauseSelf',
                    'ScheduleWakeup', 'OffPeakCreate',
                    # #493 (bundle 2.7.1) : contrôle de session enregistré en
                    # headless. List/Read/WaitSessions sont « lecture seule »
                    # donc admis en plan avec readAnyLocalSession : fuite entre
                    # délégations. Create/Fork/SendTo ouvrent des enfants en
                    # build sans liste de retrait.
                    'ListSessions', 'ReadSession', 'WaitSessions', 'CreateSession',
                    'ForkSession', 'SendToSession', 'InterruptSession', 'RenameSession',
                    'TaskStop', 'DeferredToolCall', 'SuggestPluginInstall',
                    'SaveWorkflow', 'EvalWorkflowSnippet', 'ResumeWorkflowRun',
                    'FillWorkflowHole', 'ResolveWorkflowQuestion',
                    # Sous-agents : un profil d'agent (bypassPermissions/dontAsk)
                    # les fait passer en yolo ; retirés en plus du refus preflight.
                    'Agent', 'Task')
# Énumération projection.status du bundle : idle|running|waiting|paused|completed|error.
# Statut d'un tour terminé non observé en exécution : idle/completed admis.
FINAL_STATUSES = ('idle', 'completed')
ROUTE_PATTERN = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}')
AUTO_PATTERN = re.compile(r'(^|[_:/.-])auto$', re.IGNORECASE)
SESSION_PATTERN = re.compile(r'sess_[A-Za-z0-9-]{1,128}')
SIGNAL_EXITS = {130: 'SIGINT', 143: 'SIGTERM', 129: 'SIGHUP'}
MAX_OUTPUT = 8 * 1024 * 1024  # stream-json porte chaque événement de session
STDERR_TAIL = 2000
AUTH_ERROR = re.compile(r'login|credential|unauthori[sz]ed|\b401\b', re.IGNORECASE)
DEFAULT_TIMEOUT, MAX_TIMEOUT = 300, 600


def default_home():
    return Path.home() / '.reprise' / 'autoclaw-zcode'


def paths(program):
    app = Path(program)
    return {'app': app, 'node': app / NODE, 'zcode': app / ZCODE, 'builtin': app / BUILTIN}


def credentials_path(home):
    return Path(home) / '.zcode' / 'v2' / 'credentials.json'


def secret_command(home):
    """Commande shell qui crée le secret chiffrant la connexion, sans jamais remplacer un secret existant.

    AutoClaw2 lit ce fichier (0600) à côté des identifiants quand il n'atteint pas le Trousseau ; l'app 2.9.1
    ne livre pas la bibliothèque du Trousseau, et `login` échoue sans lui (#767)."""
    secret = shlex.quote(str(credentials_path(home).with_name('credential-secret')))
    return ('(umask 077 && mkdir -p %s && { [ -s %s ] || /usr/bin/openssl rand -hex 32 > %s; })'
            % (shlex.quote(str(credentials_path(home).parent)), secret, secret))


def child_paths(home):
    home = Path(home)
    return {'HOME': str(home), 'ZCODE_DATA_BASE_DIR': str(home),
            'ZCODE_STORAGE_DIR': str(home / '.zcode')}


def operator_command(program=DEFAULT_PROGRAM, home=None):
    """Connexion faite UNE fois par l'opérateur, jamais par Reprise."""
    home = Path(home or default_home())
    found = paths(program)
    env = ' '.join('%s=%s' % (key, shlex.quote(value)) for key, value in child_paths(home).items())
    return ('mkdir -p -m 700 %s && cd %s && %s && env %s %s %s login zai'
            % (shlex.quote(str(home)), shlex.quote(str(home)), secret_command(home), env,
               shlex.quote(str(found['node'])), shlex.quote(str(found['zcode']))))


def validate_route(route):
    """autoclaw_route {provider, model} -> (provider, model) ; forme seule."""
    if not isinstance(route, dict) or set(route) != {'provider', 'model'}:
        raise ValueError('autoclaw_route {provider, model} required for backend autoclaw (no default route)')
    provider, model = route['provider'], route['model']
    for value in (provider, model):
        if not isinstance(value, str) or not ROUTE_PATTERN.fullmatch(value):
            raise ValueError('autoclaw_route provider and model required (no default route)')
        if AUTO_PATTERN.search(value):
            raise ValueError('Automatic AutoClaw routes (*_auto) are refused; name the model.')
    return provider, model


def builtin_routes(data):
    """Paires (provider, model) activées dans le builtin livré."""
    rules = json.loads(data)['config']['modelConfigRules']['builtinProviderModelRules']
    return frozenset((rule['providerId'], rule['modelId']) for rule in rules
                     if isinstance(rule, dict) and isinstance(rule.get('config'), dict)
                     and rule['config'].get('enabled') is True
                     and isinstance(rule.get('providerId'), str) and isinstance(rule.get('modelId'), str))


def check_route(program, provider, model):
    """Refus de tout modèle absent du builtin de l'application installée."""
    try:
        routes = builtin_routes(paths(program)['builtin'].read_bytes())
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError('AutoClaw builtin provider config unreadable: %s' % type(error).__name__) from None
    if (provider, model) not in routes:
        raise ValueError('Route %s/%s absent from the AutoClaw builtin catalogue; available: %s'
                         % (provider, model, ', '.join('%s/%s' % pair for pair in sorted(routes)
                                                       if not AUTO_PATTERN.search(pair[1]))))
    return provider, model


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as source:
        for chunk in iter(lambda: source.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def engine_version(program):
    """Version consignée (Info.plist lu, aucun lancement) et empreinte de zcode.cjs."""
    found = paths(program)
    with open(found['app'] / 'Contents' / 'Info.plist', 'rb') as source:
        app_version = plistlib.load(source).get('CFBundleShortVersionString')
    digest = sha256_file(found['zcode'])
    # zcode --version n'est pas lancé : la version découle de l'empreinte épinglée.
    return {'app': app_version, 'zcode': PINNED_ZCODE_VERSION if digest == PINNED_ZCODE_SHA256 else 'unknown',
            'zcode_sha256': digest}


def find_dotenv(cwd):
    """Même recherche que zcode (cwd puis parents) ; présence seulement, jamais lu."""
    current = Path(cwd).resolve()
    for folder in (current, *current.parents):
        candidate = folder / '.env'
        if candidate.is_file():
            return candidate
    return None


def project_configs(cwd):
    """Mêmes fichiers que la découverte projet de zcode (zcode.json et
    .zcode/config.json, du cwd jusqu'à la racine git incluse, ou le cwd seul
    hors dépôt) ; présence seulement. Ils peuvent déclarer des serveurs MCP
    stdio (commande lancée par zcode) : hors du contrôle de Reprise."""
    current = Path(cwd).resolve()
    folders = []
    for folder in (current, *current.parents):
        folders.append(folder)
        if (folder / '.git').exists():
            break
    else:
        folders = [current]
    return [path for folder in folders for path in (folder / 'zcode.json', folder / '.zcode' / 'config.json')
            if path.exists()]


def agent_profiles(cwd, home):
    """#493 : dossiers de profils d'agents zcode (projet : <dossier>/.zcode/agents
    du cwd à la racine git ; utilisateur : <home>/.zcode/agents). Un profil peut
    demander bypassPermissions, soit un sous-agent en yolo. Présence seulement."""
    current = Path(cwd).resolve()
    folders = []
    for folder in (current, *current.parents):
        folders.append(folder)
        if (folder / '.git').exists():
            break
    else:
        folders = [current]
    candidates = [folder / '.zcode' / 'agents' for folder in folders]
    candidates.append(Path(home) / '.zcode' / 'agents')
    # lexists : un lien symbolique (même cassé ou hors arbre) compte comme
    # présent ; refus plus strict que la résolution de zcode (audit #494).
    return [path for path in candidates if os.path.lexists(path)]


def installed(program=DEFAULT_PROGRAM):
    """True si le bundle AutoClaw2.app contient node, zcode.cjs et zcode-builtin.json."""
    try:
        found = paths(program)
        return (found['node'].is_file() and os.access(found['node'], os.X_OK)
                and found['zcode'].is_file() and found['builtin'].is_file())
    except OSError:
        return False


def version_pinned(version):
    return (isinstance(version, dict)
            and version.get('app') == PINNED_APP_VERSION
            and version.get('zcode_sha256') == PINNED_ZCODE_SHA256)


def preflight(program, home, root):
    """Lecture de fichiers/métadonnées seulement (aucun lancement, aucune écriture) ; (refus|None, version)."""
    if not isinstance(program, str) or not Path(program).is_absolute():
        return {'status': 'engine_unavailable', 'reason': 'Chemin AutoClaw2.app absolu requis.'}, None
    found = paths(program)
    try:
        installed = (found['node'].is_file() and os.access(found['node'], os.X_OK)
                     and found['zcode'].is_file() and found['builtin'].is_file())
    except OSError:
        return {'status': 'engine_unavailable', 'reason': 'AutoClaw2 inaccessible.'}, None
    if not installed:
        return {'status': 'engine_unavailable',
                'reason': 'AutoClaw2 incomplet (node, zcode.cjs ou builtin provider absent).'}, None
    try:
        version = engine_version(program)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return {'status': 'engine_unavailable', 'reason': 'Version AutoClaw2 illisible.'}, None
    # Décision opérateur 20/12 : ne plus refuser un AutoClaw2 mis à jour (avertissement dans le reçu).
    version = dict(version, pinned=version_pinned(version))
    if not isinstance(home, (str, Path)) or not Path(home).is_absolute():
        return {'status': 'engine_unavailable', 'reason': 'Home AutoClaw de Reprise absolu requis.'}, version
    action = {'operator_action': operator_command(program, home)}
    # Présence du fichier seulement : son contenu (chiffré) n'est jamais lu.
    try:
        has_credentials = credentials_path(home).is_file()
    except OSError:
        return {'status': 'engine_unavailable', **action, 'engine_version': version,
                'reason': 'Home AutoClaw inaccessible (%s).' % home}, version
    if not has_credentials:
        return {'status': 'engine_unavailable', **action, 'engine_version': version,
                'reason': "Connexion zcode absente du home AutoClaw de Reprise (%s) ; Reprise ne la crée pas. "
                          "L'opérateur lance une fois la commande operator_action." % home}, version
    try:
        dotenv = find_dotenv(root)
    except OSError as error:
        return {'status': 'engine_unavailable', 'engine_version': version,
                'reason': 'Inspection .env sur le chemin du projet impossible (%s).' % type(error).__name__}, version
    if dotenv is not None:
        return {'status': 'engine_unavailable', 'engine_version': version,
                'reason': 'zcode chargerait %s dans son environnement (hors liste blanche) ; '
                          'refus tant que ce fichier existe sur le chemin du projet.' % dotenv}, version
    try:
        configs = project_configs(root)
    except OSError as error:
        return {'status': 'engine_unavailable', 'engine_version': version,
                'reason': 'Inspection config projet zcode impossible (%s).' % type(error).__name__}, version
    if configs:
        return {'status': 'engine_unavailable', 'engine_version': version,
                'reason': 'Config projet zcode présente (%s) : elle peut déclarer des serveurs MCP stdio '
                          'lancés par zcode ; refus (lecture seule non garantie).' % ', '.join(map(str, configs))}, version
    try:
        profiles = agent_profiles(root, home)
    except OSError as error:
        return {'status': 'engine_unavailable', 'engine_version': version,
                'reason': "Inspection des profils d'agents zcode impossible (%s)." % type(error).__name__}, version
    if profiles:
        return {'status': 'engine_unavailable', 'engine_version': version,
                'reason': "Profils d'agents zcode présents (%s) : un profil peut lancer un sous-agent "
                          'sans demande (yolo) ; refus (lecture seule non garantie).' % ', '.join(map(str, profiles))}, version
    return None, version


def _write_private(folder, name, data):
    """Écriture atomique 0600 dans l'état Reprise."""
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = folder / name
    descriptor, temporary = tempfile.mkstemp(dir=folder, prefix='.autoclaw-', suffix='.tmp')
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, 'wb') as sink:
            descriptor = None
            sink.write(data)
            sink.flush()
            os.fsync(sink.fileno())
        os.replace(temporary, target)
    except BaseException:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return target


def personal_config(provider, model):
    """Forme canonique du fichier personnel (ordre de clés de zcode : sinon réécrit)."""
    document = {'schemaVersion': 1, 'config': {
        'providerConfigRules': {'providerRules': []},
        'modelConfigRules': {'providerModelRules': [], 'manualProviderModelRules': []},
        'defaultModelSelection': {'providerId': provider, 'modelId': model}}}
    return (json.dumps(document, indent=2) + '\n').encode('utf-8')


def write_config(state, program, provider, model):
    """Copie du builtin livré + config personnelle de la route, dans l'état Reprise.

    Renvoie (chemins, empreinte globale, empreintes par fichier)."""
    builtin = paths(program)['builtin'].read_bytes()
    if (provider, model) not in builtin_routes(builtin):
        raise ValueError('Route absent from the AutoClaw builtin catalogue')
    folder = Path(state) / CONFIG_DIR
    builtin_digest = hashlib.sha256(builtin).hexdigest()
    personal = personal_config(provider, model)
    personal_digest = hashlib.sha256(personal).hexdigest()
    builtin_path = _write_private(folder, 'builtin-%s.json' % builtin_digest[:32], builtin)
    # Un fichier personnel par tour : zcode peut le normaliser pendant le tour,
    # jamais celui d'un tour concurrent.
    personal_path = _write_private(folder, 'personal-%s-%s.json' % (personal_digest[:16], os.urandom(6).hex()), personal)
    digest = hashlib.sha256(('%s:%s' % (builtin_digest, personal_digest)).encode()).hexdigest()
    return ({'builtin': builtin_path, 'personal': personal_path}, digest,
            {'builtin_sha256': builtin_digest, 'personal_sha256': personal_digest})


def child_environment(home, config):
    """Liste blanche : aucune clé, aucun OTEL_*/ZCODE_* hérité ; homes isolés."""
    keep = ('PATH', 'USER', 'LOGNAME', 'TMPDIR', 'LANG', 'LC_ALL', 'SSL_CERT_FILE', 'SSL_CERT_DIR')
    return {key: os.environ[key] for key in keep if key in os.environ} | child_paths(home) | {
        'ZCODE_BUILTIN_PROVIDER_CONFIG_FILE': str(config['builtin']),
        'ZCODE_PERSONAL_PROVIDER_CONFIG_FILE': str(config['personal'])}


def command(program, root, prompt, thread_id=None):
    found = paths(program)
    return [str(found['node']), str(found['zcode']), '--prompt=' + prompt,
            '--output-format', 'stream-json', '--cwd', str(root), '--mode', 'plan',
            '--workflow-mode', 'disabled', '--disallowed-tools=' + ','.join(DISALLOWED_TOOLS),
            *(['--resume=' + thread_id] if thread_id else [])]


def _report_stream(line, on_stream):
    try:
        import delegation_stream
        for kind, text in delegation_stream.parse_jsonl_stream_event(line, 'autoclaw'):
            on_stream(kind, text)
    except Exception:
        pass


def run(argv, cwd, env, timeout, on_stream=None):
    """Sortie bornée, délai mural ; le groupe est tué en fin de tour (aucun descendant ne survit)."""
    with subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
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
                        raise TimeoutError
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
                                raise OverflowError('zcode output exceeds limit')
            try:
                code = process.wait(timeout=max(deadline - time.monotonic(), 0))
            except subprocess.TimeoutExpired:
                raise TimeoutError from None
            return code, bytes(output).decode('utf-8'), bytes(errors).decode('utf-8', errors='replace')
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            process.wait()


def outcome(code, stdout, stderr, requested):
    """Contrôle strict du flux stream-json ; un exit 0 seul ne prouve rien."""
    lines = [line for line in stdout.splitlines() if line.strip()]
    receipt = {'exit_code': code, 'event_lines': max(len(lines) - 1, 0)}
    tail = (stderr or '')[-STDERR_TAIL:]
    if code in SIGNAL_EXITS:
        return receipt | {'status': 'failed', 'error': tail,
                          'reason': 'zcode interrupted by %s; no automatic retry.' % SIGNAL_EXITS[code]}
    results, invalid = 0, 0
    for line in lines[:-1]:
        try:
            event = json.loads(line)
        except ValueError:
            invalid += 1
            continue
        if isinstance(event, dict) and event.get('type') == 'result':
            results += 1
    receipt['invalid_lines'] = invalid
    try:
        terminal = json.loads(lines[-1]) if lines else None
    except ValueError:
        terminal = None
    if not isinstance(terminal, dict) or terminal.get('type') != 'result' or results:
        lowered = tail.lower()
        status = ('quota_blocked' if any(word in lowered for word in ('429', 'rate limit', 'quota', 'usage limit'))
                  else 'failed' if code else 'needs_review')
        return receipt | {'status': status, 'error': tail,
                          'reason': 'zcode ended without a single terminal result line (exit %s); no automatic retry.' % code}
    session = terminal.get('sessionId')
    if isinstance(session, str) and SESSION_PATTERN.fullmatch(session):
        receipt['thread_id'] = session
    if isinstance(terminal.get('turnId'), str):
        receipt['turn_id'] = terminal['turnId']
    if isinstance(terminal.get('usage'), dict):
        receipt['usage'] = terminal['usage']
    projection = terminal.get('projection') if isinstance(terminal.get('projection'), dict) else {}
    receipt['projection'] = {key: projection.get(key) for key in ('status', 'turnCount', 'totalTokenCount')}
    if 'thread_id' not in receipt or (requested is not None and session != requested):
        return receipt | {'status': 'needs_review', 'reason': 'Session identity missing or different from the requested one.'}
    if code:
        return receipt | {'status': 'failed', 'error': tail, 'reason': 'zcode exited %s; no automatic retry.' % code}
    if projection.get('status') == 'error':
        return receipt | {'status': 'failed', 'error': tail,
                          'reason': 'zcode projection reports an error; no automatic retry.'}
    if projection.get('status') not in FINAL_STATUSES:
        return receipt | {'status': 'needs_review', 'reason': 'Non-final projection status %r.' % projection.get('status')}
    response = terminal.get('response')
    if not isinstance(response, str) or not response.strip():
        return receipt | {'status': 'needs_review', 'reason': 'Terminal result without an answer.'}
    return receipt | {'status': 'finished', 'resumable': True, 'response': response}


def review(program, root, question, *, route, home, state, thread_id=None, paths_=None, timeout=300,
           evidence='', on_stream=None, workdir=None):
    """Un tour headless en lecture seule ; reçu {status, thread_id, response, usage, route, billing, config_digest}."""
    root = Path(root).resolve(strict=True)
    run_cwd = Path(workdir).resolve(strict=True) if workdir is not None else root
    if not root.is_dir() or not run_cwd.is_dir() or not isinstance(question, str) or not question.strip() or len(question) > QUESTION_MAX_CHARS:
        raise ValueError('Project directory and bounded question required')
    provider, model = validate_route(route)
    if thread_id is not None and (not isinstance(thread_id, str) or not SESSION_PATTERN.fullmatch(thread_id)):
        raise ValueError('Invalid AutoClaw session identity')
    result = {'status': 'needs_review', 'backend': 'autoclaw', 'resumable': False, 'project_root': str(root),
              'route': {'provider': provider, 'model': model},
              # #310 : classe déclarée de la route (source unique backend_registry.ROUTE_BILLING).
              'billing': backend_registry.route_billing('autoclaw', provider, model),
              'billing_class': backend_registry.route_billing('autoclaw', provider, model),
              'quota_remaining': None, 'automatic_fallback': False, 'permission_mode': 'plan',
              'disallowed_tools': list(DISALLOWED_TOOLS),
              'web_tools': 'WebSearch enabled; WebFetch limited by zcode to pre-approved domains in plan mode (not disabled by Reprise)',
              # Le résultat terminal ne nomme pas le modèle servi : la route est
              # celle de la config générée, non confirmée par une observation.
              'effective_model_verified': False}
    try:
        refused, version = preflight(program, home, root)
    except OSError as error:
        return result | {'status': 'engine_unavailable', 'reason': 'AutoClaw2 preflight inaccessible: %s' % type(error).__name__}
    if version:
        result['engine_version'] = version
        result['engine_version_pinned'] = bool(version.get('pinned'))
        if not version.get('pinned'):
            result['warning'] = (
                f"Version AutoClaw2 non épinglée (app={version.get('app')}, "
                f"zcode={version.get('zcode')}) ; exécution autorisée."
            )
    if refused:
        return result | refused
    try:
        check_route(program, provider, model)
    except ValueError as error:
        return result | {'status': 'route_refused', 'reason': str(error)}
    # Ligne fixe en tête : la tâche n'est jamais une commande slash ni une option.
    prompt = PROMPT_HEADER + '\n\n' + question + evidence + claude_expert.context(root, paths_)
    config = None
    digests = {}
    try:
        config, digest, digests = write_config(state, program, provider, model)
        result |= {'config_digest': digest, **digests}
        extra_run = {'on_stream': on_stream} if on_stream is not None else {}
        code, stdout, stderr = run(command(program, run_cwd, prompt, thread_id), str(run_cwd),
                                   child_environment(home, config), timeout, **extra_run)
        result |= outcome(code, stdout, stderr, thread_id)
        if workdir is not None and run_cwd != root:
            result['resumable'] = False
        # Déconnexion : credentials.json subsiste (jetons effacés) ; le refus
        # d'authentification porte alors la commande de connexion opérateur.
        if result['status'] in ('failed', 'needs_review') and AUTH_ERROR.search(result.get('error') or ''):
            result['operator_action'] = operator_command(program, home)
    except TimeoutError:
        result |= {'status': 'timed_out', **({'thread_id': thread_id} if thread_id else {}),
                   'reason': 'Deadline reached; process group killed. Usage may be consumed; no automatic retry.'}
    except OverflowError:
        result |= {'reason': 'zcode output exceeds the bounded limit; process group killed.'}
    except (OSError, UnicodeError, ValueError) as error:
        result |= {'status': 'engine_unavailable', 'reason': 'zcode unavailable or output invalid: %s' % type(error).__name__}
    finally:
        if config is not None:
            try:
                after = sha256_file(config['personal'])
                result['personal_sha256_after'] = after
                result['config_rewritten'] = after != digests['personal_sha256']
                os.unlink(config['personal'])
            except OSError:
                pass
    return result
