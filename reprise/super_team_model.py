"""#653 lot 2 : modèle multi-domaines « Super Team » (docs/specs/SUPER-TEAM-WORKFLOW.md §3, §5-§8, §10).

Déclaratif : ce module décrit et vérifie. Il n'exécute ni vérifieur, ni couloir,
ni adaptateur de Ship, et n'écrit rien. Les gabarits sont des modèles à copier par
projet (Q8). Stdlib seulement, compatible Python 3.9. Les messages d'erreur citent
le champ, jamais la valeur (chemin ou URI qui peut contenir un secret).
"""
import functools
import hashlib
import json
import os
import re
import stat
import unicodedata
from urllib.parse import parse_qsl, urlsplit

WORKSPACE_KINDS = ('git', 'folder', 'external')
RIGHT_PROFILES = ('read_only', 'write_scoped', 'verify_only', 'external_write', 'operator_approve')  # #307
EXECUTION_MODES = ('single', 'council', 'lanes', 'review_panel')
SHIP_POLICIES = ('no_blocker', 'all_approve', 'majority', 'operator_signoff')  # §5 : sortie de revue
SHIP_ADAPTERS = ('git_pr', 'export_archive', 'operator_signoff')  # §8 : aboutissement
VERIFIER_KINDS = ('argv', 'builtin', 'none')
COUNCIL_STAGES = ('propose', 'anonymise', 'blind_vote', 'merge')  # §5
MAX_CYCLES = 2

_ID = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')
_SENSITIVE_PARAMS = frozenset((
    'access_token', 'refresh_token', 'id_token', 'token', 'api_key', 'apikey', 'key', 'client_secret',
    'secret', 'password', 'passwd', 'auth', 'sig', 'signature', 'x-amz-signature', 'x-amz-credential',
    'x-amz-security-token', 'x-goog-signature', 'x-goog-credential'))
_MAX_PATTERN = 256  # borne la profondeur de récursion de la comparaison de motifs


def _fields(value, label, required, optional=()):
    if not isinstance(value, dict):
        raise ValueError(label + ': object required')
    for key in required:
        if key not in value:
            raise ValueError('%s: missing field %s' % (label, key))
    if any(key not in required and key not in optional for key in value):
        raise ValueError(label + ': unknown field refused')


def _text(value, label, limit=2000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or '\0' in value:
        raise ValueError('%s: non-empty string of at most %d characters required' % (label, limit))
    return value


def _ident(value, label):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(label + ': identifier [a-z0-9_-] required')
    return value


# ---- Espaces, rôles, vérifieurs ---------------------------------------------

def _check_uri(uri):
    label = 'space.path_or_uri'
    # urlsplit retire en silence tabulations et sauts de ligne : refus avant.
    if any(ch.isspace() or unicodedata.category(ch).startswith('C') for ch in uri):
        raise ValueError(label + ': whitespace or control character refused')
    try:
        parsed = urlsplit(uri)
        host, user, password = parsed.hostname, parsed.username, parsed.password
        params = parse_qsl(parsed.query, keep_blank_values=True)
        for part in parsed.fragment.split('?'):
            params += parse_qsl(part, keep_blank_values=True)
    except ValueError:
        raise ValueError(label + ': invalid URI') from None
    if not parsed.scheme or not host or parsed.scheme == 'file':
        raise ValueError(label + ': remote URI with scheme and host required')
    if user is not None or password is not None or '@' in parsed.netloc:
        raise ValueError(label + ': embedded credentials refused')
    if any(name.lower() in _SENSITIVE_PARAMS for name, _ in params):
        raise ValueError(label + ': credential parameter refused')


def validate_space(space):
    """{name, kind, path_or_uri, encrypted?} ; validation pure (ni réseau, ni système de fichiers)."""
    _fields(space, 'space', ('name', 'kind', 'path_or_uri'), ('encrypted',))
    name = _ident(space['name'], 'space.name')
    kind = space['kind']
    if not isinstance(kind, str) or kind not in WORKSPACE_KINDS:
        raise ValueError('space.kind: must be one of ' + ', '.join(WORKSPACE_KINDS))
    location = _text(space['path_or_uri'], 'space.path_or_uri', 4096)
    encrypted = space.get('encrypted', False)
    if type(encrypted) is not bool:
        raise ValueError('space.encrypted: boolean required')
    if kind == 'external':
        _check_uri(location)
    elif not location.startswith('/') or '..' in location.split('/'):
        raise ValueError('space.path_or_uri: absolute path without ".." required')
    return {'name': name, 'kind': kind, 'path_or_uri': location, 'encrypted': encrypted}


def validate_role(role):
    """Rôle métier ouvert {id, name, right_profile, description?, domain?} ; profil de droits fermé (§6)."""
    _fields(role, 'role', ('id', 'name', 'right_profile'), ('description', 'domain'))
    profile = role['right_profile']
    if not isinstance(profile, str) or profile not in RIGHT_PROFILES:
        raise ValueError('role.right_profile: must be one of ' + ', '.join(RIGHT_PROFILES))
    clean = {'id': _ident(role['id'], 'role.id'), 'name': _text(role['name'], 'role.name', 120),
             'right_profile': profile}
    if 'description' in role:
        clean['description'] = _text(role['description'], 'role.description', 500)
    if 'domain' in role:
        clean['domain'] = _ident(role['domain'], 'role.domain')
    return clean


def validate_verifier(spec):
    """{id, kind, argv | builtin | reason, cwd?, timeout_s?} (§7).

    argv est une liste (jamais une chaîne shell). La spec décrit les builtins sans
    fixer d'identifiants : tout identifiant est admis, aucun n'est exécutable ici."""
    if not isinstance(spec, dict):
        raise ValueError('verifier: object required')
    kind = spec.get('kind')
    if not isinstance(kind, str) or kind not in VERIFIER_KINDS:
        raise ValueError('verifier.kind: must be one of ' + ', '.join(VERIFIER_KINDS))
    own = 'reason' if kind == 'none' else kind
    _fields(spec, 'verifier', ('id', 'kind', own), () if kind == 'none' else ('cwd', 'timeout_s'))
    clean = {'id': _ident(spec['id'], 'verifier.id'), 'kind': kind}
    if kind == 'argv':
        argv = spec['argv']
        if type(argv) is not list or not argv or any(
                not isinstance(item, str) or not item or '\0' in item for item in argv):
            raise ValueError('verifier.argv: non-empty list of non-empty strings required')
        clean['argv'] = list(argv)
    elif kind == 'builtin':
        clean['builtin'] = _ident(spec['builtin'], 'verifier.builtin')
    else:
        clean['reason'] = _text(spec['reason'], 'verifier.reason', 500)
    if 'cwd' in spec:
        cwd = _text(spec['cwd'], 'verifier.cwd', 4096)
        if cwd.startswith(('/', '~')) or '..' in cwd.split('/'):
            raise ValueError('verifier.cwd: relative path without ".." required')
        clean['cwd'] = cwd
    if 'timeout_s' in spec:
        timeout = spec['timeout_s']
        if type(timeout) is not int or not 1 <= timeout <= 7200:
            raise ValueError('verifier.timeout_s: integer from 1 to 7200 required')
        clean['timeout_s'] = timeout
    return clean


# ---- Manifeste d'un espace folder (§3) --------------------------------------

def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _hash_entry(directory, name, expected):
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(descriptor, 'rb') as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode) or (before.st_dev, before.st_ino) != (expected.st_dev, expected.st_ino):
            raise ValueError('manifest: entry replaced while reading')
        digest, size = hashlib.sha256(), 0
        for chunk in iter(lambda: source.read(1 << 16), b''):
            digest.update(chunk)
            size += len(chunk)
        if _stamp(os.fstat(source.fileno())) != _stamp(before) or size != before.st_size:
            raise ValueError('manifest: file modified while reading')
    return digest.hexdigest(), size


def _walk(directory, prefix, files):
    for name in os.listdir(directory):  # une erreur de lecture lève : jamais de manifeste partiel
        try:
            name.encode('utf-8')
        except UnicodeEncodeError:
            raise ValueError('manifest: non UTF-8 file name') from None
        info = os.lstat(name, dir_fd=directory)
        if stat.S_ISDIR(info.st_mode):
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            try:
                _walk(child, prefix + name + '/', files)
            finally:
                os.close(child)
        elif stat.S_ISREG(info.st_mode):
            digest, size = _hash_entry(directory, name, info)
            files.append({'path': prefix + name, 'sha256': digest, 'size': size})
        else:
            raise ValueError('manifest: symbolic link or special file refused')


def manifest_folder(root):
    """{files: [{path, sha256, size}], folder_sha256} d'un dossier hors Git, en lecture seule.

    Refuse tout lien symbolique (racine comprise ; ses parents peuvent en être, comme
    /var sur macOS) et tout fichier spécial. Aucun fichier exclu (.DS_Store compris) ;
    les dossiers vides ne comptent pas. folder_sha256 ne dépend pas du chemin racine."""
    path = os.fspath(root)
    while len(path) > 1 and (path.endswith('/') or path.endswith('/.')):
        path = path[:-1]  # « lien/ » suivrait le lien dès lstat
    if not stat.S_ISDIR(os.lstat(path).st_mode):
        raise ValueError('manifest: root must be a directory, not a symbolic link')
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    files = []
    try:
        _walk(descriptor, '', files)
    finally:
        os.close(descriptor)
    files.sort(key=lambda item: item['path'])
    encoded = json.dumps(files, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return {'files': files, 'folder_sha256': hashlib.sha256(encoded).hexdigest()}


# ---- Disjonction des couloirs (§5) ------------------------------------------

def _segments(pattern):
    if not isinstance(pattern, str) or not pattern.strip() or '\0' in pattern or len(pattern) > _MAX_PATTERN:
        raise ValueError('lanes: non-empty bounded pattern string required')
    text = unicodedata.normalize('NFC', pattern.replace('\\', '/')).casefold()
    parts = [part for part in text.split('/') if part not in ('', '.')]
    if text.startswith('/') or re.match(r'[a-z]:', text) or '..' in parts or not parts:
        raise ValueError('lanes: relative pattern without ".." required')
    return tuple(parts)


def _segment_meet(left, right):
    """Existe-t-il un nom accepté par les deux motifs d'un segment ? « [ » : on suppose que oui."""
    if '[' in left or '[' in right:
        return True

    @functools.lru_cache(maxsize=None)
    def meet(i, j):
        if i == len(left):
            return all(ch == '*' for ch in right[j:])
        if j == len(right):
            return all(ch == '*' for ch in left[i:])
        if left[i] == '*':
            return meet(i + 1, j) or meet(i, j + 1)
        if right[j] == '*':
            return meet(i, j + 1) or meet(i + 1, j)
        return (left[i] == right[j] or '?' in (left[i], right[j])) and meet(i + 1, j + 1)

    return meet(0, 0)


def _patterns_meet(left, right):
    """Chaque motif couvre aussi les descendants de ce qu'il désigne ; « ** » = 0 à N segments.

    « { » : une alternative peut contenir « / », on suppose donc le recouvrement."""
    @functools.lru_cache(maxsize=None)
    def meet(i, j):
        if i == len(left) or j == len(right) or '{' in left[i] or '{' in right[j]:
            return True
        if left[i] == '**':
            return meet(i + 1, j) or meet(i, j + 1)
        if right[j] == '**':
            return meet(i, j + 1) or meet(i + 1, j)
        return _segment_meet(left[i], right[j]) and meet(i + 1, j + 1)

    return meet(0, 0)


def _lanes(scopes):
    if isinstance(scopes, dict):
        items = list(scopes.items())
    elif isinstance(scopes, (list, tuple)):
        items = []
        for index, entry in enumerate(scopes):
            if isinstance(entry, str):
                items.append((index, [entry]))
            elif isinstance(entry, dict):
                _fields(entry, 'lanes', ('lane', 'paths'))
                items.append((entry['lane'], entry['paths']))
            else:
                items.append((index, entry))
    else:
        raise ValueError('lanes: mapping or sequence required')
    lanes, seen = [], set()
    for lane, patterns in items:
        if type(lane) not in (str, int) or lane in seen:
            raise ValueError('lanes: unique lane identifiers required')
        if not isinstance(patterns, (list, tuple)) or not patterns:
            raise ValueError('lanes: each lane needs a non-empty list of patterns')
        seen.add(lane)
        lanes.append((lane, [(pattern, _segments(pattern)) for pattern in patterns]))
    return lanes


def check_lanes_disjoint(scopes):
    """(ok, overlaps) pour les périmètres d'écriture de couloirs parallèles.

    scopes : {couloir: [motifs]}, ou séquence dont chaque élément est un couloir
    (un motif str, une liste de motifs, ou {lane, paths}). overlaps :
    [{'lanes': [a, b], 'patterns': [motif_a, motif_b]}] ; les recouvrements internes
    à un couloir sont admis.

    Contrôle statique prudent, sur-ensemble de perimetre_guard (« * » et « ? » dans
    un segment, « ** » traverse) : casse et forme Unicode ignorées (APFS), motif
    littéral étendu à ses descendants. Ne voit pas les liens symboliques."""
    lanes = _lanes(scopes)
    overlaps = []
    for position, (lane, patterns) in enumerate(lanes):
        for other, others in lanes[position + 1:]:
            overlaps += [{'lanes': [lane, other], 'patterns': [raw, other_raw]}
                         for raw, parts in patterns for other_raw, other_parts in others
                         if _patterns_meet(parts, other_parts)]
    return not overlaps, overlaps


# ---- Catalogue : rôles et gabarits (§6, §10) --------------------------------

def _roles(domain, *entries):
    return {role_id: {'id': role_id, 'name': name, 'right_profile': profile, 'domain': domain}
            for role_id, name, profile in entries}


# Profils de droits par rôle : choix d'agent, à valider.
DOMAIN_ROLES = {
    'logiciel': _roles(
        'logiciel',
        ('architecte', 'Architecture', 'read_only'), ('securite', 'Sécurité', 'read_only'),
        ('maintenabilite', 'Maintenabilité', 'read_only'), ('correction', 'Correction', 'read_only'),
        ('tests', 'Tests', 'verify_only'), ('worker', 'Exécution', 'write_scoped'),
        ('integrateur', 'Intégration', 'external_write')),
    'creation_graphique': _roles(
        'creation_graphique',
        ('directeur_artistique', 'Direction artistique', 'read_only'),
        ('graphiste', 'Graphisme', 'write_scoped'), ('accessibilite', 'Accessibilité', 'read_only'),
        ('coherence_marque', 'Cohérence de marque', 'read_only'),
        ('droits_usage', "Droits d'usage", 'read_only'), ('operateur', 'Opérateur', 'operator_approve')),
    'admin_compta': _roles(
        'admin_compta',
        ('gestionnaire_pieces', 'Collecte des pièces', 'write_scoped'),
        ('saisie_comptable', 'Saisie comptable', 'write_scoped'),
        ('conformite', 'Conformité', 'read_only'), ('comptable', 'Comptable', 'read_only'),
        ('fiscaliste', 'Fiscaliste', 'read_only'), ('operateur', 'Opérateur', 'operator_approve')),
}
# hybride : les rôles des trois domaines, plus le juriste du jalon transverse.
DOMAIN_ROLES['hybride'] = {role_id: dict(role, domain='hybride')
                           for roles in tuple(DOMAIN_ROLES.values()) for role_id, role in roles.items()}
DOMAIN_ROLES['hybride'].update(_roles('hybride', ('juriste', 'Juriste', 'read_only')))


def _step(step_id, name, mode, roles, verifiers=(), **extra):
    return dict({'id': step_id, 'name': name, 'execution_mode': mode, 'roles': list(roles),
                 'verifiers': list(verifiers)}, **extra)


def _panel(roles, step_id='revue', name='Revue', **extra):
    return _step(step_id, name, 'review_panel', roles, fresh_context=True, max_cycles=MAX_CYCLES, **extra)


def _builtins(*names):
    return [{'id': name, 'kind': 'builtin', 'builtin': name} for name in names]


def _template(template_id, name, spaces, steps, phases=(), overrides_phases=(), overrides_deliverables=()):
    # publication_externe : all_approve dans tous les domaines (§5).
    return {'id': template_id, 'name': name, 'ship_policy': 'no_blocker',
            'policy_overrides': {
                'phases': {key: 'all_approve' for key in overrides_phases},
                'deliverables': {key: 'all_approve'
                                 for key in tuple(overrides_deliverables) + ('publication_externe',)}},
            'spaces': [{'name': space, 'kind': kind, 'encrypted': encrypted} for space, kind, encrypted in spaces],
            'phases': list(phases), 'steps': list(steps)}


def _lane_list(*entries):
    return [{'lane': lane, 'paths': [lane + '/**']} for lane in entries]


# Modèles à copier par projet (Q8). Les espaces n'ont pas de path_or_uri : au projet de le fournir.
DOMAIN_TEMPLATES = {
    'logiciel': _template(
        'logiciel', 'Logiciel', [('code', 'git', False)],
        [_step('specification', 'Spécification', 'council', ('architecte', 'securite', 'maintenabilite'),
               council_stages=list(COUNCIL_STAGES)),
         # La spec ne fixe pas de chemins : couloirs par module/test fournis par le projet.
         _step('execution', 'Exécution', 'lanes', ('worker',),
               [{'id': 'tests', 'kind': 'argv', 'argv': ['python3', '-m', 'unittest', 'discover', '-q'],
                 'timeout_s': 1800}],
               lanes=[], lanes_source='project'),
         _panel(('correction', 'securite', 'maintenabilite', 'tests')),
         _step('ship', 'Ship', 'single', ('integrateur',), ship_adapters=['git_pr'])],
        overrides_phases=('stabilisation',), overrides_deliverables=('chemins_sensibles',)),
    'creation_graphique': _template(
        'creation_graphique', 'Création graphique', [('design', 'folder', False)],
        [_step('brief', 'Brief', 'single', ('directeur_artistique',)),
         _step('pistes_da', 'Pistes de direction artistique', 'council', ('graphiste', 'directeur_artistique'),
               [{'id': 'choix_creatif', 'kind': 'none', 'reason': 'Choix créatif : jugé par le vote, sans contrôle automatique.'}],
               council_stages=list(COUNCIL_STAGES), proposals=3),
         _step('declinaisons', 'Déclinaisons', 'lanes', ('graphiste',),
               _builtins('dimensions', 'resolution_dpi', 'profil_couleur', 'contraste_wcag', 'poids_maximal'),
               lanes=_lane_list('identite', 'web', 'print')),
         _panel(('directeur_artistique', 'accessibilite', 'coherence_marque', 'droits_usage')),
         _step('ship', 'Livraison client', 'single', ('operateur',),
               ship_adapters=['export_archive', 'operator_signoff'])]),
    'admin_compta': _template(
        'admin_compta', 'Administratif et comptabilité', [('admin-compta', 'folder', True)],
        [_step('collecte', 'Collecte', 'single', ('gestionnaire_pieces',), _builtins('manifeste_sha256')),
         _step('traitement', 'Traitement', 'lanes', ('saisie_comptable',),
               _builtins('equilibre_debit_credit', 'doublons_factures', 'mentions_siret_tva_dates',
                         'completude_pieces', 'scan_pii'),
               lanes=_lane_list('saisie', 'rapprochement', 'fiscal')),
         _panel(('conformite', 'comptable', 'fiscaliste')),
         _step('ship', 'Clôture', 'single', ('operateur',),
               ship_adapters=['operator_signoff', 'export_archive'])],
        overrides_phases=('cloture_comptable',)),
    'hybride': _template(
        'hybride', 'Lancement produit',
        [('code', 'git', False), ('design', 'folder', False), ('admin-compta', 'folder', True)],
        # Jalon transverse : un lancement est une publication externe (choix d'agent, à valider).
        [_panel(('securite', 'coherence_marque', 'conformite', 'juriste'), 'lancement', 'Lancement',
                ship_policy='all_approve', ship_adapters=['operator_signoff'])],
        phases=[{'id': 'produit', 'name': 'Produit', 'template': 'logiciel', 'space': 'code'},
                {'id': 'identite', 'name': 'Identité', 'template': 'creation_graphique', 'space': 'design'},
                {'id': 'administratif_facturation', 'name': 'Administratif et facturation',
                 'template': 'admin_compta', 'space': 'admin-compta'}],
        # Les surcharges critiques des gabarits référencés restent en vigueur ici.
        overrides_phases=('lancement', 'stabilisation', 'cloture_comptable'),
        overrides_deliverables=('chemins_sensibles',)),
}


def ship_policy(domain, phase=None, deliverables=()):
    """Politique de sortie effective d'un gabarit : surcharge critique, sinon défaut (§5, §10)."""
    if domain not in DOMAIN_TEMPLATES:
        raise ValueError('unknown domain')
    template = DOMAIN_TEMPLATES[domain]
    overrides = template['policy_overrides']
    if phase in overrides['phases']:
        return overrides['phases'][phase]
    for deliverable in deliverables:
        if deliverable in overrides['deliverables']:
            return overrides['deliverables'][deliverable]
    return template['ship_policy']


def validate_domain_template(domain):
    """Cohérence d'un gabarit livré : rôles, modes, politiques, vérifieurs, couloirs, références."""
    if domain not in DOMAIN_TEMPLATES:
        raise ValueError('unknown domain')
    template = DOMAIN_TEMPLATES[domain]
    roles = {key: validate_role(value) for key, value in DOMAIN_ROLES[domain].items()}
    policies = [template['ship_policy']]
    for table in template['policy_overrides'].values():
        policies += table.values()
    spaces = [space['name'] for space in template['spaces']]
    for space in template['spaces']:
        if space['kind'] not in WORKSPACE_KINDS or type(space['encrypted']) is not bool:
            raise ValueError('template: invalid space')
    for phase in template['phases']:
        if phase['template'] not in DOMAIN_TEMPLATES or phase['template'] == domain or phase['space'] not in spaces:
            raise ValueError('template: unknown phase reference')
    seen = set()
    for step in template['steps']:
        mode = step['execution_mode']
        if _ident(step['id'], 'step.id') in seen or mode not in EXECUTION_MODES:
            raise ValueError('template: duplicate step or unknown execution_mode')
        seen.add(step['id'])
        if not step['roles'] or any(role not in roles for role in step['roles']):
            raise ValueError('template: unknown role')
        for verifier in step['verifiers']:
            validate_verifier(verifier)
        policies.append(step.get('ship_policy', template['ship_policy']))
        if any(adapter not in SHIP_ADAPTERS for adapter in step.get('ship_adapters', ())):
            raise ValueError('template: unknown ship adapter')
        if mode == 'review_panel' and (not 3 <= len(set(step['roles'])) == len(step['roles']) <= 4
                                       or step['fresh_context'] is not True or step['max_cycles'] != MAX_CYCLES):
            raise ValueError('template: invalid review_panel')
        if mode == 'lanes' and step.get('lanes_source') != 'project' \
                and not (step['lanes'] and check_lanes_disjoint(step['lanes'])[0]):
            raise ValueError('template: lanes must be disjoint')
    if any(policy not in SHIP_POLICIES for policy in policies):
        raise ValueError('template: unknown ship_policy')
    return True
