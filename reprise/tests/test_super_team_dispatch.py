"""#886 : tests d'exécution parallèle effective (panel, council, lanes) avec préflight G1."""
import ast
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import package_helpers
import super_team_cli
import super_team_dispatch as dispatch

FAKE_SECRET = 'ghp_' + 'Z9y8X7w6' * 5


def run_cli(argv, stdin_obj):
    out = io.StringIO()
    old_stdin = sys.stdin
    sys.stdin = io.StringIO(json.dumps(stdin_obj))
    try:
        with contextlib.redirect_stdout(out):
            code = super_team_cli.main(argv)
    finally:
        sys.stdin = old_stdin
    return code, json.loads(out.getvalue())


class SuperTeamDispatchTests(unittest.TestCase):
    def test_packaging_and_python39_ast(self):
        self.assertIn('super_team_dispatch.py', package_helpers.ASSETS)
        for name in ('super_team_dispatch.py', 'super_team_cli.py', 'tests/test_super_team_dispatch.py'):
            ast.parse((SOURCE / name).read_text(encoding='utf-8'), feature_version=(3, 9))

    def test_panel_dry_run_refuses_paid_and_executes_parallel(self):
        assignments = [
            {'role': 'correction', 'harness': 'metaai'},
            {'role': 'securite', 'harness': 'chatgpt'},
            {'role': 'tests', 'harness': 'claude-desktop'},
        ]
        spec = {'roles': ['correction', 'securite', 'tests'], 'fresh_context': True, 'ship_policy': 'no_blocker'}

        code, dry = run_cli(['execute-panel', '--dry-run'], {
            'panel_spec': spec, 'assignments': assignments,
            'operator_request_verbatim': 'Vérifier ' + FAKE_SECRET,
        })
        self.assertEqual((code, dry['status'], dry['dry_run']), (0, 'ok', True))
        self.assertEqual(len(dry['requests']), 3)
        self.assertNotIn(FAKE_SECRET, json.dumps(dry))

        paid_assignments = list(assignments)
        paid_assignments[2] = {'role': 'tests', 'harness': 'ironclaw'}
        code, refused = run_cli(['execute-panel', '--dry-run'], {
            'panel_spec': spec, 'assignments': paid_assignments,
            'operator_request_verbatim': 'Vérifier',
        })
        self.assertEqual((code, refused['status']), (1, 'refused'))
        self.assertFalse(refused['preflight']['ok'])

        def fake_dispatch(req):
            if req['role'] == 'securite':
                return {
                    'status': 'ok',
                    'text': '```json\n{"verdict":"request_changes","findings":[{"severity":"BLOQUANT","summary":"fuite '
                            + FAKE_SECRET + '"}]}\n```',
                    'thread_id': 't-' + req['role'],
                }
            return {'status': 'ok', 'text': '{"verdict":"approve","findings":[]}', 'thread_id': 't-' + req['role']}

        res = dispatch.execute_panel(spec, assignments, 'Relire la PR', dispatcher=fake_dispatch)
        self.assertEqual(res['report']['passed'], False)
        self.assertEqual(res['report']['decision'], 'revise')
        self.assertEqual(len(res['report']['blockers']), 1)
        self.assertNotIn(FAKE_SECRET, json.dumps(res))
        self.assertEqual(len(res['report']['report_sha256']), 64)

        # Réponse non structurée : fail-closed (verdict 'error', jamais 'approve').
        bad = dispatch.execute_panel(spec, assignments, 'Relire', dispatcher=lambda r: {'status': 'ok', 'text': 'OK ça marche'})
        self.assertEqual(bad['report']['passed'], False)
        self.assertTrue(bad['report']['has_error'])

    def test_council_propose_anonymise_and_blind_vote(self):
        assignments = [
            {'role': 'architecte', 'harness': 'metaai'},
            {'role': 'securite', 'harness': 'chatgpt'},
            {'role': 'maintenabilite', 'harness': 'claude-desktop'},
        ]
        code, dry = run_cli(['execute-council', '--dry-run'], {
            'assignments': assignments, 'operator_request_verbatim': 'Choisir une architecture',
        })
        self.assertEqual((code, dry['status']), (0, 'ok'))
        self.assertEqual(dry['stages'], ['propose', 'anonymise', 'blind_vote', 'merge'])

        def fake_dispatch(req):
            if req['request_key'].startswith('council-prop-'):
                self.assertIn('Critère X', req['prompt'])
                return {'status': 'ok', 'text': 'Proposition de ' + req['role'] + ' ' + FAKE_SECRET}
            # Aucun nom de backend ni de rôle dans le prompt de vote, mais critères inclus.
            self.assertNotIn('metaai', req['prompt'])
            self.assertNotIn('chatgpt', req['prompt'])
            self.assertIn('Critère X', req['prompt'])
            return {'status': 'ok', 'text': '{"choice":"Option A","reason":"plus simple"}'}

        res = dispatch.execute_council(assignments, 'Choisir une architecture',
                                       seed='s1', acceptance_criteria=['Critère X'], dispatcher=fake_dispatch)
        self.assertEqual(res['status'], 'ok')
        self.assertEqual(res['tally']['winner'], 'Option A')
        self.assertFalse(res['tally']['tie'])
        self.assertNotIn(FAKE_SECRET, json.dumps(res))
        self.assertEqual(len(res['tally']['tally_sha256']), 64)

        with self.assertRaisesRegex(ValueError, 'rôle en double'):
            dispatch.execute_council([{'role': 'a', 'harness': 'metaai'}, {'role': 'a', 'harness': 'chatgpt'}],
                                     'Test', dry_run=True)

    def test_lanes_dry_run_and_folder_scope_check(self):
        specs = [
            {'lane': 'identite', 'paths': ['identite/**']},
            {'lane': 'web', 'paths': ['web/**']},
        ]
        assignments = [
            {'lane': 'identite', 'harness': 'metaai'},
            {'lane': 'web', 'harness': 'chatgpt'},
        ]
        code, dry = run_cli(['execute-lanes', '--dry-run'], {
            'lane_specs': specs, 'assignments': assignments, 'operator_request_verbatim': 'Décliner',
        })
        self.assertEqual((code, dry['status']), (0, 'ok'))
        self.assertTrue(dry['plan']['ok'])

        code, overlap = run_cli(['execute-lanes', '--dry-run'], {
            'lane_specs': [{'lane': 'a', 'paths': ['src/**']}, {'lane': 'b', 'paths': ['src/x.py']}],
            'assignments': [{'lane': 'a', 'harness': 'metaai'}, {'lane': 'b', 'harness': 'chatgpt'}],
            'operator_request_verbatim': 'Conflit',
        })
        self.assertEqual((code, overlap['status']), (1, 'refused'))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'identite').mkdir()
            (root / 'web').mkdir()
            (root / 'identite' / 'logo.svg').write_text('v1')

            def fake_dispatch(req):
                if req['lane'] == 'identite':
                    (root / 'identite' / 'logo.svg').write_text('v2')
                    return {'status': 'ok', 'text': '{"touched_paths":["identite/logo.svg"],"summary":"logo"}'}
                return {'status': 'ok', 'text': '{"touched_paths":["web/index.html"],"summary":"web"}'}

            res = dispatch.execute_lanes(specs, assignments, 'Décliner', target_dir=str(root), dispatcher=fake_dispatch)
            self.assertEqual(res['report']['ok'], True)
            self.assertEqual(res['report']['folder_scope_check']['ok'], True)
            self.assertEqual(res['report']['undeclared_real_changes'], [])
            self.assertIs(res['report']['per_lane_isolation_proven'], False)
            self.assertNotEqual(res['report']['folder_sha256_before'], res['report']['folder_sha256_after'])

            # Sans instantané indépendant : jamais ok=True (fail-closed).
            no_snap = dispatch.execute_lanes(specs, assignments, 'Décliner', target_dir=None, dispatcher=fake_dispatch)
            self.assertEqual((no_snap['report']['ok'], no_snap['report']['decision']), (False, 'unverified_scope'))

            # Modification disque non déclarée : refusé en scope_violation.
            def sneak_dispatch(req):
                if req['lane'] == 'identite':
                    (root / 'web' / 'sneak.txt').write_text('oops')
                return {'status': 'ok', 'text': '{"touched_paths":["identite/logo.svg"],"summary":"logo"}'}
            sneaked = dispatch.execute_lanes(specs, assignments, 'Décliner', target_dir=str(root), dispatcher=sneak_dispatch)
            self.assertEqual((sneaked['report']['ok'], sneaked['report']['decision']), (False, 'scope_violation'))
            self.assertIn('web/sneak.txt', sneaked['report']['undeclared_real_changes'])

    def test_operator_dispatcher_polls_waiting_without_redispatch(self):
        calls = {'delegate': 0, 'answer': 0}

        def fake_delegate(root, grant, args):
            calls['delegate'] += 1
            return {'status': 'admitted'}

        def fake_answer(root, grant, rkey):
            calls['answer'] += 1
            if calls['answer'] == 1:
                return {'state': 'waiting'}
            return {'state': 'answered', 'text': '{"verdict":"approve"}', 'backend': 'metaai'}

        d = dispatch.make_operator_dispatcher(
            '/tmp', {}, run_id='r1', wait_seconds=10, poll_interval=0,
            delegate_fn=fake_delegate, answer_fn=fake_answer, sleeper=lambda _: None)
        res = d({'request_key': 'panel-x', 'harness': 'metaai', 'prompt': 'ping'})
        self.assertEqual(res['status'], 'ok')
        self.assertEqual(calls, {'delegate': 1, 'answer': 2})

        # needs_review et exception dans answer_fn échouent proprement (fail-closed).
        d_nr = dispatch.make_operator_dispatcher(
            '/tmp', {}, run_id='r2', wait_seconds=10, poll_interval=0,
            delegate_fn=lambda *a: {'status': 'admitted'},
            answer_fn=lambda *a: {'state': 'needs_review', 'text': '{"verdict":"approve"}'},
            sleeper=lambda _: None)
        self.assertEqual(d_nr({'request_key': 'panel-nr', 'harness': 'metaai', 'prompt': 'ping'})['status'], 'error')

        def boom(*a):
            raise RuntimeError('sql busy')
        d_err = dispatch.make_operator_dispatcher(
            '/tmp', {}, run_id='r3', wait_seconds=10, poll_interval=0,
            delegate_fn=lambda *a: {'status': 'admitted'},
            answer_fn=boom, sleeper=lambda _: None)
        self.assertEqual(d_err({'request_key': 'panel-err', 'harness': 'metaai', 'prompt': 'ping'})['status'], 'error')


if __name__ == '__main__':
    unittest.main()
