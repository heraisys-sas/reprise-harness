import os
from pathlib import Path

VERSION = Path(__file__).with_name('VERSION').read_text().strip()


def bundled(root):
    root = Path(root).resolve()
    return root.name == 'helpers' and root.parent.name == 'Resources' and root.parent.parent.name == 'Contents'


def state_location(root, name="state"):
    root = Path(root).resolve()
    # Compat plists anciens : repli de lecture sur AGENT_RESUME_STATE.
    selected = os.environ.get('REPRISE_STATE') or os.environ.get('AGENT_RESUME_STATE')
    if selected:
        return Path(selected).expanduser() if name == 'state' else Path(selected).expanduser() / name
    if not bundled(root):
        return root / name
    return Path.home() / 'Library/Application Support/Reprise' / name


def state_directory(root, name="state"):
    root = Path(root).resolve()
    target = state_location(root, name)
    selected = os.environ.get('REPRISE_STATE') or os.environ.get('AGENT_RESUME_STATE')
    if selected or not bundled(root):
        return target
    legacy = root.parents[3] / name
    if any(legacy.glob('*.sqlite')) and not target.exists():
        raise RuntimeError('État historique détecté près du bundle ; import sauvegardé requis, ou REPRISE_STATE explicite.')
    from state_install import initialized
    if not initialized(target) and not any(target.glob('*.sqlite')) and os.environ.get('REPRISE_ALLOW_NEW_STATE') != '1':
        raise RuntimeError('Initialisation du prototype bloquée : utiliser state-import ou state-init --target explicite (REPRISE_ALLOW_NEW_STATE=1 reste compatible).')
    return target


def native_binary(root, name):
    root = Path(root).resolve()
    if bundled(root):
        return root.parent.parent / 'MacOS' / name
    return root / 'Reprise.app/Contents/MacOS' / name
