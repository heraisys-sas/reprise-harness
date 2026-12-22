"""Verification des patchs rendus par un expert sans acces au depot (#303).

Verdict seul, jamais d'application : le diff extrait de la reponse passe par
`git apply --check --cached` contre un index temporaire charge a la baseline
(copie propre hors du workspace : ni fichier de travail, ni index du depot,
ni worktree enregistre). Git passe par reprise_issue_take.run_git, avec
fsmonitor et hooks desactives et sans configuration systeme.
"""
import os
import re
import tempfile

MAX_PATCH_CHARS = 1_000_000
_START = re.compile(r'^(?:diff --git |--- (?:a/|/dev/null))', re.M)
_FENCE = re.compile(r'^```[ \t]*(?:diff|patch|udiff)?[ \t]*\n(.*?)^```', re.M | re.S)
_FILE_HEADER = re.compile(r'^FICHIER[ \t]*:[ \t]*(\S[^\n]*?)[ \t]*$')
_SEARCH_HEADER = re.compile(r'^CHERCHER[^\n]*:[ \t]*$')
_REPLACE_HEADER = re.compile(r'^REMPLACER[ \t]+PAR[ \t]*:[ \t]*$')
_MALFORMED = ('no valid patches in input', 'corrupt patch', 'patch fragment without header',
              'unrecognized input', 'patch with only garbage')


def response_text(value, depth=0):
    """Texte d'une reponse (chaine, ou chaines d'un dict/liste de resultat), borne."""
    if isinstance(value, str):
        return value[:MAX_PATCH_CHARS + 1]  # + 1 : le depassement reste detectable dans check()
    if depth > 3:
        return ''
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        return '\n'.join(filter(None, (response_text(item, depth + 1) for item in value)))[:MAX_PATCH_CHARS + 1]
    return ''


def extract_diff(text):
    """Diff unifie d'une reponse (bloc ```diff ou texte a partir de l'en-tete) ; None sans en-tete."""
    if not isinstance(text, str) or not _START.search(text):
        return None
    for block in _FENCE.findall(text):
        if _START.search(block):
            return block
    return text[_START.search(text).start():]


def _git(root, args, env=None, input_text=None):
    import reprise_issue_take as take  # import tardif : module lourd (gh, perimetre)
    return take.run_git(root, take.GIT_SAFE + tuple(args),
                        env=dict(env or {}, GIT_CONFIG_NOSYSTEM='1', GIT_OPTIONAL_LOCKS='0'),
                        input_text=input_text)


def head(root):
    """SHA de HEAD du projet (baseline d'admission) ; None hors depot git ou en cas d'echec."""
    try:
        code, out, _ = _git(str(root), ('rev-parse', '--verify', '--quiet', 'HEAD^{commit}'))
    except Exception:
        return None
    sha = out.strip()
    return sha if code == 0 and re.fullmatch(r'[0-9a-f]{40,64}', sha) else None


def extract_replacements(text):
    """Blocs FICHIER / CHERCHER / REMPLACER PAR (contrat Meta AI), analysés ligne par ligne."""
    if not isinstance(text, str) or 'FICHIER' not in text or 'REMPLACER' not in text:
        return []
    blocks, current_file, state, search_lines = [], None, None, []
    for line in text.splitlines():
        file_match = _FILE_HEADER.match(line)
        if file_match:
            if state == 'search':
                blocks.append((None, 'incomplete search/replace block'))
            current_file = file_match.group(1).strip().strip('`')
            state, search_lines = 'file', []
            continue
        if _SEARCH_HEADER.match(line):
            if state == 'search' or not current_file:
                blocks.append((None, 'search block missing file or replacement'))
                state, search_lines = None, []
            else:
                state, search_lines = 'search', []
            continue
        if _REPLACE_HEADER.match(line):
            if state != 'search' or not search_lines or not current_file:
                blocks.append((None, 'invalid replacement header'))
            else:
                blocks.append((current_file, '\n'.join(search_lines)))
            state, search_lines = 'replace', []
            continue
        if state == 'search':
            search_lines.append(line)
    if state == 'search':
        blocks.append((None, 'incomplete search/replace block'))
    return blocks


def _count_whole_lines(content, search):
    hay, needle = content.splitlines(), search.splitlines()
    if not needle or len(needle) > len(hay):
        return 0
    return sum(1 for i in range(len(hay) - len(needle) + 1) if hay[i:i + len(needle)] == needle)


def _safe_relpath(path):
    return (bool(path) and '\0' not in path and '\\' not in path
            and not path.startswith(('/', '~')) and not re.match(r'[A-Za-z]:', path)
            and '..' not in path.split('/'))


def _check_replacements(root, blocks, baseline, verdict):
    try:
        code, out, _ = _git(str(root), ('rev-parse', '--show-toplevel'))
        top = out.strip()
        commit = baseline or head(root)
        if code != 0 or not top or not commit:
            return dict(verdict, patch_check='unavailable', error='project is not a git repository')
        verdict['baseline'] = commit
        for relpath, search in blocks:
            if relpath is None:
                return dict(verdict, patch_check='not_a_patch', error=search)
            if not _safe_relpath(relpath):
                return dict(verdict, patch_check='not_a_patch', error='unsafe file path')
            code, content, _ = _git(top, ('show', commit + ':' + relpath))
            if code != 0:
                return dict(verdict, patch_check='conflicts', error='file not found at baseline: ' + relpath)
            count = _count_whole_lines(content, search)
            if count != 1:
                return dict(verdict, patch_check='conflicts',
                            error='search block matched %d times in %s' % (count, relpath))
    except Exception as exc:
        return dict(verdict, patch_check='unavailable', error=type(exc).__name__)
    return dict(verdict, patch_check='applies', format='search_replace', blocks=len(blocks))


def check(root, text, baseline=None):
    """{'patch_check': applies|conflicts|not_a_patch|unavailable, 'baseline', 'applied': False, 'error'?}
    ou None si la reponse ne contient ni diff unifie ni bloc FICHIER/CHERCHER/REMPLACER PAR."""
    diff = extract_diff(text)
    verdict = {'baseline': baseline, 'baseline_source': 'admission' if baseline else 'head_at_check',
               'applied': False}
    if diff is None:
        blocks = extract_replacements(text)
        if not blocks:
            return None
        if len(text) > MAX_PATCH_CHARS:
            return dict(verdict, patch_check='unavailable', error='patch exceeds size limit')
        return _check_replacements(root, blocks, baseline, verdict)
    if len(text) > MAX_PATCH_CHARS or len(diff) > MAX_PATCH_CHARS:  # reponse tronquee : patch partiel
        return dict(verdict, patch_check='unavailable', error='patch exceeds size limit')
    if not diff.endswith('\n'):
        diff += '\n'
    try:
        code, out, _ = _git(str(root), ('rev-parse', '--show-toplevel'))
        top = out.strip()
        commit = baseline or head(root)
        if code != 0 or not top or not commit:
            return dict(verdict, patch_check='unavailable', error='project is not a git repository')
        verdict['baseline'] = commit
        with tempfile.TemporaryDirectory(prefix='reprise-patch-check-') as scratch:
            env = {'GIT_INDEX_FILE': os.path.join(scratch, 'index')}
            code, _, _ = _git(top, ('read-tree', commit + '^{tree}'), env=env)
            if code != 0:
                return dict(verdict, patch_check='unavailable', error='baseline not found in repository')
            code, _, err = _git(top, ('apply', '--check', '--cached', '-'), env=env, input_text=diff)
    except Exception as exc:  # WorktreeTampered, TimeoutExpired, git absent : verdict, pas de crash
        return dict(verdict, patch_check='unavailable', error=type(exc).__name__)
    if code == 0:
        return dict(verdict, patch_check='applies')
    message = ' '.join((err or '').split())[:300]
    status = 'not_a_patch' if any(mark in message.lower() for mark in _MALFORMED) else 'conflicts'
    return dict(verdict, patch_check=status, error=message)
