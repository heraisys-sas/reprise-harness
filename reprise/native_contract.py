"""Build-time evidence for the prototype's explicit macOS / Apple framework contract."""
import hashlib
import json
from pathlib import Path
import plistlib
import re
import subprocess
import sys

MINIMUM = '26.0'
BINARIES = ('Reprise', 'Embedding', 'FoundationExplain', 'Vault', 'Presence', 'RelayKey')  # Presence : #438 ; RelayKey : #313
# #314 D6 : actions attendues dans Metadata.appintents, chacune avec un App Shortcut entraîné.
APP_INTENTS = ('RepriseStatusIntent', 'LastDelegationIntent', 'DepositRequestIntent', 'TalkToRepriseIntent')


def check_sdk(version):
    if not re.fullmatch(r'\d+(?:\.\d+){1,2}', version) or int(version.split('.')[0]) < 26:
        raise ValueError('Le build Reprise nécessite le SDK macOS 26 ou ultérieur (Foundation Models).')


def build_version(output):
    section = re.search(r'cmd LC_BUILD_VERSION\n(.*?)(?=Load command|\Z)', output, re.S)
    if section is None:
        raise ValueError('Version minimale Mach-O absente.')
    values = dict(re.findall(r'^\s*(minos|sdk)\s+(\S+)', section[1], re.M))
    if values.get('minos') != MINIMUM or 'sdk' not in values:
        raise ValueError('Minimum macOS du binaire incompatible avec le contrat.')
    check_sdk(values['sdk'])
    return values


def _training(text):
    """Intent name -> number of training phrases, from root.ssu.yaml (fixed processor layout)."""
    result = {}
    for block in re.split(r'^\s*- metadata:\s*$', text, flags=re.M)[1:]:
        name = re.search(r'^\s*name:\s*(\S+)', block, re.M)
        if name is None or name[1] == '+negative':
            continue
        count, depth = 0, None
        for line in block.splitlines():
            indent = len(line) - len(line.lstrip())
            if line.strip() == 'utterances:':
                depth = indent
            elif depth is not None and line.strip():
                item = line.strip().startswith('- ')
                if item and indent >= depth:  # YAML sequences may sit at their key's indent.
                    count += 1
                elif indent <= depth:
                    depth = None
        result[name[1]] = count
    return result


def check_app_intents(app, expected=APP_INTENTS):
    """Fail on the silent outcomes of both processors: no metadata, missing action, empty training."""
    folder = Path(app) / 'Contents/Resources/Metadata.appintents'
    try:
        data = json.loads((folder / 'extract.actionsdata').read_text(encoding='utf-8'))
        training = _training((folder / 'root.ssu.yaml').read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError('Métadonnées App Intents absentes ou illisibles.') from exc
    actions = set(data.get('actions') or {})
    if missing := [name for name in expected if name not in actions]:
        raise ValueError('Actions App Intents absentes : ' + ', '.join(missing))
    if data.get('entities'):
        raise ValueError('Entités App Intents inattendues (D7 : aucune entité indexée).')
    shortcuts = {s.get('actionIdentifier'): s.get('phraseTemplates') or [] for s in data.get('autoShortcuts') or []}
    for name in expected:
        if not any('${applicationName}' in p.get('key', '') for p in shortcuts.get(name, [])):
            raise ValueError(f'App Shortcut sans phrase pour {name}.')
        trained = [count for intent, count in training.items() if intent.rsplit('_', 1)[0] == name]
        if not trained or not all(trained):
            raise ValueError(f'Entraînement Siri vide pour {name}.')
    return {'actions': sorted(expected), 'auto_shortcuts': len(shortcuts),
            'training_phrases': sum(training.values())}


def record(app):
    app = Path(app)
    with (app / 'Contents/Info.plist').open('rb') as handle:
        if plistlib.load(handle).get('LSMinimumSystemVersion') != MINIMUM:
            raise ValueError('Minimum macOS Info.plist incohérent.')
    binaries = {}
    for name in BINARIES:
        binary = app / 'Contents/MacOS' / name
        output = subprocess.check_output(['/usr/bin/otool', '-l', str(binary)], text=True)
        binaries[name] = build_version(output) | {'sha256': hashlib.sha256(binary.read_bytes()).hexdigest()}
    manifest = {'format': 1, 'minimum_macos': MINIMUM, 'binaries': binaries,
                'foundation_models': {'required_for': 'optional_local_synthesis',
                    'model_bundled': False, 'availability_probe': 'Contents/MacOS/FoundationExplain --status'},
                'embedding_framework': 'NaturalLanguage'}
    (app / 'Contents/Resources/native-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    return manifest


if __name__ == '__main__':
    if sys.argv[1] == '--check-sdk':
        check_sdk(sys.argv[2])
    elif sys.argv[1] == '--check-app-intents':
        print(json.dumps(check_app_intents(sys.argv[2])))
    else:
        record(sys.argv[1])
