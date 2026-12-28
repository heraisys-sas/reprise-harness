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
# Durées murales mesurées par module (--record-durations) : seule base de la
# répartition des shards ; un module absent est estimé et signalé (#423).
DURATIONS = Path(__file__).parent / 'tests' / 'ci_durations.json'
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


def load_durations(path=DURATIONS):
    """Measured seconds per module; a missing file means no measurement (count weighting).

    A malformed file aborts: a silent fallback would reshuffle the CI shards unnoticed."""
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        raise SystemExit(f'Durées CI illisibles ({path}) : {exc}')
    modules = data.get('modules') if isinstance(data, dict) else None
    if not isinstance(modules, dict) or not all(
            isinstance(name, str) and isinstance(value, (int, float)) and not isinstance(value, bool)
            and value >= 0 for name, value in modules.items()):
        raise SystemExit(f'Durées CI invalides ({path}) : attendu {{"modules": {{"test_x": secondes}}}}.')
    return {name: float(value) for name, value in modules.items()}


def module_costs(tests_dir=TESTS_DIR, durations_path=DURATIONS):
    """(cost per discovered module, sorted list of estimated modules).

    Measured duration when known; otherwise test count x the median seconds per test of
    the measured modules (explicit estimate, listed by the caller). Without any
    measurement the cost is the test count: the historical partition, unchanged.
    Rounded to the millisecond so the partition is identical on every machine."""
    weights = discover_module_weights(tests_dir)
    durations = load_durations(durations_path)
    known = {name: durations[name] for name in weights if name in durations}
    rates = sorted(known[name] / weights[name] for name in known)
    rate = rates[len(rates) // 2] if rates else 1.0
    costs, estimated = {}, []
    for name, tests in weights.items():
        if name in known:
            costs[name] = round(known[name], 3)
        else:
            costs[name] = round(tests * rate, 3)
            estimated.append(name)
    return costs, sorted(estimated) if known else []


def partition_modules(count, tests_dir=TESTS_DIR, durations_path=DURATIONS):
    """Deterministic assignment: sort by cost desc then name, greedy bin-packing to the lightest shard."""
    weights, _ = module_costs(tests_dir, durations_path)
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


SKIP_LINE = re.compile(r"\(([A-Za-z0-9_]+)\.[A-Za-z0-9_.]+\)(?: \([^)]*\))? \.\.\. skipped '(.*)'$")


def stray_skips(output, selected):
    """Sauts lus dans une sortie unittest -v, hors sélection macOS (#286, #547)."""
    found = set()
    for line in output.splitlines():
        match = SKIP_LINE.search(line.strip())
        if match and match.group(1) not in selected:
            found.add(f'{match.group(1)}: {match.group(2)}')
    return sorted(found)


def run_shard(index, count, python, extra_env, home, verbose=False):
    modules = partition_modules(count)[index]
    if not modules:
        return index, 2, ''
    env = dict(os.environ, HOME=home, PYTHONDONTWRITEBYTECODE='1', **extra_env)
    env.pop('REPRISE_STATE', None)
    env.pop('REPRISE_CALL_CHAIN', None)  # tests lancés par un agent délégué (#661)
    command = [python, '-B', '-m', 'unittest', *modules, '-v' if verbose else '-q',
               '--durations', str(TOP_DURATIONS)]
    proc = subprocess.run(command, env=env, cwd=str(TESTS_DIR),
                          capture_output=True, text=True)
    return index, proc.returncode, proc.stdout + proc.stderr


def _time_module(module, python, extra_env, home):
    env = dict(os.environ, HOME=home, PYTHONDONTWRITEBYTECODE='1', **extra_env)
    env.pop('REPRISE_STATE', None)
    env.pop('REPRISE_CALL_CHAIN', None)  # tests lancés par un agent délégué (#661)
    started = time.monotonic()
    proc = subprocess.run([python, '-B', '-m', 'unittest', module, '-q'], env=env,
                          cwd=str(TESTS_DIR), capture_output=True, text=True)
    return module, proc.returncode, time.monotonic() - started, proc.stdout + proc.stderr


def record_durations(workers, python, extra_env, path=DURATIONS):
    """Time every module on its own (N at a time) and write the durations file.

    Nothing is written if a module fails: durations of a red suite would be meaningless."""
    modules = sorted(discover_module_weights())
    with _temp_home() as home, concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda name: _time_module(name, python, extra_env, home), modules))
    failed = [(name, output) for name, code, _, output in results if code != 0]
    if failed:
        for name, output in failed:
            tail = output.strip().splitlines()[-1] if output.strip() else '(aucune sortie)'
            print(f'Échec {name} : {tail}')
        print(f'{len(failed)} module(s) en échec : durées non enregistrées ({path}).')
        return 1
    data = {'version': 1,
            'note': 'Durées murales par module (secondes), mesurées par ci_test.py --record-durations '
                    f'avec {workers} modules simultanés ; servent uniquement à répartir les shards (#423).',
            'modules': {name: round(seconds, 2) for name, _, seconds, _ in results}}
    Path(path).write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + '\n', encoding='utf-8')
    total = sum(seconds for _, _, seconds, _ in results)
    print(f'Durées enregistrées : {len(results)} modules, {total:.0f} s cumulées ({path}).')
    return 0


def report_estimated(tests_dir=TESTS_DIR, durations_path=DURATIONS):
    """Print the modules whose cost is estimated, so a stale durations file is visible."""
    _, estimated = module_costs(tests_dir, durations_path)
    if estimated:
        print(f'{len(estimated)} module(s) sans durée mesurée, coût estimé '
              f'(relancer --record-durations) : {", ".join(estimated)}')
    return estimated


def _temp_home():
    """Domicile temporaire court (<= 103 octets pour AF_UNIX ~/.reprise/run/*.sock sur macOS)."""
    if os.environ.get('REPRISE_VERIFY') == '1':  # bac à sable : seul TMPDIR, déjà court, est inscriptible
        return tempfile.TemporaryDirectory(prefix='h-')
    parent = '/tmp' if os.path.isdir('/tmp') else None
    return tempfile.TemporaryDirectory(prefix='reprise-test-home-', dir=parent)


def unittest_summary(results, seconds, details=False):
    """Bilan de tous les lots au format unittest, lisible par reprise_verify.

    details : traces des échecs ; sinon leurs noms seulement (le log garde tout)."""
    from reprise_verify import parse_unittest
    counts, blocks = {'tests': 0, 'failures': 0, 'errors': 0, 'skipped': 0}, []
    for index, code, output in results:
        parsed = parse_unittest(output)
        if parsed:
            counts = {name: value + parsed['counts'][name] for name, value in counts.items()}
            blocks += parsed['failures']
        if code != 0 and not (parsed and (parsed['counts']['failures'] or parsed['counts']['errors'])):
            counts['errors'] += 1  # lot interrompu avant son bilan
            blocks.append({'test': f'lot-{index}', 'lines': output.splitlines()[-20:]})
    lines = []
    if details:
        for block in blocks:
            test = block['test']
            title = f"{test.rsplit('.', 1)[-1]} ({test})" if '.' in test else test
            lines += ['=' * 70, 'FAIL: ' + title, '-' * 70, *block['lines']]
    elif blocks:
        lines += ['Tests en échec :', *(f"  {block['test']}" for block in blocks)]
    bilan = ', '.join(f'{name}={counts[name]}' for name in ('failures', 'errors', 'skipped') if counts[name])
    lines += ['-' * 70, f"Ran {counts['tests']} tests in {seconds:.3f}s", '',
              ('FAILED' if blocks else 'OK') + (f' ({bilan})' if bilan else '')]
    return '\n'.join(lines)


def run_parallel(count, python, extra_env, guard=False):
    """Même partition et mêmes tests que les shards CI, exécutés en parallèle.

    Sortie complète écrasée à chaque run dans .runtime-py/test-parallel.log ;
    la console ne montre que le résumé par shard.
    """
    log_path = INTERP_CACHE / 'test-parallel.log'
    log_path.parent.mkdir(parents=True, exist_ok=True)
    failures, stray = [], []
    selected = set(macos_modules(TESTS_DIR)) if guard else set()
    report_estimated()
    started, results = time.monotonic(), []
    with _temp_home() as home:
        with concurrent.futures.ThreadPoolExecutor(max_workers=count) as pool:
            futures = [pool.submit(run_shard, i, count, python, extra_env, home, guard)
                       for i in range(count)]
            with open(log_path, 'w') as log:
                for index, code, output in (f.result() for f in futures):
                    tail = output.strip().splitlines()[-1] if output.strip() else '(aucune sortie)'
                    print(f'Shard {index}/{count}: exit={code} — {tail}')
                    results.append((index, code, output))
                    if code != 0:
                        failures.append(index)
                    if guard:
                        for line in stray_skips(output, selected):
                            print(f'Test sauté hors de la sélection macOS : {line}')
                            stray.append(line)
                    log.write(f'===== Shard {index}/{count} exit={code} =====\n{output}\n')
    print(unittest_summary(results, time.monotonic() - started, details=os.environ.get('REPRISE_VERIFY') == '1'))
    if failures or stray:
        print(f'Échec des shards {failures}, {len(stray)} saut(s) hors sélection macOS — analyser le log : {log_path}')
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
    parser.add_argument('--record-durations', type=int, default=None, metavar='N',
                        help='mesure chaque module seul (N à la fois) et réécrit tests/ci_durations.json (#423)')
    args = parser.parse_args()
    if sys.version_info < (3, 11):
        print('Python >= 3.11 requis (le runtime épinglé est 3.13) : les tests sur interpréteurs anciens crashent (sqlite3/mémoire).')
        return 2
    shard = parse_shard_args(parser, args)
    if args.record_durations is not None:
        if args.record_durations < 1:
            parser.error('--record-durations doit être >= 1.')
        python, extra_env = pinned_interpreter()
        print(f'Interpréteur tests : {python}')
        return record_durations(args.record_durations, python, extra_env)
    if args.guard_skips and args.parallel:
        # #547 : job Linux parallèle ; mêmes shards, garde des sauts lue en sortie -v.
        python, extra_env = pinned_interpreter()
        return run_parallel(args.parallel, python, extra_env, guard=True)
    if args.guard_skips:
        with _temp_home() as home:
            os.environ.update(HOME=home, PYTHONDONTWRITEBYTECODE='1')
            os.environ.pop('REPRISE_STATE', None)
            os.environ.pop('REPRISE_CALL_CHAIN', None)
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
        env.pop('REPRISE_STATE', None)
        env.pop('REPRISE_CALL_CHAIN', None)  # tests lancés par un agent délégué (#661)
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
                report_estimated()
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
