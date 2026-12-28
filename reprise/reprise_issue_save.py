# -*- coding: utf-8 -*-
"""Enregistrement du travail sur issue par Reprise (#299, lot L4 « enregistrer »).

save() enchaine, sous operation_lock(common_dir) et de facon recuperable :

  begin_op -> taken -> save_pending -> fetch + revalidation de la branche distante
  (== head_sha connu) -> controles du diff (perimetre_guard, chemins, liens,
  binaires, tailles, secrets) -> git add -A + commit avec trailers Reprise ->
  push en avance rapide (jamais --force) -> head_sha mis a jour, save_pending ->
  taken (bail renouvele) -> finish_op.

Choix documentes :
- Issue active : l'unique ligne de l'acteur sur le depot en taken ou save_pending
  (save_pending = tentative precedente interrompue, reprise). Aucune -> « aucune
  issue prise : appelle reprise_issue_take » ; plusieurs -> refus « plusieurs
  issues prises » (choix le plus simple : l'outil n'a pas de parametre number).
- Reprise apres crash fondee sur l'etat git, pas sur la cle : arbre propre et
  HEAD en avance sur head_sha = commit Reprise non pousse -> controle puis push,
  sans nouveau commit. Distant deja egal a HEAD (crash apres push) -> rien a pousser.
- Cle explicite : rejeu d'une cle reussie = resultat enregistre, aucun git ni
  push ; meme cle, autre message -> IdempotencyConflict. Sans cle : cle unique
  par appel (une cle derivee du message resterait collee a un refus corrige).
  Echecs transitoires git/reseau -> op 'unknown' (rejouable avec la meme cle) ;
  refus deterministes -> op 'failed'.
- Perimetre : interdits implicites toujours appliques (perimetre_guard + .git,
  .gitmodules a toute profondeur). S'y ajoute le perimetre du bloc
  « reprise-perimetre » du corps de l'issue, lu et valide a la prise
  (reprise_issue_take.parse_perimeter) puis fige dans work_issues.perimeter_json :
  une modification ulterieure du corps est sans effet pour cette reservation.
  Bloc absent -> tout sauf les interdits implicites. Le parametre interne
  perimeter={'allowed': [...], 'prohibited': [...]} (jamais expose par l'outil MCP)
  s'applique en plus : chaque perimetre doit etre respecte.
- Jeton GitHub vers git (remote https://github.com uniquement ; autre hote https : aucun jeton) : GIT_ASKPASS pointe un script
  temporaire 0700 sans secret qui renvoie la variable REPRISE_GIT_TOKEN de son
  environnement ; credential.helper vide (GIT_CONFIG_COUNT) pour que le trousseau
  ne serve ni ne stocke autre chose. Le jeton n'apparait ni dans argv, ni dans
  l'URL, ni dans l'audit. Remote local/ssh : aucun jeton transmis. Limite connue :
  la variable est visible des hooks git et des processus du meme compte Unix.
  L'authentification HTTPS reelle aupres de GitHub est NON VERIFIEE localement
  (tests sur origin bare local, URL https reecrite par insteadOf).
- Hooks git du depot conserves (configuration de l'operateur).
- Pas de regle de politique v2 dediee (aucune operation 'issue.save' dans
  reprise_gh.OPERATIONS) : jeton valide + --allow-write + --workspace requis.

Refus = phrases fixes (WorkError) ; le detail ne va que dans l'audit JSONL.
Convention du depot : compatible Python 3.9, zero dependance.
"""
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import urllib.parse
import uuid

import perimetre_guard
import secret_patterns
import reprise_gh
import reprise_issue_take as take_mod
import reprise_issue_work as work

OP = 'issue.save'
MAX_MESSAGE_CHARS = 200
MAX_FILE_BYTES = 1024 * 1024
MAX_DIFF_FILES = 300
MAX_DIFF_LINES = 50000
STATUS_SAVED = 'saved'
WARNINGS_MAX = 20   # avertissements d'etage 2 rendus au plus (#335)
STATUS_NOTHING = 'nothing'
NOTHING_MESSAGE = 'rien à enregistrer'
TOKEN_ENV = 'REPRISE_GIT_TOKEN'
EXTRA_PROHIBITED = ('.git', '**/.git', '**/.git/**', '.gitmodules')
_AUDIT_DETAIL = 300

# Fichiers sensibles par nom (basename, casse ignoree).
SENSITIVE_NAMES = re.compile(
    r'^(\.env(\..+)?|.*\.pem|.*\.key|.*\.p12|.*\.pfx|.*\.keystore|.*\.jks|id_(rsa|dsa|ecdsa|ed25519)(\.pub)?|'
    r'\.netrc|_netrc|\.pgpass|\.pypirc|\.npmrc|credentials(\.json)?|.*\.ovpn|gh-actors\.sqlite)$',
    re.IGNORECASE)
SENSITIVE_ALLOWED = re.compile(r'^\.env\.(example|sample|template|dist)$', re.IGNORECASE)
# Regenerables sans perte : ne gardent pas un dossier (#746). Tout autre fichier ignore le garde.
CACHES = frozenset(('__pycache__', '.pytest_cache', '.DS_Store'))
# Motifs de contenu (lignes ajoutees, message de commit).
# #335 : source unique secret_patterns (sans borne de mot à gauche : un secret collé reste détecté).
SECRET_PATTERNS = secret_patterns.NAMED
_HUNK_RE = re.compile(r'^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@')
_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_REJECTED_RE = re.compile(r'non-fast-forward|fetch first|stale info', re.IGNORECASE)


class NoIssueTaken(work.WorkError):
    message = 'aucune issue prise : appelle reprise_issue_take'


class SeveralIssuesTaken(work.WorkError):
    message = ("plusieurs issues prises : termine ou libere les autres avant d'enregistrer "
               "(reprise_issue_save agit sur l'unique issue prise)")


MAX_ISSUE_NUMBER = (1 << 31) - 1


def check_number(number):
    """Numero d'issue optionnel (#774) : entier positif strict borne pour SQLite (bool refuse)."""
    if number is not None and (type(number) is not int or number < 1 or number > MAX_ISSUE_NUMBER):
        raise work.WorkError("Numero d'issue invalide : entier positif attendu.")
    return number


def several_issues_error(exc_cls, rows, tool_name):
    """Refus SeveralIssuesTaken actionnable : liste les issues actives (#n et branche, sans chemin prive)."""
    listed = ', '.join('#%d (%s)' % (row['number'], row.get('branch') or 'sans branche') for row in rows)
    return exc_cls("plusieurs issues prises : %s — précise number=<n> ou termine/libère les autres (%s)"
                   % (listed, tool_name))


class MessageRefused(work.WorkError):
    message = 'Message de commit invalide : une ligne non vide de 200 caracteres au plus, sans caractere de controle.'


class BranchMoved(work.WorkError):
    message = "la branche a été modifiée hors de Reprise : demande à l'opérateur"


class PerimeterRefused(work.WorkError):
    def __init__(self, path):
        super(PerimeterRefused, self).__init__('fichier hors périmètre ou interdit : %s' % path)


class PathRefused(work.WorkError):
    def __init__(self, path, reason):
        super(PathRefused, self).__init__('%s refusé : %s' % (reason, path))


class SecretRefused(work.WorkError):
    def __init__(self, path, line=None):
        where = path if line is None else '%s ligne %d' % (path, line)
        super(SecretRefused, self).__init__('secret probable dans %s' % where)


class TreeChanged(work.WorkError):
    message = "Le dossier de travail a change pendant l'enregistrement : relance reprise_issue_save."


class KeyFailed(work.WorkError):
    message = "Cette cle d'idempotence correspond a un enregistrement refuse : corrige puis relance avec une nouvelle cle."


class CredentialsMissing(work.WorkError):
    message = "Identifiants GitHub indisponibles pour git : signale-le a l'operateur."


class SaveGitFailed(work.WorkError):
    message = 'Enregistrement git interrompu : relance reprise_issue_save.'


class PerimeterUnreadable(work.WorkError):
    message = "Perimetre enregistre de l'issue illisible : signale-le a l'operateur."


class WorktreeMissing(work.WorkError):
    message = "Dossier de travail de l'issue introuvable ou hors de sa branche : relance reprise_issue_take."


class VerifyRequired(work.WorkError):
    message = ("Verification requise (#327) : lance reprise_verify sur l'arbre courant et attends un verdict "
               "passed (wait_result) avant de continuer ; tout changement de fichier invalide le verdict.")


def check_verified(worktree, verify_state=None, level=None):
    """#327 : refuse si le dernier verdict de l'arbre courant (niveau donne) n'est pas passed.

    Lecture seule de <etat Reprise>/verify.sqlite ; fail-closed (base absente, illisible, aucun verdict)."""
    import reprise_verify
    try:
        state = verify_state or reprise_verify.default_state()
    except Exception:
        raise VerifyRequired() from None
    ok, status = reprise_verify.require_passed(state, worktree, level)
    if not ok:
        exc = VerifyRequired()
        exc.detail = 'verify %s' % status
        raise exc


_TRANSIENT = (SaveGitFailed, CredentialsMissing, TreeChanged, work.OperationBusy, VerifyRequired)


# ------------------------------------------------------------------ git

# #315 : tout git passe par take_mod.run_git (worktree d'issue epingle : GIT_DIR et
# GIT_WORK_TREE explicites, empreinte du .git reverifiee a chaque appel).
def pin(worktree, require_pin=False):
    """Verifie l'empreinte de la prise et epingle ce worktree pour le processus ; retour : env."""
    return take_mod.safe_git_env(worktree, require_pin)


def _run(cwd, args, env=None, input_text=None):
    """git sans prompt ; (code, stdout, stderr)."""
    return take_mod.run_git(cwd, args, env=env, input_text=input_text)


def _git(cwd, *args, **kw):
    code, out, err = _run(cwd, args, **kw)
    if code != 0:
        raise subprocess.CalledProcessError(code, ('git',) + args, out, err)
    return out.strip()


def _z(cwd, *args):
    return [x for x in _git_raw(cwd, *args).split('\0') if x]


def _git_raw(cwd, *args):
    code, out, err = _run(cwd, args)
    if code != 0:
        raise subprocess.CalledProcessError(code, ('git',) + args, out, err)
    return out


class _GitAuth(object):
    """Environnement git portant le jeton par GIT_ASKPASS (remote https seulement)."""

    def __init__(self, url, token_provider=None):
        self.env = {}
        self.mode = 'none'
        self._dir = None
        if not (isinstance(url, str) and url.lower().startswith('https://')):
            return
        try:  # Jeton GitHub : jamais envoye a un autre hote https.
            host = urllib.parse.urlsplit(url).hostname
        except ValueError:
            host = None
        if host != 'github.com':
            return
        try:
            token = (token_provider or reprise_gh.resolve_token)()
        except reprise_gh.GhError:
            raise CredentialsMissing() from None
        if not isinstance(token, str) or not token or '\n' in token:
            raise CredentialsMissing()
        self._dir = tempfile.mkdtemp(prefix='reprise-askpass-')
        os.chmod(self._dir, 0o700)
        script = os.path.join(self._dir, 'askpass.sh')
        descriptor = os.open(script, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
        with os.fdopen(descriptor, 'w') as handle:
            # Aucun secret dans le script : le jeton est lu dans l'environnement.
            handle.write('#!/bin/sh\ncase "$1" in\n  Username*|username*) printf "%s\\n" x-access-token ;;\n'
                         '  *) printf "%s\\n" "$' + TOKEN_ENV + '" ;;\nesac\n')
        self.mode = 'askpass'
        self.env = {'GIT_ASKPASS': script, TOKEN_ENV: token, 'GIT_TERMINAL_PROMPT': '0',
                    'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'credential.helper', 'GIT_CONFIG_VALUE_0': ''}

    def close(self):
        if self._dir:
            shutil.rmtree(self._dir, ignore_errors=True)
            self._dir = None


def remote_url(cwd, remote):
    """URL configuree du remote, avant reecriture insteadOf (decide du transport du jeton)."""
    code, out, _ = _run(cwd, ('config', '--get', 'remote.%s.url' % remote))
    return out.strip() if code == 0 else None


def _rev(cwd, ref):
    code, out, _ = _run(cwd, ('rev-parse', '--verify', '--quiet', ref + '^{commit}'))
    return out.strip() if code == 0 and out.strip() else None


def _is_ancestor(cwd, older, newer):
    return _run(cwd, ('merge-base', '--is-ancestor', older, newer))[0] == 0


def fetch_branch(worktree, remote, branch, auth):
    _git(worktree, 'fetch', '--no-tags', remote,
         '+refs/heads/%s:refs/remotes/%s/%s' % (branch, remote, branch), env=auth.env)
    return _rev(worktree, 'refs/remotes/%s/%s' % (remote, branch))


def push_branch(worktree, remote, branch, sha, auth):
    """Push en avance rapide uniquement (jamais --force) ; rejet -> BranchMoved."""
    code, out, err = _run(worktree, ('push', '--porcelain', remote, '%s:refs/heads/%s' % (sha, branch)),
                          env=auth.env)
    if code != 0:
        if _REJECTED_RE.search(out + err):
            exc = BranchMoved()
            exc.detail = (out + err).strip()
            raise exc
        raise subprocess.CalledProcessError(code, ('git', 'push'), out, err)


# ------------------------------------------------------------------ controles

def check_message(message):
    if (not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE_CHARS
            or _CONTROL_RE.search(message)):
        raise MessageRefused()
    return message.strip()


def scan_line(text):
    """Nom du motif de secret trouve dans text (None sinon)."""
    for name, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            return name
    return None


def sensitive_name(path):
    base = os.path.basename(path.rstrip('/'))
    return bool(SENSITIVE_NAMES.match(base)) and not SENSITIVE_ALLOWED.match(base)


def ignored_data(worktree):
    """Raison de garder un dossier a cause de fichiers ignores par Git, absents des photos et des commits,
    que `git worktree remove` efface meme sans --force ; None sinon.
    Sans --directory : Git liste chaque fichier, donc ni dossier vide, ni 'a/' pour un simple a/__pycache__/."""
    names = _z(worktree, 'ls-files', '--others', '--ignored', '--exclude-standard', '-z')
    secrets = [name for name in names if sensitive_name(name)]
    if secrets:
        return 'fichier sensible hors photo : %s' % ', '.join(secrets[:5])
    ignored = [name for name in names if CACHES.isdisjoint(name.split('/'))]
    return 'fichiers ignores hors photo : %s' % ', '.join(ignored[:5]) if ignored else None


def _diff_target(target):
    """Chemin de la ligne « +++ b/<chemin> » (guillemets C de git retires, sans decodage)."""
    if target == '/dev/null':
        return None
    if len(target) >= 2 and target[0] == '"' and target[-1] == '"':
        target = target[1:-1]
    return target[2:] if target.startswith('b/') else target


def scan_added_lines(worktree, known, extra_values=(), warnings=None):
    """[(chemin, ligne, motif)] sur les lignes ajoutees de l'index depuis known.

    warnings (liste, optionnelle) : recoit (chemin, ligne, 'secret_probable') pour les
    lignes sans motif bloquant ou l'etage 2 (entropie, #335) voit un secret de format
    inconnu. Simple avertissement : la valeur n'est jamais copiee, rien n'est refuse.

    --text (un .gitattributes « -diff » ne masque rien), prefixes explicites
    (diff.noprefix ignore), octets decoupes sur LF seul (CR, FF, U+2028 ne
    coupent pas une ligne) ; en-tetes ---/+++ lus seulement avant le premier @@."""
    code, out, err = take_mod.run_git(worktree, ('-c', 'core.quotePath=false', 'diff', '--cached', '-U0', '--text',
                                                 '--no-color', '--no-ext-diff', '--no-renames', '--no-textconv',
                                                 '--src-prefix=a/', '--dst-prefix=b/', known), binary=True)
    if code != 0:
        raise subprocess.CalledProcessError(code, ('git', 'diff'), '', err.decode('utf-8', 'replace'))
    found, path, line, in_header = [], None, 0, False
    values = [v for v in extra_values if isinstance(v, str) and len(v) >= 8]
    for raw in out.decode('utf-8', 'replace').split('\n'):
        if raw.startswith('diff --git '):
            path, in_header = None, True
            continue
        if in_header:
            if raw.startswith('+++ '):
                path = _diff_target(raw[4:])
                continue
            if not _HUNK_RE.match(raw):
                continue
            in_header = False
        match = _HUNK_RE.match(raw)
        if match:
            line = int(match.group(1))
            continue
        if raw.startswith('+') and path is not None:
            text = raw[1:]
            kind = scan_line(text) or ('known_secret' if any(v in text for v in values) else None)
            if kind:
                found.append((path, line, kind))
            elif warnings is not None and secret_patterns.scan_probable(text):
                warnings.append((path, line, 'secret_probable'))
            line += 1
    return found


def _staged_entries(worktree, known):
    """[(mode_nouveau, sha_nouveau, statut, chemin)] de git diff --cached --raw -z known."""
    parts = _git_raw(worktree, 'diff', '--cached', '--raw', '-z', '--no-renames', '--abbrev=40', known).split('\0')
    entries, i = [], 0
    while i < len(parts) - 1:
        head = parts[i]
        if not head.startswith(':'):
            i += 1
            continue
        fields = head[1:].split(' ')
        entries.append((fields[1], fields[3], fields[4], parts[i + 1]))
        i += 2
    return entries


def _pending_paths(worktree, known):
    tracked = _z(worktree, 'diff', '--name-only', '-z', '--no-renames', known)
    untracked = _z(worktree, 'ls-files', '--others', '--exclude-standard', '-z')
    return tracked, untracked


def stored_perimeter(row):
    """Perimetre fige a la prise (None = bloc absent) ; illisible -> refus (fail-closed)."""
    raw = row.get('perimeter_json')
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        raise PerimeterUnreadable() from None
    if (not isinstance(value, dict)
            or not all(isinstance(value.get(k), list) and all(isinstance(x, str) and x for x in value[k])
                       for k in ('allowed', 'prohibited'))):
        raise PerimeterUnreadable()
    return value


def check_tree(worktree, known, perimeter=None):
    """Controles avant indexation (arbre de travail vs known). Retour : chemins a enregistrer.

    perimeter : dict ou liste de dicts {'allowed', 'prohibited'} ; chacun doit etre respecte,
    toujours en plus des interdits implicites (jamais a leur place)."""
    tracked, untracked = _pending_paths(worktree, known)
    for path in untracked:
        if path.endswith('/'):
            raise PathRefused(path, 'dépôt git imbriqué')
    for path in tracked + untracked:
        parts = path.replace('\\', '/').split('/')
        if any(p.lower() == '.git' for p in parts):
            raise PerimeterRefused(path)
        if sensitive_name(path) and os.path.lexists(os.path.join(worktree, path)):
            raise SecretRefused(path)
        full = os.path.join(worktree, path)
        try:
            info = os.lstat(full)
        except FileNotFoundError:
            continue  # suppression
        if stat.S_ISLNK(info.st_mode):
            raise PathRefused(path, 'lien symbolique')
        if not stat.S_ISREG(info.st_mode):
            raise PathRefused(path, 'fichier spécial')
        if info.st_size > MAX_FILE_BYTES:
            raise PathRefused(path, 'fichier trop gros (1 Mio maximum)')
    if not tracked and not untracked:
        return []
    perimeters = [p for p in (perimeter if isinstance(perimeter, list) else [perimeter]) if p] or [{}]
    for item in perimeters:
        _check_perimeter(worktree, known, item)
    return sorted(set(tracked + untracked))


def _check_perimeter(worktree, known, perimeter):
    allowed = list(perimeter.get('allowed') or ['**'])
    prohibited = list(perimeter.get('prohibited') or []) + list(EXTRA_PROHIBITED)
    verdict = perimetre_guard.verifier_perimetre_diff(worktree, known, allowed, prohibited=prohibited,
                                                      max_diff_files=MAX_DIFF_FILES,
                                                      max_diff_lines=MAX_DIFF_LINES)
    if not verdict['ok']:
        code = verdict['refuse']
        first = ((verdict['hors_perimetre'] + verdict['interdits'] + verdict['binaires']
                  + verdict['symlinks']) or ['(diff)'])[0]
        if code == 'BINAIRE_INTERDIT':
            exc = PathRefused(verdict['binaires'][0], 'fichier binaire')
        elif code == 'SYMLINK_INTERDIT':
            exc = PathRefused(verdict['symlinks'][0], 'lien symbolique')
        elif code in ('BUDGET_FICHIERS_DEPASSE', 'BUDGET_LIGNES_DEPASSE'):
            exc = PathRefused('(diff)', 'diff trop volumineux')
        else:
            exc = PerimeterRefused(first)
        exc.detail = '%s %s' % (code, verdict['message'])
        raise exc


def check_index(worktree, known, expected, secrets=(), warnings=None):
    """Controles de l'index (contenu exact du commit) : meme liste, modes, tailles, secrets.

    warnings : voir scan_added_lines (etage 2, non bloquant)."""
    entries = _staged_entries(worktree, known)
    staged = sorted(e[3] for e in entries)
    if expected is not None and staged != sorted(expected):
        raise TreeChanged()
    for mode, sha, status, path in entries:
        if status.startswith('D'):
            continue
        if mode in ('120000', '160000'):
            raise PathRefused(path, 'lien symbolique' if mode == '120000' else 'sous-module')
        if sensitive_name(path):
            raise SecretRefused(path)
        if int(_git(worktree, 'cat-file', '-s', sha)) > MAX_FILE_BYTES:
            raise PathRefused(path, 'fichier trop gros (1 Mio maximum)')
    hits = scan_added_lines(worktree, known, secrets, warnings)
    if hits:
        path, line, kind = hits[0]
        exc = SecretRefused(path, line)
        exc.detail = kind
        raise exc
    return staged


# ------------------------------------------------------------------ enregistrement

def active_issue(store, actor, repo, number=None):
    check_number(number)
    if number is not None:
        rows = store.db.execute(
            'SELECT %s FROM work_issues WHERE LOWER(repo)=? AND number=? AND state IN (?, ?) '
            'ORDER BY CASE WHEN actor=? THEN 0 ELSE 1 END, repo'
            % ', '.join(work._ISSUE_COLUMNS),
            (repo.lower(), number, work.TAKEN, work.SAVE_PENDING, actor)).fetchall()
        if not rows:
            other = store.db.execute(
                'SELECT actor, state FROM work_issues WHERE LOWER(repo)=? AND number=? AND state IN (?, ?, ?, ?) '
                'ORDER BY CASE WHEN actor=? THEN 0 ELSE 1 END, repo',
                (repo.lower(), number, work.CLAIM_PENDING, work.TAKEN,
                 work.SAVE_PENDING, work.FINISH_PENDING, actor)).fetchone()
            if other is not None and other[0] != actor:
                raise work.NotOwner()
            if other is not None and other[1] == work.FINISH_PENDING:
                raise work.WorkError('Finition déjà en cours pour #%d : relance reprise_issue_finish.' % number)
            if other is not None and other[1] == work.CLAIM_PENDING:
                raise work.WorkError('Prise déjà en cours pour #%d : réessaie dans un instant.' % number)
            raise NoIssueTaken()
        found = work._row_dict(rows[0])
        if found['actor'] != actor:
            raise work.NotOwner()
        return found
    rows = store.db.execute(
        'SELECT %s FROM work_issues WHERE actor=? AND LOWER(repo)=? AND state IN (?, ?) ORDER BY number'
        % ', '.join(work._ISSUE_COLUMNS), (actor, repo.lower(), work.TAKEN, work.SAVE_PENDING)).fetchall()
    if not rows:
        raise NoIssueTaken()
    if len(rows) > 1:
        raise several_issues_error(SeveralIssuesTaken, [work._row_dict(r) for r in rows], 'reprise_issue_save')
    return work._row_dict(rows[0])


def _audit(gh_kwargs, actor, path, status, error=None, **fields):
    extra = dict(gh_kwargs.get('audit_extra') or {})
    extra.update({'op': OP, 'auth': gh_kwargs.get('auth'), 'token_id': gh_kwargs.get('token_id')})
    extra.update(fields)
    reprise_gh.audit(gh_kwargs.get('audit_path') or reprise_gh.DEFAULT_AUDIT_PATH, actor, 'SAVE', path,
                     status, error=None if error is None else str(error)[:_AUDIT_DETAIL], extra=extra)


def _detail(exc):
    if isinstance(exc, subprocess.CalledProcessError):
        return '%s: %s' % (' '.join(str(x) for x in exc.cmd[:3]), (exc.stderr or '').strip())
    return getattr(exc, 'detail', None) or '%s: %s' % (type(exc).__name__, exc)


def save(actor, message, token, workspace, idempotency_key=None, repo=None, store=None,
         registry_path=None, remote='origin', perimeter=None, now=None, require_verify=False,
         verify_state=None, number=None, **gh_kwargs):
    """Enregistre (commit + push) le travail de l'issue prise par l'acteur du jeton.

    number (#774, decision operateur 27/12) : facultatif si une seule issue est active ;
    requis pour lever l'ambiguite quand l'acteur en detient plusieurs.

    require_verify (#327, desactive par defaut) : refuse avant tout commit si le dernier verdict
    reprise_verify de l'arbre courant n'est pas passed ; un refus ne consomme pas la cle d'idempotence.

    Retour {commit, pushed, files, status} ; status : saved | nothing (« rien à enregistrer »).
    warnings (#335, facultatif) : [{path, line, kind: secret_probable}] pour un secret probable
    de format inconnu (etage 2, entropie) ; enregistre quand meme, la valeur n'est jamais rendue.
    gh_kwargs : audit_path, token_provider, audit_extra (policy_path ignore).
    """
    check_number(number)
    message = check_message(message)
    if idempotency_key is not None and (not isinstance(idempotency_key, str) or not idempotency_key
                                        or len(idempotency_key) > 200):
        raise work.WorkError("Cle d'idempotence invalide : texte non vide de 200 caracteres au plus.")
    token_id, harness = take_mod.identity(actor, token, registry_path)
    gh_kwargs = dict(gh_kwargs, auth='ok', token_id=token_id)
    workspace, common_dir = take_mod.check_workspace(workspace)
    try:
        repo = reprise_gh.repo_slug(repo or take_mod.repo_from_workspace(workspace, remote) or '')
    except reprise_gh.GhError:
        raise take_mod.WorkspaceRefused() from None
    own_store = store is None
    store = store or work.WorkStore()
    path = '/repos/%s/issues' % repo
    try:
        with work.operation_lock(common_dir):
            replay = _replay(store, actor, repo, message, idempotency_key, now, number=number)
            if replay is not None:
                _audit(gh_kwargs, actor, path, 'ok', save='replay', commit=(replay or {}).get('commit'))
                return replay
            row = active_issue(store, actor, repo, number=number)  # relue sous le verrou (head_sha a jour)
            path = '/repos/%s/issues/%d' % (repo, row['number'])
            if require_verify:
                _require_verify_before_save(store, actor, idempotency_key, workspace, row, verify_state)
            return _save(store, actor, harness, token_id, repo, row, workspace, message, idempotency_key,
                         remote, perimeter, now, path, gh_kwargs)
    except work.WorkError as exc:
        _audit(gh_kwargs, actor, path, 'refused', error=_detail(exc), refusal=type(exc).__name__)
        raise
    finally:
        if own_store:
            store.close()


def _replay(store, actor, repo, message, idempotency_key, now, number=None):
    """Rejeu d'une cle explicite deja reussie avant active_issue (#774), comme finish._replay."""
    if idempotency_key is None:
        return None
    key = '%s:%s' % (OP, hashlib.sha256(idempotency_key.encode('utf-8')).hexdigest())
    recorded = store.op(actor, key)
    if not recorded or recorded['op'] != OP or recorded['state'] != 'succeeded':
        return None
    target = recorded['number'] if number is None else number
    arg_repo = (recorded['repo'] if isinstance(recorded['repo'], str)
                and recorded['repo'].lower() == repo.lower() else repo)
    again = store.begin_op(actor, key, OP, {'repo': arg_repo, 'number': target, 'message': message},
                           recorded['repo'], target, now=now)
    return again['result']


def _require_verify_before_save(store, actor, idempotency_key, workspace, row, verify_state):
    if idempotency_key is not None:
        recorded = store.op(actor, '%s:%s' % (OP, hashlib.sha256(idempotency_key.encode('utf-8')).hexdigest()))
        if recorded and recorded['state'] == 'succeeded':
            return  # rejeu : le resultat enregistre est rendu par _save
    check_verified(_check_worktree(workspace, row), verify_state)


def _save(store, actor, harness, token_id, repo, row, workspace, message, idempotency_key, remote,
          perimeter, now, path, gh_kwargs):
    number = row['number']
    store_repo = row['repo']
    if idempotency_key is None:
        key = '%s:auto:%s' % (OP, uuid.uuid4().hex)
    else:
        key = '%s:%s' % (OP, hashlib.sha256(idempotency_key.encode('utf-8')).hexdigest())
    recorded = store.begin_op(actor, key, OP, {'repo': repo, 'number': number, 'message': message},
                              store_repo, number, now=now)
    if recorded['status'] == 'succeeded':
        _audit(gh_kwargs, actor, path, 'ok', save='replay', commit=(recorded['result'] or {}).get('commit'))
        return recorded['result']
    if recorded['status'] == 'failed':
        raise KeyFailed()
    auth = None
    try:
        if row['state'] == work.TAKEN:
            row = store.advance(store_repo, number, actor, work.SAVE_PENDING, now=now)
        worktree = _check_worktree(workspace, row)
        auth = _GitAuth(remote_url(worktree, remote), gh_kwargs.get('token_provider'))
        result, head = _commit_and_push(worktree, row, message, actor, harness, token_id, repo, remote, perimeter,
                                  auth, gh_kwargs)
    except work.WorkError as exc:
        _abort(store, actor, key, store_repo, number, now, exc)
        raise
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        _audit(gh_kwargs, actor, path, 'error', error=_detail(exc), step='git')
        _abort(store, actor, key, store_repo, number, now, SaveGitFailed())
        raise SaveGitFailed() from None
    finally:
        if auth is not None:
            auth.close()
    store.advance(store_repo, number, actor, work.TAKEN, now=now, head_sha=head)
    store.finish_op(actor, key, 'succeeded', result, now=now)
    _audit(gh_kwargs, actor, path, 'ok', save=result['status'], commit=result['commit'],
           pushed=result['pushed'], files=len(result['files']), auth_transport=auth.mode)
    return result


def _abort(store, actor, key, repo, number, now, exc):
    try:
        current = store.issue(repo, number)
        if current and current['state'] == work.SAVE_PENDING and current['actor'] == actor:
            store.fail(repo, number, actor, now=now)
    finally:
        recorded = store.op(actor, key)
        if isinstance(exc, _TRANSIENT) and recorded and recorded['state'] == 'unknown':
            return  # deja 'unknown' : rejouable, rien a reecrire
        store.finish_op(actor, key, 'unknown' if isinstance(exc, _TRANSIENT) else 'failed',
                        {'refusal': type(exc).__name__}, now=now)


def _check_worktree(workspace, row):
    try:
        expected = take_mod.worktree_path(workspace, row['number'])
    except work.WorkError:
        raise WorktreeMissing() from None
    if row.get('worktree') != expected or not os.path.isdir(expected) or os.path.islink(expected):
        raise WorktreeMissing()
    pin(expected)  # WorktreeTampered (WorkError) avant toute commande git dans le worktree
    code, out, _ = _run(expected, ('symbolic-ref', '-q', 'HEAD'))
    if code != 0 or out.strip() != 'refs/heads/%s' % row['branch']:
        raise WorktreeMissing()
    if os.path.realpath(_git(expected, 'rev-parse', '--show-toplevel')) != expected:
        raise WorktreeMissing()
    return expected


def _check_local_commits(worktree, known, head, actor):
    """Commits de known..HEAD : seuls ceux de Reprise (trailer Reprise-Actor de l'acteur, message
    sans secret) sont acceptes, c.-a-d. un commit Reprise non pousse apres crash ou echec reseau.
    Un git commit manuel du harness est refuse ; mettre la branche a jour depuis la base
    (merge/rebase de dev) releve de l'operateur."""
    if head == known:
        return
    log = _git_raw(worktree, 'log', '--format=%H%x00%B%x00', '%s..%s' % (known, head)).split('\0')
    trailer = 'Reprise-Actor: %s' % actor
    for i in range(0, len(log) - 1, 2):
        sha, body = log[i].strip(), log[i + 1]
        if trailer not in body.splitlines() or scan_line(body):
            exc = BranchMoved()
            exc.detail = 'local commit %s without Reprise trailer or with secret' % sha[:12]
            raise exc


def _commit_and_push(worktree, row, message, actor, harness, token_id, repo, remote, perimeter, auth,
                     gh_kwargs):
    branch = row['branch']
    remote_sha = fetch_branch(worktree, remote, branch, auth)
    head = _rev(worktree, 'HEAD')
    known = row['head_sha'] or remote_sha
    if not known or not _rev(worktree, known):
        raise BranchMoved()
    if remote_sha != known and not (remote_sha and remote_sha == head and _is_ancestor(worktree, known, head)):
        raise BranchMoved()
    if not _is_ancestor(worktree, known, head):
        raise BranchMoved()
    _check_local_commits(worktree, known, head, actor)
    expected = check_tree(worktree, known, [stored_perimeter(row), perimeter])
    if not expected and head == known:
        return {'commit': None, 'pushed': False, 'files': [], 'status': STATUS_NOTHING,
                'message': NOTHING_MESSAGE}, known
    _git(worktree, 'add', '-A', '--', '.')
    try:
        warnings = []
        files = check_index(worktree, known, expected, secrets=[auth.env.get(TOKEN_ENV)], warnings=warnings)
        token = auth.env.get(TOKEN_ENV)
        if scan_line(message) or (isinstance(token, str) and len(token) >= 8 and token in message):
            raise SecretRefused('message de commit')
    except work.WorkError:
        _run(worktree, ('reset', '-q'))
        raise
    if _run(worktree, ('diff', '--cached', '--quiet', 'HEAD'))[0] != 0:
        trailers = ('Reprise-Actor: %s\nReprise-Harness: %s\nReprise-Token-Id: %s\nReprise-Issue: %s#%d\n'
                    % (actor, harness, token_id, repo, row['number']))
        _git(worktree, 'commit', '-q', '-F', '-', input_text='%s\n\n%s' % (message, trailers))
        head = _rev(worktree, 'HEAD')
    if remote_sha != head:
        push_branch(worktree, remote, branch, head, auth)
    result = {'commit': head, 'pushed': True, 'files': files, 'status': STATUS_SAVED}
    if warnings:   # #335 etage 2 : avertissement non bloquant, chemin et ligne seulement (jamais la valeur)
        result['warnings'] = [{'path': p, 'line': n, 'kind': k} for p, n, k in warnings[:WARNINGS_MAX]]
        if len(warnings) > WARNINGS_MAX:
            result['warnings_truncated'] = len(warnings) - WARNINGS_MAX
    return result, head
