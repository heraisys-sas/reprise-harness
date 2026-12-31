"""Route Reprise → DeepSeek Harness (#320) : expertise en lecture seule via le CLI headless.

Sens Reprise → DSH, l'inverse de harness_integration (où DSH appelle Reprise).
Commande : dsh --profile <p> --patch <overlay> --json --permission-mode workspace-write
--approval-policy never [--session-id <id>] -  (tâche sur stdin).

Arbitrages #320 (30/11) :
- le profil « desktop » est réservé ; la route n'écrit jamais dans ~/.dsh. Le
  premier point de #320 (« Reprise n'écrit jamais dans ~/.dsh ») est renversé
  pour la seule préparation du profil (décision opérateur 07/12, #380) :
  dsh_profile (reprise dsh-profile-plan/apply) crée reprise-dsh s'il est absent
  et n'écrit que le bloc llm-pi-ai de son patch ; un profil absent est signalé
  avec cette commande (PROFILE_ACTION) ;
- le provider reprise-checkpoint sert à la compaction interne de DSH : interdit
  comme route de délégation (décision opérateur 07/12, #380) ;
- l'overlay généré réactive le seul magasin de clés de DSH (credentials) ; Reprise
  ne lit, ne copie ni ne transmet aucune clé (environnement enfant en liste
  blanche) ;
- chaque appel nomme provider/model ; aucune route par défaut ni repli ; une
  route de classe inconnue reste admise si elle est nommée (reçu « unknown ») ;
- reasoning_effort refusé si la route ne le déclare pas (Morph Flash, #81) ;
- lecture seule par défaut ; les outils web du profil restent actifs.

Succès = exit 0 ET final.reason.kind == 'completed' ET final.sessionId égal à
l'identité de session ouverte (et demandée, en reprise). Aucune relance.
"""
from delegation_limits import QUESTION_MAX_CHARS
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import signal
import socket
import subprocess
import tempfile
import time

import backend_registry
import claude_expert
import dsh_tools
import filesystem_guards
import leftovers
import request_rules

DEFAULT_PROGRAM = '/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh'
DEFAULT_PROFILE = 'reprise-dsh'
HEADLESS_BUNDLE = '@deepseek-ai/dsh-headless'
# « desktop » appartient à Electron ; les profils livrés s'initialisent seuls
# au premier usage (écriture dans ~/.dsh) : refusés comme cible Reprise.
RESERVED_PROFILES = ('desktop', 'web', 'headless', 'sdk', 'sdk-minimal', 'acp')
PROFILE_PATTERN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
# Le YAML des patchs DSH évalue les tags !!js : provider/model/effort sont
# restreints à un alphabet sans espace ni « ! », puis émis entre guillemets JSON.
ROUTE_PATTERN = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}')
# Refus de paiement d'un fournisseur (#706) : code 402 et motif de crédit, dans son
# seul message d'erreur, jamais dans stderr.
CREDIT_CODE = re.compile(r'(?<!\d)402(?!\d)')
CREDIT_CAUSE = re.compile(r'credit|billing|allowance|payment|balance', re.IGNORECASE)
SESSION_PATTERN = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}')
EFFORTS = ('minimal', 'low', 'medium', 'high', 'xhigh', 'max')
# Routes connues et effort DÉCLARÉ. Ce n'est PAS une liste blanche : une route
# absente reste admise si elle est nommée, mais sans effort (#320, arbitrage 4).
# La facturation par route n'est pas ici : backend_registry.ROUTE_BILLING (#310).
DSH_ROUTES = {
    ('morph', 'morph-dsv41flash-1017'): {'efforts': ()},  # refuse reasoning_effort (#81)
    ('morph', 'morph-glm53-744b'): {'efforts': ()},
    ('asi-cloud', 'asi1'): {'efforts': ('low', 'medium', 'high')},
    ('asi-cloud', 'asi1-mini'): {'efforts': ()},
}
# Borne haute d'un tour : une revue réelle avec ASI1 a pris 295 à 414 s (essais du 24/12).
DEFAULT_TIMEOUT = 900
# Les tests demandés à reprise_verify pendant le tour ne comptent pas dans ce délai, jusqu'à cette borne.
MAX_VERIFY_WAIT = 1800
MAX_PARTIAL_CHARS = 20000  # fin des textes validés avant une coupure
MAX_OUTPUT = 4 * 1024 * 1024  # plafond global : final.text n'est pas plafonné par DSH
DRAIN_LIMIT = 1024 * 1024  # lu au plus après la sortie de dsh : couvre la capacité d'un tuyau
STDERR_TAIL = 2000
OVERLAY_DIR = 'dsh-overlays'
# Seul le magasin de clés est réactivé : dsh-credentials-local résout seul les
# clés enregistrées ; authorization (sign-in guidé par un humain) et
# deepseek-account (connexion navigateur DeepSeek Platform) restent désactivés.
CREDENTIAL_ROWS = ('credentials',)
# Titre de conversation : DSH le demandait à deepseek-flash, facturé à l'usage, hors de la route choisie (G1, #843).
TITLE_ROW = 'session-title-llm'
# Recherche web par défaut de DSH : facturée à l'usage par DeepSeek, quelle que soit la route choisie (G1, #863).
# La lecture de pages (web_fetch) et tout autre fournisseur de recherche restent disponibles.
DEEPSEEK_SEARCH_ROWS = ('web-search-deepseek', 'web-deepseek-api')
DEEPSEEK_PROVIDERS = ('deepseek-official', 'deepseek-account')
# Provider de compaction interne de DSH (checkpoint_completions) : jamais une route
# de délégation (décision opérateur 07/12, #380).
FORBIDDEN_ROUTE_PROVIDERS = ('reprise-checkpoint',)
# Compactage des délégations asi1 à 80 % de la fenêtre (décision opérateur 24/12, #694).
# headroomTokens 0 : la marge DSH par défaut (65 536) ramenait le seuil vers 26 000
# tokens sur 108 000. DSH plafonne de toute façon à fenêtre moins sortie réservée.
COMPACTION_ROUTES = (('asi-cloud', 'asi1'),)
COMPACTION_THRESHOLD = 0.8
COMPACTION_RETAIN_TOKENS = 30000     # messages récents gardés intacts (décision opérateur 26/12, #335)
COMPACTION_PLUGIN = Path(__file__).resolve().parent / 'asi1-prune-last-resort.cjs'
# Mode PTC : le modèle n'a qu'un outil, run_code, et appelle les autres depuis un programme
# (décision opérateur 12/12, rétabli le 27/12 : DSH 0.3 avait renommé le réglage du profil).
# L'overlay le porte à chaque tour, donc aussi sur un profil neuf.
PTC_ROWS = ('tool-registry-native', 'tool-registry-ptc', 'ptc-runtime')
# Délai d'un programme, appels imbriqués compris. DSH donne 120 s par défaut, moins que la
# suite de tests ; le modèle peut demander jusqu'à 600 s (choix d'agent, à valider).
PTC_TIMEOUT_MS = 300000
# DSH refuse un run_code sans `description`, qu'ASI1 oublie souvent : le plugin remplit ce libellé.
RUN_CODE_PLUGIN = Path(__file__).resolve().parent / 'dsh-run-code-description.cjs'
CHECK_TIMEOUT = 20
IGNORED_ENTRY = re.compile(r'^dsh: \[(.+)\] patch: entry "([^"]+)" not found', re.MULTILINE)
# Préparation du profil reprise-dsh par Reprise (#380) : plan relu, puis apply.
PROFILE_ACTION = 'reprise dsh-profile-plan > plan.json && reprise dsh-profile-apply < plan.json'


def default_program():
    """Résout le lanceur dsh standard (PATH puis DeepSeek Harness.app)."""
    import shutil
    for candidate in (shutil.which('dsh'), DEFAULT_PROGRAM):
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return str(Path(candidate).resolve())
    return None


def operator_command(program=DEFAULT_PROGRAM, profile=DEFAULT_PROFILE):
    """Commande de préparation d'un profil absent.
    reprise-dsh : plan/apply de dsh_profile (#380). Autre profil (non géré par
    dsh_profile) : commande dsh manuelle ; --from-default-profile REMPLACE un
    profil existant : seulement s'il est absent."""
    if profile == DEFAULT_PROFILE:
        return PROFILE_ACTION
    return '%s --profile %s --from-default-profile headless --help' % (
        shlex.quote(str(program)), shlex.quote(str(profile))
    )


def dsh_home():
    configured = os.environ.get('DSH_HOME')
    return Path(configured) if configured else Path.home() / '.dsh'


def validate_profile(profile):
    if (not isinstance(profile, str) or not PROFILE_PATTERN.fullmatch(profile)
            or profile.lower() in RESERVED_PROFILES):
        raise ValueError('Profil DSH dédié requis (ni desktop, ni profil livré) : ' + repr(profile))
    return profile


def validate_route(route):
    """dsh_route {provider, model, effort?} -> (provider, model, effort|None)."""
    if not isinstance(route, dict) or set(route) - {'provider', 'model', 'effort'}:
        raise ValueError('dsh_route {provider, model[, effort]} required for backend dsh')
    provider, model, effort = route.get('provider'), route.get('model'), route.get('effort')
    for value in (provider, model):
        if not isinstance(value, str) or not ROUTE_PATTERN.fullmatch(value):
            raise ValueError('dsh_route provider and model required (no default route)')
    if provider in FORBIDDEN_ROUTE_PROVIDERS:
        raise ValueError('dsh_route provider %s is reserved for DSH internal compaction (#380)' % provider)
    if effort is not None:
        if effort not in EFFORTS:
            raise ValueError('Unknown reasoning effort for dsh_route')
        declared = DSH_ROUTES.get((provider, model), {}).get('efforts', ())
        if effort not in declared:
            raise ValueError('Route %s/%s does not declare reasoning effort %s; omit effort.'
                             % (provider, model, effort))
    return provider, model, effort


def checkpoint_ready(profile, home=None, port=None):
    """Le profil déclare reprise-checkpoint et le serveur local répond (sinon asi1 résume lui-même)."""
    import checkpoint_completions
    try:
        patch = Path(home or dsh_home()) / 'profiles' / profile / 'cordis.patch.yml'
        if not re.search(r'(?m)^ +reprise-checkpoint:\s*$', patch.read_text(encoding='utf-8')):
            return False
        if not child_environment().get(checkpoint_completions.TOKEN_ENV):
            return False
        with socket.create_connection(('127.0.0.1', port or checkpoint_completions.DEFAULT_PORT), timeout=.5):
            return True
    except (OSError, UnicodeError):
        return False


def compaction_lines(provider, model, checkpoint):
    """Lignes d'overlay : compactage à 80 %, élagage de DSH gardé en dernier recours."""
    route = ['provider: ' + json.dumps(provider), 'model: ' + json.dumps(model)]
    policy = route + ['thresholdRatio: %s' % COMPACTION_THRESHOLD, 'headroomTokens: 0',
                      'retainTail: true', 'retainTokens: %d' % COMPACTION_RETAIN_TOKENS]
    if checkpoint:
        policy += ['summarizationProvider: "reprise-checkpoint"', 'summarizationModel: "reprise-checkpoint"',
                   'maxTokens: 27000']
    else:
        policy.append('maxTokens: 8192')
    lines = ['- id: compaction-basic', '  config:', '    modelPolicies:', '      - ' + policy[0]]
    lines += ['        ' + line for line in policy[1:]]
    if COMPACTION_PLUGIN.is_file():
        lines += ['- insert:', '    - id: asi1-prune-last-resort', '      name: ' + json.dumps(str(COMPACTION_PLUGIN)),
                  '      config:', '        providers: [%s]' % json.dumps(provider),
                  '        models: [%s]' % json.dumps(model)]
    return lines


def verify_declared(state, root):
    """Le projet a déclaré une commande de tests ; sinon reprise_verify refuserait toute demande."""
    import reprise_verify
    from project_registry import ProjectRegistry
    try:
        with ProjectRegistry(state, read_only=True) as registry:
            return bool(reprise_verify.find_project(registry, root).get('verify'))
    except Exception:  # registre absent ou illisible : le tour se fait sans l'outil
        return False


def ptc_lines():
    native, ptc, runtime = PTC_ROWS
    lines = ['- id: ' + native, '  disabled: true', '- id: ' + ptc, '  disabled: false',
             '- id: ' + runtime, '  config:', '    timeoutMs: %d' % PTC_TIMEOUT_MS]
    if RUN_CODE_PLUGIN.is_file():
        lines += ['- insert:', '    - id: dsh-run-code-description', '      name: ' + json.dumps(str(RUN_CODE_PLUGIN))]
    return lines


def overlay_text(provider, model, effort=None, checkpoint=False, ptc=True, connectors=()):
    """Overlay --patch : modèle de la route + réactivation du magasin de clés DSH, mode PTC,
    et politique de compactage pour asi1 (checkpoint : résumé par reprise-checkpoint).
    Aucun secret, aucun tag !!js ; scalaires émis en JSON (sous-ensemble YAML)."""
    validate_route({'provider': provider, 'model': model, **({'effort': effort} if effort else {})})
    lines = ['# Généré par Reprise (#320) : route DSH explicite, aucun secret.',
             '- id: agent-default-model', '  config:',
             '    provider: ' + json.dumps(provider), '    model: ' + json.dumps(model)]
    if effort:
        lines.append('    reasoningEffort: ' + json.dumps(effort))
    for row in CREDENTIAL_ROWS:
        lines += ['- id: ' + row, '  disabled: false']
    paid = () if provider in DEEPSEEK_PROVIDERS else DEEPSEEK_SEARCH_ROWS
    for row in (TITLE_ROW,) + paid:
        lines += ['- id: ' + row, '  disabled: true']
    if ptc:
        lines += ptc_lines()
    if (provider, model) in COMPACTION_ROUTES:
        lines += compaction_lines(provider, model, checkpoint)
    lines += dsh_tools.lines(connectors)
    return '\n'.join(lines) + '\n'


def write_overlay(state, provider, model, effort=None, checkpoint=False, ptc=True, connectors=()):
    """Écrit l'overlay dans l'état Reprise (0600, atomique, adressé par contenu)."""
    data = overlay_text(provider, model, effort, checkpoint, ptc, connectors).encode('utf-8')
    digest = hashlib.sha256(data).hexdigest()
    folder = Path(state) / OVERLAY_DIR
    # mkdir(parents=True) suivrait un lien sur state ou sous state : refus avant
    # création. Les ancêtres au-dessus de state restent à la charge de l'appelant
    # (résolu ; sur macOS /var est un symlink légitime — contrat #380).
    filesystem_guards.refuse_symlink_chain(folder, stop_at=Path(state))
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = folder / ('route-%s.yml' % digest[:32])
    filesystem_guards.atomic_write_0600(target, data)
    return target, digest


def ignored_entries(program, profile, overlay, env):
    """Entrées de configuration que DSH ne connaît pas : [(fichier, id)], ou None si le contrôle échoue.

    DSH les ignore, et ne le dit pas pendant un tour : seul --dump-config l'écrit sur stderr.
    Aucun tour lancé ; la configuration composée n'est ni lue ni gardée."""
    command = [program, '--profile', profile, '--patch', str(overlay), '--dump-config']
    try:
        done = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, timeout=CHECK_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return IGNORED_ENTRY.findall(done.stderr.decode('utf-8', errors='replace'))


def configuration_warnings(ignored, overlay):
    """Avertissements du reçu, sans chemin : une ligne ignorée ne bloque jamais la délégation."""
    return ['DSH ignore l\'entrée « %s » %s : réglage sans effet, sans doute renommé par une mise à jour de DSH.'
            % (entry[:80], 'écrite par Reprise' if Path(source) == Path(overlay) else 'du profil (%s)' % Path(source).name)
            for source, entry in ignored]


def preflight(program, profile, home=None):
    """Lecture de fichiers seulement (aucun lancement, aucune écriture) ; None si admis."""
    try:
        valid_program = (
            isinstance(program, str)
            and Path(program).is_absolute()
            and Path(program).is_file()
            and os.access(program, os.X_OK)
        )
    except OSError:
        valid_program = False
    if not valid_program:
        return {'status': 'engine_unavailable', 'reason': 'Lanceur dsh absolu et exécutable requis.'}
    validate_profile(profile)
    manifest = Path(home or dsh_home()) / 'profiles' / profile / 'package.json'
    action = {'operator_action': operator_command(program, profile)}
    try:
        bundles = json.loads(manifest.read_text(encoding='utf-8'))['dsh']['profile']['bundles']
    except (OSError, ValueError, KeyError, TypeError):
        return {'status': 'engine_unavailable', **action, 'reason':
                'Profil DSH %s absent ou illisible. Commande operator_action, si le profil est '
                'absent (jamais sur un profil existant : --from-default-profile le remplace).' % profile}
    if not isinstance(bundles, list) or HEADLESS_BUNDLE not in bundles:
        return {'status': 'engine_unavailable', **action,
                'reason': 'Profil DSH %s sans bundle %s ; aucune modification automatique.' % (profile, HEADLESS_BUNDLE)}
    return None


def child_environment(checkpoint_run_root=None, call_chain=None):
    """Liste blanche : aucune clé fournisseur héritée ; DSH lit son propre magasin.

    Le jeton loopback local de compaction (REPRISE_CHECKPOINT_TOKEN) est transmis
    depuis le fichier 0600 géré par Reprise (ou l'environnement courant si présent)
    afin d'éviter les 401 sur la compaction interne sans exposer de clé API externe.
    Propage REPRISE_CALL_CHAIN (#661) en y comptant ce saut vers « dsh ».
    """
    import checkpoint_completions
    keep = ('HOME', 'USER', 'LOGNAME', 'PATH', 'TMPDIR', 'LANG', 'LC_ALL',
            'SSL_CERT_FILE', 'SSL_CERT_DIR', 'DSH_HOME')
    env = {key: os.environ[key] for key in keep if key in os.environ} | {
        'DSH_PERMISSION_MODE': 'workspace-write'}
    raw_chain = os.environ.get('REPRISE_CALL_CHAIN', '') if call_chain is None else call_chain
    items = raw_chain.split(',') if isinstance(raw_chain, str) else list(raw_chain)
    chain = [s.strip() for s in items if isinstance(s, str) and s.strip()]
    if chain[-1:] != ['dsh']:
        chain.append('dsh')
    env['REPRISE_CALL_CHAIN'] = ','.join(chain)
    token = (os.environ.get(checkpoint_completions.TOKEN_ENV, '').strip() or None) if checkpoint_run_root is None else None
    if not token:
        token, _ = checkpoint_completions.read_local_token(checkpoint_run_root or checkpoint_completions.DEFAULT_RUN_ROOT)
    if token:
        env[checkpoint_completions.TOKEN_ENV] = token
    return env


class TurnTimeout(TimeoutError):
    """Délai atteint, groupe tué ; `stdout` garde les événements déjà reçus."""

    def __init__(self, stdout=''):
        super().__init__('dsh turn deadline reached')
        self.stdout = stdout


# Avancement d'un tour : fonction appelée avec un court texte à afficher, posée par la commande du chat
# Pilotage (#725). None ailleurs. L'avancement n'est ni enregistré ni joint au reçu.
on_activity = None
ACTIVITIES = {'bash': 'exécute une commande', 'read': 'lit un fichier', 'glob': 'cherche des fichiers',
              'grep': 'cherche dans le projet', 'edit': 'modifie un fichier', 'write': 'écrit un fichier',
              'todo_write': 'organise son travail', 'run_code': 'exécute un programme'}


def activity(event):
    """Texte à afficher pour un événement DSH, ou None. Jamais la commande ni son résultat (G2)."""
    if event.get('type') == 'status' and event.get('phase') == 'step_start':
        return 'réfléchit'
    if event.get('type') != 'tool_call' or not isinstance(event.get('tool'), str):
        return None
    label = ACTIVITIES.get(event['tool'], "utilise l'outil " + event['tool'][:40])
    if event['tool'] == 'mcp__reprise_experts__reprise_verify':
        label = 'attend les tests lancés par Reprise'
    detail = event['input'].get('description') if isinstance(event.get('input'), dict) else None
    if isinstance(detail, str) and detail.strip() and not request_rules.contains_secret(detail):
        label += ' : ' + ' '.join(detail.split())[:100]
    return label


def _report(line):
    """Avancement d'une ligne JSON ; une ligne illisible ou un affichage en échec ne gêne pas le tour."""
    try:
        event = json.loads(line)
        text = activity(event) if isinstance(event, dict) else None
        if text:
            on_activity(text)
    except Exception:
        pass


def _report_stream(line, on_stream):
    try:
        import delegation_stream
        for kind, text in delegation_stream.parse_jsonl_stream_event(line, 'dsh'):
            on_stream(kind, text)
    except Exception:
        pass


def run(command, cwd, env, prompt, timeout, receipt=None, extra_time=None, on_stream=None):
    """Sortie bornée globalement, délai mural ; le groupe est tué en fin de tour
    (SIGTERM vaut exit 0 chez dsh : seul SIGKILL du groupe est fiable).

    La fin du tour est la sortie de dsh, pas la fermeture de ses tuyaux : un descendant
    peut en hériter et les garder ouverts (#701). Ce que dsh a écrit est alors déjà
    dans les tuyaux ; il est lu sans attendre, puis le groupe est tué.

    `receipt` (dict) reçoit le nombre de processus restés après l'arrêt du groupe (#711).
    `extra_time` () -> secondes à ajouter au délai, relu quand il est atteint : temps des tests confiés à Reprise.
    Au délai, la commande en cours est arrêtée aussi : DSH la lance dans un autre groupe,
    et plus personne n'attend son résultat (décision opérateur 24/12, #711)."""
    with tempfile.TemporaryFile() as source:
        source.write(prompt.encode('utf-8'))
        source.seek(0)
        with subprocess.Popen(command, cwd=cwd, env=env, stdin=source, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, start_new_session=True) as process:
            output, errors, told = bytearray(), bytearray(), 0  # told : octets déjà lus pour l'avancement
            limit = deadline = time.monotonic() + timeout
            watch, cut = None, False
            try:
                if receipt is not None:
                    watch = leftovers.Watch(process.pid)
                with selectors.DefaultSelector() as streams:
                    streams.register(process.stdout, selectors.EVENT_READ, output)
                    streams.register(process.stderr, selectors.EVENT_READ, errors)
                    exited, drained = False, 0
                    while streams.get_map():
                        exited = exited or process.poll() is not None
                        remaining = deadline - time.monotonic()
                        if remaining <= 0 and not exited and extra_time:
                            deadline = limit + extra_time()
                            remaining = deadline - time.monotonic()
                        if remaining <= 0 and not exited:
                            raise TurnTimeout(bytes(output).decode('utf-8', errors='replace'))
                        ready = streams.select(0 if exited else min(remaining, .25))
                        if exited and (not ready or drained >= DRAIN_LIMIT):
                            break
                        for key, _ in ready:
                            chunk = os.read(key.fileobj.fileno(), 65536)
                            if not chunk:
                                streams.unregister(key.fileobj)
                            else:
                                key.data.extend(chunk)
                                if (on_activity or on_stream) and key.data is output and (end := output.rfind(b'\n', told)) >= 0:
                                    for line in output[told:end].split(b'\n'):
                                        if on_activity:
                                            _report(line)
                                        if on_stream:
                                            _report_stream(line, on_stream)
                                    told = end + 1
                                if exited:
                                    drained += len(chunk)
                                elif len(output) + len(errors) > MAX_OUTPUT:
                                    raise OverflowError('dsh output exceeds limit')
                try:
                    code = process.wait(timeout=max(deadline - time.monotonic(), 0))
                except subprocess.TimeoutExpired:
                    raise TurnTimeout(bytes(output).decode('utf-8', errors='replace')) from None
                return code, bytes(output).decode('utf-8', errors='replace'), bytes(errors).decode('utf-8', errors='replace')
            except (TurnTimeout, SystemExit, KeyboardInterrupt):  # délai, ou tour arrêté par l'opérateur (#725)
                cut = True
                raise
            finally:
                try:
                    if watch:
                        watch.stop()
                finally:
                    try:  # Même après une sortie normale. Un descendant qui a ouvert sa session y échappe (#711).
                        os.killpg(process.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
                    process.wait()
                if watch:
                    stopped = watch.stop_current() if cut else 0
                    receipt.update(watch.result() | ({'processes_stopped': stopped} if stopped else {}))


def parse_events(stdout):
    events, invalid = [], 0
    # Pas splitlines() : JSON.stringify laisse U+2028, U+2029 et U+0085 tels quels dans une ligne.
    for line in stdout.split('\n'):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            invalid += 1
            continue
        if isinstance(event, dict):
            events.append(event)
        else:
            invalid += 1
    return events, invalid


def total_usage(events):
    """Somme des usages step_end (seuls les pas complets en portent un)."""
    totals, steps = {}, 0
    for event in events:
        usage = event.get('usage') if event.get('type') == 'status' and event.get('phase') == 'step_end' else None
        if isinstance(usage, dict):
            steps += 1
            for key, value in usage.items():
                if type(value) is int:
                    totals[key] = totals.get(key, 0) + value
    return (totals | {'steps_with_usage': steps}) if steps else None


def cut_short(stdout, requested):
    """Ce qu'un tour coupé laisse d'exploitable : session à poursuivre et textes déjà validés.

    DSH journalise la session au fil du tour : `--session-id` la rouvre après l'arrêt du
    groupe. Sans événement `session` cohérent, rien n'est déclaré repris."""
    events, _ = parse_events(stdout)
    opened = next((e.get('sessionId') for e in events if e.get('type') == 'session'), None)
    kept = {'usage': total_usage(events)}
    if isinstance(opened, str) and SESSION_PATTERN.fullmatch(opened) and requested in (None, opened):
        kept |= {'thread_id': opened, 'resumable': True}
    elif requested:
        kept['thread_id'] = requested
    text = '\n\n'.join(e['text'] for e in events
                       if e.get('type') == 'text' and isinstance(e.get('text'), str) and e['text'].strip())
    if text:
        kept['partial_response'] = text[-MAX_PARTIAL_CHARS:]
        if len(text) > MAX_PARTIAL_CHARS:
            kept['partial_truncated'] = True
    return kept


CREDIT_REASON = ('%s refused the turn: no API credit left (402). Check the plan or key on the provider account; '
                 'Reprise buys nothing and does not retry.')


def outcome(code, events, invalid, requested, stderr):
    session = next((e for e in events if e.get('type') == 'session'), None)
    final = next((e for e in reversed(events) if e.get('type') == 'final'), None)
    error = next((e for e in events if e.get('type') == 'error'), None)
    opened = session.get('sessionId') if isinstance(session, dict) else None
    valid_opened = isinstance(opened, str) and bool(SESSION_PATTERN.fullmatch(opened))
    receipt = {'exit_code': code, 'usage': total_usage(events), 'invalid_lines': invalid,
               'session_cwd': session.get('cwd') if isinstance(session, dict) else None}
    if valid_opened:
        receipt['thread_id'] = opened
    if final is None:
        message = error.get('message') if isinstance(error, dict) else None
        detail = str(message)[:1000] if message else (stderr or '')[-STDERR_TAIL:]
        return receipt | {'status': 'failed', 'error': detail,
                          'reason': 'dsh ended without a final event (error outside a turn); no automatic retry.'}
    reason = final.get('reason') if isinstance(final.get('reason'), dict) else {}
    kind = reason.get('kind')
    receipt['final_reason'] = kind
    if (not valid_opened or final.get('sessionId') != opened
            or (requested is not None and opened != requested)):
        return receipt | {'status': 'needs_review', 'reason': 'Session identity mismatch between session, final and request.'}
    text = final.get('text') if isinstance(final.get('text'), str) else ''
    if code == 0 and kind == 'completed':
        if not text.strip():
            return receipt | {'status': 'needs_review', 'reason': 'Completed turn without an answer.'}
        return receipt | {'status': 'finished', 'resumable': True, 'response': text}
    failure = reason.get('error') if isinstance(reason.get('error'), dict) else {}
    message = ' '.join(str(failure.get(k) or '') for k in ('code', 'message')).strip()
    lowered = f"{message}\n{stderr or ''}".lower()
    receipt['error'] = message[:1000] or (stderr or '')[-STDERR_TAIL:]
    if kind == 'error' and CREDIT_CODE.search(message) and CREDIT_CAUSE.search(message):
        return receipt | {'status': 'quota_blocked', 'credit_exhausted': True, 'reason': CREDIT_REASON % 'The provider'}
    if kind == 'error' and ('429' in lowered or 'rate limit' in lowered or 'quota' in lowered
                            or 'usage limit' in lowered):
        return receipt | {'status': 'quota_blocked', 'reason': 'Provider limit reported by dsh; no automatic retry.'}
    return receipt | {'status': 'failed' if kind in ('error', 'aborted') else 'needs_review',
                      'reason': 'dsh turn ended %s (exit %s); no automatic retry.' % (kind or 'without terminal reason', code)}


def review(program, root, question, *, route, profile, state, thread_id=None, paths=None, timeout=DEFAULT_TIMEOUT,
           call_chain=None, evidence='', tools=None, on_stream=None, workdir=None):
    """Un tour headless en lecture seule ; reçu {status, thread_id, response, usage, route, billing, overlay_digest}.
    tools : ce que le demandeur transmet (dsh_tools.grant) ; None = tests du projet seulement."""
    root = Path(root).resolve(strict=True)
    run_cwd = Path(workdir).resolve(strict=True) if workdir is not None else root
    if not root.is_dir() or not run_cwd.is_dir() or not isinstance(question, str) or not question.strip() or len(question) > QUESTION_MAX_CHARS:
        raise ValueError('Project directory and bounded question required')
    provider, model, effort = validate_route(route)
    validate_profile(profile)
    if thread_id is not None and (not isinstance(thread_id, str) or not SESSION_PATTERN.fullmatch(thread_id)):
        raise ValueError('Invalid dsh session identity')
    served = {'provider': provider, 'model': model} | ({'effort': effort} if effort else {})
    # #310 : classe déclarée de la route (source unique backend_registry.ROUTE_BILLING).
    billing = backend_registry.route_billing('dsh', provider, model)
    result = {'status': 'needs_review', 'backend': 'dsh', 'resumable': False, 'project_root': str(root),
              'route': served, 'profile': profile, 'billing': billing, 'billing_class': billing,
              'quota_remaining': None, 'automatic_fallback': False,
              'permission_mode': 'workspace-write', 'approval_policy': 'never',
              'web_tools': 'enabled by the profile (not disabled by Reprise)',
              # Le flux --json ne nomme ni fournisseur ni modèle : la route est
              # celle de l'overlay, non confirmée par une observation.
              'effective_model_verified': False}
    refused = preflight(program, profile)
    if refused:
        return result | refused
    prompt = question + evidence + claude_expert.context(root, paths)
    try:
        checkpoint = (provider, model) in COMPACTION_ROUTES and checkpoint_ready(profile)
        env = child_environment(call_chain=call_chain)
        verify = verify_declared(state, root)
        connectors = dsh_tools.connectors(tools, root, state, env['REPRISE_CALL_CHAIN'], profile,
                                          home=dsh_home(), verify=verify)
        path, digest = write_overlay(state, provider, model, effort, checkpoint, connectors=connectors)
        ignored = ignored_entries(program, profile, path, env)
        if ignored:
            result['configuration_warnings'] = configuration_warnings(ignored, path)
            if any(Path(source) == path and entry in PTC_ROWS for source, entry in ignored):
                # Un nom de PTC a changé : outils classiques plutôt qu'un tour sans outil.
                path, digest = write_overlay(state, provider, model, effort, checkpoint, ptc=False,
                                             connectors=connectors)
                result['configuration_warnings'].append('Mode PTC non demandé pour ce tour.')
        result['overlay_digest'] = digest
        command = [program, '--profile', profile, '--patch', str(path), '--json',
                   '--permission-mode', 'workspace-write', '--approval-policy', 'never',
                   *(['--session-id', thread_id] if thread_id else []), '-']
        started = time.time()

        def extra_time():
            import reprise_verify
            waited = min(reprise_verify.turn_wait_seconds(state, started), MAX_VERIFY_WAIT)
            if waited:
                result['verify_wait_seconds'] = round(waited)
            return waited
        extra_run = {'on_stream': on_stream} if on_stream is not None else {}
        code, stdout, stderr = run(command, run_cwd, env, prompt, timeout,
                                   receipt=result, extra_time=extra_time if verify else None, **extra_run)
        events, invalid = parse_events(stdout)
        ended = outcome(code, events, invalid, thread_id, stderr)
        if workdir is not None and run_cwd != root:
            ended['resumable'] = False
        if ended.get('credit_exhausted'):
            ended['reason'] = CREDIT_REASON % ('Provider ' + provider)
        return result | ended
    except TurnTimeout as error:
        kept = cut_short(error.stdout, thread_id)
        if workdir is not None and run_cwd != root:
            kept['resumable'] = False
        advice = (' Session kept: continue with reprise_followup and this thread_id.'
                  if kept.get('resumable') else '')
        command = ' Running command stopped too.' if result.get('processes_stopped') else ''
        return result | kept | {'status': 'timed_out', 'reason':
                                'Deadline reached (%g s); process group killed.%s Usage may be consumed; '
                                'no automatic retry.%s' % (timeout, command, advice)}
    except OverflowError:
        return result | {'reason': 'dsh output exceeds the bounded limit; process group killed.'}
    except (OSError, UnicodeError, ValueError) as error:
        return result | {'status': 'engine_unavailable', 'reason': 'dsh unavailable or output invalid: %s' % type(error).__name__}
