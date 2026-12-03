"""Run deterministic unittest fixtures with a disposable HOME, never user state."""
import argparse
import concurrent.futures
import fcntl
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).parent / 'tests'
PROJECT_ROOT = Path(__file__).parent.parent
TOP_DURATIONS = 25
LOCK = Path(__file__).parent / 'python-runtime.lock.json'
# Interpréteur épinglé extrait localement (hors archive .app) : cache stable
# par empreinte, ignoré par Git, recréé depuis l'archive en cas de doute.
INTERP_CACHE = Path(__file__).parent / '.runtime-py'


def discover_module_weights(tests_dir=TESTS_DIR):
    """Importable test modules with their number of test cases (discovery imports, runs nothing).

    Discovery failures must abort the run: a module that fails to import yields a
    `_FailedTest` whose class module is `unittest.loader`, which would silently
    replace the broken test file in the partition (false green CI).
    """
    loader = unittest.TestLoader()
    suite = loader.discover(str(tests_dir))
    if loader.errors:
        details = '\n'.join(loader.errors)
        raise SystemExit(
            f'Découverte des tests en échec ({len(loader.errors)} importation(s) impossible(s)) :\n{details}')
    weights = {}

    def walk(node):
        if isinstance(node, unittest.TestSuite):
            for child in node:
                walk(child)
        else:
            module = node.__class__.__module__
            weights[module] = weights.get(module, 0) + 1
    walk(suite)
    return weights


def partition_modules(count, tests_dir=TESTS_DIR):
    """Deterministic assignment: sort by weight desc then name, greedy bin-packing to the lightest shard."""
    weights = discover_module_weights(tests_dir)
    ordered = sorted(weights, key=lambda name: (-weights[name], name))
    shards = [[] for _ in range(count)]
    loads = [0] * count
    for name in ordered:
        target = min(range(count), key=lambda i: (loads[i], i))
        shards[target].append(name)
        loads[target] += weights[name]
    return shards


# Un module qui peut sauter un test selon la machine (outil, chemin, API, OS)
# est rejoué sur macOS à chaque push (#286) ; les autres suffisent sous Linux.
CONDITIONAL_SKIP = re.compile(r'skipIf|skipUnless|skipTest|SkipTest|support_portability')


def macos_modules(tests_dir=TESTS_DIR):
    """Modules de test dont un test peut être sauté hors macOS, triés."""
    return sorted(path.stem for path in Path(tests_dir).glob('test_*.py')
                  if CONDITIONAL_SKIP.search(path.read_text(encoding='utf-8')))


def skipped_module(test):
    """Module d'un test sauté, y compris un setUpClass sauté (_ErrorHolder)."""
    test = getattr(test, 'test_case', test)  # sous-test sauté (_SubTest)
    module = type(test).__module__
    if module.startswith('unittest'):
        match = re.search(r'\((\w+)\.', test.id())
        return match.group(1) if match else test.id()
    return module


def run_guarded(tests_dir=TESTS_DIR, stream=None):
    """Suite complète ; échoue si un test sauté sort de la sélection macOS (#286)."""
    selected = set(macos_modules(tests_dir))
    suite = unittest.TestLoader().discover(str(tests_dir))
    result = unittest.TextTestRunner(stream=stream or sys.stderr, verbosity=1).run(suite)
    stray = sorted({f'{skipped_module(test)}: {reason}' for test, reason in result.skipped
                    if skipped_module(test) not in selected})
    for line in stray:
        print(f'Test sauté hors de la sélection macOS : {line}', file=sys.stderr)
    print(f'{len(result.skipped)} tests sautés, tous dans la sélection macOS ({len(selected)} modules).'
          if not stray else f'{len(stray)} saut(s) hors sélection macOS.')
    return 0 if result.wasSuccessful() and not stray else 1


def parse_shard_args(parser, args):
    sharded = (args.shard_index is not None) or (args.shard_count is not None)
    if not sharded:
        return None
    if args.shard_index is None or args.shard_count is None:
        parser.error('--shard-index et --shard-count doivent être fournis ensemble.')
    if args.shard_count < 1:
        parser.error('--shard-count doit être >= 1.')
    if not 0 <= args.shard_index < args.shard_count:
        parser.error('--shard-index doit vérifier 0 <= index < count.')
    return args.shard_index, args.shard_count


def pinned_interpreter():
    """Verified CPython from CI's explicit archive or the local cache.

    REPRISE_TEST_PYTHON is an explicit interpreter override. An explicit
    REPRISE_TEST_RUNTIME_ARCHIVE must be valid; it never silently falls back
    to the runner's Python. Without either, local tests may use sys.executable.
    """
    override = os.environ.get('REPRISE_TEST_PYTHON')
    if override:
        return override, {}
    explicit = os.environ.get('REPRISE_TEST_RUNTIME_ARCHIVE')
    lock = json.loads(LOCK.read_text())
    machine = platform.machine()
    target = lock['targets'].get(machine)
    if target is None:
        if explicit:
            raise ValueError('Architecture non prise en charge par le runtime CI épinglé.')
        return sys.executable, {}
    if explicit:
        archive_path = Path(explicit).expanduser().resolve(strict=True)
    else:
        archive_path = (Path.home() / 'Library/Caches/Reprise/python'
                        / f"cpython-{lock['python_version']}-{lock['release']}-{machine}.tar.gz")
        if not archive_path.is_file():
            return sys.executable, {}

    import package_runtime
    package_runtime.verify_archive(archive_path, target['sha256'])
    INTERP_CACHE.mkdir(parents=True, exist_ok=True)
    interp_root = INTERP_CACHE / f"interp-{target['sha256'][:12]}"
    binary = interp_root / 'python/bin/python3'
    stamp = interp_root / '.archive-sha256'
    # Multiple local ci_test invocations must not delete each other's cache.
    with (INTERP_CACHE / '.extract.lock').open('a+') as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        valid = (stamp.is_file() and stamp.read_text().strip() == target['sha256']
                 and binary.is_file() and os.access(binary, os.X_OK)
                 and binary.resolve().is_relative_to(interp_root.resolve()))
        if not valid:
            if interp_root.exists():
                shutil.rmtree(interp_root)
            package_runtime.safe_extract(archive_path, interp_root)
            if not binary.is_file() or not os.access(binary, os.X_OK):
                raise ValueError('Interpréteur extrait absent ou non exécutable.')
            stamp.write_text(target['sha256'] + '\n')
    return str(binary), {'REPRISE_TEST_RUNTIME_ARCHIVE': str(archive_path)}


def run_shard(index, count, python, extra_env, home):
    modules = partition_modules(count)[index]
    if not modules:
        return index, 2, ''
    env = dict(os.environ, HOME=home, PYTHONDONTWRITEBYTECODE='1', **extra_env)
    env.pop('AGENT_RESUME_STATE', None)
    command = [python, '-B', '-m', 'unittest', *modules, '-q',
               '--durations', str(TOP_DURATIONS)]
    proc = subprocess.run(command, env=env, cwd=str(TESTS_DIR),
                          capture_output=True, text=True)
    return index, proc.returncode, proc.stdout + proc.stderr


def _temp_home():
    """Domicile temporaire court (<= 103 octets pour AF_UNIX ~/.reprise/run/*.sock sur macOS)."""
    parent = '/tmp' if os.path.isdir('/tmp') else None
    return tempfile.TemporaryDirectory(prefix='reprise-test-home-', dir=parent)


def run_parallel(count, python, extra_env):
    """Même partition et mêmes tests que les shards CI, exécutés en parallèle.

    Sortie complète écrasée à chaque run dans .runtime-py/test-parallel.log ;
    la console ne montre que le résumé par shard.
    """
    log_path = INTERP_CACHE / 'test-parallel.log'
    log_path.parent.mkdir(parents=True, exist_ok=True)
    failures = []
    with _temp_home() as home:
        with concurrent.futures.ThreadPoolExecutor(max_workers=count) as pool:
            futures = [pool.submit(run_shard, i, count, python, extra_env, home)
                       for i in range(count)]
            with open(log_path, 'w') as log:
                for index, code, output in (f.result() for f in futures):
                    tail = output.strip().splitlines()[-1] if output.strip() else '(aucune sortie)'
                    print(f'Shard {index}/{count}: exit={code} — {tail}')
                    if code != 0:
                        failures.append(index)
                    log.write(f'===== Shard {index}/{count} exit={code} =====\n{output}\n')
    if failures:
        print(f'Échec des shards {failures} — analyser le log avant toute relance : {log_path}')
        return 1
    print(f'OK — {count} shards en parallèle (log : {log_path}).')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--shard-index', type=int, default=None,
                        help='index du shard (0-based), avec --shard-count')
    parser.add_argument('--shard-count', type=int, default=None,
                        help='nombre total de shards')
    parser.add_argument('--parallel', type=int, default=None,
                        help='exécute les N shards ci-dessus en parallèle (local, même partition que la CI)')
    parser.add_argument('--reuse-log', nargs='?', const=10, type=int, default=None, metavar='MINUTES',
                        help="avec --parallel : réutilise le log de moins de N minutes (défaut 10) au lieu de relancer")
    parser.add_argument('--macos-only', action='store_true',
                        help='exécute seulement les modules dont un test peut être sauté hors macOS (#286)')
    parser.add_argument('--guard-skips', action='store_true',
                        help='suite complète ; échoue si un test sauté sort de la sélection --macos-only (job Linux)')
    parser.add_argument('--force', action='store_true',
                        help='avec --parallel : relance même si un log frais existe')
    args = parser.parse_args()
    if sys.version_info < (3, 11):
        print('Python >= 3.11 requis (le runtime épinglé est 3.13) : les tests sur interpréteurs anciens crashent (sqlite3/mémoire).')
        return 2
    shard = parse_shard_args(parser, args)
    if args.guard_skips:
        with _temp_home() as home:
            os.environ.update(HOME=home, PYTHONDONTWRITEBYTECODE='1')
            os.environ.pop('AGENT_RESUME_STATE', None)
            sys.dont_write_bytecode = True
            os.chdir(TESTS_DIR)
            sys.path.insert(0, str(TESTS_DIR))
            return run_guarded()
    if args.parallel:
        log_path = INTERP_CACHE / 'test-parallel.log'
        if args.reuse_log is not None and not args.force:
            fresh = log_path.is_file() and (
                time.time() - log_path.stat().st_mtime) < args.reuse_log * 60
            if fresh:
                print(f'Log réutilisé ({log_path}, moins de {args.reuse_log} min) : pas de relance.')
                print('Passer --force pour relancer quand même.')
                tail = log_path.read_text().strip().splitlines()[-1] if log_path.stat().st_size else '(log vide)'
                print(tail)
                return 0
            print(f'Log absent ou de plus de {args.reuse_log} min : relance nécessaire ({log_path}).')
            return 1
        try:
            python, extra_env = pinned_interpreter()
        except (FileNotFoundError, ValueError) as exc:
            explicit = os.environ.get('REPRISE_TEST_RUNTIME_ARCHIVE')
            if not explicit:
                raise
            print(f'Archive runtime invalide : REPRISE_TEST_RUNTIME_ARCHIVE={explicit} : {exc} '
                  '— vérifier le chemin ou retirer la variable.', file=sys.stderr)
            return 2
        if python != sys.executable:
            print(f'Interpréteur épinglé : {python}')
        else:
            print('Interpréteur épinglé absent : repli sur', sys.executable)
        return run_parallel(args.parallel, python, extra_env)
    with _temp_home() as home:
        env = dict(os.environ, HOME=home, PYTHONDONTWRITEBYTECODE='1')
        env.pop('AGENT_RESUME_STATE', None)
        if shard is None and not args.macos_only:
            command = [sys.executable, '-B', '-m', 'unittest', 'discover', '-s',
                       str(TESTS_DIR), '-q']
        else:
            if args.macos_only:
                modules = macos_modules()
                print(f'Sélection macOS : {len(modules)} modules')
            else:
                index, count = shard
                modules = partition_modules(count)[index]
                if not modules:
                    print(f'Shard {index}/{count} vide : aucun module de test affecté.')
                    return 2
                print(f'Shard {index}/{count} : {len(modules)} modules')
            try:
                python, extra_env = pinned_interpreter()
            except (FileNotFoundError, ValueError) as exc:
                explicit = os.environ.get('REPRISE_TEST_RUNTIME_ARCHIVE')
                if not explicit:
                    raise
                print(f'Archive runtime invalide : REPRISE_TEST_RUNTIME_ARCHIVE={explicit} : {exc} '
                      '— vérifier le chemin ou retirer la variable.', file=sys.stderr)
                return 2
            env.update(extra_env)
            print(f'Interpréteur tests : {python}')
            command = [python, '-B', '-m', 'unittest', *modules, '-q',
                       '--durations', str(TOP_DURATIONS)]
        # module names are discovery-style top-level names ('test_x'): run from the tests dir
        return subprocess.run(command, env=env, cwd=str(TESTS_DIR)).returncode


if __name__ == '__main__':
    sys.exit(main())
