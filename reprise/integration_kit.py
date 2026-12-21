"""Shared atomic file, hashing, bundle verification and sealed release staging primitives."""
from contextlib import contextmanager
import contextvars
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile

from app_paths import bundled
from state_install import _sync_directory
from yaml_contract import validate_yaml


def digest(value):
    return hashlib.sha256(value).hexdigest()


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2) + '\n'


def file_hash(path):
    if path.is_symlink():
        raise ValueError(f'Lien symbolique non géré : {path}')
    if path.exists() and not path.is_file():
        raise ValueError(f'Fichier régulier requis : {path}')
    return digest(path.read_bytes()) if path.exists() else None


def atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
        _sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


_OP_CACHE = contextvars.ContextVar('_reprise_op_cache', default=None)


@contextmanager
def operation_cache():
    """Per-operation memoization of immutable bundle and sealed release checks."""
    existing = _OP_CACHE.get()
    if existing is not None:
        yield existing
        return
    cache = {'bundle_info': {}, 'release_checked': set(), 'release_staged': {}, 'backup_inventory': {}}
    token = _OP_CACHE.set(cache)
    try:
        yield cache
    finally:
        _OP_CACHE.reset(token)


def tree_files(root):
    result = {}
    resolved_root = root.resolve()
    for entry in sorted(root.rglob('*')):
        if entry.is_symlink():
            if not entry.resolve().is_relative_to(resolved_root):
                raise ValueError('Lien de payload sortant.')
            result[str(entry.relative_to(root))] = {'symlink': os.readlink(entry)}
        elif entry.is_file():
            with entry.open('rb') as handle:
                result[str(entry.relative_to(root))] = hashlib.file_digest(handle, 'sha256').hexdigest()
    return result


def _entry_to_tree_value(value):
    if isinstance(value, dict):
        if 'symlink' in value:
            return value
        if 'link' in value:
            return {'symlink': value['link']}
        return value['sha256']
    return value


def _entry_regular_hash(value):
    if isinstance(value, dict):
        if 'symlink' in value or 'link' in value:
            raise ValueError('Lien symbolique non géré.')
        return value['sha256']
    return value


def _bundle_info_from_entries(helpers, entries, *, resources_prefix='Contents/Resources/', macos_prefix='Contents/MacOS/', cache_result=False):
    helpers = Path(helpers).resolve()
    payload = json.loads((helpers / 'payload-manifest.json').read_text())
    validate_yaml(helpers, payload)
    runtime = helpers.parent / 'runtime'
    runtime_manifest = json.loads((runtime / 'runtime-manifest.json').read_text())
    if not isinstance(payload.get('runtime'), dict):
        raise ValueError('Construire le bundle avec son runtime Python embarqué avant installation.')
    helpers_prefix = resources_prefix + 'helpers/'
    for name, expected in payload['files'].items():
        if Path(name).name != name:
            raise ValueError('Chemin de payload non supporté.')
        if _entry_regular_hash(entries.get(helpers_prefix + name)) != expected:
            raise ValueError('Payload helpers modifié ; reconstruire le bundle.')
    runtime_prefix = resources_prefix + 'runtime/'
    actual = {}
    for key, value in entries.items():
        if key.startswith(runtime_prefix):
            rel = key[len(runtime_prefix):]
            if rel != 'runtime-manifest.json':
                actual[rel] = _entry_to_tree_value(value)
    if actual != runtime_manifest['files'] or not os.access(runtime / 'bin/python3', os.X_OK):
        raise ValueError('Runtime embarqué altéré ou incomplet.')
    native = helpers.parent / 'native-manifest.json'
    native_evidence = json.loads(native.read_text()) if native.exists() else {}
    for name, observed in native_evidence.get('binaries', {}).items():
        if _entry_regular_hash(entries.get(macos_prefix + name)) != observed['sha256']:
            raise ValueError('Binaire natif modifié ; reconstruire le bundle.')
    identity = digest(encoded({'payload': payload, 'runtime': runtime_manifest, 'native': native_evidence}).encode())
    if cache_result and (cache := _OP_CACHE.get()) is not None:
        cache['bundle_info'][str(helpers)] = (helpers, runtime, identity)
    return helpers, runtime, identity


def bundle_info(root):
    root = Path(root).resolve()
    helpers = root if bundled(root) else root / 'Reprise.app/Contents/Resources/helpers'
    cache = _OP_CACHE.get()
    if cache is not None:
        cached = cache['bundle_info'].get(str(helpers))
        if cached is not None:
            return cached
    payload = json.loads((helpers / 'payload-manifest.json').read_text())
    validate_yaml(helpers, payload)
    runtime = helpers.parent / 'runtime'
    runtime_manifest = json.loads((runtime / 'runtime-manifest.json').read_text())
    if not isinstance(payload.get('runtime'), dict):
        raise ValueError('Construire le bundle avec son runtime Python embarqué avant installation.')
    for name, expected in payload['files'].items():
        if Path(name).name != name:
            raise ValueError('Chemin de payload non supporté.')
        if file_hash(helpers / name) != expected:
            raise ValueError('Payload helpers modifié ; reconstruire le bundle.')
    actual = tree_files(runtime)
    actual.pop('runtime-manifest.json', None)
    if actual != runtime_manifest['files'] or not os.access(runtime / 'bin/python3', os.X_OK):
        raise ValueError('Runtime embarqué altéré ou incomplet.')
    native = helpers.parent / 'native-manifest.json'
    native_evidence = json.loads(native.read_text()) if native.exists() else {}
    for name, observed in native_evidence.get('binaries', {}).items():
        if file_hash(helpers.parent.parent / 'MacOS' / name) != observed['sha256']:
            raise ValueError('Binaire natif modifié ; reconstruire le bundle.')
    identity = digest(encoded({'payload': payload, 'runtime': runtime_manifest, 'native': native_evidence}).encode())
    result = (helpers, runtime, identity)
    if cache is not None:
        cache['bundle_info'][str(helpers)] = result
    return result


def _release_plain_entries(root):
    # Do not follow symlinks: tree_files() checks their targets separately.
    for entry in [root, *root.rglob('*')]:
        if entry.is_symlink():
            continue
        info = entry.stat(follow_symlinks=False)
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise ValueError('Type de fichier non supporté dans la release.')
        yield entry, info


def _release_directory_paths(root):
    return sorted(str(entry.relative_to(root)) for entry, info in _release_plain_entries(root)
                  if entry != root and stat.S_ISDIR(info.st_mode))


def _seal_release(root, keep_root_writable=False):
    # macOS rejects renaming a read-only directory; seal children first.
    for entry, info in sorted(_release_plain_entries(root), key=lambda item: len(item[0].parts), reverse=True):
        if keep_root_writable and entry == root:
            continue
        entry.chmod(stat.S_IMODE(info.st_mode) & ~0o222)


def _restore_directory_writes(root):
    """Allow cleanup of an unpublished staging tree."""
    if not root.exists():
        return
    for entry in [root, *root.rglob('*')]:
        if entry.is_dir() and not entry.is_symlink():
            entry.chmod(stat.S_IMODE(entry.stat(follow_symlinks=False).st_mode) | stat.S_IWUSR)


def _check_release_readonly(root):
    for entry, info in _release_plain_entries(root):
        if stat.S_IMODE(info.st_mode) & 0o222:
            raise ValueError(f'Release publiée modifiable : {entry}')


def _release_check_verified(release):
    evidence = json.loads((release / 'release.json').read_text())
    if evidence.get('format') not in (1, 2):
        raise ValueError('Format de manifeste de release inconnu.')
    actual = tree_files(release)
    actual.pop('release.json', None)
    if actual != evidence['files'] or not os.access(release / 'Contents/Resources/runtime/bin/python3', os.X_OK):
        raise ValueError('Copie installée altérée ; aucune exécution de ce release.')
    if evidence['format'] == 2:
        if evidence.get('immutability') != 'posix-readonly-v1':
            raise ValueError('Politique d’immuabilité de release inconnue.')
        if 'directories' not in evidence:
            raise ValueError('Inventaire des répertoires de release manquant ; manifeste format 2 incomplet.')
        if _release_directory_paths(release) != evidence['directories']:
            raise ValueError('Arborescence de release altérée ; aucune exécution.')
        _check_release_readonly(release)
    return evidence, actual


def release_check(release):
    release = Path(release)
    cache = _OP_CACHE.get()
    if cache is not None and not release.is_symlink() and not release.parent.is_symlink() and release.is_dir():
        resolved = release.resolve()
        key = str(resolved)
        if key in cache['release_checked']:
            if (not (stat.S_IMODE(resolved.stat(follow_symlinks=False).st_mode) & 0o222)
                    and os.access(resolved / 'Contents/Resources/runtime/bin/python3', os.X_OK)):
                return
            cache['release_checked'].discard(key)
    evidence, _ = _release_check_verified(release)
    if cache is not None and evidence['format'] == 2:
        cache['release_checked'].add(str(release.resolve()))


def _sync_file(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError('Fichier régulier requis pour synchronisation.')
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _sync_tree(root):
    """Sync every owned regular file, then directories bottom-up, without following links."""
    directories = [root]
    for path in root.rglob('*'):
        if path.is_symlink():
            continue
        if path.is_dir():
            directories.append(path)
        else:
            _sync_file(path)
    for path in sorted(directories, key=lambda value: len(value.parts), reverse=True):
        _sync_directory(path)


def _runtime_copy_function(runtime, destination):
    """APFS clones regular files on same volume; fallback to shutil.copy2."""
    if sys.platform != 'darwin' or runtime.stat().st_dev != destination.stat().st_dev:
        return shutil.copy2
    try:
        import ctypes
        clone = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True).clonefile
        clone.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int)
        clone.restype = ctypes.c_int
    except (OSError, AttributeError):
        return shutil.copy2

    def copy(source, target):
        if clone(os.fsencode(source), os.fsencode(target), 0) == 0:
            return target
        code = ctypes.get_errno()
        if code not in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV, errno.ENOSYS):
            raise OSError(code, os.strerror(code), os.fspath(target))
        if os.path.lexists(target):
            raise ValueError('Clonage APFS incomplet ; aucun remplacement implicite.')
        return shutil.copy2(source, target)

    return copy


def stage_release(helpers, runtime, release):
    payload = json.loads((helpers / 'payload-manifest.json').read_text())
    validate_yaml(helpers, payload)
    if release.is_symlink() or release.parent.is_symlink():
        raise ValueError('Destination de release symbolique refusée.')
    cache = _OP_CACHE.get()
    if release.exists():
        resolved_release = release.resolve()
        key = str(resolved_release)
        if cache is not None and cache['release_staged'].get(key) == (str(helpers.resolve()), release.name):
            if (resolved_release.is_dir()
                    and not (stat.S_IMODE(resolved_release.stat(follow_symlinks=False).st_mode) & 0o222)
                    and os.access(resolved_release / 'Contents/Resources/runtime/bin/python3', os.X_OK)):
                return
            cache['release_staged'].pop(key, None)
        evidence, actual = _release_check_verified(release)
        target_helpers = release / 'Contents/Resources/helpers'
        target_payload = json.loads((target_helpers / 'payload-manifest.json').read_text())
        if target_payload != payload:
            raise ValueError('Release existante différente du payload demandé.')
        validate_yaml(target_helpers, target_payload)
        if _bundle_info_from_entries(target_helpers, actual)[2] != release.name:
            raise ValueError('Identité de release différente du plan.')
        _sync_tree(release)
        _sync_directory(release.parent)
        _sync_directory(release.parent.parent)
        if cache is not None and evidence['format'] == 2:
            cache['release_checked'].add(key)
            cache['release_staged'][key] = (str(helpers.resolve()), release.name)
        return
    release.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _sync_directory(release.parent.parent)
    with tempfile.TemporaryDirectory(prefix='.release-', dir=release.parent) as temporary:
        stage = Path(temporary) / 'release'
        resources = stage / 'Contents/Resources'
        helper_target = resources / 'helpers'
        helper_target.mkdir(parents=True)
        for name in list(payload['files']) + ['payload-manifest.json']:
            if Path(name).name != name:
                raise ValueError('Chemin de payload non supporté.')
            shutil.copyfile(helpers / name, helper_target / name)
        if payload.get('vendor_yaml'):
            target_yaml = helper_target / 'vendor/yaml'
            target_yaml.mkdir(parents=True)
            for name in payload['vendor_yaml']:
                shutil.copyfile(helpers / 'vendor/yaml' / name, target_yaml / name)
        if json.loads((helper_target / 'payload-manifest.json').read_text()) != payload:
            raise ValueError('Manifeste modifié pendant la copie.')
        validate_yaml(helper_target, payload)
        shutil.copytree(runtime, resources / 'runtime', symlinks=True,
                        copy_function=_runtime_copy_function(runtime, resources))
        if (helpers.parent / 'native-manifest.json').is_file():
            shutil.copyfile(helpers.parent / 'native-manifest.json', resources / 'native-manifest.json')
        native = helpers.parent.parent / 'MacOS'
        if native.is_dir():
            shutil.copytree(native, stage / 'Contents/MacOS')
        stage_files = tree_files(stage)
        if _bundle_info_from_entries(helper_target, stage_files)[2] != release.name:
            raise ValueError('Identité du bundle différente du plan ; publication refusée.')
        atomic(stage / 'release.json', encoded({'format': 2, 'immutability': 'posix-readonly-v1',
                                                'directories': _release_directory_paths(stage),
                                                'files': stage_files}))
        try:
            _seal_release(stage, keep_root_writable=True)
            _sync_tree(stage)
            stage.rename(release)
            # Seal root after rename; macOS rejects renaming a read-only directory.
            release.chmod(stat.S_IMODE(release.stat().st_mode) & ~0o222)
            _sync_directory(release)
        finally:
            if stage.exists():
                _restore_directory_writes(stage)
        _sync_directory(release.parent)
    release_check(release)
    if cache is not None:
        cache['release_staged'][str(release.resolve())] = (str(helpers.resolve()), release.name)


def plans_match(current, planned):
    """Compare a recomputed integration plan to its sealed preview (#580).

    Allow only release_present flipping False -> True (shared release published
    by an earlier step in the same combined update); every other drift refuses.
    """
    if current == planned:
        return True
    if not (current.get('release_present') and not planned.get('release_present')):
        return False
    ignored = ('fingerprint', 'release_present', 'changed')
    return ({k: v for k, v in current.items() if k not in ignored}
            == {k: v for k, v in planned.items() if k not in ignored})
