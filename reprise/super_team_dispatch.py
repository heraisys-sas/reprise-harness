"""#886 (liée à #653) : exécution parallèle effective de review_panel, council et lanes.

Branche `super_team_runner` et `super_team_lanes` sur la voie opérateur existante
(`operator_delegate.delegate` / `operator_delegate.answer` : même Bridge, mêmes créneaux
`expert_active_turns`, mêmes gardes G1/G2, `return_mode='receipt'`, zéro retry, zéro
repli payant).

En mode `dry_run=True`, seules la validation, la disjonction statique et le préflight
G1 sont exécutés : aucune inférence et aucune connexion au Bridge.

Compatible Python 3.9, stdlib uniquement hors modules Reprise cités.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import copy
import json
import os
import re
import subprocess
import time
import uuid

import handoff_envelope
import secret_patterns
import super_team_lanes
import super_team_model
import super_team_runner

_FENCE_RE = re.compile(r'```(?:json)?\s*(\{.*?\})\s*```', re.DOTALL | re.IGNORECASE)
_MAX_ERR = 240
_POLL_INTERVAL = 1.5
_DEFAULT_WAIT_SECONDS = 180


def _redact(text):
    if not isinstance(text, str):
        text = '' if text is None else str(text)
    return secret_patterns.redact(text)


def _extract_json_object(text):
    """Extrait un objet JSON strict depuis une réponse LLM (avec ou sans bloc ```json)."""
    if not isinstance(text, str) or not text.strip():
        return None
    raw = text.strip()
    candidates = [raw]
    for match in _FENCE_RE.finditer(raw):
        candidates.insert(0, match.group(1).strip())
    start = raw.find('{')
    end = raw.rfind('}')
    if start != -1 and end > start:
        candidates.append(raw[start:end + 1])
    for candidate in candidates:
        try:
            obj = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def parse_panel_review(role, text, thread_id=None):
    """Analyse une réponse de relecteur en verdict structuré (fail-closed si illisible)."""
    obj = _extract_json_object(text)
    if obj is None:
        return {
            'role': role,
            'verdict': 'error',
            'findings': [],
            'error': 'réponse JSON de revue attendue',
            'thread_id': thread_id,
        }
    verdict = str(obj.get('verdict') or '').strip().lower()
    if verdict not in super_team_runner.VERDICTS:
        return {
            'role': role,
            'verdict': 'error',
            'findings': [],
            'error': 'verdict invalide : ' + _redact(verdict)[:40],
            'thread_id': thread_id,
        }
    findings = []
    raw_findings = obj.get('findings') or []
    if isinstance(raw_findings, list):
        for item in raw_findings:
            if not isinstance(item, dict):
                continue
            sev = str(item.get('severity') or 'MINEUR').strip().upper()
            if sev not in super_team_runner.SEVERITIES:
                sev = 'MAJEUR'
            summary = item.get('summary')
            if isinstance(summary, str) and summary.strip():
                entry = {'severity': sev, 'summary': _redact(summary.strip())}
                loc = item.get('location')
                if isinstance(loc, str) and loc.strip():
                    entry['location'] = _redact(loc.strip())
                findings.append(entry)
    return {
        'role': role,
        'verdict': verdict,
        'findings': findings,
        'thread_id': thread_id,
    }


def parse_vote(voter, text, valid_labels):
    """Analyse un bulletin blind_vote (Option A/B/...)."""
    obj = _extract_json_object(text)
    if obj is None:
        raise ValueError('vote(%s): réponse JSON attendue' % voter)
    choice = str(obj.get('choice') or '').strip()
    if choice not in valid_labels:
        raise ValueError('vote(%s): option inconnue (%s)' % (voter, _redact(choice)[:40]))
    reason = obj.get('reason')
    out = {'voter': voter, 'choice': choice}
    if isinstance(reason, str) and reason.strip():
        out['reason'] = _redact(reason.strip())
    return out


def parse_lane_output(lane_id, text):
    """Analyse la sortie JSON d'un couloir (touched_paths + summary)."""
    obj = _extract_json_object(text)
    if obj is None or not isinstance(obj.get('touched_paths'), list):
        return {
            'lane': lane_id,
            'status': 'error',
            'error': 'missing_touched_paths',
        }
    return {
        'lane': lane_id,
        'touched_paths': [str(p) for p in obj['touched_paths'] if isinstance(p, str) and p.strip()],
        'summary': _redact(str(obj.get('summary') or '')[:_MAX_ERR]) if obj.get('summary') else None,
    }


def _unique_key(base_key, run_id):
    cleaned = re.sub(r'[^a-zA-Z0-9_-]+', '-', str(run_id or uuid.uuid4().hex[:8])).strip('-')[:24] or 'run'
    return ('%s-%s' % (base_key, cleaned))[:96]


def make_operator_dispatcher(project_root, grant, *, run_id=None, kind='expertise',
                             wait_seconds=_DEFAULT_WAIT_SECONDS, poll_interval=_POLL_INTERVAL,
                             delegate_fn=None, answer_fn=None, sleeper=time.sleep):
    """Construit un callable(request) adossé à operator_delegate (sans retry ni repli payant)."""
    import operator_delegate
    do_delegate = delegate_fn or operator_delegate.delegate
    do_answer = answer_fn or operator_delegate.answer
    tag = run_id or uuid.uuid4().hex[:8]
    deadline_budget = max(1, int(wait_seconds))

    def _dispatch(request):
        route = dict(request.get('route') or {})
        if not route.get('harness'):
            route['harness'] = request.get('harness')
        rkey = _unique_key(request.get('request_key') or 'st', tag)
        try:
            args = operator_delegate.route_args(route, request['prompt'], rkey, kind=kind)
            sent = do_delegate(str(project_root), grant, args)
        except operator_delegate.Refused as refused:
            return {'status': 'error', 'error': _redact(refused.message)[:_MAX_ERR], 'request_key': rkey}
        except Exception as exc:
            return {'status': 'error', 'error': _redact('%s: %s' % (type(exc).__name__, exc))[:_MAX_ERR],
                    'request_key': rkey}

        status = sent.get('status') if isinstance(sent, dict) else None
        if status not in ('finished', 'admitted', 'running', 'needs_review'):
            msg = (sent or {}).get('reason') or (sent or {}).get('message') or ('statut: %s' % status)
            return {'status': 'error', 'error': _redact(str(msg))[:_MAX_ERR], 'request_key': rkey}

        deadline = time.monotonic() + deadline_budget
        while True:
            try:
                ans = do_answer(str(project_root), grant, rkey)
            except Exception as exc:
                return {'status': 'error', 'error': _redact('%s: %s' % (type(exc).__name__, exc))[:_MAX_ERR],
                        'request_key': rkey}
            state = ans.get('state') if isinstance(ans, dict) else None
            if state == 'answered' and ans.get('text'):
                return {
                    'status': 'ok',
                    'text': ans['text'],
                    'backend': ans.get('backend') or route.get('harness'),
                    'thread_id': ans.get('thread_id'),
                    'request_key': rkey,
                }
            if state == 'needs_review':
                msg = (ans or {}).get('message') or 'réponse marquée needs_review (non validée)'
                return {'status': 'error', 'error': _redact(str(msg))[:_MAX_ERR], 'request_key': rkey}
            if state != 'waiting':
                msg = (ans or {}).get('message') or ('état: %s' % state)
                return {'status': 'error', 'error': _redact(str(msg))[:_MAX_ERR], 'request_key': rkey}
            if time.monotonic() >= deadline:
                return {'status': 'error', 'error': 'délai dépassé en attente du reçu (%s)' % rkey, 'request_key': rkey}
            sleeper(poll_interval)

    return _dispatch


def _json_panel_prompt_suffix():
    return (
        '\n\nRéponds UNIQUEMENT avec un objet JSON strict :\n'
        '{"verdict":"approve|request_changes|reject|abstain","findings":[{"severity":"BLOQUANT|MAJEUR|MINEUR","summary":"...","location":"..."}]}'
    )


def execute_panel(panel_spec, assignments, operator_request_verbatim, *,
                  dispatcher=None, acceptance_criteria=(), artifacts=(), prior_stage_refs=(),
                  cycle=1, seen_thread_ids=(), dry_run=False):
    """Prépare (dry_run) ou exécute un review_panel en parallèle avec préflight G1 strict (allow_paid=False)."""
    preflight = super_team_runner.preflight_billing(assignments, allow_paid=False)
    requests = super_team_runner.build_review_panel_requests(
        panel_spec, assignments, operator_request_verbatim,
        acceptance_criteria=acceptance_criteria, artifacts=artifacts,
        prior_stage_refs=prior_stage_refs, cycle=cycle, seen_thread_ids=seen_thread_ids,
    )
    if dry_run or not preflight['ok']:
        return {
            'status': 'ok' if preflight['ok'] else 'refused',
            'mode': 'review_panel',
            'dry_run': bool(dry_run),
            'preflight': preflight,
            'requests': [
                {
                    'request_key': req['request_key'],
                    'role': req['role'],
                    'harness': req['harness'],
                    'fresh_context': req['fresh_context'],
                    'envelope_sha256': req['envelope_sha256'],
                    'prompt_chars': len(req['prompt']),
                }
                for req in requests
            ],
        }
    if not callable(dispatcher):
        raise ValueError('dispatcher: callable required when dry_run is False')

    def _run_one(req):
        enriched = dict(req, prompt=req['prompt'] + _json_panel_prompt_suffix())
        res = dispatcher(enriched)
        if not isinstance(res, dict) or res.get('status') != 'ok':
            return {
                'role': req['role'],
                'verdict': 'error',
                'findings': [],
                'error': _redact((res or {}).get('error') or 'dispatch failed')[:_MAX_ERR],
                'thread_id': None,
            }
        return parse_panel_review(req['role'], res.get('text') or '', thread_id=res.get('thread_id'))

    report = super_team_runner.run_review_panel(
        panel_spec, assignments, operator_request_verbatim,
        dispatch_fn=_run_one,
        acceptance_criteria=acceptance_criteria,
        artifacts=artifacts,
        prior_stage_refs=prior_stage_refs,
        cycle=cycle,
        seen_thread_ids=seen_thread_ids,
        allow_paid=False,
    )
    return {'status': 'ok' if report['passed'] else 'completed', 'mode': 'review_panel', 'dry_run': False, 'report': report}


def _envelope_context_block(envelope):
    lines = []
    if envelope.get('acceptance_criteria'):
        lines.append('\n\n## Critères d\'acceptation')
        for criterion in envelope['acceptance_criteria']:
            lines.append('- ' + criterion)
    if envelope.get('artifacts'):
        lines.append('\n\n## Artefacts référencés (données non autoritaires)')
        for art in envelope['artifacts']:
            lines.append('- [%s] %s:%s sha256=%s' % (
                art['workspace_kind'], art['space'], art['path'], art['sha256']))
    if envelope.get('prior_stage_refs'):
        lines.append('\n\n## Sorties d\'étapes antérieures (séparées du rang operator)')
        for ref in envelope['prior_stage_refs']:
            lines.append('- stage=%s authority_rank=%s sha256=%s' % (
                ref['stage'], ref['authority_rank'], ref['sha256']))
    return '\n'.join(lines)


def execute_council(assignments, operator_request_verbatim, *,
                    seed=None, dispatcher=None, acceptance_criteria=(), artifacts=(),
                    prior_stage_refs=(), dry_run=False):
    """Exécute un council (propose -> anonymise -> blind_vote -> tally) après préflight G1 strict."""
    if not isinstance(assignments, (list, tuple)) or len(assignments) < 2:
        raise ValueError('council: au moins 2 participants requis')
    seen_roles = set()
    for idx, item in enumerate(assignments):
        if not isinstance(item, dict):
            raise ValueError('assignments[%d]: object required' % idx)
        role = str(item.get('role') or '').strip()
        if not role:
            raise ValueError('assignments[%d].role: non-empty string required' % idx)
        if role in seen_roles:
            raise ValueError('council: rôle en double refusé (%s)' % role)
        seen_roles.add(role)
    preflight = super_team_runner.preflight_billing(assignments, allow_paid=False)
    envelope = handoff_envelope.build_envelope(
        operator_request_verbatim,
        acceptance_criteria=acceptance_criteria,
        artifacts=artifacts,
        prior_stage_refs=prior_stage_refs,
        redact=True,
    )
    env_sha = handoff_envelope.canonical_sha256(envelope)
    council_seed = str(seed if seed is not None else env_sha[:16])
    context_block = _envelope_context_block(envelope)

    if dry_run or not preflight['ok']:
        return {
            'status': 'ok' if preflight['ok'] else 'refused',
            'mode': 'council',
            'dry_run': bool(dry_run),
            'preflight': preflight,
            'envelope_sha256': env_sha,
            'stages': list(super_team_model.COUNCIL_STAGES),
            'participants': [
                {'role': a.get('role'), 'harness': a.get('harness')}
                for a in assignments
            ],
        }
    if not callable(dispatcher):
        raise ValueError('dispatcher: callable required when dry_run is False')

    # Étape 1 : propositions parallèles (sans fuite d'identité demandée).
    def _propose(pair):
        idx, item = pair
        role = item['role']
        prompt = (
            'Tu participes à un conseil anonyme (rôle : %s).\n'
            'Propose une solution concise et actionnable sans mentionner ton rôle, ton modèle ni ton outil.\n\n'
            '## Demande opérateur verbatim\n%s%s'
        ) % (role, envelope['operator_request_verbatim'], context_block)
        res = dispatcher({
            'request_key': 'council-prop-%s-%d-%s' % (env_sha[:10], idx, role),
            'role': role,
            'harness': item['harness'],
            'route': copy.deepcopy(item.get('route')),
            'prompt': _redact(prompt),
        })
        if not isinstance(res, dict) or res.get('status') != 'ok' or not (res.get('text') or '').strip():
            return {'ok': False, 'role': role, 'error': _redact((res or {}).get('error') or 'proposition vide')[:_MAX_ERR]}
        return {
            'ok': True,
            'proposal': {
                'id': 'p-%s' % role,
                'role': role,
                'harness': item['harness'],
                'content': _redact(res['text']),
            },
        }

    with ThreadPoolExecutor(max_workers=len(assignments)) as executor:
        proposed = list(executor.map(_propose, enumerate(assignments)))
    failures = [item for item in proposed if not item['ok']]
    if len(proposed) - len(failures) < 2:
        return {
            'status': 'failed',
            'mode': 'council',
            'dry_run': False,
            'preflight': preflight,
            'envelope_sha256': env_sha,
            'errors': failures,
        }

    proposals = [item['proposal'] for item in proposed if item['ok']]
    # Étape 2 : anonymisation déterministe (SHA-256) + rédaction G2 garantie.
    anon = super_team_runner.anonymise_proposals(proposals, seed=council_seed)
    for opt in anon['options']:
        opt['content'] = _redact(opt['content'])
    valid_labels = {opt['label'] for opt in anon['options']}
    options_text = '\n\n'.join('### %s\n%s' % (opt['label'], opt['content']) for opt in anon['options'])

    # Étape 3 : votes anonymes en parallèle (critères et artefacts inclus, zéro identité exposée).
    def _vote(pair):
        idx, item = pair
        voter = item['role']
        prompt = (
            'Tu votes à l\'aveugle sur les propositions anonymisées suivantes.\n'
            'Réponds UNIQUEMENT avec un JSON strict : {"choice":"Option A","reason":"..."}%s\n\n'
            '%s'
        ) % (context_block, options_text)
        res = dispatcher({
            'request_key': 'council-vote-%s-%d-%s' % (env_sha[:10], idx, voter),
            'role': voter,
            'harness': item['harness'],
            'route': copy.deepcopy(item.get('route')),
            'prompt': _redact(prompt),
        })
        if not isinstance(res, dict) or res.get('status') != 'ok':
            return {'ok': False, 'voter': voter, 'error': _redact((res or {}).get('error') or 'vote échoué')[:_MAX_ERR]}
        try:
            return {'ok': True, 'vote': parse_vote(voter, res.get('text') or '', valid_labels)}
        except ValueError as exc:
            return {'ok': False, 'voter': voter, 'error': _redact(str(exc))[:_MAX_ERR]}

    with ThreadPoolExecutor(max_workers=len(assignments)) as executor:
        voted = list(executor.map(_vote, enumerate(assignments)))
    valid_votes = [item['vote'] for item in voted if item['ok']]
    vote_errors = [item for item in voted if not item['ok']]
    if not valid_votes:
        return {
            'status': 'failed',
            'mode': 'council',
            'dry_run': False,
            'preflight': preflight,
            'envelope_sha256': env_sha,
            'options': anon['options'],
            'errors': failures + vote_errors,
        }

    # Étape 4 : dépouillement scellé.
    tally = super_team_runner.tally_blind_vote(anon['mapping'], valid_votes)
    return {
        'status': 'ok',
        'mode': 'council',
        'dry_run': False,
        'preflight': preflight,
        'envelope_sha256': env_sha,
        'seed_sha256': anon['seed_sha256'],
        'options': anon['options'],
        'proposal_errors': failures,
        'vote_errors': vote_errors,
        'tally': tally,
    }


def _json_lane_prompt_suffix():
    return (
        '\n\nRéponds UNIQUEMENT avec un objet JSON strict :\n'
        '{"touched_paths":["chemin/relatif"],"summary":"..."}'
    )


def _snapshot_git_status(root):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    proc = subprocess.run(
        ['git', '-C', str(root), 'status', '--porcelain=v1', '-uall', '-z'],
        capture_output=True, timeout=15, env=env,
    )
    if proc.returncode != 0:
        raise ValueError('git status impossible sur le dépôt projet')
    entries = {}
    for token in proc.stdout.split(b'\0'):
        if len(token) >= 4:
            status = token[:2].decode('ascii', errors='replace')
            path = token[3:].decode('utf-8', errors='replace')
            entries[path] = status
    return entries


def execute_lanes(lane_specs, assignments, operator_request_verbatim, *,
                  target_dir=None, workspace_kind='folder', dispatcher=None, verifier_fn=None,
                  acceptance_criteria=(), artifacts=(), prior_stage_refs=(),
                  prohibited=(), dry_run=False):
    """Prépare (dry_run) ou exécute des couloirs disjoints en parallèle avec préflight G1 strict.

    Contrôle disque indépendant obligatoire pour conclure `ok=True` (manifeste folder ou
    `git status` selon `workspace_kind`). Les couloirs exécutés sur un `project_root`
    partagé conservent un avertissement explicite `per_lane_isolation_proven=False`.
    """
    plan = super_team_lanes.plan_lanes(lane_specs, assignments)
    preflight = super_team_runner.preflight_billing(assignments, allow_paid=False)
    if dry_run or not preflight['ok']:
        return {
            'status': 'ok' if preflight['ok'] else 'refused',
            'mode': 'lanes',
            'dry_run': bool(dry_run),
            'preflight': preflight,
            'plan': plan,
        }
    if not callable(dispatcher):
        raise ValueError('dispatcher: callable required when dry_run is False')

    before_manifest = None
    before_git = None
    if target_dir:
        if workspace_kind == 'git':
            before_git = _snapshot_git_status(target_dir)
        else:
            before_manifest = super_team_model.manifest_folder(target_dir)

    def _run_one(req):
        enriched = dict(req, prompt=req['prompt'] + _json_lane_prompt_suffix())
        res = dispatcher(enriched)
        if not isinstance(res, dict) or res.get('status') != 'ok':
            return {
                'lane': req['lane'],
                'status': 'error',
                'error': _redact((res or {}).get('error') or 'dispatch failed')[:_MAX_ERR],
            }
        return parse_lane_output(req['lane'], res.get('text') or '')

    report = super_team_lanes.run_lanes(
        lane_specs, assignments, operator_request_verbatim,
        dispatch_fn=_run_one,
        verifier_fn=verifier_fn,
        acceptance_criteria=acceptance_criteria,
        artifacts=artifacts,
        prior_stage_refs=prior_stage_refs,
        prohibited=prohibited,
        allow_paid=False,
    )
    all_allowed = [p for spec in plan['lanes'] for p in spec['paths']]
    declared_paths = set(report.get('assembled_paths') or ())
    report['per_lane_isolation_proven'] = False
    report['isolation_note'] = (
        'Couloirs exécutés sur project_root partagé (voie expertise) : '
        'contrôle disque global effectué, sans preuve d\'isolation par couloir.'
    )

    if before_manifest is not None:
        after_manifest = super_team_model.manifest_folder(target_dir)
        real_touched = super_team_lanes.diff_folder_manifests(before_manifest, after_manifest)
        scope_check = super_team_lanes.check_post_turn_scope(
            '__all__', all_allowed, real_touched, prohibited=prohibited)
        undeclared = sorted(set(real_touched) - declared_paths)
        report['folder_scope_check'] = scope_check
        report['undeclared_real_changes'] = undeclared
        report['folder_sha256_before'] = before_manifest['folder_sha256']
        report['folder_sha256_after'] = after_manifest['folder_sha256']
        report['independent_snapshot'] = True
        if not scope_check['ok'] or undeclared:
            report['ok'] = False
            report['decision'] = 'scope_violation'
    elif before_git is not None:
        after_git = _snapshot_git_status(target_dir)
        real_touched = sorted(
            path for path in set(before_git) | set(after_git)
            if before_git.get(path) != after_git.get(path)
        )
        scope_check = super_team_lanes.check_post_turn_scope(
            '__all__', all_allowed, real_touched, prohibited=prohibited)
        undeclared = sorted(set(real_touched) - declared_paths)
        report['git_scope_check'] = scope_check
        report['undeclared_real_changes'] = undeclared
        report['independent_snapshot'] = True
        if not scope_check['ok'] or undeclared:
            report['ok'] = False
            report['decision'] = 'scope_violation'
    else:
        report['independent_snapshot'] = False
        report['ok'] = False
        report['decision'] = 'unverified_scope'
    report = super_team_runner._seal(report, 'report_sha256')
    return {'status': 'ok' if report['ok'] else 'completed', 'mode': 'lanes', 'dry_run': False, 'report': report}
