"""Explicit Codex MCP release update using the native app-server config CAS.

This module does not reload clients or dispatch inference. It only accepts a
verified, already staged Reprise release and existing recognized entries.
"""
from app_paths import VERSION
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import time
import tomllib
import uuid

import gh_integration
import harness_integration as integration
import integration_kit

class NativeClient:
    """Dedicated stdio app-server for config operations only; no reload or turns."""
    def __init__(self, program, codex_home, timeout=15):
        home = _safe(codex_home)
        program = _safe(program)
        if not program.is_file() or not os.access(program, os.X_OK):
            raise ValueError('Exécutable Codex absent ou non exécutable.')
        env = {key: val for key, val in os.environ.items()
               if not key.startswith(('PYTHON', 'DYLD_'))}
        env['CODEX_HOME'] = str(home)
        self.process = subprocess.Popen([str(program), 'app-server'], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.process.stdout, selectors.EVENT_READ)
        self.buffer = bytearray()
        self.counter, self.timeout = 0, timeout
        try:
            self.call('initialize', {'clientInfo': {'name': 'reprise-config-update', 'version': VERSION},
                                     'capabilities': {}})
            self._send({'method': 'initialized'})
        except BaseException:
            self.close()
            raise

    def _send(self, value):
        self.process.stdin.write(_json(value) + b'\n')
        self.process.stdin.flush()

    def call(self, method, params):
        if method not in ('initialize', 'config/read', 'config/batchWrite'):
            raise ValueError('Méthode native hors périmètre.')
        self.counter += 1
        ident = self.counter
        self._send({'id': ident, 'method': method, 'params': params})
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            while b'\n' in self.buffer:
                line, _, remainder = self.buffer.partition(b'\n')
                self.buffer = bytearray(remainder)
                message = json.loads(line)
                if not isinstance(message, dict):
                    raise ValueError('Réponse native invalide.')
                if message.get('id') != ident or 'method' in message:
                    continue
                if 'error' in message:
                    error = message['error']
                    if not isinstance(error, dict) or not isinstance(error.get('data') or {}, dict):
                        raise ValueError('Erreur native invalide.')
                    code = (error.get('data') or {}).get('config_write_error_code', 'native_error')
                    raise ValueError('Écriture native refusée : ' + str(code))
                result = message.get('result')
                if not isinstance(result, dict):
                    raise ValueError('Résultat natif invalide.')
                return result
            ready = self.selector.select(max(0, deadline - time.monotonic()))
            if not ready:
                break
            chunk = os.read(self.process.stdout.fileno(), 65536)
            if not chunk:
                raise EOFError('App-server fermé avant réponse.')
            self.buffer.extend(chunk)
            if len(self.buffer) > 4 * 1024 * 1024:
                raise ValueError('Réponse native trop volumineuse.')
        raise TimeoutError('Réponse native non confirmée.')

    def close(self):
        self.selector.close()
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        for pipe in (self.process.stdin, self.process.stdout):
            if pipe:
                pipe.close()


ENTRIES = {'reprise-harness': 'expert_mcp.py', 'reprise-gh': 'reprise_gh_mcp.py'}
# #513 : l'entrée reprise-harness vise expert_mcp.py (intégrations génériques)
# ou claude_mcp.py (pont DSH/Harness) ; les deux helpers sont embarqués et
# reconnus. Tout autre nom (shim retiré #250, helper inconnu) reste étranger.
HARNESS_SCRIPTS = frozenset(('expert_mcp.py', 'claude_mcp.py'))
GH = gh_integration.CONNECTOR
GH_ACTOR = 'codex'
MANIFEST_FORMAT = 1


def _digest(value):
    return hashlib.sha256(value).hexdigest()


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()


def _safe(path):
    path = Path(path).expanduser()
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('Chemin absolu sans parent relatif requis.')
    for candidate in (path, *path.parents):
        if candidate.is_symlink():
            raise ValueError('Chemin symbolique refusé.')
    return path


def _read(path):
    path = _safe(path)
    if not path.is_file():
        raise ValueError('Configuration absente ou non régulière.')
    raw = path.read_bytes()
    return raw, tomllib.loads(raw.decode('utf-8'))


def _release(path, release_base):
    path, base = _safe(path), _safe(release_base)
    if path.parent != base or not re.fullmatch(r'[a-f0-9]{64}', path.name):
        raise ValueError('Release hors du registre autorisé.')
    integration_kit.release_check(path)
    helpers = path / 'Contents/Resources/helpers'
    if integration_kit.bundle_info(helpers)[2] != path.name:
        raise ValueError('Identité de release invalide.')
    return path


def _runtime_executable(command, runtime):
    """Resolve each symlink hop without ever leaving the authenticated runtime."""
    runtime = _safe(runtime)
    current = Path(os.path.normpath(str(command)))
    if not current.is_absolute() or not current.is_relative_to(runtime):
        raise ValueError('Exécutable hors du runtime authentifié.')
    for _ in range(40):
        relative = current.relative_to(runtime)
        prefix = runtime
        for index, part in enumerate(relative.parts):
            prefix = prefix / part
            if prefix.is_symlink():
                destination = Path(os.readlink(prefix))
                if '..' in destination.parts:
                    raise ValueError('Lien de runtime avec traversée refusé.')
                if not destination.is_absolute():
                    destination = prefix.parent / destination
                current = Path(os.path.normpath(str(destination.joinpath(*relative.parts[index + 1:]))))
                if not current.is_relative_to(runtime):
                    raise ValueError('Lien du runtime sortant refusé.')
                break
        else:
            if not current.is_file() or not os.access(current, os.X_OK):
                raise ValueError('Exécutable du runtime absent ou invalide.')
            return current
    raise ValueError('Chaîne de liens du runtime trop longue.')


RETIRED_SWITCHES = frozenset(('--codex-workspace-write', '--chatgpt-dispatch'))


# The helper flags and their values, including scopes, remain byte-for-byte
# equal as JSON values. Reject a second script/executable or malformed flags.
OPTIONS = {
    'expert_mcp.py': ({'--project-root', '--socket', '--state', '--tools',
                       '--claude-program', '--desktop-socket', '--ironclaw-config', '--claude-worker-token-file',
                       '--chatgpt-state', '--metaai-config', '--dsh-program', '--dsh-profile',
                       '--autoclaw-program', '--autoclaw-home', '--antigravity-app', '--agy-program',
                       '--antigravity-cli-home', '--antigravity-ai-studio-key-file'},
                      {'--claude-included-quota-confirmed', '--no-chatgpt-dispatch',
                       '--claude-code-workspace-write', '--allow-non-private'},
                      {'--project-root'}),
    # #270 lot 4b : classification seulement (adoption) ; la valeur souhaitée
    # vient toujours de gh_integration.entry, jamais d'une réécriture d'arguments.
    'reprise_gh_mcp.py': ({'--actor', '--token-file', '--registry', '--reviews', '--policy', '--audit'},
                          {'--allow-write'}, {'--actor'}),
    # #513 : pont DSH/Harness (reprise/claude_mcp.py) — mêmes invariants que
    # expert_mcp.py : options à valeur, commutateurs, périmètre explicite.
    'claude_mcp.py': ({'--project-root', '--state', '--expert-state', '--socket',
                       '--chatgpt-state', '--max-wait', '--progress-interval'},
                      {'--no-chatgpt-dispatch'},
                      {'--project-root', '--state'}),
}


def _entry_script(entry):
    """#513 : script réellement visé par une entrée Reprise reconnue — un
    helper embarqué prévu pour ce nom d'entrée, jamais un nom retiré."""
    args = entry.get('args') if isinstance(entry, dict) else None
    if not isinstance(args, list) or len(args) < 4 or not isinstance(args[3], str):
        raise ValueError('Helper MCP étranger.')
    script = Path(args[3]).name
    if script not in HARNESS_SCRIPTS:
        raise ValueError('Helper MCP étranger.')
    return script


def _parse(entry, script, release_base):
    """Recognized entry of a Reprise release: (old release, options kept)."""
    if not isinstance(entry, dict) or not isinstance(entry.get('command'), str) or not isinstance(entry.get('args'), list):
        raise ValueError('Entrée MCP non reconnue.')
    args = entry['args']
    if len(args) < 4 or args[:3] != ['-E', '-s', '-B'] or not all(isinstance(x, str) for x in args):
        raise ValueError('Arguments MCP non reconnus.')
    command, helper = Path(entry['command']), _safe(args[3])
    if not command.is_absolute() or '..' in command.parts:
        raise ValueError('Chemin de runtime ambigu.')
    _safe(command.parent)
    suffix = Path('Contents/Resources/helpers') / script
    if not str(helper).endswith('/' + str(suffix)):
        raise ValueError('Helper MCP étranger.')
    old = helper.parents[3]
    _release(old, release_base)
    runtime = old / 'Contents/Resources/runtime'
    if command != runtime / 'bin/python3':
        raise ValueError('Runtime MCP étranger.')
    _runtime_executable(command, runtime)
    valued, switches, required = OPTIONS[script]
    # #252 : drapeaux retirés (écriture et dispatch actifs par défaut) ; la mise
    # à jour les supprime au lieu de produire une commande que le pont refuserait.
    kept = [arg for arg in args[4:] if arg not in RETIRED_SWITCHES]
    seen = set()
    remainder = iter(kept)
    for option in remainder:
        if option in seen or option not in valued | switches:
            raise ValueError('Options MCP ambiguës ou non reconnues.')
        seen.add(option)
        if option in valued:
            value = next(remainder, None)
            if not value or value.startswith('--'):
                raise ValueError('Valeur MCP absente ou ambiguë.')
    if not required <= seen:
        raise ValueError('Périmètre MCP insuffisamment explicite.')
    return old, kept


def _complete_tools(kept):
    """#288 point 3 : compléter --tools avec les seuls outils d'observation manquants.

    --tools absent = défaut historique (tout exposé) : inchangé. Un outil de
    délégation ou d'écriture absent n'est jamais ajouté."""
    if '--tools' not in kept:
        return kept, []
    index = kept.index('--tools') + 1
    tools = kept[index].split(',')
    # #327 : reprise_verify (tests déclarés du projet, ni délégation ni écriture distante) complété aussi.
    # #335 lot 2 : reprise_handoff_checkpoint (lecture locale du projet, sans inférence) complété aussi.
    # D07 Phase 2 : seuls les outils mémoire en lecture seule sont complétés automatiquement.
    memory_read = ('reprise_memory_search', 'reprise_memory_get')
    added = [name for name in integration.OBSERVE + integration.VERIFY + integration.HANDOFF + memory_read if name not in tools]
    if not added:
        return kept, []
    return kept[:index] + [','.join(tools + added)] + kept[index + 1:], added


def _rewrite(entry, script, release_base, target):
    """Repoint a recognized entry to the target release (observation tools completed)."""
    return _rewrite_tools(entry, script, release_base, target)[0]


def _rewrite_tools(entry, script, release_base, target):
    """Repoint a recognized entry to the target release; (entry, observation tools added)."""
    _, kept = _parse(entry, script, release_base)
    kept, added = _complete_tools(kept) if script == 'expert_mcp.py' else (kept, [])
    suffix = Path('Contents/Resources/helpers') / script
    updated = dict(entry)
    updated['command'] = str(target / 'Contents/Resources/runtime/bin/python3')
    updated['args'] = entry['args'][:3] + [str(target / suffix)] + kept
    return updated, added


def manifest_path(release_base):
    """Manifeste Codex privé, à côté des releases (dossier d'état Reprise)."""
    return _safe(release_base).parent / 'codex-integration' / 'managed.json'


def read_manifest(path):
    path = _safe(path)
    integration_kit.file_hash(path)
    if not path.exists():
        return None
    value = json.loads(path.read_text())
    if (not isinstance(value, dict) or value.get('format') != MANIFEST_FORMAT
            or not isinstance(value.get('entries'), dict)):
        raise ValueError('Manifeste Codex incompatible.')
    row = value['entries'].get(GH)
    if row is not None and (not isinstance(row, dict) or row.get('access') not in gh_integration.ACCESS
                            or row.get('actor') != GH_ACTOR):
        raise ValueError('Manifeste Codex reprise-gh invalide.')
    return value


def _selection(old):
    """Adaptateur vers gh_integration.selected : {'status', 'gh': {'access'}}."""
    row = ((old or {}).get('entries') or {}).get(GH)
    if row is None:
        return None
    return {'status': old.get('status'), 'gh': {'access': row['access']}}


def _gh_dir(base, access):
    state = _safe(base).parent / 'state'
    if access != 'off':
        return gh_integration.state_dir(state)
    try:
        return gh_integration.state_dir(state)
    except ValueError:
        return None  # Aucun jeton n'a pu être émis hors de l'emplacement standard.


def _recognized_gh(entry, base):
    try:
        _, kept = _parse(entry, ENTRIES[GH], base)
    except ValueError:
        return False
    return kept[kept.index('--actor') + 1] == GH_ACTOR


def _gh_target(servers, base, target, requested, adopt_existing):
    """Entrée reprise-gh souhaitée (installation, réécriture ou retrait) et jeton, sans secret."""
    if requested is not None and requested not in gh_integration.ACCESS:
        raise ValueError('Droit gh invalide.')
    if type(adopt_existing) is not bool:
        raise ValueError('Option d’adoption invalide.')
    path = manifest_path(base)
    old = read_manifest(path)
    selection = _selection(old)
    if requested is None and selection is None:
        raise ValueError('Entrée reprise-gh non gérée : --gh-access explicite requis.')
    gh = gh_integration.selected(selection, requested, actor=GH_ACTOR)
    gh_dir = _gh_dir(base, gh['access'])
    gh, reason = gh_integration.fallback(gh_dir, gh, requested, GH_ACTOR)
    token = gh_integration.token_plan(gh_dir, gh, requested, GH_ACTOR)
    desired = gh_integration.entry(target, gh_dir, gh, GH_ACTOR)
    existing = servers.get(GH)
    expected = None
    if selection and selection['gh']['access'] != 'off' and old.get('release_identity') and gh_dir is not None:
        expected = gh_integration.entry(base / old['release_identity'], gh_dir, selection['gh'], GH_ACTOR)
    adopted = False
    if existing is not None and existing != expected and existing != desired:
        if not adopt_existing:
            raise ValueError('Entrée reprise-gh existante non gérée ou personnalisée ; --adopt-existing requis.')
        if not _recognized_gh(existing, base):
            raise ValueError('Entrée reprise-gh étrangère (release, runtime ou acteur) ; aucun remplacement.')
        adopted = True
    public = {'access': gh['access'], 'actor': GH_ACTOR, 'harness': gh_integration.harness_of(GH_ACTOR),
              'requested': requested, 'adopt_existing': adopt_existing, 'adopted': adopted}
    if reason:
        public['reason'] = reason
    after_manifest = {'format': MANIFEST_FORMAT, 'status': 'installed', 'release_identity': _safe(target).name,
                      'entries': {GH: {'access': gh['access'], 'actor': GH_ACTOR,
                                       'harness': gh_integration.harness_of(GH_ACTOR),
                                       # Connu au plan si réutilisé ; renseigné à l'apply après émission.
                                       'token_id': token['token_id'] if token['action'] == 'reuse' else None}}}
    if existing is None and desired is None:
        # Rien à publier : ne pas lier le manifeste à une release.
        after_manifest['release_identity'] = (old or {}).get('release_identity')
    return existing, desired, {'gh': public, 'gh_token': token, 'manifest': str(path),
                               'manifest_before_sha256': integration_kit.file_hash(path),
                               'manifest_after': after_manifest,
                               'manifest_change': old != after_manifest or token['action'] == 'issue'}


def _layer(client, config):
    result = client.call('config/read', {'includeLayers': True})
    candidates = [x for x in result.get('layers') or [] if x.get('name', {}).get('type') == 'user'
                  and not x['name'].get('profile') and Path(x['name'].get('file', '')).resolve() == config.resolve()]
    if len(candidates) != 1 or not isinstance(candidates[0].get('version'), str):
        raise ValueError('Version native de la configuration utilisateur non confirmée.')
    return candidates[0]


def _bundle_target(base, target, source):
    if source is None:
        return _release(target, base), None
    source = _safe(source)
    helpers, _, identity = integration_kit.bundle_info(source)
    if helpers != source or target != base / identity:
        raise ValueError('Identité du bundle incompatible avec la cible.')
    return target, source


def plan(client, config, release_base, target, names, *, source=None, ident=None, gh_access=None,
         adopt_existing=False):
    config, base = _safe(config), _safe(release_base)
    target, source = _bundle_target(base, _safe(target), source)
    if not names or len(set(names)) != len(names) or set(names) - ENTRIES.keys():
        raise ValueError('Sélection explicite et unique des entrées Reprise requise.')
    if GH not in names and (gh_access is not None or adopt_existing):
        raise ValueError('--gh-access/--adopt-existing exigent la sélection explicite de reprise-gh.')
    raw, data = _read(config)
    layer = _layer(client, config)
    if layer.get('config') != data:
        raise ValueError('La configuration native diffère du fichier lu.')
    servers = data.get('mcp_servers', {})
    if not isinstance(servers, dict):
        raise ValueError('Serveurs MCP invalides.')
    before, after, tools_added, extra = {}, {}, {}, {}
    for name in names:
        if name == GH:
            before[name], after[name], extra = _gh_target(servers, base, target, gh_access, adopt_existing)
            continue
        if name not in servers:
            raise ValueError('Entrée MCP sélectionnée absente.')
        before[name] = servers[name]
        after[name], added = _rewrite_tools(servers[name], _entry_script(servers[name]), base, target)
        if added:
            tools_added[name] = added
    value = {'format': 1, 'id': str(uuid.UUID(ident)) if ident else str(uuid.uuid4()), 'config': str(config), 'release_base': str(base),
             'target': str(target), 'source': str(source) if source is not None else None, 'names': list(names), 'version': layer['version'],
             'before_sha256': _digest(raw), 'before': before, 'after': after}
    if tools_added:
        # Visible : outils d'observation ajoutés à --tools (jamais de délégation).
        value['tools_added'] = tools_added
    if extra:
        manifest_change = extra.pop('manifest_change')
        value.update(extra)
    else:
        manifest_change = False
    value['changed'] = (before != after or manifest_change
                        or (value.get('gh_token') or {}).get('action') in ('issue', 'revoke'))
    value['fingerprint'] = _digest(_json(value))
    return value


def _write_new(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        pass


def _mkdir_durable(path):
    path = _safe(path)
    if path.parent != path:
        _mkdir_durable(path.parent)
    if path.exists():
        if not path.is_dir():
            raise ValueError('Répertoire de sauvegarde invalide.')
    else:
        path.mkdir(mode=0o700)
    # Existing ancestors must also be synchronized: a prior attempt might have
    # created a directory but failed before its entry reached durable storage.
    _sync_dir(path)
    if path.parent != path:
        _sync_dir(path.parent)


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _sync_release(release):
    # Persist file contents and directory entries before exposing paths in config.
    for path in release.rglob('*'):
        if path.is_symlink() or not path.is_file():
            continue
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    directories = [p for p in release.rglob('*') if p.is_dir() and not p.is_symlink()]
    for directory in sorted(directories, key=lambda p: len(p.parts), reverse=True):
        _sync_dir(directory)
    _sync_dir(release)
    _sync_dir(release.parent)


def _edits(value):
    edits = []
    for name in value['names']:
        before, after = value['before'][name], value['after'][name]
        if before == after:
            continue
        if name == GH:
            # Table entière : null la supprime (sémantique native établie, test natif).
            edits.append({'keyPath': f'mcp_servers.{name}', 'value': after, 'mergeStrategy': 'replace'})
            continue
        # Only the two paths are edited, preserving all other values.
        for key in ('command', 'args'):
            edits.append({'keyPath': f'mcp_servers.{name}.{key}', 'value': after[key], 'mergeStrategy': 'replace'})
    return edits


def _gh_folder(value):
    token = value.get('gh_token') or {}
    if token.get('action') not in ('issue', 'revoke'):
        return None
    gh_dir = _gh_dir(value['release_base'], 'read')
    if token['path'] != str(gh_integration.token_path(gh_dir, GH_ACTOR)):
        raise ValueError('Chemin de jeton gh inattendu.')
    return gh_dir


def _write_manifest(value, token_id):
    path = _safe(value['manifest'])
    if path != manifest_path(value['release_base']):
        raise ValueError('Manifeste Codex hors périmètre.')
    if integration_kit.file_hash(path) != value['manifest_before_sha256']:
        raise ValueError('Manifeste Codex modifié pendant l’opération ; à réconcilier.')
    manifest = json.loads(_json(value['manifest_after']))
    if value['gh_token']['action'] == 'issue':
        manifest['entries'][GH]['token_id'] = token_id
    text = json.dumps(manifest, sort_keys=True, ensure_ascii=False, indent=2) + '\n'
    integration_kit.atomic(path, text)
    path.chmod(0o600)
    return _digest(text.encode())


def apply(client, value, operations):
    value = dict(value)
    fingerprint = value.pop('fingerprint', None)
    if fingerprint != _digest(_json(value)) or value.get('format') != 1:
        raise ValueError('Plan modifié ou invalide.')
    ident = str(uuid.UUID(value['id']))
    if ident != value['id']:
        raise ValueError('Identifiant de plan invalide.')
    config, base = _safe(value['config']), _safe(value['release_base'])
    target = _safe(value['target'])
    source = value.get('source')
    if source is None:
        _release(target, base)
    else:
        source = _safe(source)
        helpers, _, identity = integration_kit.bundle_info(source)
        if helpers != source or target != base / identity:
            raise ValueError('Bundle modifié depuis le plan.')
    raw, data = _read(config)
    layer = _layer(client, config)
    if _digest(raw) != value['before_sha256'] or layer['version'] != value['version'] or layer.get('config') != data:
        raise ValueError('Configuration modifiée depuis le plan.')
    names = value['names']
    if not names or len(set(names)) != len(names) or set(names) - ENTRIES.keys():
        raise ValueError('Sélection invalide.')
    if 'manifest_before_sha256' in value and integration_kit.file_hash(_safe(value['manifest'])) != value['manifest_before_sha256']:
        raise ValueError('Manifeste Codex modifié depuis le plan.')
    gh = value.get('gh') or {}
    current = plan(client, config, base, target, names, source=source, ident=ident,
                   gh_access=gh.get('requested'), adopt_existing=gh.get('adopt_existing', False))
    if current != dict(value, fingerprint=fingerprint):
        raise ValueError('Plan non conforme aux entrées existantes.')
    if not value['changed']:
        return {'status': 'unchanged', 'changed': False, 'client_loaded': 'unknown'}
    gh_dir = _gh_folder(value)
    operations = _safe(operations)
    _mkdir_durable(operations)
    folder = operations / ident
    folder.mkdir(mode=0o700)  # Existing operation is never replayed automatically.
    _sync_dir(operations)
    backup = folder / 'config-before.toml'
    _write_new(backup, raw)
    if _digest(backup.read_bytes()) != value['before_sha256']:
        raise ValueError('Sauvegarde non vérifiée ; aucune écriture native.')
    _write_new(folder / 'plan.json', _json(dict(value, fingerprint=fingerprint)))
    _write_new(folder / 'dispatch-intent.json', _json({'status': 'indeterminate', 'expectedVersion': value['version']}))
    _sync_dir(folder)
    if source is not None:
        helpers, runtime, identity = integration_kit.bundle_info(source)
        if helpers != source or target != base / identity:
            raise ValueError('Bundle modifié avant staging.')
        _mkdir_durable(base)
        integration_kit.stage_release(helpers, runtime, target)
        _release(target, base)
        _sync_release(target)
        _release(target, base)
    token = value.get('gh_token')
    if gh_dir is not None:
        # write→read/off : révocation AVANT toute réécriture ou suppression de l'entrée.
        gh_integration.before_publication(token, gh_dir, GH_ACTOR)
    edits = _edits(value)
    if edits:
        result = client.call('config/batchWrite', {'filePath': str(config), 'expectedVersion': value['version'],
                                                  'reloadUserConfig': False, 'edits': edits})
        if not isinstance(result, dict) or result.get('status') != 'ok' or Path(result.get('filePath', '')).resolve() != config.resolve():
            raise ValueError('Résultat natif non confirmé ; état indéterminé.')
        version = result['version']
    else:
        version = value['version']  # Jeton ou manifeste seuls : aucune écriture native.
    receipt = {'status': 'written', 'version': version, 'plan_fingerprint': fingerprint,
               'backup_sha256': value['before_sha256'], 'native_write': bool(edits), 'client_loaded': 'unknown'}
    _write_new(folder / 'receipt.json', _json(receipt))
    _sync_dir(folder)
    token_id = None
    if token and token['action'] == 'issue':
        # Intention durable avant émission : sans gh-token.json, l'opération reste
        # indéterminée et n'est jamais réémise automatiquement.
        _write_new(folder / 'gh-token-intent.json', _json({'status': 'indeterminate', 'actor': GH_ACTOR}))
        _sync_dir(folder)
        token_id = gh_integration.issue(gh_dir, GH_ACTOR)
        _write_new(folder / 'gh-token.json', _json({'token_id': token_id, 'plan_fingerprint': fingerprint}))
        _sync_dir(folder)
    elif gh_dir is not None:
        gh_integration.after_publication(token, gh_dir, GH_ACTOR)
    if 'manifest_after' in value:
        digest = _write_manifest(value, token_id)
        _write_new(folder / 'manifest-receipt.json', _json({'manifest_sha256': digest, 'plan_fingerprint': fingerprint}))
        _sync_dir(folder)
    result = dict(receipt, operation=str(folder))
    if token_id:
        result['gh_token_id'] = token_id
    return result


def gh_status(servers, release_base):
    """État gh géré sans secret ni écriture : access, token_id, managed."""
    old = read_manifest(manifest_path(release_base))
    selection = _selection(old)
    if selection is None:
        return {'gh_access': None, 'token_id': None, 'managed': False,
                'configured': GH in servers}
    row = old['entries'][GH]
    gh_dir = _gh_dir(release_base, row['access'])
    expected = None
    if row['access'] != 'off' and old.get('release_identity'):
        expected = gh_integration.entry(_safe(release_base) / old['release_identity'], gh_dir, selection['gh'], GH_ACTOR)
    result = {'gh_access': row['access'], 'token_id': row.get('token_id'), 'actor': GH_ACTOR,
              'managed': servers.get(GH) == expected, 'configured': GH in servers}
    if gh_dir is not None:
        state = gh_integration.observe(gh_dir, GH_ACTOR)
        result.update(auth=state['auth'],
                      residual_token_file=row['access'] != 'write' and (state['file'] or bool(state['active'])))
        if row['access'] == 'write' and (state['auth'] != 'ok' or state['token_id'] != row.get('token_id')):
            result['update_required'] = True
    return result


def verify(client, value, probe=False):
    config = _safe(value['config'])
    _, data = _read(config)
    layer = _layer(client, config)
    servers = data.get('mcp_servers', {})
    ok = layer.get('config') == data and all(servers.get(n) == value['after'][n] for n in value['names'])
    result = {'configuration_written': ok, 'client_loaded': 'unknown'}
    if GH in value['names']:
        gh = gh_status(servers, value['release_base'])
        expected = value['manifest_after']['entries'][GH]
        gh['matches_plan'] = (gh['gh_access'] == expected['access']
                              and (expected['token_id'] is None or gh['token_id'] == expected['token_id']))
        ok = ok and gh['managed'] and gh['matches_plan'] and not gh.get('update_required') and not gh.get('residual_token_file')
        configured = value['after'][GH]
        if probe and configured is not None:
            # Sonde initialize/tools/list de la release, audit temporaire (comme DSH/Desktop/Claude Code).
            try:
                gh['probe'] = gh_integration.probe(configured, {'access': gh['gh_access']},
                                                   _gh_dir(value['release_base'], gh['gh_access']), GH_ACTOR)
            except (OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError):
                gh['probe'] = {'error': 'Sonde gh indisponible ou catalogue différent.'}
                ok = False
            else:
                ok = ok and not gh['probe']['update_required']
        result['gh'] = gh
    _release(value['target'], value['release_base'])
    return dict(result, ok=ok)
