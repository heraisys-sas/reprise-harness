"""#325 : proposeur hors circuit, cycle de vie, verrous, ombre automatique, contrat JSON, CLI."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import policy_shadow  # noqa: E402
import route_confidence  # noqa: E402
import routing_events  # noqa: E402
import rule_proposals as rp  # noqa: E402

DAY = 86400.0


def unreliable_estimate(trials=10):
    return route_confidence.estimate([(0, False)] * trials, now=0)


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.state)
        self.clock = Clock()
        self.store = rp.Store(self.state, now=self.clock)
        self.addCleanup(self.store.close)
        env = patch.dict(os.environ, {policy_shadow.ENV_SWITCH: '1'})
        env.start()
        self.addCleanup(env.stop)


class LifecycleTests(Base):
    def test_fingerprint_depends_on_template_params_only(self):
        a = rp.reliability_proposal('codex', unreliable_estimate(10))
        b = rp.reliability_proposal('codex', unreliable_estimate(30))
        self.assertEqual(rp.fingerprint(a['kind'], a['subject'], a['params']),
                         rp.fingerprint(b['kind'], b['subject'], b['params']))
        self.assertNotEqual(a['evidence'], b['evidence'])
        c = rp.reliability_proposal('chatgpt', unreliable_estimate(10))
        self.assertNotEqual(rp.fingerprint(a['kind'], a['subject'], a['params']),
                            rp.fingerprint(c['kind'], c['subject'], c['params']))
        self.assertIn('P-' + rp.fingerprint(a['kind'], a['subject'], a['params'])[:12], a['rule'])
        self.assertEqual(os.stat(rp.store_path(self.state)).st_mode & 0o777, 0o600)

    def test_candidate_approve_reject_and_rejection_memory(self):
        fp, event = self.store.offer(rp.reliability_proposal('codex', unreliable_estimate(10)))
        self.assertEqual((event, self.store.get(fp)['status']), ('created', 'candidate'))
        self.assertEqual(self.store.offer(rp.reliability_proposal('codex', unreliable_estimate(10)))[1], 'unchanged')
        self.assertEqual(self.store.offer(rp.reliability_proposal('codex', unreliable_estimate(12)))[1], 'modified')
        self.assertEqual(self.store.approve(fp[:10]), fp)
        self.assertEqual(self.store.get(fp)['status'], 'approved')
        self.store.reject(fp)
        row = self.store.get(fp)
        self.assertEqual((row['status'], row['rejected_trials']), ('rejected', 12))
        self.assertEqual(self.store.offer(rp.reliability_proposal('codex', unreliable_estimate(23)))[1], 'kept_rejected')
        self.assertEqual(self.store.offer(rp.reliability_proposal('codex', unreliable_estimate(24)))[1], 'reopened')
        self.assertEqual(self.store.get(fp)['status'], 'candidate')
        events = [e['event'] for e in self.store.events(fp)]
        self.assertEqual(events, ['created', 'modified', 'approved', 'rejected', 'reopened'])
        with self.assertRaises(rp.ProposalError):
            self.store.resolve('zz')
        with self.assertRaises(rp.ProposalError):
            self.store.resolve('00000000')

    def test_expiration_after_fourteen_days(self):
        fp, _ = self.store.offer(rp.reliability_proposal('codex', unreliable_estimate(10)))
        self.clock.t += 14 * DAY - 1
        self.assertEqual(self.store.expire(), [])
        self.clock.t += 1
        self.assertEqual(self.store.expire(), [fp])
        self.assertEqual(self.store.get(fp)['status'], 'expired')
        with self.assertRaisesRegex(rp.ProposalError, 'expired'):
            self.store.approve(fp)
        self.assertEqual(self.store.offer(rp.reliability_proposal('codex', unreliable_estimate(10)))[1], 'unchanged')
        self.assertEqual(self.store.offer(rp.reliability_proposal('codex', unreliable_estimate(11)))[1], 'renewed')

    def test_candidate_cap(self):
        for i in range(rp.MAX_CANDIDATES):
            self.assertEqual(self.store.offer(rp.reliability_proposal('b%d' % i, unreliable_estimate()))[1], 'created')
        self.assertEqual(self.store.offer(rp.reliability_proposal('extra', unreliable_estimate()))[1], 'capped')

    def test_locked_rules_can_only_tighten(self):
        looser = {'kind': 'divergence_review', 'subject': 'x', 'params': {'p': 1}, 'effect': 'looser',
                  'locked': True, 'rule': None, 'evidence': {}, 'evidence_trials': 3}
        with self.assertRaisesRegex(rp.ProposalError, 'verrouillée'):
            self.store.offer(looser)
        # Une ligne « looser » verrouillée (écrite hors proposeur) est refusée à l'approbation.
        fp = rp.fingerprint('divergence_review', 'x', {'p': 1})
        with self.store.db:
            self.store.db.execute("INSERT INTO policy_proposals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                  (fp, 'divergence_review', 'x', 'looser', 1, None, '{}', '{}', 3, 'candidate',
                                   None, 1000.0, 1000.0, 1000.0 + rp.EXPIRY_S))
        with self.assertRaisesRegex(rp.ProposalError, 'verrouillée'):
            self.store.approve(fp)
        for rule in ('[P-x] r_admit("ironclaw") :- r_request("ironclaw", automatic).',
                     'r_refuse(a, "codex") :- r_request("codex", automatic).',
                     '[P-x] r_refuse(a, B) :- r_request(B, automatic), not r_refuse(a, B).'):
            with self.subTest(rule=rule), self.assertRaises(ValueError):
                rp.validate_rule(rule)

    def test_proposer_never_learns_from_r04_and_never_loosens(self):
        journal = []
        for i in range(5):
            journal.append({'ts': i, 'agree': False, 'kind': 'stricter', 'point': 'explicit_admission',
                            'backends': ['ironclaw'], 'engine': {'refused': {'ironclaw': [
                                {'reason': 'paid_consent_required', 'rule': 'R04'}]}}})
            journal.append({'ts': i, 'agree': False, 'kind': 'looser', 'point': 'chain_candidates',
                            'backends': ['codex'], 'engine': {'refused': {}}})
            journal.append({'ts': i, 'agree': False, 'kind': 'stricter', 'point': 'chain_candidates',
                            'backends': ['codex'], 'engine': {'refused': {'codex': [
                                {'reason': 'veto', 'rule': 'R02'}]}}})
        proposals = rp.propose(journal=journal, now=10)
        self.assertEqual([(p['kind'], p['subject'], p['effect'], p['locked']) for p in proposals],
                         [('divergence_review', 'chain_candidates:codex', 'stricter', True)])
        self.assertEqual(proposals[0]['evidence_trials'], 5)
        self.assertEqual(rp.propose(journal=journal[:6], now=10), [])  # < DIVERGENCE_MIN


class ShadowCandidateTests(Base):
    def expert_db(self, failures=10):
        db = sqlite3.connect(self.state / 'expert.sqlite')
        routing_events.setup(db)
        routing_events.declare(db, 'codex', 'included')
        for _ in range(failures):
            routing_events.finalize(db, routing_events.record(db, 'routed', 'reprise_delegate', 'codex'), 'failed')
        db.commit()
        db.close()

    def test_generated_candidate_runs_in_shadow_with_simulated_impact(self):
        self.expert_db()
        observe = dict(state_dir=self.state, db_path=self.state / 'expert.sqlite', mode='automatic',
                       requested=['codex'], actual={'choice': 'codex'}, chain=['codex'], configured=['codex'])
        policy_shadow.observe('chain_candidates', **observe)
        result = rp.generate(self.state)
        self.assertEqual([(r['kind'], r['subject'], r['event']) for r in result['generated']],
                         [('reliability_threshold', 'codex', 'created')])
        fp = result['generated'][0]['fingerprint']
        self.assertEqual([r['fingerprint'] for r in rp.shadow_rules(self.state)], [fp])
        policy_shadow.observe('chain_candidates', **observe)
        last = policy_shadow.read_journal(self.state)[-1]
        self.assertTrue(last['agree'])  # la décision de base n'est pas changée par la candidate
        self.assertEqual(last['candidates'], [{'fingerprint': fp, 'status': 'candidate', 'changed': 'stricter'}])
        report = policy_shadow.report(self.state)
        self.assertEqual(report['candidates'][0]['stricter'], 2 - 1)
        listing = rp.listing(self.state)
        json.dumps(listing)
        self.assertEqual(set(listing), {'schema', 'generated_at', 'decides', 'limits', 'proposals'})
        self.assertEqual(listing['schema'], 'reprise.policy.proposals/v1')
        p = listing['proposals'][0]
        self.assertEqual(set(p), {'fingerprint', 'kind', 'subject', 'status', 'shadow', 'effect', 'locked', 'rule',
                                  'params', 'evidence', 'evidence_trials', 'rejected_trials', 'created_at',
                                  'updated_at', 'expires_at', 'impact', 'events'})
        self.assertEqual((p['effect'], p['locked'], p['shadow']), ('threshold', True, True))
        self.assertEqual(set(p['evidence']) >= {'successes', 'trials', 'n_eff', 'last_seen'}, True)
        self.assertEqual((p['impact']['replayed'], p['impact']['changed'], p['impact']['stricter'],
                          p['impact']['looser']), (2, 2, 2, 0))
        self.assertEqual(p['impact']['changes'][0]['before']['choice'], 'codex')
        self.assertIsNone(p['impact']['changes'][0]['after']['choice'])
        self.assertTrue(rp.render_listing(listing))

    def test_invalid_stored_rule_only_breaks_itself(self):
        self.expert_db(failures=0)
        fp = 'f' * 64
        with self.store.db:
            self.store.db.execute("INSERT INTO policy_proposals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                  (fp, 'reliability_threshold', 'codex', 'threshold', 1, 'garbage(', '{}', '{}', 1,
                                   'candidate', None, 0.0, 0.0, 9e12))
        self.assertEqual(rp.shadow_rules(self.state), [])
        rows = policy_shadow.evaluate_candidates([], {'admitted': [], 'choice': None},
                                                 [{'fingerprint': fp, 'status': 'candidate', 'rule': 'garbage('}])
        self.assertEqual(rows[0]['error'], 'PolicyError')


class CliTests(Base):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rp.main(Path(__file__).resolve().parents[1], ['--state', str(self.state), *argv])
        return code, out.getvalue(), err.getvalue()

    def test_cli_round_trip(self):
        import time
        self.clock.t = time.time()  # la CLI utilise l'horloge réelle (expiration à 14 j)
        fp, _ = self.store.offer(rp.reliability_proposal('codex', unreliable_estimate()))
        code, out, _ = self.run_cli('proposals', 'list', '--json')
        self.assertEqual((code, json.loads(out)['proposals'][0]['fingerprint']), (0, fp))
        self.assertEqual(self.run_cli('proposals', 'approve', fp[:12])[0], 0)
        self.assertEqual(self.run_cli('proposals', 'reject', fp[:12])[0], 0)
        code, _, err = self.run_cli('proposals', 'approve', fp[:12])
        self.assertEqual(code, 2)
        self.assertIn('Refusé', err)
        code, out, _ = self.run_cli('shadow-report', '--json')
        self.assertEqual(json.loads(out)['schema'], 'reprise.policy.shadow-report/v1')
        self.assertEqual(self.run_cli('shadow-report')[0], 0)
        self.assertEqual(self.run_cli('proposals', 'generate', '--json')[0], 0)

    def test_list_without_store_creates_nothing(self):
        empty = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, empty)
        self.assertEqual(rp.listing(empty)['proposals'], [])
        self.assertEqual(list(empty.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
