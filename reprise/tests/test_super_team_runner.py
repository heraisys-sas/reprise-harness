"""#653 lot 3 (Lot B) : préflight G1, review_panel (fresh_context, politiques) et council (blind_vote)."""
import ast
from pathlib import Path
import sys
import threading
import time
import unittest

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import handoff_envelope
import package_helpers
import super_team_model
import super_team_runner as runner

FAKE_SECRET = 'ghp_' + 'A1b2C3d4' * 5  # forme de jeton synthétique
SHA = 'a' * 64
SHA2 = 'b' * 64


def panel_spec(**over):
    spec = {
        'roles': ['correction', 'securite', 'maintenabilite', 'tests'],
        'fresh_context': True,
        'ship_policy': 'no_blocker',
        'max_cycles': 3,
    }
    spec.update(over)
    return spec


def assignments(harnesses=None):
    roles = ['correction', 'securite', 'maintenabilite', 'tests']
    chosen = harnesses or ['metaai', 'chatgpt', 'claude-desktop', 'dsh']
    items = []
    for role, harness in zip(roles, chosen):
        item = {'role': role, 'harness': harness}
        if harness == 'dsh':
            item['route'] = {'provider': 'asi-cloud', 'model': 'asi1'}
        items.append(item)
    return items


class PreflightBillingTests(unittest.TestCase):
    def test_free_and_included_pass_and_sod_warning_is_non_blocking(self):
        result = runner.preflight_billing([
            {'role': 'correction', 'harness': 'metaai'},
            {'role': 'securite', 'harness': 'metaai'},
            {'role': 'maintenabilite', 'harness': 'claude-desktop'},
            {'role': 'tests', 'harness': 'dsh', 'route': {'provider': 'asi-cloud', 'model': 'asi1'}},
        ])
        self.assertTrue(result['ok'])
        self.assertEqual(result['refused'], [])
        self.assertEqual(result['by_billing']['free'], 3)
        self.assertEqual(result['by_billing']['included'], 1)
        self.assertEqual(result['sod_warnings'], [{
            'code': 'same_backend_sod',
            'harness': 'metaai',
            'roles': ['correction', 'securite'],
            'non_blocking': True,
        }])

    def test_paid_and_unknown_refused_in_auto_mode(self):
        result = runner.preflight_billing([
            {'role': 'r1', 'harness': 'ironclaw'},
            {'role': 'r2', 'harness': 'codex'},
            {'role': 'r3', 'harness': 'dsh', 'route': {'provider': 'deepseek-official', 'model': 'deepseek-chat'}},
            {'role': 'r4', 'harness': 'dsh'},
            {'role': 'r5', 'harness': 'inexistant'},
        ])
        self.assertFalse(result['ok'])
        reasons = {(item['role'], item['billing'], item['reason']) for item in result['refused']}
        self.assertEqual(reasons, {
            ('r1', 'paid', 'paid_refused'),
            ('r2', 'unknown', 'unknown_billing_refused'),
            ('r3', 'paid', 'paid_refused'),
            ('r4', 'unknown', 'unknown_billing_refused'),
            ('r5', 'unknown', 'unknown_billing_refused'),
        })

    def test_allow_paid_admits_paid_but_still_refuses_unknown(self):
        ok = runner.preflight_billing([
            {'role': 'r1', 'harness': 'ironclaw'},
            {'role': 'r2', 'harness': 'dsh', 'route': {'provider': 'deepseek-official', 'model': 'v3'}},
        ], allow_paid=True)
        self.assertTrue(ok['ok'])
        blocked = runner.preflight_billing([
            {'role': 'r1', 'harness': 'ironclaw'},
            {'role': 'r2', 'harness': 'codex'},
        ], allow_paid=True)
        self.assertFalse(blocked['ok'])
        self.assertEqual([item['role'] for item in blocked['refused']], ['r2'])


class ReviewPanelRequestTests(unittest.TestCase):
    def test_builds_deterministic_requests_with_redacted_envelope(self):
        reqs = runner.build_review_panel_requests(
            panel_spec(),
            assignments(),
            'Corrige le module avec ' + FAKE_SECRET,
            acceptance_criteria=['Sans ' + FAKE_SECRET],
            artifacts=[{'space': 'code', 'path': 'reprise/app.py', 'workspace_kind': 'git', 'sha256': SHA}],
            prior_stage_refs=[{'stage': 'spec', 'sha256': SHA2, 'authority_rank': 'model'}],
            cycle=2,
        )
        self.assertEqual(len(reqs), 4)
        env_sha = reqs[0]['envelope_sha256']
        self.assertEqual([r['role'] for r in reqs], ['correction', 'securite', 'maintenabilite', 'tests'])
        for req in reqs:
            self.assertEqual(req['envelope_sha256'], env_sha)
            self.assertTrue(req['fresh_context'])
            self.assertIsNone(req['thread_id'])
            self.assertFalse(req['resume'])
            self.assertTrue(req['request_key'].startswith('panel-%s-c2-' % env_sha[:12]))
            self.assertNotIn(FAKE_SECRET, req['prompt'])
            self.assertNotIn(FAKE_SECRET, str(req['envelope']))
            self.assertIn('authority_rank: operator', req['prompt'])
            self.assertIn('authority_rank=model', req['prompt'])
            ok, errors = handoff_envelope.verify_envelope(req['envelope'])
            self.assertTrue(ok, errors)

    def test_rejects_invalid_panel_and_fresh_context_reuse(self):
        with self.assertRaises(ValueError):
            runner.build_review_panel_requests(panel_spec(roles=['a', 'b']), assignments()[:2], 'q')
        with self.assertRaises(ValueError):
            runner.build_review_panel_requests(panel_spec(roles=['a', 'b', 'c', 'd', 'e']), assignments(), 'q')
        with self.assertRaises(ValueError):
            runner.build_review_panel_requests(panel_spec(fresh_context=False), assignments(), 'q')
        with self.assertRaises(ValueError):
            runner.build_review_panel_requests(panel_spec(max_cycles=4), assignments(), 'q')
        with self.assertRaises(ValueError):
            runner.build_review_panel_requests(panel_spec(), assignments(), 'q', cycle=4)
        with self.assertRaises(ValueError):
            runner.build_review_panel_requests(panel_spec(ship_policy='yolo'), assignments(), 'q')

        for forbidden in ({'thread_id': 'tid-secret-123'}, {'chatId': 'chat-123'}, {'resume': True}):
            bad = assignments()
            bad[0].update(forbidden)
            with self.subTest(forbidden=forbidden), self.assertRaises(ValueError) as caught:
                runner.build_review_panel_requests(panel_spec(), bad, 'q')
            self.assertNotIn('tid-secret-123', str(caught.exception))


class EvaluatePanelTests(unittest.TestCase):
    def _review(self, role, verdict='approve', findings=(), thread_id=None):
        item = {'role': role, 'verdict': verdict, 'findings': list(findings)}
        if thread_id is not None:
            item['thread_id'] = thread_id
        return item

    def test_all_four_ship_policies_and_minor_backlog(self):
        clean_with_minor = [
            self._review('r1', 'approve', [{'severity': 'MINEUR', 'summary': 'Typo ' + FAKE_SECRET}]),
            self._review('r2', 'request_changes', [{'severity': 'MAJEUR', 'summary': 'Nommage'}]),
            self._review('r3', 'approve'),
        ]
        no_blk = runner.evaluate_panel('no_blocker', clean_with_minor)
        self.assertTrue(no_blk['passed'])
        self.assertEqual(no_blk['decision'], 'ship_ready')
        self.assertEqual(len(no_blk['backlog']), 1)
        self.assertEqual(len(no_blk['majors']), 1)
        self.assertEqual(no_blk['redacted_count'], 1)
        self.assertNotIn(FAKE_SECRET, str(no_blk))

        all_app = runner.evaluate_panel('all_approve', clean_with_minor)
        self.assertFalse(all_app['passed'])
        self.assertEqual(all_app['decision'], 'revise')

        maj = runner.evaluate_panel('majority', clean_with_minor)
        self.assertTrue(maj['passed'])
        self.assertEqual(maj['decision'], 'ship_ready')

        tie_reviews = [self._review('r1', 'approve'), self._review('r2', 'request_changes')]
        self.assertFalse(runner.evaluate_panel('majority', tie_reviews)['passed'])

        signoff = runner.evaluate_panel('operator_signoff', clean_with_minor)
        self.assertFalse(signoff['passed'])
        self.assertEqual(signoff['decision'], 'awaiting_operator_signoff')

    def test_blocker_revises_then_escalates_at_max_cycles(self):
        blocked = [
            self._review('r1', 'request_changes', [{'severity': 'BLOQUANT', 'summary': 'Faille'}]),
            self._review('r2', 'approve'),
            self._review('r3', 'approve'),
        ]
        c1 = runner.evaluate_panel('no_blocker', blocked, cycle=1, max_cycles=3)
        self.assertFalse(c1['passed'])
        self.assertEqual(c1['decision'], 'revise')
        c3 = runner.evaluate_panel('no_blocker', blocked, cycle=3, max_cycles=3)
        self.assertFalse(c3['passed'])
        self.assertEqual(c3['decision'], 'escalate_operator')
        self.assertEqual(
            runner.evaluate_panel('operator_signoff', blocked, cycle=3, max_cycles=3)['decision'],
            'escalate_operator',
        )
        self.assertEqual(
            runner.evaluate_panel('operator_signoff', blocked, cycle=1, max_cycles=3)['decision'],
            'revise',
        )

    def test_reused_thread_id_and_reviewer_error(self):
        with self.assertRaises(ValueError) as caught:
            runner.evaluate_panel('no_blocker', [
                self._review('r1', thread_id='same-tid-secret'),
                self._review('r2', thread_id='same-tid-secret'),
                self._review('r3'),
            ])
        self.assertNotIn('same-tid-secret', str(caught.exception))
        with self.assertRaises(ValueError):
            runner.evaluate_panel('no_blocker', [
                self._review('r1', thread_id='prev-tid'),
                self._review('r2'),
                self._review('r3'),
            ], prior_thread_ids=['prev-tid'])

        errored = runner.evaluate_panel('no_blocker', [
            self._review('r1', 'approve'),
            self._review('r2', 'error'),
            self._review('r3', 'approve'),
        ], cycle=1)
        self.assertFalse(errored['passed'])
        self.assertTrue(errored['has_error'])
        self.assertEqual(errored['decision'], 'revise')


class RunReviewPanelTests(unittest.TestCase):
    def test_runs_concurrently_and_blocks_g1_without_calling_dispatch(self):
        called = []

        def boom(req):
            called.append(req)
            return {'role': req['role'], 'verdict': 'approve', 'findings': []}

        bad = assignments(['metaai', 'ironclaw', 'chatgpt', 'dsh'])
        with self.assertRaises(PermissionError):
            runner.run_review_panel(panel_spec(), bad, 'q', dispatch_fn=boom)
        self.assertEqual(called, [])

        barrier = threading.Barrier(4, timeout=5)
        lock = threading.Lock()
        seen_keys = []

        def parallel_dispatch(req):
            barrier.wait()
            with lock:
                seen_keys.append(req['request_key'])
            if req['role'] == 'tests':
                raise RuntimeError('token=' + FAKE_SECRET)
            return {
                'role': req['role'],
                'verdict': 'approve',
                'thread_id': 'tid-' + req['role'],
                'findings': [],
            }

        t0 = time.monotonic()
        report = runner.run_review_panel(panel_spec(), assignments(), 'demande', dispatch_fn=parallel_dispatch)
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(len(seen_keys), 4)
        self.assertFalse(report['passed'])
        self.assertTrue(report['has_error'])
        self.assertNotIn(FAKE_SECRET, str(report))
        self.assertEqual(len(report['thread_ids']), 3)
        self.assertEqual(len(report['report_sha256']), 64)
        self.assertEqual(report['preflight']['sod_warnings'], [])

        # Vérifie que report_sha256 scelle l'ensemble du rapport final.
        body = {k: v for k, v in report.items() if k != 'report_sha256'}
        self.assertEqual(report['report_sha256'], handoff_envelope.canonical_sha256(body))

        # Un dispatch_fn qui usurpe un autre rôle est marqué en erreur (fail-closed).
        def spoof_dispatch(req):
            if req['role'] == 'securite':
                return {'role': 'correction', 'verdict': 'approve', 'findings': []}
            return {'role': req['role'], 'verdict': 'approve', 'findings': []}

        spoofed = runner.run_review_panel(panel_spec(), assignments(), 'demande', dispatch_fn=spoof_dispatch)
        self.assertFalse(spoofed['passed'])
        self.assertTrue(spoofed['has_error'])
        sec = next(r for r in spoofed['reviews'] if r['role'] == 'securite')
        self.assertEqual(sec['verdict'], 'error')


class CouncilTests(unittest.TestCase):
    def test_anonymise_is_deterministic_strips_identity_and_redacts(self):
        props = [
            {'id': 'p1', 'content': 'Approche A avec ' + FAKE_SECRET, 'model': 'm1', 'harness': 'chatgpt',
             'author': 'alice', 'backend': 'chatgpt', 'persona_id': 'arch'},
            {'id': 'p2', 'content': 'Approche B', 'model': 'm2', 'harness': 'metaai', 'author': 'bob'},
            {'id': 'p3', 'content': 'Approche C', 'model': 'm3', 'harness': 'dsh', 'author': 'carol'},
        ]
        first = runner.anonymise_proposals(props, seed='cycle-1')
        second = runner.anonymise_proposals(props, seed='cycle-1')
        self.assertEqual(first, second)
        self.assertEqual([opt['label'] for opt in first['options']], ['Option A', 'Option B', 'Option C'])
        self.assertEqual(first['redacted_count'], 1)
        for opt in first['options']:
            self.assertEqual(set(opt), {'label', 'content', 'content_sha256', 'redacted'})
            self.assertNotIn(FAKE_SECRET, opt['content'])
            for leaked in ('chatgpt', 'metaai', 'dsh', 'alice', 'bob', 'carol', 'm1', 'm2', 'm3', 'arch'):
                self.assertNotIn(leaked, opt['content'])

        # Dépouillement sans égalité.
        tally = runner.tally_blind_vote(first['mapping'], [
            {'voter': 'v1', 'choice': 'Option B', 'reason': 'simple'},
            {'voter': 'v2', 'choice': 'Option B'},
            {'voter': 'v3', 'choice': 'Option A', 'reason': 'risque ' + FAKE_SECRET},
        ])
        self.assertFalse(tally['tie'])
        self.assertEqual(tally['winner'], 'Option B')
        self.assertEqual(tally['decision'], 'selected')
        self.assertEqual(tally['winner_meta']['proposal_id'], first['mapping']['Option B']['proposal_id'])
        self.assertEqual(len(tally['dissents']), 1)
        self.assertNotIn(FAKE_SECRET, str(tally))
        self.assertEqual(tally['redacted_count'], 1)

    def test_blind_vote_tie_escalates_and_rejects_bad_votes(self):
        anon = runner.anonymise_proposals([
            {'id': 'p1', 'content': 'X'},
            {'id': 'p2', 'content': 'Y'},
        ], seed=42)
        tie = runner.tally_blind_vote(anon['mapping'], [
            {'voter': 'v1', 'choice': 'Option A'},
            {'voter': 'v2', 'choice': 'Option B'},
        ])
        self.assertTrue(tie['tie'])
        self.assertIsNone(tie['winner'])
        self.assertEqual(tie['decision'], 'escalate_lead_or_operator')
        self.assertEqual(tie['leaders'], ['Option A', 'Option B'])
        self.assertEqual(len(tie['dissents']), 2)
        self.assertEqual(len(tie['tally_sha256']), 64)

        with self.assertRaises(ValueError):
            runner.tally_blind_vote(anon['mapping'], [
                {'voter': 'v1', 'choice': 'Option A'},
                {'voter': 'v1', 'choice': 'Option B'},
            ])
        with self.assertRaises(ValueError):
            runner.tally_blind_vote(anon['mapping'], [{'voter': 'v1', 'choice': 'Option Z'}])


class CompatibilityTests(unittest.TestCase):
    def test_python39_syntax_and_packaging(self):
        for name in ('super_team_runner.py', 'tests/test_super_team_runner.py'):
            ast.parse((SOURCE / name).read_text(encoding='utf-8'), feature_version=(3, 9))
        self.assertIn('super_team_runner.py', package_helpers.ASSETS)
        self.assertEqual(super_team_model.MAX_CYCLES, 3)


if __name__ == '__main__':
    unittest.main()
