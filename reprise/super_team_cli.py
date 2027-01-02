"""#653 lot 3 (Lot D) : CLI `reprise super-team ...` (hors base d'état, zéro appel réseau/LLM).

Expose les briques livrées (`super_team_model`, `super_team_runner`, `super_team_lanes`,
`super_team_ship`) avec entrées JSON sur fichier ou stdin (jamais de secret en argv) et
sortie JSON stricte sur stdout.

Codes de sortie :
- 0 : succès (ou vote `council-vote` dépouillé, `tie` porté par le JSON) ;
- 1 : refus / garde non satisfaite (`preflight`, `lanes-plan`, `lanes-scope`,
  `panel-eval`, `signoff-verify`) ou erreur d'entrée / G1 / G3 ;
- 2 : erreur de syntaxe CLI (`argparse`).

Compatible Python 3.9. Les messages d'erreur sont masqués par `secret_patterns.redact` (G2).
"""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import sys

import operator_presence
import secret_patterns
import super_team_dispatch
import super_team_lanes
import super_team_model
import super_team_runner
import super_team_ship


def _reject_json_constant(token):
    raise ValueError('JSON invalide : constante non standard refusée (%s)' % token)


def _read_json(source):
    if source == '-':
        raw = sys.stdin.read()
    else:
        raw = Path(source).read_text(encoding='utf-8')
    try:
        return json.loads(raw, parse_constant=_reject_json_constant)
    except json.JSONDecodeError as exc:
        raise ValueError('JSON invalide (%s)' % exc.msg) from None


def _require_object(payload, label='input'):
    if not isinstance(payload, dict):
        raise ValueError(label + ': object JSON attendu')
    return payload


def _emit(payload, exit_code=0):
    print(json.dumps(payload, ensure_ascii=False, allow_nan=False))
    return exit_code


def _build_parser():
    parser = argparse.ArgumentParser(
        prog='reprise super-team',
        description='Primitives Super Team (#653) : préflight G1, panel, council, lanes, archive et signoff.',
    )
    sub = parser.add_subparsers(dest='command', required=True)

    tpl = sub.add_parser('templates', help='lister les gabarits multi-domaines livrés')
    tpl_group = tpl.add_mutually_exclusive_group()
    tpl_group.add_argument('--domain', choices=tuple(super_team_model.DOMAIN_TEMPLATES))
    tpl_group.add_argument('--all', action='store_true',
                           help='retourner le résumé et le détail complet de tous les domaines en un seul appel')

    exp = sub.add_parser('export-workflow',
                         help='convertir un gabarit Super Team en gabarits compatibles avec project-workflow (#883)')
    exp.add_argument('--domain', required=True, choices=tuple(super_team_model.DOMAIN_TEMPLATES))

    pol = sub.add_parser('policy', help='calculer la politique de sortie effective (no_blocker / all_approve)')
    pol.add_argument('--domain', required=True, choices=tuple(super_team_model.DOMAIN_TEMPLATES))
    pol.add_argument('--phase')
    pol.add_argument('--deliverable', action='append', default=[])

    man = sub.add_parser('manifest', help='manifeste SHA-256 lecture seule d\'un dossier hors Git')
    man.add_argument('--dir', required=True)

    pf = sub.add_parser('preflight', help='préflight G1 agrégé (exit 1 si refusé)')
    pf.add_argument('--input', default='-', help='fichier JSON ou - (stdin)')
    pf.add_argument('--allow-paid', action='store_true')

    pr = sub.add_parser('panel-requests', help='construire les requêtes fresh_context d\'un review_panel')
    pr.add_argument('--input', default='-')

    pe = sub.add_parser('panel-eval', help='évaluer un review_panel et sceller report_sha256 (exit 1 si non validé)')
    pe.add_argument('--input', default='-')

    ca = sub.add_parser('council-anonymise', help='anonymiser les propositions d\'un council (SHA-256 déterministe)')
    ca.add_argument('--input', default='-')

    cv = sub.add_parser('council-vote', help='dépouiller un blind_vote et signaler toute égalité')
    cv.add_argument('--input', default='-')

    lp = sub.add_parser('lanes-plan', help='vérifier statiquement la disjonction des couloirs')
    lp.add_argument('--input', default='-')

    ls = sub.add_parser('lanes-scope', help='contrôle post-tour de périmètre d\'un couloir (exit 1 si violation)')
    ls.add_argument('--input', default='-')

    ld = sub.add_parser('lanes-diff', help='chemins modifiés entre deux manifestes JSON de dossier')
    ld.add_argument('--before', required=True)
    ld.add_argument('--after', required=True)

    ar = sub.add_parser('archive', help='exporter une archive ZIP déterministe en lecture seule (0444)')
    ar.add_argument('--source-dir', required=True)
    ar.add_argument('--output', required=True)
    ar.add_argument('--verdicts-file')
    ar.add_argument('--metadata-file')

    sr = sub.add_parser('signoff-request', help='créer une demande operator_signoff liée à target_sha256')
    sr.add_argument('--input', default='-')

    rec = sub.add_parser('signoff-record', help='enregistrer une décision operator_signoff explicite (G3)')
    rec.add_argument('--input', default='-')
    rec.add_argument('--confirm-presence', action='store_true',
                     help='hors terminal : confirmer par Touch ID / mot de passe macOS (#438)')

    sv = sub.add_parser('signoff-verify', help='vérifier un operator_signoff contre expected-sha256 (exit 1 si invalide)')
    sv.add_argument('--input', default='-')
    sv.add_argument('--expected-sha256', required=True)

    for exec_name, exec_help in (
        ('execute-panel', 'exécuter un review_panel en parallèle (préflight G1 strict, #886)'),
        ('execute-council', 'exécuter un council anonyme + blind_vote en parallèle (#886)'),
        ('execute-lanes', 'exécuter des couloirs disjoints en parallèle + contrôle post-tour (#886)'),
    ):
        ex = sub.add_parser(exec_name, help=exec_help)
        ex.add_argument('--project-id', help='projet suivi (obligatoire hors --dry-run)')
        ex.add_argument('--profile', help='profil Harness autorisant la voie opérateur (#441)')
        ex.add_argument('--home', default=os.environ.get('DSH_HOME') or str(Path.home() / '.dsh'))
        ex.add_argument('--input', default='-', help='fichier JSON ou - (stdin)')
        ex.add_argument('--dry-run', action='store_true', help='préflight G1 et planification seule, aucune inférence')
        ex.add_argument('--run-id', help='suffixe unique de request_key pour cette exécution')
        ex.add_argument('--wait-seconds', type=int, default=180)

    return parser


def _dispatch(args):
    cmd = args.command
    if cmd == 'templates':
        if args.domain:
            return _emit({
                'domain': args.domain,
                'template': copy.deepcopy(super_team_model.DOMAIN_TEMPLATES[args.domain]),
                'roles': copy.deepcopy(super_team_model.DOMAIN_ROLES[args.domain]),
            })
        domains = {
            name: {
                'name': tpl['name'],
                'ship_policy': tpl['ship_policy'],
                'spaces': [s['name'] for s in tpl['spaces']],
                'steps': [s['id'] for s in tpl['steps']],
            }
            for name, tpl in super_team_model.DOMAIN_TEMPLATES.items()
        }
        if args.all:
            return _emit({
                'domains': domains,
                'details': {
                    name: {
                        'domain': name,
                        'template': copy.deepcopy(tpl),
                        'roles': copy.deepcopy(super_team_model.DOMAIN_ROLES[name]),
                    }
                    for name, tpl in super_team_model.DOMAIN_TEMPLATES.items()
                },
            })
        return _emit({'domains': domains})

    if cmd == 'export-workflow':
        import project_workflow
        return _emit({'status': 'ok', **project_workflow.super_team_to_workflow(args.domain)})

    if cmd == 'policy':
        return _emit({
            'domain': args.domain,
            'phase': args.phase,
            'deliverables': args.deliverable,
            'ship_policy': super_team_model.ship_policy(args.domain, phase=args.phase, deliverables=args.deliverable),
        })

    if cmd == 'manifest':
        return _emit(super_team_model.manifest_folder(args.dir))

    if cmd == 'preflight':
        raw = _read_json(args.input)
        if isinstance(raw, dict):
            assignments = raw.get('assignments')
        else:
            assignments = raw
        result = super_team_runner.preflight_billing(assignments, allow_paid=args.allow_paid)
        return _emit(result, 0 if result['ok'] else 1)

    if cmd == 'panel-requests':
        data = _require_object(_read_json(args.input))
        requests = super_team_runner.build_review_panel_requests(
            data.get('panel_spec'),
            data.get('assignments'),
            data.get('operator_request_verbatim'),
            acceptance_criteria=data.get('acceptance_criteria', ()),
            artifacts=data.get('artifacts', ()),
            prior_stage_refs=data.get('prior_stage_refs', ()),
            cycle=data.get('cycle', 1),
            seen_thread_ids=data.get('seen_thread_ids', ()),
        )
        return _emit({'requests': requests})

    if cmd == 'panel-eval':
        data = _require_object(_read_json(args.input))
        report = super_team_runner.evaluate_panel(
            data.get('policy'),
            data.get('reviews'),
            cycle=data.get('cycle', 1),
            max_cycles=data.get('max_cycles', super_team_model.MAX_CYCLES),
            prior_thread_ids=data.get('prior_thread_ids', ()),
        )
        return _emit(report, 0 if report['passed'] else 1)

    if cmd == 'council-anonymise':
        data = _require_object(_read_json(args.input))
        return _emit(super_team_runner.anonymise_proposals(data.get('proposals'), seed=data.get('seed')))

    if cmd == 'council-vote':
        data = _require_object(_read_json(args.input))
        return _emit(super_team_runner.tally_blind_vote(data.get('mapping'), data.get('votes')))

    if cmd == 'lanes-plan':
        data = _require_object(_read_json(args.input))
        return _emit(super_team_lanes.plan_lanes(data.get('lane_specs'), data.get('assignments')))

    if cmd == 'lanes-scope':
        data = _require_object(_read_json(args.input))
        result = super_team_lanes.check_post_turn_scope(
            data.get('lane_id'),
            data.get('allowed_paths'),
            data.get('touched_paths'),
            prohibited=data.get('prohibited', ()),
        )
        return _emit(result, 0 if result['ok'] else 1)

    if cmd == 'lanes-diff':
        before = _read_json(args.before)
        after = _read_json(args.after)
        return _emit({'touched_paths': super_team_lanes.diff_folder_manifests(before, after)})

    if cmd == 'archive':
        verdicts = _read_json(args.verdicts_file) if args.verdicts_file else ()
        metadata = _read_json(args.metadata_file) if args.metadata_file else None
        return _emit(super_team_ship.build_export_archive(
            args.source_dir,
            args.output,
            verdicts=verdicts,
            metadata=metadata,
        ))

    if cmd == 'signoff-request':
        data = _require_object(_read_json(args.input))
        return _emit(super_team_ship.create_signoff_request(
            data.get('target_sha256'),
            scope=data.get('scope'),
            action=data.get('action'),
            deliverables=data.get('deliverables', ()),
            verdict_sha256s=data.get('verdict_sha256s', ()),
            requested_by=data.get('requested_by', 'lead'),
            external_or_irreversible=data.get('external_or_irreversible', True),
        ))

    if cmd == 'signoff-record':
        data = _require_object(_read_json(args.input))
        for required_key in ('request', 'decision', 'actor', 'authority_rank'):
            if required_key not in data:
                raise ValueError('signoff-record: champ obligatoire manquant (%s)' % required_key)
        # Valider forme, scellement et rang AVANT toute demande Touch ID / mot de passe (#438).
        req_sha = super_team_ship.validate_signoff_request(data['request'])
        if data['authority_rank'] != 'operator':
            raise PermissionError('operator_signoff: authority_rank "operator" required')
        if not isinstance(data['decision'], str) or data['decision'] not in ('approved', 'rejected'):
            raise ValueError('decision: must be "approved" or "rejected"')
        auth = operator_presence.write_auth(
            req_sha,
            'Reprise : signer operator_signoff (%s) pour %s' % (data['decision'], data['request']['action']),
            args.confirm_presence,
            lambda: args.input != '-' and sys.stdin.isatty(),
            confirmer=operator_presence.confirm,
        )
        if auth not in ('tty', operator_presence.AUTH):
            raise PermissionError(
                'operator_signoff: présence opérateur ou terminal interactif requis (--confirm-presence)')
        return _emit(super_team_ship.record_operator_signoff(
            data['request'],
            decision=data['decision'],
            actor=data['actor'],
            authority_rank=data['authority_rank'],
            reason=data.get('reason'),
            signed_at=data.get('signed_at'),
        ))

    if cmd == 'signoff-verify':
        record = _read_json(args.input)
        ok, errors = super_team_ship.verify_operator_signoff(record, expected_target_sha256=args.expected_sha256)
        return _emit({'ok': ok, 'errors': errors}, 0 if ok else 1)

    if cmd in ('execute-panel', 'execute-council', 'execute-lanes'):
        data = _require_object(_read_json(args.input))
        dispatcher = None
        target_dir = None
        workspace_kind = 'folder'
        if not args.dry_run:
            if not args.project_id:
                raise ValueError('--project-id requis hors --dry-run')
            import app_paths
            import operator_delegate
            from project_registry import ProjectRegistry
            state = app_paths.state_directory(Path(__file__).resolve().parent)
            with ProjectRegistry(state, read_only=True) as registry:
                project = registry.get(args.project_id)
            if project is None:
                raise ValueError('Unknown project')
            workspace_kind = project.get('workspace_kind') or 'git'
            target_dir = project['root_path']
            profile = args.profile
            if not profile:
                found = operator_delegate.profiles(args.home)
                if len(found) == 1:
                    profile = found[0]['profile']
                elif any(item['profile'] == 'desktop' for item in found):
                    profile = 'desktop'
                else:
                    raise ValueError('--profile requis (plusieurs ou aucun profil Harness trouvé)')
            grant = operator_delegate.grants(operator_delegate.load_manifest(args.home, profile))
            dispatcher = super_team_dispatch.make_operator_dispatcher(
                project['root_path'], grant, run_id=args.run_id, wait_seconds=args.wait_seconds)
        if cmd == 'execute-panel':
            result = super_team_dispatch.execute_panel(
                data.get('panel_spec'), data.get('assignments'), data.get('operator_request_verbatim'),
                dispatcher=dispatcher,
                acceptance_criteria=data.get('acceptance_criteria', ()),
                artifacts=data.get('artifacts', ()),
                prior_stage_refs=data.get('prior_stage_refs', ()),
                cycle=data.get('cycle', 1),
                seen_thread_ids=data.get('seen_thread_ids', ()),
                dry_run=args.dry_run,
            )
        elif cmd == 'execute-council':
            result = super_team_dispatch.execute_council(
                data.get('assignments'), data.get('operator_request_verbatim'),
                seed=data.get('seed'), dispatcher=dispatcher,
                acceptance_criteria=data.get('acceptance_criteria', ()),
                artifacts=data.get('artifacts', ()),
                prior_stage_refs=data.get('prior_stage_refs', ()),
                dry_run=args.dry_run,
            )
        else:
            result = super_team_dispatch.execute_lanes(
                data.get('lane_specs'), data.get('assignments'), data.get('operator_request_verbatim'),
                target_dir=target_dir, workspace_kind=workspace_kind, dispatcher=dispatcher,
                acceptance_criteria=data.get('acceptance_criteria', ()),
                artifacts=data.get('artifacts', ()),
                prior_stage_refs=data.get('prior_stage_refs', ()),
                prohibited=data.get('prohibited', ()),
                dry_run=args.dry_run,
            )
        exit_code = 1 if result.get('status') in ('refused', 'failed') else 0
        return _emit(result, exit_code)

    raise ValueError('commande inconnue')


def main(argv=None):
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return _dispatch(args)
    except (OSError, PermissionError, ValueError) as exc:
        return _emit({'status': 'refused', 'error': secret_patterns.redact(str(exc))}, 1)
