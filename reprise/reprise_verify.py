#!/usr/bin/env python3
"""reprise_verify (#327) : vérification déterministe à la place des harness.

Reprise exécute la commande de test DÉCLARÉE PAR LE PROJET dans le registre
des projets (jamais une commande fournie par le modèle) sur un worktree du
projet, dans un job durable et borné, sous un profil sandbox-exec, et renvoie
un verdict compact récupérable par wait_result. Contrat :
docs/contracts/VERIFY-CONTRACT.md.

Points clés :
- Empreinte tree_hash = identifiant d'arbre Git réel de l'état testé
  (HEAD + index + fichiers modifiés non commités + non suivis non ignorés),
  calculé dans un index et un magasin d'objets temporaires : rien n'est écrit
  dans le dépôt. Il est égal à HEAD^{tree} après un reprise_issue_save du
  même état (git add -A).
- Cache par (projet, tree_hash, niveau, commande résolue, sélection,
  interpréteur) ; seuls passed/failed/flaky sont réutilisés.
- Isolation : sandbox-exec obligatoire (réseau externe refusé, écriture
  seulement dans le worktree et un TMPDIR dédié, lectures sensibles refusées) ;
  indisponible : status error / isolation_unavailable, jamais d'exécution
  non isolée.
"""
import argparse
import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import pwd
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid

import secret_patterns  # #335 : motifs de secrets partagés (stdlib seulement)

KEY_PREFIX = 'verify-'
LEVELS = ('targeted', 'full')
# known_failures : des tests échouent, mais tous échouaient déjà sur la base (aucune régression).
VERDICTS = ('passed', 'known_failures', 'failed', 'flaky', 'error', 'timeout')
CACHEABLE = ('passed', 'known_failures', 'failed', 'flaky')
ACTIVE = ('queued', 'running')
DEFAULT_TIMEOUTS = {'targeted': 600, 'full': 1800}
MAX_TIMEOUT = 7200
MAX_CONCURRENT = 2
MAX_ACTIVE = 10             # en cours et en file ; au-delà : busy
MAX_QUEUE_S = 3600
DSH_TURN = 'dsh-turn'       # origine d'une demande faite pendant un tour DSH lancé par Reprise
MAX_TARGETED_MODULES = 60
MAX_FAILURES = 8
EXCERPT_LINES = 20
EXCERPT_CHARS = 400
FAILURES_BUDGET = 3000
OUTPUT_TAIL = 4 * 1024 * 1024
VERDICT_RETENTION_DAYS = 90
LOG_RETENTION_DAYS = 7
LOGS_PER_WORKTREE = 5
DOC_SUFFIXES = ('.md', '.rst', '.txt')
MODULES_TOKEN = '{modules}'
PYTHON_TOKEN = '{python}'
SANDBOX_EXEC = '/usr/bin/sandbox-exec'
ENV_ALLOW = ('PATH', 'LANG', 'LC_ALL', 'LC_CTYPE', 'TZ')
DEFAULT_PATH = '/usr/bin:/bin:/usr/sbin:/sbin'
SENSITIVE_HOME = ('.dsh', '.codex', '.reprise', '.gemini', '.openclaw-autoclaw', '.ssh', '.gnupg', '.aws',
                  '.config/gh', '.netrc', 'Library/Keychains', 'Library/Application Support/Reprise')
SENSITIVE_HOME_PREFIXES = ('.claude',)  # ~/.claude, ~/.claude.json, ~/.claude-desktop ...
MODULE_RE = re.compile(r'^test_[A-Za-z0-9_]+$')
TEST_ID_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_.]*$')
REF_RE = re.compile(r'^[A-Za-z0-9._/-]{1,200}$')
SNAPSHOT_PREFIX = 'rvsnap-'
SNAPSHOT_MARKER = 'owner.json'
SNAPSHOT_LOST_S = 6 * 3600  # au-delà de tout job (MAX_TIMEOUT, relances et base comprises)
SCRATCH_PREFIXES = ('rv-base-', 'rv-')
SNAPSHOT_FALLBACK_ERRNOS = (errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP)
SNAPSHOT_ORPHAN_S = 3600
CLONE_NOFOLLOW = 0x0001
MAX_SNAPSHOT_PATTERNS = 32
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024


def _norm_member_key(path_text):
    import unicodedata
    parts = [unicodedata.normalize('NFC', p).casefold() for p in PurePosixPath(path_text).parts if p not in ('', '.')]
    return tuple(parts)


def _safe_tar_members(handle, target, *, allow_symlinks):
    """Filtre les membres tar ; refuse les traversées sous un lien (NFC+casefold) et place les liens en dernier."""
    root = os.path.realpath(str(target))
    regular, symlinks, symlink_keys = [], [], set()
    candidates = []
    for member in handle.getmembers():
        if not (member.isfile() or member.isdir() or (allow_symlinks and member.issym())):
            continue
        if member.name.startswith('/') or '..' in PurePosixPath(member.name).parts:
            continue
        key = _norm_member_key(member.name)
        if member.issym():
            link = member.linkname or ''
            if os.path.isabs(link):
                raise VerifyRefused('lien symbolique absolu refusé dans l’archive')
            parent = os.path.normpath(os.path.join(root, os.path.dirname(member.name)))
            dest = os.path.normpath(os.path.join(parent, link))
            if dest != root and not dest.startswith(root + os.sep):
                raise VerifyRefused('lien symbolique sortant de l’arbre refusé dans l’archive')
            if key in symlink_keys:
                raise VerifyRefused('liens symboliques en collision dans l’archive')
            symlink_keys.add(key)
            symlinks.append((key, member))
        else:
            candidates.append((key, member))
    for key, member in candidates:
        if any(key[:i] in symlink_keys for i in range(1, len(key) + 1)):
            raise VerifyRefused('membre traversant un lien symbolique refusé dans l’archive')
        regular.append(member)
    # Extraction des fichiers/dossiers avant les liens symboliques (protège Python < 3.12 sans data_filter).
    return regular + [member for _key, member in symlinks]


def _resolve_within_root(full, root, max_hops=40):
    """Résout composant par composant avec limite de sauts ; refuse évasion, boucle ou ENAMETOOLONG."""
    rel = os.path.relpath(full, root)
    pending = list(PurePosixPath(rel).parts)
    cur = root
    hops = 0
    while pending:
        part = pending.pop(0)
        if part in ('', '.'):
            continue
        if part == '..':
            if cur == root:
                raise VerifyRefused('lien symbolique sortant de l’arbre refusé après extraction')
            cur = os.path.dirname(cur)
            continue
        nxt = os.path.join(cur, part)
        try:
            st = os.lstat(nxt)
        except FileNotFoundError:
            cur = nxt
            continue
        except OSError:
            raise VerifyRefused('chemin de lien symbolique invalide dans l’arbre') from None
        import stat as _stat
        if _stat.S_ISLNK(st.st_mode):
            hops += 1
            if hops > max_hops:
                raise VerifyRefused('chaîne de liens symboliques trop profonde dans l’arbre')
            try:
                link_target = os.readlink(nxt)
            except OSError:
                raise VerifyRefused('lien symbolique illisible dans l’arbre') from None
            if os.path.isabs(link_target):
                raise VerifyRefused('lien symbolique absolu refusé après extraction')
            pending = list(PurePosixPath(link_target).parts) + pending
            continue
        cur = nxt
    norm = os.path.normpath(cur)
    if norm != root and not norm.startswith(root + os.sep):
        raise VerifyRefused('lien symbolique sortant de l’arbre refusé après extraction')


def _verify_extracted_symlinks(target):
    """Refuse toute chaîne de liens symboliques sortant de target (sans dépendre de realpath)."""
    root = os.path.realpath(str(target))

    def _on_error(exc):
        raise VerifyRefused('parcours d’arbre incomplet (%s)' % type(exc).__name__) from None

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=_on_error):
        for name in (*dirnames, *filenames):
            full = os.path.join(dirpath, name)
            if os.path.islink(full):
                _resolve_within_root(full, root)


def _extract_archive(source, tree_id, target, *, extra=None, timeout=300, allow_symlinks=True):
    """Export git archive borné vers target, sans lien symbolique sortant."""
    target.mkdir()
    tar_path = target.parent / 'tree.tar'
    fd = os.open(str(tar_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        with os.fdopen(fd, 'wb') as tar_fh:
            archive = subprocess.run(
                ['git', '-C', str(source), '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null',
                 'archive', '--format=tar', tree_id],
                stdout=tar_fh, stderr=subprocess.PIPE, timeout=timeout, env=_git_env(extra))
        if archive.returncode != 0:
            raise VerifyRefused('git archive a échoué')
        if tar_path.stat().st_size > MAX_ARCHIVE_BYTES:
            raise VerifyRefused('archive git trop volumineuse')
        with tarfile.open(tar_path) as handle:
            members = _safe_tar_members(handle, target, allow_symlinks=allow_symlinks)
            if hasattr(tarfile, 'data_filter'):
                handle.extractall(target, members=members, filter='data')
            else:
                handle.extractall(target, members=members)
        _verify_extracted_symlinks(target)
    except tarfile.TarError as exc:
        raise VerifyRefused('export git archive illisible (%s)' % type(exc).__name__) from None
    finally:
        tar_path.unlink(missing_ok=True)


class VerifyRefused(ValueError):
    """Refus déterministe, avant toute exécution."""


# --------------------------------------------------------------------------
# Configuration déclarée (registre des projets)

def _relative(value, label):
    if not isinstance(value, str) or not value or '\0' in value:
        raise VerifyRefused(label + ' : chemin relatif non vide attendu')
    path = PurePosixPath(value)
    if path.is_absolute() or '..' in path.parts:
        raise VerifyRefused(label + ' : chemin relatif sans .. attendu')
    return str(path)


def _argv(value, label, template=False):
    if (not isinstance(value, list) or not 1 <= len(value) <= 64
            or any(not isinstance(x, str) or not x or '\0' in x or len(x) > 4096 for x in value)):
        raise VerifyRefused(label + ' : liste argv de 1 à 64 textes attendue (jamais une chaîne shell)')
    if template and value.count(MODULES_TOKEN) != 1:
        raise VerifyRefused(label + ' : exactement un élément ' + MODULES_TOKEN + ' attendu')
    if not template and MODULES_TOKEN in value:
        raise VerifyRefused(label + ' : ' + MODULES_TOKEN + ' réservé au gabarit targeted')
    return list(value)


def validate_config(config):
    """Normalise la commande de vérification déclarée d'un projet.

    {"full": [argv], "cwd": ".", "base": "dev",
     "targeted": {"argv": [..., "{modules}", ...], "tests_dir": "reprise/tests", "cwd": "reprise/tests"},
     "timeouts": {"targeted": 600, "full": 1800}}
    "{python}" (élément argv) désigne l'interpréteur de Reprise.
    """
    if not isinstance(config, dict) or config.keys() - {'full', 'cwd', 'base', 'targeted', 'timeouts', 'snapshot'}:
        raise VerifyRefused('Configuration de vérification : objet {full, cwd, base, targeted, timeouts, snapshot}'
                            ' attendu')
    result = {'full': _argv(config.get('full'), 'full'), 'cwd': _relative(config.get('cwd', '.'), 'cwd')}
    base = config.get('base', 'dev')
    if not isinstance(base, str) or not REF_RE.match(base) or base.startswith('-') or '..' in base:
        raise VerifyRefused('base : nom de branche simple attendu')
    result['base'] = base
    targeted = config.get('targeted')
    if targeted is not None:
        if not isinstance(targeted, dict) or targeted.keys() - {'argv', 'tests_dir', 'cwd'}:
            raise VerifyRefused('targeted : objet {argv, tests_dir, cwd} attendu')
        tests_dir = _relative(targeted.get('tests_dir'), 'targeted.tests_dir')
        result['targeted'] = {'argv': _argv(targeted.get('argv'), 'targeted.argv', template=True),
                              'tests_dir': tests_dir,
                              'cwd': _relative(targeted.get('cwd', tests_dir), 'targeted.cwd')}
    timeouts = dict(DEFAULT_TIMEOUTS)
    given = config.get('timeouts', {})
    if not isinstance(given, dict) or given.keys() - set(LEVELS):
        raise VerifyRefused('timeouts : objet {targeted, full} attendu')
    for level, value in given.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 1 <= value <= MAX_TIMEOUT:
            raise VerifyRefused('timeouts : secondes entre 1 et %d' % MAX_TIMEOUT)
        timeouts[level] = value
    result['timeouts'] = timeouts
    snapshot = config.get('snapshot', {})
    if not isinstance(snapshot, dict) or snapshot.keys() - {'exclude', 'deps'}:
        raise VerifyRefused('snapshot : objet {exclude, deps} attendu')
    result['snapshot'] = {}
    for field in ('exclude', 'deps'):
        values = snapshot.get(field, [])
        if not isinstance(values, list) or len(values) > MAX_SNAPSHOT_PATTERNS:
            raise VerifyRefused('snapshot.%s : liste d\'au plus %d chemins relatifs' % (field, MAX_SNAPSHOT_PATTERNS))
        result['snapshot'][field] = [_relative(v, 'snapshot.' + field) for v in values]
    return result


# --------------------------------------------------------------------------
# Git (environnement sans GIT_* hérités)

def _git_env(extra=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env['GIT_OPTIONAL_LOCKS'] = '0'  # #431 : jamais de rafraîchissement opportuniste d'un index
    env.update(extra or {})
    return env


def _git(cwd, *args, extra=None, timeout=120, check=True):
    # fsmonitor et hooks neutralisés : un worktree écrit par un modèle ne déclenche aucun programme.
    try:
        done = subprocess.run(['git', '-C', str(cwd), '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null',
                               *args], capture_output=True, text=True,
                              timeout=timeout, env=_git_env(extra))
    except (OSError, subprocess.SubprocessError) as exc:
        raise VerifyRefused('git %s indisponible (%s)' % (args[0], type(exc).__name__)) from None
    if check and done.returncode != 0:
        raise VerifyRefused('git %s a échoué' % args[0])
    return done.stdout


def _git_path(worktree, name):
    value = _git(worktree, 'rev-parse', '--git-path', name).strip()
    path = Path(value)
    return path if path.is_absolute() else Path(worktree) / path


def tree_hash(worktree):
    """Identifiant d'arbre Git de l'état testé, sans écrire dans le dépôt.

    Index copié (informations stat conservées : seuls les fichiers modifiés
    sont relus) et objets nouveaux écrits dans un magasin temporaire, avec le
    magasin réel en alternate (lecture seule)."""
    with tempfile.TemporaryDirectory(prefix='rv-tree-') as tmp:
        return _write_tree(worktree, Path(tmp))


def _write_tree(worktree, store, index=None, head='HEAD'):
    """Écrit l'arbre de worktree dans le magasin store/objects (index de travail store/index).

    index : copie d'index à reprendre (défaut : l'index du worktree) ; head : commit
    de départ quand aucun index n'existe. Le dépôt réel ne sert qu'en alternate."""
    worktree, store = Path(worktree), Path(store)
    objects = _git_path(worktree, 'objects').resolve()
    index = Path(index) if index is not None else _git_path(worktree, 'index')
    work_index = store / 'index'
    if index.is_file() and index != work_index:
        # copy2 garde la date de l'index : sans elle, Git croit propres les fichiers
        # modifiés dans la même seconde que l'index (« racy git ») et lit un contenu périmé.
        shutil.copy2(index, work_index)
    (store / 'objects').mkdir(exist_ok=True)
    extra = {'GIT_INDEX_FILE': str(work_index), 'GIT_OBJECT_DIRECTORY': str(store / 'objects'),
             'GIT_ALTERNATE_OBJECT_DIRECTORIES': str(objects)}
    if not work_index.is_file():
        _git(worktree, 'read-tree', head, extra=extra)
    _git(worktree, 'add', '-A', '--', '.', extra=extra)
    return _git(worktree, 'write-tree', extra=extra).strip()


def merge_base(worktree, base, head='HEAD'):
    cmd = ['git', '-C', str(worktree), '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null']
    for ref in ('origin/' + base, base):
        try:
            done = subprocess.run([*cmd, 'rev-parse', '--verify', '-q', ref + '^{commit}'],
                                  capture_output=True, text=True, timeout=30, env=_git_env())
            if done.returncode == 0:
                mb = subprocess.run([*cmd, 'merge-base', head, done.stdout.strip()],
                                    capture_output=True, text=True, timeout=30, env=_git_env())
                if mb.returncode == 0:
                    return mb.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None
    return None


def changed_files(worktree, mb, tree=None, extra=None):
    """Fichiers modifiés depuis la base : commits, changements non commités, non suivis.

    tree : arbre de l'instantané (#431), comparé directement à la base sans
    lire l'index ni les fichiers du worktree."""
    if tree:
        out = _git(worktree, 'diff', '--name-only', '--no-renames', '-z', mb, tree, extra=extra)
        return sorted({name for name in out.split('\0') if name})
    out = _git(worktree, 'diff', '--name-only', '--no-renames', '-z', mb)
    out += _git(worktree, 'ls-files', '--others', '--exclude-standard', '-z')
    return sorted({name for name in out.split('\0') if name})


# --------------------------------------------------------------------------
# Instantané de l'état testé (#431, docs/specs/SPEC-CI-PROJETS.md §3)

def _clonefile(src, dst):
    """clonefile(2) : copie sur écriture APFS d'un dossier. OSError(errno) en cas d'échec."""
    try:
        func = ctypes.CDLL(None, use_errno=True).clonefile
    except (OSError, AttributeError):
        raise OSError(errno.ENOTSUP, 'clonefile indisponible') from None
    func.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32)
    func.restype = ctypes.c_int
    if func(os.fsencode(str(src)), os.fsencode(str(dst)), CLONE_NOFOLLOW) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _remove_snapshot(root):
    if root and Path(root).name.startswith(SNAPSHOT_PREFIX):
        shutil.rmtree(root, ignore_errors=True)


def _drop_excluded(source, tree, patterns):
    """Retire du clone les caches déclarés ; chacun doit être ignoré par Git et ne
    contenir aucun fichier suivi. Rien n'est jamais supprimé hors de l'arbre du clone."""
    tree = Path(tree).resolve()
    for pattern in patterns:
        for path in sorted(tree.glob(pattern), key=lambda p: len(p.parts), reverse=True):
            rel = path.relative_to(tree)
            if rel.parts and rel.parts[0] == '.git':
                continue
            parent = path.parent.resolve()
            if parent != tree and tree not in parent.parents:
                continue  # atteint par un lien symbolique : hors de l'instantané
            if _git(source, 'ls-files', '-z', '--', str(rel)):
                raise VerifyRefused('snapshot.exclude : %s contient des fichiers suivis par Git' % rel)
            done = subprocess.run(['git', '-C', str(source), '-c', 'core.fsmonitor=false', 'check-ignore', '-q',
                                   '--', str(rel)], capture_output=True, timeout=30, env=_git_env())
            if done.returncode != 0:
                raise VerifyRefused('snapshot.exclude : %s n\'est pas ignoré par Git' % rel)
            if path.is_symlink() or not path.is_dir():
                path.unlink(missing_ok=True)
            else:
                shutil.rmtree(path)


def _extract_tree(source, tree_id, target, extra):
    _extract_archive(source, tree_id, target, extra=extra, timeout=300, allow_symlinks=True)


def take_snapshot(state, source, config):
    """Fige l'état testé hors du worktree : clone APFS, sinon export git archive nommé.

    Retourne {mode, root, tree (id), head, source, env, seconds, fallback_reason?}.
    Rien n'est écrit dans le dépôt ni dans son index ; l'appelant supprime root."""
    started = time.monotonic()
    source = Path(source).resolve()
    if not source.is_dir():
        raise VerifyRefused('instantané impossible : worktree absent')
    parent = Path(_tmp_root())
    root = Path(tempfile.mkdtemp(prefix=SNAPSHOT_PREFIX, dir=str(parent))).resolve()
    os.chmod(root, 0o700)
    (root / SNAPSHOT_MARKER).write_text(json.dumps({'state': str(Path(state).resolve()), 'pid': os.getpid(),
                                                    'at': time.time()}))
    snap = {'root': str(root), 'source': str(source)}
    try:
        tree = root / 'tree'
        try:
            _clonefile(source, tree)
            if tree.is_symlink() or not tree.is_dir():
                raise VerifyRefused('instantané impossible : le clone n\'est pas un dossier')
            snap['mode'] = 'apfs_clone'
        except OSError as exc:
            if exc.errno not in SNAPSHOT_FALLBACK_ERRNOS:
                raise VerifyRefused('instantané impossible (clonefile : %s)' % os.strerror(exc.errno or 0)) from None
            snap.update(mode='git_archive', fallback_reason='clonefile : %s' % os.strerror(exc.errno))
        objects = str(_git_path(source, 'objects').resolve())
        snap['env'] = {'GIT_OBJECT_DIRECTORY': str(root / 'objects'), 'GIT_ALTERNATE_OBJECT_DIRECTORIES': objects}
        if snap['mode'] == 'apfs_clone':
            # Index et HEAD relus juste après le clone : pour un worktree lié, ils vivent hors du clone.
            index = _git_path(tree, 'index')
            if index.is_file():
                shutil.copy2(index, root / 'index')
            snap['head'] = _git(tree, 'rev-parse', 'HEAD').strip()
            _drop_excluded(source, tree, config.get('snapshot', {}).get('exclude', []))
            snap['tree'] = _write_tree(tree, root, index=root / 'index', head=snap['head'])
        else:
            snap['head'] = _git(source, 'rev-parse', 'HEAD').strip()
            snap['tree'] = _write_tree(source, root, head=snap['head'])
            _extract_tree(source, snap['tree'], tree, snap['env'])
        snap['seconds'] = round(time.monotonic() - started, 3)
        return snap
    except BaseException:
        _remove_snapshot(root)
        raise


def _snapshot_view(plan):
    snap = plan.get('snapshot')
    if not snap:
        return None
    view = {'mode': snap['mode'], 'seconds': snap.get('seconds')}
    if snap.get('fallback_reason'):
        view['fallback_reason'] = snap['fallback_reason']
    return view


def sweep_snapshots(state, active_roots, now=None):
    """Supprime les instantanés orphelins de CE magasin (marqueur), jamais ceux d'un autre."""
    now = now or time.time()
    mine = str(Path(state).resolve())
    for root in Path(_tmp_root()).glob(SNAPSHOT_PREFIX + '*'):
        if str(root) in active_roots:
            continue
        try:
            meta = json.loads((root / SNAPSHOT_MARKER).read_text())
        except (OSError, ValueError):
            continue
        if meta.get('state') != mine:
            continue
        if _alive(meta.get('pid')) and now - (meta.get('at') or 0) < SNAPSHOT_ORPHAN_S:
            continue
        _remove_snapshot(root)


def _mark_scratch(root):
    (root / SNAPSHOT_MARKER).write_text(json.dumps({'pid': os.getpid(), 'at': time.time()}))


def sweep_orphans():
    """Supprime les copies de test (instantané, sandbox, base) dont le processus est mort.

    Appelé par le tick : après un plantage, rien n'attend le prochain lancement de tests.
    Seuls les dossiers de ce compte, marqués par Reprise, sont concernés."""
    for prefix in (SNAPSHOT_PREFIX, *SCRATCH_PREFIXES):
        for root in Path(_tmp_root()).glob(prefix + '*'):
            try:
                if root.is_symlink() or root.stat().st_uid != os.getuid():
                    continue
                meta = json.loads((root / SNAPSHOT_MARKER).read_text())
                pid, age = meta['pid'], time.time() - float(meta['at'])
            except (OSError, ValueError, KeyError, TypeError):
                continue
            # Un instantané appartient à un runner détaché, qui survit au processus qui l'a pris.
            if isinstance(pid, int) and not _alive(pid) and (prefix != SNAPSHOT_PREFIX or age > SNAPSHOT_LOST_S):
                shutil.rmtree(root, ignore_errors=True)


# --------------------------------------------------------------------------
# Sélection targeted (heuristique documentée)

def _imports(stem):
    name = re.escape(stem)
    return re.compile(r'^\s*(?:from\s+%s(?:\.|\s)|import\s+[^\n#]*\b%s\b)|[\'"]%s[\'"]' % (name, name, name), re.M)


def select_targeted(worktree, targeted, files):
    """(modules, None) ou (None, raison d'escalade vers full).

    - test_*.py du dossier des tests modifié : sélectionné (supprimé : ignoré) ;
    - autre .py du dossier des tests (helper, fixture) : full ;
    - module .py ailleurs : test_<module>.py + tests qui l'importent ; aucun : full ;
    - document (.md/.rst/.txt) : tests qui citent son nom, sinon ignoré ;
    - tout autre fichier : full. Rien de sélectionné ou plus de 60 modules : full.
    Limite connue : les importations transitives ne sont pas suivies (full avant fusion)."""
    tests_dir = PurePosixPath(targeted['tests_dir'])
    root = Path(worktree) / tests_dir
    test_files = sorted(root.glob('test_*.py')) if root.is_dir() else []
    cache = {}

    def text(path):
        if path not in cache:
            try:
                cache[path] = path.read_text(encoding='utf-8', errors='replace')
            except OSError:
                cache[path] = ''
        return cache[path]

    if not files:
        return None, 'aucun fichier modifié depuis la base'
    selected = set()
    for name in files:
        path = PurePosixPath(name)
        if path.suffix == '.py':
            if path.parent == tests_dir:
                if path.name.startswith('test_') and MODULE_RE.match(path.stem):
                    if (Path(worktree) / path).is_file():
                        selected.add(path.stem)
                    continue
                return None, 'fichier de support des tests modifié : ' + name
            pattern = _imports(path.stem)
            hits = {t.stem for t in test_files
                    if t.stem == 'test_' + path.stem or pattern.search(text(t))}
            if not hits:
                return None, 'aucun test trouvé pour ' + name
            selected |= hits
        elif path.suffix in DOC_SUFFIXES:
            selected |= {t.stem for t in test_files if path.name in text(t)}
        else:
            return None, 'fichier non Python modifié : ' + name
    selected = {m for m in selected if MODULE_RE.match(m)}
    if not selected:
        return None, 'aucun test sélectionné'
    if len(selected) > MAX_TARGETED_MODULES:
        return None, 'sélection trop large (%d modules)' % len(selected)
    return sorted(selected), None


# --------------------------------------------------------------------------
# Emplacement vérifié

def _allowed_bases(project):
    bases = {project['root_path'], project['source_repository'], *(project.get('workspaces') or {}).values()}
    return {str(Path(b)) for b in bases if b}


def _base_of(path, bases):
    for base in sorted(bases, key=len, reverse=True):
        if path == Path(base) or Path(base) in path.parents:
            return base
    return None


def _common_dir(path):
    return Path(_git(path, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip()).resolve()


def _linked_base(path, bases):
    """Emplacement du projet dont path partage le dépôt Git (worktree lié) ; None sinon."""
    try:
        common = _common_dir(path)
    except VerifyRefused:
        return None
    for base in sorted(bases):
        try:
            if _common_dir(base) == common:
                return base
        except VerifyRefused:
            continue  # racine de projet sans dépôt Git
    return None


def resolve_location(project, default_root, worktree=None, issue=None):
    """Worktree vérifié : racine/source/workspace enregistré, <base>/issues/<n>, ou worktree lié au même dépôt."""
    bases = _allowed_bases(project)
    if worktree is not None and issue is not None:
        raise VerifyRefused('worktree et issue sont exclusifs')
    if issue is not None:
        if isinstance(issue, bool) or not isinstance(issue, int) or issue < 1:
            raise VerifyRefused('issue : entier positif attendu')
        base = _base_of(Path(default_root).resolve(), bases)
        if base is None:
            raise VerifyRefused('racine du pont hors des emplacements du projet')
        candidate = Path(base) / 'issues' / str(issue)
    else:
        if worktree is not None and not isinstance(worktree, str):
            raise VerifyRefused('worktree : chemin absolu attendu')
        candidate = Path(worktree if worktree is not None else default_root)
    if not candidate.is_absolute():
        raise VerifyRefused('worktree : chemin absolu attendu')
    if candidate.is_symlink():
        raise VerifyRefused('worktree : lien symbolique refusé')
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        raise VerifyRefused('worktree absent') from None
    text = str(resolved)
    if text in bases:
        base = text
    elif (resolved.parent.name == 'issues' and resolved.name.isdigit()
          and str(resolved.parent.parent) in bases):
        base = str(resolved.parent.parent)
    else:
        base = _linked_base(resolved, bases)
        if base is None:
            raise VerifyRefused('worktree hors du projet : racine, workspace enregistré, <workspace>/issues/<n> '
                                'ou worktree Git lié au dépôt du projet attendus')
    try:
        top = Path(_git(resolved, 'rev-parse', '--show-toplevel').strip()).resolve()
        common = _git(resolved, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip()
        base_common = _git(base, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip()
    except (OSError, subprocess.SubprocessError):
        raise VerifyRefused('worktree Git illisible') from None
    if top != resolved:
        raise VerifyRefused('worktree : racine de worktree Git attendue')
    if Path(common).resolve() != Path(base_common).resolve():
        raise VerifyRefused('worktree : dépôt Git différent de celui du projet')
    return resolved, Path(common).resolve()


def find_project(registry, default_root, ref=None):
    projects = registry.list()
    if ref is not None:
        if not isinstance(ref, str) or not ref.strip():
            raise VerifyRefused('project : nom ou identifiant attendu')
        key = registry._name_key(ref.strip())
        for project in projects:
            if project['id'] == ref.strip() or project['name_key'] == key:
                return project
        raise VerifyRefused('projet inconnu du registre')
    root = Path(default_root).resolve()
    for project in projects:
        if _base_of(root, _allowed_bases(project)) is not None:
            return project
    raise VerifyRefused('aucun projet enregistré pour cette racine ; préciser project')


# --------------------------------------------------------------------------
# Interpréteur, plan

def interpreter_info(program, path_value, cwd=None, worktree=None):
    """Chemin réel + version du programme. Un programme du worktree n'est jamais
    exécuté hors sandbox : version 'in-tree' (son contenu est couvert par tree_hash)."""
    if os.sep in program:
        resolved = program if os.path.isabs(program) else os.path.join(str(cwd or '.'), program)
        if not os.path.isfile(resolved):
            raise VerifyRefused('programme de la commande déclarée introuvable : ' + program)
    else:
        resolved = shutil.which(program, path=path_value)
    if not resolved:
        raise VerifyRefused('programme de la commande déclarée introuvable : ' + program)
    resolved = os.path.realpath(resolved)
    if worktree is not None and (Path(resolved) == Path(worktree) or Path(worktree) in Path(resolved).parents):
        # Chemin relatif : identique dans la source et dans son instantané (#431).
        return {'path': os.path.relpath(resolved, str(worktree)), 'version': 'in-tree'}
    try:
        done = subprocess.run([resolved, '--version'], capture_output=True, text=True, timeout=15,
                              env={'PATH': path_value}, stdin=subprocess.DEVNULL)
        text = (done.stdout + done.stderr).strip()
        version = text.splitlines()[0][:120] if text else ''
    except (OSError, subprocess.SubprocessError):
        version = ''
    return {'path': resolved, 'version': version}


def _expand(argv, modules=None):
    out = []
    for item in argv:
        if item == MODULES_TOKEN:
            out.extend(modules or [])
        elif item == PYTHON_TOKEN:
            out.append(sys.executable)
        else:
            out.append(item)
    return out


def _inside(worktree, relative):
    path = (Path(worktree) / relative).resolve()
    if path != Path(worktree) and Path(worktree) not in path.parents:
        raise VerifyRefused('cwd hors du worktree')
    if not path.is_dir():
        raise VerifyRefused('cwd absent du worktree : ' + relative)
    return path


def make_plan(project, worktree, level, config=None, snap=None):
    """Plan déterministe : argv résolu, cwd, timeout, sélection, empreintes.

    snap (#431) : instantané déjà pris ; worktree est alors son arbre, Git est
    interrogé sur la source avec le commit et l'arbre figés de l'instantané."""
    config = config or validate_config(project.get('verify') or {})
    if level not in LEVELS:
        raise VerifyRefused('level : targeted ou full')
    path_value = os.environ.get('PATH') or DEFAULT_PATH
    if snap:
        mb = merge_base(snap['source'], config['base'], head=snap['head'])
    else:
        mb = merge_base(worktree, config['base'])
    plan = {'requested_level': level, 'level': level, 'reason': None, 'merge_base': mb,
            'selected': None, 'total': None}
    if level == 'targeted':
        targeted = config.get('targeted')
        if targeted is None:
            modules, reason = None, 'pas de gabarit targeted déclaré'
        elif mb is None:
            modules, reason = None, 'base introuvable'
        else:
            files = (changed_files(snap['source'], mb, tree=snap['tree'], extra=snap['env']) if snap
                     else changed_files(worktree, mb))
            modules, reason = select_targeted(worktree, targeted, files)
        if modules is None:
            plan.update(level='full', reason=reason)
        else:
            total = len(list((Path(worktree) / targeted['tests_dir']).glob('test_*.py')))
            plan.update(argv=_expand(targeted['argv'], modules), cwd=targeted['cwd'], modules=modules,
                        selected=len(modules), total=total)
    if plan['level'] == 'full':
        plan.update(argv=_expand(config['full']), cwd=config['cwd'], modules=None)
    run_cwd = _inside(worktree, plan['cwd'])
    plan['timeout'] = config['timeouts'][plan['level']]
    plan['interpreter'] = interpreter_info(plan['argv'][0], path_value, run_cwd, Path(worktree).resolve())
    plan['tree_hash'] = snap['tree'] if snap else tree_hash(worktree)
    plan['command'] = shlex.join(plan['argv'])
    plan['command_sha'] = hashlib.sha256(json.dumps(
        [plan['argv'], plan['cwd'], plan['level'], plan['interpreter']], ensure_ascii=False).encode()).hexdigest()
    plan['rerun_argv'] = config['targeted']['argv'] if config.get('targeted') else None
    plan['rerun_cwd'] = config['targeted']['cwd'] if config.get('targeted') else None
    plan['snapshot_deps'] = (config.get('snapshot') or {}).get('deps') or []
    return plan


# --------------------------------------------------------------------------
# Masquage et analyse de sortie

def redact(text, home=None):
    """Masque les secrets de motifs connus (source unique secret_patterns, #335) et remplace les chemins sous HOME par ~."""
    text = secret_patterns.redact(text)
    home = home or os.path.expanduser('~')
    if home and home != '/':
        text = text.replace(home, '~')
    return text


_SEP_EQ = '=' * 70
_SEP_DASH = '-' * 70


def parse_unittest(output):
    """Comptes et blocs d'échec d'une sortie unittest ; None si non reconnue."""
    ran = re.findall(r'^Ran (\d+) tests? in ', output, re.M)
    if not ran:
        return None
    counts = {'tests': int(ran[-1]), 'failures': 0, 'errors': 0, 'skipped': 0}
    tail = re.findall(r'^(OK|FAILED)(?: \(([^)]*)\))?\s*$', output, re.M)
    if tail:
        for part in (tail[-1][1] or '').split(','):
            if '=' in part:
                key, value = part.strip().split('=', 1)
                if key in ('failures', 'errors', 'skipped') and value.isdigit():
                    counts[key] = int(value)
    lines = output.splitlines()
    failures = []
    i = 0
    while i < len(lines):
        if lines[i] == _SEP_EQ and i + 1 < len(lines) and re.match(r'^(FAIL|ERROR): ', lines[i + 1]):
            header = lines[i + 1]
            name = header.split(': ', 1)[1].split(' ')[0]
            # Un sous-test ajoute « (i=1) » ou « [message] » après l'identifiant.
            match = (re.search(r' \(([A-Za-z_]\w*(?:\.\w+)+)\)', header)
                     or re.search(r'\(([^)]+)\)\s*$', header))
            test = match.group(1) if match else name
            if match and not test.endswith('.' + name) and TEST_ID_RE.match(test + '.' + name):
                test = test + '.' + name
            body = []
            j = i + 2
            if j < len(lines) and lines[j] == _SEP_DASH:
                j += 1
            while j < len(lines) and lines[j] != _SEP_EQ and not (
                    lines[j] == _SEP_DASH and j + 1 < len(lines) and lines[j + 1].startswith('Ran ')):
                body.append(lines[j])
                j += 1
            failures.append({'test': test, 'lines': body})
            i = j
        else:
            i += 1
    return {'counts': counts, 'failures': failures}


def compact_failures(blocks, home=None):
    """≤ MAX_FAILURES entrées, extrait ≤ 20 lignes / 400 caractères, total ≤ 3000."""
    out, used, omitted = [], 0, 0
    for block in blocks:
        kept = [line for line in block['lines'] if line.strip()][-EXCERPT_LINES:]
        excerpt = redact('\n'.join(kept), home)[-EXCERPT_CHARS:]
        test = redact(block['test'] or '', home)[:200] or None
        cost = len(excerpt) + len(test or '')
        if len(out) >= MAX_FAILURES or used + cost > FAILURES_BUDGET:
            omitted += 1
            continue
        out.append({'test': test, 'excerpt': excerpt})
        used += cost
    return out, omitted


# --------------------------------------------------------------------------
# Isolation sandbox-exec

def _sb(path):
    return '"%s"' % str(path).replace('\\', '\\\\').replace('"', '\\"')


def sandbox_profile(worktree, tmp, git_common=None, deny_paths=(), allow_read=(), home=None, tmpdir=None):
    """Profil SBPL : réseau externe refusé (loopback et sockets Unix bornés),
    écriture limitée au worktree, au HOME et au TMPDIR dédiés et aux périphériques usuels,
    lectures sensibles refusées, trousseau (mach-lookup) refusé."""
    homes = sorted({str(Path(os.path.expanduser('~')).resolve()), str(Path(pwd.getpwuid(os.getuid()).pw_dir).resolve())})
    worktree_path = Path(worktree).resolve()
    tmp_path = Path(tmp).resolve()
    home_path = Path(home).resolve() if home is not None else (tmp_path / 'home')
    tmpdir_path = Path(tmpdir).resolve() if tmpdir is not None else (tmp_path / 'tmp')
    socket_paths = (worktree_path, home_path, tmpdir_path)
    local_sockets = ' '.join('(local unix-socket (subpath %s))' % _sb(p) for p in socket_paths)
    remote_sockets = ' '.join('(remote unix-socket (subpath %s))' % _sb(p) for p in socket_paths)
    rules = ['(version 1)', '(allow default)',
             '(deny network*)',
             '(allow network-bind (local ip "localhost:*"))',
             '(allow network-inbound (local ip "localhost:*"))',
             '(allow network-outbound (remote ip "localhost:*"))',
             '(deny network-outbound (remote ip "localhost:8778") (remote ip "localhost:9222")'
             ' (remote ip "localhost:9333") (remote ip "localhost:3000"))',
             '(allow network* %s)' % local_sockets,
             '(allow network* %s)' % remote_sockets,
             '(deny file-write*)',
             '(allow file-write* (literal "/dev/null") (literal "/dev/zero") (literal "/dev/tty")'
             ' (literal "/dev/dtracehelper") (regex #"^/dev/fd/") (regex #"^/dev/ttys"))']
    for path in [Path(h) / p for h in homes for p in SENSITIVE_HOME] + [Path(p).resolve() for p in deny_paths]:
        rules.append('(deny file-read* (subpath %s))' % _sb(path))
    for home_dir in homes:
        for prefix in SENSITIVE_HOME_PREFIXES:
            rules.append('(deny file-read* (regex %s))' % _sb('^%s/%s' % (re.escape(home_dir), re.escape(prefix))))
    rules.append('(deny mach-lookup (global-name "com.apple.SecurityServer") (global-name "com.apple.securityd")'
                 ' (global-name "com.apple.secd") (global-name "com.apple.trustd.agent"))')
    # Réautorisations ciblées après les refus (la dernière règle applicable l'emporte).
    read_paths = [worktree_path, home_path, tmpdir_path,
                  *([Path(git_common).resolve()] if git_common else []),
                  *(Path(p).resolve() for p in allow_read)]
    for path in read_paths:
        rules.append('(allow file-read* (subpath %s))' % _sb(path))
    rules.append('(allow file-write* (subpath %s) (subpath %s) (subpath %s))'
                 % (_sb(worktree_path), _sb(home_path), _sb(tmpdir_path)))
    return '\n'.join(rules) + '\n'


def sandbox_available():
    if not (os.path.isfile(SANDBOX_EXEC) and os.access(SANDBOX_EXEC, os.X_OK)):
        return False
    try:
        return subprocess.run([SANDBOX_EXEC, '-p', '(version 1)(allow default)', '/usr/bin/true'],
                              capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _tmp_root():
    # Chemin court : la limite AF_UNIX de macOS est de 104 octets.
    # Sous reprise_verify (REPRISE_VERIFY=1), la sandbox n'autorise l'écriture
    # que dans le TMPDIR dédié (déjà court, sous /private/tmp/rv-*).
    if os.environ.get('REPRISE_VERIFY') == '1':
        tmpdir = os.environ.get('TMPDIR')
        if tmpdir and os.path.isdir(tmpdir):
            return str(Path(tmpdir).resolve())
    return '/private/tmp' if os.path.isdir('/private/tmp') else tempfile.gettempdir()


def _kill_group(pgid, sig=signal.SIGKILL):
    try:
        os.killpg(pgid, sig)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _child_env(home, tmp):
    env = {k: os.environ[k] for k in ENV_ALLOW if k in os.environ}
    env.setdefault('PATH', DEFAULT_PATH)
    env.update(HOME=str(home), TMPDIR=str(tmp) + '/', PYTHONDONTWRITEBYTECODE='1',
               PYTHONNOUSERSITE='1', REPRISE_VERIFY='1')
    return env


def execute(argv, cwd, worktree, timeout, *, git_common=None, deny_paths=(), allow_read=(),
            isolation='sandbox-exec', on_start=None):
    """Exécute argv dans cwd sous sandbox-exec, borné ; le groupe est toujours tué.

    isolation='none' est réservé aux tests unitaires de ce module (jamais
    accessible depuis MCP) ; le verdict le dit alors (kind none)."""
    started = time.monotonic()
    if isolation not in ('sandbox-exec', 'none'):
        raise ValueError('isolation inconnue')
    iso = {'kind': isolation, 'network': 'loopback-only' if isolation == 'sandbox-exec' else 'unrestricted',
           'home': 'temporary', 'env': 'allowlist'}
    if isolation == 'sandbox-exec' and not sandbox_available():
        return {'status': 'error', 'reason': 'isolation_unavailable', 'exit_code': None, 'output': '',
                'duration_s': 0.0, 'isolation': dict(iso, kind='none', network=None)}
    tmp = Path(tempfile.mkdtemp(prefix='rv-', dir=_tmp_root())).resolve()
    try:
        _mark_scratch(tmp)
        home, tmpdir = tmp / 'home', tmp / 'tmp'
        home.mkdir(mode=0o700)
        tmpdir.mkdir(mode=0o700)
        out_path = tmp / 'output.log'
        command = list(argv)
        if isolation == 'sandbox-exec':
            profile = tmp / 'profile.sb'
            profile.write_text(sandbox_profile(Path(worktree).resolve(), tmp, git_common, deny_paths, allow_read,
                                               home=home, tmpdir=tmpdir))
            command = [SANDBOX_EXEC, '-f', str(profile)] + command
        timed_out, code = False, None
        with open(out_path, 'wb') as stream:
            try:
                process = subprocess.Popen(command, cwd=str(cwd), env=_child_env(home, tmpdir),
                                           stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                                           start_new_session=True, close_fds=True)
            except OSError as exc:
                return {'status': 'error', 'reason': 'spawn_failed: %s' % type(exc).__name__, 'exit_code': None,
                        'output': '', 'duration_s': round(time.monotonic() - started, 3), 'isolation': iso}
            try:
                if on_start:
                    on_start(process.pid)
                code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_group(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
            finally:
                # Même après une sortie normale : aucun descendant du groupe ne survit.
                _kill_group(process.pid)
                process.wait()
        size = out_path.stat().st_size
        with open(out_path, 'rb') as stream:
            stream.seek(max(0, size - OUTPUT_TAIL))
            output = stream.read().decode('utf-8', errors='replace')
        if isolation == 'sandbox-exec' and code not in (None, 0) and output.lstrip().startswith('sandbox-exec:'):
            return {'status': 'error', 'reason': 'isolation_unavailable', 'exit_code': code, 'output': output,
                    'duration_s': round(time.monotonic() - started, 3), 'isolation': dict(iso, kind='none')}
        # Un descendant sorti du groupe (setsid) n'est pas détectable sans ps :
        # signalé comme non vérifié plutôt que supposé absent.
        iso['escaped_descendants'] = 'unverified'
        return {'status': 'timeout' if timed_out else None, 'exit_code': None if timed_out else code,
                'output': output, 'output_bytes': size, 'duration_s': round(time.monotonic() - started, 3),
                'isolation': iso}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def classify(raw, home=None):
    """Verdict compact depuis le résultat brut d'execute."""
    output = raw.get('output') or ''
    parsed = parse_unittest(output)
    verdict = {'status': raw['status'], 'exit_code': raw.get('exit_code'), 'duration_s': raw.get('duration_s'),
               'isolation': raw.get('isolation'), 'counts': parsed['counts'] if parsed else None,
               'failures': [], 'failed_tests': []}
    if raw.get('reason'):
        verdict['reason'] = raw['reason']
    if verdict['status'] is None:
        code = raw.get('exit_code')
        if code == 0:
            verdict['status'] = 'passed'
        elif code in (126, 127) or (code is not None and code < 0):
            verdict['status'] = 'error'
        elif parsed is not None and not (parsed['failures'] or parsed['counts']['failures']
                                         or parsed['counts']['errors']):
            verdict['status'] = 'error'
        else:
            verdict['status'] = 'failed'
    blocks = parsed['failures'] if parsed else []
    if verdict['status'] in ('failed', 'error', 'timeout') and not blocks and output.strip():
        blocks = [{'test': None, 'lines': output.splitlines()}]
    verdict['failures'], omitted = compact_failures(blocks, home)
    if omitted:
        verdict['failures_omitted'] = omitted
    verdict['failed_tests'] = sorted({b['test'] for b in (parsed['failures'] if parsed else [])
                                      if b['test'] and TEST_ID_RE.match(b['test'])})
    counts = verdict['counts'] or {}
    if verdict['status'] == 'failed' and (
            len(verdict['failed_tests']) > 200 or len(blocks) < counts.get('failures', 0) + counts.get('errors', 0)
            or not all(TEST_ID_RE.match(b['test'] or '') for b in blocks)):
        verdict['unnamed_failures'] = True  # lot interrompu, sortie tronquée… : comparaison à la base incomplète
    verdict['failed_tests'] = verdict['failed_tests'][:200]
    return verdict


# --------------------------------------------------------------------------
# Store durable (verify.sqlite + journaux .noindex)

class VerifyStore:
    """Jobs, cache et observations de vérification dans <state>/verify.sqlite."""

    def __init__(self, state, readonly=False):
        self.state = Path(state)
        self.path = self.state / 'verify.sqlite'
        if readonly:
            if not self.path.is_file():
                raise VerifyRefused('aucun verdict de vérification enregistré')
            import sqlite_wal_kit
            self.db, self._ro_tmpdir = sqlite_wal_kit.open_ro_wal_safe(self.path, timeout=5)
            if self.db is None:
                raise VerifyRefused('aucun verdict de vérification enregistré')
            self.db.row_factory = sqlite3.Row
            return
        self._ro_tmpdir = None
        self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(str(self.path), os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        os.close(fd)
        self.db = sqlite3.connect(str(self.path), timeout=5)
        try:
            self.db.row_factory = sqlite3.Row
            import sqlite_wal_kit
            sqlite_wal_kit.check_component_version(self.db, 'reprise_verify', 1)
            sqlite_wal_kit.enable_wal(self.db, busy_timeout_ms=5000)
            sqlite_wal_kit.ensure_schema_migrations(self.db, 'reprise_verify', 1)
            self.db.executescript('''
                CREATE TABLE IF NOT EXISTS verify_jobs(
                    request_key TEXT PRIMARY KEY, project_id TEXT, worktree TEXT, level TEXT,
                    requested_level TEXT, command_sha TEXT, tree_hash TEXT, plan_json TEXT,
                    status TEXT NOT NULL, verdict_json TEXT, harness TEXT, harness_source TEXT,
                    created_at REAL, started_at REAL, finished_at REAL, deadline REAL,
                    runner_pid INTEGER, pgid INTEGER);
                CREATE INDEX IF NOT EXISTS verify_jobs_cache ON verify_jobs(project_id, tree_hash, level, command_sha, status);
                CREATE INDEX IF NOT EXISTS verify_jobs_tree ON verify_jobs(tree_hash, finished_at);
                CREATE TABLE IF NOT EXISTS verify_observations(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, request_key TEXT, project_id TEXT,
                    worktree TEXT, tree_hash TEXT, level TEXT, status TEXT, cached INTEGER, duration_s REAL,
                    harness TEXT, harness_source TEXT, command_sha TEXT, failures INTEGER,
                    imputable INTEGER, regressions_json TEXT, notify_json TEXT);
            ''')
        except BaseException:
            self.db.close()
            raise

    def close(self):
        tmpdir = getattr(self, '_ro_tmpdir', None)
        if tmpdir:
            import sqlite_wal_kit
            sqlite_wal_kit.close_ro_wal_safe(self.db, tmpdir)
            self._ro_tmpdir = None
        else:
            self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    @property
    def logs_dir(self):
        return self.state / 'verify-logs.noindex'

    def prune(self, now=None):
        """Rétention : verdicts 90 j ; journaux 7 j, 5 derniers par worktree, purgés avec le worktree."""
        now = now or time.time()
        cutoff = now - VERDICT_RETENTION_DAYS * 86400
        self.db.execute('DELETE FROM verify_jobs WHERE finished_at IS NOT NULL AND finished_at < ?', (cutoff,))
        self.db.execute('DELETE FROM verify_observations WHERE at < ?', (cutoff,))
        self.db.commit()
        active = {(json.loads(job['plan_json']).get('snapshot') or {}).get('root') for job in self.active_jobs()}
        sweep_snapshots(self.state, active, now)
        logs = self.logs_dir
        if not logs.is_dir():
            return
        by_worktree = {}
        for item in logs.glob('*.json'):
            try:
                meta = json.loads(item.read_text())
            except (OSError, ValueError):
                meta = {}
            by_worktree.setdefault(meta.get('worktree'), []).append((meta.get('at', 0), item))
        for worktree, entries in by_worktree.items():
            entries.sort(key=lambda entry: entry[0], reverse=True)
            gone = not worktree or not Path(worktree).is_dir()
            for rank, (at, item) in enumerate(entries):
                if gone or rank >= LOGS_PER_WORKTREE or at < now - LOG_RETENTION_DAYS * 86400:
                    for path in (item, item.with_suffix('.log')):
                        try:
                            path.unlink()
                        except OSError:
                            pass

    def save_log(self, key, worktree, output, home=None):
        logs = self.logs_dir
        logs.mkdir(mode=0o700, exist_ok=True)

        def opener(path, flags):
            return os.open(path, flags | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        with open(logs / (key + '.log'), 'w', opener=opener) as stream:
            stream.write(redact(output, home))
        with open(logs / (key + '.json'), 'w', opener=opener) as stream:
            json.dump({'worktree': str(worktree), 'at': time.time()}, stream)

    def job(self, key):
        row = self.db.execute('SELECT * FROM verify_jobs WHERE request_key=?', (key,)).fetchone()
        return dict(row) if row else None

    def _one(self, sql, args):
        row = self.db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def cached(self, project_id, tree, level, command_sha):
        return self._one('SELECT * FROM verify_jobs WHERE project_id=? AND tree_hash=? AND level=? AND command_sha=?'
                         ' AND status IN (%s) ORDER BY finished_at DESC LIMIT 1' % ','.join('?' * len(CACHEABLE)),
                         (project_id, tree, level, command_sha, *CACHEABLE))

    def cached_full(self, project_id, tree, interpreter):
        """Verdict full du même arbre et du même interpréteur (couvre une demande targeted)."""
        for row in self.db.execute('SELECT * FROM verify_jobs WHERE project_id=? AND tree_hash=? AND level=?'
                                   ' AND status IN (%s) ORDER BY finished_at DESC' % ','.join('?' * len(CACHEABLE)),
                                   (project_id, tree, 'full', *CACHEABLE)):
            if json.loads(row['plan_json']).get('interpreter') == interpreter:
                return dict(row)
        return None

    def active(self, project_id, tree, level, command_sha):
        return self._one("SELECT * FROM verify_jobs WHERE project_id=? AND tree_hash=? AND level=? AND command_sha=?"
                         " AND status IN ('queued','running') ORDER BY created_at DESC LIMIT 1",
                         (project_id, tree, level, command_sha))

    def active_jobs(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM verify_jobs WHERE status IN ('queued','running')")]

    def create(self, key, project_id, worktree, plan, harness, harness_source):
        now = time.time()
        self.db.execute(
            'INSERT INTO verify_jobs(request_key,project_id,worktree,level,requested_level,command_sha,tree_hash,'
            'plan_json,status,harness,harness_source,created_at,deadline) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (key, project_id, str(worktree), plan['level'], plan['requested_level'], plan['command_sha'],
             plan['tree_hash'], json.dumps(plan, ensure_ascii=False), 'queued', harness, harness_source, now,
             now + MAX_QUEUE_S + _run_budget(plan)))
        self.db.commit()

    def waiting(self, key, runner_pid):
        """Le lanceur attend son tour : son PID prouve que le job en file n'est pas perdu."""
        self.db.execute("UPDATE verify_jobs SET runner_pid=? WHERE request_key=? AND status='queued'",
                        (runner_pid, key))
        self.db.commit()

    def ahead(self, key):
        """Jobs actifs admis avant celui-ci."""
        return self.db.execute(
            "SELECT count(*) FROM verify_jobs o, verify_jobs me WHERE me.request_key=? AND o.status IN"
            " ('queued','running') AND o.rowid < me.rowid", (key,)).fetchone()[0]

    def set_deadline(self, key, deadline):
        self.db.execute('UPDATE verify_jobs SET deadline=? WHERE request_key=?', (deadline, key))
        self.db.commit()

    def started(self, key, runner_pid=None, pgid=None):
        self.db.execute("UPDATE verify_jobs SET status='running', started_at=coalesce(started_at, ?),"
                        " runner_pid=coalesce(?, runner_pid), pgid=coalesce(?, pgid) WHERE request_key=?"
                        " AND status IN ('queued','running')", (time.time(), runner_pid, pgid, key))
        self.db.commit()

    def finish(self, key, verdict):
        cur = self.db.execute(
            "UPDATE verify_jobs SET status=?, verdict_json=?, finished_at=? WHERE request_key=?"
            " AND status IN ('queued','running')",
            (verdict['status'], json.dumps(verdict, ensure_ascii=False), time.time(), key))
        self.db.commit()
        return cur.rowcount > 0

    def observe(self, job, verdict, cached, imputable=False, regressions=(), harness=None, harness_source=None):
        """Observation de fiabilité (#325) avec ses notifications (champ notify)."""
        worktree = job['worktree']
        who = harness if harness is not None else job.get('harness')
        source = harness_source if harness is not None else job.get('harness_source')
        failures = len(verdict.get('failed_tests') or []) or len(verdict.get('failures') or [])
        notify = []
        if not cached:
            if verdict['status'] == 'failed' and verdict.get('level') == 'full':
                notify.append('full_failed')
            recent = self.db.execute(
                'SELECT status, failures FROM verify_observations WHERE worktree=? AND harness IS ? AND cached=0 '
                'ORDER BY id DESC LIMIT 2', (worktree, who)).fetchall()
            if (verdict['status'] == 'failed' and len(recent) == 2
                    and all(r['status'] == 'failed' for r in recent)
                    and failures >= (recent[0]['failures'] or 0) >= (recent[1]['failures'] or 0)):
                notify.append('repeated_failures_no_progress')
            if verdict['status'] in ('error', 'timeout') and recent and recent[0]['status'] in ('error', 'timeout'):
                notify.append('repeated_infrastructure_failure')
        self.db.execute(
            'INSERT INTO verify_observations(at,request_key,project_id,worktree,tree_hash,level,status,cached,'
            'duration_s,harness,harness_source,command_sha,failures,imputable,regressions_json,notify_json)'
            ' VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (time.time(), job['request_key'], job['project_id'], worktree, job['tree_hash'], verdict.get('level'),
             verdict['status'], int(bool(cached)), verdict.get('duration_s'), who, source, job['command_sha'],
             failures, int(bool(imputable)), json.dumps(list(regressions)), json.dumps(notify) if notify else None))
        self.db.commit()
        return notify

    def latest_for_tree(self, tree, level=None):
        if level:
            return self._one("SELECT * FROM verify_jobs WHERE tree_hash=? AND level=? AND status NOT IN"
                             " ('queued','running') ORDER BY finished_at DESC LIMIT 1", (tree, level))
        return self._one("SELECT * FROM verify_jobs WHERE tree_hash=? AND status NOT IN ('queued','running')"
                         " ORDER BY finished_at DESC LIMIT 1", (tree,))


def _run_budget(plan):
    """Borne d'une exécution : la suite, sa relance et la base."""
    return plan['timeout'] * 3 + 120


def turn_wait_seconds(state, since, now=None):
    """Durée, depuis since, pendant laquelle des tests demandés par un tour DSH étaient en file ou en cours.

    Lecture seule ; 0 si rien n'est lisible. Deux tours DSH simultanés partagent ce temps : sans gravité,
    il ne fait qu'allonger un délai borné par l'appelant."""
    now = now or time.time()
    try:
        store = VerifyStore(state, readonly=True)
    except (VerifyRefused, OSError, sqlite3.Error):
        return 0.0
    try:
        rows = store.db.execute('SELECT created_at, finished_at FROM verify_jobs WHERE harness_source=?'
                                ' AND created_at>=? ORDER BY created_at', (DSH_TURN, since)).fetchall()
    except sqlite3.Error:
        return 0.0
    finally:
        store.close()
    total, end = 0.0, since
    for row in rows:
        stop = row['finished_at'] or now
        total += max(0.0, stop - max(row['created_at'], end))
        end = max(end, stop)
    return total


def _alive(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def reap_stale(store, job):
    """Job actif dont le lanceur est mort ou la deadline dépassée : error (interrompu), groupe tué."""
    if job is None or job['status'] not in ACTIVE:
        return job
    now = time.time()
    lost = bool(job['runner_pid']) and not _alive(job['runner_pid'])
    late = bool(job['deadline']) and now > job['deadline']
    never = job['status'] == 'queued' and not job['runner_pid'] and now - (job['created_at'] or now) > 120
    if not (lost or late or never):
        return job
    if job['pgid']:
        _kill_group(job['pgid'])
    plan = json.loads(job['plan_json'])
    _remove_snapshot((plan.get('snapshot') or {}).get('root'))
    verdict = _base_verdict(plan, cached=False)
    verdict.update(status='error', reason='deadline_exceeded' if late and not lost else 'runner_lost',
                   imputation='excluded')
    if store.finish(job['request_key'], verdict):
        store.observe(store.job(job['request_key']), verdict, cached=False)
    return store.job(job['request_key'])


# --------------------------------------------------------------------------
# Exécution d'un job

def _base_verdict(plan, cached):
    verdict = {'status': None, 'level': plan['level'], 'requested_level': plan['requested_level'],
               'tree_hash': plan['tree_hash'], 'command': plan['command'], 'cwd': plan['cwd'],
               'interpreter': plan['interpreter'], 'cached': cached,
               'partial': plan['level'] == 'targeted', 'selected': plan.get('selected'), 'total': plan.get('total')}
    if plan.get('reason'):
        verdict['escalation_reason'] = plan['reason']
    if plan.get('snapshot'):
        verdict['snapshot'] = _snapshot_view(plan)
    return verdict


FIXTURES = ('setUpClass', 'tearDownClass', 'setUpModule', 'tearDownModule')


def _base_names(verdict):
    """Tests en échec d'un verdict de base ; None s'il a échoué sans en nommer aucun (suite interrompue)."""
    names = set(verdict.get('failed_tests') or [])
    return None if verdict.get('status') == 'failed' and not names else names


def _rerun_argv(plan, ids):
    if (not plan.get('rerun_argv') or not ids or not all(TEST_ID_RE.match(i) for i in ids)
            or any(i.rsplit('.', 1)[-1] in FIXTURES for i in ids)):  # setUpClass n'est pas un test relançable
        return None
    return _expand(plan['rerun_argv'], ids)


def _base_failures(store, job, plan, worktree, run, home):
    """Tests en échec sur la base : cache, sinon exécution bornée d'une copie git archive (TMPDIR)."""
    mb = plan.get('merge_base')
    if not mb:
        return None
    try:
        base_tree = _git(worktree, 'rev-parse', mb + '^{tree}').strip()
    except (VerifyRefused, OSError, subprocess.SubprocessError):
        return None
    hit = store.cached(job['project_id'], base_tree, plan['level'], plan['command_sha'])
    if hit:
        return _base_names(json.loads(hit['verdict_json']))
    tmp = Path(tempfile.mkdtemp(prefix='rv-base-', dir=_tmp_root())).resolve()
    try:
        _mark_scratch(tmp)
        target = tmp / 'tree'
        try:
            _extract_archive(worktree, mb, target, timeout=120, allow_symlinks=False)
        except VerifyRefused:
            return None
        cwd = target / plan['cwd']
        if not cwd.is_dir():
            return set()
        base_plan = dict(plan, tree_hash=base_tree, requested_level=plan['level'], reason=None, snapshot=None)
        verdict = dict(_base_verdict(base_plan, cached=False),
                       **classify(run(plan['argv'], cwd, target, plan['timeout'], git_common=None), home))
        if verdict['status'] not in ('passed', 'failed') or _base_names(verdict) is None:
            return None
        # Gardé en cache : la base n'est testée qu'une fois pour toutes les demandes qui la partagent.
        key = KEY_PREFIX + uuid.uuid4().hex
        store.create(key, job['project_id'], worktree, base_plan, None, 'base')
        store.finish(key, dict(verdict, imputation=None))
        return _base_names(verdict)
    except (OSError, subprocess.SubprocessError, tarfile.TarError):
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _wait_turn(store, key, plan):
    """File d'attente : au plus MAX_CONCURRENT exécutions, dans l'ordre d'admission."""
    store.waiting(key, os.getpid())
    while store.ahead(key) >= MAX_CONCURRENT:
        for job in store.active_jobs():
            if job['request_key'] != key:
                reap_stale(store, job)
        job = store.job(key)
        if job is None or job['status'] not in ACTIVE:
            return False
        if time.time() > job['deadline'] - _run_budget(plan):
            raise TimeoutError('file de vérification')
        time.sleep(.5)
    store.set_deadline(key, time.time() + _run_budget(plan))
    return True


def run_job(state, key, isolation='sandbox-exec'):
    """Exécute un job enregistré et consigne verdict + observation. Synchrone."""
    store = VerifyStore(state)
    try:
        job = store.job(key)
        if job is None or job['status'] not in ACTIVE:
            return job
        plan = json.loads(job['plan_json'])
        worktree = Path(job['worktree'])
        snapshot = plan.get('snapshot') or {}
        tree = Path(snapshot['root']) / 'tree' if snapshot else worktree
        if not _wait_turn(store, key, plan):
            return store.job(key)
        store.started(key, runner_pid=os.getpid())
        home = os.path.expanduser('~')
        deny = plan.get('deny_paths') or []
        allow = plan.get('allow_read') or []

        def run(argv, cwd, tree, timeout, git_common=plan.get('git_common'), on_start=None):
            return execute(argv, cwd, tree, timeout, git_common=git_common, deny_paths=deny, allow_read=allow,
                           isolation=isolation, on_start=on_start)

        deadline = time.monotonic() + plan['timeout']
        missing = [d for d in (plan.get('snapshot_deps') or []) if not (tree / d).exists()]
        if snapshot.get('mode') == 'git_archive' and missing:
            verdict = _base_verdict(plan, cached=False)
            verdict.update(status='error', reason='snapshot_without_deps: ' + ', '.join(missing),
                           imputation='excluded')
            store.finish(key, verdict)
            store.observe(store.job(key), verdict, cached=False)
            return store.job(key)
        raw = run(plan['argv'], tree / plan['cwd'], tree, plan['timeout'],
                  on_start=lambda pid: store.started(key, pgid=pid))
        verdict = _base_verdict(plan, cached=False)
        verdict.update(classify(raw, home))
        # Flaky : les tests en échec sont relancés une fois ; s'ils passent, aucune imputation.
        if verdict['status'] == 'failed' and verdict['failed_tests']:
            rerun = _rerun_argv(plan, verdict['failed_tests'])
            remaining = deadline - time.monotonic()
            if rerun and remaining > 1:
                second = classify(run(rerun, tree / plan['rerun_cwd'], tree, remaining), home)
                if second['status'] == 'passed':
                    verdict['status'] = 'flaky'
                    verdict['flaky_tests'] = verdict['failed_tests']
                elif second['status'] == 'failed' and second['failed_tests']:
                    again = set(second['failed_tests'])
                    flaky = sorted(set(verdict['failed_tests']) - again)
                    if flaky:
                        verdict['flaky_tests'] = flaky
                        verdict['failed_tests'] = sorted(again & set(verdict['failed_tests'])) or sorted(again)
        imputable, regressions = False, []
        if verdict['status'] == 'failed':
            base = _base_failures(store, job, plan, worktree, run, home)
            if base is None:
                verdict.update(regressions=None, imputation='base_unknown')
            else:
                regressions = sorted(set(verdict['failed_tests']) - base)
                imputable = bool(regressions)
                verdict.update(regressions=regressions[:50],
                               preexisting_failures=len(set(verdict['failed_tests']) & base))
                if imputable:
                    verdict['imputation'] = 'regression'
                    # Les extraits sont bornés : montrer d'abord les régressions, pas les échecs déjà connus.
                    blocks = sorted(parse_unittest(raw['output'])['failures'],
                                    key=lambda block: block['test'] not in regressions)
                    verdict['failures'], omitted = compact_failures(blocks, home)
                    if omitted:
                        verdict['failures_omitted'] = omitted
                elif verdict.get('unnamed_failures'):
                    verdict.update(regressions=None, imputation='base_unknown')
                else:
                    verdict.update(status='known_failures', imputation='preexisting')
        else:
            verdict['imputation'] = 'excluded' if verdict['status'] in ('error', 'timeout', 'flaky') else None
        if verdict['status'] != 'passed' and raw.get('output'):
            store.save_log(key, worktree, raw['output'], home)
            verdict['log_retained'] = True
        store.finish(key, verdict)
        notify = store.observe(store.job(key), verdict, cached=False, imputable=imputable, regressions=regressions)
        if notify:
            verdict['notify'] = notify
            store.db.execute('UPDATE verify_jobs SET verdict_json=? WHERE request_key=?',
                             (json.dumps(verdict, ensure_ascii=False), key))
            store.db.commit()
        store.prune()
        return store.job(key)
    except BaseException as exc:  # jamais de job bloqué en running (SIGTERM compris)
        try:
            job = store.job(key)
            if job and job['status'] in ACTIVE:
                verdict = _base_verdict(json.loads(job['plan_json']), cached=False)
                verdict.update(status='error', reason='runner_error: %s' % type(exc).__name__, imputation='excluded')
                if store.finish(key, verdict):
                    store.observe(store.job(key), verdict, cached=False)
        except Exception:
            pass
        raise
    finally:
        try:
            plan_root = (json.loads(store.job(key)['plan_json']).get('snapshot') or {}).get('root')
        except Exception:
            plan_root = None
        _remove_snapshot(plan_root)
        store.close()


# --------------------------------------------------------------------------
# API du pont

def _response(job, cached):
    verdict = json.loads(job['verdict_json'])
    verdict['cached'] = cached
    return {'status': 'finished', 'request_key': job['request_key'], 'backend': 'verify',
            'completed': True, 'verdict': verdict}


def spawn_runner(state, key):
    """Lanceur détaché (nouvelle session) : le job survit à la fin du pont, borné par son timeout."""
    env = {k: os.environ[k] for k in ENV_ALLOW if k in os.environ}
    env.setdefault('PATH', DEFAULT_PATH)
    env['HOME'] = os.path.expanduser('~')
    process = subprocess.Popen([sys.executable, '-B', str(Path(__file__).resolve()), 'run', '--state', str(state),
                                '--job', key], cwd=str(state), env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                               close_fds=True)
    # Récolte du lanceur sans bloquer le pont (pas de zombie tant que le pont vit).
    threading.Thread(target=process.wait, daemon=True).start()


def _dedup_or_busy(store, project, plan):
    """Job identique déjà actif (dédupliqué) ou plafond atteint ; None sinon."""
    current = reap_stale(store, store.active(project['id'], plan['tree_hash'], plan['level'], plan['command_sha']))
    if current is not None and current['status'] in ACTIVE:
        return {'status': 'admitted', 'request_key': current['request_key'], 'deduplicated': True,
                'level': current['level'], 'tree_hash': current['tree_hash'],
                'next_call': {'tool': 'wait_result', 'request_key': current['request_key']}}
    for job in store.active_jobs():
        reap_stale(store, job)
    if len(store.active_jobs()) >= MAX_ACTIVE:
        return {'status': 'busy', 'reason_code': 'verify_busy', 'automatic_retry': False,
                'reason': 'File de vérification pleine (%d) ; réessayer plus tard.' % MAX_ACTIVE}
    return None


def submit(state, default_root, args, *, harness=None, harness_source=None, spawn=None, registry=None):
    """reprise_verify : verdict en cache, job en cours (dédupliqué) ou nouveau job admis."""
    if not isinstance(args, dict) or args.keys() - {'project', 'worktree', 'issue', 'level'}:
        raise VerifyRefused('Arguments : {project?, worktree?, issue?, level?}')
    level = args.get('level', 'targeted')
    if level not in LEVELS:
        raise VerifyRefused('level : targeted ou full')
    from project_registry import ProjectRegistry
    own = registry is None
    registry = registry or ProjectRegistry(state)
    try:
        project = find_project(registry, default_root, args.get('project'))
    finally:
        if own:
            registry.close()
    if not project.get('verify'):
        raise VerifyRefused('commande de vérification non déclarée pour ce projet (project-verify-set)')
    config = validate_config(project['verify'])
    worktree, git_common = resolve_location(project, default_root, args.get('worktree'), args.get('issue'))
    bases = _allowed_bases(project)
    plan = make_plan(project, worktree, level, config)
    plan['git_common'] = str(git_common)
    # Lectures refusées dans le bac à sable : les autres workspaces du projet.
    plan['deny_paths'] = sorted(b for b in bases if not (worktree == Path(b) or Path(b) in worktree.parents))
    if plan['argv'][0] == sys.executable:
        plan['allow_read'] = sorted({sys.prefix, sys.base_prefix})
    store = VerifyStore(state)
    try:
        hit = store.cached(project['id'], plan['tree_hash'], plan['level'], plan['command_sha'])
        if hit is None and plan['level'] == 'targeted':
            hit = store.cached_full(project['id'], plan['tree_hash'], plan['interpreter'])
        if hit is not None:
            store.observe(hit, json.loads(hit['verdict_json']), cached=True,
                          harness=harness, harness_source=harness_source)
            return _response(hit, cached=True)
        early = _dedup_or_busy(store, project, plan)
        if early is not None:
            return early
    finally:
        store.close()
    # Cache manqué : l'état testé est figé hors du worktree, puis replanifié sur l'instantané (#431).
    snap = take_snapshot(state, worktree, config)
    key = None
    try:
        snap_plan = make_plan(project, Path(snap['root']) / 'tree', level, config, snap=snap)
        snap_plan.update(git_common=plan['git_common'], deny_paths=plan['deny_paths'],
                         snapshot={k: snap[k] for k in ('mode', 'root', 'seconds', 'fallback_reason') if k in snap})
        if 'allow_read' in plan:
            snap_plan['allow_read'] = plan['allow_read']
        plan = snap_plan
        with VerifyStore(state) as store:
            hit = store.cached(project['id'], plan['tree_hash'], plan['level'], plan['command_sha'])
            if hit is None and plan['level'] == 'targeted':
                hit = store.cached_full(project['id'], plan['tree_hash'], plan['interpreter'])
            if hit is not None:
                store.observe(hit, json.loads(hit['verdict_json']), cached=True,
                              harness=harness, harness_source=harness_source)
                return _response(hit, cached=True)
            early = _dedup_or_busy(store, project, plan)
            if early is not None:
                return early
            key = KEY_PREFIX + uuid.uuid4().hex
            store.create(key, project['id'], worktree, plan, harness, harness_source)
    finally:
        if key is None:
            _remove_snapshot(snap['root'])
    try:
        (spawn or spawn_runner)(state, key)
    except OSError:
        with VerifyStore(state) as store:
            verdict = _base_verdict(plan, cached=False)
            verdict.update(status='error', reason='spawn_failed', imputation='excluded')
            store.finish(key, verdict)
        _remove_snapshot(snap['root'])
    return {'status': 'admitted', 'request_key': key, 'level': plan['level'],
            'requested_level': plan['requested_level'], 'tree_hash': plan['tree_hash'],
            'timeout_s': plan['timeout'], 'next_call': {'tool': 'wait_result', 'request_key': key}}


def is_key(key):
    return isinstance(key, str) and key.startswith(KEY_PREFIX)


def wait(state, key, seconds, cancel=None):
    """Attente bornée d'un verdict (thread worker : connexion propre à chaque lecture)."""
    cancel = cancel or threading.Event()
    deadline = time.monotonic() + seconds
    while True:
        with VerifyStore(state) as store:
            job = reap_stale(store, store.job(key))
        if job is None:
            raise VerifyRefused('request_key de vérification inconnue')
        if job['status'] not in ACTIVE:
            return _response(job, cached=False)
        if cancel.is_set() or time.monotonic() >= deadline:
            return {'status': 'running', 'request_key': key, 'backend': 'verify', 'completed': False,
                    'idle': True, 'next_action': 'wait_result', 'level': job['level']}
        cancel.wait(min(0.25, max(0.0, deadline - time.monotonic())))


def default_state():
    from app_paths import state_directory
    return state_directory(Path(__file__).parent)


def require_passed(state, worktree, level=None):
    """(ok, statut) : le dernier verdict de l'arbre courant (du niveau demandé) est passed.

    Lecture seule, fail-closed : base absente ou illisible, aucun verdict : refus."""
    try:
        tree = tree_hash(worktree)
        store = VerifyStore(state, readonly=True)
    except (VerifyRefused, OSError, sqlite3.Error, subprocess.SubprocessError):
        return False, 'no_verdict'
    try:
        job = store.latest_for_tree(tree, level)
    except sqlite3.Error:
        return False, 'no_verdict'
    finally:
        store.close()
    if job is None:
        return False, 'no_verdict'
    return job['status'] == 'passed', job['status']


def main(argv=None):
    parser = argparse.ArgumentParser(description='Lanceur détaché de reprise_verify (#327).')
    sub = parser.add_subparsers(dest='command', required=True)
    run = sub.add_parser('run')
    run.add_argument('--state', required=True)
    run.add_argument('--job', required=True)
    check = sub.add_parser('check', help='voie opérateur : soumet puis attend un verdict (même service que MCP)')
    check.add_argument('--state', help='état Reprise (défaut : état standard ; celui du pont expert)')
    check.add_argument('--project-root', required=True, help='emplacement du projet (racine ou workspace)')
    check.add_argument('--project')
    check.add_argument('--worktree')
    check.add_argument('--level', choices=LEVELS, default='full')
    check.add_argument('--wait', type=float, default=MAX_TIMEOUT)
    args = parser.parse_args(argv)
    if args.command == 'check':
        state = args.state or default_state()
        request = {'level': args.level}
        request.update({k: v for k, v in (('project', args.project), ('worktree', args.worktree)) if v})
        try:
            result = submit(state, args.project_root, request, harness='operator', harness_source='cli')
            if result.get('status') == 'admitted':
                result = wait(state, result['request_key'], args.wait)
        except VerifyRefused as exc:
            print(json.dumps({'status': 'refused', 'message': str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if (result.get('verdict') or {}).get('status') == 'passed' else 1
    if not is_key(args.job):
        return 2

    def terminate(signum, frame):
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGTERM, terminate)
    run_job(args.state, args.job)
    return 0


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.exit(main())
