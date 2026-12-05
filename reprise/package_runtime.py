"""Build-time-only packaging of a pinned CPython distribution; no network access."""
import argparse
from contextlib import contextmanager
import contextvars
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile

LOCK = Path(__file__).with_name('python-runtime.lock.json')
_PRECOMPUTED_BUNDLE = contextvars.ContextVar('_reprise_precomputed_bundle', default=None)


@contextmanager
def precomputed_bundle(app, entries):
    """Reuse an already hashed bundle inventory inside metadata(app)."""
    token = _PRECOMPUTED_BUNDLE.set((Path(app).resolve(), entries))
    try:
        yield
    finally:
        _PRECOMPUTED_BUNDLE.reset(token)


def verify_archive(path, expected_sha256):
    with Path(path).open('rb') as handle:
        actual = hashlib.file_digest(handle, 'sha256').hexdigest()
    if actual != expected_sha256:
        raise ValueError('Empreinte de l’archive Python incorrecte.')


def safe_extract(archive, destination):
    if Path(destination).is_symlink():
        raise ValueError('Destination d’extraction symbolique interdite.')
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    if any(destination.iterdir()):
        raise ValueError('Destination d’extraction non vide.')
    with tarfile.open(archive, 'r:gz') as source:
        members = source.getmembers()
        names = set()
        links = set()
        for member in members:
            path = PurePosixPath(member.name)
            if path.is_absolute() or '..' in path.parts or not path.parts or path.parts[0] != 'python':
                raise ValueError('Chemin interdit dans l’archive Python.')
            if member.name in names or not (member.isfile() or member.isdir() or member.issym()):
                raise ValueError('Type ou doublon interdit dans l’archive Python.')
            names.add(member.name)
            if member.issym():
                links.add(path)
                link = PurePosixPath(member.linkname)
                resolved = (destination / str(path.parent) / str(link)).resolve()
                if link.is_absolute() or not resolved.is_relative_to(destination / 'python'):
                    raise ValueError('Lien sortant dans l’archive Python.')
        for member in members:
            if any(parent in links for parent in PurePosixPath(member.name).parents):
                raise ValueError('Écriture sous un lien interdite.')
        source.extractall(destination, members=members, filter='data')


def clean_environment():
    environment = {key: value for key, value in os.environ.items() if not key.startswith(('PYTHON', 'DYLD_'))}
    environment.update(PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1')
    return environment


def inventory(root):
    files = {}
    resolved_root = root.resolve()
    for entry in sorted(root.rglob('*')):
        if entry.is_symlink():
            if not entry.resolve().is_relative_to(resolved_root):
                raise ValueError('Lien runtime sortant.')
            files[str(entry.relative_to(root))] = {'symlink': os.readlink(entry)}
        elif entry.is_file():
            with entry.open('rb') as handle:
                files[str(entry.relative_to(root))] = hashlib.file_digest(handle, 'sha256').hexdigest()
    return files


def _runtime_entries_from_bundle(entries):
    prefix = 'Contents/Resources/runtime/'
    actual = {}
    for key, value in entries.items():
        if not key.startswith(prefix):
            continue
        rel = key[len(prefix):]
        if rel == 'runtime-manifest.json':
            continue
        if isinstance(value, dict) and 'link' in value:
            actual[rel] = {'symlink': value['link']}
        elif isinstance(value, dict) and 'sha256' in value:
            actual[rel] = value['sha256']
        else:
            actual[rel] = value
    return actual


def _provenance_matches(manifest, lock, machine):
    target = lock['targets'].get(machine, {})
    provenance = {'format': 1, 'provider': 'astral-sh/python-build-standalone', 'release': lock['release'],
                  'target': target.get('triple'), 'archive_sha256': target.get('sha256'), 'source_url': target.get('url')}
    return (not any(manifest.get(key) != value for key, value in provenance.items())
            and manifest.get('observed', {}).get('version') == lock['python_version']
            and manifest.get('observed', {}).get('machine') == machine)


def metadata_from_manifest(app):
    """Validate runtime manifest provenance without re-hashing every file."""
    runtime = Path(app).resolve() / 'Contents/Resources/runtime'
    if (runtime.parent / 'runtime-installing.json').exists():
        raise ValueError('Remplacement du runtime interrompu ; reconstruire avec --runtime-archive.')
    if not runtime.exists():
        return 'external-python-required'
    manifest = json.loads((runtime / 'runtime-manifest.json').read_text())
    lock = json.loads(LOCK.read_text())
    if not _provenance_matches(manifest, lock, platform.machine()) or not os.access(runtime / 'bin/python3', os.X_OK):
        raise ValueError('Runtime existant modifié ou incompatible ; reconstruire avec --runtime-archive.')
    return {key: manifest[key] for key in ('provider', 'release', 'target', 'archive_sha256', 'observed')}


def metadata(app):
    resolved_app = Path(app).resolve()
    runtime = resolved_app / 'Contents/Resources/runtime'
    if (runtime.parent / 'runtime-installing.json').exists():
        raise ValueError('Remplacement du runtime interrompu ; reconstruire avec --runtime-archive.')
    if not runtime.exists():
        return 'external-python-required'
    manifest = json.loads((runtime / 'runtime-manifest.json').read_text())
    expected = manifest['files']
    precomputed = _PRECOMPUTED_BUNDLE.get()
    if precomputed is not None and precomputed[0] == resolved_app:
        actual = _runtime_entries_from_bundle(precomputed[1])
    else:
        actual = inventory(runtime)
        actual.pop('runtime-manifest.json', None)
    lock = json.loads(LOCK.read_text())
    if (actual != expected or not _provenance_matches(manifest, lock, platform.machine())
            or not os.access(runtime / 'bin/python3', os.X_OK)):
        raise ValueError('Runtime existant modifié ou incompatible ; reconstruire avec --runtime-archive.')
    return {key: manifest[key] for key in ('provider', 'release', 'target', 'archive_sha256', 'observed')}


def _cow_copy_function(source_root, destination_root):
    """APFS clones regular files on the same volume; unsupported volumes use shutil.copy2."""
    if sys.platform != 'darwin' or source_root.stat().st_dev != destination_root.stat().st_dev:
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


def _resolve_cache_dir(cache_dir):
    if cache_dir is False:
        return None
    if cache_dir is not None:
        return Path(cache_dir).expanduser()
    env_value = os.environ.get('REPRISE_RUNTIME_CACHE')
    if env_value is not None:
        stripped = env_value.strip()
        if stripped.lower() in ('off', '0', 'false', 'none'):
            return None
        if stripped:
            return Path(stripped).expanduser()
    return Path(__file__).resolve().parent / '.runtime-py/packaged'


def _probe_runtime(runtime, lock, machine):
    python = runtime / 'bin/python3'
    script = ('import sys,platform,json,sqlite3,ssl,hashlib,zlib,bz2,lzma,ctypes,fcntl,socket; '
              'assert sqlite3.connect(":memory:").execute("select 1").fetchone()==(1,); '
              'print(json.dumps({"version":platform.python_version(),"machine":platform.machine(),'
              '"prefix":sys.prefix,"sqlite":sqlite3.sqlite_version,"openssl":ssl.OPENSSL_VERSION}))')
    checked = subprocess.run([str(python), '-I', '-B', '-c', script], env=clean_environment(),
                             capture_output=True, text=True, timeout=30, check=True)
    observed = json.loads(checked.stdout)
    if observed['version'] != lock['python_version'] or observed['machine'] != machine or Path(observed['prefix']).resolve() != runtime.resolve():
        raise ValueError('Runtime observé incompatible avec le verrou.')
    observed.pop('prefix')
    return observed


def _extract_into_directory(archive, notices, destination, lock, target, machine):
    safe_extract(archive, destination)
    runtime = destination / 'python'
    shutil.copyfile(notices, runtime / 'THIRD-PARTY-NOTICES.txt')
    observed = _probe_runtime(runtime, lock, machine)
    manifest = {'format': 1, 'provider': 'astral-sh/python-build-standalone',
                'release': lock['release'], 'target': target['triple'],
                'archive_sha256': target['sha256'], 'source_url': target['url'],
                'observed': observed, 'files': inventory(runtime)}
    (runtime / 'runtime-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    return runtime, manifest


def _cache_entry_valid(entry, lock, target, machine):
    ready_file = entry / '.ready.json'
    python_dir = entry / 'python'
    manifest_file = python_dir / 'runtime-manifest.json'
    if (entry.is_symlink() or python_dir.is_symlink()
            or not ready_file.is_file() or not python_dir.is_dir() or not manifest_file.is_file()):
        return False
    try:
        ready = json.loads(ready_file.read_text())
        manifest = json.loads(manifest_file.read_text())
    except (OSError, ValueError):
        return False
    expected_ready = {
        'format': 1,
        'archive_sha256': target['sha256'],
        'notices_sha256': lock['notices_sha256'],
        'python_version': lock['python_version'],
        'machine': machine,
    }
    return (ready == expected_ready
            and _provenance_matches(manifest, lock, machine)
            and os.access(python_dir / 'bin/python3', os.X_OK))


def _ensure_cached_runtime(cache_root, archive, notices, lock, target, machine):
    cache_root = cache_root.resolve()
    cache_root.mkdir(parents=True, exist_ok=True)
    key = f"runtime-{target['sha256'][:16]}-{lock['notices_sha256'][:16]}"
    entry = cache_root / key
    with (cache_root / '.cache.lock').open('a+') as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        if not _cache_entry_valid(entry, lock, target, machine):
            stage = Path(tempfile.mkdtemp(prefix='.stage-', dir=cache_root))
            try:
                _extract_into_directory(archive, notices, stage, lock, target, machine)
                ready = {
                    'format': 1,
                    'archive_sha256': target['sha256'],
                    'notices_sha256': lock['notices_sha256'],
                    'python_version': lock['python_version'],
                    'machine': machine,
                }
                (stage / '.ready.json').write_text(json.dumps(ready, indent=2) + '\n')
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
    return entry / 'python'


def install(archive, app, lock_path=None, cache_dir=None):
    lock = json.loads(Path(lock_path or LOCK).read_text())
    machine = platform.machine()
    if platform.system() != 'Darwin' or machine not in lock['targets']:
        raise ValueError('Runtime prototype disponible seulement pour les architectures macOS épinglées.')
    target = lock['targets'][machine]
    verify_archive(archive, target['sha256'])
    notices = Path(lock_path or LOCK).parent / lock['notices']
    verify_archive(notices, lock['notices_sha256'])
    resources = Path(app).resolve() / 'Contents/Resources'
    resources.mkdir(parents=True, exist_ok=True)
    resolved_cache = _resolve_cache_dir(cache_dir)
    with tempfile.TemporaryDirectory(prefix='.runtime-', dir=resources) as temporary:
        temporary = Path(temporary)
        if resolved_cache is not None:
            cached_python = _ensure_cached_runtime(resolved_cache, archive, notices, lock, target, machine)
            runtime = temporary / 'python'
            shutil.copytree(cached_python, runtime, symlinks=True,
                            copy_function=_cow_copy_function(cached_python, temporary))
            _probe_runtime(runtime, lock, machine)
            manifest = json.loads((runtime / 'runtime-manifest.json').read_text())
        else:
            runtime, manifest = _extract_into_directory(archive, notices, temporary, lock, target, machine)
        destination = resources / 'runtime'
        previous = temporary / 'previous'
        journal = resources / 'runtime-installing.json'
        journal.write_text(json.dumps({'archive_sha256': target['sha256'], 'status': 'replacing'}) + '\n')
        if destination.exists():
            destination.rename(previous)
        try:
            runtime.rename(destination)
        except BaseException:
            if previous.exists():
                previous.rename(destination)
            raise
        journal.unlink()
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', required=True)
    parser.add_argument('--app', required=True)
    parser.add_argument('--cache-dir')
    args = parser.parse_args()
    install(args.archive, args.app, cache_dir=args.cache_dir)
