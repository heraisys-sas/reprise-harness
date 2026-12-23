#!/usr/bin/env python3
"""Managed app clones: frozen, re-identified copies of ChatGPT/Claude Desktop.

Contrat APP-CLONES-CONTRACT.md : chaque clone vit dans ~/Applications sous
une identité de bundle propre, version gelée (auto-update de SON identité
désactivé), originale /Applications jamais mutée. Les opérations suivent la
logique gérée : inspect / plan / apply / verify, avec manifeste local
(`~/Library/Application Support/Reprise/app-clones.json`). Le branchement
comme composant managed_update est prévu avec la release ; ce module porte
déjà la même sémantique et un CLI complet.
"""
import argparse
import json
import os
import plistlib
import shutil
import stat
import subprocess
import time
from pathlib import Path

CLONES_HOME = Path.home() / 'Applications'
MANIFEST_PATH = Path.home() / 'Library/Application Support/Reprise/app-clones.json'
MIN_FREE_BYTES = 2 * 1024 * 1024 * 1024

CLONES = {
    'rechatgpt': {
        'source': Path('/Applications/ChatGPT.app'),
        'target': CLONES_HOME / 'ReChatGPT.app',
        'bundle_id': 'com.reprise.rechatgpt',
        'display_name': 'ReChatGPT',
        'kind': 'clone',
        # Le holder ChatGPT (socket CDP) garde la copie lancée en arrière-plan (#543).
        'holder': 'chatgpt',
        # La copie remet SUEnableAutomaticChecks à vrai à chaque lancement, mais
        # Sparkle refuse de la remplacer : ce réglage n'est pas un défaut, seule
        # une dérive de version l'est (décision opérateur 19/12, #584).
        'updates_tolerated': True,
        # Seul module qui charge Sparkle (N-API, hors asar) : la copie le retire,
        # l'app désactive alors son updater sans erreur (essai réel, #586).
        'updater_module': 'Contents/Resources/native/sparkle.node',
    },
    'reclaude': {
        'source': Path('/Applications/Claude.app'),
        'target': CLONES_HOME / 'ReClaude.app',
        'bundle_id': 'com.anthropic.claudefordesktop.reprise',
        'display_name': 'ReClaude',
        'kind': 'patched',
    },
}


def _plist(app):
    return Path(app) / 'Contents' / 'Info.plist'


def _read_plist(app):
    with open(_plist(app), 'rb') as handle:
        return plistlib.load(handle)


def _executable(app):
    plist = _read_plist(app)
    return Path(app) / 'Contents' / 'MacOS' / plist.get('CFBundleExecutable', 'App')


def _version(app):
    try:
        return _read_plist(app).get('CFBundleShortVersionString', '')
    except (OSError, plistlib.InvalidFileException):
        return None


def _signature_valid(app):
    try:
        done = subprocess.run(['codesign', '--verify', '--deep', str(app)],
                              capture_output=True, timeout=300)
        return done.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _running_pid(target):
    """Authentic PID by executable path, None if absent, or 'unknown' on probe error."""
    try:
        exe = str(_executable(target))
        done = subprocess.run(['pgrep', '-f', exe], capture_output=True, text=True,
                              timeout=15)
        if done.returncode == 1:
            return None
        if done.returncode != 0:
            return 'unknown'
        pids = [line for line in done.stdout.split() if line.strip().isdigit()]
        for pid in pids:
            try:
                running = subprocess.run(['ps', '-p', pid, '-o', 'command='],
                                         capture_output=True, text=True, timeout=15)
                if running.returncode != 0:
                    return 'unknown'
                # argv[0] seulement : le holder ChatGPT porte ce chemin en
                # argument (--binary) sans être la copie elle-même (#543).
                if running.stdout.strip().startswith(exe):
                    return int(pid)
            except (OSError, subprocess.TimeoutExpired, ValueError):
                return 'unknown'
    except (OSError, subprocess.TimeoutExpired):
        return 'unknown'
    return None


def _defaults_writer(bundle_id, key, value):
    subprocess.run(['defaults', 'write', bundle_id, key, '-bool', str(value).lower()],
                   capture_output=True, text=True, timeout=30, check=True)


def _su_state(bundle_id):
    try:
        done = subprocess.run(['defaults', 'read', bundle_id, 'SUEnableAutomaticChecks'],
                              capture_output=True, text=True, timeout=30)
        return done.stdout.strip() == '0'
    except (OSError, subprocess.TimeoutExpired):
        return False


def _sign(app):
    subprocess.run(['codesign', '--force', '--deep', '--sign', '-', str(app)],
                   capture_output=True, text=True, timeout=900, check=True)


def _set_identity(app, spec):
    path = _plist(app)
    with open(path, 'rb') as handle:
        plist = plistlib.load(handle)
    if spec['kind'] == 'patched':
        # Electron uses CFBundleName to locate the original nested helper apps.
        source_name = _read_plist(spec['source']).get('CFBundleName')
        if source_name is None:
            plist.pop('CFBundleName', None)
        else:
            plist['CFBundleName'] = source_name
    else:
        plist['CFBundleName'] = spec['display_name']
    plist['CFBundleDisplayName'] = spec['display_name']
    plist['CFBundleIdentifier'] = spec['bundle_id']
    with open(path, 'wb') as handle:
        plistlib.dump(plist, handle)


def _holder_call(holder, cmd):
    """Relais qui garde une copie lancée : seul 'chatgpt' existe (#543)."""
    if holder != 'chatgpt':
        return None
    import chatgpt_desktop_pipe
    return chatgpt_desktop_pipe.holder_command(cmd)


def _clone_source(source, target):
    """APFS clonefile via cp -c ; repli copie profonde si le volume refuse."""
    done = subprocess.run(['cp', '-c', '-R', str(source), str(target)],
                          capture_output=True, text=True, timeout=600)
    if done.returncode != 0:
        shutil.copytree(source, target, symlinks=True)


# #581 : espace disque réel des copies. Un clone APFS (cp -c) partage ses blocs avec
# l'original ; seuls les blocs réécrits (Info.plist, signature, patch) lui sont propres.
# getattrlist(ATTR_CMNEXT_PRIVATESIZE) donne ces octets propres, fichier par fichier.
EXTRA_COPIES = {'remetaai': CLONES_HOME / 'ReMetaAI.app'}  # copie construite par metaai_reprise_build
_ATTR_CMN_RETURNED_ATTRS = 0x80000000
_ATTR_CMNEXT_PRIVATESIZE = 0x00000008
_ATTR_CMNEXT_EXT_FLAGS = 0x00000200
_FSOPT_NOFOLLOW = 0x00000001
_FSOPT_ATTR_CMN_EXTENDED = 0x00000020
_EF_MAY_SHARE_BLOCKS = 0x00000001


def _private_size_probe():
    """Fonction path -> (octets propres, partage possible) ou None ; None si getattrlist manque."""
    try:
        import ctypes
        import struct
        getattrlist = ctypes.CDLL(None, use_errno=True).getattrlist
    except (OSError, AttributeError):
        return None

    class _AttrList(ctypes.Structure):
        _fields_ = [('bitmapcount', ctypes.c_ushort), ('reserved', ctypes.c_uint16),
                    ('commonattr', ctypes.c_uint32), ('volattr', ctypes.c_uint32),
                    ('dirattr', ctypes.c_uint32), ('fileattr', ctypes.c_uint32),
                    ('forkattr', ctypes.c_uint32)]

    request = _AttrList(5, 0, _ATTR_CMN_RETURNED_ATTRS, 0, 0, 0,
                        _ATTR_CMNEXT_PRIVATESIZE | _ATTR_CMNEXT_EXT_FLAGS)
    buffer = ctypes.create_string_buffer(64)

    def probe(path):
        if getattrlist(os.fsencode(path), ctypes.byref(request), buffer, len(buffer),
                       _FSOPT_NOFOLLOW | _FSOPT_ATTR_CMN_EXTENDED) != 0:
            return None
        # length, puis attribute_set_t (5 x u32) ; les attributs suivent dans l'ordre des bits.
        returned_fork = struct.unpack_from('<6I', buffer, 0)[5]
        offset, private, flags = 24, None, 0
        if returned_fork & _ATTR_CMNEXT_PRIVATESIZE:
            private = struct.unpack_from('<q', buffer, offset)[0]
            offset += 8
        if returned_fork & _ATTR_CMNEXT_EXT_FLAGS:
            flags = struct.unpack_from('<Q', buffer, offset)[0]
        return None if private is None else (private, bool(flags & _EF_MAY_SHARE_BLOCKS))

    return probe


def disk_footprint(app, probe=None):
    """Espace d'une copie : alloué, propre (en plus de l'original), partagé, nature APFS.

    apfs : 'clone' (des fichiers partagent des blocs avec l'original ; ceux que la
    ré-identification et la signature réécrivent ne les partagent plus), 'copy' (aucun
    partage) ou 'unknown' (mesure impossible : volume non APFS ou attribut absent).
    """
    app = Path(app)
    if not app.is_dir():
        return None
    probe = probe if probe is not None else _private_size_probe()
    allocated = private = files = sharing = unmeasured = 0
    for root, _dirs, names in os.walk(app):
        for name in names:
            path = os.path.join(root, name)
            try:
                info = os.lstat(path)
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            files += 1
            size = info.st_blocks * 512
            allocated += size
            measured = probe(path) if probe else None
            if measured is None:
                unmeasured += 1
                private += size
                continue
            private += min(measured[0], size) if size else measured[0]
            sharing += measured[1]
    if unmeasured:
        apfs = 'unknown'
    else:
        apfs = 'clone' if sharing else 'copy'
    return {'allocated_bytes': allocated, 'private_bytes': private,
            'shared_bytes': max(allocated - private, 0), 'files': files, 'apfs': apfs}


def with_disk(state, specs=None, extra=None):
    """Ajoute 'disk' à chaque copie présente de clone-inspect (#581) ; plan et verify n'en ont pas besoin."""
    specs = specs if specs is not None else CLONES
    extra = extra if extra is not None else EXTRA_COPIES
    probe = _private_size_probe()
    for name, row in state.items():
        if isinstance(row, dict) and name in specs and row.get('present'):
            row['disk'] = disk_footprint(specs[name]['target'], probe)
    for name, target in extra.items():
        state.setdefault(name, {})['disk'] = disk_footprint(target, probe)
    return state


def _load_manifest(path=MANIFEST_PATH):
    if not Path(path).exists():
        return {'clones': {}}
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) and 'clones' in data else {'clones': {}}
    except (OSError, ValueError):
        return {'clones': {}}


def _save_manifest(manifest, path=MANIFEST_PATH):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(path, 'w', encoding='utf-8') as handle:
        json.dump(manifest, handle, sort_keys=True, ensure_ascii=False, indent=1)


def inventory(home=CLONES_HOME, *, specs=None, manifest_path=MANIFEST_PATH,
              defaults_state=_su_state):
    """État par clone : présence, versions, identité, signature, auto-update."""
    specs = specs if specs is not None else CLONES
    manifest = _load_manifest(manifest_path)
    out = {}
    for name, spec in specs.items():
        source, target = Path(spec['source']), Path(spec['target'])
        frozen = manifest['clones'].get(name, {})
        row = {'present': target.is_dir(), 'kind': spec['kind'],
               'source_version': _version(source) if source.is_dir() else None,
               'target_version': _version(target) if target.is_dir() else None,
               'frozen_version': frozen.get('version'),
               'frozen_at': frozen.get('frozen_at'),
               'bundle_id_ok': None, 'display_name_ok': None, 'bundle_name_ok': None,
               'signature_valid': None, 'su_off': None, 'running_pid': None,
               'upstream_newer': None, 'updater_removed': None}
        if row['present']:
            try:
                plist = _read_plist(target)
                row['bundle_id_ok'] = plist.get('CFBundleIdentifier') == spec['bundle_id']
                row['display_name_ok'] = plist.get('CFBundleDisplayName') == spec['display_name']
                if spec['kind'] == 'patched':
                    if row['source_version'] is not None:
                        source_name = _read_plist(source).get('CFBundleName')
                        row['bundle_name_ok'] = plist.get('CFBundleName') == source_name
                else:
                    row['bundle_name_ok'] = plist.get('CFBundleName') == spec['display_name']
            except (OSError, plistlib.InvalidFileException):
                row['bundle_id_ok'] = row['display_name_ok'] = False
            row['signature_valid'] = _signature_valid(target)
            row['su_off'] = defaults_state(spec['bundle_id'])
            if spec.get('updater_module'):
                row['updater_removed'] = not os.path.lexists(target / spec['updater_module'])
            row['running_pid'] = _running_pid(target)
            if row['source_version'] and row['frozen_version'] and \
                    row['source_version'] != row['frozen_version']:
                row['upstream_newer'] = True
        issues = []
        if not row['present']:
            issues.append('clone')
        else:
            if any(row[key] is False for key in ('bundle_id_ok', 'display_name_ok', 'bundle_name_ok')):
                issues.append('identity')
            if row['signature_valid'] is False:
                issues.append('sign')
            if row['updater_removed'] is False:
                issues.append('updater-off')
            if row['su_off'] is False and not spec.get('updates_tolerated'):
                issues.append('update-off')
            if row['upstream_newer']:
                issues.append('refresh')
        row['issues'] = issues
        out[name] = row
    return out


def plan(home=CLONES_HOME, *, specs=None, manifest_path=MANIFEST_PATH):
    """Actions par clone, dans l'ordre d'exécution d'apply."""
    specs = specs if specs is not None else CLONES
    state = inventory(home, specs=specs, manifest_path=manifest_path)
    out = {}
    for name, row in state.items():
        actions = []
        for issue in row['issues']:
            if issue == 'clone':
                actions += ['clone', 'identity', 'updater-off', 'sign', 'update-off']
            elif issue == 'identity':
                actions += ['identity', 'sign']
            elif issue == 'sign':
                actions.append('sign')
            elif issue == 'updater-off':
                actions += ['updater-off', 'sign']
            elif issue == 'update-off':
                actions.append('update-off')
            elif issue == 'refresh':
                actions += ['refresh', 'clone', 'identity', 'updater-off', 'sign', 'update-off']
            if issue in ('clone', 'refresh') or not row['frozen_version']:
                actions.append('freeze-record')
        out[name] = _for_spec(_dedupe_keep_last(actions), specs[name])
    return out


def _for_spec(actions, spec):
    """Retire 'updater-off' d'une copie sans module de mise à jour déclaré (#586)."""
    return [a for a in actions if a != 'updater-off' or spec.get('updater_module')]


def _dedupe_keep_last(actions):
    """Une action par étape, à sa dernière place (update-off après refresh, #543)."""
    last = {action: index for index, action in enumerate(actions)}
    return [action for index, action in enumerate(actions) if last[action] == index]


FULL_REGENERATION = ['refresh', 'clone', 'identity', 'updater-off', 'sign', 'update-off', 'freeze-record']


def apply(home=CLONES_HOME, names=None, *, specs=None, manifest_path=MANIFEST_PATH,
          defaults_writer=_defaults_writer, force=False, holder_call=_holder_call):
    """Exécute les actions planifiées ; ne touche jamais l'originale.

    force (#543, bouton « Régénérer ») : une copie kind='clone' est régénérée
    entièrement, même conforme. Une copie 'patched' (ReClaude) garde son plan de
    réparation : la régénérer sans desktop_patch casserait Quick Apply.
    """
    specs = specs if specs is not None else CLONES
    names = list(specs) if names is None else list(names)
    planned = plan(home, specs=specs, manifest_path=manifest_path)
    manifest = _load_manifest(manifest_path)
    receipt = {}
    for name in names:
        spec = specs[name]
        actions = planned.get(name, [])
        if force and spec['kind'] == 'clone':
            actions = _for_spec(FULL_REGENERATION if Path(spec['target']).is_dir() else FULL_REGENERATION[1:], spec)
        if not actions:
            receipt[name] = {'actions': [], 'status': 'nothing_to_do'}
            continue
        source, target = Path(spec['source']), Path(spec['target'])
        row = receipt[name] = {'actions': actions, 'status': 'applied', 'steps': [], 'forced': bool(force and spec['kind'] == 'clone')}
        if not source.is_dir():
            row['status'] = 'refused'
            row['reason'] = 'source_missing'
            continue
        released = False
        if 'refresh' in actions and target.is_dir():
            pid = _running_pid(target)
            if isinstance(pid, int) and spec.get('holder'):
                # La copie tourne sous le holder : il la rend, puis la relancera.
                reply = holder_call(spec['holder'], 'release')
                if isinstance(reply, dict) and reply.get('status') == 'released':
                    released = True
                    row['steps'].append('holder_released')
                    for _ in range(20):
                        pid = _running_pid(target)
                        if pid is None:
                            break
                        time.sleep(0.5)
            if pid == 'unknown':
                row['status'] = 'refused'
                row['reason'] = 'target_state_unknown'
                _relaunch_holder(row, spec, released, holder_call)
                continue
            if pid is not None:
                row['status'] = 'refused'
                row['reason'] = f'target_running:{pid}'
                _relaunch_holder(row, spec, released, holder_call)
                continue
            shutil.rmtree(target)
            row['steps'].append('old_clone_removed')
        if row['status'] != 'applied':
            continue
        free = (Path(home).mkdir(parents=True, exist_ok=True),
                shutil.disk_usage(home).free)[1]
        if free < MIN_FREE_BYTES:
            row['status'] = 'refused'
            row['reason'] = 'disk_low'
            _relaunch_holder(row, spec, released, holder_call)
            continue
        for action in actions:
            if action == 'clone':
                if target.exists():
                    row['steps'].append('clone_skipped')
                    continue
                _clone_source(source, target)
                row['steps'].append('clone')
            elif action == 'identity':
                _set_identity(target, spec)
                row['steps'].append('identity')
            elif action == 'updater-off':
                # Retiré de la copie seulement (clone APFS : l'original garde ses blocs).
                module = target / spec['updater_module']
                if os.path.lexists(module):
                    module.unlink()
                row['steps'].append('updater-off')
            elif action == 'sign':
                _sign(target)
                row['steps'].append('sign')
            elif action == 'update-off':
                defaults_writer(spec['bundle_id'], 'SUEnableAutomaticChecks', False)
                defaults_writer(spec['bundle_id'], 'SUAutomaticallyUpdate', False)
                row['steps'].append('update-off')
            elif action == 'freeze-record':
                manifest['clones'][name] = {
                    'version': _version(target), 'upstream_version': _version(source),
                    'bundle_id': spec['bundle_id'], 'frozen_at': time.time()}
                row['steps'].append('freeze-record')
        _save_manifest(manifest, manifest_path)
        row['target_version'] = _version(target) if target.is_dir() else None
        _relaunch_holder(row, spec, released, holder_call)
    return receipt


def _relaunch_holder(row, spec, released, holder_call):
    if not released:
        return
    reply = holder_call(spec['holder'], 'ensure')
    if isinstance(reply, dict) and reply.get('status') == 'ready':
        row['steps'].append('holder_relaunched')
    else:
        row['holder_relaunch'] = 'not_confirmed'


def verify(home=CLONES_HOME, *, specs=None, manifest_path=MANIFEST_PATH,
           defaults_state=_su_state):
    """Post-conditions : identité, signature, SU off, gel cohérent."""
    state = inventory(home, specs=specs, manifest_path=manifest_path,
                      defaults_state=defaults_state)
    manifest = _load_manifest(manifest_path)
    ok = True
    out = {}
    for name, row in state.items():
        problems = list(row['issues'])
        frozen = manifest['clones'].get(name)
        # Le gel (manifeste) ne concerne que kind='clone' (#256) : une app
        # patched saine est volontairement re-signée à chaque montée Desktop.
        if row['present'] and frozen is None and row['kind'] == 'clone':
            problems.append('not_frozen')
        if frozen is not None and row['present'] and \
                frozen.get('version') not in (row['target_version'], None):
            problems.append('manifest_version_mismatch')
        out[name] = {'ok': not problems, 'problems': problems}
        ok = ok and not problems
    return {'ok': ok, 'clones': out}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    for cmd in ('inspect', 'plan', 'verify'):
        sub.add_parser(cmd)
    apply_parser = sub.add_parser('apply')
    apply_parser.add_argument('names', nargs='*', help='clones ciblés (défaut: tous)')
    apply_parser.add_argument('--force', action='store_true', help='régénère entièrement une copie, même conforme (#543)')
    args = parser.parse_args(argv)
    if args.action == 'inspect':
        out = with_disk(inventory())
    elif args.action == 'plan':
        out = plan()
    elif args.action == 'apply':
        out = apply(names=args.names or None, force=args.force)
    else:
        out = verify()
    print(json.dumps(out, sort_keys=True, ensure_ascii=False, indent=1))
    # Revue (MINEUR S9-C2) : même contrat que les familles *-integration-* —
    # exit 1 si refus/échec déclaré ('ok' faux), exit 0 sinon.
    return 1 if out.get('ok') is False else 0


if __name__ == '__main__':
    import sys
    sys.exit(main())
