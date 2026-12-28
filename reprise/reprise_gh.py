"""Service gh Reprise : acces GitHub centralise et audite pour les harness (#270).

Directive operateur (26 novembre 2026) : soit centraliser tout, soit delivrer un
service « gh » a tous les harness dans leur workspace. Les deux se combinent :

- coeur central : ce module. Un seul point d'authentification GitHub (token
  resolu via `git credential fill`, jamais logge), une politique v2 par
  operation (gh-policy.json, ecrite par l'operateur seulement) et un journal
  d'audit JSONL commun (horodatage, acteur, operation, decision, statut HTTP —
  sans token, ni secret d'acteur, ni corps de requete).
- livraison aux harness : le pont MCP stdio `reprise_gh_mcp.py`, lance par
  l'integration avec `--actor` et `--token-file` (jeton d'acteur emis par
  `reprise gh actors issue`, registre reprise_gh_actors). Sans jeton valide,
  le pont reste en lecture seule, meme avec `--allow-write`.
- CLI operateur : sans `--token-file`, la CLI agit en acteur reserve
  `operator` ; une ecriture `operator` exige un terminal (frein contre l'usage
  involontaire, pas une frontiere). Avec `--token-file`, l'acteur vient du
  registre et un `--actor` contradictoire est refuse.

Le jeton d'acteur sert a l'attribution, a la revocation et a la politique par
acteur ; ce n'est pas une frontiere de securite : tous les agents tournent sous
le meme compte Unix et peuvent lire jetons, registre et politique.

Politique v2 : regles par operation (`read`, `issue.comment`, `issue.create`,
`issue.claim`, `issue.label`, `issue.branch` (#299 L2), `pull.review`,
`pull.merge`, `api.raw`), filtre `actors` facultatif, veto
nominatif `deny_actors`, priorite deny > review_required > allow ; operation
inconnue ou `default` absent = deny. Une politique v1 (`write_actors`) est
traduite en memoire en v2 par defaut, sans reecriture du fichier ; write_actors
est ignore (avertissement unique). `init` est retire : la politique s'ecrit
directement par l'operateur.

Usage CLI :
    reprise gh api GET /repos/OWNER/REPO/issues/270
    reprise gh comment 270 --repo OWNER/REPO --body-file commentaire.md
    reprise gh actors issue --actor autoclaw --harness autoclaw --out /chemin/prive/jeton
    reprise gh actors revoke --actor autoclaw
    reprise gh actors list

Convention du depot : compatible Python 3.9 (pas de PEP 604), zero dependance.
"""

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import urllib.parse

import reprise_gh_actors
import filesystem_guards
import secret_patterns
import stat

DEFAULT_STATE_DIR = os.path.join(
    os.path.expanduser('~'), 'Library', 'Application Support', 'Reprise'
)
DEFAULT_POLICY_PATH = os.path.join(DEFAULT_STATE_DIR, 'gh-policy.json')
DEFAULT_AUDIT_PATH = os.path.join(DEFAULT_STATE_DIR, 'gh-audit.jsonl')
DEFAULT_HOST = 'api.github.com'
CREDENTIAL_HOST = 'github.com'
READ_METHODS = ('GET', 'HEAD')
WRITE_METHODS = ('POST', 'PUT', 'PATCH', 'DELETE')
USER_AGENT = 'reprise-gh'
API_VERSION = '2022-11-28'
MAX_RESPONSE_BYTES = 32 * 1024 * 1024


class GhError(Exception):
    """Erreur attendue du service (politique, credentials, HTTP explicite).

    status : code HTTP quand l'erreur vient d'une reponse GitHub (sinon None).
    """

    def __init__(self, message='', status=None):
        Exception.__init__(self, message)
        self.status = status


def resolve_token(host=CREDENTIAL_HOST, runner=None):
    """Resout le token GitHub via `git credential fill` (jamais logge)."""
    fill_runner = runner or _run_credential_fill
    out = fill_runner(host)
    for line in out.splitlines():
        if line.startswith('password='):
            password = line[len('password='):].strip()
            if password:
                return password
    raise GhError(
        'Aucun token GitHub dans le trousseau (git credential fill sans '
        'password) — enregistrer les identifiants une fois, par exemple avec '
        'un push manuel du depot.'
    )


def _run_credential_fill(host):
    try:
        proc = subprocess.run(
            ['git', 'credential', 'fill'],
            input='protocol=https\nhost=%s\n' % host,
            capture_output=True,
            text=True,
            timeout=30,
            # Jamais de prompt interactif : sans identifiant enregistre, echec net.
            env=dict(os.environ, GIT_TERMINAL_PROMPT='0'),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GhError('git credential fill indisponible : %s' % exc)
    if proc.returncode != 0:
        raise GhError('git credential fill a echoue (code %s)' % proc.returncode)
    return proc.stdout


OPERATOR = reprise_gh_actors.OPERATOR
OPERATIONS = ('read', 'issue.comment', 'issue.create', 'issue.close', 'issue.claim', 'issue.label', 'issue.branch',
              'pull.create', 'pull.review', 'pull.merge', 'ci.sweep', 'ci.rerun_failed', 'api.raw')
CLOSE_REASONS = ('completed', 'not_planned')
DECISIONS = ('allow', 'review_required', 'deny')
_OP_PATTERNS = set(OPERATIONS) | {'issue.*', 'pull.*', 'ci.*', 'api.*', '*'}
_RULE_KEYS = {'id', 'op', 'decision', 'actors', 'review', 'bases'}
# Regle de fusion (#270 lot 3) : revues croisees par harness distincts.
DEFAULT_REVIEW = {'min_reviewers': 1, 'min_reviewers_unknown_author': 2, 'distinct_from_author': True}
# Branches cibles admises par pull.merge (#309) : `main` reste a l'operateur (contournement trace).
DEFAULT_MERGE_BASES = ('dev',)
_POLICY_KEYS = {'version', 'enabled', 'default', 'deny_actors', 'rules'}
DEFAULT_RULES = (
    {'id': 'default-read', 'op': 'read', 'decision': 'allow'},
    {'id': 'default-issue', 'op': 'issue.*', 'decision': 'allow'},
    {'id': 'default-pull-review', 'op': 'pull.review', 'decision': 'allow'},
    {'id': 'default-pull-create', 'op': 'pull.create', 'decision': 'allow'},
    {'id': 'default-pull-merge', 'op': 'pull.merge', 'decision': 'review_required',
     'review': dict(DEFAULT_REVIEW), 'bases': list(DEFAULT_MERGE_BASES)},
    {'id': 'default-ci-sweep', 'op': 'ci.sweep', 'decision': 'allow'},
    # #764 (decision operateur 27/12) : relance des jobs en echec, bornee par reprise_gh_pulls.
    {'id': 'default-ci-rerun-failed', 'op': 'ci.rerun_failed', 'decision': 'allow'},
    {'id': 'default-api-raw', 'op': 'api.raw', 'decision': 'allow', 'actors': [OPERATOR]},
)
_V1_WARNED = []
REVIEW_GRANTS = ('review_satisfied', 'operator_override')


def default_policy():
    """Politique v2 par defaut (fichier absent) : lecture pour tous, issue.* et
    pull.review allow, pull.merge review_required, api.raw pour operator seul."""
    return {'version': 2, 'enabled': True, 'default': 'deny', 'deny_actors': [],
            'rules': [json.loads(json.dumps(rule)) for rule in DEFAULT_RULES]}


def _from_v1(policy):
    """v1 -> v2 en memoire ; le fichier n'est jamais reecrit."""
    if 'write_actors' in policy and not _V1_WARNED:
        _V1_WARNED.append(True)
        sys.stderr.write('reprise gh : politique v1 detectee, write_actors ignore ; '
                         'ecrire gh-policy.json au format v2 (voir HARNESS-INTEGRATION.md).\n')
    enabled = policy.get('enabled', True)
    if not isinstance(enabled, bool):
        # "false" (chaine) ne doit jamais valoir vrai : booleen exige, comme en v2.
        raise GhError('Politique invalide : enabled booleen attendu')
    migrated = default_policy()
    migrated['enabled'] = enabled
    return migrated


def _names(value, label):
    if not isinstance(value, list) or not all(isinstance(x, str) and x for x in value):
        raise GhError('Politique invalide : %s doit etre une liste de noms' % label)
    return list(value)


def _review(value, index):
    if not isinstance(value, dict) or set(value) - set(DEFAULT_REVIEW):
        raise GhError('Politique invalide : regle %d, review %s attendu' % (index, sorted(DEFAULT_REVIEW)))
    review = dict(DEFAULT_REVIEW)
    for key, item in value.items():
        valid = (isinstance(item, bool) if key == 'distinct_from_author'
                 else type(item) is int and 1 <= item <= 10)
        if not valid:
            raise GhError('Politique invalide : regle %d, review.%s' % (index, key))
        review[key] = item
    return review


def review_params(policy, rule_id):
    """Parametres de revue de la regle pull.merge retenue (defauts sinon)."""
    for rule in policy.get('rules', []):
        if rule_id is not None and rule.get('id') == rule_id and 'review' in rule:
            return dict(rule['review'])
    return dict(DEFAULT_REVIEW)


def merge_bases(policy, rule_id):
    """Branches cibles admises par la regle pull.merge retenue (#309 ; defaut DEFAULT_MERGE_BASES)."""
    for rule in policy.get('rules', []):
        if rule_id is not None and rule.get('id') == rule_id and 'bases' in rule:
            return list(rule['bases'])
    return list(DEFAULT_MERGE_BASES)


def validate_policy(policy):
    """Politique v2 normalisee ; GhError si la structure est invalide (fail-closed)."""
    if not isinstance(policy, dict):
        raise GhError('Politique invalide : objet JSON attendu')
    if policy.get('version', 1) == 1:
        # v1 = {enabled, write_actors} seulement : un v2 sans `version` est refuse,
        # jamais remplace silencieusement par les defauts (veto perdu).
        if set(policy) - {'version', 'enabled', 'write_actors'}:
            raise GhError('Politique invalide : "version": 2 requis pour rules/deny_actors/default')
        return _from_v1(policy)
    if policy.get('version') != 2 or set(policy) - _POLICY_KEYS:
        raise GhError('Politique invalide : version 2 et cles %s attendues' % sorted(_POLICY_KEYS))
    if not isinstance(policy.get('enabled', True), bool):
        raise GhError('Politique invalide : enabled booleen attendu')
    rules = policy.get('rules', [])
    if not isinstance(rules, list):
        raise GhError('Politique invalide : rules doit etre une liste')
    normalized = []
    for index, rule in enumerate(rules):
        if (not isinstance(rule, dict) or set(rule) - _RULE_KEYS
                or rule.get('op') not in _OP_PATTERNS or rule.get('decision') not in DECISIONS):
            raise GhError('Politique invalide : regle %d (op, decision, actors, id)' % index)
        entry = {'id': str(rule.get('id') or 'rule-%d' % index), 'op': rule['op'],
                 'decision': rule['decision']}
        if 'actors' in rule:
            entry['actors'] = _names(rule['actors'], 'actors')
        if 'review' in rule:
            entry['review'] = _review(rule['review'], index)
        if 'bases' in rule:
            entry['bases'] = _names(rule['bases'], 'bases')
        normalized.append(entry)
    return {'version': 2, 'enabled': policy.get('enabled', True),
            'default': policy.get('default'),
            'deny_actors': _names(policy.get('deny_actors', []), 'deny_actors'),
            'rules': normalized}


def load_policy(path=None, registry_path=None):
    del registry_path  # signature conservee ; defaut operationnel (decision operateur 20/12)
    path = path or DEFAULT_POLICY_PATH
    if not os.path.lexists(path):
        return default_policy()
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    except OSError:
        raise GhError('Politique illisible (%s) : refus de tout appel' % path) from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or (info.st_mode & 0o022):
            os.close(fd)
            raise GhError('Politique invalide (%s) : fichier regulier proprietaire non modifiable par tiers requis' % path)
        with os.fdopen(fd, 'r', encoding='utf-8') as handle:
            policy = json.load(handle)
    except (OSError, ValueError):
        raise GhError('Politique illisible (%s) : refus de tout appel' % path) from None
    return validate_policy(policy)


def save_policy(policy, path=None):
    """Ecriture de politique pour l'operateur et les tests ; aucune CLI ne l'appelle."""
    path = path or DEFAULT_POLICY_PATH
    os.makedirs(os.path.dirname(path) or '.', mode=0o700, exist_ok=True)
    data = (json.dumps(policy, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    filesystem_guards.atomic_write_0600(path, data)


def _op_matches(pattern, op):
    return pattern == op or pattern == '*' or (pattern.endswith('.*') and op.startswith(pattern[:-1]))


# #438 (decision operateur 11/12) : presence confirmee par LocalAuthentication pour le sha256
# de l'ecriture = equivalent du terminal ; tout le reste (no_tty, inconnu) reste refuse.
OPERATOR_PRESENT = ('tty', 'presence')


def decide(policy, actor, op, repo, auth):
    """(decision, reason, rule_id) ; decision ∈ allow | review_required | deny.

    auth : pour un acteur a jeton, ok | missing | invalid | revoked ; pour
    `operator` (CLI), tty | presence | no_tty (presence : Touch ID / mot de passe
    confirme pour cette ecriture precise, #438). `repo` est reserve (pas de restriction par
    depot dans ce lot). Toute ecriture d'un acteur sans jeton valide est refusee.
    """
    if not policy.get('enabled', False):
        return 'deny', 'disabled', None
    if op not in OPERATIONS:
        return 'deny', 'unknown_op', None
    actor = (actor or '').strip()
    if not actor:
        return 'deny', 'actor_required', None
    if actor in policy.get('deny_actors', []):
        return 'deny', 'deny_actor', 'deny_actors'
    if op != 'read':
        if actor == OPERATOR and auth not in OPERATOR_PRESENT:
            return 'deny', 'operator_requires_tty', None
        if actor != OPERATOR and auth != 'ok':
            return 'deny', 'auth_%s' % (auth or 'missing'), None
    matched = {}
    for rule in policy.get('rules', []):
        if _op_matches(rule['op'], op) and ('actors' not in rule or actor in rule['actors']):
            matched.setdefault(rule['decision'], rule['id'])
    for decision in DECISIONS[::-1]:
        if decision in matched:
            return decision, 'rule', matched[decision]
    default = policy.get('default')
    if default in DECISIONS:
        return default, 'default', None
    return 'deny', 'no_default', None


_PATH_RE = re.compile(r'^/[A-Za-z0-9._~!$&\'()*+,;=:@%/?-]*$')
_REPO_RE = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')


def api_url(host, path):
    """URL de l'API ; refuse tout chemin qui ferait sortir de `host` (#291).

    Sans cette porte, `.evil.example/x` donnait https://api.github.com.evil.example/x
    et le jeton partait vers un hôte tiers.
    """
    if not isinstance(path, str) or not _PATH_RE.match(path) or path.startswith('//'):
        raise GhError('Chemin API invalide : chemin absolu « /… » sur %s attendu' % host)
    url = 'https://%s%s' % (host, path)
    parts = urllib.parse.urlsplit(url)
    if (parts.scheme != 'https' or parts.hostname != host or parts.username is not None
            or parts.password is not None or parts.port is not None):
        raise GhError('Chemin API invalide : hôte résolu différent de %s' % host)
    return url


def repo_slug(repo):
    if not isinstance(repo, str) or not _REPO_RE.match(repo) or '..' in repo:
        raise GhError('Dépôt invalide : OWNER/REPO attendu')
    return repo


def audit(audit_path, actor, method, path, status, error=None, extra=None):
    entry = {
        'ts': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'actor': actor,
        'method': method,
        'path': path,
        'status': status,
    }
    if error:
        entry['error'] = secret_patterns.redact(error)[:200]
    if extra:
        # Les champs du coeur (acteur, statut...) priment sur les extras.
        entry.update({k: v for k, v in extra.items() if k not in entry})
    os.makedirs(os.path.dirname(audit_path) or '.', mode=0o700, exist_ok=True)
    fd = os.open(audit_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'a', encoding='utf-8') as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + '\n')


# Fusion par l'API brute : refusee, la regle de revue passe par `reprise gh merge` (revue #270).
_MERGE_PATH_RE = re.compile(r'^/repos/[^/]+/[^/]+/pulls/\d+/merge/?(\?.*)?$', re.IGNORECASE)
# Autres voies d'integration de code (contre-revue #270) : refusees en ecriture api.raw.
_MERGE_LIKE_RE = re.compile(r'^/(graphql|repos/[^/]+/[^/]+/(merges|git/refs))(/|\?|$)', re.IGNORECASE)
_GRAPHQL_PATH_RE = re.compile(r'^/+graphql(/|\?|$)', re.IGNORECASE)

# Liste blanche GraphQL (#299 L2) : seuls ces documents, construits ici, passent
# /graphql, et seulement sous l'operation issue.branch. Aucun texte d'appelant.
# Schema verifie le 29/11/2026 sur docs.github.com/en/graphql/reference/issues :
# createLinkedBranch(input: CreateLinkedBranchInput!) ; CreateLinkedBranchInput =
# {issueId: ID!, oid: GitObjectID!, name: String, repositoryId: ID, clientMutationId} ;
# retour linkedBranch {id, ref} ; Issue.linkedBranches : LinkedBranchConnection!.
GRAPHQL_CREATE_LINKED_BRANCH = (
    'mutation($issueId: ID!, $oid: GitObjectID!, $name: String!) {'
    ' createLinkedBranch(input: {issueId: $issueId, oid: $oid, name: $name})'
    ' { linkedBranch { id ref { name } } } }'
)
GRAPHQL_LINKED_BRANCHES = (
    'query($issueId: ID!) { node(id: $issueId) { ... on Issue {'
    ' linkedBranches(first: 50) { nodes { id ref { name } } } } } }'
)
GRAPHQL_DOCUMENTS = (GRAPHQL_CREATE_LINKED_BRANCH, GRAPHQL_LINKED_BRANCHES)
GRAPHQL_OP = 'issue.branch'


def _graphql_refusal(op, method, path, body):
    """Motif de refus d'un appel /graphql, ou None s'il est dans la liste blanche."""
    if not isinstance(path, str) or not _GRAPHQL_PATH_RE.match(path):
        return None
    if method in READ_METHODS and op != 'api.raw':
        return 'graphql_not_allowlisted'
    if op == 'api.raw':
        return None  # porte historique _MERGE_LIKE_RE (merge_via_api_raw), inchangee
    if (op != GRAPHQL_OP or path != '/graphql' or not isinstance(body, dict)
            or set(body) - {'query', 'variables'}
            or not any(body.get('query') is doc or body.get('query') == doc for doc in GRAPHQL_DOCUMENTS)
            or not isinstance(body.get('variables', {}), dict)):
        return 'graphql_not_allowlisted'
    return None


# Liaison operation -> (methode, chemin) des ecritures (#306) : table fermee.
# Une ecriture declaree sous une operation ne peut viser que les chemins de
# cette operation ; operation d'ecriture absente de la table = refus.
# {repo} = OWNER/REPO (segments sans '/', '%' ni '..', verifies par repo_slug).
_SEG = r'[A-Za-z0-9_.-]+'
_REPO_GROUP = r'(?P<repo>%s/%s)' % (_SEG, _SEG)
_ISSUE_ITEM = re.compile(r'^/repos/%s/issues/[1-9]\d*$' % _REPO_GROUP)
_ISSUE_COMMENTS = re.compile(r'^/repos/%s/issues/[1-9]\d*/comments$' % _REPO_GROUP)
OP_PATHS = {
    'issue.comment': (('POST', _ISSUE_COMMENTS),),
    'issue.create': (('POST', re.compile(r'^/repos/%s/issues$' % _REPO_GROUP)),),
    'issue.close': (('PATCH', _ISSUE_ITEM),),
    'pull.create': (('POST', re.compile(r'^/repos/%s/pulls$' % _REPO_GROUP)),),
    # La revue Reprise est un commentaire balise sur la PR (reprise_gh_pulls.review).
    'pull.review': (('POST', _ISSUE_COMMENTS),),
    # Fusion, puis note de contournement operateur sur la PR.
    'pull.merge': (('PUT', re.compile(r'^/repos/%s/pulls/[1-9]\d*/merge$' % _REPO_GROUP)),
                   ('POST', _ISSUE_COMMENTS)),
    # ci.sweep ne fait aucun appel REST sous son nom (decide seul ; l'issue
    # CI passe par issue.create) : aucun chemin autorise.
    'ci.sweep': (),
    # #764 : jobs en echec d'un run seulement ; ni rerun complet ni workflow_dispatch.
    'ci.rerun_failed': (('POST', re.compile(r'^/repos/%s/actions/runs/[1-9]\d*/rerun-failed-jobs$'
                                            % _REPO_GROUP)),),
    # #299 L2 : labels agent:/work: d'une issue (ajout, retrait nominatif) ;
    # _label_refusal borne en plus le corps et les noms.
    'issue.label': (('POST', re.compile(r'^/repos/%s/issues/[1-9]\d*/labels$' % _REPO_GROUP)),
                    ('DELETE', re.compile(r'^/repos/%s/issues/[1-9]\d*/labels/(?:(?:agent|work):[A-Za-z0-9._-]+|(?:etape|phase):[a-z0-9][a-z0-9-]{0,39})$'
                                          % _REPO_GROUP))),
    # #299 L2 : /graphql seul (sans depot dans le chemin) ; _graphql_refusal
    # limite le corps aux documents GRAPHQL_DOCUMENTS.
    'issue.branch': (('POST', re.compile(r'^/graphql$')),),
    # issue.claim compose issue.label, issue.branch et issue.comment (decide +
    # audit CLAIM) : aucun appel REST sous son propre nom.
    'issue.claim': (),
}
# api.raw (operateur seul par politique) reste une voie generique, deja
# bornee par les refus de fusion ci-dessus : hors table, par conception.
_OP_PATHS_EXEMPT = ('read', 'api.raw')


def op_path_matches(op, method, path, repo=None):
    """(ok, reason) : (methode, chemin) correspond-il a l'operation d'ecriture ?"""
    if op in _OP_PATHS_EXEMPT:
        return True, None
    entries = OP_PATHS.get(op)
    if entries is None:
        return False, 'path_op_unmapped'
    if not isinstance(path, str):
        return False, 'path_op_mismatch'
    for allowed_method, pattern in entries:
        found = pattern.match(path) if method == allowed_method else None
        if not found:
            continue
        if 'repo' not in pattern.groupindex:
            return True, None  # /graphql : depot porte par les variables (liste blanche)
        slug = found.group('repo')
        try:
            repo_slug(slug)
        except GhError:
            return False, 'path_op_mismatch'
        if repo is not None and (not isinstance(repo, str) or slug.lower() != repo.lower()):
            return False, 'path_repo_mismatch'
        return True, None
    return False, 'path_op_mismatch'


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse toute redirection : le jeton ne suit jamais une 30x (logs, tarballs, assets)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, 'redirect_refused', headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect)
_STDLIB_URLOPEN = urllib.request.urlopen


def _urlopen(req, timeout):
    """Opener sans redirection ; si urlopen a ete remplace (tests), il est appele tel quel."""
    if urllib.request.urlopen is not _STDLIB_URLOPEN:
        return urllib.request.urlopen(req, timeout=timeout)
    return _OPENER.open(req, timeout=timeout)


def request(
    actor,
    method,
    path,
    body=None,
    token_provider=None,
    host=DEFAULT_HOST,
    policy_path=None,
    audit_path=None,
    timeout=30,
    audit_extra=None,
    op=None,
    auth=None,
    token_id=None,
    repo=None,
    review_grant=None,
    registry_path=None,
):
    """Appel REST GitHub audite. body = objet JSON ou None. Retour = (statut, donnees).

    op : operation de politique (defaut : `read` pour GET/HEAD, sinon `api.raw`).
    auth/token_id : etat du jeton d'acteur (voir decide) ; token_id seul est audite.
    audit_extra : champs ajoutes a chaque ligne d'audit (ex. {'channel': 'mcp'}).
    review_grant : `review_satisfied` ou `operator_override`, pose par
    reprise_gh_pulls apres evaluation de la regle de fusion ; leve seulement une
    decision review_required (jamais un deny).
    """
    method = method.upper()
    op = op or ('read' if method in READ_METHODS else 'api.raw')
    audit_path = audit_path or DEFAULT_AUDIT_PATH
    extra = dict(audit_extra or {})
    extra.update({'op': op, 'auth': auth, 'token_id': token_id})
    try:
        if op == 'read' and method not in READ_METHODS:
            extra.update({'decision': 'deny', 'reason': 'read_requires_get', 'rule': None})
            raise GhError('Operation read : GET ou HEAD uniquement')
        if method not in READ_METHODS and isinstance(path, str):
            raw_path = path.split('?', 1)[0]
            if '//' in raw_path or any(seg in ('.', '..') for seg in raw_path.split('/')):
                extra.update({'decision': 'deny', 'reason': 'encoded_path', 'rule': None})
                raise GhError('Chemin d\'ecriture encode ou relatif refuse')
        if op == 'api.raw' and isinstance(path, str) and (
                _MERGE_PATH_RE.match(path)
                or method not in READ_METHODS and ('%' in path or _MERGE_LIKE_RE.match(path))):
            extra.update({'decision': 'deny', 'reason': 'merge_via_api_raw', 'rule': None})
            raise GhError('Fusion par api.raw refusee : utiliser `reprise gh merge` (regle de revue)')
        if method not in READ_METHODS and op != 'api.raw' and isinstance(path, str) and '%' in path:
            extra.update({'decision': 'deny', 'reason': 'encoded_path', 'rule': None})
            raise GhError('Chemin d\'ecriture encode ou relatif refuse')
        label_reason = _label_refusal(op, path, body)
        if label_reason:
            extra.update({'decision': 'deny', 'reason': label_reason, 'rule': None})
            raise GhError('Labels refuses : seuls agent:*, work:*, etape:* et phase:* sur /issues/N/labels')
        close_reason = _close_issue_refusal(op, path, body)
        if close_reason:
            extra.update({'decision': 'deny', 'reason': close_reason, 'rule': None})
            raise GhError('Fermeture d\'issue refusee : seul state=closed (+ state_reason) est admis')
        if op == 'ci.rerun_failed' and body is not None:
            extra.update({'decision': 'deny', 'reason': 'rerun_body', 'rule': None})
            raise GhError('Relance CI refusee : aucun corps ni input admis')
        graphql_reason = _graphql_refusal(op, method, path, body)
        if graphql_reason:
            extra.update({'decision': 'deny', 'reason': graphql_reason, 'rule': None})
            raise GhError('GraphQL refuse : seule la liste blanche (createLinkedBranch) est admise')
        if op in OPERATIONS:
            bound, why = op_path_matches(op, method, path, repo)
            if not bound:
                extra.update({'decision': 'deny', 'reason': why, 'rule': None})
                raise GhError('Operation %s : %s %s hors des chemins de cette operation (%s)'
                              % (op, method, str(path)[:200], why))
        decision, reason, rule = decide(load_policy(policy_path, registry_path=registry_path), actor, op, repo, auth)
        extra.update({'decision': decision, 'reason': reason, 'rule': rule})
        if decision == 'review_required' and review_grant in REVIEW_GRANTS:
            decision, reason = 'allow', review_grant
            extra.update({'decision': decision, 'reason': reason})
        if decision == 'review_required':
            raise GhError("Operation %s : revue requise (reprise_gh_merge evalue la regle)" % op)
        if decision != 'allow':
            raise GhError("Operation %s refusee pour l'acteur « %s » (%s)" % (op, actor, reason))
        try:
            url = api_url(host, path)
        except GhError:
            extra.update({'decision': 'deny', 'reason': 'invalid_path'})
            raise
    except GhError as exc:
        extra.setdefault('decision', 'deny')
        extra.setdefault('reason', 'policy_unavailable')
        audit(audit_path, actor, method, str(path)[:200], 'refused', error=str(exc), extra=extra)
        raise
    provider = token_provider or resolve_token
    try:
        token = provider()
    except GhError as exc:
        # Autorise par la politique mais jamais envoye : le journal le dit.
        audit(audit_path, actor, method, path, 'unsent', error=str(exc), extra=extra)
        raise
    headers = {
        'Accept': 'application/vnd.github+json',
        'User-Agent': USER_AGENT,
        'X-GitHub-Api-Version': API_VERSION,
    }
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        headers['Content-Type'] = 'application/json; charset=utf-8'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    # Jamais recopie par un gestionnaire de redirection (en-tete non redirige).
    req.add_unredirected_header('Authorization', 'Bearer %s' % token)
    try:
        with _urlopen(req, timeout) as resp:
            status = resp.status
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                audit(audit_path, actor, method, path, status, error='response_too_large', extra=extra)
                raise GhError('Reponse GitHub trop volumineuse sur %s %s' % (method, path))
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:
            audit(audit_path, actor, method, path, exc.code, error='redirect_refused', extra=extra)
            hint = ' (depot renomme ? utiliser son nouveau nom)' if exc.code == 301 else ''
            raise GhError('Redirection HTTP %s refusee sur %s %s : le jeton ne suit aucune redirection%s'
                          % (exc.code, method, path, hint))
        try:
            detail = secret_patterns.redact((exc.read() or b'').decode('utf-8', 'replace'))[:200] if exc.fp else ''
        except (OSError, http.client.HTTPException):
            detail = ''
        audit(audit_path, actor, method, path, exc.code, error=detail, extra=extra)
        raise GhError('HTTP %s sur %s %s : %s' % (exc.code, method, path, detail), status=exc.code)
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        detail = str(getattr(exc, 'reason', None) or exc)
        audit(audit_path, actor, method, path, 0, error=detail, extra=extra)
        raise GhError('Reseau indisponible pour %s %s : %s' % (method, path, detail)) from None
    payload = None
    if raw:
        try:
            payload = json.loads(raw.decode('utf-8'))
        except ValueError:
            payload = raw.decode('utf-8', 'replace')
    audit(audit_path, actor, method, path, status, extra=extra)
    return status, payload


def comment(actor, issue_number, repo, body_text, **kwargs):
    """Poster un commentaire d'issue (operation issue.comment, tracee)."""
    repo = repo_slug(repo)
    path = '/repos/%s/issues/%d/comments' % (repo, int(issue_number))
    return request(actor, 'POST', path, {'body': body_text}, op='issue.comment', repo=repo, **kwargs)


def _close_issue_refusal(op, path, body):
    """Operation issue.close : seul state=closed (+ state_reason) sur /issues/N."""
    if op != 'issue.close':
        return None
    if not isinstance(body, dict) or body.get('state') != 'closed':
        return 'close_body'
    if set(body) - {'state', 'state_reason'}:
        return 'close_body'
    reason = body.get('state_reason')
    if reason is not None and reason not in CLOSE_REASONS:
        return 'close_reason'
    return None


def close_issue(actor, issue_number, repo, state_reason='completed', comment_body=None, **kwargs):
    """Fermer une issue (operation issue.close, tracee), puis commentaire optionnel."""
    repo, number = repo_slug(repo), int(issue_number)
    path = '/repos/%s/issues/%d' % (repo, number)
    if state_reason not in CLOSE_REASONS:
        raise GhError('state_reason invalide : %s' % ', '.join(CLOSE_REASONS))
    if comment_body is not None and (not isinstance(comment_body, str) or not comment_body.strip()):
        raise GhError('comment : texte non vide attendu')
    policy = load_policy(kwargs.get('policy_path'), registry_path=kwargs.get('registry_path'))
    decision, reason, _rule = decide(policy, actor, 'issue.close', repo, kwargs.get('auth'))
    if decision != 'allow':
        _refuse(actor, 'PATCH', path, 'issue.close', reason,
                "Operation issue.close refusee pour l'acteur « %s » (%s)" % (actor, reason), kwargs)
    issue = get_issue(actor, repo, number, **kwargs)
    if 'pull_request' in issue:
        _refuse(actor, 'PATCH', path, 'issue.close', 'not_an_issue',
                '#%d est une pull request ; utiliser la gestion de PR.' % number, kwargs)
    result = request(actor, 'PATCH', path, {'state': 'closed', 'state_reason': state_reason},
                     op='issue.close', repo=repo, **kwargs)
    if comment_body is not None:
        comment(actor, number, repo, comment_body, **kwargs)
    return result


def create_issue(actor, repo, title, body_text, labels=None, **kwargs):
    """Ouvrir une issue (operation issue.create, tracee)."""
    repo = repo_slug(repo)
    payload = {'title': title, 'body': body_text}
    if labels:
        payload['labels'] = list(labels)
    return request(actor, 'POST', '/repos/%s/issues' % repo, payload, op='issue.create',
                   repo=repo, **kwargs)


# ---------------------------------------------------------------- reservation d'issue (#299 L2)

CLAIM_LABEL_RE = re.compile(r'^(agent|work):[A-Za-z0-9._-]+$')
# #419 (accord operateur 11/12) : labels kanban etape:/phase: ; la liste fermee
# (gabarit du projet) est verifiee par project_kanban avant tout appel.
KANBAN_LABEL_RE = re.compile(r'^(etape|phase):[a-z0-9][a-z0-9-]{0,39}$')


def issue_label_ok(name):
    return isinstance(name, str) and bool(CLAIM_LABEL_RE.match(name) or KANBAN_LABEL_RE.match(name))
_LABELS_PATH_RE = re.compile(r'^/repos/[^/]+/[^/]+/issues/\d+/labels(/(?P<name>[^/?]+))?$')
_BRANCH_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$')
ALREADY = 'already'
WORK_ACTIVE = 'work:active'


def _label_refusal(op, path, body):
    """Operation issue.label : chemin /issues/N/labels et labels agent:/work: seulement."""
    if op != 'issue.label':
        return None
    match = _LABELS_PATH_RE.match(path) if isinstance(path, str) else None
    if not match:
        return 'label_path'
    names = [match.group('name')] if match.group('name') else []
    if isinstance(body, dict) and set(body) == {'labels'} and isinstance(body['labels'], list):
        names += body['labels']
    elif body is not None:
        return 'label_body'
    if not names or not all(issue_label_ok(x) for x in names):
        return 'label_prefix'
    return None


def _refuse(actor, method, path, op, reason, message, kwargs):
    """Refus hors request() : audite comme un refus de politique, puis leve."""
    extra = dict(kwargs.get('audit_extra') or {})
    extra.update({'op': op, 'auth': kwargs.get('auth'), 'token_id': kwargs.get('token_id'),
                  'decision': 'deny', 'reason': reason, 'rule': None})
    audit(kwargs.get('audit_path') or DEFAULT_AUDIT_PATH, actor, method, str(path)[:200], 'refused',
          error=message, extra=extra)
    raise GhError(message)


def _check_labels(actor, repo, number, labels, kwargs):
    path = '/repos/%s/issues/%d/labels' % (repo, number)
    bad = [x for x in labels if not issue_label_ok(x)]
    if bad or not labels:
        _refuse(actor, 'POST', path, 'issue.label', 'label_prefix',
                'Labels refuses : seuls agent:*, work:*, etape:* et phase:* (%s)' % ', '.join(map(str, bad)), kwargs)
    return path


def get_issue(actor, repo, number, **kwargs):
    """Lecture de l'issue (node_id, labels) — operation read."""
    repo = repo_slug(repo)
    status, payload = request(actor, 'GET', '/repos/%s/issues/%d' % (repo, int(number)),
                              op='read', repo=repo, **kwargs)
    if not isinstance(payload, dict) or not payload.get('node_id'):
        raise GhError('Issue #%s illisible (node_id absent)' % number)
    return payload


def _label_names(issue):
    return [x.get('name') if isinstance(x, dict) else x for x in issue.get('labels') or []]


def add_labels(actor, repo, number, labels, current=None, **kwargs):
    """Ajoute des labels agent:/work: ; un label deja present = « already », sans ecriture."""
    repo, number, labels = repo_slug(repo), int(number), list(labels)
    path = _check_labels(actor, repo, number, labels, kwargs)
    if current is None:
        current = _label_names(get_issue(actor, repo, number, **kwargs))
    todo = [x for x in labels if x not in current]
    if todo:
        request(actor, 'POST', path, {'labels': todo}, op='issue.label', repo=repo, **kwargs)
    return {'added': todo, ALREADY: [x for x in labels if x in current]}


def remove_label(actor, repo, number, label, **kwargs):
    """Retire un label agent:/work: ; absent (HTTP 404) = « already »."""
    repo, number = repo_slug(repo), int(number)
    path = _check_labels(actor, repo, number, [label], kwargs) + '/' + label
    try:
        request(actor, 'DELETE', path, op='issue.label', repo=repo, **kwargs)
    except GhError as exc:
        if exc.status == 404:
            return ALREADY
        raise
    return 'removed'


def _graphql(actor, document, variables, repo, kwargs):
    status, payload = request(actor, 'POST', '/graphql', {'query': document, 'variables': variables},
                              op=GRAPHQL_OP, repo=repo, **kwargs)
    errors = payload.get('errors') if isinstance(payload, dict) else 'reponse non JSON'
    if errors or not isinstance(payload.get('data'), dict):
        detail = '; '.join(str(e.get('message', e)) if isinstance(e, dict) else str(e)
                           for e in (errors if isinstance(errors, list) else [errors]))[:200]
        _refuse(actor, 'POST', '/graphql', GRAPHQL_OP, 'graphql_error',
                'GraphQL en erreur (HTTP %s) : %s' % (status, detail or 'data absent'), kwargs)
    return payload['data']


def linked_branches(actor, repo, issue_node_id, **kwargs):
    """Noms des branches liees a l'issue (requete GraphQL de la liste blanche)."""
    data = _graphql(actor, GRAPHQL_LINKED_BRANCHES, {'issueId': issue_node_id}, repo, kwargs)
    nodes = ((data.get('node') or {}).get('linkedBranches') or {}).get('nodes') or []
    return [((n or {}).get('ref') or {}).get('name') for n in nodes if (n or {}).get('ref')]


def _check_branch(actor, name, kwargs):
    if not isinstance(name, str) or not _BRANCH_RE.match(name) or '..' in name or name.endswith('/'):
        _refuse(actor, 'POST', '/graphql', GRAPHQL_OP, 'invalid_branch',
                'Nom de branche invalide : %r' % (name,), kwargs)


def _ref_sha(actor, repo, name, kwargs, missing_ok=False):
    try:
        _, ref = request(actor, 'GET', '/repos/%s/git/ref/heads/%s' % (repo, name), op='read',
                         repo=repo, **kwargs)
    except GhError as exc:
        if missing_ok and exc.status == 404:
            return None
        raise
    oid = ((ref or {}).get('object') or {}).get('sha') if isinstance(ref, dict) else None
    if not oid:
        raise GhError('Branche %s sans SHA lisible' % name)
    return oid


def plan_branch(actor, repo, issue, branch, base='dev', **kwargs):
    """Lectures seules : already (deja liee) | exists_unlinked (branche homonyme non
    liee, a nommer dans le commentaire) | create (avec oid de la base)."""
    repo = repo_slug(repo)
    for name in (branch, base):
        _check_branch(actor, name, kwargs)
    if branch in linked_branches(actor, repo, issue['node_id'], **kwargs):
        return {'branch': branch, 'status': ALREADY}
    if _ref_sha(actor, repo, branch, kwargs, missing_ok=True):
        return {'branch': branch, 'status': 'exists_unlinked'}
    return {'branch': branch, 'status': 'create', 'oid': _ref_sha(actor, repo, base, kwargs)}


def _create_branch(actor, repo, issue, plan, kwargs):
    data = _graphql(actor, GRAPHQL_CREATE_LINKED_BRANCH,
                    {'issueId': issue['node_id'], 'oid': plan['oid'], 'name': plan['branch']}, repo, kwargs)
    linked = (data.get('createLinkedBranch') or {}).get('linkedBranch') or {}
    created = (linked.get('ref') or {}).get('name')
    if created != plan['branch']:
        raise GhError('createLinkedBranch : branche %r attendue, %r recue' % (plan['branch'], created))
    return {'branch': plan['branch'], 'status': 'created', 'oid': plan['oid']}


def link_branch(actor, repo, number, branch, base='dev', issue=None, **kwargs):
    """Cree la branche liee via createLinkedBranch ; deja liee = « already » ;
    homonyme non liee = « exists_unlinked » (aucune ecriture)."""
    repo, number = repo_slug(repo), int(number)
    for name in (branch, base):
        _check_branch(actor, name, kwargs)
    issue = issue or get_issue(actor, repo, number, **kwargs)
    plan = plan_branch(actor, repo, issue, branch, base, **kwargs)
    if plan['status'] != 'create':
        return plan
    return _create_branch(actor, repo, issue, plan, kwargs)


def claim_marker(harness, branch, now=None):
    stamp = time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(now))
    return '<!-- agent-claim: %s %s branch=%s -->' % (harness, stamp, branch)


def _has_marker(actor, repo, number, harness, branch, kwargs):
    """Marqueur agent-claim de ce harness et de cette branche deja publie ?
    Limite : 100 premiers commentaires de l'issue (une page)."""
    _, comments = request(actor, 'GET', '/repos/%s/issues/%d/comments?per_page=100' % (repo, number),
                          op='read', repo=repo, **kwargs)
    pattern = re.compile(r'<!-- agent-claim: %s \S+ branch=%s -->' % (re.escape(harness), re.escape(branch)))
    return any(isinstance(c, dict) and pattern.search(c.get('body') or '') for c in comments or [])


def claim_issue(actor, repo, number, harness, branch, base='dev', body_text=None,
                takeover=False, force_comment=False, **kwargs):
    """Operation typee issue.claim : labels agent:<harness> + work:active, retrait des
    autres work:*, branche liee, commentaire de reservation (marqueur en 1re ligne).

    Toutes les verifications et lectures precedent la premiere ecriture (pas de
    reservation a moitie posee) ; chaque appel passe par decide() et l'audit.
    Idempotente : etapes deja faites = « already » ; commentaire publie seulement si
    aucun marqueur de ce harness/branche n'existe (ou force_comment). Une autre
    reservation agent:* est refusee sauf takeover=True (la peremption est decidee
    par l'appelant)."""
    repo, number = repo_slug(repo), int(number)
    path = '/repos/%s/issues/%d' % (repo, number)
    decision, reason, _rule = decide(load_policy(kwargs.get('policy_path'),
                                                 registry_path=kwargs.get('registry_path')), actor, 'issue.claim',
                                     repo, kwargs.get('auth'))
    if decision != 'allow':
        _refuse(actor, 'CLAIM', path, 'issue.claim', reason,
                "Operation issue.claim refusee pour l'acteur « %s » (%s)" % (actor, reason), kwargs)
    agent_label = 'agent:%s' % harness
    _check_labels(actor, repo, number, [agent_label], kwargs)
    for name in (branch, base):
        _check_branch(actor, name, kwargs)
    # Lectures.
    issue = get_issue(actor, repo, number, **kwargs)
    current = _label_names(issue)
    others = [x for x in current if isinstance(x, str) and x.startswith('agent:') and x != agent_label]
    if others and not takeover:
        _refuse(actor, 'CLAIM', path, 'issue.claim', 'claimed_by_other',
                'Issue #%d deja reservee (%s)' % (number, ', '.join(others)), kwargs)
    stale = others + [x for x in current if isinstance(x, str) and x.startswith('work:') and x != WORK_ACTIVE]
    if stale:
        _check_labels(actor, repo, number, stale, kwargs)
    plan = plan_branch(actor, repo, issue, branch, base, **kwargs)
    marker_present = _has_marker(actor, repo, number, harness, branch, kwargs)
    # Ecritures : branche, labels, commentaire.
    linked = _create_branch(actor, repo, issue, plan, kwargs) if plan['status'] == 'create' else plan
    labels = add_labels(actor, repo, number, [agent_label, WORK_ACTIVE], current=current, **kwargs)
    removed = {x: remove_label(actor, repo, number, x, **kwargs) for x in stale}
    comment_url = ALREADY
    if force_comment or not marker_present:
        note = '%s\nRéservation par %s : branche `%s` (base `%s`)%s.' % (
            claim_marker(harness, branch), harness, branch, base,
            ' — branche existante non liée' if linked['status'] == 'exists_unlinked' else '')
        text = note if body_text is None else '%s\n%s' % (claim_marker(harness, branch), body_text)
        _, posted = comment(actor, number, repo, text, **kwargs)
        comment_url = posted.get('html_url') if isinstance(posted, dict) else None
    changed = (bool(labels['added']) or linked['status'] == 'created' or comment_url != ALREADY
               or any(v != ALREADY for v in removed.values()))
    result = {'issue': number, 'labels': labels, 'removed': removed, 'branch': linked,
              'comment': comment_url, 'status': 'claimed' if changed else ALREADY}
    extra = dict(kwargs.get('audit_extra') or {})
    extra.update({'op': 'issue.claim', 'auth': kwargs.get('auth'), 'token_id': kwargs.get('token_id'),
                  'decision': 'allow', 'reason': reason, 'branch': branch, 'claim': result['status']})
    audit(kwargs.get('audit_path') or DEFAULT_AUDIT_PATH, actor, 'CLAIM', path, 'ok', extra=extra)
    return result


# ---------------------------------------------------------------- CLI

CLI_AUDIT = {'channel': 'cli'}


def _isatty():
    # Un pipe sur stdout (ex. | tee, | jq) ne doit pas bloquer une commande operateur interactive.
    return sys.stdin.isatty() or sys.stdout.isatty()


def _resolve_repo(repo):
    if repo:
        return repo
    try:
        import reprise_issue_take
        return reprise_issue_take.repo_from_workspace(os.getcwd())
    except Exception as exc:
        raise GhError('Depot introuvable depuis le repertoire courant (%s) ; passer --repo OWNER/REPO' % exc) from None


def cli_identity(actor, token_file=None, registry_path=None):
    """(acteur, auth, token_id, harness) de la CLI.

    Sans --token-file : `operator` (ou l'acteur explicite, alors sans jeton :
    lecture seule) ; auth tty|no_tty pour operator. Avec --token-file : acteur du
    registre ; jeton absent, invalide ou revoque = refus ; --actor contradictoire
    = refus.
    """
    if token_file is None:
        actor = actor or OPERATOR
        if actor == OPERATOR:
            return actor, ('tty' if _isatty() else 'no_tty'), None, OPERATOR
        return actor, 'missing', None, None
    try:
        token = reprise_gh_actors.read_token_file(token_file)
    except reprise_gh_actors.ActorError as exc:
        raise GhError(str(exc)) from None
    auth, owner, token_id, harness = reprise_gh_actors.verify(token, registry_path)
    if auth != 'ok':
        raise GhError("Jeton d'acteur refuse (auth : %s)" % auth)
    if actor and actor != owner:
        raise GhError("--actor « %s » contredit l'acteur du jeton" % actor)
    return owner, auth, token_id, harness


def _identity_kwargs(args):
    return {'auth': args.auth, 'token_id': args.token_id, 'audit_extra': CLI_AUDIT,
            'registry_path': args.registry}


def _cmd_api(args):
    body = None
    if args.body_file:
        try:
            with open(args.body_file, 'r', encoding='utf-8') as handle:
                body = json.load(handle)
        except (OSError, ValueError) as exc:
            raise GhError('Lecture --body-file impossible (%s) : %s' % (args.body_file, exc)) from None
    elif args.body:
        try:
            body = json.loads(args.body)
        except ValueError as exc:
            raise GhError('JSON --body invalide : %s' % exc) from None
    status, payload = request(args.actor, args.method, args.path, body, **_identity_kwargs(args))
    if payload is not None:
        json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write('\n')
    return 0


def _cmd_comment(args):
    try:
        with open(args.body_file, 'r', encoding='utf-8') as handle:
            text = handle.read()
    except (OSError, ValueError) as exc:
        raise GhError('Lecture --body-file impossible (%s) : %s' % (args.body_file, exc)) from None
    status, payload = comment(args.actor, args.number, _resolve_repo(args.repo), text, **_identity_kwargs(args))
    url = payload.get('html_url') if isinstance(payload, dict) else None
    print('HTTP %s %s' % (status, url or ''))
    return 0


def _cmd_close_issue(args):
    text = args.comment
    if args.comment_file:
        try:
            with open(args.comment_file, 'r', encoding='utf-8') as handle:
                text = handle.read()
        except (OSError, ValueError) as exc:
            raise GhError('Lecture --comment-file impossible (%s) : %s' % (args.comment_file, exc)) from None
    status, payload = close_issue(args.actor, args.number, _resolve_repo(args.repo),
                                  state_reason=args.reason, comment_body=text,
                                  **_identity_kwargs(args))
    url = payload.get('html_url') if isinstance(payload, dict) else None
    print('HTTP %s #%s closed (%s) %s' % (status, args.number, args.reason, url or ''))
    return 0


def _cmd_create_issue(args):
    try:
        with open(args.body_file, 'r', encoding='utf-8') as handle:
            text = handle.read()
    except (OSError, ValueError) as exc:
        raise GhError('Lecture --body-file impossible (%s) : %s' % (args.body_file, exc)) from None
    labels = [x for x in (args.labels or '').split(',') if x]
    status, payload = create_issue(args.actor, _resolve_repo(args.repo), args.title, text, labels,
                                   **_identity_kwargs(args))
    number = payload.get('number') if isinstance(payload, dict) else None
    url = payload.get('html_url') if isinstance(payload, dict) else None
    print('HTTP %s #%s %s' % (status, number, url))
    return 0


def _pulls_call(args, action):
    """Appel de reprise_gh_pulls (import differe : pas de cycle) ; identite issue du jeton."""
    import reprise_gh_pulls
    who = reprise_gh_pulls.identity(args.actor, args.harness_id, args.auth, args.token_id)
    # Meme regle que le pont : --reviews, sinon frere de --registry, sinon defaut.
    store = reprise_gh_pulls.ReviewStore(reprise_gh_pulls.default_reviews_path(args.registry, args.reviews))
    try:
        return action(reprise_gh_pulls, who, store)
    except reprise_gh_pulls.reprise_gh.GhError as exc:
        # Meme classe sauf si ce module tourne en __main__ : message conserve.
        raise GhError(str(exc)) from None
    finally:
        store.close()


def _cmd_merge(args):
    if args.override_review and args.reason is None:
        raise GhError('--override-review exige --reason "<motif>"')
    if args.reason is not None and not args.override_review:
        raise GhError('--reason ne vaut que avec --override-review')
    override = args.reason if args.override_review else None
    result = _pulls_call(args, lambda pulls, who, store: pulls.merge(
        who, store, _resolve_repo(args.repo), args.number, args.method, override_reason=override,
        audit_extra=CLI_AUDIT, registry_path=args.registry))
    print('Fusion #%d : %s (head %s)%s ; CI : %s%s' % (
        args.number, result['merge_sha'], result['head_sha'][:12],
        ' [contournement]' if result['override'] else '', result['ci_state'],
        ' (issue #%s)' % result['ci_issue_number'] if result.get('ci_issue_number') else ''))
    return 0


def _cmd_request_review(args):
    import reprise_gh_metaai
    _emit_json(_pulls_call(args, lambda pulls, who, store: reprise_gh_metaai.request_review(
        who, store, _resolve_repo(args.repo), args.number, audit_extra=CLI_AUDIT, registry_path=args.registry)))
    return 0


def _cmd_record_review(args):
    import hashlib
    from app_paths import state_directory
    repo = _resolve_repo(args.repo)
    state_dir = args.state or str(state_directory(Path(__file__).resolve().parent))
    if args.presence:
        import operator_presence
        digest = hashlib.sha256(('%s#%d:%s' % (repo, args.number, args.request_key)).encode('utf-8')).hexdigest()[:16]
        try:
            operator_presence.confirm(digest, 'Enregistrer la revue verifiee %s sur #%d' % (args.request_key, args.number))
        except operator_presence.PresenceRefused as exc:
            raise GhError(str(exc)) from None
        args.auth = 'presence'
    result = _pulls_call(args, lambda pulls, who, store: pulls.record_delegated_review(
        who, store, repo, args.number, args.request_key, state_dir=state_dir,
        requester_harness=args.requester_harness, project_root=args.project_root,
        audit_extra=CLI_AUDIT, registry_path=args.registry))
    _emit_json(result)
    return 0


def _cmd_ci_sweep(args):
    results = _pulls_call(args, lambda pulls, who, store: pulls.ci_sweep(
        who, store, args.repo, audit_extra=CLI_AUDIT, registry_path=args.registry))
    json.dump(results, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write('\n')
    return 0


def _cmd_init(args):
    raise GhError("init est retire (#270 lot 2) : l'operateur ecrit directement "
                  "gh-policy.json au format v2 (voir HARNESS-INTEGRATION.md)")


def _operator_only(args, what, accepted=('tty',)):
    if args.token_file is not None or args.actor != OPERATOR:
        raise GhError('%s : reserve a l\'operateur (sans --token-file)' % what)
    if args.auth not in accepted:
        raise GhError('%s : terminal requis (operator_requires_tty)' % what)


def _registry_path(args):
    return args.registry or reprise_gh_actors.DEFAULT_ACTORS_PATH


def _confirm_presence(payload, reason):
    """Confirmation Touch ID / mot de passe macOS dans ce processus (#317) ; aucun repli TTY."""
    import operator_presence
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
    operator_presence.confirm(digest, reason)
    return digest


def _emit_json(obj):
    json.dump(obj, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write('\n')


def _cmd_actors_status(args):
    if args.token_file is not None or args.actor != OPERATOR:
        raise GhError("actors status : reserve a l'operateur (sans --token-file)")
    reg = _registry_path(args)
    _emit_json(reprise_gh_actors.status_snapshot(reg))
    return 0


def _cmd_actors_issue_managed(args):
    """Emission/remplacement depuis l'interface (#317) : presence Touch ID obligatoire (aucun repli TTY)."""
    import gh_integration
    import operator_presence
    if args.token_file is not None or args.actor != OPERATOR:
        raise GhError("actors issue-managed : reserve a l'operateur (sans --token-file)")
    if args.target == OPERATOR:
        raise GhError("Aucun jeton n'est emis pour l'acteur reserve « operator »")
    harness = args.harness or gh_integration.harness_of(args.target)
    reg = _registry_path(args)
    gh_dir = Path(reg).resolve().parent
    tokens_dir = gh_dir / 'gh-tokens'
    gh_integration._private_tokens(tokens_dir)
    out = str(gh_integration.token_path(gh_dir, args.target))
    payload = {'op': 'actors.issue', 'actor': args.target, 'harness': harness, 'replace': bool(args.replace)}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
    if args.presence:
        snap = reprise_gh_actors.status_snapshot(reg, tokens_dir)
        existing = next((r for r in snap['actors'] if r['actor'] == args.target and r.get('token_id')), None)
        if args.replace and existing:
            reason = 'remplacer le jeton %s de « %s »' % (existing['token_id'], args.target)
        else:
            reason = 'émettre un jeton GitHub pour « %s »' % args.target
        try:
            operator_presence.confirm(digest, reason)
        except operator_presence.PresenceRefused as exc:
            _emit_json({'status': 'refused', 'code': exc.code, 'message': str(exc), 'sha256': digest})
            return 1
        auth = 'presence'
    else:
        _operator_only(args, 'actors issue-managed', accepted=('tty',))
        auth = 'tty'
    registry = reprise_gh_actors.ActorRegistry(reg)
    try:
        result = registry.issue(args.target, harness, out, replace=bool(args.replace))
    finally:
        registry.close()
    audit(DEFAULT_AUDIT_PATH, OPERATOR, 'ACTORS_ISSUE', args.target, 'ok',
          extra=dict(CLI_AUDIT, token_id=result['token_id'], harness=result['harness'],
                     revoked_previous=result['revoked_previous'], auth=auth, sha256=digest))
    response = {
        'status': 'ok',
        'actor': result['actor'],
        'harness': result['harness'],
        'token_id': result['token_id'],
        'token_file': reprise_gh_actors._display_token_path(result['token_file']),
        'created_at': result['created_at'],
        'revoked_previous': result['revoked_previous'],
        'auth': auth,
        'sha256': digest,
    }
    if args.json:
        _emit_json(response)
    else:
        print('Jeton emis pour %s (token_id %s) : %s' % (result['actor'], result['token_id'], result['token_file']))
    return 0


def _cmd_actors_issue(args):
    _operator_only(args, 'actors issue')
    registry = reprise_gh_actors.ActorRegistry(_registry_path(args))
    try:
        result = registry.issue(args.target, args.harness, args.out, replace=args.replace)
    finally:
        registry.close()
    audit(DEFAULT_AUDIT_PATH, OPERATOR, 'ACTORS_ISSUE', args.target, 'ok',
          extra=dict(CLI_AUDIT, token_id=result['token_id'], harness=result['harness'],
                     revoked_previous=result['revoked_previous']))
    print('Jeton emis pour %s (token_id %s) : %s' % (result['actor'], result['token_id'],
                                                    result['token_file']))
    if result['revoked_previous']:
        print('Jetons precedents revoques : %d' % result['revoked_previous'])
    return 0


def _cmd_actors_revoke(args):
    import operator_presence
    if args.token_file is not None or args.actor != OPERATOR:
        raise GhError("actors revoke : reserve a l'operateur (sans --token-file)")
    digest = None
    if getattr(args, 'presence', False):
        payload = {'op': 'actors.revoke', 'actor': args.target, 'token_id': args.revoke_token_id}
        reason = ('révoquer le jeton %s de « %s »' % (args.revoke_token_id, args.target)
                  if args.revoke_token_id else 'révoquer les jetons de « %s »' % args.target)
        try:
            digest = _confirm_presence(payload, reason)
        except operator_presence.PresenceRefused as exc:
            if getattr(args, 'json', False):
                _emit_json({'status': 'refused', 'code': exc.code, 'message': str(exc)})
                return 1
            raise GhError('actors revoke : %s (%s)' % (exc, exc.code)) from None
        auth = 'presence'
    else:
        _operator_only(args, 'actors revoke')
        auth = 'tty'
    registry = reprise_gh_actors.ActorRegistry(_registry_path(args))
    try:
        count = registry.revoke(args.target, args.revoke_token_id)
    finally:
        registry.close()
    extra = dict(CLI_AUDIT, token_id=args.revoke_token_id, revoked=count, auth=auth)
    if digest:
        extra['sha256'] = digest
    audit(DEFAULT_AUDIT_PATH, OPERATOR, 'ACTORS_REVOKE', args.target, 'ok', extra=extra)
    if getattr(args, 'json', False):
        _emit_json({'status': 'ok', 'actor': args.target, 'token_id': args.revoke_token_id,
                    'revoked': count, 'auth': auth})
    else:
        print('Jetons revoques pour %s : %d' % (args.target, count))
    return 0


def _cmd_actors_list(args):
    if args.token_file is not None or args.actor != OPERATOR:
        raise GhError("actors list : reserve a l'operateur (sans --token-file)")
    registry = reprise_gh_actors.ActorRegistry(_registry_path(args))
    try:
        rows = registry.list()
    finally:
        registry.close()
    json.dump(rows, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write('\n')
    return 0


def _actor_name(value):
    if not reprise_gh_actors.NAME_RE.match(value or ''):
        raise argparse.ArgumentTypeError('acteur non vide attendu, motif [A-Za-z0-9._-]+')
    return value


def build_parser():
    parser = argparse.ArgumentParser(description='Service gh Reprise (#270)')
    parser.add_argument('--actor', type=_actor_name, default=None,
                        help="acteur (defaut : operator ; avec --token-file, controle de coherence)")
    parser.add_argument('--token-file', help="fichier de jeton d'acteur (chemin absolu, 0600)")
    parser.add_argument('--registry', help='registre gh-actors.sqlite (defaut : reprise_gh_actors)')
    parser.add_argument('--reviews', help='registre gh-state.sqlite (defaut : a cote du registre)')
    sub = parser.add_subparsers(dest='cmd', required=True)
    p_api = sub.add_parser('api', help='appel REST generique (ecriture = api.raw)')
    p_api.add_argument('method', choices=list(READ_METHODS) + list(WRITE_METHODS))
    p_api.add_argument('path', help='chemin API, ex. /repos/OWNER/REPO/issues/270')
    p_api.add_argument('--body', help='corps JSON litteral (ecriture)')
    p_api.add_argument('--body-file', help='fichier corps JSON (ecriture)')
    p_api.set_defaults(func=_cmd_api)
    p_com = sub.add_parser('comment', help='commenter une issue')
    p_com.add_argument('number', type=int)
    p_com.add_argument('--repo', default=None)
    p_com.add_argument('--body-file', required=True)
    p_com.set_defaults(func=_cmd_comment)
    p_new = sub.add_parser('create-issue', help='ouvrir une issue')
    p_new.add_argument('--repo', default=None)
    p_new.add_argument('--title', required=True)
    p_new.add_argument('--body-file', required=True)
    p_new.add_argument('--labels', default='')
    p_new.set_defaults(func=_cmd_create_issue)
    p_close = sub.add_parser('close-issue', help='fermer une issue (operation issue.close)')
    p_close.add_argument('number', type=int)
    p_close.add_argument('--repo', default=None)
    p_close.add_argument('--reason', choices=CLOSE_REASONS, default='completed')
    p_close.add_argument('--comment', default=None)
    p_close.add_argument('--comment-file', default=None)
    p_close.set_defaults(func=_cmd_close_issue)
    p_merge = sub.add_parser('merge', help='fusionner une PR (regle de revue croisee)')
    p_merge.add_argument('--repo', default=None)
    p_merge.add_argument('--number', type=int, required=True)
    p_merge.add_argument('--method', choices=('merge', 'squash', 'rebase'), default='merge')
    p_merge.add_argument('--override-review', action='store_true',
                         help='contournement operateur (terminal, --reason, trace et commente)')
    p_merge.add_argument('--reason', help='motif du contournement (10 caracteres au moins)')
    p_merge.set_defaults(func=_cmd_merge)
    p_request = sub.add_parser('request-review', help='demander ou relever la revue de Meta AI sur une PR')
    p_request.add_argument('--repo', default=None)
    p_request.add_argument('--number', type=int, required=True)
    p_request.set_defaults(func=_cmd_request_review)
    p_record = sub.add_parser('record-review',
                              help='enregistrer dans gh_reviews une revue croisee verifiee depuis expert.sqlite (#804)')
    p_record.add_argument('--repo', default=None)
    p_record.add_argument('--number', type=int, required=True)
    p_record.add_argument('--request-key', required=True)
    p_record.add_argument('--state', default=None, help="dossier d'etat contenant expert.sqlite")
    p_record.add_argument('--requester-harness', default=None, help='harness demandeur a exclure')
    p_record.add_argument('--project-root', default=None, help='desambiguiser si plusieurs scopes')
    p_record.add_argument('--presence', action='store_true', help='confirmation Touch ID / mot de passe macOS')
    p_record.set_defaults(func=_cmd_record_review)
    p_sweep = sub.add_parser('ci-sweep', help='relire la CI des fusions pending (issue si rouge)')
    p_sweep.add_argument('--repo')
    p_sweep.set_defaults(func=_cmd_ci_sweep)
    p_init = sub.add_parser('init', help='retire : ecrire gh-policy.json v2 directement')
    p_init.add_argument('--write-actors', default='')
    p_init.set_defaults(func=_cmd_init)
    p_actors = sub.add_parser('actors', help="registre des jetons d'acteur (operateur)")
    actors = p_actors.add_subparsers(dest='actors_cmd', required=True)
    p_issue = actors.add_parser('issue', help='emettre un jeton (fichier 0600)')
    p_issue.add_argument('--actor', dest='target', type=_actor_name, required=True)
    p_issue.add_argument('--harness', type=_actor_name, required=True)
    p_issue.add_argument('--out', required=True, help='chemin absolu, dossier 0700 hors depot')
    p_issue.add_argument('--replace', action='store_true', help="revoque les autres jetons de l'acteur")
    p_issue.set_defaults(func=_cmd_actors_issue)
    p_revoke = actors.add_parser('revoke', help='revoquer les jetons d\'un acteur')
    p_revoke.add_argument('--actor', dest='target', type=_actor_name, required=True)
    p_revoke.add_argument('--token-id', dest='revoke_token_id')
    p_revoke.add_argument('--presence', action='store_true', help='confirmation Touch ID / mot de passe macOS (#317)')
    p_revoke.add_argument('--json', action='store_true', help='sortie JSON structuree (sans secret)')
    p_revoke.set_defaults(func=_cmd_actors_revoke)
    p_status = actors.add_parser('status', help='etat en lecture seule des acteurs et prereglages (sans secret)')
    p_status.add_argument('--json', action='store_true', help='sortie JSON structuree')
    p_status.set_defaults(func=_cmd_actors_status)
    p_managed = actors.add_parser('issue-managed', help='emettre ou remplacer un jeton gere avec presence (#317)')
    p_managed.add_argument('--actor', dest='target', type=_actor_name, required=True)
    p_managed.add_argument('--harness', type=_actor_name, default=None)
    p_managed.add_argument('--replace', action='store_true')
    p_managed.add_argument('--presence', action='store_true', help='confirmation Touch ID / mot de passe macOS')
    p_managed.add_argument('--json', action='store_true', help='sortie JSON structuree (sans secret)')
    p_managed.set_defaults(func=_cmd_actors_issue_managed)
    p_list = actors.add_parser('list', help='lister les jetons (sans secret)')
    p_list.set_defaults(func=_cmd_actors_list)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.cmd == 'init':
            return args.func(args)
        args.actor, args.auth, args.token_id, args.harness_id = cli_identity(args.actor, args.token_file,
                                                                            args.registry)
        return args.func(args)
    except (GhError, reprise_gh_actors.ActorError) as exc:
        print('Erreur : %s' % exc, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
