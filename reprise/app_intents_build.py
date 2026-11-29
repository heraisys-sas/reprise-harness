"""App Intents build steps for native-install (#314 D6): const values, metadata, NL training.

Both Apple processors may exit 0 without producing anything; native_contract.check_app_intents
is therefore run here and fails the build on an empty result.
"""
import json
from pathlib import Path
import plistlib
import subprocess
import sys

import native_contract

MODULE = 'Reprise'
BUNDLE_ID = 'local.agent-resume.native'


def tool(name):
    return Path(subprocess.check_output(['xcrun', '--find', name], text=True).strip())


def toolchain():
    # Same toolchain as the swiftc that compiled Reprise: AppIntents.json must match it.
    return tool('swiftc').parent.parent.parent


def protocols(chain):
    path = chain / 'usr/share/swift/SwiftConstantValues/AppIntents.json'
    values = json.loads(path.read_text(encoding='utf-8')).get('constValueProtocols')
    if not isinstance(values, list) or not {'AppIntent', 'AppShortcutsProvider'} <= set(values):
        raise ValueError('Liste des protocoles App Intents absente ou invalide.')
    return values


def output_map(work, sources):
    """Per-file object and const-values outputs: a single -emit-const-values-path emits nothing without -wmo."""
    objects = Path(work) / 'objects'
    result = {}
    for index, source in enumerate(sources):
        stem = f'{index:02d}-{Path(source).stem}'
        result[str(source)] = {'object': str(objects / (stem + '.o')),
                               'const-values': str(objects / (stem + '.swiftconstvalues'))}
    return result


def prepare(work, sources):
    work = Path(work)
    (work / 'objects').mkdir(parents=True, exist_ok=True)
    (work / 'protocols.json').write_text(json.dumps(protocols(toolchain())), encoding='utf-8')
    (work / 'ofm.json').write_text(json.dumps(output_map(work, sources)), encoding='utf-8')


def process(app, work, target, sources):
    app, work = Path(app), Path(work)
    info = app / 'Contents/Info.plist'
    with info.open('rb') as handle:
        if plistlib.load(handle).get('CFBundleDevelopmentRegion') != 'fr':
            raise ValueError('Info.plist sans CFBundleDevelopmentRegion=fr : entraînement Siri vide.')
    mapping = json.loads((work / 'ofm.json').read_text(encoding='utf-8'))
    constants = [entry['const-values'] for entry in mapping.values()]
    missing = [c for c in constants if not Path(c).is_file()]
    if missing:
        raise ValueError(f'Valeurs constantes non émises : {len(missing)} fichier(s).')
    (work / 'sources.list').write_text(''.join(f'{s}\n' for s in sources), encoding='utf-8')
    (work / 'const.list').write_text(''.join(f'{c}\n' for c in constants), encoding='utf-8')
    resources = app / 'Contents/Resources'
    resources.mkdir(parents=True, exist_ok=True)
    chain = toolchain()
    sdk = subprocess.check_output(['xcrun', '--sdk', 'macosx', '--show-sdk-path'], text=True).strip()
    xcode = subprocess.check_output(['xcodebuild', '-version'], text=True).splitlines()
    version = next((s.removeprefix('Build version ').strip() for s in xcode if s.startswith('Build version ')), '')
    if not version:
        raise ValueError('Version Xcode introuvable.')
    deployment = target.rsplit('macosx', 1)[1]
    subprocess.run([str(tool('appintentsmetadataprocessor')), '--output', str(resources), '--toolchain-dir', str(chain),
                    '--module-name', MODULE, '--sdk-root', sdk, '--xcode-version', version,
                    '--platform-family', 'macOS', '--deployment-target', deployment, '--target-triple', target,
                    '--source-file-list', str(work / 'sources.list'),
                    '--swift-const-vals-list', str(work / 'const.list'), '--force'], check=True)
    training = work / 'nl-training'
    training.mkdir(exist_ok=True)
    subprocess.run([str(tool('appintentsnltrainingprocessor')),
                    '--extracted-metadata-path', str(resources / 'Metadata.appintents'),
                    '--infoplist-path', str(info), '--temp-dir-path', str(training),
                    '--bundle-id', BUNDLE_ID, '--product-path', str(resources)], check=True)
    return native_contract.check_app_intents(app)


if __name__ == '__main__':
    command, args = sys.argv[1], sys.argv[2:]
    if command == 'prepare':
        prepare(args[0], args[1:])
    elif command == 'process':
        print(json.dumps(process(args[0], args[1], args[2], args[3:]), ensure_ascii=False))
    else:
        sys.exit('Usage: app_intents_build.py prepare WORK SOURCE... | process APP WORK TARGET SOURCE...')
