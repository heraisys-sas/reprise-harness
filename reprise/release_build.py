"""Isolated ARM64 bundle builds and explicit, freshness-checked GUI launch."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import package_helpers
import package_runtime
from yaml_contract import YAML_FILES, yaml_hashes

ROOT = Path(__file__).resolve().parent


def docs_directory(root):
    root = Path(root)
    staged = root / 'docs'
    return staged if staged.is_dir() else root.parent / 'docs'


def sha(path):
    with Path(path).open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def inputs(root):
    # Only build inputs: never state, logs, credentials, generated bundles or tests.
    suffixes = {'.swift', '.py', '.md', '.json', '.txt', '.html', '.cjs', '.m'}
    files = {p.name: sha(p) for p in sorted(root.iterdir())
             if not p.is_symlink() and p.is_file()
             and (p.suffix in suffixes or p.name in ('VERSION', 'native-install', 'reprise'))}
    swift = root / 'swift'
    if swift.is_dir() and not swift.is_symlink():
        # Sous-dossiers inclus (#314 L1 : swift/Composer/) ; aucun lien suivi.
        for path in sorted(swift.rglob('*.swift')):
            relative = path.relative_to(swift)
            linked = any((swift / Path(*relative.parts[:depth])).is_symlink() for depth in range(1, len(relative.parts)))
            if path.is_file() and not path.is_symlink() and not linked:
                files[f'swift/{relative.as_posix()}'] = sha(path)
    # #325, #334 : ASSETS en sous-dossier (policy/routing.dl, relay/*) ; sans eux, package_helpers échoue en build isolé.
    for folder, patterns in (('policy', ('*.dl',)), ('relay', ('*.zsh', '*.manifest'))):
        sub = root / folder
        if sub.is_dir() and not sub.is_symlink():
            for path in sorted(p for pattern in patterns for p in sub.glob(pattern)):
                if path.is_file() and not path.is_symlink():
                    files[f'{folder}/{path.name}'] = sha(path)
    vendor = root / 'vendor'
    yaml = vendor / 'yaml'
    if not vendor.is_symlink() and not yaml.is_symlink():
        for name, value in yaml_hashes(root).items():
            files[f'vendor/yaml/{name}'] = value
    docs = docs_directory(root)
    if docs.is_dir():
        for rel in sorted(package_helpers.DOCS):
            p = docs / rel.removeprefix('docs/')
            if p.is_file() and not p.is_symlink():
                files[rel] = sha(p)
    return files


def identity(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def input_path(root, name):
    """Resolve declared build inputs from the app tree or adjacent repo docs."""
    path = root / name
    if name.startswith('docs/'):
        return docs_directory(root) / name.removeprefix('docs/')
    return path


def bundle_files(app):
    files = {}
    resolved_app = app.resolve()
    for p in sorted(app.rglob('*')):
        name = str(p.relative_to(app))
        if p.is_symlink():
            if not p.resolve().is_relative_to(resolved_app):
                raise ValueError('Lien sortant du bundle.')
            files[name] = {'link': os.readlink(p)}
        elif p.is_file():
            files[name] = {'sha256': sha(p), 'executable': bool(p.stat().st_mode & 0o111)}
    return files


def check(app, root=ROOT):
    app = Path(app).resolve()
    evidence = json.loads((app / 'Contents/Resources/build-evidence.json').read_text())
    if evidence.get('format') != 1 or evidence['inputs'] != inputs(root):
        raise ValueError('Build périmé ou autre copie du dépôt : reconstruire avant lancement.')
    actual = bundle_files(app)
    actual.pop('Contents/Resources/build-evidence.json', None)
    if actual != evidence['bundle']:
        raise ValueError('Bundle modifié ou incomplet : reconstruire avant lancement.')
    return evidence


def smoke(app):
    resources = app / 'Contents/Resources'
    python = resources / 'runtime/bin/python3'
    helper = resources / 'helpers/reprise'
    with tempfile.TemporaryDirectory(prefix='reprise-smoke-') as folder:
        home = Path(folder)
        env = {k: v for k, v in os.environ.items() if not k.startswith(('PYTHON', 'DYLD_')) and k != 'AGENT_RESUME_STATE'}
        env.update(HOME=str(home), AGENT_RESUME_STATE=str(home / 'state'), PYTHONDONTWRITEBYTECODE='1')
        for args in (['state-init', '--target', str(home / 'state')], ['scheduler-status']):
            result = subprocess.run([str(python), '-E', '-s', '-B', str(helper), *args],
                                    env=env, capture_output=True, text=True, check=True, timeout=30)
            json.loads(result.stdout)


_DRIFT_PROBE = ('import sys,platform,json,sqlite3,ssl,hashlib,zlib,bz2,lzma,ctypes,fcntl,socket\n'
                'assert sys.dont_write_bytecode\n'
                'assert sqlite3.connect(":memory:").execute("select 1").fetchone() == (1,)\n'
                'print(json.dumps({"status": "ok"}))\n')


def _diff_inventories(before, after):
    return sorted({*before, *after} - {k for k in before.keys() & after.keys() if before[k] == after[k]})


def _drift_probe(app):
    python = app / 'Contents/Resources/runtime/bin/python3'
    # Aucun garde-fou environnemental : le probe doit prouver que -B suffit seul.
    with tempfile.TemporaryDirectory(prefix='reprise-drift-') as folder:
        env = {k: v for k, v in os.environ.items() if not k.startswith(('PYTHON', 'DYLD_')) and k != 'AGENT_RESUME_STATE'}
        env.update(HOME=folder, AGENT_RESUME_STATE=str(Path(folder) / 'state'))
        result = subprocess.run([str(python), '-I', '-B', '-c', _DRIFT_PROBE],
                                env=env, capture_output=True, text=True, check=True, timeout=30)
    return json.loads(result.stdout)


def verify_no_drift(app, root=ROOT):
    app = Path(app).resolve()
    before = bundle_files(app)
    before.pop('Contents/Resources/build-evidence.json', None)
    with package_runtime.precomputed_bundle(app, before):
        package_runtime.metadata(app)
    _drift_probe(app)
    after = bundle_files(app)
    after.pop('Contents/Resources/build-evidence.json', None)
    with package_runtime.precomputed_bundle(app, after):
        package_runtime.metadata(app)
    drift = _diff_inventories(before, after)
    if drift:
        raise ValueError('Dérive du bundle après lancement du runtime : ' + ', '.join(drift))
    return after


def build(archive, root=ROOT):
    archive = Path(archive).expanduser().resolve(strict=True)
    source = inputs(root)
    builds = root / 'builds'
    builds.mkdir(exist_ok=True)
    destination = builds / identity(source)
    app = destination / 'Reprise.app'
    if destination.exists():
        check(app, root)
        verify_no_drift(app, root)
        return app
    with tempfile.TemporaryDirectory(prefix='.work-', dir=builds) as folder:
        stage = Path(folder) / 'source'
        stage.mkdir()
        for name in source:
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(input_path(root, name), target)
        if inputs(stage) != source:
            raise ValueError('Sources modifiées pendant la copie ; recommencer.')
        build_env = dict(os.environ)
        build_env.setdefault('REPRISE_RUNTIME_CACHE', str((root / '.runtime-py/packaged').resolve()))
        build_env.setdefault('REPRISE_NATIVE_CACHE', str((builds / '.native-cache').resolve()))
        subprocess.run(['/bin/sh', str(stage / 'native-install'), '--runtime-archive', str(archive)],
                       env=build_env, check=True)
        produced = stage / 'Reprise.app'
        # Test actual packaged CLI after relocation, without GUI, socket or real state.
        moved = Path(folder) / 'bundle déplacé' / 'Reprise.app'
        moved.parent.mkdir()
        produced.rename(moved)
        smoke(moved)
        if not (moved / 'Contents/Resources/native-manifest.json').is_file():
            raise ValueError('Manifeste natif absent après compilation.')
        # Une dérive pendant smoke() doit bloquer la publication.
        bundle_inventory = verify_no_drift(moved, root)
        if inputs(root) != source:
            raise ValueError('Sources modifiées pendant la compilation ; build non publié.')
        evidence = {'format': 1, 'inputs': source, 'source_sha256': identity(source),
                    'git_commit': subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip(),
                    'bundle': bundle_inventory, 'smoke': 'relocated CLI, temporary HOME/state, no inference'}
        (moved / 'Contents/Resources/build-evidence.json').write_text(json.dumps(evidence, indent=2) + '\n')
        # Publish a new immutable directory; never replace an app in use.
        publish = Path(tempfile.mkdtemp(prefix='.publish-', dir=builds))
        try:
            moved.rename(publish / 'Reprise.app')
            publish.rename(destination)
        finally:
            if publish.exists():
                shutil.rmtree(publish)
    return app


def running_at(path):
    """True when LaunchServices already runs the bundle at this exact path."""
    found = subprocess.run(['/usr/bin/lsappinfo', 'find', f'bundlepath={path}'], capture_output=True, text=True, check=True)
    return 'ASN:' in found.stdout


def launch(app, root=ROOT):
    check(app, root)
    env = dict(os.environ)
    env.pop('AGENT_RESUME_STATE', None)
    path = str(Path(app).resolve())
    # #19: activate this very bundle when it runs; otherwise start it, and its
    # launch closes any other build with the same bundle id (Native.swift).
    new = [] if running_at(path) else ['-n']
    # No development arguments: bundled runtime and Application Support state.
    subprocess.run(['/usr/bin/open', *new, '-a', path], env=env, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    b = sub.add_parser('build')
    b.add_argument('--runtime-archive', required=True)
    for action in ('check', 'open', 'verify-no-drift'):
        sub.add_parser(action).add_argument('--app')
    args = parser.parse_args()
    try:
        if args.action == 'build':
            app = build(args.runtime_archive)
        else:
            app = Path(args.app) if args.app else ROOT / 'builds' / identity(inputs(ROOT)) / 'Reprise.app'
            if args.action == 'open':
                launch(app)
            elif args.action == 'verify-no-drift':
                verify_no_drift(app)
            else:
                check(app)
        print(json.dumps({'status': 'ready', 'app': str(app)}))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
