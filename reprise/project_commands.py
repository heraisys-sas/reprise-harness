"""Command-line access to the local project registry."""
import argparse
import json
import os
from pathlib import Path
import sqlite3

from app_paths import state_directory
from project_registry import ProjectRegistry
import project_workflow
import project_kanban

ACTIVITY_PREFIX = 'reprise-activity: '  # stderr, une ligne par étape ; lu par RepriseCLI.activityPrefix (#725)
WORKFLOW_COMMANDS = ('project-workflow-show', 'project-workflow-propose', 'project-workflow-apply',
                     'catalog-list', 'catalog-propose', 'catalog-apply', 'catalog-reset-propose',
                     'catalog-reset-apply', 'catalog-schema')


def _body(args):
    if bool(args.body) == bool(args.body_file):
        raise ValueError('--body ou --body-file attendu')
    if args.body_file == '-':
        import sys
        return json.loads(sys.stdin.read())
    return json.loads(Path(args.body_file).read_text(encoding='utf-8') if args.body_file else args.body)


def project_kanban_errors():
    import reprise_gh
    return reprise_gh.GhError


def kanban_board(registry, project_id, phase=None, deep=False, actor='operator'):
    """Kanban lu via reprise_gh (op read, audité) ; dépôt = origin local du projet, colonnes = son gabarit."""
    import contextlib
    import io
    import sys
    import project_registry
    import reprise_gh
    import reprise_gh_pulls
    project = registry.get(project_id)
    if project is None:
        raise ValueError('Unknown project')
    if (project.get('workspace_kind') or 'git') != 'git':
        raise ValueError("Le Kanban GitHub n'est disponible que pour un projet Git.")
    workflow = project_workflow.show(registry, project_id)['workflow']
    if phase is not None:
        phase_ids = [item['id'] for item in workflow['project_template']['phases']]
        if phase not in phase_ids:
            raise ValueError(f'phase inconnue : {phase!r}')
    repo = project_kanban.repo_from_origin(
        project_registry._git_origin(project['source_repository'], 'Source repository'))
    who = reprise_gh_pulls.identity(actor, None, None, None)
    stderr_buf = io.StringIO()
    with contextlib.redirect_stderr(stderr_buf):
        board = project_kanban.read_board(
            lambda path: reprise_gh.request(actor, 'GET', path, op='read', repo=repo)[1],
            repo, workflow['cycle_template']['steps'], workflow['project_template']['phases'], phase=phase, deep=deep,
            ci_state=lambda sha: reprise_gh_pulls.ci_state(who, repo, sha)[0],
            linked_branches=lambda node: reprise_gh.linked_branches(actor, repo, node))
    captured = stderr_buf.getvalue()
    warnings = list(dict.fromkeys(line.strip() for line in captured.splitlines() if line.strip()))
    if captured:
        sys.stderr.write(captured)
    return {'project_id': project_id, 'repo': repo, **board, **({'warnings': warnings} if warnings else {})}


def kanban_move(registry, project_id, number, field, target, sha256=None, actor='operator', presence=False,
                confirmer=None):
    """Proposition (sans sha256) ou application confirmée d'un déplacement, via reprise_gh."""
    import project_registry
    import reprise_gh
    project = registry.get(project_id)
    if project is None:
        raise ValueError('Unknown project')
    if (project.get('workspace_kind') or 'git') != 'git':
        raise ValueError("Le Kanban GitHub n'est disponible que pour un projet Git.")
    repo = project_kanban.repo_from_origin(
        project_registry._git_origin(project['source_repository'], 'Source repository'))
    workflow = project_workflow.show(registry, project_id)['workflow']
    allowed = [item['id'] for item in (workflow['cycle_template']['steps'] if field == 'etape'
                                       else workflow['project_template']['phases'])]
    # Ecriture operateur : terminal, ou presence confirmee pour ce sha256 (#438) ; jamais contourne.
    auth = 'tty' if reprise_gh._isatty() else 'no_tty'
    read = lambda n: reprise_gh.get_issue(actor, repo, n, auth=auth)
    if sha256 is None:
        return {'repo': repo, 'applied': False, **project_kanban.propose_move(read(number), field, target, allowed)}
    import operator_presence
    # Proposition relue avant toute demande de confirmation : une empreinte périmée ne déclenche aucun dialogue.
    if project_kanban.propose_move(read(number), field, target, allowed)['sha256'] != sha256:
        raise ValueError('proposition périmée : relancer la proposition')
    auth = operator_presence.write_auth(sha256, f"Reprise : déplacer l'issue #{number} vers {field} « {target} » sur {repo}",
                                        presence, reprise_gh._isatty,
                                        confirmer or operator_presence.confirm)
    done = project_kanban.apply_move(read, lambda n, labels: reprise_gh.add_labels(actor, repo, n, labels, auth=auth),
                                     lambda n, name: reprise_gh.remove_label(actor, repo, n, name, auth=auth),
                                     number, field, target, allowed, sha256)
    return {'repo': repo, 'applied': True, **done}


def _pilotage_sender(registry, args):
    """Expéditeur de pilotage-send : voie opérateur #441 si un profil est donné, sinon refus nommé."""
    import operator_delegate
    import pilotage
    if not args.profile:
        return lambda proposal, text: {'status': 'refused', 'code': 'profil_requis', 'backend': None,
                                       'message': "Choisissez le profil Harness dont l'intégration autorise l'envoi."}
    project = next((p for p in registry.list() if p.get('id') == args.project_id), None)
    root = (project or {}).get('root_path')
    try:
        grant = operator_delegate.grants(operator_delegate.load_manifest(args.home, args.profile))
    except operator_delegate.Refused as refused:
        payload = refused.payload()
        return lambda proposal, text: {'status': 'refused', 'code': payload['code'], 'message': payload['message'],
                                       'backend': None}
    if not root or not Path(root).is_dir():
        return lambda proposal, text: {'status': 'refused', 'code': 'projet_absent', 'backend': None,
                                       'message': 'Dossier du projet introuvable : ' + str(root)}
    return pilotage.delegate_sender(root, grant, attempt=args.attempt, message_id=args.message_id,
                                    thread_id=args.thread_id)


def main(root, argv):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('project-list')
    create = commands.add_parser('project-create')
    create.add_argument('--name', required=True)
    create.add_argument('--root', required=True)
    create.add_argument('--source', help='dépôt Git source (obligatoire pour --kind git)')
    create.add_argument('--kind', choices=('git', 'folder'), default='git',
                        help='type de projet : git (défaut) ou folder (hors Git, #885)')
    create.add_argument('--encrypted', action='store_true',
                        help='marquer l\'espace principal comme sensible/chiffré (--kind folder)')
    space_add = commands.add_parser('project-space-add', help='ajouter/mettre à jour un espace typé (#885)')
    space_add.add_argument('--project-id', required=True)
    space_add.add_argument('--name', required=True)
    space_add.add_argument('--kind', choices=('git', 'folder', 'external'), required=True)
    space_add.add_argument('--path', required=True)
    space_add.add_argument('--encrypted', action='store_true')
    space_rm = commands.add_parser('project-space-remove', help='retirer un espace nommé (#885)')
    space_rm.add_argument('--project-id', required=True)
    space_rm.add_argument('--name', required=True)
    manifest = commands.add_parser('project-manifest', help='manifeste SHA-256 d\'un projet ou espace folder (#885)')
    manifest.add_argument('--project-id', required=True)
    manifest.add_argument('--space', help='nom de l\'espace (défaut : dossier principal)')
    rename = commands.add_parser('project-rename')
    rename.add_argument('--project-id', required=True)
    rename.add_argument('--name', required=True)
    associate = commands.add_parser('project-associate')
    associate.add_argument('--project-id', required=True)
    associate.add_argument('--harness', required=True)
    associate.add_argument('--workspace', required=True)
    verify = commands.add_parser('project-verify-set', help='déclarer la commande de vérification (#327)')
    verify.add_argument('--project-id', required=True)
    verify_group = verify.add_mutually_exclusive_group(required=True)
    verify_group.add_argument('--config', help='JSON {full, cwd, base, targeted, timeouts}')
    verify_group.add_argument('--config-file', help='fichier JSON ou - (stdin)')
    verify_group.add_argument('--clear', action='store_true')
    # #416 : affectations par phase et catalogue (propositions scellées par sha256).
    show = commands.add_parser('project-workflow-show', help='phases, affectations effectives, avertissements')
    show.add_argument('--project-id', required=True)
    for name in ('project-workflow-propose', 'project-workflow-apply'):
        sub = commands.add_parser(name)
        sub.add_argument('--project-id', required=True)
        sub.add_argument('--body')
        sub.add_argument('--body-file')
        if name.endswith('apply'):
            sub.add_argument('--sha256', required=True)
    kanban = commands.add_parser('project-kanban', help='kanban des issues, lecture seule (#418)')
    kanban.add_argument('--project-id', required=True)
    kanban.add_argument('--phase')
    kanban.add_argument('--deep', action='store_true', help='lit aussi branches liées et agent-claim (une requête par issue)')
    move = commands.add_parser('project-kanban-move', help='propose puis applique un déplacement de carte (#419)')
    move.add_argument('--project-id', required=True)
    move.add_argument('--issue', type=int, required=True)
    move.add_argument('--field', choices=('etape', 'phase'), default='etape')
    move.add_argument('--to', required=True)
    move.add_argument('--sha256', help='confirme la proposition (sinon : proposition seule, aucune écriture)')
    move.add_argument('--confirm-presence', action='store_true',
                      help='hors terminal : confirmer par Touch ID / mot de passe macOS (#438)')
    for name in ('pilotage-propose', 'pilotage-send'):
        sub = commands.add_parser(name, help='carte Pilotage (#421) ; demande en JSON {"text": ..., "request"?: ...} sur stdin')
        sub.add_argument('--project-id', required=True)
        sub.add_argument('--step')
        sub.add_argument('--phase')
        sub.add_argument('--scope', default='projet')
        if name == 'pilotage-send':
            sub.add_argument('--sha256', required=True)
            sub.add_argument('--profile', help='profil Harness dont l\'intégration fournit les autorisations (#441)')
            sub.add_argument('--home', default=os.environ.get('DSH_HOME') or str(Path.home() / '.dsh'))
            sub.add_argument('--attempt', type=int, default=1, help='« Renvoyer » après un refus : tentative suivante')
            sub.add_argument('--message-id', help='identifiant du message du chat : une demande par message, même à texte égal')
            sub.add_argument('--thread-id', help='conversation du backend à poursuivre (thread_id rendu par delegate-receipt --view answer)')
    config = commands.add_parser('pilotage-config-apply', help='applique un réglage proposé par pilotage-propose ; {"request"} sur stdin (#812)')
    config.add_argument('--project-id', required=True)
    config.add_argument('--sha256', required=True)
    routes = commands.add_parser('persona-routes', help='caractéristiques des routes et routage automatique (#417)')
    routes_group = routes.add_mutually_exclusive_group(required=True)
    routes_group.add_argument('--persona')
    routes_group.add_argument('--all', action='store_true',
                              help='retourner la synthèse des routes de tous les personas en un seul appel')
    listing = commands.add_parser('catalog-list', help='personas et gabarits du catalogue Modèles')
    listing.add_argument('--kind', choices=project_workflow.KINDS, required=True)
    for name in ('catalog-propose', 'catalog-apply'):
        sub = commands.add_parser(name)
        sub.add_argument('--kind', choices=project_workflow.KINDS, required=True)
        sub.add_argument('--id', required=True)
        sub.add_argument('--body')
        sub.add_argument('--body-file')
        if name.endswith('apply'):
            sub.add_argument('--sha256', required=True)
    for name in ('catalog-reset-propose', 'catalog-reset-apply'):
        sub = commands.add_parser(name, help="retour au défaut livré, ou suppression d'une entrée ajoutée (#516)")
        sub.add_argument('--kind', choices=project_workflow.KINDS, required=True)
        sub.add_argument('--id', required=True)
        if name.endswith('apply'):
            sub.add_argument('--sha256', required=True)
    commands.add_parser('catalog-schema', help="listes fermées pour l'édition : rôles, backends, classes (#516)")
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        state = state_directory(Path(root))
        with ProjectRegistry(state) as registry:
            if args.command == 'project-list':
                result = {'status': 'ok', 'projects': registry.list()}
            elif args.command == 'project-create':
                result = {'status': 'ok', 'project': registry.create(
                    args.name, args.root, args.source, workspace_kind=args.kind, encrypted=args.encrypted)}
            elif args.command == 'project-space-add':
                result = {'status': 'ok', 'project': registry.set_space(
                    args.project_id,
                    {'name': args.name, 'kind': args.kind, 'path_or_uri': args.path, 'encrypted': args.encrypted},
                )}
            elif args.command == 'project-space-remove':
                result = {'status': 'ok', 'project': registry.remove_space(args.project_id, args.name)}
            elif args.command == 'project-manifest':
                import super_team_model
                project = registry.get(args.project_id)
                if project is None:
                    raise ValueError('Unknown project')
                if args.space:
                    found = next((s for s in project.get('spaces', []) if s['name'] == args.space), None)
                    if found is None:
                        raise ValueError('Unknown space')
                    if found['kind'] != 'folder':
                        raise ValueError('Manifeste SHA-256 disponible pour les espaces folder uniquement')
                    target = found['path_or_uri']
                else:
                    target = project['root_path']
                data = super_team_model.manifest_folder(target)
                result = {
                    'status': 'ok',
                    'project_id': args.project_id,
                    'space': args.space,
                    'root': target,
                    'file_count': len(data['files']),
                    'folder_sha256': data['folder_sha256'],
                    'files': data['files'][:200],
                    'truncated': len(data['files']) > 200,
                }
            elif args.command == 'project-verify-set':
                if args.clear:
                    config = None
                elif args.config_file == '-':
                    import sys
                    config = json.loads(sys.stdin.read())
                elif args.config_file:
                    config = json.loads(Path(args.config_file).read_text(encoding='utf-8'))
                else:
                    config = json.loads(args.config)
                result = {'status': 'ok', 'project': registry.set_verify(args.project_id, config)}
            elif args.command == 'project-workflow-show':
                result = {'status': 'ok', **project_workflow.show(registry, args.project_id)}
            elif args.command == 'project-workflow-propose':
                result = {'status': 'ok', 'proposal': project_workflow.propose_workflow(registry, args.project_id, _body(args))}
            elif args.command == 'project-workflow-apply':
                result = {'status': 'ok', 'applied': project_workflow.apply_workflow(registry, args.project_id, _body(args), args.sha256)}
            elif args.command == 'project-kanban':
                result = {'status': 'ok', **kanban_board(registry, args.project_id, args.phase, args.deep)}
            elif args.command == 'project-kanban-move':
                result = {'status': 'ok', **kanban_move(registry, args.project_id, args.issue, args.field, args.to,
                                                        args.sha256, presence=args.confirm_presence)}
            elif args.command in ('pilotage-propose', 'pilotage-send'):
                import sys
                import pilotage
                body = json.load(sys.stdin)  # jamais en argv : la demande peut contenir un secret
                text = body.get('text')
                personas = project_workflow.catalog(registry, 'persona')
                fresh = pilotage.itinerary(project_workflow.show(registry, args.project_id), personas, text, args.step,
                                           args.scope, args.phase, body.get('request'))
                if args.command == 'pilotage-propose':
                    import pilotage_config
                    import pilotage_tools
                    request = body.get('request') or text
                    result = {'status': 'ok', **fresh, 'tool': pilotage_tools.choose(request),
                              'resumes': pilotage_tools.resumes(request), 'kind': pilotage_tools.kind(request),
                              'config': pilotage_config.propose(registry, args.project_id, request)}
                else:
                    import operator_delegate
                    import dsh_expert
                    operator_delegate.unwind_on_sigterm()  # bouton Arrêter du chat
                    dsh_expert.on_activity = lambda text: print(ACTIVITY_PREFIX + text, file=sys.stderr, flush=True)
                    # Le fil poursuivi a déjà reçu les consignes du persona.
                    question = text if args.thread_id else pilotage.with_instructions(
                        personas, fresh['proposal']['persona'], text)
                    if fresh['proposal']['recipient']:
                        import pilotage_tools
                        question = pilotage_tools.RECIPIENT_NOTE + question
                    result = {'status': 'ok', 'send': pilotage.send(fresh, args.sha256, question,
                                                                    _pilotage_sender(registry, args))}
            elif args.command == 'pilotage-config-apply':
                import sys
                import pilotage_config
                result = {'status': 'ok', **pilotage_config.apply(registry, args.project_id, json.load(sys.stdin).get('request'), args.sha256)}
            elif args.command == 'persona-routes':
                import persona_routing
                personas = project_workflow.catalog(registry, 'persona')
                db = persona_routing.connect_ro(state)
                try:
                    if args.all:
                        result = {'status': 'ok',
                                  'routes': {pid: persona_routing.persona_routes(db, entry['body'])
                                             for pid, entry in sorted(personas.items())}}
                    else:
                        if args.persona not in personas:
                            raise ValueError('Unknown persona')
                        result = {'status': 'ok', 'persona': args.persona,
                                  **persona_routing.persona_routes(db, personas[args.persona]['body'])}
                finally:
                    if db is not None:
                        db.close()
            elif args.command == 'catalog-list':
                result = {'status': 'ok', 'kind': args.kind, 'entries': project_workflow.catalog(registry, args.kind),
                          'defaults': sorted(project_workflow.DEFAULTS[args.kind]),
                          'usage': project_workflow.usage(registry, args.kind)}
            elif args.command == 'catalog-propose':
                result = {'status': 'ok', 'proposal': project_workflow.propose_catalog(registry, args.kind, args.id, _body(args))}
            elif args.command == 'catalog-apply':
                result = {'status': 'ok', 'applied': project_workflow.apply_catalog(registry, args.kind, args.id, _body(args), args.sha256)}
            elif args.command == 'catalog-reset-propose':
                result = {'status': 'ok', 'proposal': project_workflow.propose_reset(registry, args.kind, args.id)}
            elif args.command == 'catalog-reset-apply':
                result = {'status': 'ok', 'applied': project_workflow.apply_reset(registry, args.kind, args.id, args.sha256)}
            elif args.command == 'catalog-schema':
                result = {'status': 'ok', **project_workflow.schema()}
            elif args.command == 'project-rename':
                result = {'status': 'ok', 'project': registry.rename(args.project_id, args.name)}
            else:
                result = {'status': 'ok', 'project': registry.associate_workspace(args.project_id, args.harness, args.workspace)}
    except (OSError, RuntimeError, ValueError, sqlite3.Error, project_kanban_errors()) as error:
        code = getattr(error, 'code', None)
        print(json.dumps({'status': 'refused', 'message': str(error), **({'code': code} if isinstance(code, str) else {})},
                         ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0
