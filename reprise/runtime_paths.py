"""Chemins d'exécution des démons Reprise (#323) : source unique de vérité.

Les sockets des démons tenus par Reprise sont regroupés dans `~/.reprise/run/`
(dossier 0700, propriétaire = utilisateur courant, pas de lien symbolique ;
sockets 0600 créés sous umask 0o077). Migration directe décidée par l'opérateur
le 30/11/2026 : aucun lien de compatibilité ni repli sur les anciens chemins,
qui ne servent plus qu'à la détection (`reprise setup check`) et au nettoyage.

`codexd` est un enfant de Reprise depuis #545 (décision opérateur 15/12) : son chemin
`codex-app-server.sock` est ici ; Codex y publie un lien vers son socket privé.
Hors périmètre : le socket `fm` d'apple_pilot_transport (dossier privé éphémère).

Aucune écriture à l'import : `ensure_run_dir()` est appelé par le démon qui
`bind()`, juste avant le bind.
"""
import os
from pathlib import Path
import stat

RUN_DIR_REL = '.reprise/run'
QUICK_APPLY_SOCKET_NAME = 'quick-entry.sock'            # claude-desktopd (Quick Apply)
METAAI_TRIGGER_SOCKET_NAME = 'metaai-reprise-trigger.sock'  # dylib ReMetaAI (metaaid client)
CHATGPT_PIPE_SOCKET_NAME = 'chatgpt-cdp.sock'           # holder CDP pipe ChatGPT
TERMINAL_RELAY_SOCKET_NAME = 'terminal-relay.sock'      # relais Terminal (#334), défaut repris par relay/terminal-relay.zsh
CODEX_APP_SERVER_SOCKET_NAME = 'codex-app-server.sock'  # codexd, enfant de Reprise.app (#545)
QUICK_APPLY_SOCKET_REL = RUN_DIR_REL + '/' + QUICK_APPLY_SOCKET_NAME
METAAI_TRIGGER_SOCKET_REL = RUN_DIR_REL + '/' + METAAI_TRIGGER_SOCKET_NAME
CHATGPT_PIPE_SOCKET_REL = RUN_DIR_REL + '/' + CHATGPT_PIPE_SOCKET_NAME
TERMINAL_RELAY_SOCKET_REL = RUN_DIR_REL + '/' + TERMINAL_RELAY_SOCKET_NAME
CODEX_APP_SERVER_SOCKET_REL = RUN_DIR_REL + '/' + CODEX_APP_SERVER_SOCKET_NAME
# Journal de diagnostic du relais injecté dans ReClaude (autrefois dans ~/.claude-desktop).
# Réglages de session par harnais (#552) : ~/.reprise/settings/<harnais>/ (0700, fichiers 0600),
# hors dépôt, sans secret ; agy en premier, extensible aux autres harnais (décision opérateur 15/12, #552).
SETTINGS_DIR_REL = '.reprise/settings'


def harness_settings_dir(harness, home=None):
    if not harness or not all(c.isalnum() or c in '-_' for c in harness):
        raise ValueError('Nom de harnais invalide.')
    return Path(home or Path.home()) / SETTINGS_DIR_REL / harness


LOG_DIR_REL = 'Library/Logs/reprise'
RELAY_DIAG_LOG_REL = LOG_DIR_REL + '/claude-relay-diag.log'

# Taille de sockaddr_un.sun_path sous macOS (octet NUL final compris).
SUN_PATH_MAX = 104


def run_dir(home=None):
    return (Path(home).expanduser() if home else Path.home()) / RUN_DIR_REL


RUN_DIR = run_dir()
QUICK_APPLY_SOCKET = RUN_DIR / QUICK_APPLY_SOCKET_NAME
METAAI_TRIGGER_SOCKET = RUN_DIR / METAAI_TRIGGER_SOCKET_NAME
CHATGPT_PIPE_SOCKET = RUN_DIR / CHATGPT_PIPE_SOCKET_NAME
TERMINAL_RELAY_SOCKET = RUN_DIR / TERMINAL_RELAY_SOCKET_NAME
CODEX_APP_SERVER_SOCKET = RUN_DIR / CODEX_APP_SERVER_SOCKET_NAME
RELAY_DIAG_LOG = Path.home() / RELAY_DIAG_LOG_REL


def legacy_paths(home=None):
    """Anciens emplacements (avant #323) : détection et nettoyage uniquement, jamais utilisés."""
    home = Path(home).expanduser() if home else Path.home()
    return {
        'quick_apply': home / '.claude-desktop' / 'quick-entry.sock',
        'quick_apply_lock': home / '.claude-desktop' / 'quick-entry.sock.lock',
        'relay_diag': home / '.claude-desktop' / 'relay-diag.log',
        'metaai_trigger': home / '.reprise' / 'metaai-reprise-trigger.sock',
        'chatgpt_pipe': home / 'Library/Application Support/Reprise/chatgpt-cdp-profiles' / 'dedicated.pipe.sock',
    }


LEGACY_SOCKET_KEYS = ('quick_apply', 'metaai_trigger', 'chatgpt_pipe')


def _norm_path(path):
    return Path(os.path.normpath(str(Path(path).expanduser())))


def is_legacy_socket(path, home=None):
    """Vrai si `path` désigne un ancien emplacement de socket (après expansion de ~)."""
    if not path:
        return False
    text = str(path)
    raw_candidate = (Path(home).expanduser() / text[2:]) if home and text.startswith('~/') else Path(text)
    candidate = _norm_path(raw_candidate)
    legacy = legacy_paths(home)
    return any(candidate == _norm_path(legacy[key]) for key in LEGACY_SOCKET_KEYS)


class RunDirError(RuntimeError):
    """Dossier d'exécution refusé (lien, propriétaire, permissions) ou chemin trop long."""


def check_socket_path(path):
    """Refus explicite si le chemin ne tient pas dans sun_path (104 octets, NUL compris)."""
    size = len(os.fsencode(str(path)))
    if size >= SUN_PATH_MAX:
        raise RunDirError(f'Chemin de socket trop long ({size} octets, maximum {SUN_PATH_MAX - 1}) : {path}')
    return Path(path)


def ensure_run_dir(path=None):
    """Crée le dossier d'exécution en 0700 s'il manque, puis le vérifie (lstat).

    Refus explicite : lien symbolique, non-dossier, propriétaire différent de
    l'utilisateur courant, ou permissions ouvertes au groupe/aux autres.
    Les permissions existantes ne sont jamais corrigées en silence.
    """
    path = Path(path) if path is not None else RUN_DIR
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        parent_info = os.lstat(path.parent)
    except OSError as exc:
        raise RunDirError(f'{path.parent} inaccessible : {exc}') from None
    if stat.S_ISLNK(parent_info.st_mode):
        raise RunDirError(f'{path.parent} est un lien symbolique ; refusé.')
    if not stat.S_ISDIR(parent_info.st_mode):
        raise RunDirError(f'{path.parent} existe sans être un dossier ; refusé.')
    if parent_info.st_uid != os.getuid():
        raise RunDirError(f'{path.parent} appartient à l’uid {parent_info.st_uid}, pas à l’utilisateur courant ; refusé.')
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        raise RunDirError(f'Création de {path} impossible : {exc}') from None
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise RunDirError(f'{path} inaccessible : {exc}') from None
    if stat.S_ISLNK(info.st_mode):
        raise RunDirError(f'{path} est un lien symbolique ; refusé.')
    if not stat.S_ISDIR(info.st_mode):
        raise RunDirError(f'{path} existe sans être un dossier ; refusé.')
    if info.st_uid != os.getuid():
        raise RunDirError(f'{path} appartient à l’uid {info.st_uid}, pas à l’utilisateur courant ; refusé.')
    if info.st_mode & 0o077:
        raise RunDirError(f'{path} a les permissions {oct(info.st_mode & 0o777)} ; 0700 requis '
                          f'(corriger : chmod 700 {path}).')
    return path


def prepare_socket(path):
    """Prépare le dossier parent d'un socket avant bind().

    Parent = dossier d'exécution Reprise : contrôle strict `ensure_run_dir`.
    Autre parent (chemin explicite, tests) : création 0700 comme auparavant.
    Dans les deux cas, la limite sun_path est vérifiée.
    """
    path = _norm_path(path)
    if path.parent == _norm_path(RUN_DIR):
        ensure_run_dir(path.parent)
    else:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    return check_socket_path(path)
