"""#653 lot 3 (Lot C) : lanes parallèles (disjonction + contrôle post-tour) et adaptateurs Ship."""
import ast
import copy
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import unittest
import zipfile

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import handoff_envelope
import package_helpers
import super_team_lanes as lanes
import super_team_model
import super_team_ship as ship

FAKE_SECRET = 'ghp_' + 'A1b2C3d4' * 5


def lane_specs():
    return [
        {'lane': 'identite', 'role': 'graphiste', 'paths': ['identite/**']},
        {'lane': 'web', 'role': 'graphiste', 'paths': ['web/**']},
        {'lane': 'print', 'role': 'graphiste', 'paths': ['print/**']},
    ]


def lane_assignments(harnesses=None):
    names = ['identite', 'web', 'print']
    chosen = harnesses or ['metaai', 'chatgpt', 'claude-desktop']
    items = []
    for name, harness in zip(names, chosen):
        item = {'lane': name, 'role': 'graphiste', 'harness': harness}
        if harness == 'dsh':
            item['route'] = {'provider': 'asi-cloud', 'model': 'asi1'}
        items.append(item)
    return items


class LanePlanningAndScopeTests(unittest.TestCase):
    def test_plan_accepts_disjoint_and_refuses_overlap(self):
        plan = lanes.plan_lanes(lane_specs(), lane_assignments())
        self.assertTrue(plan['ok'])
        self.assertTrue(plan['assignments_matched'])

        bad_specs = [
            {'lane': 'a', 'paths': ['src/auth/**']},
            {'lane': 'b', 'paths': ['src/auth/login.py']},
        ]
        with self.assertRaisesRegex(ValueError, 'overlapping'):
            lanes.plan_lanes(bad_specs)

        # Collision NFC/casse APFS refusée.
        apfs_specs = [
            {'lane': 'a', 'paths': ['caf\u00e9/**']},
            {'lane': 'b', 'paths': ['CAFE\u0301/logo.svg']},
        ]
        with self.assertRaisesRegex(ValueError, 'overlapping'):
            lanes.plan_lanes(apfs_specs)

        with self.assertRaisesRegex(ValueError, 'duplicate'):
            lanes.plan_lanes([{'lane': 'a', 'paths': ['x/**']}, {'lane': 'a', 'paths': ['y/**']}])

    def test_post_turn_scope_checks_globs_prohibited_and_traversal(self):
        ok = lanes.check_post_turn_scope('identite', ['identite/**'], ['identite/logo.svg', 'Identite/v2/card.png'])
        self.assertTrue(ok['ok'])
        self.assertEqual(ok['accepted_paths'], ['identite/logo.svg', 'identite/v2/card.png'])

        bad = lanes.check_post_turn_scope(
            'identite',
            ['identite/**'],
            ['identite/ok.svg', 'web/steal.css', '.github/workflows/ci.yml', '../escape.txt', '/etc/passwd',
             'identite/secret-' + FAKE_SECRET],
            prohibited=['identite/secret-*'],
        )
        self.assertFalse(bad['ok'])
        self.assertEqual(bad['accepted_paths'], ['identite/ok.svg'])
        self.assertEqual(bad['out_of_scope'], ['web/steal.css'])
        self.assertIn('.github/workflows/ci.yml', bad['prohibited_hits'])
        self.assertEqual(len(bad['invalid_paths']), 2)
        self.assertNotIn(FAKE_SECRET, str(bad))

    def test_diff_folder_manifests(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'a.txt').write_text('one')
            (root / 'b.txt').write_text('two')
            before = super_team_model.manifest_folder(root)
            (root / 'b.txt').write_text('two-mod')
            (root / 'c.txt').write_text('three')
            (root / 'a.txt').unlink()
            after = super_team_model.manifest_folder(root)
            self.assertEqual(lanes.diff_folder_manifests(before, after), ['a.txt', 'b.txt', 'c.txt'])


class RunLanesTests(unittest.TestCase):
    def test_parallel_run_assembles_and_runs_verifier(self):
        barrier = threading.Barrier(3, timeout=5)
        verifier_seen = []

        def dispatch(req):
            barrier.wait()
            return {
                'lane': req['lane'],
                'touched_paths': [req['lane'] + '/out.svg'],
                'summary': 'fait avec ' + FAKE_SECRET,
            }

        def verifier(payload):
            verifier_seen.append(payload['assembled_paths'])
            return {'ok': True, 'summary': 'contrôles OK'}

        report = lanes.run_lanes(
            lane_specs(), lane_assignments(), 'Décline la charte ' + FAKE_SECRET,
            dispatch_fn=dispatch, verifier_fn=verifier,
        )
        self.assertTrue(report['ok'])
        self.assertEqual(report['decision'], 'assembled')
        self.assertEqual(report['assembled_paths'], ['identite/out.svg', 'print/out.svg', 'web/out.svg'])
        self.assertEqual(verifier_seen, [['identite/out.svg', 'print/out.svg', 'web/out.svg']])
        self.assertEqual(report['verifier']['status'], 'passed')
        self.assertNotIn(FAKE_SECRET, str(report))
        body = {k: v for k, v in report.items() if k != 'report_sha256'}
        self.assertEqual(report['report_sha256'], handoff_envelope.canonical_sha256(body))

    def test_g1_overlap_scope_violation_spoof_missing_paths_and_verifier_fail(self):
        called = []

        def noop(req):
            called.append(req['lane'])
            return {'lane': req['lane'], 'touched_paths': []}

        with self.assertRaises(PermissionError):
            lanes.run_lanes(lane_specs(), lane_assignments(['metaai', 'ironclaw', 'chatgpt']), 'q', dispatch_fn=noop)
        self.assertEqual(called, [])

        # Violation de périmètre -> vérifieur jamais appelé.
        verifier_called = []

        def bad_scope(req):
            paths = ['web/ok.svg'] if req['lane'] == 'web' else [req['lane'] + '/a.svg']
            if req['lane'] == 'print':
                paths.append('identite/leak.svg')
            return {'lane': req['lane'], 'touched_paths': paths}

        rep_scope = lanes.run_lanes(
            lane_specs(), lane_assignments(), 'q', dispatch_fn=bad_scope,
            verifier_fn=lambda p: verifier_called.append(p) or {'ok': True},
        )
        self.assertFalse(rep_scope['ok'])
        self.assertEqual(rep_scope['decision'], 'scope_violation')
        self.assertEqual(verifier_called, [])

        # touched_paths absent ou lane usurpée -> erreur fail-closed.
        def bad_contract(req):
            if req['lane'] == 'identite':
                return {'lane': 'web', 'touched_paths': ['web/x.svg']}
            if req['lane'] == 'web':
                return {'lane': 'web'}
            return {'lane': 'print', 'touched_paths': ['print/ok.svg']}

        rep_err = lanes.run_lanes(lane_specs(), lane_assignments(), 'q', dispatch_fn=bad_contract)
        self.assertFalse(rep_err['ok'])
        self.assertEqual(rep_err['decision'], 'lane_failed')

        # Vérifieur en échec -> verifier_failed.
        rep_ver = lanes.run_lanes(
            lane_specs(), lane_assignments(), 'q',
            dispatch_fn=lambda req: {'lane': req['lane'], 'touched_paths': [req['lane'] + '/x.svg']},
            verifier_fn=lambda p: {'ok': False, 'summary': 'DPI insuffisant'},
        )
        self.assertFalse(rep_ver['ok'])
        self.assertEqual(rep_ver['decision'], 'verifier_failed')


class ExportArchiveTests(unittest.TestCase):
    def test_deterministic_readonly_archive_and_refusals(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / 'deliverables'
            (src / 'logo').mkdir(parents=True)
            (src / 'logo/main.svg').write_text('<svg/>')
            (src / 'notes.txt').write_text('palette')
            out1 = base / 'export1.zip'
            out2 = base / 'export2.zip'
            verdicts = [{'role': 'securite', 'verdict': 'approve', 'note': 'ok ' + FAKE_SECRET}]

            r1 = ship.build_export_archive(src, out1, verdicts=verdicts, metadata={'client': 'Acme ' + FAKE_SECRET})
            r2 = ship.build_export_archive(src, out2, verdicts=verdicts, metadata={'client': 'Acme ' + FAKE_SECRET})
            self.assertEqual(r1['archive_sha256'], r2['archive_sha256'])
            self.assertEqual(r1['manifest_sha256'], r2['manifest_sha256'])
            self.assertEqual(r1['file_count'], 2)
            self.assertEqual(r1['redacted_count'], 2)
            self.assertEqual(stat.S_IMODE(os.lstat(out1).st_mode), 0o444)

            with zipfile.ZipFile(out1) as zf:
                names = zf.namelist()
                self.assertEqual(names, ['artifacts/logo/main.svg', 'artifacts/notes.txt', 'manifest.json'])
                manifest = json.loads(zf.read('manifest.json').decode('utf-8'))
                self.assertNotIn(FAKE_SECRET, json.dumps(manifest))
                self.assertEqual(manifest['folder_sha256'], r1['folder_sha256'])

            # Refus d'écrasement silencieux et refus de destination dans source_dir.
            with self.assertRaises(FileExistsError):
                ship.build_export_archive(src, out1)
            with self.assertRaises(ValueError):
                ship.build_export_archive(src, src / 'inside.zip')

            # Refus des symlinks dans source_dir.
            (src / 'escape').symlink_to('/etc/hosts')
            with self.assertRaises(ValueError):
                ship.build_export_archive(src, base / 'export3.zip')


class OperatorSignoffTests(unittest.TestCase):
    def test_signoff_requires_operator_and_binds_target_sha(self):
        target = 'a' * 64
        v_sha = 'b' * 64
        req = ship.create_signoff_request(
            target, scope='livraison', action='export client ' + FAKE_SECRET,
            deliverables=['export.zip'], verdict_sha256s=[v_sha],
        )
        self.assertEqual(req['status'], 'awaiting_operator_signoff')
        self.assertNotIn(FAKE_SECRET, str(req))

        # Un modèle ou vérifieur ne peut jamais signer.
        for bad_rank in ('model', 'verifier', 'admin', None):
            with self.assertRaises(PermissionError):
                ship.record_operator_signoff(req, decision='approved', actor='bot', authority_rank=bad_rank)

        # Une requête altérée est refusée.
        tampered = copy.deepcopy(req)
        tampered['action'] = 'autre action'
        with self.assertRaisesRegex(ValueError, 'request_sha256'):
            ship.record_operator_signoff(tampered, decision='approved', actor='olivier', authority_rank='operator')

        # Une requête malformée mais scellée lève ValueError (jamais KeyError).
        malformed = {'adapter': 'operator_signoff'}
        malformed['request_sha256'] = handoff_envelope.canonical_sha256(malformed)
        with self.assertRaises(ValueError):
            ship.record_operator_signoff(malformed, decision='approved', actor='olivier', authority_rank='operator')

        # Rejet explicite : non approuvé.
        rejected = ship.record_operator_signoff(
            req, decision='rejected', actor='olivier', authority_rank='operator', reason='à revoir')
        self.assertFalse(rejected['approved'])
        self.assertFalse(ship.verify_operator_signoff(rejected, expected_target_sha256=target)[0])

        # Approbation valide, compatible avec handoff_envelope OPERATOR_STAGES.
        approved = ship.record_operator_signoff(
            req, decision='approved', actor='olivier', authority_rank='operator',
            reason='validé ' + FAKE_SECRET, signed_at='2026-12-30T15:00:00Z',
        )
        self.assertTrue(approved['approved'])
        self.assertNotIn(FAKE_SECRET, str(approved))
        self.assertEqual(ship.verify_operator_signoff(approved, expected_target_sha256=target), (True, []))
        self.assertFalse(ship.verify_operator_signoff(approved, expected_target_sha256='c' * 64)[0])
        env = handoff_envelope.build_envelope('Livrer', prior_stage_refs=[approved['prior_stage_ref']])
        self.assertTrue(handoff_envelope.verify_envelope(env)[0])

        forged = copy.deepcopy(approved)
        forged['actor'] = 'mallory'
        self.assertFalse(ship.verify_operator_signoff(forged, expected_target_sha256=target)[0])


class CompatibilityTests(unittest.TestCase):
    def test_python39_syntax_and_packaging(self):
        for name in ('super_team_lanes.py', 'super_team_ship.py', 'tests/test_super_team_lanes_ship.py'):
            ast.parse((SOURCE / name).read_text(encoding='utf-8'), feature_version=(3, 9))
        self.assertIn('super_team_lanes.py', package_helpers.ASSETS)
        self.assertIn('super_team_ship.py', package_helpers.ASSETS)


if __name__ == '__main__':
    unittest.main()
