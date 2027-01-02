"""#653 lot 3 (Lot D) : tests CLI `reprise super-team ...`."""
import ast
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import handoff_envelope
import operator_presence
import package_helpers
import super_team_cli

FAKE_SECRET = 'ghp_' + 'A1b2C3d4' * 5


def run_cli(argv, stdin_obj=None):
    out = io.StringIO()
    old_stdin = sys.stdin
    if stdin_obj is not None:
        sys.stdin = io.StringIO(json.dumps(stdin_obj))
    try:
        with contextlib.redirect_stdout(out):
            code = super_team_cli.main(argv)
    finally:
        sys.stdin = old_stdin
    return code, json.loads(out.getvalue())


class SuperTeamCliTests(unittest.TestCase):
    def test_templates_policy_and_manifest(self):
        code, listing = run_cli(['templates'])
        self.assertEqual(code, 0)
        self.assertEqual(set(listing['domains']), {'logiciel', 'creation_graphique', 'admin_compta', 'hybride'})

        code, detail = run_cli(['templates', '--domain', 'logiciel'])
        self.assertEqual(code, 0)
        self.assertIn('securite', detail['roles'])

        code, full = run_cli(['templates', '--all'])
        self.assertEqual(code, 0)
        self.assertEqual(set(full['domains']), set(listing['domains']))
        self.assertEqual(full['details']['logiciel'], detail)
        self.assertEqual(len(full['details']['hybride']['template']['phases']), 3)
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as conflict:
                super_team_cli.main(['templates', '--all', '--domain', 'logiciel'])
        self.assertEqual(conflict.exception.code, 2)

        for domain in ('logiciel', 'creation_graphique', 'admin_compta', 'hybride'):
            code, exported = run_cli(['export-workflow', '--domain', domain])
            self.assertEqual((code, exported['status'], exported['domain']), (0, 'ok', domain))
            self.assertTrue(exported['role_mapping'])
            self.assertEqual(exported['declarative_modes'], True)
        code, hybride = run_cli(['export-workflow', '--domain', 'hybride'])
        self.assertEqual(len(hybride['project_template']['phases']), 3)

        code, pol = run_cli(['policy', '--domain', 'logiciel', '--phase', 'stabilisation'])
        self.assertEqual((code, pol['ship_policy']), (0, 'all_approve'))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'a.txt').write_text('hello')
            code, man = run_cli(['manifest', '--dir', str(root)])
            self.assertEqual(code, 0)
            self.assertEqual(len(man['files']), 1)
            self.assertEqual(len(man['folder_sha256']), 64)

    def test_preflight_panel_and_council_commands(self):
        code, ok_pf = run_cli(['preflight'], [
            {'role': 'r1', 'harness': 'metaai'},
            {'role': 'r2', 'harness': 'chatgpt'},
        ])
        self.assertEqual((code, ok_pf['ok']), (0, True))

        code, bad_pf = run_cli(['preflight'], {'assignments': [{'role': 'r1', 'harness': 'ironclaw'}]})
        self.assertEqual((code, bad_pf['ok']), (1, False))

        code, paid_pf = run_cli(['preflight', '--allow-paid'], [{'role': 'r1', 'harness': 'ironclaw'}])
        self.assertEqual((code, paid_pf['ok']), (0, True))

        code, reqs = run_cli(['panel-requests'], {
            'panel_spec': {'roles': ['correction', 'securite', 'tests'], 'fresh_context': True},
            'assignments': [
                {'role': 'correction', 'harness': 'metaai'},
                {'role': 'securite', 'harness': 'chatgpt'},
                {'role': 'tests', 'harness': 'claude-desktop'},
            ],
            'operator_request_verbatim': 'Vérifie avec ' + FAKE_SECRET,
        })
        self.assertEqual(code, 0)
        self.assertEqual(len(reqs['requests']), 3)
        self.assertNotIn(FAKE_SECRET, json.dumps(reqs))

        code, ev = run_cli(['panel-eval'], {
            'policy': 'no_blocker',
            'reviews': [
                {'role': 'correction', 'verdict': 'request_changes',
                 'findings': [{'severity': 'BLOQUANT', 'summary': 'faille'}]},
                {'role': 'securite', 'verdict': 'approve'},
                {'role': 'tests', 'verdict': 'approve'},
            ],
        })
        self.assertEqual((code, ev['passed'], ev['decision']), (1, False, 'revise'))

        code, anon = run_cli(['council-anonymise'], {
            'seed': 's1',
            'proposals': [{'id': 'p1', 'content': 'A', 'harness': 'metaai'},
                          {'id': 'p2', 'content': 'B', 'harness': 'chatgpt'}],
        })
        self.assertEqual(code, 0)
        code, tally = run_cli(['council-vote'], {
            'mapping': anon['mapping'],
            'votes': [{'voter': 'v1', 'choice': 'Option A'}, {'voter': 'v2', 'choice': 'Option B'}],
        })
        self.assertEqual((code, tally['tie'], tally['decision']), (0, True, 'escalate_lead_or_operator'))

    def test_lanes_archive_and_signoff_roundtrip(self):
        code, plan = run_cli(['lanes-plan'], {
            'lane_specs': [{'lane': 'a', 'paths': ['a/**']}, {'lane': 'b', 'paths': ['b/**']}],
        })
        self.assertEqual((code, plan['ok']), (0, True))

        code, bad_plan = run_cli(['lanes-plan'], {
            'lane_specs': [{'lane': 'a', 'paths': ['src/**']}, {'lane': 'b', 'paths': ['src/x.py']}],
        })
        self.assertEqual((code, bad_plan['status']), (1, 'refused'))

        code, scope_bad = run_cli(['lanes-scope'], {
            'lane_id': 'a',
            'allowed_paths': ['a/**'],
            'touched_paths': ['a/ok.txt', 'b/leak.txt'],
        })
        self.assertEqual((code, scope_bad['ok']), (1, False))

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / 'pkg'
            src.mkdir()
            (src / 'doc.txt').write_text('ok')
            before = base / 'before.json'
            after = base / 'after.json'
            _, m1 = run_cli(['manifest', '--dir', str(src)])
            before.write_text(json.dumps(m1))
            (src / 'doc.txt').write_text('ok2')
            _, m2 = run_cli(['manifest', '--dir', str(src)])
            after.write_text(json.dumps(m2))
            code, diff = run_cli(['lanes-diff', '--before', str(before), '--after', str(after)])
            self.assertEqual((code, diff['touched_paths']), (0, ['doc.txt']))

            archive = base / 'out.zip'
            verdicts_file = base / 'verdicts.json'
            verdicts_file.write_text(json.dumps([{'role': 'securite', 'note': 'ok ' + FAKE_SECRET}]))
            code, exported = run_cli([
                'archive', '--source-dir', str(src), '--output', str(archive),
                '--verdicts-file', str(verdicts_file),
            ])
            self.assertEqual(code, 0)
            self.assertEqual(exported['redacted_count'], 1)
            self.assertTrue(archive.is_file())

            code, req = run_cli(['signoff-request'], {
                'target_sha256': exported['archive_sha256'],
                'scope': 'livraison',
                'action': 'export client',
            })
            self.assertEqual(code, 0)

            # G3 : refus si authority_rank absent ou non-operator.
            code, missing = run_cli(['signoff-record'], {
                'request': req, 'decision': 'approved', 'actor': 'bot',
            })
            self.assertEqual((code, missing['status']), (1, 'refused'))
            code, denied = run_cli(['signoff-record'], {
                'request': req, 'decision': 'approved', 'actor': 'bot', 'authority_rank': 'model',
            })
            self.assertEqual((code, denied['status']), (1, 'refused'))

            # G3 : refus sans TTY ni confirmation de présence, même avec authority_rank='operator'.
            code, no_tty = run_cli(['signoff-record'], {
                'request': req, 'decision': 'approved', 'actor': 'olivier',
                'authority_rank': 'operator', 'signed_at': '2026-12-30T18:30:00Z',
            })
            self.assertEqual((code, no_tty['status']), (1, 'refused'))
            self.assertIn('présence', no_tty['error'])

            # Confirmation refusée / absente : refus JSON (exit 1).
            with patch.object(operator_presence, 'confirm',
                              side_effect=operator_presence.PresenceRefused('cancelled', 'annulé')):
                code, cancelled = run_cli(['signoff-record', '--confirm-presence'], {
                    'request': req, 'decision': 'approved', 'actor': 'olivier',
                    'authority_rank': 'operator', 'signed_at': '2026-12-30T18:30:00Z',
                })
            self.assertEqual((code, cancelled['status']), (1, 'refused'))

            # Requête malformée mais scellée : refus JSON (exit 1) AVANT tout appel Presence.
            malformed = {'adapter': 'operator_signoff'}
            malformed['request_sha256'] = handoff_envelope.canonical_sha256(malformed)
            with patch.object(operator_presence, 'confirm', side_effect=AssertionError('ne doit pas demander Presence')):
                code, bad_req = run_cli(['signoff-record', '--confirm-presence'], {
                    'request': malformed, 'decision': 'approved', 'actor': 'olivier',
                    'authority_rank': 'operator',
                })
            self.assertEqual((code, bad_req['status']), (1, 'refused'))

            # Avec confirmation de présence liée au request_sha256 : signé.
            seen_sha = []
            def fake_confirm(sha, reason):
                seen_sha.append(sha)
                return True
            with patch.object(operator_presence, 'confirm', side_effect=fake_confirm):
                code, signed = run_cli(['signoff-record', '--confirm-presence'], {
                    'request': req, 'decision': 'approved', 'actor': 'olivier',
                    'authority_rank': 'operator', 'signed_at': '2026-12-30T18:30:00Z',
                })
            self.assertEqual((code, signed['approved']), (0, True))
            self.assertEqual(seen_sha, [req['request_sha256']])

            code, verified = run_cli(['signoff-verify', '--expected-sha256', exported['archive_sha256']], signed)
            self.assertEqual((code, verified['ok']), (0, True))

            code, wrong = run_cli(['signoff-verify', '--expected-sha256', '0' * 64], signed)
            self.assertEqual((code, wrong['ok']), (1, False))

            # JSON strict : NaN / Infinity refusés à l'entrée (y compris metadata d'archive).
            bad_meta = base / 'bad-meta.json'
            for bad_token in ('NaN', 'Infinity', '-Infinity'):
                bad_meta.write_text('{"x": %s}' % bad_token, encoding='utf-8')
                code, err = run_cli([
                    'archive', '--source-dir', str(src), '--output', str(base / ('bad-%s.zip' % bad_token)),
                    '--metadata-file', str(bad_meta),
                ])
                self.assertEqual((code, err['status']), (1, 'refused'))
                self.assertIn('non standard', err['error'])

    def test_entrypoint_dispatch_python39_and_packaging(self):
        proc = subprocess.run(
            [sys.executable, str(SOURCE / 'reprise'), 'super-team', 'templates'],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('logiciel', json.loads(proc.stdout)['domains'])

        for name in ('super_team_cli.py', 'tests/test_super_team_cli.py'):
            ast.parse((SOURCE / name).read_text(encoding='utf-8'), feature_version=(3, 9))
        self.assertIn('super_team_cli.py', package_helpers.ASSETS)


if __name__ == '__main__':
    unittest.main()
