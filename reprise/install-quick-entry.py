#!/usr/bin/env python3
"""Write a LaunchAgent plist for the local Claude Desktop Quick Entry server.

The plist only ever points at this checkout (claude_desktop_quick.py) and at
paths under the current user's home. Writing the plist never starts the
server: `launchctl load` is proposed, never executed silently, and an existing
plist is refused unless --force. This keeps every relaunch explicitly
programmed by the operator.
"""
import argparse
import json
import os
from pathlib import Path
import plistlib
import sys
import tempfile

from runtime_paths import QUICK_APPLY_SOCKET

LABEL = 'com.example.reprise.quick-entry'
PLIST_NAME = LABEL + '.plist'
SOURCE = Path(__file__).resolve().parent
SERVER = SOURCE / 'claude_desktop_quick.py'
DEFAULT_SOCKET = QUICK_APPLY_SOCKET  # ~/.reprise/run/quick-entry.sock (#323)
DEFAULT_STATE = SOURCE / 'quick-state'


def plist_settings(*, server, socket_path, state, home):
    """Build the launchd settings for the Quick Entry server, fully explicit."""
    home = Path(home)
    if Path(server).resolve() != SERVER.resolve():
        raise ValueError('Le serveur doit rester dans ce dépôt')
    for path in (Path(socket_path), Path(state)):
        resolved = Path(path).expanduser().resolve()
        if not resolved.is_relative_to(home.resolve()):
            raise ValueError('Les chemins du LaunchAgent doivent rester sous le domicile courant')
    return {
        'Label': LABEL,
        'ProgramArguments': [sys.executable, str(SERVER), '--socket', str(Path(socket_path).expanduser()),
                             '--state', str(Path(state).expanduser())],
        # No RunAtLoad / KeepAlive: the server runs only once explicitly loaded.
        'ProcessType': 'Interactive',
        'StandardOutPath': str(Path(state).expanduser() / 'launchd-out.log'),
        'StandardErrorPath': str(Path(state).expanduser() / 'launchd-error.log'),
    }


def install(*, home=None, socket_path=None, state=None, force=False):
    """Write the plist; refuse to overwrite an existing one without force."""
    home = Path.home() if home is None else Path(home)
    socket_path = DEFAULT_SOCKET if socket_path is None else Path(socket_path)
    state = DEFAULT_STATE if state is None else Path(state)
    target = home / 'Library' / 'LaunchAgents' / PLIST_NAME
    if target.is_symlink():
        raise ValueError(f'{target} est un lien symbolique ; refusé')
    if os.path.lexists(str(target)) and not force:
        raise FileExistsError(f'{target} existe déjà ; utiliser --force pour le remplacer')
    if target.parent.is_symlink():
        raise ValueError(f'{target.parent} est un lien symbolique ; refusé')
    settings = plist_settings(server=SERVER, socket_path=socket_path, state=state,
                              home=home)
    payload = plistlib.dumps(settings, sort_keys=False)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=target.name + '.reprise-', dir=str(target.parent))
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, 'wb') as sink:
            descriptor = None
            sink.write(payload)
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
    return {'changed': True, 'plist': str(target), 'label': LABEL,
            'socket': str(Path(socket_path).expanduser()), 'state': str(Path(state).expanduser()),
            'next_step': f'launchctl load {target}  # explicite, jamais exécuté par ce script'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--socket', default=str(DEFAULT_SOCKET))
    parser.add_argument('--state', default=str(DEFAULT_STATE))
    parser.add_argument('--force', action='store_true',
                        help='remplacer un plist existant')
    parser.add_argument('--home', default=str(Path.home()),
                        help='racine des Library/LaunchAgents (tests uniquement)')
    args = parser.parse_args()
    try:
        result = install(home=args.home, socket_path=args.socket, state=args.state,
                         force=args.force)
    except (ValueError, FileExistsError) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
