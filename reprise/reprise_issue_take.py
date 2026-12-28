# -*- coding: utf-8 -*-
"""Prise d'une issue par un harness (#299, lot L3 « prendre »).

take() enchaine, de facon idempotente et recuperable :

  begin_op -> claim registre (claim_pending) -> issue.claim GitHub (L2) ->
  git fetch + git worktree add <workspace>/issues/<n>/ sur la branche liee
  (sous operation_lock(common_dir)) -> transition taken (+ base_sha) -> finish_op.

- L'acteur et son harness viennent du registre des jetons (reprise_gh_actors),
  jamais d'un argument d'outil ; le workspace et le depot viennent de la
  configuration de lancement du pont, jamais de l'appelant.
- Cle d'idempotence par generation de reservation : « issue.take:<repo>#<n>@<t> »
  ou <t> est le created_at de la reservation (relu si elle est deja a l'acteur,
  sinon egal au now passe a WorkStore.claim). Un rappel apres crash retrouve
  la meme cle (pending) et rejoue chaque etape, chacune etant idempotente.
- Refus = phrases fixes (WorkError) ; le detail brut git/GitHub ne va que dans
  l'audit JSONL.
- Perimetre (#299 L4) : le corps de l'issue (lu par get_issue) peut porter un bloc
  de code ```reprise-perimetre : une glob relative par ligne (autorisee), « !glob »
  pour interdire, lignes vides et « # commentaire » ignorees, 50 lignes au plus.
  Etiquette sensible a la casse ; « src/ » designe le seul chemin src (ecrire src/**).
  Bloc absent -> perimetre par defaut (tout sauf les interdits implicites). Bloc
  invalide (glob absolue, '..', vide, plusieurs blocs, bloc non ferme, trop long)
  -> refus fixe avant toute ecriture GitHub. Le perimetre valide est stocke dans
  work_issues.perimeter_json a la transition taken et FIGE pour la reservation :
  une modification ulterieure du corps est sans effet (nouvelle prise requise).

Convention du depot : compatible Python 3.9, zero dependance.
"""
import calendar
import json
import os
import re
import stat
import subprocess
import time

import perimetre_guard
import reprise_gh
import reprise_gh_actors
import reprise_issue_work as work

OP = 'issue.take'
ISSUES_DIR = 'issues'
GIT_TIMEOUT = 120
STATUS_TAKEN = 'taken'
STATUS_ALREADY = 'already_yours'
_AUDIT_DETAIL = 300
_SLUG_RE = re.compile(r'[^a-z0-9]+')
_GITHUB_URL_RE = re.compile(r'^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)'
                            r'(?P<slug>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$')
STALE_CLAIM_SECONDS = 24 * 3600
_MARKER_RE = re.compile(r'<!-- agent-claim: (?P<harness>[A-Za-z0-9._-]+) (?P<stamp>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z) '
                        r'branch=\S+ -->')
_CITED_SHA_RE = re.compile(r'`([0-9a-f]{7,40})`')
MAX_CITED_SHAS = 5
_OWNER_ACTIVE = (work.CLAIM_PENDING, work.TAKEN, work.SAVE_PENDING, work.FINISH_PENDING)
PERIMETER_INFO = 'reprise-perimetre'
MAX_PERIMETER_LINES = 50
MAX_PERIMETER_GLOB_CHARS = 200
_FENCE_RE = re.compile(r'^ {0,3}(`{3,}|~{3,})[ \t]*([^`\s]*)[^`]*$')
_DRIVE_RE = re.compile(r'^[A-Za-z]:')
_GLOB_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')


class AuthRefused(work.WorkError):
    message = "Jeton d'acteur absent, invalide ou revoque : prise d'issue refusee."


class ClaimUnproven(work.IssueTaken):
    """Reservation recente dont un commit annonce est introuvable sur le remote."""

    def __init__(self, harness, missing):
        super(ClaimUnproven, self).__init__(harness)
        self.missing = missing
        self.args = ('%s ; réservation non prouvée : commit %s introuvable sur le remote (non poussé ?)'
                     % (self.args[0], ', '.join(missing)),)


class PolicyRefused(work.WorkError):
    message = "Prise d'issue refusee par la politique Reprise (issue.claim)."


class WorkspaceRefused(work.WorkError):
    message = "Workspace de travail invalide : signale-le a l'operateur."


class WorktreeRefused(work.WorkError):
    message = "Dossier de travail de l'issue refuse (hors zone issues/, lien symbolique ou deja occupe)."


class GitHubFailed(work.WorkError):
    message = "Reservation GitHub interrompue : relance reprise_issue_take."


class GitFailed(work.WorkError):
    message = "Preparation git du dossier de travail interrompue : relance reprise_issue_take."


class BranchBusy(work.WorkError):
    message = ("Branche de l'issue ouverte dans un autre worktree : l'operateur doit le retirer "
               "(git worktree remove) avant la prise.")


class WorktreeTampered(work.WorkError):
    message = ("Fichier .git du dossier de travail modifie ou invalide : operations git refusees ; "
               "l'operateur doit inspecter le worktree.")


class FinishedRefused(work.WorkError):
    message = "Issue deja terminee par toi : rien a reprendre."


class PerimeterBlockRefused(work.WorkError):
    message = ("Bloc reprise-perimetre invalide dans le corps de l'issue : une glob relative par ligne "
               "(sans '..' ni chemin absolu, '!glob' pour interdire), 50 lignes au plus, un seul bloc ferme.")

    def __init__(self, detail):
        super(PerimeterBlockRefused, self).__init__()
        self.detail = detail


# ------------------------------------------------------------------ perimetre

def _check_glob(glob):
    if not glob or len(glob) > MAX_PERIMETER_GLOB_CHARS or _GLOB_CONTROL_RE.search(glob):
        raise PerimeterBlockRefused('glob vide, trop longue ou avec caractere de controle')
    if glob.startswith(('/', '\\', '~')) or _DRIVE_RE.match(glob):
        raise PerimeterBlockRefused('glob absolue : %r' % glob)
    if '..' in glob.replace('\\', '/').split('/'):
        raise PerimeterBlockRefused("glob avec '..' : %r" % glob)
    if glob.startswith('!'):
        raise PerimeterBlockRefused('double negation : %r' % glob)
    try:
        perimetre_guard.normaliser_chemin(glob)
    except ValueError as exc:
        raise PerimeterBlockRefused('%s : %r' % (exc, glob)) from None
    return glob


def parse_perimeter(body):
    """Bloc ```reprise-perimetre du corps -> {'allowed': [...], 'prohibited': [...]}, None si absent.

    allowed vide (seulement des « !glob ») = tout autorise sauf les interdits. Invalide -> refus."""
    if not isinstance(body, str) or PERIMETER_INFO not in body:
        return None
    lines = body.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    blocks, i = [], 0
    while i < len(lines):
        match = _FENCE_RE.match(lines[i])
        if not match:
            i += 1
            continue
        fence, info = match.group(1), match.group(2)
        end = i + 1
        while end < len(lines):
            close = lines[end].strip()
            if close.startswith(fence[0] * len(fence)) and not close.strip(fence[0]):
                break
            end += 1
        if info == PERIMETER_INFO:
            if end >= len(lines):
                raise PerimeterBlockRefused('bloc non ferme')
            blocks.append(lines[i + 1:end])
        i = end + 1
    if not blocks:
        return None  # mention hors bloc de code : bloc absent
    if len(blocks) > 1:
        raise PerimeterBlockRefused('plusieurs blocs reprise-perimetre')
    content = blocks[0]
    if len(content) > MAX_PERIMETER_LINES:
        raise PerimeterBlockRefused('bloc de plus de %d lignes' % MAX_PERIMETER_LINES)
    allowed, prohibited = [], []
    for raw in content:
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('!'):
            prohibited.append(_check_glob(line[1:].strip()))
        else:
            allowed.append(_check_glob(line))
    if not allowed and not prohibited:
        raise PerimeterBlockRefused('bloc vide')
    return {'allowed': allowed, 'prohibited': prohibited}


# ------------------------------------------------------------------ git

# Variables qui designent un autre depot que cwd : jamais heritees de l'environnement.
_GIT_LOCATION_VARS = ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_COMMON_DIR', 'GIT_OBJECT_DIRECTORY',
                      'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_NAMESPACE')


def _git_env():
    env = {key: value for key, value in os.environ.items() if key not in _GIT_LOCATION_VARS}
    env.update({'GIT_TERMINAL_PROMPT': '0', 'LC_ALL': 'C'})
    return env


def _git(cwd, *args):
    """git sans prompt ; sortie standard (strip). Echec -> CalledProcessError."""
    code, out, err = run_git(cwd, args)
    if code != 0:
        raise subprocess.CalledProcessError(code, ('git',) + args, out, err)
    return out.strip()


def _git_ok(cwd, *args):
    try:
        _git(cwd, *args)
        return True
    except subprocess.CalledProcessError:
        return False


# ------------------------------------------------------------------ worktree epingle (#315)
# Le contenu d'un worktree est controle par son harness : git ne doit jamais y
# relire un fichier .git reecrit (gitdir: ./x, x/config avec core.fsmonitor).
# Le dossier d'administration est prouve par sa reference retour (hors worktree),
# l'empreinte du fichier .git est figee a la prise, et git recoit GIT_DIR et
# GIT_WORK_TREE explicites, sans fsmonitor, hooks ni configuration systeme.
# run_git est le SEUL point d'appel git des modules d'issue (test statique).
GIT_SAFE = ('-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null')
PIN_NAME = 'reprise-pin.json'
_PINNED = set()  # racines epinglees dans ce processus : un .git devenu dossier reste refuse


def _resolve(base, value):
    return os.path.realpath(value if os.path.isabs(value) else os.path.join(base, value))


def worktree_git_dir(worktree):
    """(admin dir, contenu, inode) du fichier .git d'un worktree lie ; toute anomalie -> WorktreeTampered.

    gitdir absolu ou relatif au worktree (worktree.useRelativePaths), memes controles :
    dossier d'administration hors du worktree, reference retour vers ce .git."""
    root = os.path.realpath(worktree)
    dot = os.path.join(root, '.git')
    try:
        info = os.lstat(dot)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
            raise WorktreeTampered()
        with open(dot, 'rb') as handle:
            content = handle.read(4097).decode('utf-8')
        match = re.fullmatch(r'gitdir: ([^\n\x00]+)\n?', content)
        git_dir = _resolve(root, match.group(1)) if match else None
        if not git_dir or git_dir == root or git_dir.startswith(root + os.sep):
            raise WorktreeTampered()
        with open(os.path.join(git_dir, 'gitdir'), encoding='utf-8') as handle:
            back = handle.read(4097).strip()
    except (OSError, UnicodeError):
        raise WorktreeTampered() from None
    if not back or '\x00' in back or _resolve(git_dir, back) != dot:
        raise WorktreeTampered()
    return git_dir, content, info.st_ino


def read_pin(git_dir):
    try:
        with open(os.path.join(git_dir, PIN_NAME), encoding='utf-8') as handle:
            return json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise WorktreeTampered() from None


def safe_git_env(worktree, require_pin=False):
    """Environnement git epingle ; .git change depuis la prise (contenu ou inode) -> refus."""
    git_dir, content, inode = worktree_git_dir(worktree)
    pin = read_pin(git_dir)
    if (pin is None and require_pin) or (pin is not None and (pin.get('git_file') != content
                                                               or pin.get('inode') != inode)):
        raise WorktreeTampered()
    _PINNED.add(os.path.realpath(worktree))
    return {'GIT_DIR': git_dir, 'GIT_WORK_TREE': os.path.realpath(worktree), 'GIT_CONFIG_NOSYSTEM': '1'}


def _pinned_env(cwd):
    """Env epingle si cwd est un worktree lie (.git fichier) ou deja epingle ; sinon None (depot principal)."""
    root = os.path.realpath(cwd)
    dot = os.path.join(root, '.git')
    if root in _PINNED or (os.path.lexists(dot) and not os.path.isdir(dot)) or os.path.islink(dot):
        return safe_git_env(root)
    return None


def run_git(cwd, args, env=None, input_text=None, binary=False):
    """Unique appel git : (code, stdout, stderr). Worktree lie -> empreinte reverifiee a chaque appel,
    GIT_DIR/GIT_WORK_TREE explicites, GIT_SAFE ; WorktreeTampered avant tout lancement sinon."""
    base = _git_env()
    pinned = _pinned_env(cwd)
    if pinned:
        base.update(pinned)
        args = GIT_SAFE + tuple(args)
    base.update(env or {})
    if pinned:  # l'env de l'appelant ne remplace jamais GIT_DIR/GIT_WORK_TREE epingles
        base.update(pinned)
    data = input_text.encode('utf-8') if binary and isinstance(input_text, str) else input_text
    done = subprocess.run(('git',) + tuple(args), cwd=cwd, env=base,
                          stdin=subprocess.DEVNULL if input_text is None else None,
                          input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=GIT_TIMEOUT, universal_newlines=not binary)
    return done.returncode, done.stdout, done.stderr


def pinned_git(worktree, env, *args):
    """Sortie brute (texte) d'une commande git epinglee ; echec -> CalledProcessError."""
    code, out, err = run_git(worktree, args, env=env)
    if code != 0:
        raise subprocess.CalledProcessError(code, ('git',) + args, out, err)
    return out


_SETTINGS_RE = re.compile(r'settings.*\.json')
SETTINGS_MAX_BYTES, DENY_MAX_RULES, DENY_MAX_CHARS = 65536, 500, 512


def _strict_object(pairs):
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError('duplicate key')
    return dict(pairs)


def _reject_constant(name):
    raise ValueError('non-standard constant %s' % name)


def restrictive_settings(path):
    """True si le fichier, lu sans suivre de lien, est exactement {"permissions": {"deny": [chaines]}}."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_NONBLOCK', 0))
    except OSError:
        return False
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > SETTINGS_MAX_BYTES:
            return False
        with os.fdopen(descriptor, 'rb') as handle:
            descriptor = None
            raw = handle.read(SETTINGS_MAX_BYTES + 1)
        if len(raw) > SETTINGS_MAX_BYTES:
            return False
        data = json.loads(raw.decode('utf-8'), object_pairs_hook=_strict_object, parse_constant=_reject_constant)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return False
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if not (isinstance(data, dict) and set(data) == {'permissions'}):
        return False
    permissions = data['permissions']
    if not (isinstance(permissions, dict) and set(permissions) == {'deny'}):
        return False
    deny = permissions['deny']
    return (isinstance(deny, list) and len(deny) <= DENY_MAX_RULES
            and all(isinstance(rule, str) and 0 < len(rule) <= DENY_MAX_CHARS for rule in deny))


def exposures(worktree, env):
    """Ce qu'un CLI pourrait suivre ou charger, sans aucune tolerance (claude-code-worker) :
    .claude/settings*.json a la racine, tout .claude/ imbrique, tout lien suivi (120000),
    tout lien sur disque dont la cible sort du worktree. Seule exception : a la racine,
    un .claude/settings*.json purement restrictif (permissions.deny seul, voir
    restrictive_settings) ; tout autre contenu de .claude/ est refuse."""
    root = os.path.realpath(worktree)
    found = []
    for entry in pinned_git(root, env, 'ls-files', '-s', '-z').split('\0'):
        if entry.startswith('120000 '):
            found.append(entry.split('\t', 1)[1] + ' (tracked symlink)')
    for folder, dirs, names in os.walk(root):
        relative = os.path.relpath(folder, root)
        if relative == '.':
            dirs[:] = [d for d in dirs if d != '.git']
        for name in dirs + names:
            path = os.path.join(folder, name)
            shown = os.path.normpath(os.path.join(relative, name))
            if name == '.claude' and (relative != '.' or os.path.islink(path) or name not in dirs):
                found.append(shown + (' (nested .claude)' if relative != '.' else ' (not a plain directory)'))
            elif os.path.islink(path):
                target = os.path.realpath(path)
                if target != root and not target.startswith(root + os.sep):
                    found.append(shown + ' (symlink leaving the worktree)')
            elif name == '.claude':
                for entry in sorted(os.listdir(path)):
                    if not (_SETTINGS_RE.fullmatch(entry) and restrictive_settings(os.path.join(path, entry))):
                        found.append('.claude/' + entry + ' (claude settings or file not purely restrictive)')
    return sorted(set(found))


def pin_worktree(worktree):
    """Fige a la prise l'empreinte du .git (contenu, inode) ; jamais reecrit."""
    git_dir, content, inode = worktree_git_dir(worktree)
    if read_pin(git_dir) is not None:
        return safe_git_env(worktree, require_pin=True)
    try:
        descriptor = os.open(os.path.join(git_dir, PIN_NAME), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        return safe_git_env(worktree, require_pin=True)
    with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
        json.dump({'git_file': content, 'inode': inode}, handle, sort_keys=True)
    return safe_git_env(worktree, require_pin=True)


def repo_from_workspace(workspace, remote='origin'):
    """OWNER/REPO lu sur l'URL GitHub du remote du workspace (None sinon)."""
    try:
        url = _git(workspace, 'remote', 'get-url', remote)
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired):
        return None
    match = _GITHUB_URL_RE.match(url)
    return match.group('slug') if match else None


def check_workspace(workspace):
    """(workspace reel, common_dir absolu) ; workspace = racine d'un depot git, sans lien symbolique."""
    if not isinstance(workspace, str) or not os.path.isabs(workspace):
        raise WorkspaceRefused()
    try:
        info = os.lstat(workspace)
    except OSError:
        raise WorkspaceRefused() from None
    real = os.path.realpath(workspace)
    if not stat.S_ISDIR(info.st_mode) or real != os.path.normpath(workspace):
        raise WorkspaceRefused()
    try:
        top = _git(real, 'rev-parse', '--show-toplevel')
        common = _git(real, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired):
        raise WorkspaceRefused() from None
    if os.path.realpath(top) != real:
        raise WorkspaceRefused()
    return real, os.path.realpath(common)


def _issues_dir(workspace):
    """<workspace>/issues reel (cree 0700 si absent) ; lien symbolique refuse."""
    path = os.path.join(workspace, ISSUES_DIR)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    except OSError:
        raise WorktreeRefused() from None
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or os.path.realpath(path) != path:
        raise WorktreeRefused()
    return path


def worktree_path(workspace, number):
    """Chemin du dossier de travail, strictement sous <workspace>/issues/."""
    if type(number) is not int or number < 1:
        raise WorktreeRefused()
    issues = _issues_dir(workspace)
    target = os.path.join(issues, str(number))
    if os.path.islink(target) or os.path.dirname(os.path.realpath(target)) != issues:
        raise WorktreeRefused()
    return target


def _worktrees(workspace):
    """{chemin reel: ref de branche ou None} d'apres git worktree list --porcelain."""
    found, path = {}, None
    for line in _git(workspace, 'worktree', 'list', '--porcelain').splitlines():
        if line.startswith('worktree '):
            path = os.path.realpath(line[len('worktree '):])
            found[path] = None
        elif line.startswith('branch ') and path is not None:
            found[path] = line[len('branch '):]
    return found


def _exclude_issues(common_dir):
    """Ajoute /issues/ a <common>/info/exclude (idempotent) : le dossier n'est jamais versionne."""
    info = os.path.join(common_dir, 'info')
    path = os.path.join(info, 'exclude')
    if os.path.islink(info) or os.path.islink(path):
        return
    try:
        os.makedirs(info, exist_ok=True)
        current = ''
        if os.path.exists(path):
            with open(path, encoding='utf-8') as handle:
                current = handle.read()
        if '/%s/' % ISSUES_DIR not in current.splitlines():
            with open(path, 'a', encoding='utf-8') as handle:
                handle.write(('' if not current or current.endswith('\n') else '\n') + '/%s/\n' % ISSUES_DIR)
    except OSError:
        pass


# Marque {at, issue} dans le dossier d'administration d'un worktree reellement cree par Reprise ;
# absente = dossier preexistant, jamais supprime. Un worktree de revue deleguee (#740) porte en
# plus review_head, son commit de depart : HEAD y est detache, donc aucune branche n'est occupee.
MARK_NAME = 'reprise-created.json'


def _mark_created(worktree, number, **extra):
    with open(os.path.join(worktree_git_dir(worktree)[0], MARK_NAME), 'w', encoding='utf-8') as handle:
        json.dump(dict(extra, at=time.time(), issue=number), handle, sort_keys=True)


def delegation_mark(worktree):
    """Commit de depart d'un worktree de revue cree par Reprise ; None pour tout autre dossier."""
    try:
        with open(os.path.join(worktree_git_dir(worktree)[0], MARK_NAME), encoding='utf-8') as handle:
            return json.load(handle)['review_head']
    except (WorktreeTampered, OSError, ValueError, KeyError, TypeError):
        return None


def _untouched(worktree, head):
    return _git(worktree, 'rev-parse', 'HEAD') == head and not _git(worktree, 'status', '--porcelain')


def remove_untouched(workspace, worktree, head):
    """Retire le worktree s'il est reste sur head sans changement ni fichier ignore par Git (hors caches) ;
    True si retire. Jamais de --force."""
    import reprise_issue_save  # import tardif : reprise_issue_save importe ce module
    if not _untouched(worktree, head) or reprise_issue_save.ignored_data(worktree):
        return False
    _git(workspace, 'worktree', 'remove', worktree)
    _PINNED.discard(os.path.realpath(worktree))
    return True


def _checkout(workspace, target, in_place, start, *options):
    """Cree le worktree ; in_place : bascule celui qui existe, dont les fichiers ignores restent (#740)."""
    if not in_place:
        _git(workspace, 'worktree', 'add', *(options + (target, start)))
        return
    try:
        _git(target, 'checkout', '--no-overwrite-ignore', *(options + (start, '--')))
    except subprocess.CalledProcessError:  # un fichier ignore serait ecrase
        raise WorktreeRefused()


def _issue_ref(workspace, number, base, remote):
    """Branche <agent>/<n>-... au commit le plus recent (distante ou locale), sinon la branche de base."""
    pattern = re.compile(r'^refs/(?:heads|remotes/%s)/[^/]+/%d(-|$)' % (re.escape(remote), number))
    for ref in _git(workspace, 'for-each-ref', '--sort=-committerdate', '--format=%(refname)',
                    'refs/remotes/%s' % remote, 'refs/heads').splitlines():
        if pattern.match(ref):
            return ref
    for ref in ('refs/remotes/%s/%s' % (remote, base), 'refs/heads/%s' % base):
        if _git_ok(workspace, 'show-ref', '--verify', '--quiet', ref):
            return ref
    return 'HEAD'


def review_worktree(workspace, number, base, remote='origin'):
    """Worktree <workspace>/issues/<n> d'une revue : (chemin, cree, fetch reussi).

    Aucune reservation ni branche creee. Un dossier existant est rendu tel quel ; seul un
    worktree marque et reste intact est ramene au dernier commit de la branche."""
    workspace, common_dir = check_workspace(workspace)
    target = worktree_path(workspace, number)
    with work.operation_lock(common_dir):
        _exclude_issues(common_dir)
        try:
            fetched = _git_ok(workspace, 'fetch', '--no-tags', remote)
        except subprocess.TimeoutExpired:
            fetched = False
        _git(workspace, 'worktree', 'prune')
        head = _git(workspace, 'rev-parse', '%s^{commit}' % _issue_ref(workspace, number, base, remote))
        existed = os.path.lexists(target)
        if existed:
            mark = delegation_mark(target)
            if mark is None:
                raise WorktreeRefused()
            if mark == head or not (remove_untouched(workspace, target, mark) or _untouched(target, mark)):
                return target, False, fetched
        _checkout(workspace, target, os.path.lexists(target), head, '--detach')
        _mark_created(target, number, review_head=head)
    return target, not existed, fetched


def release_review_worktree(worktree):
    """Retire un worktree de revue reste intact ; True si retire, False s'il est garde."""
    workspace, common_dir = check_workspace(os.path.dirname(os.path.dirname(worktree)))
    with work.operation_lock(common_dir):
        mark = delegation_mark(worktree)
        return mark is not None and remove_untouched(workspace, worktree, mark)


def prepare_worktree(workspace, common_dir, number, branch, base, remote='origin'):
    """fetch puis worktree <workspace>/issues/<n> sur la branche (locale ou distante
    reutilisee), sinon creee depuis <remote>/<base>. Retour (chemin, base_sha)."""
    target = worktree_path(workspace, number)
    with work.operation_lock(common_dir):
        _exclude_issues(common_dir)
        _git(workspace, 'fetch', '--no-tags', '--prune', remote)
        _git(workspace, 'worktree', 'prune')
        ref = 'refs/heads/%s' % branch
        listed = _worktrees(workspace)
        holders = [p for p, b in listed.items() if b == ref and p != os.path.realpath(target)]
        if holders:
            busy = BranchBusy()
            busy.holders = holders
            raise busy
        mark = delegation_mark(target)
        # worktree de revue intact : remplace par celui de la branche, ou bascule s'il a des fichiers ignores
        in_place = mark is not None and not remove_untouched(workspace, target, mark) and _untouched(target, mark)
        existed = os.path.lexists(target) and not in_place
        if existed:
            if listed.get(os.path.realpath(target)) != ref:
                raise WorktreeRefused()
        elif _git_ok(workspace, 'show-ref', '--verify', '--quiet', ref):
            _checkout(workspace, target, in_place, branch)
        elif _git_ok(workspace, 'show-ref', '--verify', '--quiet', 'refs/remotes/%s/%s' % (remote, branch)):
            _checkout(workspace, target, in_place, '%s/%s' % (remote, branch), '--track', '-b', branch)
        else:
            _checkout(workspace, target, in_place, '%s/%s' % (remote, base), '--no-track', '-b', branch)
        if os.path.islink(target) or os.path.dirname(os.path.realpath(target)) != os.path.dirname(target):
            raise WorktreeRefused()
        if not existed:
            _mark_created(target, number)
        base_sha = _git(target, 'merge-base', 'HEAD', '%s/%s' % (remote, base))
    return target, base_sha


# ------------------------------------------------------------------ branche

def _slug(title):
    text = _SLUG_RE.sub('-', (title or '').lower()).strip('-')
    return text[:40].strip('-') or 'travail'


def choose_branch(harness, number, issue, linked):
    """Branche liee existante (prefixe du harness d'abord), sinon <harness>/<n>-<sujet>."""
    pattern = re.compile(r'^[A-Za-z0-9._][A-Za-z0-9._-]*/%d(-|$)' % number)  # jamais d'option git
    names = [x for x in linked if isinstance(x, str) and pattern.match(x)]
    own = [x for x in names if x.startswith(harness + '/')]
    if own or names:
        return (own or names)[0]
    return '%s/%d-%s' % (harness, number, _slug(issue.get('title')))


def _agent_labels(issue):
    names = [x.get('name') if isinstance(x, dict) else x for x in issue.get('labels') or []]
    return [x[len('agent:'):] for x in names if isinstance(x, str) and x.startswith('agent:')]


def last_claim(actor, repo, number, harness, gh_kwargs):
    """(epoch, SHAs cites) du dernier marqueur agent-claim de harness, None si absent/illisible.
    SHAs cites = hexadecimaux entre accents graves du commentaire du marqueur (5 au plus).
    Limite (comme L2) : 100 premiers commentaires de l'issue."""
    _, comments = reprise_gh.request(actor, 'GET', '/repos/%s/issues/%d/comments?per_page=100' % (repo, number),
                                     op='read', repo=repo, **gh_kwargs)
    latest = None
    for item in comments if isinstance(comments, list) else []:
        body = item.get('body') if isinstance(item, dict) else None
        for match in _MARKER_RE.finditer(body or ''):
            if match.group('harness') != harness:
                continue
            try:
                stamp = calendar.timegm(time.strptime(match.group('stamp'), '%Y-%m-%dT%H:%MZ'))
            except ValueError:
                continue
            if latest is None or stamp >= latest[0]:
                shas = list(dict.fromkeys(_CITED_SHA_RE.findall(body)))[:MAX_CITED_SHAS]
                latest = (stamp, shas)
    return latest


def commit_on_remote(actor, repo, sha, gh_kwargs):
    """Le commit existe-t-il sur GitHub ? 404/422 = non ; autre erreur -> GhError."""
    try:
        reprise_gh.request(actor, 'GET', '/repos/%s/commits/%s' % (repo, sha), op='read', repo=repo,
                           **gh_kwargs)
    except reprise_gh.GhError as exc:
        if exc.status in (404, 422):
            return False
        raise
    return True


# ------------------------------------------------------------------ prise

def identity(actor, token, registry_path=None):
    """(token_id, harness) du registre des jetons ; jeton non valide ou d'un autre acteur -> refus."""
    auth, owner, token_id, harness = reprise_gh_actors.verify(token, registry_path)
    if auth != 'ok' or owner != actor or not harness:
        raise AuthRefused()
    return token_id, harness


def _audit(gh_kwargs, actor, path, status, error=None, **fields):
    extra = dict(gh_kwargs.get('audit_extra') or {})
    extra.update({'op': OP, 'auth': gh_kwargs.get('auth'), 'token_id': gh_kwargs.get('token_id')})
    extra.update(fields)
    reprise_gh.audit(gh_kwargs.get('audit_path') or reprise_gh.DEFAULT_AUDIT_PATH, actor, 'TAKE', path,
                     status, error=None if error is None else str(error)[:_AUDIT_DETAIL], extra=extra)


def _detail(exc):
    if isinstance(exc, subprocess.CalledProcessError):
        return '%s: %s' % (' '.join(exc.cmd[:3]), (exc.stderr or '').strip())
    return '%s: %s' % (type(exc).__name__, exc)


def take(actor, number, token, workspace, repo=None, store=None, registry_path=None, base='dev',
         remote='origin', now=None, **gh_kwargs):
    """Prend l'issue number pour l'acteur du jeton. Retour {workdir, branch, status}.

    status : taken (prise, ou prise interrompue puis reconciliee) | already_yours.
    gh_kwargs : policy_path, audit_path, token_provider, audit_extra (transmis a reprise_gh).
    """
    if type(number) is not int or number < 1:
        raise work.WorkError("Numero d'issue invalide : entier positif attendu.")
    token_id, harness = identity(actor, token, registry_path)
    gh_kwargs = dict(gh_kwargs, auth='ok', token_id=token_id,
                     registry_path=gh_kwargs.get('registry_path') or registry_path)
    workspace, common_dir = check_workspace(workspace)
    try:
        repo = reprise_gh.repo_slug(repo or repo_from_workspace(workspace, remote) or '')
    except reprise_gh.GhError:
        raise WorkspaceRefused() from None
    path = '/repos/%s/issues/%d' % (repo, number)
    own_store = store is None
    store = store or work.WorkStore()
    try:
        return _take(store, actor, harness, token_id, repo, number, workspace, common_dir, base,
                     remote, now, path, gh_kwargs)
    except work.WorkError as exc:
        _audit(gh_kwargs, actor, path, 'refused', error=exc, refusal=type(exc).__name__)
        raise
    finally:
        if own_store:
            store.close()


def _remember_takeover(store, actor, key):
    with store._immediate():
        store.db.execute(
            "UPDATE work_ops SET result_json=? WHERE actor=? AND key=? AND state='pending'",
            (json.dumps({'takeover': True}, sort_keys=True, separators=(',', ':')), actor, key),
        )


def _take(store, actor, harness, token_id, repo, number, workspace, common_dir, base, remote, now,
          path, gh_kwargs):
    now = time.time() if now is None else float(now)
    worktree_path(workspace, number)  # zone issues/ verifiee avant toute ecriture
    previous = store.issue(repo, number)
    live = previous is not None and not store.expired(previous, now)
    mine = live and previous['actor'] == actor and previous['state'] in _OWNER_ACTIVE
    if live and previous['actor'] == actor and previous['state'] == work.FINISHED:
        raise FinishedRefused()
    generation = previous['created_at'] if mine else now
    key = '%s:%s#%d@%r' % (OP, repo, number, generation)
    recorded = store.begin_op(actor, key, OP, {'repo': repo, 'number': number, 'workspace': workspace},
                              repo, number, now=now)
    if recorded['status'] == 'succeeded' and mine:
        row = store.touch(repo, number, actor, now=now)
        result = dict(recorded['result'], status=STATUS_ALREADY)
        if not (row.get('worktree') and os.path.isdir(row['worktree'])):
            # Dossier supprime a la main : reconstruit sur la meme branche.
            result['workdir'] = _prepare(actor, number, workspace, common_dir, row['branch'], base,
                                         remote, path, gh_kwargs)[0]
        pin_worktree(result['workdir'])  # #315 : empreinte verifiee (ou figee si anterieure)
        _audit(gh_kwargs, actor, path, 'ok', take=STATUS_ALREADY, branch=result.get('branch'))
        return result
    if recorded['status'] in ('succeeded', 'failed'):
        raise work.TransitionRefused()  # generation close : created_at change a chaque reservation
    decision = reprise_gh.decide(reprise_gh.load_policy(gh_kwargs.get('policy_path'),
                                                        registry_path=gh_kwargs.get('registry_path')), actor,
                                 'issue.claim', repo, 'ok')[0]
    if decision != 'allow':
        store.finish_op(actor, key, 'failed', {'reason': 'policy'}, now=now)
        raise PolicyRefused()
    prior_takeover = (
        recorded['status'] == 'pending'
        and isinstance(recorded.get('result'), dict)
        and bool(recorded['result'].get('takeover'))
    )
    takeover = prior_takeover or (
        previous is not None and previous['actor'] != actor
        and (previous['state'] in (work.RELEASED, work.HANDOFF) or store.expired(previous, now))
    )
    try:
        row = store.claim(repo, number, actor, harness, token_id=token_id, now=now)
    except work.WorkError:  # IssueTaken : autre acteur a bail valide
        store.finish_op(actor, key, 'failed', {'reason': 'registry'}, now=now)
        raise
    if row['state'] in (work.SAVE_PENDING, work.FINISH_PENDING):
        # Proprietaire au milieu d'une autre operation : rien a rejouer.
        store.finish_op(actor, key, 'failed', {'reason': 'busy'}, now=now)
        if row.get('worktree'):
            return {'workdir': row['worktree'], 'branch': row['branch'], 'status': STATUS_ALREADY}
        raise work.OperationBusy()
    if takeover and not prior_takeover:
        _remember_takeover(store, actor, key)
    try:
        issue = reprise_gh.get_issue(actor, repo, number, **gh_kwargs)
        perimeter = None
        try:
            if row['state'] == work.CLAIM_PENDING:  # deja taken (rejeu) : perimetre fige, corps ignore
                perimeter = parse_perimeter(issue.get('body'))
        except PerimeterBlockRefused as exc:
            _audit(gh_kwargs, actor, path, 'error', error=exc.detail, step='perimetre')
            _fail(store, actor, key, repo, number, now, 'perimeter_block')
            raise
        # Label agent:<harness de l'appelant> sans ligne au registre = adoption (pas d'autre label).
        others = [x for x in _agent_labels(issue) if x != harness]
        stale_from = None
        if others and not takeover:
            name = others[0]
            readable = len(others) == 1 and bool(reprise_gh_actors.NAME_RE.match(name))
            stamp, shas = (last_claim(actor, repo, number, name, gh_kwargs) if readable else None) or (None, ())
            missing = [x for x in shas if not commit_on_remote(actor, repo, x, gh_kwargs)]
            if missing:
                _audit(gh_kwargs, actor, path, 'ok', step='claim_check', previous=name, unproven_sha=missing)
            if stamp is None or now - stamp <= STALE_CLAIM_SECONDS:
                _fail(store, actor, key, repo, number, now, 'claimed_by_other')
                if missing:
                    raise ClaimUnproven(name, missing)
                raise work.IssueTaken(name if readable else 'un autre agent')
            takeover, stale_from = True, name  # reservation GitHub perimee (> 24 h)
            _remember_takeover(store, actor, key)
        linked = reprise_gh.linked_branches(actor, repo, issue['node_id'], **gh_kwargs)
        branch = row.get('branch') or choose_branch(harness, number, issue, linked)
        note = None
        if stale_from:
            note = ("Réservation par %s : branche `%s` (base `%s`) — reprise de la réservation périmée "
                    "de %s (dernier marqueur agent-claim de plus de 24 h)." % (harness, branch, base, stale_from))
            if missing:
                note += (" Commit annoncé introuvable sur le remote (travail non poussé) : %s."
                         % ', '.join('`%s`' % x for x in missing))
            _audit(gh_kwargs, actor, path, 'ok', take='stale_takeover', previous=stale_from)
        reprise_gh.claim_issue(actor, repo, number, harness, branch, base=base, takeover=takeover,
                               body_text=note, **gh_kwargs)
    except reprise_gh.GhError as exc:
        # Etat pending conserve (label, branche peut-etre poses) : le rappel reconcilie.
        _audit(gh_kwargs, actor, path, 'error', error=_detail(exc), step='github')
        raise GitHubFailed() from None
    workdir, base_sha = _prepare(actor, number, workspace, common_dir, branch, base, remote, path,
                                 gh_kwargs)
    try:  # #315 : empreinte figee AVANT de passer taken ; sinon prise annulee proprement.
        pin_worktree(workdir)
    except (work.WorkError, OSError) as exc:
        _audit(gh_kwargs, actor, path, 'error', error=type(exc).__name__, step='pin')
        _fail(store, actor, key, repo, number, now, 'pin')
        raise WorktreeTampered() from None
    if store.issue(repo, number)['state'] == work.CLAIM_PENDING:
        # head_sha = tete de la branche a la prise : reference de revalidation de L4 (save).
        # perimeter_json : fige a la prise (le corps relu plus tard n'a aucun effet).
        store.advance(repo, number, actor, work.TAKEN, now=now, branch=branch, worktree=workdir,
                      base_sha=base_sha, head_sha=_git(workdir, 'rev-parse', 'HEAD'),
                      perimeter_json=None if perimeter is None else json.dumps(perimeter, sort_keys=True))
    result = {'workdir': workdir, 'branch': branch, 'status': STATUS_TAKEN}
    store.finish_op(actor, key, 'succeeded', result, now=now)
    _audit(gh_kwargs, actor, path, 'ok', take=STATUS_TAKEN, branch=branch, base_sha=base_sha,
           takeover=takeover)
    return result


def _fail(store, actor, key, repo, number, now, reason):
    try:
        store.fail(repo, number, actor, now=now)
    finally:
        store.finish_op(actor, key, 'failed', {'reason': reason}, now=now)


def _prepare(actor, number, workspace, common_dir, branch, base, remote, path, gh_kwargs):
    try:
        return prepare_worktree(workspace, common_dir, number, branch, base, remote)
    except BranchBusy as exc:
        _audit(gh_kwargs, actor, path, 'error', error='branch %s held by %s' % (branch, ', '.join(exc.holders)),
               step='git')
        raise
    except work.WorkError:
        raise
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        _audit(gh_kwargs, actor, path, 'error', error=_detail(exc), step='git')
        raise GitFailed() from None
