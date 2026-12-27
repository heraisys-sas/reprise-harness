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
import hashlib
import json
import os
import re
import sqlite3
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
WORK_BLOCKED = 'work:blocked'
RELEASE_STATES = ('available', 'blocked')
RELEASE_REASON = 'libération opérateur'
_PRIVATE_PATH_RE = re.compile(r'(?i)(?:/(?:Users|home|private/var|Volumes)/|~/\S)')
MAX_COMMENT_PAGES = 10
# Worktrees de sessions d'agents (scratchpads) : listes, jamais supprimes.
SCRATCH_RE = re.compile(r'(^|/)scratchpad(/|$)')
CLI_AUDIT = {'channel': 'cli', 'command': 'work.gc'}
RELEASE_AUDIT = {'channel': 'cli', 'command': 'work.release'}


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
    bodies = []
    for page in range(1, MAX_COMMENT_PAGES + 1):
        query = 'per_page=100' if page == 1 else 'per_page=100&page=%d' % page
        _status, items = reprise_gh.request(
            actor, 'GET', '/repos/%s/issues/%d/comments?%s' % (repo, number, query),
            op='read', repo=repo, **_gh(gh_kwargs))
        if not isinstance(items, list):
            break
        bodies.extend(c.get('body') or '' for c in items if isinstance(c, dict))
        if len(items) < 100:
            break
    return bodies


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
        base = {'repo': row['repo'], 'number': row['number'], 'branch': row['branch'], 'harness': row['harness'],
                'state': state, 'pull': row['pull'], 'worktree': row['worktree']}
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
        if name.startswith('agent:') or (name.startswith('work:') and not (add_available and name == WORK_AVAILABLE)):
            done[name] = reprise_gh.remove_label(actor, repo, number, name, **kw)
    if add_available:
        added = reprise_gh.add_labels(actor, repo, number, [WORK_AVAILABLE], current=current, **kw)
        done[WORK_AVAILABLE] = 'added' if added['added'] else reprise_gh.ALREADY
    return done


def _clean_merged(store, workspace, common_dir, repo, item, actor, now, gh_kwargs):
    number, branch = item['number'], item['branch']
    store_repo = item.get('repo') or repo
    row = store.issue(store_repo, number)
    if row is None or row['state'] not in (work.FINISHED, work.MERGED):
        return 'ignoree (etat change)'
    with work.operation_lock(common_dir):
        problems = _worktree_problems(workspace, row, item['head_sha'], list_worktrees(workspace))
        if problems:
            item['problems'] = problems
            return 'bloquee'
        if row['state'] == work.FINISHED:
            row = store.mark_merged(store_repo, number, pull=row['pull'], now=now)
        target = _issue_dir(workspace, number)
        if os.path.isdir(target):
            _git(workspace, 'worktree', 'remove', target)
        if branch and _local_tip(workspace, branch):
            _git(workspace, 'branch', '-D', branch)
    item['labels'] = _strip_labels(actor, repo, number, row['harness'], gh_kwargs)
    store.release(store_repo, number, now=now)
    return 'nettoyee'


def _release_expired(store, repo, item, actor, now, gh_kwargs):
    number = item['number']
    store_repo = item.get('repo') or repo
    row = store.issue(store_repo, number)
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
    if store.release_expired(store_repo, number, now=now) is None:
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
        try:
            present = [r[1] for r in self.db.execute('PRAGMA table_info(work_issues)')]
            if not present:
                return []
            cols = [c for c in work._ISSUE_COLUMNS if c in present]
            if not cols:
                return []
            raw_rows = self.db.execute(
                'SELECT %s FROM work_issues ORDER BY repo, number' % ', '.join(cols)).fetchall()
        except sqlite3.Error:
            raise work.StoreError('Registre de travail illisible.') from None
        result = []
        for raw in raw_rows:
            row = dict(zip(cols, raw))
            for missing in work._ISSUE_COLUMNS:
                row.setdefault(missing, None)
            result.append(row)
        return result

    def close(self):
        import sqlite_wal_kit
        sqlite_wal_kit.close_ro_wal_safe(self.db, self._tmpdir)
        self._tmpdir = None


def _open_read_only(work_path):
    import reprise_gh_state
    path = reprise_gh_state.resolve_existing_read_path(
        explicit_path=work_path, state_path=work.DEFAULT_WORK_PATH,
        legacy_filename=reprise_gh_state.LEGACY_WORK_FILENAME, required_table='work_issues')
    return _ReadOnlyWorkStore(path) if os.path.isfile(path) and not os.path.islink(path) else None


def list_active(workspace, repo=None, work_path=None, now=None):
    """Liste en lecture seule toutes les reservations actives (state != released, #774)."""
    now = _now(now)
    workspace, _common = take_mod.check_workspace(workspace)
    repo_slug = reprise_gh.repo_slug(repo) if repo else None
    store = _open_read_only(work_path)
    try:
        rows = store.rows() if store is not None else []
    finally:
        if store is not None:
            store.close()
    items = []
    for row in rows:
        if row['state'] == work.RELEASED:
            continue
        if repo_slug and not _same_repo(row['repo'], repo_slug):
            continue
        items.append({
            'repo': row['repo'], 'number': row['number'], 'actor': row['actor'],
            'harness': row['harness'], 'state': row['state'], 'branch': row['branch'],
            'worktree': row['worktree'], 'pull': row['pull'], 'head_sha': row['head_sha'],
            'lease_until': row['lease_until'],
            'expired': bool(row['lease_until'] is not None and row['lease_until'] < now),
        })
    return {'repo': repo_slug, 'items': items}


def _check_reason(reason):
    if reason is None:
        return None
    if not isinstance(reason, str) or len(reason) > 400:
        raise work.WorkError('Motif invalide : texte de 400 caracteres au plus.')
    if save_mod._CONTROL_RE.search(reason):
        raise work.WorkError('Motif invalide : une ligne sans caractère de contrôle attendue.')
    hit = save_mod.scan_line(reason)
    if hit:
        raise work.WorkError('Motif refusé : motif de secret détecté (%s).' % hit)
    if _PRIVATE_PATH_RE.search(reason):
        raise work.WorkError('Motif refusé : chemin privé local détecté.')
    return reason


def _release_marker_key(row, target_label, reason):
    token = repr(float(row['created_at'])) if row is not None and row.get('created_at') is not None else 'sans-registre'
    digest = hashlib.sha256(
        json.dumps([token, target_label, reason], ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    ).hexdigest()
    return '<!-- reprise-release-key: %s -->' % digest


def _worktree_info(workspace, number, row):
    """Diagnostic non bloquant du worktree d'une issue avant liberation (#774)."""
    target = _issue_dir(workspace, number)
    recorded = row.get('worktree') if row else None
    if recorded and (target is None or os.path.realpath(recorded) != os.path.realpath(target)):
        return {'path': None, 'exists': False, 'dirty': False, 'ignored': None, 'unpushed': False,
                'readable': True, 'mismatch': True}
    if target is None:
        return {'path': None, 'exists': False, 'dirty': False, 'ignored': None, 'unpushed': False,
                'readable': True, 'mismatch': False}
    if not os.path.isdir(target):
        return {'path': target, 'exists': False, 'dirty': False, 'ignored': None, 'unpushed': False,
                'readable': True, 'mismatch': False}
    dirty, ignored, unpushed, readable = False, None, False, True
    try:
        dirty = bool(_git(target, 'status', '--porcelain', '--untracked-files=all'))
        ignored = save_mod.ignored_data(target)
        tip = _git(target, 'rev-parse', 'HEAD')
        expected = row.get('head_sha') if row else None
        if tip and (not expected or tip != expected):
            unpushed = True
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, work.WorkError, OSError, UnicodeDecodeError):
        dirty = True
        readable = False
    return {'path': target, 'exists': True, 'dirty': dirty, 'ignored': ignored, 'unpushed': unpushed,
            'readable': readable, 'mismatch': False}


def _find_row(store, repo, number):
    if store is None:
        return None
    for row in store.rows():
        if _same_repo(row['repo'], repo) and row['number'] == number:
            return row
    return None


def _release_plan(store, workspace, repo, number, target_state, reason, actor, gh_kwargs):
    row = _find_row(store, repo, number)
    target_label = WORK_AVAILABLE if target_state == 'available' else WORK_BLOCKED
    kw = _gh(dict(gh_kwargs, audit_extra=gh_kwargs.get('audit_extra') or RELEASE_AUDIT))
    current = reprise_gh._label_names(reprise_gh.get_issue(actor, repo, number, **kw))
    to_remove = []
    for name in current:
        if not isinstance(name, str):
            continue
        if name.startswith('agent:'):
            to_remove.append(name)
        elif name.startswith('work:') and name != target_label:
            to_remove.append(name)
    to_remove = sorted(set(to_remove))
    info = _worktree_info(workspace, number, row)
    active_row = row is not None and row['state'] != work.RELEASED
    return {
        'repo': repo, 'number': number, 'target_state': target_state, 'target_label': target_label,
        'reason': (reason or '').strip() or RELEASE_REASON,
        'row': ({k: row[k] for k in ('repo', 'number', 'actor', 'harness', 'state', 'branch', 'head_sha',
                                     'lease_until', 'created_at')} if row else None),
        'active_row': active_row, 'labels_current': sorted(x for x in current if isinstance(x, str)),
        'labels_to_remove': to_remove, 'add_label': target_label not in current,
        'worktree_info': info,
    }


def release_issue(workspace, number, repo=None, apply_changes=False, target_state='available',
                  reason=None, work_path=None, actor=ACTOR, now=None, **gh_kwargs):
    """Libere proprement une issue active ou ses labels residuels (#774) : operateur, worktree preserve."""
    save_mod.check_number(number)
    if target_state not in RELEASE_STATES:
        raise work.WorkError("Etat cible invalide : 'available' ou 'blocked' attendu.")
    reason = _check_reason(reason)
    now = _now(now)
    workspace, common_dir = take_mod.check_workspace(workspace)
    repo = reprise_gh.repo_slug(repo or take_mod.repo_from_workspace(workspace) or '')
    if apply_changes and not (actor == ACTOR and gh_kwargs.get('auth') == 'tty'):
        raise GcRefused("Libération refusée : --apply exige l'opérateur dans un terminal interactif.")
    gh_kwargs = dict(gh_kwargs, audit_extra=gh_kwargs.get('audit_extra') or RELEASE_AUDIT)
    if not apply_changes:
        store = _open_read_only(work_path)
        try:
            plan_data = _release_plan(store, workspace, repo, number, target_state, reason, actor, gh_kwargs)
            plan_data['mode'] = 'dry-run'
            return plan_data
        finally:
            if store is not None:
                store.close()
    path = os.path.abspath(work_path or work.DEFAULT_WORK_PATH)
    store = work.WorkStore(path)
    try:
        with work.operation_lock(common_dir):
            data = _release_plan(store, workspace, repo, number, target_state, reason, actor, gh_kwargs)
            data['mode'] = 'apply'
            row = data['row']
            if data['active_row'] and data['worktree_info'].get('mismatch'):
                raise GcRefused(
                    'Libération refusée : cette issue est enregistrée dans un autre workspace ; '
                    'relance depuis le bon --workspace.')
            needs_action = data['active_row'] or data['labels_to_remove'] or data['add_label']
            if not needs_action:
                data['outcome'] = 'deja_liberee'
                return data
            kw = _gh(gh_kwargs)
            bodies = _comments(actor, repo, number, gh_kwargs)
            tag = _generation(row) if row else 'sans-registre'
            release_key = _release_marker_key(row, data['target_label'], data['reason'])
            if not any(release_key in b for b in bodies):
                notes = []
                if not data['worktree_info'].get('readable', True):
                    notes.append('worktree illisible (conservé)')
                elif data['worktree_info']['dirty']:
                    notes.append('changements non enregistrés présents (worktree conservé)')
                if data['worktree_info']['unpushed']:
                    notes.append('commits locaux hors head_sha (worktree conservé)')
                if data['worktree_info']['ignored']:
                    notes.append('fichiers ignorés présents (worktree conservé)')
                note_line = ('\n- Attention : %s.' % ' ; '.join(notes)) if notes else ''
                branch = (row or {}).get('branch') or '-'
                head_sha = (row or {}).get('head_sha') or '-'
                who = (row or {}).get('harness') or 'inconnu'
                text = ('%s\n%s\n**Libération par Reprise** — motif : %s (réservation de %s, %s).\n\n'
                        '- Branche : `%s`\n- head_sha : `%s`\n- État cible : `%s`%s\n'
                        '- Worktree et branche locale conservés.'
                        % (finish_mod.release_marker('reprise', now), release_key, data['reason'], who, tag,
                           branch, head_sha, data['target_label'], note_line))
                reprise_gh.comment(actor, number, repo, text, **kw)
                data['comment_posted'] = True
            else:
                data['comment_posted'] = False
            removed = {}
            for name in data['labels_to_remove']:
                removed[name] = reprise_gh.remove_label(actor, repo, number, name, **kw)
            added = reprise_gh.add_labels(actor, repo, number, [data['target_label']],
                                          current=data['labels_current'], **kw)
            data['labels_removed'] = removed
            data['label_added'] = 'added' if added['added'] else reprise_gh.ALREADY
            if data['active_row']:
                store.release(row['repo'], number, now=now)
            data['outcome'] = 'liberee'
            reprise_gh.audit(gh_kwargs.get('audit_path') or reprise_gh.DEFAULT_AUDIT_PATH, actor,
                             'RELEASE', '/repos/%s/issues/%d' % (repo, number), 'ok',
                             extra=dict(RELEASE_AUDIT, op='work.release', number=number,
                                        had_active_row=data['active_row'], target=data['target_label'],
                                        dirty=data['worktree_info']['dirty']))
            return data
    finally:
        store.close()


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
        store = _open_read_only(work_path)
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


def render_list(data):
    header = 'reprise work list — %s' % (data['repo'] or 'tous dépôts')
    if not data['items']:
        return header + '\nAucune issue active.'
    lines = [header + ' (%d active(s))' % len(data['items'])]
    for item in data['items']:
        flag = ' [bail expiré]' if item['expired'] else ''
        lines.append('  %s#%d %s (%s, %s) branche %s%s' % (
            item['repo'], item['number'], item['actor'], item['harness'], item['state'],
            item['branch'] or '-', flag))
    return '\n'.join(lines)


def render_release(data):
    dry = data['mode'] == 'dry-run'
    lines = ['reprise work release (%s) — %s#%d' % (data['mode'], data['repo'], data['number'])]
    row = data['row']
    if row:
        lines.append('Registre : %s (%s, %s) branche %s' % (row['actor'], row['harness'], row['state'],
                                                           row.get('branch') or '-'))
    else:
        lines.append('Registre : aucune ligne enregistrée')
    lines.append('Labels actuels : %s' % (', '.join(data['labels_current']) or '-'))
    lines.append('Labels à retirer : %s ; à poser : %s' % (
        ', '.join(data['labels_to_remove']) or '-', data['target_label']))
    info = data['worktree_info']
    if info.get('mismatch'):
        lines.append('Worktree : enregistré dans un autre workspace (--apply refusé ici)')
    elif info['exists']:
        if not info.get('readable', True):
            flags = ['illisible']
        else:
            flags = [k for k in ('dirty', 'unpushed') if info[k]]
            if info['ignored']:
                flags.append(info['ignored'])
        lines.append('Worktree conservé : %s (%s)' % (info['path'], ', '.join(flags) if flags else 'propre'))
    if dry:
        lines.append("Dry-run : rien n'a été modifié (--apply pour agir).")
    else:
        lines.append('Résultat : %s' % data.get('outcome'))
    return '\n'.join(lines)


def _positive_int(value):
    try:
        num = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError('entier positif attendu')
    if num < 1 or num > save_mod.MAX_ISSUE_NUMBER or str(num) != value.strip():
        raise argparse.ArgumentTypeError('entier positif attendu')
    return num


def build_parser():
    parser = argparse.ArgumentParser(prog='reprise work', description='Travail sur issue (#299, #774) : nettoyage et libération opérateur.')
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

    lst = sub.add_parser('list', help='lister les issues actives du registre (lecture seule)')
    lst.add_argument('--workspace', default=None, help='workspace git absolu (défaut : dossier courant)')
    lst.add_argument('--repo', default=None, help='filtrer sur OWNER/REPO')
    lst.add_argument('--work-db', default=None, help='registre gh-state.sqlite (ou gh-work.sqlite herite)')
    lst.add_argument('--json', action='store_true', help='sortie JSON')

    rel = sub.add_parser('release', help='libérer proprement une issue active ou ses labels résiduels')
    rel.add_argument('--issue', required=True, type=_positive_int, help='numéro d’issue')
    rmode = rel.add_mutually_exclusive_group()
    rmode.add_argument('--dry-run', action='store_true', help='prévisualiser seulement (défaut)')
    rmode.add_argument('--apply', action='store_true', help='agir (opérateur, terminal interactif)')
    rel.add_argument('--state', choices=RELEASE_STATES, default='available',
                     help='label cible : available (défaut) ou blocked')
    rel.add_argument('--reason', default=None, help='motif court pour le commentaire agent-release')
    rel.add_argument('--workspace', default=None, help='workspace git absolu (défaut : dossier courant)')
    rel.add_argument('--repo', default=None, help='OWNER/REPO (défaut : remote origin du workspace)')
    rel.add_argument('--work-db', default=None, help='registre gh-state.sqlite (ou gh-work.sqlite herite)')
    rel.add_argument('--policy', default=None, help='politique gh-policy.json')
    rel.add_argument('--audit', default=None, help='journal gh-audit.jsonl')
    rel.add_argument('--json', action='store_true', help='sortie JSON')
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    workspace = args.workspace or os.getcwd()
    if not os.path.isabs(workspace):
        print('Erreur : --workspace doit être un chemin absolu.', file=sys.stderr)
        return 2
    if args.cmd == 'list':
        try:
            data = list_active(workspace, repo=args.repo, work_path=args.work_db)
        except (work.WorkError, reprise_gh.GhError, sqlite3.Error, OSError) as exc:
            print('Erreur : %s' % _detail(exc), file=sys.stderr)
            return 1
        print(json.dumps(data, ensure_ascii=False, indent=2) if args.json else render_list(data))
        return 0
    auth = 'tty' if reprise_gh._isatty() else 'no_tty'
    if args.cmd == 'release':
        try:
            data = release_issue(workspace, args.issue, repo=args.repo, apply_changes=args.apply,
                                 target_state=args.state, reason=args.reason, work_path=args.work_db,
                                 policy_path=args.policy, audit_path=args.audit, auth=auth,
                                 audit_extra=RELEASE_AUDIT)
        except (work.WorkError, reprise_gh.GhError, subprocess.CalledProcessError, sqlite3.Error, OSError) as exc:
            print('Erreur : %s' % _detail(exc), file=sys.stderr)
            return 1
        print(json.dumps(data, ensure_ascii=False, indent=2) if args.json else render_release(data))
        return 0
    try:
        inventory = run(workspace, repo=args.repo, apply_changes=args.apply, work_path=args.work_db,
                        policy_path=args.policy, audit_path=args.audit, auth=auth, audit_extra=CLI_AUDIT)
    except (work.WorkError, reprise_gh.GhError, subprocess.CalledProcessError, sqlite3.Error, OSError) as exc:
        print('Erreur : %s' % _detail(exc), file=sys.stderr)
        return 1
    print(json.dumps(inventory, ensure_ascii=False, indent=2) if args.json else render(inventory))
    failed = inventory['errors'] or any(str(i.get('outcome', '')).startswith(('bloquee', 'erreur'))
                                        for i in inventory['merged'] + inventory['expired'])
    return 1 if args.apply and failed else 0


if __name__ == '__main__':
    sys.exit(main())
