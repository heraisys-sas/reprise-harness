# -*- coding: utf-8 -*-
"""Photos Git des dossiers d'issue (#299, docs/specs/PHOTOS-ISSUE.md).

  reprise work photo   --issue N [--workspace W]             photographier maintenant
  reprise work photos  [--issue N] [--workspace W]           lister
  reprise work restore --issue N [--photo REF] [--workspace W]  reprendre un etat

Une photo est un commit Git : fichiers suivis, modifies et non suivis du dossier,
avec le HEAD de l'agent pour parent (ses commits non pousses sont donc gardes). Ni la
branche, ni l'index, ni les fichiers du dossier ne changent.

Magasin : un depot nu par projet, <etat Reprise>/issue-photos/<owner>__<repo>.git,
commun aux clones de tous les agents, sans remote : un `git push` lance dans un clone
ne peut pas publier une photo.

Jamais dans une photo, toujours nommes dans `omitted` : fichiers sensibles par leur
nom (.env, cles), fichiers de plus de MAX_FILE_BYTES, depots imbriques. Les fichiers
ignores par Git n'y sont pas non plus.

Une photo est un filet : capture() ne leve pas, un echec est rendu en avertissement
et n'empeche jamais une delegation (approche douce).

Convention du depot : compatible Python 3.9, zero dependance.
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

import filesystem_guards
import reprise_gh
import reprise_issue_save as save_mod
import reprise_issue_take as take_mod
import reprise_issue_work as work

STORE_DIR = 'issue-photos'
REF_ROOT = 'refs/reprise/issues'
MAX_FILE_BYTES = 20 * 1024 * 1024
OMITTED_MAX = 50  # noms rendus au plus ; le nombre total est toujours donne
LOCK_NAME = 'reprise-worker.lock'  # verrou d'un agent au travail (claude_worker)
COMMANDS = ('photo', 'photos', 'restore')
IDENTITY = {'GIT_AUTHOR_NAME': 'Reprise', 'GIT_AUTHOR_EMAIL': 'reprise@localhost',
            'GIT_COMMITTER_NAME': 'Reprise', 'GIT_COMMITTER_EMAIL': 'reprise@localhost'}
_PHASE_RE = re.compile(r'^[a-z]{1,16}$')
_SEPARATOR = '\n\nReprise-Photo: '


class PhotoRefused(work.WorkError):
    def __init__(self, message):
        super(PhotoRefused, self).__init__(message)


def _git(cwd, *args, **kw):
    return save_mod._git(cwd, *args, **kw)


# ------------------------------------------------------------------ magasin

def default_base():
    return os.path.join(os.path.dirname(work.DEFAULT_WORK_PATH), STORE_DIR)


def store_path(repo, base=None):
    slug = reprise_gh.repo_slug(repo).lower().replace('/', '__')
    return os.path.join(base or default_base(), slug + '.git')


def _open_store(repo, base=None):
    path = store_path(repo, base)
    if not os.path.isfile(os.path.join(path, 'HEAD')):
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        os.makedirs(path, mode=0o700, exist_ok=True)
        _git(path, 'init', '-q', '--bare', '--template=', path)
    os.chmod(path, 0o700)
    return path


def _repo_of(folder, repo=None):
    value = repo or take_mod.repo_from_workspace(folder)
    if not value:
        raise PhotoRefused('Depot GitHub du dossier introuvable : precise --repo OWNER/REPO.')
    return reprise_gh.repo_slug(value)


# ------------------------------------------------------------------ prise

def _select(worktree):
    """(chemins a photographier, omis) d'apres l'etat du dossier compare a HEAD."""
    keep, omitted = [], []
    tracked, untracked = save_mod._pending_paths(worktree, 'HEAD')
    for path in sorted(set(tracked + untracked)):
        full = os.path.join(worktree, path)
        present = os.path.lexists(full)
        if path.endswith('/') or (os.path.isdir(full) and not os.path.islink(full)):
            omitted.append({'path': path, 'reason': 'depot_imbrique'})
        elif present and save_mod.sensitive_name(path):
            omitted.append({'path': path, 'reason': 'nom_sensible'})
        elif present and os.lstat(full).st_size > MAX_FILE_BYTES:
            omitted.append({'path': path, 'reason': 'trop_gros'})
        else:
            keep.append(path)
    return keep, omitted


def take(worktree, issue, phase, actor=None, delegation=None, repo=None, base=None, now=None,
         fresh=False):
    """Photographie le dossier. Retour {ref, commit, tree, head, at, phase, files, omitted...}.

    Etat identique a la derniere photo de l'issue (meme arbre, meme HEAD) : elle est rendue
    telle quelle, avec `unchanged` ; fresh=True en prend une nouvelle (duree de garde repartie de zero)."""
    if type(issue) is not int or issue < 1:
        raise PhotoRefused('Numero d\'issue invalide.')
    if not _PHASE_RE.match(phase):
        raise PhotoRefused('Etape de photo invalide.')
    worktree = os.path.realpath(worktree)
    repo = _repo_of(worktree, repo)
    store = _open_store(repo, base)
    head = _git(worktree, 'rev-parse', '--verify', 'HEAD^{commit}')
    keep, omitted = _select(worktree)
    objects = _git(worktree, 'rev-parse', '--path-format=absolute', '--git-path', 'objects')
    tmp = tempfile.mkdtemp(prefix='reprise-photo-')
    try:
        os.mkdir(os.path.join(tmp, 'objects'))
        # Index et objets temporaires : rien n'est ecrit dans le clone de l'agent.
        env = dict(IDENTITY, GIT_INDEX_FILE=os.path.join(tmp, 'index'),
                   GIT_OBJECT_DIRECTORY=os.path.join(tmp, 'objects'),
                   GIT_ALTERNATE_OBJECT_DIRECTORIES=objects)
        _git(worktree, 'read-tree', head, env=env)
        if keep:
            _git(worktree, '--literal-pathspecs', 'add', '-A', '--pathspec-from-file=-', '--pathspec-file-nul',
                 env=env, input_text='\0'.join(keep) + '\0')
        tree = _git(worktree, 'write-tree', env=env)
        last = photos(repo, issue, base)[:1]
        if last and last[0].get('tree') == tree and last[0].get('head') == head and not omitted and not fresh:
            return dict(last[0], unchanged=True)
        at = time.time() if now is None else float(now)
        meta = {'issue': issue, 'phase': phase, 'at': at, 'head': head, 'tree': tree, 'files': len(keep),
                'actor': actor, 'delegation': delegation, 'worktree': worktree,
                'branch': save_mod._run(worktree, ('symbolic-ref', '--short', '-q', 'HEAD'))[1].strip() or None,
                'omitted': omitted[:OMITTED_MAX], 'omitted_count': len(omitted)}
        commit = _git(worktree, 'commit-tree', tree, '-p', head, '-F', '-', env=env,
                      input_text='Photo de l\'issue #%d (%s)%s%s\n'
                      % (issue, phase, _SEPARATOR, json.dumps(meta, ensure_ascii=True, sort_keys=True)))
        ref = '%s/%d/%s-%s-%s' % (REF_ROOT, issue, time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(at)), phase, commit[:8])
        _git(worktree, 'push', '-q', '--no-verify', store, '%s:%s' % (commit, ref), env=env)
        return dict(meta, ref=ref, commit=commit)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def capture(worktree, issue, phase, **kw):
    """take() qui ne leve jamais : {ref, commit, tree...} ou {error}. Un filet ne bloque pas le travail."""
    try:
        photo = take(worktree, issue, phase, **kw)
    except (work.WorkError, reprise_gh.GhError, OSError, ValueError, subprocess.SubprocessError) as exc:
        return {'phase': phase, 'error': 'photo impossible : %s' % _detail(exc)}
    view = {key: photo[key] for key in ('ref', 'commit', 'tree', 'phase')}
    if photo.get('unchanged'):
        view['unchanged'] = True
    if photo.get('omitted_count'):
        view.update(omitted=photo['omitted'], omitted_count=photo['omitted_count'])
    return view


# ------------------------------------------------------------------ lecture

def photos(repo, issue=None, base=None):
    """Photos connues, la plus recente d'abord ; lecture seule."""
    store = store_path(repo, base)
    if not os.path.isfile(os.path.join(store, 'HEAD')):
        return []
    prefix = REF_ROOT if issue is None else '%s/%d' % (REF_ROOT, issue)
    out = save_mod._git_raw(store, 'for-each-ref', '--format=%(refname)%00%(objectname)%00%(contents)%00', prefix)
    parts, found = out.split('\0'), []
    for i in range(0, len(parts) - 2, 3):
        try:
            meta = json.loads(parts[i + 2].split(_SEPARATOR, 1)[1])
            found.append(dict(meta, ref=parts[i].strip(), commit=parts[i + 1]))
        except (IndexError, ValueError, TypeError):
            continue  # reference etrangere : ignoree, jamais supprimee
    return sorted(found, key=lambda p: (p['at'], p['ref']), reverse=True)


# ------------------------------------------------------------------ reprise

@contextlib.contextmanager
def _idle(worktree):
    """Verrou de l'agent : on n'ecrit jamais dans un dossier ou un agent travaille."""
    git_dir = take_mod.safe_git_env(worktree)['GIT_DIR']
    with filesystem_guards.open_private_lock(os.path.join(git_dir, LOCK_NAME)) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PhotoRefused('Un agent travaille dans ce dossier : attends la fin de son tour.') from None
        yield


def restore(worktree, issue, ref=None, repo=None, base=None):
    """Remet le travail d'une photo (la plus recente par defaut) dans un dossier d'issue existant.

    Le travail est fusionne avec le HEAD du dossier et y reste non commite : la branche ne
    bouge pas. Conflit, ou fichier local qui serait ecrase -> refus, dossier inchange."""
    worktree = os.path.realpath(worktree)
    repo = _repo_of(worktree, repo)
    known = photos(repo, issue, base)
    chosen = next((p for p in known if ref in (None, p['ref'], p['commit'])), None)
    if chosen is None:
        raise PhotoRefused('Aucune photo correspondante pour l\'issue #%d.' % issue)
    with _idle(worktree):
        _git(worktree, 'fetch', '-q', '--no-tags', '--no-write-fetch-head', store_path(repo, base), chosen['ref'])
        code, out, err = save_mod._run(worktree, ('merge-tree', '--write-tree', '--name-only', '--no-messages', '-z',
                                                  'HEAD', chosen['commit']))
        if code not in (0, 1):
            raise subprocess.CalledProcessError(code, ('git', 'merge-tree'), out, err)
        tree, names = out.split('\0')[0].strip(), sorted({n for n in out.split('\0')[1:] if n})
        if code == 1:
            raise PhotoRefused('La photo est en conflit avec la branche actuelle : %s. Rien n\'a ete modifie.'
                               % ', '.join(names[:10]))
        added = save_mod._z(worktree, 'diff', '--name-only', '--no-renames', '--diff-filter=A', '-z', 'HEAD', tree)
        clash = [n for n in added if os.path.lexists(os.path.join(worktree, n)) and not _same(worktree, tree, n)]
        if clash:
            raise PhotoRefused('Des fichiers du dossier seraient ecrases : %s. Rien n\'a ete modifie.'
                               % ', '.join(clash[:10]))
        files = save_mod._z(worktree, 'diff', '--name-only', '--no-renames', '-z', 'HEAD', tree)
        save_mod._run(worktree, ('update-index', '-q', '--refresh'))
        code, out, err = save_mod._run(worktree, ('read-tree', '-m', '-u', 'HEAD', tree))
        if code != 0:
            raise PhotoRefused('Le dossier contient des changements que la photo ecraserait. Rien n\'a ete modifie.')
        _git(worktree, 'reset', '-q')
    return {'issue': issue, 'photo': chosen['ref'], 'workdir': worktree, 'files': files,
            'omitted': chosen['omitted'], 'omitted_count': chosen['omitted_count']}


def _same(worktree, tree, name):
    """Fichier deja present avec exactement le contenu de la photo."""
    full = os.path.join(worktree, name)
    if os.path.islink(full) or not os.path.isfile(full):
        return False
    return _git(worktree, 'hash-object', '--', name) == _git(worktree, 'rev-parse', '%s:%s' % (tree, name))


# ------------------------------------------------------------------ CLI

def _detail(exc):
    if isinstance(exc, subprocess.CalledProcessError):
        lines = (exc.stderr or '').strip().splitlines()
        return 'git %s : %s' % (exc.cmd[1], lines[0][:200] if lines else 'code %d' % exc.returncode)
    return str(exc)[:300]


def _line(photo):
    when = time.strftime('%d/%m/%Y %H:%M', time.localtime(photo['at']))
    text = '#%d  %s  %-8s %3d fichier(s)  %s  %s' % (photo['issue'], when, photo['phase'], photo['files'],
                                                    photo.get('actor') or '-', photo['ref'])
    return text + ('  (%d omis)' % photo['omitted_count'] if photo['omitted_count'] else '')


def build_parser():
    parser = argparse.ArgumentParser(prog='reprise work', description='Photos des dossiers d\'issue (#299).')
    sub = parser.add_subparsers(dest='cmd')
    sub.required = True
    for name, text in (('photo', 'photographier le dossier d\'une issue'), ('photos', 'lister les photos'),
                       ('restore', 'remettre une photo dans le dossier de l\'issue')):
        item = sub.add_parser(name, help=text)
        item.add_argument('--issue', type=int, required=name != 'photos')
        item.add_argument('--workspace', default=None, help='workspace git absolu (défaut : dossier courant)')
        item.add_argument('--repo', default=None, help='OWNER/REPO (défaut : remote origin du workspace)')
        item.add_argument('--store', default=None, help='dossier des photos (défaut : état Reprise)')
        item.add_argument('--json', action='store_true', help='sortie JSON')
        if name == 'restore':
            item.add_argument('--photo', default=None, help='référence ou commit (défaut : la plus récente)')
    return parser


def _folder(workspace, issue):
    target = os.path.join(workspace, take_mod.ISSUES_DIR, str(issue))
    if not os.path.isdir(target) or os.path.realpath(target) != target:
        raise PhotoRefused('Dossier issues/%d absent de %s : prends d\'abord l\'issue.' % (issue, workspace))
    return target


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        workspace = take_mod.check_workspace(os.path.abspath(args.workspace or os.getcwd()))[0]
        repo = _repo_of(workspace, args.repo)
        if args.cmd == 'photos':
            result = photos(repo, args.issue, args.store)
            text = '\n'.join(_line(p) for p in result) or 'Aucune photo.'
        elif args.cmd == 'photo':
            result = take(_folder(workspace, args.issue), args.issue, 'manuel', actor='operator', repo=repo,
                          base=args.store)
            text = ('Rien de nouveau depuis : ' if result.get('unchanged') else 'Photo prise : ') + _line(result)
        else:
            result = restore(_folder(workspace, args.issue), args.issue, args.photo, repo, args.store)
            text = '%d fichier(s) remis dans %s, non commités, depuis %s' % (
                len(result['files']), result['workdir'], result['photo'])
        if args.cmd != 'photos' and result['omitted_count']:
            text += '\nAbsents de la photo : ' + ', '.join('%s (%s)' % (o['path'], o['reason'])
                                                          for o in result['omitted'])
    except (work.WorkError, reprise_gh.GhError, subprocess.SubprocessError, OSError) as exc:
        print('Erreur : %s' % _detail(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
