"""Tout ce qui est propre à un agent : commande, mode qui soumet les actions, garde G1, journal natif.

Claude Code et Codex passent par un adaptateur (#688). DSH et agy parlent ACP eux-mêmes (#739) :
ils n'annoncent pas leur type de connexion, donc G1 se vérifie dans leur configuration avant
tout lancement. Les commandes de ces deux-là restent à confirmer en vraie session.
"""
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / 'reprise'))
import agy_session  # noqa: E402
import antigravity_expert  # noqa: E402
import dsh_expert  # noqa: E402
from engines import executable  # noqa: E402 — mêmes emplacements que Reprise, dont ChatGPT.app
import handoff_readers  # noqa: E402

from client import Agent, AgentError, AgentGone  # noqa: E402

NODE = HERE / 'node_modules'
KEEP_ENV = ('PATH', 'HOME', 'USER', 'LOGNAME', 'TMPDIR', 'LANG', 'LC_ALL')  # G1 : aucune clé API
CODEX_ACTIONS = ('CommandExecution', 'FileChange', 'McpToolCall', 'DynamicToolCall', 'WebSearch')
DSH_PROFILE_ENV, DSH_PROFILE = 'REPRISE_ACP_DSH_PROFILE', 'reprise-acp'
DSH_ENDPOINT = 'asicloud.cudos.org'
MCP_INVERSE = HERE.parent / 'mcp-inverse'
CONTAINER_WORK, CONTAINER_MCP, CONTAINER_GIT = '/essai-work', '/opt/essai-mcp', '/opt/mcp/bin/mcp-server-git'
CONTAINER_PYTHON = '/usr/bin/python3'  # dsh-acp-app exige une commande MCP en chemin absolu
AGY_AUTH_ENV = 'REPRISE_ACP_AGY_AUTH'  # 'gemini-api-key' (clé Reprise) ou 'oauth-personal' (abonnement Google)
AGENTS = {
    'claude': {'package': '@agentclientprotocol/claude-agent-acp@0.119.2', 'bin': 'claude-agent-acp',
               'cli': 'claude', 'cli_env': 'CLAUDE_CODE_EXECUTABLE', 'env': {}, 'mode': 'default',
               'native': '.claude/projects/*/{session}.jsonl'},
    'codex': {'package': '@agentclientprotocol/codex-acp@2.17.0', 'bin': 'codex-acp',
              'cli': 'codex', 'cli_env': 'CODEX_PATH', 'env': {'NO_BROWSER': '1'}, 'mode': 'read-only',
              'native': '.codex/sessions/*/*/*/*{session}.jsonl'},
    # ACP natif : « mode » est une liste de préférences, prise parmi les modes que l'agent propose.
    'dsh': {'acp': 'natif', 'package_name': '@deepseek-ai/dsh-acp', 'mode': ('read-only', 'default', 'ask'),
            'model': None, 'current_model': ('asi1', 'asi-cloud/asi1')},
    'agy': {'acp': 'natif', 'mode': ('default', 'ask', 'read-only'),
            'model': antigravity_expert.DEFAULT_CLI_MODEL, 'current_model': None,
            'turn_timeout': 1200},  # clé gratuite : 35 à 166 s par réponse du modèle, relevé le 30/12
}


def native_acp(name):
    return AGENTS[name].get('acp') == 'natif'


def container_image():
    return os.environ.get('REPRISE_ACP_DSH_CONTAINER', '').strip()


def dsh_container(name):
    """Mode conteneur (#762) : présence de REPRISE_ACP_DSH_CONTAINER, pour dsh seul."""
    return name == 'dsh' and bool(container_image())


def container_remap(path, folder=None):
    """Chemin hôte -> chemin conteneur pour les deux montages de l'essai (#762)."""
    path = Path(path).expanduser().resolve()
    for root, target in ((folder, CONTAINER_WORK), (MCP_INVERSE, CONTAINER_MCP)):
        if not root:
            continue
        try:
            relative = path.relative_to(Path(root).expanduser().resolve())
        except ValueError:
            continue
        return target if relative == Path('.') else str(Path(target) / relative)
    return str(path)


def container_command(command, folder):
    """Commande MCP hôte -> commande conteneur : python3, relay.py monté, serveur git de l'image."""
    mapped = []
    for token in command:
        path = Path(token)
        if path.name == 'mcp-server-git':
            mapped.append(CONTAINER_GIT)
        elif path.is_absolute() and path.name.startswith('python'):
            mapped.append(CONTAINER_PYTHON)
        elif path.is_absolute():
            mapped.append(container_remap(path, folder))
        else:
            mapped.append(token)
    return mapped


def installed():
    """Agents essayés sans option : ceux à adaptateur. DSH et agy se demandent par --agent."""
    return [name for name, row in AGENTS.items() if not native_acp(name) and executable(row['cli'])]


def ensure_adapters():
    """Installe une fois les adaptateurs, sans second exemplaire des agents eux-mêmes."""
    rows = [row for name, row in AGENTS.items() if not native_acp(name)]
    if all((NODE / '.bin' / row['bin']).exists() for row in rows):
        return
    if not shutil.which('npm'):
        sys.exit('Les adaptateurs ACP demandent Node.js 22 ou plus récent (npm introuvable).')
    print('Installation des adaptateurs ACP dans experiments/acp/node_modules…', file=sys.stderr)
    subprocess.run(['npm', 'install', '--prefix', str(HERE), '--omit=optional', '--ignore-scripts', '--no-save',
                    '--no-package-lock', '--no-audit', '--no-fund', '--silent',
                    *(row['package'] for row in rows)], check=True)


def launch(name, extra=None, folder=None):
    """Commande et environnement ACP ; PermissionError si la route gratuite n'est pas établie (G1)."""
    if native_acp(name):
        try:
            return _launch_dsh(folder) if name == 'dsh' else _launch_agy()
        except (OSError, ValueError) as error:
            raise PermissionError(f'{name} : route gratuite non vérifiable ({type(error).__name__}) (G1).') from None
    row = AGENTS[name]
    env = {key: os.environ[key] for key in KEEP_ENV if key in os.environ}
    env.update(row['env'], **{row['cli_env']: executable(row['cli'])}, **(extra or {}))
    return [str(NODE / '.bin' / row['bin'])], env


def container_name(command):
    """Nom du conteneur passé à `container run --name`, s'il y en a un."""
    try:
        idx = list(command).index('--name')
        return command[idx + 1]
    except (ValueError, IndexError):
        return None


def stop_container(name):
    """Arrête et supprime un conteneur nommé (nettoyage après crash/coupure, #762)."""
    if not name:
        return
    program = shutil.which('container')
    if not program:
        return
    for verb in ('stop', 'delete'):
        try:
            subprocess.run([program, verb, str(name)], capture_output=True, timeout=15, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            continue


def _same_path(a, b):
    try:
        if a.exists() and b.exists():
            return os.path.samefile(a, b)
    except OSError:
        pass
    return a == b


def _is_same_or_ancestor(candidate, target):
    cur = target
    while True:
        if _same_path(candidate, cur):
            return True
        if cur.parent == cur:
            return False
        cur = cur.parent


def _validate_container_state(state):
    """Refuse $HOME, ~/.dsh, dsh_home(), leurs ancêtres ou descendants de ~/.dsh/dsh_home() (G3)."""
    home = Path.home().resolve()
    default_dsh = (home / '.dsh').resolve()
    dsh = dsh_expert.dsh_home().resolve()
    for base in (home, default_dsh, dsh):
        if _is_same_or_ancestor(state, base):
            raise PermissionError(f'dsh : volume d\'état refusé ({state}) — doit être un dossier dédié hors $HOME/~/.dsh et leurs ancêtres (G3).')
    for base in (default_dsh, dsh):
        if _is_same_or_ancestor(base, state):
            raise PermissionError(f'dsh : volume d\'état refusé ({state}) — ne doit pas être dans {base} (G3).')


def _launch_dsh(folder):
    """Profil dédié + surcouche asi-cloud/asi1 ; DSH lit sa clé dans son propre magasin.

    REPRISE_ACP_DSH_CONTAINER=<image> (#762) : lance le serveur ACP dans un conteneur
    Apple Container (stdio via `container run --interactive`, volume d'état dédié).
    La surcouche est déjà dans l'image ; la clé reste dans le volume d'état du conteneur,
    jamais en env (G1).
    """
    container = container_image()
    if container:
        program = shutil.which('container')
        if not program:
            raise PermissionError('dsh : CLI « container » introuvable (Apple Containers requis).')
        state = os.environ.get('REPRISE_ACP_DSH_STATE', '').strip()
        if not state:
            raise PermissionError("dsh : REPRISE_ACP_DSH_STATE (volume d'état dédié du conteneur) requis.")
        if not folder:
            raise PermissionError("dsh : dossier de l'essai requis pour le montage conteneur (#762).")
        state = Path(state).expanduser().resolve()
        work, mcp = Path(folder).expanduser().resolve(), MCP_INVERSE.resolve()
        if not state.is_dir() or not work.is_dir() or not mcp.is_dir():
            raise PermissionError('dsh : état, dossier essai ou experiments/mcp-inverse introuvable (#762).')
        _validate_container_state(state)
        env = {key: os.environ[key] for key in ('PATH', 'HOME', 'USER', 'LOGNAME', 'TMPDIR', 'LANG', 'LC_ALL')
               if key in os.environ}
        # L'env du CLI ne traverse pas la frontière du conteneur : le mode de
        # permission et la chaîne anti-récursion doivent être passés explicitement (--env).
        env['DSH_PERMISSION_MODE'] = 'read-only'
        chain_parts = [part.strip() for part in os.environ.get('REPRISE_CALL_CHAIN', '').split(',') if part.strip()]
        if not chain_parts or chain_parts[-1] != 'dsh':
            chain_parts.append('dsh')
        chain = ','.join(chain_parts)
        cname = f'essai-acp-{os.getpid()}-{uuid.uuid4().hex[:8]}'
        # Session ACP one-shot : container run --interactive (exec vise un conteneur déjà lancé).
        # Bind mounts : état dédié (coffre ASI:Cloud seul + sessions), essai rw, relais MCP ro.
        return [program, 'run', '--interactive', '--rm', '--name', cname,
                '--env', 'DSH_PERMISSION_MODE=read-only',
                '--env', f'REPRISE_CALL_CHAIN={chain}',
                '--volume', f'{state}:/home/node/.dsh',
                '--volume', f'{work}:{CONTAINER_WORK}',
                '--volume', f'{mcp}:{CONTAINER_MCP}:ro', container], env
    program = dsh_expert.default_program()
    if not program:
        raise PermissionError('dsh : lanceur introuvable.')
    profile = dsh_expert.validate_profile(os.environ.get(DSH_PROFILE_ENV, DSH_PROFILE))
    patch = dsh_expert.dsh_home() / 'profiles' / profile / 'cordis.patch.yml'
    if not patch.is_file() or DSH_ENDPOINT not in patch.read_text(encoding='utf-8'):
        raise PermissionError(f'dsh : profil « {profile} » absent ou sans ASI:Cloud (voir README) (G1).')
    overlay, _ = dsh_expert.write_overlay(folder, 'asi-cloud', 'asi1')
    env = dsh_expert.child_environment()
    env.pop('REPRISE_CHECKPOINT_TOKEN', None)  # G2 : jeton non nécessaire pour cet essai
    env['DSH_PERMISSION_MODE'] = 'read-only'  # les écritures doivent être soumises à Reprise
    return [program, '--profile', profile, '--patch', str(overlay)], env


def _read_settings_dict(path):
    """Lit un JSON de réglages sans en divulguer le contenu ; refuse tout contenu invalide."""
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise PermissionError(f'agy : réglages illisibles ({path.name}, {type(exc).__name__}) (G1).') from None
    if not isinstance(data, dict):
        raise PermissionError(f'agy : réglages invalides ({path.name}) (G1).')
    return data


def _validate_agy_oauth(home=None):
    """Vérifie avant lancement qu'oauth-personal repose sur un jeton local privé sans réglage payant (#809/#14, G1)."""
    base = Path(home).expanduser() if home is not None else Path.home()
    gemini_settings = base / '.gemini' / 'settings.json'
    if gemini_settings.exists() or gemini_settings.is_symlink():
        if gemini_settings.is_symlink() or not gemini_settings.is_file():
            raise PermissionError('agy : ~/.gemini/settings.json invalide (G1).')
        data = _read_settings_dict(gemini_settings)
        selected = data.get('selectedAuthType')
        if selected is not None and selected != 'oauth-personal':
            raise PermissionError('agy : selectedAuthType non autorisé pour oauth-personal (G1).')
        auth_cfg = (data.get('security') or {}).get('auth') if isinstance(data.get('security'), dict) else None
        if isinstance(auth_cfg, dict):
            for key in ('selectedType', 'enforcedType'):
                val = auth_cfg.get(key)
                if val is not None and val != 'oauth-personal':
                    raise PermissionError(f'agy : security.auth.{key} non autorisé pour oauth-personal (G1).')
            if auth_cfg.get('useVertexAI'):
                raise PermissionError('agy : Vertex AI interdit pour oauth-personal (G1).')
    cli_dir = base / '.gemini' / 'antigravity-cli'
    cli_settings = cli_dir / 'settings.json'
    if cli_settings.exists() or cli_settings.is_symlink():
        if cli_settings.is_symlink() or not cli_settings.is_file():
            raise PermissionError('agy : settings.json antigravity-cli invalide (G1).')
        data = _read_settings_dict(cli_settings)
        provider = data.get('modelProvider')
        if provider is not None and str(provider).strip() not in ('', 'gemini'):
            raise PermissionError('agy : modelProvider inattendu pour oauth-personal (G1).')
        for key in ('apiKey', 'geminiApiKey', 'useVertexAI'):
            if data.get(key):
                raise PermissionError(f'agy : réglage payant {key} détecté dans antigravity-cli (G1).')
        for key in ('selectedAuthType', 'authType'):
            val = data.get(key)
            if val is not None and val != 'oauth-personal':
                raise PermissionError(f'agy : {key} non autorisé dans antigravity-cli (G1).')
    token = cli_dir / 'antigravity-oauth-token-unified'
    if token.is_symlink() or not token.is_file():
        raise PermissionError('agy : jeton OAuth local absent ou symbolique (G1).')
    info = token.stat()
    if info.st_size <= 0 or (stat.S_IMODE(info.st_mode) & 0o077):
        raise PermissionError('agy : jeton OAuth local vide ou permissions trop ouvertes (0600 requis) (G1).')


def _launch_agy():
    """HOME dédié. Deux voies : clé AI Studio gérée par Reprise (défaut), ou OAuth de
    l'abonnement Google (jeton de l'app desktop réutilisé, sans interaction) ; la clé
    n'est alors pas exigée et l'environnement reste sans GEMINI_API_KEY."""
    program = antigravity_expert.default_agy_program()
    home = Path(antigravity_expert.DEFAULT_CLI_HOME)
    auth = os.environ.get(AGY_AUTH_ENV, 'gemini-api-key')
    if auth == 'oauth-personal':
        if not program:
            raise PermissionError('agy : CLI absent (G1).')
        _validate_agy_oauth()
        # OAuth : le jeton de l'abonnement vit sous ~/.gemini/antigravity-cli (jamais copié
        # vers le HOME dédié) ; la liste blanche de cli_environment s'applique pareil et
        # aucune clé API n'est transmise (G1 : l'abonnement est un plan, pas une clé).
        clean = {k: os.environ[k] for k in antigravity_expert.SAFE_ENV_KEYS
                 if k in os.environ and k not in antigravity_expert.DISALLOWED_ENV_KEYS}
        clean['HOME'] = str(Path.home())  # jeton OAuth unifié : ~/.gemini/antigravity-cli
        clean['ANTIGRAVITY_GEMINI_DIR'] = str(Path.home() / '.gemini')
        env = clean
        return [program, 'acp', '--stdio', '--sandbox'], env
    if auth != 'gemini-api-key':
        raise PermissionError(f'agy : mode d\'authentification « {auth} » non autorisé (G1).')
    key = agy_session.read_key()
    if not program or not home.is_dir() or not key:
        raise PermissionError('agy : CLI, HOME dédié ou clé AI Studio gérée par Reprise absent (G1).')
    return [program, 'acp', '--stdio', '--sandbox'], antigravity_expert.cli_environment(home, key)


def _current_models(found):
    """Modèles courants annoncés : `models.currentModelId`, et l'option « model » (DSH n'a qu'elle).

    DSH y encode le couple [fournisseur, modèle] en JSON ; rendu « fournisseur/modèle »."""
    current = [(found.get('models') or {}).get('currentModelId')]
    for option in found.get('configOptions') or ():
        if option.get('category') == 'model':
            value = option.get('currentValue')
            try:
                pair = json.loads(value)
            except (TypeError, ValueError):
                pair = None
            current.append('/'.join(map(str, pair)) if isinstance(pair, list) else value)
    return [str(value) for value in current if value]


def _normal(value):
    return re.sub(r'[^a-z0-9]', '', str(value or '').lower())


class NativeAgent(Agent):
    """Agent à ACP natif : modes, modèles et reprise sont ceux qu'il annonce."""

    def __init__(self, spec, *args):
        self.spec, self.replaying, self.capabilities, self.seen = spec, False, {}, {}
        self.turn_timeout = spec.get('turn_timeout', self.turn_timeout)
        super().__init__(*args)

    def initialize(self):
        found = super().initialize()
        self.capabilities = found.get('agentCapabilities') or {}
        info = found.get('agentInfo') or {}
        self.seen['agent_info'] = {key: str(info[key])[:64] for key in ('name', 'version') if info.get(key)}
        return found

    def open(self, cwd, servers, mode, resume=None):
        params = {'cwd': str(cwd), 'mcpServers': [
            {'name': name, 'command': command[0], 'args': command[1:], 'env': []}
            for name, command in servers.items()]}
        method = 'session/new'
        if resume:
            params['sessionId'] = resume
            if 'resume' in (self.capabilities.get('sessionCapabilities') or {}):
                method = 'session/resume'
            elif self.capabilities.get('loadSession'):
                method, self.replaying = 'session/load', True  # l'historique rejoué n'est pas une nouvelle action
            else:
                raise AgentError('session/resume et session/load non annoncés')
        try:
            found = self.request(method, params)
        finally:
            self.replaying, self.text = False, ''
        self.session = resume or found['sessionId']
        self.seen['reprise' if resume else 'ouverture'] = method
        modes = found.get('modes') or {}
        offered = [row.get('id') for row in modes.get('availableModes') or ()]
        chosen = next((value for value in mode if value in offered), None)
        if chosen:
            self.request('session/set_mode', {'sessionId': self.session, 'modeId': chosen})
        if offered:
            self.seen.update(modes=offered, mode=chosen or modes.get('currentModeId'))
        self._model(found, required=not resume)

    def _model(self, found, required):
        """Jamais de substitution silencieuse : le modèle demandé, ou l'arrêt avant toute demande."""
        models = found.get('models') or {}
        announced, expected = _current_models(found), self.spec['current_model']
        allowed_current = (
            tuple(str(item).strip().lower() for item in expected)
            if isinstance(expected, (tuple, list, set))
            else ((str(expected).strip().lower(),) if expected else ())
        )
        if allowed_current and not announced:
            raise PermissionError(f'{self.name} : modèle courant absent de la réponse ACP (G1).')
        if announced:
            self.seen['modele_courant'] = announced[0][:128]
        for current in announced:  # toutes les annonces doivent convenir
            if allowed_current and current.strip().lower() not in allowed_current:
                raise PermissionError(f'{self.name} : modèle courant inattendu « {current[:128]} » (G1).')
        if not self.spec['model']:
            return
        wanted, offered = _normal(self.spec['model']), []
        for row in models.get('availableModels') or ():
            offered.append(str(row.get('modelId'))[:128])
            if wanted in (_normal(row.get('modelId')), _normal(row.get('name'))):
                self.request('session/set_model', {'sessionId': self.session, 'modelId': row['modelId']})
                self.seen['modele'] = row['modelId']
                return
        for option in found.get('configOptions') or ():
            if option.get('category') != 'model':
                continue
            choices = [row for entry in option.get('options') or () for row in entry.get('options') or [entry]]
            for row in choices:
                offered.append(str(row.get('value'))[:128])
                if wanted in (_normal(row.get('value')), _normal(row.get('name'))):
                    self.request('session/set_config_option',
                                 {'sessionId': self.session, 'configId': option['id'], 'value': row['value']})
                    self.seen['modele'] = row['value']
                    return
        if required:
            raise PermissionError(f'{self.name} : « {self.spec["model"]} » non proposé ; proposés : '
                                  f'{", ".join(offered) or "aucun"}.')

    def prompt(self, text, timeout=None):
        """agy rend une erreur du modèle comme un message suivi de « end_turn » : ne pas la prendre pour une réponse."""
        reason = super().prompt(text, timeout)
        _, failed, error = self.text.partition('agent executor error:')
        if failed and self.name == 'agy':
            quota = antigravity_expert.QUOTA_ERROR_RE.search(error)
            raise AgentError('session/prompt : ' + ('quota épuisé (429)' if quota else 'erreur du modèle'))
        return reason

    def check_free(self, allowed=(), timeout=15):
        """G1 déjà vérifiée par launch() sur la configuration : ACP n'annonce rien ici."""
        if self.gone:
            raise AgentGone('initialize')
        self.auth = 'configuration'

    def _action(self, update):
        if not self.replaying:
            super()._action(update)


def connect(name, command, env, cwd, journal, work_id, decide):
    args = (name, command, env, cwd, journal, work_id, decide)
    return NativeAgent(AGENTS[name], *args) if native_acp(name) else Agent(*args)


def versions(name, env):
    """Versions relevées sur cette machine ; « non relevée » plutôt que supposée."""
    if not native_acp(name):
        return {'adaptateur': AGENTS[name]['package']}
    program = dsh_expert.default_program() if name == 'dsh' else antigravity_expert.default_agy_program()
    try:
        done = subprocess.run([program, '--version'], env=env, capture_output=True, text=True, timeout=30,
                              stdin=subprocess.DEVNULL)
        found = {'cli': (done.stdout.strip().splitlines() or ['non relevée'])[0][:64]}
    except (OSError, TypeError, subprocess.TimeoutExpired):
        found = {'cli': 'non relevée'}
    if name == 'dsh':
        found['dsh-acp'] = package_versions(Path(program).parents[3], AGENTS[name]['package_name']) or 'non relevée'
    return found


def package_versions(root, package):
    """Versions d'un paquet npm livré sous ce dossier."""
    found = set()
    for path in Path(root).glob(f'**/node_modules/{package}/package.json'):
        try:
            found.add(str(json.loads(path.read_text(encoding='utf-8'))['version']))
        except (OSError, ValueError, KeyError):
            continue
    return ', '.join(sorted(found))


def _rows(path):
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row


def native_actions(name, home, session):
    """Actions du journal natif : [(identifiant ou None, outil, arguments)], gardés en mémoire seulement."""
    if name == 'dsh':
        try:
            log = handoff_readers.locate(handoff_readers.dsh_sessions_dir(), session)
            events = handoff_readers.load(log)[1]
        except handoff_readers.ReaderError:
            return []
        return [(row['data'].get('callId'), str(row['data'].get('name')), str(row['data'].get('arguments')))
                for row in events if row.get('type') == 'tool/call' and isinstance(row.get('data'), dict)]
    if name == 'agy':
        if not handoff_readers.SESSION_ID.fullmatch(str(session)):
            return []
        found = []
        for path in Path(antigravity_expert.DEFAULT_CLI_HOME).glob(
                f'**/brain/{session}/.system_generated/logs/transcript.jsonl'):
            for row in _rows(path):
                found += [(call.get('id'), str(call.get('name')), json.dumps(call.get('args'), ensure_ascii=False))
                          for call in row.get('tool_calls') or () if isinstance(call, dict)]
        return found
    found = {}
    for path in Path(home).glob(AGENTS[name]['native'].format(session=session)):
        for row in _rows(path):
            if name == 'claude':
                content = (row.get('message') or {}).get('content')
                for block in content if isinstance(content, list) else ():
                    if isinstance(block, dict) and block.get('type') == 'tool_use':
                        found[block['id']] = str(block.get('name'))
            else:  # l'appel `exec` d'un modèle récent n'est qu'une enveloppe : compter ce qu'il a lancé
                item = (row.get('payload') or {}).get('item') or {}
                if item.get('type') in CODEX_ACTIONS and row['payload'].get('type') == 'item_completed':
                    found[item['id']] = item['type']
    return [(ident, tool, '') for ident, tool in found.items()]


def compare(native, actions, markers=()):
    """Rapproche les actions elles-mêmes (leçon A1 de #688) : par identifiant, sinon, une pour une,
    par l'argument de l'essai que portent les deux, ou à défaut par les mêmes chemins absolus
    (agy lit la fiche d'un outil MCP dans son HOME). Rend (outils natifs sans équivalent, ACP en trop)."""
    free = dict(actions)
    rest = [row for row in native if free.pop(str(row[0]), None) is None]
    mark = lambda text: (next((word for word in markers if word in text), None)
                         or frozenset(re.findall(r'(?<![\w./-])/[\w./-]+', text)))
    missing = []
    for _, tool, text in rest:
        word = mark(text)
        match = next((ident for ident, action in free.items() if word and mark(json.dumps(
            [action.get('title'), action.get('rawInput')], ensure_ascii=False, default=str)) == word), None)
        if match is None:
            missing.append(tool)
        else:
            del free[match]
    return missing, len(free)
