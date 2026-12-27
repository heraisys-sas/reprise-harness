# -*- coding: utf-8 -*-
"""Menage des dossiers d'issue et des photos (docs/specs/PHOTOS-ISSUE.md).

  reprise work sweep [--apply]      a blanc par defaut ; le tick de Reprise l'applique une fois par heure

Un dossier <workspace>/issues/<n> n'est retire que si TOUT est vrai :
- Reprise l'a cree : reprise-created.json dans son dossier d'administration Git. Sans ce
  repere, le dossier est preexistant et n'est jamais touche ;
- aucun agent n'y travaille (verrou) et aucun bail n'est en cours ;
- il est inactif depuis IDLE_DAYS, ou depuis DONE_DAYS si sa PR a ete fusionnee par Reprise
  ou si c'est un dossier de revue reste intact ;
- une photo complete vient d'etre prise. Photo impossible, fichier omis ou fichier
  ignore par Git (hors CACHES) : le dossier est garde et signale.

Les branches locales ne sont pas supprimees. Les photos expirent : PHOTO_DAYS, mais
LAST_PHOTO_DAYS pour la derniere de chaque issue.

Lectures locales seulement, aucun appel GitHub. Compatible Python 3.9, zero dependance.
"""
import argparse
import json
import os
import subprocess
import sys
import time

import reprise_gh
import reprise_issue_gc as gc_mod
import reprise_issue_photo as photo_mod
import reprise_issue_save as save_mod
import reprise_issue_take as take_mod
import reprise_issue_work as work

DAY = 86400
IDLE_DAYS = 14
DONE_DAYS = 1
PHOTO_DAYS = 30
LAST_PHOTO_DAYS = 90
EVERY_SECONDS = 3600
# Regenerables sans perte : ne gardent pas un dossier (#746). Tout autre fichier ignore le garde.
CACHES = frozenset(('__pycache__', '.pytest_cache', '.DS_Store'))
_ERRORS = (work.WorkError, reprise_gh.GhError, OSError, ValueError, subprocess.SubprocessError)


def read_created(git_dir):
    """Repere de creation {at, issue, review_head?} ; absent ou illisible -> None (dossier preexistant)."""
    try:
        with open(os.path.join(git_dir, take_mod.MARK_NAME), encoding='utf-8') as handle:
            value = json.load(handle)
        return dict(value, at=float(value['at']))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _rows(work_path):
    """Lignes du registre par dossier de travail, et PR fusionnees par Reprise."""
    import reprise_gh_state
    import sqlite_wal_kit
    path = reprise_gh_state.resolve_existing_read_path(
        explicit_path=work_path, state_path=work.DEFAULT_WORK_PATH,
        legacy_filename=reprise_gh_state.LEGACY_WORK_FILENAME, required_table='work_issues')
    if not os.path.isfile(path):
        return {}, set()
    store = gc_mod._ReadOnlyWorkStore(path)
    try:
        rows = {row['worktree']: row for row in store.rows() if row.get('worktree')}
        known = store.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gh_merges'").fetchone()
        merged = {(r[0].lower(), r[1]) for r in store.db.execute('SELECT repo, number FROM gh_merges')} if known else set()
        return rows, merged
    finally:
        store.close()


def _mtime(path):
    try:
        return os.lstat(path).st_mtime
    except OSError:
        return 0


def _last_activity(worktree, git_dir, created, row, changed):
    """Dernier signe de vie : creation, registre, mouvement de HEAD, fichiers modifies."""
    return max([created['at'], (row or {}).get('updated_at') or 0, _mtime(os.path.join(git_dir, 'logs', 'HEAD'))]
               + [_mtime(os.path.join(worktree, name)) for name in changed])


def _outside_photo(worktree):
    """Raison de garder le dossier a cause de fichiers ignores par Git, absents de la photo ; None sinon.
    Sans --directory : Git liste chaque fichier, donc ni dossier vide, ni 'a/' pour un simple a/__pycache__/."""
    names = save_mod._z(worktree, 'ls-files', '--others', '--ignored', '--exclude-standard', '-z')
    secrets = [name for name in names if save_mod.sensitive_name(name)]
    if secrets:
        return 'fichier sensible hors photo : %s' % ', '.join(secrets[:5])
    ignored = [name for name in names if CACHES.isdisjoint(name.split('/'))]
    return 'fichiers ignores hors photo : %s' % ', '.join(ignored[:5]) if ignored else None


def _examine(worktree, rows, merged, now):
    """None (rien a dire) ou {path, issue, action: remove|keep, reason, idle_days}."""
    git_dir = take_mod.worktree_git_dir(worktree)[0]
    created = read_created(git_dir)
    if created is None:
        return None
    row = rows.get(worktree)
    item = {'path': worktree, 'issue': int(os.path.basename(worktree))}
    if row and row['state'] in take_mod._OWNER_ACTIVE and row['lease_until'] > now:
        return None
    tracked, untracked = save_mod._pending_paths(worktree, 'HEAD')
    changed = tracked + untracked
    idle = now - _last_activity(worktree, git_dir, created, row, changed)
    done = bool(row and row['pull'] and (row['repo'].lower(), row['pull']) in merged)
    if created.get('review_head') and not changed:
        done = done or save_mod._git(worktree, 'rev-parse', 'HEAD') == created['review_head']
    item['idle_days'] = int(idle // DAY)
    if idle < (DONE_DAYS if done else IDLE_DAYS) * DAY:
        return None
    reason = _outside_photo(worktree)
    if reason:
        return dict(item, action='keep', reason=reason)
    return dict(item, action='remove', reason='travail fusionné ou revue terminée' if done else 'inactif')


def _remove(workspace, common_dir, item, now, base):
    """Photo complete, puis retrait ; tout sous le verrou de l'agent et celui du depot."""
    worktree = item['path']
    with work.operation_lock(common_dir), photo_mod._idle(worktree):
        photo = photo_mod.take(worktree, item['issue'], 'menage', actor='reprise', base=base, now=now, fresh=True)
        item['photo'] = photo['ref']
        if photo['omitted_count']:
            return dict(item, action='keep', reason='fichiers hors photo : %s'
                        % ', '.join(o['path'] for o in photo['omitted'][:5]))
        reason = _outside_photo(worktree)  # un fichier ignore a pu apparaitre depuis _examine
        if reason:
            return dict(item, action='keep', reason=reason)
        # --force : les changements non commites viennent d'etre photographies.
        save_mod._git(workspace, 'worktree', 'remove', '--force', worktree)
    return dict(item, action='removed')


def sweep_folders(workspaces, apply_changes=False, now=None, work_path=None, base=None):
    """Passe les dossiers issues/<n> des workspaces en revue. Retour : elements a signaler."""
    now = time.time() if now is None else float(now)
    rows, merged = _rows(work_path)
    found = []
    for workspace in sorted(set(workspaces)):
        issues = os.path.join(workspace, take_mod.ISSUES_DIR)
        if not os.path.isdir(issues) or os.path.realpath(issues) != issues:
            continue
        for name in sorted((n for n in os.listdir(issues) if n.isdigit()), key=int):
            worktree = os.path.join(issues, name)
            if os.path.islink(worktree) or not os.path.isfile(os.path.join(worktree, '.git')):
                continue
            try:
                item = _examine(worktree, rows, merged, now)
                if item and item['action'] == 'remove' and apply_changes:
                    real, common = take_mod.check_workspace(workspace)
                    item = _remove(real, common, item, now, base)
            except _ERRORS as exc:
                item = {'path': worktree, 'issue': int(name), 'action': 'keep', 'reason': photo_mod._detail(exc)}
            if item:
                found.append(item)
    return found


def expire_photos(apply_changes=False, now=None, base=None):
    """References de photos expirees (supprimees avec apply_changes), tous depots confondus."""
    now = time.time() if now is None else float(now)
    base = base or photo_mod.default_base()
    expired = []
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        if not name.endswith('.git') or '__' not in name:
            continue
        repo, seen, old = name[:-4].replace('__', '/', 1), set(), []
        for photo in photo_mod.photos(repo, base=base):  # la plus recente d'abord
            limit = PHOTO_DAYS if photo['issue'] in seen else LAST_PHOTO_DAYS
            seen.add(photo['issue'])
            if now - photo['at'] > limit * DAY:
                old.append(photo['ref'])
        if old and apply_changes:
            store = photo_mod.store_path(repo, base)
            save_mod._git(store, 'update-ref', '--stdin', input_text=''.join('delete %s\n' % ref for ref in old))
            save_mod._git(store, 'gc', '-q', '--prune=1.day.ago')
        expired += old
    return expired


def project_workspaces(state):
    """Racines, sources et workspaces des projets enregistres ; registre absent -> aucun."""
    import reprise_verify
    from project_registry import ProjectRegistry
    try:
        registry = ProjectRegistry(state, read_only=True)
    except (OSError, ValueError):
        return []
    try:
        return sorted({os.path.realpath(base) for project in registry.list()
                       for base in reprise_verify._allowed_bases(project)})
    finally:
        registry.close()


def run(state, apply_changes=False, workspaces=None, now=None, work_path=None, base=None):
    folders = sweep_folders(project_workspaces(state) if workspaces is None else workspaces,
                            apply_changes, now, work_path, base)
    return {'mode': 'apply' if apply_changes else 'dry-run', 'folders': folders,
            'expired_photos': expire_photos(apply_changes, now, base)}


def render(result):
    labels = {'remove': 'à retirer', 'removed': 'retiré', 'keep': 'gardé'}
    lines = ['Ménage des dossiers d\'issue (%s)' % result['mode']]
    lines += ['  %s : %s (%s)%s' % (i['path'], labels[i['action']], i['reason'],
                                    ' ; photo %s' % i['photo'] if i.get('photo') else '') for i in result['folders']]
    lines.append('Photos expirées : %d' % len(result['expired_photos']))
    if result['mode'] == 'dry-run':
        lines.append('À blanc : rien n\'a été modifié (--apply pour agir).')
    return '\n'.join(lines)


def main(argv, state):
    parser = argparse.ArgumentParser(prog='reprise work sweep',
                                     description='Ménage des dossiers créés par Reprise et des photos expirées.')
    parser.add_argument('--apply', action='store_true', help='agir (défaut : lister)')
    parser.add_argument('--json', action='store_true', help='sortie JSON')
    args = parser.parse_args(argv)
    try:
        result = run(state, args.apply)
    except _ERRORS as exc:
        print('Erreur : %s' % photo_mod._detail(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else render(result))
    return 0
