"""Projets, phases et personas (#411, lot #416) : modèle déclaratif et propositions.

Un projet porte une copie de deux gabarits (phases de vie, étapes du cycle) et une
table d'affectations étape -> persona : une table par défaut pour le projet, puis
pour chaque phase un orchestrateur et ses seules surcharges (héritage, Q7). Les
gabarits sont déclaratifs (Q9) : ce module décrit et vérifie, il ne délègue rien.

Toute modification est une proposition : contenu, avertissements, contrôles non
évalués et version de base, scellés par un sha256. L'application exige ce sha256
et la même version de base ; les avertissements n'empêchent jamais d'appliquer
(Q3). Le stockage passe uniquement par ProjectRegistry (projects.sqlite).

Les droits ne sont pas inventés ici : un persona « tient » les rôles (#307)
requis par les étapes qui lui sont affectées ; la table rôle -> opérations gh
de #307 n'est pas implémentée (spec §7).
"""
import copy
import hashlib
import json
import re

import backend_registry
import super_team_model

SPEC = 'docs/specs/REPRISE-PROJECTS-UI.md'
ROLES = ('chercheur', 'architecte', 'orchestrateur', 'worker', 'deterministe',
         'relecteur', 'integrateur', 'red_team', 'operateur')
TASK_CLASSES = ('rapide', 'exigeant', 'interactif')  # external_rankings.route_choice
ORCHESTRATOR = '@orchestrateur'   # résolu vers l'orchestrateur de la phase
RUNNER = '@runner'                # runner déterministe E6 (reprise_verify), pas un persona
SENTINELS = (ORCHESTRATOR, RUNNER)
WARNING_CODES = ('sod_auteur_relecteur', 'sod_auteur_verificateur', 'sod_auteur_integrateur',
                 'route_non_prouvee', 'phase_sans_orchestrateur', 'etape_sans_persona')
KINDS = ('persona', 'project_template', 'cycle_template')
_ID = re.compile(r'^[a-z0-9][a-z0-9_-]{0,63}$')

# Gabarits « Logiciel » par défaut (spec §4, choix d'agent à valider).
DEFAULT_PROJECT_TEMPLATE = {
    'id': 'logiciel', 'name': 'Logiciel',
    'phases': [{'id': 'cadrage', 'name': 'Cadrage'}, {'id': 'prototype', 'name': 'Prototype'},
               {'id': 'mvp', 'name': 'MVP'}, {'id': 'stabilisation', 'name': 'Stabilisation'},
               {'id': 'maintenance', 'name': 'Maintenance'}]}
DEFAULT_CYCLE_TEMPLATE = {
    'id': 'logiciel', 'name': 'Logiciel',
    'steps': [
        {'id': 'veille', 'name': 'Veille et opportunité', 'roles': ['chercheur'],
         'execution_mode': 'single'},
        {'id': 'cartographie', 'name': "Cartographie de l'existant", 'roles': ['chercheur'],
         'execution_mode': 'single'},
        {'id': 'specification', 'name': 'Spécification et contrats', 'roles': ['architecte'],
         'execution_mode': 'council'},
        {'id': 'planification', 'name': 'Planification', 'roles': ['orchestrateur'],
         'execution_mode': 'single'},
        {'id': 'execution', 'name': 'Exécution', 'roles': ['worker'],
         'execution_mode': 'lanes'},
        {'id': 'verification', 'name': 'Vérification', 'roles': ['deterministe'],
         'execution_mode': 'single'},
        {'id': 'revue', 'name': 'Revue', 'roles': ['relecteur'],
         'execution_mode': 'review_panel', 'fresh_context': True,
         'ship_policy': 'no_blocker', 'max_cycles': super_team_model.MAX_CYCLES},
        {'id': 'integration', 'name': 'Intégration', 'roles': ['orchestrateur', 'integrateur'],
         'execution_mode': 'single', 'ship_policy': 'all_approve'},
        {'id': 'tracabilite', 'name': 'Traçabilité et documentation', 'roles': ['architecte'],
         'execution_mode': 'single'},
    ]}

# #653 lot 2 : gabarits multi-domaines, à part de DEFAULTS (rôles ouverts, forme différente
# de validate_cycle_template, dont ROLES reste fermé).
DOMAIN_CYCLE_TEMPLATES = super_team_model.DOMAIN_TEMPLATES

# Correspondance explicite rôles métier Super Team -> 9 rôles fermés #307 (choix d'agent, à valider, #883).
DOMAIN_ROLE_MAP = {
    'architecte': 'architecte',
    'securite': 'red_team',
    'maintenabilite': 'relecteur',
    'correction': 'relecteur',
    'tests': 'deterministe',
    'worker': 'worker',
    'integrateur': 'integrateur',
    'directeur_artistique': 'architecte',
    'graphiste': 'worker',
    'accessibilite': 'relecteur',
    'coherence_marque': 'relecteur',
    'droits_usage': 'relecteur',
    'gestionnaire_pieces': 'worker',
    'saisie_comptable': 'worker',
    'conformite': 'relecteur',
    'comptable': 'relecteur',
    'fiscaliste': 'relecteur',
    'juriste': 'relecteur',
    'operateur': 'operateur',
}


def domain_cycle_template(domain):
    """Copie indépendante (Q8) d'un gabarit de domaine."""
    if domain not in DOMAIN_CYCLE_TEMPLATES:
        raise ValueError(f'gabarit de domaine inconnu : {domain!r}')
    return copy.deepcopy(DOMAIN_CYCLE_TEMPLATES[domain])


def super_team_to_workflow(domain):
    """Convertit un gabarit Super Team (#653) en gabarits projet/cycle compatibles avec #416 (#883).

    Les rôles métier ouverts sont traduits explicitement via DOMAIN_ROLE_MAP vers ROLES ;
    les rôles d'origine restent conservés dans `domain_roles` sur chaque étape.
    """
    if domain not in DOMAIN_CYCLE_TEMPLATES:
        raise ValueError(f'gabarit de domaine inconnu : {domain!r}')
    tpl = DOMAIN_CYCLE_TEMPLATES[domain]
    domain_roles = super_team_model.DOMAIN_ROLES[domain]
    used_roles, steps = [], []
    for raw in tpl['steps']:
        raw_roles = list(raw.get('roles') or [])
        for rid in raw_roles:
            if rid not in DOMAIN_ROLE_MAP:
                raise ValueError(f'rôle Super Team sans correspondance : {rid!r}')
            if rid not in used_roles:
                used_roles.append(rid)
        step = {
            'id': raw['id'],
            'name': raw['name'],
            'roles': list(dict.fromkeys(DOMAIN_ROLE_MAP[rid] for rid in raw_roles)),
            'domain_roles': raw_roles,
        }
        for field in ('execution_mode', 'fresh_context', 'ship_policy', 'max_cycles'):
            if raw.get(field) is not None:
                step[field] = raw[field]
        steps.append(step)
    template_id = f'st-{domain}'
    cycle_template = validate_cycle_template(template_id, {
        'name': f"{tpl['name']} (Super Team)",
        'steps': steps,
    })
    project_template = None
    if tpl.get('phases'):
        project_template = validate_project_template(template_id, {
            'name': f"{tpl['name']} (Super Team)",
            'phases': [{'id': phase['id'], 'name': phase['name']} for phase in tpl['phases']],
        })
    role_mapping = [
        {
            'domain_role': rid,
            'domain_name': domain_roles[rid]['name'],
            'right_profile': domain_roles[rid]['right_profile'],
            'workflow_role': DOMAIN_ROLE_MAP[rid],
            'workflow_role_label': ROLE_LABELS[DOMAIN_ROLE_MAP[rid]],
        }
        for rid in used_roles
    ]
    return {
        'domain': domain,
        'name': tpl['name'],
        'cycle_template': cycle_template,
        'project_template': project_template,
        'role_mapping': role_mapping,
        'declarative_modes': True,
    }


ASI1 = {'harness': 'dsh', 'provider': 'asi-cloud', 'model': 'asi1'}


def _route(harness, provider=None, model=None):
    return {'harness': harness, 'provider': provider, 'model': model}


# Personas par défaut : model None = modèle par défaut lu dans reprise_backends.
DEFAULT_PERSONAS = {
    'chercheur': {'name': 'Chercheur', 'specialty': "veille, étude d'opportunité : s'inspirer, intégrer, améliorer",
                  'routes': [_route('chatgpt'), dict(ASI1)], 'task_class': 'exigeant'},
    'documentaliste': {'name': 'Documentaliste', 'specialty': 'contrats, passation, CHANGELOG, fraîcheur des docs',
                       'routes': [_route('claude-code'), _route('claude-desktop')]},
    'cartographe': {'name': 'Cartographe (ASI1)', 'specialty': "cartographie de l'existant, preuves fichier:ligne",
                    'routes': [dict(ASI1)]},
    'architecte': {'name': 'Architecte (Claude)', 'specialty': 'spécifications et contrats',
                   'routes': [_route('claude-desktop'), _route('chatgpt')]},
    'orch-asi1': {'name': 'Orchestrateur (ASI1)', 'specialty': 'planification, intégration',
                  'routes': [dict(ASI1), _route('claude-desktop')]},
    'orch-claude': {'name': 'Orchestrateur (Claude)', 'specialty': 'planification en stabilisation',
                    'routes': [_route('claude-code'), dict(ASI1)]},
    'masscode': {'name': 'Exécution en lot (Meta AI)', 'specialty': 'lots bornés',
                 'routes': [_route('metaai'), _route('autoclaw', 'account:zai-individual-coding-plan', 'GLM-5.3')],
                 'task_class': 'rapide'},
    'codex-impl': {'name': 'Implémentation (Codex)', 'specialty': 'code complexe, conflits',
                   'routes': [_route('codex'), _route('claude-code')]},
    'relecteur': {'name': 'Relecteur (Meta AI → ChatGPT)',
                  'specialty': 'revue indépendante (jamais une preuve ; gratuit d’abord, #827)',
                  'routes': [_route('metaai'), _route('chatgpt')], 'task_class': 'exigeant'},
}
DEFAULT_BASE = {'orchestrator': 'orch-asi1',
                'steps': {'veille': 'chercheur', 'cartographie': 'cartographe', 'specification': 'architecte',
                          'planification': ORCHESTRATOR, 'execution': 'masscode', 'verification': RUNNER,
                          'revue': 'relecteur', 'integration': ORCHESTRATOR, 'tracabilite': 'documentaliste'}}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def _text(value, label, limit=2000, required=True):
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value.strip()) or len(value) > limit:
        raise ValueError(f'{label} : texte de 1 à {limit} caractères attendu')
    return value.strip()


def _ident(value, label):
    if not isinstance(value, str) or not _ID.match(value):
        raise ValueError(f'{label} : identifiant invalide ({value!r}), attendu [a-z0-9_-]')
    return value


# ---- Catalogue -------------------------------------------------------------

def validate_persona(persona_id, body):
    _ident(persona_id, 'persona')
    if not isinstance(body, dict):
        raise ValueError('persona : objet attendu')
    unknown = set(body) - {'name', 'specialty', 'instructions', 'routes', 'task_class'}
    if unknown:
        raise ValueError(f'persona : champs inconnus {sorted(unknown)}')
    routes = body.get('routes')
    if not isinstance(routes, list) or not routes or len(routes) > 10:
        raise ValueError('persona : chaîne de 1 à 10 routes attendue')
    clean = []
    for route in routes:
        if not isinstance(route, dict) or set(route) - {'harness', 'provider', 'model'}:
            raise ValueError('route : {harness, provider, model} attendu')
        harness = route.get('harness')
        if harness not in backend_registry.BACKENDS:
            raise ValueError(f'route : backend inconnu {harness!r} (registre unique des backends)')
        provider = _text(route.get('provider'), 'route.provider', 128, required=False)
        model = _text(route.get('model'), 'route.model', 128, required=False)
        if harness in backend_registry.ROUTED_BACKENDS and not (provider and model):
            raise ValueError(f'route {harness} : provider et model explicites requis')
        clean.append({'harness': harness, 'provider': provider, 'model': model})
    task_class = body.get('task_class')
    if task_class is not None and task_class not in TASK_CLASSES:
        raise ValueError(f'persona : classe de tâche inconnue {task_class!r}')
    return {'name': _text(body.get('name'), 'persona.name', 120),
            'specialty': _text(body.get('specialty', ''), 'persona.specialty', 500, required=False) or '',
            'instructions': _text(body.get('instructions', ''), 'persona.instructions', 8000, required=False) or '',
            'routes': clean, 'task_class': task_class}


def validate_project_template(template_id, body):
    _ident(template_id, 'gabarit de projet')
    phases = body.get('phases') if isinstance(body, dict) else None
    if not isinstance(phases, list) or not phases or len(phases) > 30:
        raise ValueError('gabarit de projet : 1 à 30 phases attendues')
    seen, clean = set(), []
    for phase in phases:
        pid = _ident(phase.get('id') if isinstance(phase, dict) else None, 'phase')
        if pid in seen:
            raise ValueError(f'phase en double : {pid}')
        seen.add(pid)
        clean.append({'id': pid, 'name': _text(phase.get('name'), 'phase.name', 120)})
    return {'id': template_id, 'name': _text(body.get('name', template_id), 'gabarit.name', 120), 'phases': clean}


def default_ship_policy(phase_id=None, step=None, deliverables=()):
    """Politique de sortie effective d'une étape (#653 §5) : surcharge critique phase/livrable, sinon étape/défaut."""
    policy = super_team_model.ship_policy('logiciel', phase=phase_id, deliverables=deliverables)
    if policy != super_team_model.DOMAIN_TEMPLATES['logiciel']['ship_policy']:
        return policy
    if isinstance(step, dict) and step.get('ship_policy') in super_team_model.SHIP_POLICIES:
        return step['ship_policy']
    return policy


def validate_cycle_template(template_id, body):
    _ident(template_id, 'gabarit de cycle')
    steps = body.get('steps') if isinstance(body, dict) else None
    if not isinstance(steps, list) or not steps or len(steps) > 40:
        raise ValueError('gabarit de cycle : 1 à 40 étapes attendues')
    seen, clean = set(), []
    for step in steps:
        sid = _ident(step.get('id') if isinstance(step, dict) else None, 'étape')
        if sid in seen:
            raise ValueError(f'étape en double : {sid}')
        seen.add(sid)
        roles = step.get('roles')
        if not isinstance(roles, list) or not roles or any(role not in ROLES for role in roles):
            raise ValueError(f'étape {sid} : rôles requis parmi {ROLES}')
        entry = {'id': sid, 'name': _text(step.get('name'), 'étape.name', 120), 'roles': list(dict.fromkeys(roles))}
        if 'execution_mode' in step and step['execution_mode'] is not None:
            mode = step['execution_mode']
            if mode not in super_team_model.EXECUTION_MODES:
                raise ValueError(f'étape {sid} : execution_mode invalide {mode!r}')
            entry['execution_mode'] = mode
        if 'fresh_context' in step and step['fresh_context'] is not None:
            fresh = step['fresh_context']
            if type(fresh) is not bool:
                raise ValueError(f'étape {sid} : fresh_context booléen attendu')
            if entry.get('execution_mode') == 'review_panel' and fresh is not True:
                raise ValueError(f'étape {sid} : review_panel exige fresh_context=True (#653)')
            entry['fresh_context'] = fresh
        if 'ship_policy' in step and step['ship_policy'] is not None:
            policy = step['ship_policy']
            if policy not in super_team_model.SHIP_POLICIES:
                raise ValueError(f'étape {sid} : ship_policy invalide {policy!r}')
            entry['ship_policy'] = policy
        if 'max_cycles' in step and step['max_cycles'] is not None:
            cycles = step['max_cycles']
            if type(cycles) is not int or not (1 <= cycles <= super_team_model.MAX_CYCLES):
                raise ValueError(f'étape {sid} : max_cycles entier 1..{super_team_model.MAX_CYCLES} attendu')
            entry['max_cycles'] = cycles
        if 'domain_roles' in step and step['domain_roles'] is not None:
            raw_roles = step['domain_roles']
            if not isinstance(raw_roles, list) or not raw_roles or any(
                    not isinstance(item, str) or not item.strip() for item in raw_roles):
                raise ValueError(f'étape {sid} : domain_roles liste non vide de textes attendue')
            entry['domain_roles'] = list(dict.fromkeys(item.strip() for item in raw_roles))
        clean.append(entry)
    return {'id': template_id, 'name': _text(body.get('name', template_id), 'gabarit.name', 120), 'steps': clean}


VALIDATORS = {'persona': validate_persona, 'project_template': validate_project_template,
              'cycle_template': validate_cycle_template}
DEFAULTS = {'persona': DEFAULT_PERSONAS,
            'project_template': {'logiciel': DEFAULT_PROJECT_TEMPLATE},
            'cycle_template': {'logiciel': DEFAULT_CYCLE_TEMPLATE}}


def catalog(registry, kind):
    """{id: {body, version, origin}} : défauts livrés, remplacés par les entrées enregistrées."""
    if kind not in KINDS:
        raise ValueError(f'type de catalogue inconnu : {kind}')
    result = {key: {'body': VALIDATORS[kind](key, copy.deepcopy(value)), 'version': 0, 'origin': 'défaut'}
              for key, value in DEFAULTS[kind].items()}
    for row in registry.workflow_catalog_rows(kind):
        result[row['id']] = {'body': row['body'], 'version': row['version'], 'origin': 'catalogue'}
    return result


def personas(registry):
    return {key: item['body'] for key, item in catalog(registry, 'persona').items()}


def propose_catalog(registry, kind, entry_id, body, admissible=None):
    entries = catalog(registry, kind)
    after = VALIDATORS[kind](entry_id, body)
    current = entries.get(entry_id)
    warnings, unchecked = [], []
    if kind == 'persona':
        warnings, unchecked = _route_warnings({entry_id: after}, [entry_id], admissible)
    payload = {'kind': kind, 'id': entry_id, 'base_version': current['version'] if current else 0,
               'after': after, 'warnings': warnings, 'unchecked': unchecked}
    return dict(payload, before=current['body'] if current else None, sha256=digest(payload))


def apply_catalog(registry, kind, entry_id, body, sha256, admissible=None):
    proposal = propose_catalog(registry, kind, entry_id, body, admissible)
    if proposal['sha256'] != sha256:
        raise ValueError('sha256 périmé ou différent : relire la proposition avant de confirmer')
    registry.apply_workflow_catalog(kind, entry_id, proposal['base_version'], proposal['after'],
                                    proposal['sha256'], proposal['warnings'], proposal['unchecked'],
                                    proposal['before'])
    return proposal


def _persona_users(registry, persona_id):
    """Projets dont la copie enregistrée affecte ce persona (base ou phase)."""
    users = []
    for project in registry.list():
        row = registry.project_workflow_row(project['id'])
        if not row:
            continue
        body = row['body']
        tables = [body.get('base', {})] + list((body.get('phases') or {}).values())
        if any(table.get('orchestrator') == persona_id or persona_id in (table.get('steps') or {}).values()
               for table in tables):
            users.append(project['id'])
    return users


def propose_reset(registry, kind, entry_id):
    """Retrait d'une entrée enregistrée (#516) : retour au défaut livré, ou suppression
    d'une entrée ajoutée. Jamais bloquant : un persona encore affecté donne un
    avertissement nommant les projets concernés."""
    rows = {row['id']: row for row in registry.workflow_catalog_rows(kind)} if kind in KINDS else None
    if rows is None:
        raise ValueError(f'type de catalogue inconnu : {kind}')
    if entry_id not in rows:
        raise ValueError('rien à retirer : entrée non modifiée (défaut livré) ou inconnue')
    default = DEFAULTS[kind].get(entry_id)
    after = VALIDATORS[kind](entry_id, copy.deepcopy(default)) if default is not None else None
    warnings = []
    if kind == 'persona' and after is None:
        users = _persona_users(registry, entry_id)
        if users:
            warnings.append({'code': 'persona_encore_affecte', 'projects': users,
                             'message': 'persona supprimé mais encore affecté : réaffecter ces projets'})
    payload = {'kind': kind, 'id': entry_id, 'base_version': rows[entry_id]['version'],
               'action': 'retour_au_defaut' if after is not None else 'suppression', 'after': after,
               'warnings': warnings}
    return dict(payload, before=rows[entry_id]['body'], sha256=digest(payload))


def apply_reset(registry, kind, entry_id, sha256):
    proposal = propose_reset(registry, kind, entry_id)
    if proposal['sha256'] != sha256:
        raise ValueError('sha256 périmé ou différent : relire la proposition avant de confirmer')
    registry.remove_workflow_catalog(kind, entry_id, proposal['base_version'], proposal['sha256'],
                                     proposal['warnings'], proposal['before'])
    return proposal


# Libellés lisibles (#466 revue à l'écran 12/12, point 4) : l'UI n'affiche jamais un
# identifiant technique quand un libellé existe (choix d'agent, à valider).
ROLE_LABELS = {'chercheur': 'Recherche', 'architecte': 'Architecture', 'orchestrateur': 'Orchestration',
               'worker': 'Exécution', 'deterministe': 'Tests automatiques', 'relecteur': 'Relecture',
               'integrateur': 'Intégration', 'red_team': 'Attaque (red team)', 'operateur': 'Opérateur'}
SENTINEL_LABELS = {ORCHESTRATOR: 'Orchestrateur de la phase', RUNNER: 'Tests automatiques'}
BACKEND_LABELS = {'foundation-models': 'Modèle Apple local', 'codex': 'Codex', 'claude-code': 'Claude Code',
                  'claude-desktop': 'Claude Desktop', 'chatgpt': 'ChatGPT', 'metaai': 'Meta AI', 'dsh': 'Harness (DSH)',
                  'autoclaw': 'AutoClaw', 'antigravity-app': 'Antigravity (app)', 'antigravity-cli': 'Antigravity (CLI)',
                  'ironclaw': 'IronClaw', 'remote-ssh': 'Agent distant (SSH)', 'autoclaw-app': 'AutoClaw (app)', 'asi1': 'ASI1', 'asi1-mini': 'ASI1 mini'}


def usage(registry, kind):
    """{entrée: [noms de projets]} : qui utilise chaque persona ou gabarit (#477).
    Un projet sans copie enregistrée utilise les gabarits et affectations par défaut."""
    used = {}
    for project in registry.list():
        row = registry.project_workflow_row(project['id'])
        workflow = row['body'] if row else default_workflow()
        if kind in ('project_template', 'cycle_template'):
            keys = {workflow[kind].get('id')}
        else:
            tables = [workflow.get('base', {})] + list((workflow.get('phases') or {}).values())
            keys = {table.get('orchestrator') for table in tables}
            keys |= {value for table in tables for value in (table.get('steps') or {}).values()}
        for key in keys - {None, *SENTINELS}:
            used.setdefault(key, []).append(project['name'])
    return used


def schema():
    """Listes fermées dont l'UI a besoin pour éditer sans deviner (#516)."""
    return {'roles': list(ROLES), 'task_classes': list(TASK_CLASSES), 'kinds': list(KINDS),
            'backends': sorted(backend_registry.BACKENDS), 'routed_backends': list(backend_registry.ROUTED_BACKENDS),
            'sentinels': list(SENTINELS), 'role_labels': dict(ROLE_LABELS), 'sentinel_labels': dict(SENTINEL_LABELS),
            'backend_labels': {key: BACKEND_LABELS.get(key, key) for key in backend_registry.BACKENDS}, 'limits': {'routes': 10, 'phases': 30, 'steps': 40,
                                                     'name': 120, 'specialty': 500, 'instructions': 8000}}


# ---- Projet ----------------------------------------------------------------

def default_workflow():
    return {'project_template': copy.deepcopy(DEFAULT_PROJECT_TEMPLATE),
            'cycle_template': copy.deepcopy(DEFAULT_CYCLE_TEMPLATE),
            'current_phase': DEFAULT_PROJECT_TEMPLATE['phases'][0]['id'],
            'base': copy.deepcopy(DEFAULT_BASE), 'phases': {}}


def _assignee(value, known, label):
    if value is None:
        return None
    if value in SENTINELS or value in known:
        return value
    raise ValueError(f'{label} : persona inconnu {value!r}')


def validate_workflow(body, known_personas):
    if not isinstance(body, dict) or set(body) - {'project_template', 'cycle_template', 'current_phase', 'base', 'phases'}:
        raise ValueError('workflow : {project_template, cycle_template, current_phase, base, phases} attendu')
    for key in ('project_template', 'cycle_template'):
        if not isinstance(body.get(key), dict):
            raise ValueError(f'workflow : {key} (copie du gabarit) attendu')
    project_template = validate_project_template(body['project_template'].get('id'), body['project_template'])
    cycle_template = validate_cycle_template(body['cycle_template'].get('id'), body['cycle_template'])
    phase_ids = [phase['id'] for phase in project_template['phases']]
    step_ids = [step['id'] for step in cycle_template['steps']]
    current = body.get('current_phase')
    if current not in phase_ids:
        raise ValueError(f'phase courante inconnue : {current!r}')

    def table(raw, label, allow_runner_orchestrator=False):
        raw = raw or {}
        if not isinstance(raw, dict) or set(raw) - {'orchestrator', 'steps'}:
            raise ValueError(f'{label} : {{orchestrator, steps}} attendu')
        orchestrator = raw.get('orchestrator')
        if orchestrator in SENTINELS:
            raise ValueError(f'{label} : orchestrateur = persona du catalogue')
        steps = raw.get('steps') or {}
        if not isinstance(steps, dict) or set(steps) - set(step_ids):
            raise ValueError(f'{label} : étapes inconnues {sorted(set(steps) - set(step_ids))}')
        clean = {'steps': {key: _assignee(value, known_personas, f'{label}.{key}') for key, value in sorted(steps.items())}}
        if 'orchestrator' in raw:
            clean['orchestrator'] = _assignee(orchestrator, known_personas, f'{label}.orchestrator')
        return clean

    phases = body.get('phases') or {}
    if not isinstance(phases, dict) or set(phases) - set(phase_ids):
        raise ValueError(f'surcharges de phases inconnues : {sorted(set(phases) - set(phase_ids))}')
    return {'project_template': project_template, 'cycle_template': cycle_template, 'current_phase': current,
            'base': table(body.get('base'), 'base'),
            'phases': {key: table(value, f'phase {key}') for key, value in sorted(phases.items())}}


def effective(workflow, phase_id):
    """Table effective d'une phase : orchestrateur et étapes, avec l'origine de chaque affectation."""
    override = workflow['phases'].get(phase_id, {})
    if 'orchestrator' in override:
        orchestrator = {'persona': override['orchestrator'], 'origin': 'phase'}
    else:
        orchestrator = {'persona': workflow['base'].get('orchestrator'), 'origin': 'projet'}
    steps = {}
    for step in workflow['cycle_template']['steps']:
        if step['id'] in override.get('steps', {}):
            assigned, origin = override['steps'][step['id']], 'phase'
        else:
            assigned, origin = workflow['base']['steps'].get(step['id']), 'projet'
        persona = orchestrator['persona'] if assigned == ORCHESTRATOR else assigned
        steps[step['id']] = {'assigned': assigned, 'persona': persona, 'origin': origin, 'roles': step['roles']}
    return {'orchestrator': orchestrator, 'steps': steps}


def roles_held(table):
    """{persona: [rôles]} : rôles #307 tenus via les étapes affectées (droits dérivés de l'étape)."""
    held = {}
    if table['orchestrator']['persona']:
        held.setdefault(table['orchestrator']['persona'], set()).add('orchestrateur')
    for step in table['steps'].values():
        if step['persona']:
            held.setdefault(step['persona'], set()).update(step['roles'])
    return {key: sorted(value) for key, value in sorted(held.items())}


def _holders(table, role):
    return {step['persona'] for step in table['steps'].values() if step['persona'] and role in step['roles']}


def _route_warnings(known, used, admissible):
    """route_non_prouvee : jamais omis en silence ; sans source d'admissibilité, contrôle « non évalué »."""
    if admissible is None:
        return [], ['route_non_prouvee']
    warnings = []
    for persona_id in sorted(set(used)):
        persona = known.get(persona_id)
        if persona and not any(admissible(route) for route in persona['routes']):
            warnings.append({'code': 'route_non_prouvee', 'scope': 'persona', 'persona': persona_id,
                             'message': f'aucune route admissible dans la chaîne de {persona_id}'})
    return warnings, []


def warnings(workflow, known, admissible=None):
    """(avertissements triés, contrôles non évalués). N'empêche jamais d'appliquer (Q3)."""
    result, used = [], set()
    pairs = (('relecteur', 'sod_auteur_relecteur'), ('deterministe', 'sod_auteur_verificateur'),
             ('integrateur', 'sod_auteur_integrateur'))
    for phase in workflow['project_template']['phases']:
        pid = phase['id']
        table = effective(workflow, pid)
        if not table['orchestrator']['persona']:
            result.append({'code': 'phase_sans_orchestrateur', 'scope': 'phase', 'phase': pid,
                           'message': f'phase {pid} sans orchestrateur'})
        for sid, step in table['steps'].items():
            if not step['persona']:
                result.append({'code': 'etape_sans_persona', 'scope': 'étape', 'phase': pid, 'step': sid,
                               'message': f'phase {pid}, étape {sid} sans persona'})
            elif step['persona'] not in SENTINELS:
                used.add(step['persona'])
        if table['orchestrator']['persona']:
            used.add(table['orchestrator']['persona'])
        authors = _holders(table, 'worker')
        for role, code in pairs:
            for persona_id in sorted(authors & _holders(table, role)):
                result.append({'code': code, 'scope': 'phase', 'phase': pid, 'persona': persona_id,
                               'message': f'phase {pid} : {persona_id} est auteur et {role}'})
    routes, unchecked = _route_warnings(known, used, admissible)
    result.extend(routes)
    result.sort(key=lambda item: (item['code'], item.get('phase', ''), item.get('step', ''), item.get('persona', '')))
    return result, unchecked


def show(registry, project_id, admissible=None):
    if registry.get(project_id) is None:
        raise ValueError('Unknown project')
    row = registry.project_workflow_row(project_id)
    workflow = row['body'] if row else default_workflow()
    known = personas(registry)
    found, unchecked = warnings(workflow, known, admissible)
    tables = {phase['id']: effective(workflow, phase['id']) for phase in workflow['project_template']['phases']}
    return {'project_id': project_id, 'stored': row is not None, 'version': row['version'] if row else 0,
            'sha256': row['sha256'] if row else None, 'workflow': workflow, 'effective': tables,
            'roles': {key: roles_held(value) for key, value in tables.items()},
            'warnings': found, 'unchecked': unchecked}


def propose_workflow(registry, project_id, body, admissible=None):
    if registry.get(project_id) is None:
        raise ValueError('Unknown project')
    known = personas(registry)
    after = validate_workflow(body, known)
    row = registry.project_workflow_row(project_id)
    found, unchecked = warnings(after, known, admissible)
    payload = {'project_id': project_id, 'base_version': row['version'] if row else 0,
               'after': after, 'warnings': found, 'unchecked': unchecked}
    return dict(payload, before=row['body'] if row else None, sha256=digest(payload))


def apply_workflow(registry, project_id, body, sha256, admissible=None):
    """Applique si le sha256 confirmé est celui de la proposition recalculée ; version re-vérifiée sous verrou."""
    proposal = propose_workflow(registry, project_id, body, admissible)
    if proposal['sha256'] != sha256:
        raise ValueError('sha256 périmé ou différent : relire la proposition avant de confirmer')
    registry.apply_project_workflow(project_id, proposal['base_version'], proposal['after'], proposal['sha256'],
                                    proposal['warnings'], proposal['unchecked'], proposal['before'])
    return proposal
