# -*- coding: utf-8 -*-
"""Nettoyage du travail sur issue (#299, lot L6) : commande operateur, AUCUN outil MCP.

  reprise work gc [--dry-run | --apply] [--workspace W] [--repo OWNER/REPO]

Dry-run par defaut : la commande lit le registre gh-work.sqlite, GitHub (GET via la
politique, operation read) et `git worktree list --porcelain`, puis liste :

1. issues fusionnees a nettoyer : ligne finished|merged dont la PR est fusionnee
   (GET /repos/R/pulls/N : merged, head.ref == branche, base.ref == dev). Avec
   --apply, dans l'ordre : registre finished -> merged (le fait est note avant
   tout effet), puis sous operation_lock : `git worktree remove` (sans --force)
   de <workspace>/issues/<n>/ et `git branch -D` de la branche locale, retrait
   des labels agent:<harness> et work:*, enfin merged -> released. Refus avant
   toute ecriture (signale, rien supprime) si le worktree a des changements
   (`git status --porcelain`, fichiers non suivis compris), des fichiers ignores
   par Git hors caches (`ignored_data`, #740) ou si la pointe locale
   differe du head.sha de la PR (commit non enregistre). La branche distante
   n'est JAMAIS supprimee (GitHub ou l'operateur s'en chargent). Rejouable :
   chaque etape deja faite est sautee.
2. baux expires (gc du registre L1, issue par issue, bail relu dans la
   transaction) : commentaire `<!-- agent-release: reprise <date> -->` motif
   « bail expire » (jamais double : generation de la reservation dans le texte),
   retrait de agent:<harness> et work:*, pose de work:available (comme la
   passation L5), puis -> released. Le worktree eventuel n'est pas supprime
   (travail possiblement en cours) : il est seulement liste. Choix documentes :
   - une ligne finished dont la PR est encore OUVERTE est conservee, meme bail
     expire (agent:* et work:active restent jusqu'a la fusion, contrat L5) ;
     PR fermee sans fusion + bail expire -> liberation ;
   - une ligne handoff (deja liberee sur GitHub par L5) : registre seul.
3. worktrees orphelins : chemin absent -> `git worktree prune` propose (applique
   avec --apply, sauf si un worktree absent est sous un scratchpad de session :
   prune global alors saute) ; worktrees sous un scratchpad de session et
   dossiers issues/<n> sans ligne active -> listes seulement, jamais supprimes.

Le dry-run n'ecrit rien : ni fetch, ni prune, ni verrou, ni creation du dossier
issues/ ou du registre ; seules les lectures GitHub sont journalisees (audit).
Ecritures GitHub : acteur operator, terminal interactif exige (politique v2).

Convention du depot : compatible Python 3.9, zero dependance.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

import reprise_gh
import reprise_issue_finish as finish_mod
import reprise_issue_save as save_mod
import reprise_issue_take as take_mod
import reprise_issue_work as work

ACTOR = reprise_gh.OPERATOR
BASE = 'dev'
EXPIRED_REASON = 'bail expiré'
WORK_AVAILABLE = finish_mod.WORK_AVAILABLE
# Worktrees de sessions d'agents (scratchpads) : listes, jamais supprimes.
SCRATCH_RE = re.compile(r'(^|/)scratchpad(/|$)')
CLI_AUDIT = {'channel': 'cli', 'command': 'work.gc'}


class GcRefused(work.WorkError):
    message = "Nettoyage refuse : --apply exige l'operateur dans un terminal interactif."


def _now(now):
    return time.time() if now is None else float(now)


def _git(cwd, *args):
    return take_mod._git(cwd, *args)


def _gh(gh_kwargs):
    kw = {k: gh_kwargs.get(k) for k in ('policy_path', 'audit_path', 'token_provider', 'auth', 'token_id')}
    kw['audit_extra'] = gh_kwargs.get('audit_extra') or CLI_AUDIT
    return kw


# ------------------------------------------------------------------ git (lecture)

def list_worktrees(workspace):
    """[{path, branch, prunable, locked}] d'apres git worktree list --porcelain (lecture seule)."""
    entries, current = [], None
    for line in _git(workspace, 'worktree', 'list', '--porcelain').splitlines():
        if line.startswith('worktree '):
            current = {'path': line[len('worktree '):], 'branch': None, 'prunable': False, 'locked': False}
            entries.append(current)
        elif current is None:
            continue
        elif line.startswith('branch '):
            current['branch'] = line[len('branch '):]
        elif line.startswith('prunable'):
            current['prunable'] = True
        elif line.startswith('locked'):
            current['locked'] = True
    return entries


def _issue_dir(workspace, number):
    """<workspace>/issues/<n>, verifie sans rien creer (None si hors zone ou lien)."""
    issues = os.path.join(workspace, take_mod.ISSUES_DIR)
    target = os.path.join(issues, str(number))
    if os.path.islink(issues) or os.path.islink(target):
        return None
    if os.path.lexists(issues) and os.path.realpath(issues) != issues:
        return None
    return target


def _local_tip(workspace, branch):
    try:
        return _git(workspace, 'rev-parse', '--verify', '--quiet', 'refs/heads/%s' % branch)
    except subprocess.CalledProcessError:
        return None


def _worktree_problems(workspace, row, expected_sha, worktrees):
    """Motifs de refus du nettoyage local (liste vide = nettoyable)."""
    problems = []
    number, branch = row['number'], row['branch']
    target = _issue_dir(workspace, number)
    recorded = row.get('worktree')
    if target is None or (recorded and os.path.normpath(recorded) != target):
        return ['worktree_hors_zone']
    ref = 'refs/heads/%s' % branch if branch else None
    for entry in worktrees:
        if ref and entry['branch'] == ref and os.path.realpath(entry['path']) != os.path.realpath(target):
            problems.append('branche_ouverte_ailleurs')
    if os.path.isdir(target):
        try:
            if _git(target, 'status', '--porcelain', '--untracked-files=all'):
                problems.append('changements_non_enregistres')
            ignored = save_mod.ignored_data(target)
            if ignored:
                problems.append(ignored)
            tip = _git(target, 'rev-parse', 'HEAD')
        except subprocess.CalledProcessError:
            return problems + ['worktree_illisible']
    else:
        tip = _local_tip(workspace, branch) if branch else None
    if tip and expected_sha and tip != expected_sha:
        problems.append('commits_non_enregistres')
    if tip and not expected_sha:
        problems.append('head_sha_inconnu')
    return problems


# ------------------------------------------------------------------ GitHub (lecture)

def read_pull(actor, repo, number, gh_kwargs):
    _status, pull = reprise_gh.request(actor, 'GET', '/repos/%s/pulls/%d' % (repo, int(number)), op='read',
                                       repo=repo, **_gh(gh_kwargs))
    if not isinstance(pull, dict):
        raise reprise_gh.GhError('PR #%s illisible' % number)
    return pull


def _comments(actor, repo, number, gh_kwargs):
    _status, items = reprise_gh.request(actor, 'GET', '/repos/%s/issues/%d/comments?per_page=100' % (repo, number),
                                        op='read', repo=repo, **_gh(gh_kwargs))
    return [c.get('body') or '' for c in items if isinstance(c, dict)] if isinstance(items, list) else []


def _generation(row):
    return 'génération %d' % int(row['created_at'])


# ------------------------------------------------------------------ plan

def _same_repo(a, b):
    return isinstance(a, str) and isinstance(b, str) and a.lower() == b.lower()


def _orphans(workspace, rows, worktrees, scratch_re):
    registered = {os.path.realpath(r['worktree']) for r in rows
                  if r.get('worktree') and r['state'] != work.RELEASED}
    issues = os.path.join(workspace, take_mod.ISSUES_DIR) + os.sep
    found = []
    for entry in worktrees:
        path = entry['path']
        if os.path.realpath(path) == os.path.realpath(workspace):
            continue
        missing = entry['prunable'] or not os.path.isdir(path)
        if scratch_re.search(path):
            kind = 'session'
        elif missing:
            kind = 'absent'
        elif path.startswith(issues) and os.path.realpath(path) not in registered:
            kind = 'non_enregistre'
        else:
            continue
        found.append({'path': path, 'branch': entry['branch'], 'kind': kind, 'missing': missing,
                      'locked': entry['locked']})
    return found


def plan(store, workspace, repo, actor=ACTOR, now=None, scratch_re=SCRATCH_RE, **gh_kwargs):
    """Inventaire en lecture seule : {merged, waiting, expired, orphans, errors}."""
    now = _now(now)
    rows = [r for r in (store.rows() if store is not None else []) if _same_repo(r['repo'], repo)]
    worktrees = list_worktrees(workspace)
    result = {'repo': repo, 'merged': [], 'waiting': [], 'expired': [], 'errors': [],
              'orphans': _orphans(workspace, rows, worktrees, scratch_re)}
    for row in rows:
        state, expired = row['state'], row['lease_until'] < now
        base = {'number': row['number'], 'branch': row['branch'], 'harness': row['harness'], 'state': state,
                'pull': row['pull'], 'worktree': row['worktree']}
        if state == work.RELEASED:
            continue
        if state in (work.FINISHED, work.MERGED) and row['pull']:
            try:
                pull = read_pull(actor, repo, row['pull'], gh_kwargs)
            except reprise_gh.GhError as exc:
                result['errors'].append(dict(base, error='lecture PR : %s' % str(exc)[:200]))
                continue
            head, pbase = pull.get('head') or {}, pull.get('base') or {}
            if pull.get('merged') is True:
                problems = []
                if head.get('ref') != row['branch'] or pbase.get('ref') != BASE:
                    problems.append('pr_ne_correspond_pas')
                else:
                    problems = _worktree_problems(workspace, row, head.get('sha'), worktrees)
                result['merged'].append(dict(base, head_sha=head.get('sha'), problems=problems))
            elif state == work.FINISHED and expired and pull.get('state') == 'closed':
                result['expired'].append(dict(base, cause='pr_fermee_sans_fusion'))
            elif state == work.FINISHED:
                result['waiting'].append(dict(base, pull_state=pull.get('state')))
            else:
                result['errors'].append(dict(base, error='ligne merged, PR non fusionnee'))
            continue
        if state == work.MERGED:  # fusion notee sans numero de PR : contrôle sur head_sha du registre
            result['merged'].append(dict(base, head_sha=row['head_sha'],
                                         problems=_worktree_problems(workspace, row, row['head_sha'], worktrees)))
            continue
        if expired:
            result['expired'].append(dict(base, cause='handoff' if state == work.HANDOFF else 'bail'))
    return result


# ------------------------------------------------------------------ application

def _strip_labels(actor, repo, number, harness, gh_kwargs, add_available=False):
    kw = _gh(gh_kwargs)
    current = reprise_gh._label_names(reprise_gh.get_issue(actor, repo, number, **kw))
    done = {}
    for name in current:
        if not isinstance(name, str):
            continue
        if name == 'agent:%s' % harness or (name.startswith('work:') and not (add_available and name == WORK_AVAILABLE)):
            done[name] = reprise_gh.remove_label(actor, repo, number, name, **kw)
    if add_available:
        added = reprise_gh.add_labels(actor, repo, number, [WORK_AVAILABLE], current=current, **kw)
        done[WORK_AVAILABLE] = 'added' if added['added'] else reprise_gh.ALREADY
    return done


def _clean_merged(store, workspace, common_dir, repo, item, actor, now, gh_kwargs):
    number, branch = item['number'], item['branch']
    row = store.issue(repo, number)
    if row is None or row['state'] not in (work.FINISHED, work.MERGED):
        return 'ignoree (etat change)'
    with work.operation_lock(common_dir):
        problems = _worktree_problems(workspace, row, item['head_sha'], list_worktrees(workspace))
        if problems:
            item['problems'] = problems
            return 'bloquee'
        if row['state'] == work.FINISHED:
            row = store.mark_merged(repo, number, pull=row['pull'], now=now)
        target = _issue_dir(workspace, number)
        if os.path.isdir(target):
            _git(workspace, 'worktree', 'remove', target)
        if branch and _local_tip(workspace, branch):
            _git(workspace, 'branch', '-D', branch)
    item['labels'] = _strip_labels(actor, repo, number, row['harness'], gh_kwargs)
    store.release(repo, number, now=now)
    return 'nettoyee'


def _release_expired(store, repo, item, actor, now, gh_kwargs):
    number = item['number']
    row = store.issue(repo, number)
    if row is None or row['state'] == work.RELEASED or not row['lease_until'] < now:
        return 'ignoree (bail renouvele)'
    if row['state'] != work.HANDOFF:
        bodies = _comments(actor, repo, number, gh_kwargs)
        generation = _generation(row)
        prefix = '<!-- agent-release: reprise '
        if not any(b.startswith(prefix) and EXPIRED_REASON in b and generation in b for b in bodies):
            text = ('%s\n**Libération par Reprise** — motif : %s (réservation de %s, %s, état %s).\n\n'
                    '- Branche : `%s`\n- Reprenable avec `reprise_issue_take`.'
                    % (finish_mod.release_marker('reprise', now), EXPIRED_REASON, row['harness'], generation,
                       row['state'], row['branch'] or '-'))
            reprise_gh.comment(actor, number, repo, text, **_gh(gh_kwargs))
        item['labels'] = _strip_labels(actor, repo, number, row['harness'], gh_kwargs, add_available=True)
    if store.release_expired(repo, number, now=now) is None:
        return 'ignoree (bail renouvele)'
    return 'liberee'


def apply(store, workspace, repo, inventory, actor=ACTOR, now=None, **gh_kwargs):
    """Applique l'inventaire (fusions d'abord, puis baux expires, puis prune)."""
    now = _now(now)
    workspace, common_dir = take_mod.check_workspace(workspace)
    for item in inventory['merged']:
        if item['problems']:
            item['outcome'] = 'bloquee'
            continue
        try:
            item['outcome'] = _clean_merged(store, workspace, common_dir, repo, item, actor, now, gh_kwargs)
        except (reprise_gh.GhError, work.WorkError, subprocess.CalledProcessError, OSError) as exc:
            item['outcome'] = 'erreur : %s' % _detail(exc)
    for item in inventory['expired']:
        try:
            item['outcome'] = _release_expired(store, repo, item, actor, now, gh_kwargs)
        except (reprise_gh.GhError, work.WorkError, OSError) as exc:
            item['outcome'] = 'erreur : %s' % _detail(exc)
    missing = [o for o in inventory['orphans'] if o['missing'] and not o['locked']]
    if any(o['kind'] == 'session' for o in missing):
        inventory['prune'] = 'saute (worktree de session absent : prune global refuse)'
    elif any(o['kind'] == 'absent' for o in missing):
        with work.operation_lock(common_dir):
            _git(workspace, 'worktree', 'prune')
        inventory['prune'] = 'applique'
    return inventory


def _detail(exc):
    if isinstance(exc, subprocess.CalledProcessError):
        return '%s: %s' % (' '.join(str(x) for x in exc.cmd[:3]), (exc.stderr or '').strip()[:200])
    return str(exc)[:200]


class _ReadOnlyWorkStore(object):
    """Lecture seule WAL-safe de work_issues en dry-run (sans mkdir/chmod/DDL sur la source)."""

    def __init__(self, path):
        import reprise_gh_state
        import sqlite_wal_kit
        resolved = reprise_gh_state.resolve_existing_read_path(
            explicit_path=path, legacy_filename=reprise_gh_state.LEGACY_WORK_FILENAME,
            required_table='work_issues')
        if not os.path.isfile(resolved):
            raise FileNotFoundError(resolved)
        self.db, self._tmpdir = sqlite_wal_kit.open_ro_wal_safe(resolved, timeout=5)
        if self.db is None:
            raise FileNotFoundError(resolved)

    def rows(self):
        import sqlite3
        try:
            present = [r[1] for r in self.db.execute('PRAGMA table_info(work_issues)')]
        except sqlite3.Error:
            return []
        if not present:
            return []
        cols = [c for c in work._ISSUE_COLUMNS if c in present]
        result = []
        for raw in self.db.execute('SELECT %s FROM work_issues ORDER BY repo, number' % ', '.join(cols)).fetchall():
            row = dict(zip(cols, raw))
            for missing in work._ISSUE_COLUMNS:
                row.setdefault(missing, None)
            result.append(row)
        return result

    def close(self):
        import sqlite_wal_kit
        sqlite_wal_kit.close_ro_wal_safe(self.db, self._tmpdir)
        self._tmpdir = None


def run(workspace, repo=None, apply_changes=False, work_path=None, actor=ACTOR, now=None,
        scratch_re=SCRATCH_RE, **gh_kwargs):
    """Point d'entree : inventaire (dry-run) ou application. Retour = inventaire annote."""
    workspace, _common = take_mod.check_workspace(workspace)
    repo = reprise_gh.repo_slug(repo or take_mod.repo_from_workspace(workspace) or '')
    if apply_changes and not (actor == ACTOR and gh_kwargs.get('auth') == 'tty'):
        raise GcRefused()
    if apply_changes:
        path = os.path.abspath(work_path or work.DEFAULT_WORK_PATH)
        store = work.WorkStore(path)
    else:
        import reprise_gh_state
        path = reprise_gh_state.resolve_existing_read_path(
            explicit_path=work_path, state_path=work.DEFAULT_WORK_PATH,
            legacy_filename=reprise_gh_state.LEGACY_WORK_FILENAME, required_table='work_issues')
        store = _ReadOnlyWorkStore(path) if os.path.isfile(path) and not os.path.islink(path) else None
    try:
        inventory = plan(store, workspace, repo, actor=actor, now=now, scratch_re=scratch_re, **gh_kwargs)
        inventory['mode'] = 'apply' if apply_changes else 'dry-run'
        if apply_changes:
            apply(store, workspace, repo, inventory, actor=actor, now=now, **gh_kwargs)
        return inventory
    finally:
        if store is not None:
            store.close()


# ------------------------------------------------------------------ CLI

def render(inventory):
    dry = inventory['mode'] == 'dry-run'
    lines = ['reprise work gc (%s) — %s' % (inventory['mode'], inventory['repo'])]

    def outcome(item, default):
        return item.get('outcome', default)

    lines.append('Issues fusionnées à nettoyer : %d' % len(inventory['merged']))
    for item in inventory['merged']:
        state = ('bloquée : %s' % ', '.join(item['problems'])) if item['problems'] else 'à nettoyer'
        lines.append('  #%d PR #%s branche %s — %s' % (item['number'], item['pull'], item['branch'],
                                                       state if dry else outcome(item, state)))
    if inventory['waiting']:
        lines.append('PR en attente de fusion (conservées) : %d' % len(inventory['waiting']))
        for item in inventory['waiting']:
            lines.append('  #%d PR #%s (%s)' % (item['number'], item['pull'], item.get('pull_state')))
    lines.append('Baux expirés : %d' % len(inventory['expired']))
    for item in inventory['expired']:
        lines.append('  #%d %s (%s, %s) — %s%s' % (
            item['number'], item['harness'], item['state'], item['cause'],
            'à libérer' if dry else outcome(item, 'à libérer'),
            ' ; worktree conservé : %s' % item['worktree'] if item.get('worktree') else ''))
    lines.append('Worktrees orphelins : %d' % len(inventory['orphans']))
    labels = {'absent': 'absent : prune proposé', 'session': 'session : listé seulement',
              'non_enregistre': 'non enregistré : listé seulement'}
    for item in inventory['orphans']:
        lines.append('  %s — %s%s' % (item['path'], labels[item['kind']], ' (absent)' if item['kind'] == 'session'
                                       and item['missing'] else ''))
    if inventory.get('prune'):
        lines.append('Prune : %s' % inventory['prune'])
    for item in inventory['errors']:
        lines.append('Erreur #%d : %s' % (item['number'], item['error']))
    if dry:
        lines.append('Dry-run : rien n\'a été modifié (--apply pour agir).')
    return '\n'.join(lines)


def build_parser():
    parser = argparse.ArgumentParser(prog='reprise work', description='Travail sur issue (#299) : nettoyage opérateur.')
    sub = parser.add_subparsers(dest='cmd')
    sub.required = True
    gc = sub.add_parser('gc', help='issues fusionnées, baux expirés, worktrees orphelins')
    mode = gc.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='lister seulement (défaut)')
    mode.add_argument('--apply', action='store_true', help='agir (opérateur, terminal interactif)')
    gc.add_argument('--workspace', default=None, help='workspace git absolu (défaut : dossier courant)')
    gc.add_argument('--repo', default=None, help='OWNER/REPO (défaut : remote origin du workspace)')
    gc.add_argument('--work-db', default=None, help='registre gh-state.sqlite (ou gh-work.sqlite herite)')
    gc.add_argument('--policy', default=None, help='politique gh-policy.json')
    gc.add_argument('--audit', default=None, help='journal gh-audit.jsonl')
    gc.add_argument('--json', action='store_true', help='sortie JSON')
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    workspace = args.workspace or os.getcwd()
    if not os.path.isabs(workspace):
        print('Erreur : --workspace doit être un chemin absolu.', file=sys.stderr)
        return 2
    auth = 'tty' if reprise_gh._isatty() else 'no_tty'
    try:
        inventory = run(workspace, repo=args.repo, apply_changes=args.apply, work_path=args.work_db,
                        policy_path=args.policy, audit_path=args.audit, auth=auth, audit_extra=CLI_AUDIT)
    except (work.WorkError, reprise_gh.GhError, subprocess.CalledProcessError, OSError) as exc:
        print('Erreur : %s' % _detail(exc), file=sys.stderr)
        return 1
    print(json.dumps(inventory, ensure_ascii=False, indent=2) if args.json else render(inventory))
    failed = inventory['errors'] or any(str(i.get('outcome', '')).startswith(('bloquee', 'erreur'))
                                        for i in inventory['merged'] + inventory['expired'])
    return 1 if args.apply and failed else 0


if __name__ == '__main__':
    sys.exit(main())
