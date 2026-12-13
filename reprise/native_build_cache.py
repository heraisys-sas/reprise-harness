"""Build-time-only cache for compiled Swift binaries and App Intents metadata."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import native_contract
import package_runtime

DEFAULT_MAX_ENTRIES = 32
DEFAULT_MAX_BYTES = 512 * 1024 * 1024


def _sha256(path):
    with Path(path).open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def _resolve_cache_dir(cache_dir=None):
    if cache_dir is False:
        return None
    if cache_dir is not None:
        return Path(cache_dir).expanduser()
    env_value = os.environ.get('REPRISE_NATIVE_CACHE')
    if env_value is not None:
        stripped = env_value.strip()
        if stripped.lower() in ('off', '0', 'false', 'none'):
            return None
        if stripped:
            return Path(stripped).expanduser()
    return Path(__file__).resolve().parent / 'builds/.native-cache'


def _relative_key(root, path):
    resolved_root = Path(root).resolve()
    resolved_path = Path(path).resolve()
    try:
        return resolved_path.relative_to(resolved_root).as_posix()
    except ValueError:
        return resolved_path.name


def compute_key(root, info_plist, target, sdk_version, swift_sources):
    root = Path(root).resolve()
    sources = {}
    all_paths = list(swift_sources) + [
        root / 'swift/Embedding.swift',
        root / 'swift/FoundationExplain.swift',
        root / 'swift/Vault.swift',
        root / 'swift/Presence.swift',
    ]
    for path in all_paths:
        p = Path(path)
        if p.is_symlink() or not p.is_file():
            raise ValueError(f'Source Swift invalide : {p}')
        sources[_relative_key(root, p)] = _sha256(p)
    scripts = {}
    for name in ('app_intents_build.py', 'native_contract.py', 'native_build_cache.py', 'native-install'):
        script_path = root / name
        if script_path.is_file():
            scripts[name] = _sha256(script_path)
    swiftc_version = subprocess.check_output(['swiftc', '--version'], text=True).strip()
    payload = {
        'format': 1,
        'target': target,
        'sdk_version': sdk_version,
        'swiftc_version': swiftc_version,
        'signing_identity': os.environ.get('REPRISE_SIGNING_IDENTITY', ''),
        'info_plist_sha256': _sha256(info_plist),
        'build_scripts': scripts,
        'swift_sources': dict(sorted(sources.items())),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode('utf-8')).hexdigest()


def _tree_hashes(folder):
    folder = Path(folder)
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError(f'Répertoire invalide : {folder}')
    files = {}
    for entry in sorted(folder.rglob('*')):
        if entry.is_symlink():
            raise ValueError(f'Lien symbolique interdit dans le cache natif : {entry}')
        if entry.is_file():
            files[entry.relative_to(folder).as_posix()] = _sha256(entry)
    return files


def _valid_entry(entry, key):
    manifest_path = entry / 'cache-manifest.json'
    macos_dir = entry / 'MacOS'
    metadata_dir = entry / 'Metadata.appintents'
    if (entry.is_symlink() or not entry.is_dir() or manifest_path.is_symlink()
            or not manifest_path.is_file() or macos_dir.is_symlink() or not macos_dir.is_dir()
            or metadata_dir.is_symlink() or not metadata_dir.is_dir()):
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if (not isinstance(manifest, dict) or manifest.get('format') != 1 or manifest.get('key') != key
            or set(manifest.get('binaries') or {}) != set(native_contract.BINARIES)
            or not isinstance(manifest.get('metadata_files'), dict) or not manifest['metadata_files']):
        return None
    for name, expected in manifest['binaries'].items():
        binary = macos_dir / name
        if binary.is_symlink() or not binary.is_file() or _sha256(binary) != expected:
            return None
    try:
        observed_metadata = _tree_hashes(metadata_dir)
    except ValueError:
        return None
    if observed_metadata != manifest['metadata_files']:
        return None
    return manifest


def restore(key, app, cache_dir=None):
    cache_root = _resolve_cache_dir(cache_dir)
    if cache_root is None or not cache_root.is_dir():
        return False
    cache_root = cache_root.resolve()
    entry = cache_root / key
    if not entry.is_dir():
        return False
    app = Path(app).resolve()
    macos_dst = app / 'Contents/MacOS'
    metadata_dst = app / 'Contents/Resources/Metadata.appintents'
    with (cache_root / '.cache.lock').open('a+') as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_SH)
        manifest = _valid_entry(entry, key)
        if manifest is None:
            return False
        macos_dst.mkdir(parents=True, exist_ok=True)
        copy_fn = package_runtime._cow_copy_function(entry / 'MacOS', macos_dst)
        for name in native_contract.BINARIES:
            src = entry / 'MacOS' / name
            dst = macos_dst / name
            if dst.exists() or dst.is_symlink():
                dst.unlink()
            copy_fn(src, dst)
            shutil.copymode(src, dst)
        if metadata_dst.exists() or metadata_dst.is_symlink():
            if metadata_dst.is_dir() and not metadata_dst.is_symlink():
                shutil.rmtree(metadata_dst)
            else:
                metadata_dst.unlink()
        metadata_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(entry / 'Metadata.appintents', metadata_dst, symlinks=False,
                        copy_function=package_runtime._cow_copy_function(entry / 'Metadata.appintents', metadata_dst.parent))
    try:
        native_contract.check_app_intents(app)
    except (OSError, ValueError):
        for name in native_contract.BINARIES:
            (macos_dst / name).unlink(missing_ok=True)
        if metadata_dst.is_dir() and not metadata_dst.is_symlink():
            shutil.rmtree(metadata_dst)
        return False
    return True


def store(key, app, cache_dir=None):
    cache_root = _resolve_cache_dir(cache_dir)
    if cache_root is None:
        return False
    cache_root.mkdir(parents=True, exist_ok=True)
    cache_root = cache_root.resolve()
    app = Path(app).resolve()
    macos_src = app / 'Contents/MacOS'
    metadata_src = app / 'Contents/Resources/Metadata.appintents'
    with (cache_root / '.cache.lock').open('a+') as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        entry = cache_root / key
        if _valid_entry(entry, key) is not None:
            return True
        stage = Path(tempfile.mkdtemp(prefix='.stage-', dir=cache_root))
        try:
            macos_stage = stage / 'MacOS'
            macos_stage.mkdir()
            copy_fn = package_runtime._cow_copy_function(macos_src, macos_stage)
            binaries = {}
            for name in native_contract.BINARIES:
                src = macos_src / name
                if src.is_symlink() or not src.is_file():
                    raise ValueError(f'Binaire natif absent pour cache : {src}')
                dst = macos_stage / name
                copy_fn(src, dst)
                shutil.copymode(src, dst)
                binaries[name] = _sha256(dst)
            metadata_stage = stage / 'Metadata.appintents'
            shutil.copytree(metadata_src, metadata_stage, symlinks=False,
                            copy_function=package_runtime._cow_copy_function(metadata_src, stage))
            metadata_files = _tree_hashes(metadata_stage)
            manifest = {
                'format': 1,
                'key': key,
                'binaries': binaries,
                'metadata_files': metadata_files,
            }
            (stage / 'cache-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
            if entry.exists() or entry.is_symlink():
                stale = cache_root / f'.stale-{os.getpid()}'
                if stale.exists():
                    shutil.rmtree(stale)
                entry.rename(stale)
                shutil.rmtree(stale)
            stage.rename(entry)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
    return True


def _entry_size(entry):
    total = 0
    for path in sorted(entry.rglob('*')):
        try:
            if path.is_symlink() or not path.is_file():
                continue
            total += path.lstat().st_size
        except OSError:
            continue
    return total


def _read_manifest_key(entry):
    try:
        manifest = json.loads((entry / 'cache-manifest.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict):
        return None
    key = manifest.get('key')
    return key if isinstance(key, str) else None


def prune_cache(cache_dir=None, max_entries=DEFAULT_MAX_ENTRIES, max_bytes=DEFAULT_MAX_BYTES):
    """Maintenance du cache natif : supprime les entrées invalides, puis évince les plus anciennes.

    Sous LOCK_EX sur .cache.lock (même verrou que store), donc aucun
    restore/store concurrent ne peut voir une entrée à moitié supprimée.
    - invalide : manifest illisible, clé manifest != nom du dossier, ou
      _valid_entry(entry, clé) is None (binaire corrompu, métadonnées modifiées, lien) ;
    - .stage-* / .stale-* restants (plantage pendant store) : supprimés, aucun
      store actif ne peut les détenir sous LOCK_EX ;
    - éviction : les plus anciennes par mtime d'abord (mtime, puis nom pour
      déterminisme), jusqu'à len <= max_entries et total <= max_bytes ;
    - un lien symbolique à la place d'une entrée est supprimé par unlink, jamais suivi.
    Retourne {'removed', 'kept', 'invalid_removed', 'evicted', 'total_bytes'} triés.
    Ne lève pas sur une entrée illisible isolée : elle est comptée comme invalide.
    """
    if max_entries is None or max_entries < 0:
        max_entries = 0
    if max_bytes is None or max_bytes < 0:
        max_bytes = 0
    cache_root = _resolve_cache_dir(cache_dir)
    if cache_root is None:
        return {'removed': [], 'kept': [], 'invalid_removed': [], 'evicted': [], 'total_bytes': 0,
                'reason': 'disabled'}
    if not cache_root.is_dir():
        return {'removed': [], 'kept': [], 'invalid_removed': [], 'evicted': [], 'total_bytes': 0}
    cache_root = cache_root.resolve()
    removed, invalid_removed, evicted = [], [], []
    kept = []
    total_bytes = 0
    with (cache_root / '.cache.lock').open('a+') as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        valid = []  # (mtime, nom, chemin, taille)
        for child in sorted(cache_root.iterdir(), key=lambda p: p.name):
            if child.name == '.cache.lock':
                continue
            if child.name.startswith('.stage-') or child.name.startswith('.stale-'):
                try:
                    if child.is_symlink() or not child.is_dir():
                        child.unlink()
                    else:
                        shutil.rmtree(child)
                    removed.append(child.name)
                except OSError:
                    continue
                continue
            if child.is_symlink():
                try:
                    child.unlink()
                except OSError:
                    continue
                removed.append(child.name)
                invalid_removed.append(child.name)
                continue
            if not child.is_dir():
                continue
            key = _read_manifest_key(child)
            if key is None or key != child.name or _valid_entry(child, key) is None:
                try:
                    shutil.rmtree(child)
                except OSError:
                    continue
                removed.append(child.name)
                invalid_removed.append(child.name)
                continue
            try:
                mtime = child.stat().st_mtime_ns
            except OSError:
                mtime = 0
            size = _entry_size(child)
            valid.append((mtime, child.name, child, size))
            total_bytes += size
        valid.sort(key=lambda item: (item[0], item[1]))
        while (len(valid) > max_entries or total_bytes > max_bytes) and valid:
            _mtime, name, path, size = valid.pop(0)
            try:
                shutil.rmtree(path)
            except OSError:
                continue
            removed.append(name)
            evicted.append(name)
            total_bytes -= size
        kept = sorted(item[1] for item in valid)
    return {'removed': sorted(removed), 'kept': kept, 'invalid_removed': sorted(invalid_removed),
            'evicted': sorted(evicted), 'total_bytes': total_bytes}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    k = sub.add_parser('key')
    k.add_argument('root')
    k.add_argument('info_plist')
    k.add_argument('target')
    k.add_argument('sdk_version')
    k.add_argument('swift_sources', nargs='+')
    for action in ('restore', 'store'):
        p = sub.add_parser(action)
        p.add_argument('key')
        p.add_argument('app')
        p.add_argument('--cache-dir')
    pr = sub.add_parser('prune')
    pr.add_argument('--cache-dir')
    pr.add_argument('--max-entries', type=int, default=DEFAULT_MAX_ENTRIES)
    pr.add_argument('--max-bytes', type=int, default=DEFAULT_MAX_BYTES)
    args = parser.parse_args(argv)
    if args.command == 'key':
        print(compute_key(args.root, args.info_plist, args.target, args.sdk_version, args.swift_sources))
        return 0
    if args.command == 'restore':
        return 0 if restore(args.key, args.app, cache_dir=args.cache_dir) else 1
    if args.command == 'prune':
        print(json.dumps(prune_cache(cache_dir=args.cache_dir, max_entries=args.max_entries,
                                    max_bytes=args.max_bytes), sort_keys=True))
        return 0
    store(args.key, args.app, cache_dir=args.cache_dir)
    return 0


if __name__ == '__main__':
    sys.exit(main())
