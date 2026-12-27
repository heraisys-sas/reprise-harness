"""Entrée gérée reprise-gh par harness (#270, lot 4a) : sélection, entrée, jeton, sonde.

Patron de l'ancien memory_integration (sélection retirée par #324) : l'option omise conserve le choix installé ; un
retrait ne réactive jamais l'écriture. L'acteur est l'étiquette du harness
(dsh-<profil>, claude-desktop) ; le harness enregistré est commun à tous les
profils DSH ('dsh') pour la règle de revue croisée. Aucun secret (jeton ou
préfixe rgh_) n'apparaît dans un plan, un manifeste, une sortie ou un message :
seuls le chemin du fichier de jeton et son token_id sont exposés.

Plan et verify n'ouvrent le registre qu'en lecture seule (mode=ro) ; seul apply
émet (ActorRegistry.issue) ou révoque. Une émission exige le choix explicite
« write » ; un jeton révoqué, invalide ou absent n'est jamais réémis sur une
option omise (une mise à jour sans option n'annule pas un revoke opérateur).
"""
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import tempfile
import urllib.parse

import reprise_gh
import reprise_gh_actors

CONNECTOR = 'reprise-gh'
SERVER_NAME = 'reprise_gh'
ACCESS = ('off', 'read', 'write')
# Meta AI n'a pas de client MCP : acteur réservé, lecture au plus, aucune entrée.
# Ses revues sont enregistrées par Reprise (reprise_gh_metaai, #663).
METAAI_ACTOR = 'metaai'
ACTOR_ACCESS = {METAAI_ACTOR: ('off', 'read')}
READ_TOOLS = ('reprise_gh_read',)
WRITE_TOOLS = ('reprise_gh_close_issue', 'reprise_gh_comment', 'reprise_gh_create_issue',
               'reprise_gh_create_pull', 'reprise_gh_merge', 'reprise_gh_read', 'reprise_gh_request_review',
               'reprise_gh_rerun_failed', 'reprise_gh_review')
# Exposés en plus avec --workspace (#299) : prendre une issue, enregistrer, terminer.
ISSUE_TOOLS = ('reprise_issue_finish', 'reprise_issue_save', 'reprise_issue_take')
MAX_PROFILE = 60


def dsh_actor(profile):
    if not isinstance(profile, str) or len(profile) > MAX_PROFILE:
        raise ValueError('Profil trop long pour un acteur gh (%d caractères au plus).' % MAX_PROFILE)
    return 'dsh-' + profile


def harness_of(actor):
    """Harness enregistré : commun à tous les profils DSH."""
    return 'dsh' if actor.startswith('dsh-') else actor


def selected(old, access=None, *, action='install', actor=None):
    """{'access': …} ; omission = choix installé, retrait = off, jamais d'écriture implicite."""
    previous = (old or {}).get('gh', {'access': 'off'})
    if not isinstance(previous, dict) or set(previous) != {'access'} or previous.get('access') not in ACCESS:
        raise ValueError('Sélection gh gérée invalide.')
    if access is not None and access not in ACCESS:
        raise ValueError('Droit gh invalide.')
    if actor is not None and access is not None and access not in ACTOR_ACCESS.get(actor, ACCESS):
        raise ValueError('Droit gh refusé pour cet acteur.')
    if action == 'remove':
        return {'access': 'off'}
    installed = (old or {}).get('status') == 'installed'
    return {'access': access if access is not None else previous['access'] if installed else 'off'}


def managed(old, access):
    return access is not None or 'gh' in (old or {})


def state_dir(state):
    """S = parent de l'état Reprise ; refus hors de l'emplacement standard du service gh."""
    folder = Path(state).absolute().parent
    if folder.is_symlink() or folder.resolve() != Path(reprise_gh_actors.DEFAULT_STATE_DIR).resolve():
        raise ValueError('État gh hors de l’emplacement standard de Reprise ; aucune entrée gh.')
    return folder


def paths(gh_dir):
    gh_dir = Path(gh_dir)
    return {'registry': gh_dir / 'gh-actors.sqlite', 'policy': gh_dir / 'gh-policy.json',
            'audit': gh_dir / 'gh-audit.jsonl', 'tokens': gh_dir / 'gh-tokens'}


def token_path(gh_dir, actor):
    return paths(gh_dir)['tokens'] / (actor + '.token')


def entry(release, gh_dir, gh, actor, verify_state=None, workspace=None):
    """Entrée reprise-gh. verify_state (#327) : dossier d'état du pont expert (--state), lu
    en lecture seule par reprise_issue_save/finish pour les verdicts reprise_verify.
    workspace (#299) : dépôt où Reprise crée issues/<n>/ ; sans effet hors du droit write."""
    if gh['access'] == 'off':
        return None
    if gh['access'] not in ACTOR_ACCESS.get(actor, ACCESS):
        raise ValueError('Droit gh refusé pour cet acteur.')
    release, where = Path(release), paths(gh_dir)
    arguments = ['-E', '-s', '-B', str(release / 'Contents/Resources/helpers/reprise_gh_mcp.py'),
                 '--actor', actor, '--registry', str(where['registry']),
                 '--policy', str(where['policy']), '--audit', str(where['audit'])]
    if gh['access'] == 'write':
        arguments += ['--token-file', str(token_path(gh_dir, actor)), '--allow-write']
        if workspace is not None:
            arguments += ['--workspace', str(workspace)]
    if verify_state is not None:
        arguments += ['--verify-state', str(verify_state)]
    return {'command': str(release / 'Contents/Resources/runtime/bin/python3'), 'args': arguments}


def _active(registry, actor):
    """token_id actifs de l'acteur, en lecture seule ; registre absent = aucun."""
    if registry.is_symlink():
        raise ValueError('Registre gh symbolique refusé.')
    if not registry.exists():
        return []
    try:
        uri = 'file:%s?mode=ro' % urllib.parse.quote(str(registry.absolute()))
        db = sqlite3.connect(uri, uri=True, timeout=2)
        try:
            rows = db.execute('SELECT token_id FROM gh_actor_tokens WHERE actor=? AND revoked_at IS NULL '
                              'ORDER BY token_id', (actor,)).fetchall()
        finally:
            db.close()
    except sqlite3.Error:
        raise ValueError('Registre gh illisible ; aucune émission ni révocation.') from None
    return [row[0] for row in rows]


def _read_token(target):
    tokens = target.parent
    if tokens.is_symlink() or (tokens.exists() and not tokens.is_dir()):
        raise ValueError('Dossier de jetons gh symbolique ou invalide refusé.')
    if target.is_symlink():
        raise ValueError('Fichier de jeton gh symbolique refusé.')
    try:
        return reprise_gh_actors.read_token_file(str(target))
    except reprise_gh_actors.ActorError as exc:
        raise ValueError('Fichier de jeton gh non conforme : %s' % exc) from None


def observe(gh_dir, actor):
    """État du jeton de l'acteur sans écriture : file, auth, token_id, harness, actifs."""
    where = paths(gh_dir)
    target = token_path(gh_dir, actor)
    token = _read_token(target)
    auth, owner, token_id, harness = reprise_gh_actors.verify(token, str(where['registry']))
    if auth in ('ok', 'revoked') and (owner != actor or harness != harness_of(actor)):
        auth, token_id = 'invalid', None
    return {'file': token is not None, 'auth': auth, 'token_id': token_id,
            'active': _active(where['registry'], actor)}


def _private_state(gh_dir):
    """Miroir des préconditions d'ActorRegistry : refus au plan plutôt qu'après publication."""
    info = os.lstat(gh_dir)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError('Dossier d’état gh non privé (0700) ; aucune émission ni révocation.')
    check_registry(gh_dir)


def token_plan(gh_dir, gh, requested, actor):
    """Action sur le jeton, sans secret : reuse | issue | revoke | none."""
    if gh_dir is None:
        return {'action': 'none', 'path': None, 'token_id': None, 'active': []}
    plan = _token_plan(gh_dir, gh, requested, actor)
    if plan['action'] in ('issue', 'revoke'):
        _private_state(gh_dir)
    return plan


def fallback(gh_dir, gh, requested, actor):
    """Véto opérateur : write installé, option omise, jeton non valide → read, sans réémission."""
    if gh['access'] != 'write' or requested == 'write' or gh_dir is None:
        return gh, None
    auth = observe(gh_dir, actor)['auth']
    if auth == 'ok':
        return gh, None
    return {'access': 'read'}, 'token_' + auth


def _token_plan(gh_dir, gh, requested, actor):
    state = observe(gh_dir, actor)
    target = str(token_path(gh_dir, actor))
    common = {'path': target, 'token_id': state['token_id'], 'active': state['active']}
    if gh['access'] == 'write':
        if state['auth'] == 'ok':
            return dict(common, action='reuse')
        if requested != 'write':
            # Garde : fallback() a déjà replié en read ; aucune réémission implicite.
            raise ValueError('Émission gh sans choix explicite write refusée.')
        return dict(common, action='issue')
    if state['file'] or state['active']:
        return dict(common, action='revoke')
    return dict(common, action='none')


def _private_tokens(folder):
    if folder.is_symlink():
        raise ValueError('Dossier de jetons gh symbolique refusé.')
    folder.mkdir(mode=0o700, exist_ok=True)
    info = os.lstat(folder)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError('Dossier de jetons gh non privé (0700) refusé.')


def _audit(gh_dir, method, actor, extra):
    reprise_gh.audit(str(paths(gh_dir)['audit']), reprise_gh.OPERATOR, method, actor, 'ok',
                     extra=dict({'channel': 'integration'}, **extra))


def revoke(gh_dir, actor):
    """Révocation d'abord (avant tout retrait d'entrée) ; idempotente."""
    registry = paths(gh_dir)['registry']
    if not registry.exists():
        return 0
    try:
        store = reprise_gh_actors.ActorRegistry(str(registry))
        try:
            count = store.revoke(actor)
        finally:
            store.close()
    except (reprise_gh_actors.ActorError, sqlite3.Error):
        raise ValueError('Révocation gh refusée ; registre à inspecter.') from None
    _audit(gh_dir, 'ACTORS_REVOKE', actor, {'revoked': count})
    return count


def discard(gh_dir, actor):
    """Suppression du fichier après révocation, seulement s'il est régulier, à nous, 0600."""
    target = token_path(gh_dir, actor)
    if not target.exists() and not target.is_symlink():
        return False
    _read_token(target)
    target.unlink()
    return True


def issue(gh_dir, actor, *, require_presence=False, confirmer=None):
    """Émission après publication de la configuration ; remplacement atomique.
    Lot 5 #317 : avec require_presence=True, exige Touch ID / mot de passe macOS."""
    import hashlib
    state = observe(gh_dir, actor)
    if state['auth'] == 'ok':
        return state['token_id']
    auth = 'integration'
    digest = None
    if require_presence:
        import operator_presence
        harness = harness_of(actor)
        payload = {'op': 'harness_integration.gh_issue', 'actor': actor, 'harness': harness}
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
        reason = 'émettre un jeton GitHub pour « %s » (harness %s)' % (actor, harness)
        (confirmer or operator_presence.confirm)(digest, reason)
        auth = operator_presence.AUTH
    where = paths(gh_dir)
    _private_tokens(where['tokens'])
    try:
        store = reprise_gh_actors.ActorRegistry(str(where['registry']))
        try:
            result = store.issue(actor, harness_of(actor), str(token_path(gh_dir, actor)), replace=True)
        finally:
            store.close()
    except (reprise_gh_actors.ActorError, sqlite3.Error) as exc:
        raise ValueError('Émission gh refusée : %s' % exc) from None
    extra = {'token_id': result['token_id'], 'harness': result['harness'],
             'revoked_previous': result['revoked_previous'], 'auth': auth}
    if digest:
        extra['sha256'] = digest
    _audit(gh_dir, 'ACTORS_ISSUE', actor, extra)
    return result['token_id']


def before_publication(public_token, gh_dir, actor):
    if public_token and public_token['action'] == 'revoke':
        revoke(gh_dir, actor)


def after_publication(public_token, gh_dir, actor, *, require_presence=True, confirmer=None):
    """Étape finale ; un résidu de fichier est signalé par verify, jamais masqué."""
    if not public_token:
        return
    if public_token['action'] == 'issue':
        issue(gh_dir, actor, require_presence=require_presence, confirmer=confirmer)
    elif public_token['action'] == 'revoke':
        discard(gh_dir, actor)


def check_registry(gh_dir):
    """Identité du registre : S standard résolu, fichier régulier privé à l'utilisateur."""
    registry = paths(gh_dir)['registry']
    if Path(gh_dir).resolve() != Path(reprise_gh_actors.DEFAULT_STATE_DIR).resolve():
        raise ValueError('Registre gh hors de l’emplacement standard.')
    try:
        info = os.lstat(registry)
    except FileNotFoundError:
        return False
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) & 0o077):
        raise ValueError('Registre gh non privé, partagé ou symbolique.')
    return True


def probe(configured, gh, gh_dir, actor):
    """Sonde initialize/tools/list avec un audit temporaire ; jamais de révocation."""
    if configured is None:
        residue = gh_dir is not None and token_path(gh_dir, actor).exists()
        return {'configured': False, 'access': 'off', 'residual_token_file': residue,
                'client_loaded': 'unknown', 'exchange_confirmed': 'unknown'}
    has_registry = check_registry(gh_dir)
    state = observe(gh_dir, actor)
    effective, reason = gh['access'], None
    if gh['access'] == 'write' and (not has_registry or state['auth'] != 'ok'):
        # Pont démarré en lecture seule ; un nouveau plan sans option repliera en read.
        effective, reason = 'read', 'token_' + state['auth']
    requests = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},
                {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {}}]
    env = {k: v for k, v in os.environ.items() if not k.startswith(('PYTHON', 'DYLD_')) and k != 'REPRISE_STATE'}
    args = list(configured['args'])
    with tempfile.TemporaryDirectory(prefix='reprise-gh-check-') as temporary:
        args[args.index('--audit') + 1] = str(Path(temporary) / 'gh-audit.jsonl')
        response = subprocess.run([configured['command'], *args],
            input=''.join(json.dumps(r) + '\n' for r in requests), capture_output=True, text=True,
            timeout=15, check=True, env=env)
    messages = [json.loads(line) for line in response.stdout.splitlines()]
    info = next(m['result']['serverInfo'] for m in messages if m.get('id') == 1)
    names = sorted(tool['name'] for m in messages if m.get('id') == 2 for tool in m['result']['tools'])
    issues = ISSUE_TOOLS if '--workspace' in configured['args'] else ()
    expected = sorted(WRITE_TOOLS + issues if effective == 'write' else READ_TOOLS)
    if info.get('name') != 'reprise-gh' or names != expected:
        raise ValueError('Catalogue gh différent des droits sélectionnés.')
    residue = gh['access'] != 'write' and (state['file'] or bool(state['active']))
    return {'configured': True, 'access': gh['access'], 'effective_access': effective, 'reason': reason,
            'update_required': reason is not None, 'actor': actor, 'harness': harness_of(actor),
            'auth': state['auth'], 'token_id': state['token_id'], 'residual_token_file': residue,
            'tools': names, 'evidence': 'direct_probe_tools_schema',
            'client_loaded': 'unknown', 'exchange_confirmed': 'unknown', 'inference_executed': False}
