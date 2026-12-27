"""#700 : rapport en lecture seule sur les délégations passées."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HELPERS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HELPERS))
import delegation_report as dr
from delegation_store import Store
import routing_events

START = 1_797_000_000.0
DAY = 86400.0
CANARY = 'canari-secret-7f3a'


class DelegationReportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / 'state'
        self.state.mkdir()
        self.path = self.state / 'expert.sqlite'
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        os.chmod(self.path, 0o600)
        routing_events.setup(self.db)
        self.clock = START
        self.store = Store(self.db, 'scope', now=lambda: self.clock)
        clock = patch.object(routing_events.time, 'time', lambda: self.clock)
        clock.start()
        self.addCleanup(clock.stop)
        self.count = 0

    def event(self, route, state=None, key=None, kind='routed'):
        extra = {'requested': {'backend': 'x'}} if kind == 'routing_substituted' else {}
        ident = routing_events.record(self.db, kind, 'reprise_delegate', route, served={'backend': route},
                                      request_key=key, **extra)
        if state:
            routing_events.finalize(self.db, ident, state)
        return ident

    def delegate(self, route, status, *, state=None, seconds=60, gap=600, key=True):
        """Une délégation complète ; `state` = ce que routing_events a gardé si différent du reçu."""
        self.count += 1
        name = '%s-%d' % (CANARY, self.count) if key else None
        if key:
            self.assertIsNone(self.store.begin(name, {'question': CANARY, 'n': self.count}))
        ident = self.event(route, key=name)
        self.clock += seconds
        if key:
            self.store.finish(name, {'status': status, 'backend': route, 'response': CANARY})
        routing_events.finalize(self.db, ident, state or status)
        self.clock += gap
        return name

    def report(self, **options):
        self.db.commit()
        return dr.report(self.state, now=self.clock, **options)

    def test_final_outcome_is_recovered_from_the_receipt(self):
        self.delegate('metaai', 'finished', state='dispatched')
        self.delegate('codex', 'interrupted', state='awaiting_approval')
        self.delegate('metaai', 'admitted', state='dispatched')
        self.delegate('codex', 'finished', state='running', key=False)
        total = self.report()['total']
        self.assertEqual((total['success'], total['failure'], total['recovered']), (1, 1, 2))
        self.assertEqual(total['missing_causes'], {'no_key': 1, 'pending': 1})

    def test_admission_marked_finished_is_not_a_success(self):
        # Anciens reçus Meta AI (`dispatched`) et reçus Claude Desktop (`finished`) : la demande est partie, rien de plus.
        for index, (route, state) in enumerate((('metaai', 'dispatched'), ('claude-desktop', 'finished'))):
            key = 'k%d' % index
            self.store.begin(key, {'n': index})
            self.event(route, state, key)
            self.store.finish(key, {'status': 'finished', 'backend': route, 'admission_only': True, 'response': None})
        self.store.begin('ancien', {'n': 2})
        self.event('metaai', 'dispatched', 'ancien')
        self.store.finish('ancien', {'status': 'finished', 'backend': 'metaai', 'response': None})  # sans marqueur
        result = self.report()
        self.assertEqual(result['total']['missing_causes'], {'pending': 3})
        self.assertEqual((result['total']['usable'], result['total']['recovered']), (0, 0))
        self.assertEqual(result['baselines']['evaluated'], 0)

    def test_late_answer_is_a_success_even_if_the_marker_remains(self):
        self.store.begin('k', {'n': 0})
        self.event('codex', 'running', 'k')
        self.store.finish('k', {'status': 'finished', 'backend': 'codex', 'admission_only': True, 'response': 'ok'})
        self.assertEqual(self.report()['total']['success'], 1)

    def test_substitution_counts_one_delegation_per_route(self):
        # Même séquence que expert_mcp : refus de dsh, envoi à chatgpt, puis trace.
        self.store.begin('k', {'n': 1})
        self.event('dsh', 'timed_out', 'k')
        self.clock += 200
        self.event('chatgpt', 'finished', 'k')
        self.clock += 45
        self.event('chatgpt', key='k', kind='routing_substituted')
        self.store.finish('k', {'status': 'finished', 'backend': 'chatgpt', 'response': 'ok'})
        result = self.report()
        self.assertEqual(result['substitution_traces'], 1)
        self.assertEqual({name: row['total'] for name, row in result['routes'].items()}, {'chatgpt': 1, 'dsh': 1})
        # La fin notée sous cette clé est celle de chatgpt : dsh s'arrête quand chatgpt démarre.
        self.assertEqual(result['routes']['dsh']['median_s'], 200)
        self.assertEqual(result['routes']['chatgpt']['median_s'], 45)

    def test_receipt_of_another_route_proves_nothing(self):
        self.store.begin('k', {'n': 1})
        self.event('dsh', key='k')
        self.store.finish('k', {'status': 'finished', 'backend': 'chatgpt', 'response': 'ok'})
        self.assertEqual(self.report()['total']['missing_causes'], {'other_route': 1})

    def test_orphan_substitution_trace_is_kept(self):
        self.event('chatgpt', 'finished', 'k', kind='routing_substituted')
        result = self.report()
        self.assertEqual((result['substitution_traces'], result['total']['success']), (0, 1))

    def test_needs_review_and_refusals_are_not_failures(self):
        for status in ('needs_review', 'quota_blocked', 'dispatch_refused', 'engine_unavailable'):
            self.delegate('chatgpt', status)
        total = self.report()['total']
        self.assertEqual((total['failure'], total['review'], total['not_done'], total['usable']), (0, 1, 3, 0))

    def test_repeated_duration_reveals_a_time_limit(self):
        for _ in range(3):
            self.delegate('dsh', 'timed_out', seconds=300)
        self.delegate('dsh', 'failed', seconds=2)
        groups = {row['status']: row for row in self.report()['failures']}
        self.assertEqual(groups['timed_out']['repeated_s'], [300, 3])
        self.assertEqual((groups['failed']['min_s'], groups['failed']['repeated_s']), (2, None))
        self.assertIn('dsh, timed_out : 3, dont 3 à 300 s', dr.render(self.report()))

    def test_known_defect_is_shown_but_never_counted_against_the_agent(self):
        for _ in range(25):
            self.delegate('dsh', 'timed_out', seconds=300)
        self.delegate('codex', 'failed')
        self.delegate('dsh', 'timed_out', seconds=900)  # nouvelle limite : un vrai échec
        self.delegate('dsh', 'finished')
        result = self.report()
        total, gate = result['total'], result['predictor']
        self.assertEqual((total['failure'], total['known_defects'], total['usable']), (27, 25, 3))
        self.assertEqual((gate['failures'], gate['ready']), (2, False))
        self.assertEqual((result['baselines']['evaluated'], result['baselines']['failures']), (3, 2))
        known, *others = result['failures']
        self.assertEqual((known['count'], known['defect']['issue'], known['defect']['after_fix']), (25, 696, 0))
        self.assertEqual([row['defect'] for row in others], [None, None])
        self.assertNotIn('Attention', dr.render(result))

    def test_credit_refusal_noted_failed_is_not_a_failure(self):
        # Reçu de DSH quand le fournisseur refuse faute de crédit. Avec des tokens consommés, l'échec reste un échec.
        for index, (error, usage) in enumerate((('PI_AI_ERROR 402 no API allowance', None),
                                                ('PI_AI_ERROR 402 no API allowance', {'input': 0, 'steps_with_usage': 1}),
                                                ('PI_AI_ERROR 402 no API allowance', {'input': 12, 'steps_with_usage': 1}),
                                                ('PI_AI_ERROR 500 après 402 essais', None))):
            key = 'k%d' % index
            self.store.begin(key, {'n': index})
            self.event('dsh', 'failed', key)
            self.store.finish(key, {'status': 'failed', 'backend': 'dsh', 'error': error, 'usage': usage})
        result = self.report()
        total = result['total']
        self.assertEqual((total['failure'], total['not_done'], total['credit_refusals']), (2, 2, 2))
        self.assertEqual(result['predictor']['failures'], 2)
        self.assertIn('2 refus de crédit', dr.render(result))

    def test_known_defect_seen_after_its_fix_is_flagged(self):
        self.clock = dr.KNOWN_DEFECTS[0]['fixed_at'] + DAY
        self.delegate('dsh', 'timed_out', seconds=300)
        result = self.report()
        self.assertEqual(result['failures'][0]['defect']['after_fix'], 1)
        self.assertEqual(result['predictor']['failures'], 0)
        self.assertIn('Attention : 1 après ce correctif', dr.render(result))

    def test_replay_never_uses_an_unfinished_outcome(self):
        # Le premier tour échoue, mais après le deuxième choix : rien à savoir à ce moment-là.
        rows = [{'ts': 0.0, 'end': 100.0, 'route': 'dsh', 'outcome': 'failure'},
                {'ts': 50.0, 'end': 60.0, 'route': 'dsh', 'outcome': 'success'}]
        for model in dr.baselines(rows)['models'].values():
            self.assertEqual(model['brier'], 0.25)
        rows[1]['ts'], rows[1]['end'] = 100.0, 110.0
        self.assertEqual(dr.baselines(rows)['models']['constant']['brier'], round((0.25 + (1 - 1 / 3) ** 2) / 2, 4))

    def test_route_history_beats_the_constant_when_routes_differ(self):
        for index in range(120):
            self.delegate('codex', 'finished')
            self.delegate('dsh', 'failed' if index % 4 else 'finished')
        scores = self.report()['baselines']
        self.assertLess(scores['models']['route_30d']['brier'], scores['models']['constant']['brier'])
        self.assertGreater(scores['models']['route_30d']['failures_in_riskiest'],
                           scores['models']['constant']['failures_in_riskiest'])

    def test_predictor_needs_enough_failures_on_two_routes(self):
        for _ in range(25):
            self.delegate('dsh', 'failed')
        self.assertFalse(self.report()['predictor']['ready'])
        self.delegate('codex', 'failed')
        self.assertTrue(self.report()['predictor']['ready'])

    def test_delay_uses_mean_and_recent_rates(self):
        self.delegate('codex', 'finished', gap=0)
        self.clock = START + 100 * DAY
        for _ in range(9):
            self.delegate('codex', 'finished', seconds=0, gap=0)
        row = self.report(window_days=10)['routes']['codex']
        self.assertEqual((row['per_day'], row['per_day_window']), (0.1, 0.9))
        self.assertEqual((row['weeks_to_target'], row['weeks_to_target_window']), (285.7, 31.7))

    def test_no_content_leaves_the_database_and_nothing_is_written(self):
        self.delegate('dsh', 'finished')
        self.event(CANARY + ' route libre', 'état ' + CANARY, CANARY)
        self.db.commit()
        before = hashlib.sha256(self.path.read_bytes()).hexdigest(), sorted(os.listdir(self.state))
        text, data = io.StringIO(), io.StringIO()
        for stream, argv in ((text, []), (data, ['--json'])):
            with contextlib.redirect_stdout(stream):
                self.assertEqual(dr.main(HELPERS, ['--state', str(self.state), *argv]), 0)
        self.assertNotIn(CANARY, text.getvalue() + data.getvalue())
        self.assertIn('autre', json.loads(data.getvalue())['routes'])
        self.assertEqual(before, (hashlib.sha256(self.path.read_bytes()).hexdigest(), sorted(os.listdir(self.state))))

    def test_processes_left_are_counted_per_route_and_unknown_is_not_zero(self):
        self.assertNotIn('Processus restés', dr.render(self.report() | {'total': {'total': 0}}))
        cases = (('dsh', 0), ('dsh', 2), ('dsh', None), ('claude-code', 0), ('codex', 'absent'))
        for index, (route, count) in enumerate(cases):
            key = 'k%d' % index
            self.store.begin(key, {'n': index})
            self.event(route, 'finished', key)
            extra = {} if count == 'absent' else {'processes_left': count}
            self.store.finish(key, {'status': 'finished', 'backend': route, 'response': CANARY} | extra)
        result = self.report()
        self.assertEqual(result['leftovers'], {
            'target': 50, 'measured': 3, 'with_left': 1, 'routes': {
                'claude-code': {'measured': 1, 'with_left': 0, 'unmeasured': 0},
                'dsh': {'measured': 2, 'with_left': 1, 'unmeasured': 1}}})
        text = dr.render(result)
        self.assertIn('Processus restés après un tour : 1 tour(s) concerné(s) sur 3 mesuré(s), bilan à 50', text)
        self.assertIn('  dsh : 1 sur 2 ; 1 non mesuré(s)', text)

    def test_transport_metrics_aggregate_pool_queue_and_streams_without_content(self):
        import delegation_stream
        import expert_queue
        delegation_stream.install(self.db)
        expert_queue.install(self.db)
        rows = (
            ('codex', {'reused_session': True}, 0),
            ('codex', {'reused_session': False}, 120),
            ('dsh', {}, 480),
            ('dsh', {'reused_session': 'invalid'}, True),
        )
        for index, (route, extra, wait_ms) in enumerate(rows):
            key = '%s-t%d' % (CANARY, index)
            self.store.begin(key, {'n': index})
            self.event(route, 'finished', key)
            self.store.finish(key, {'status': 'finished', 'backend': route, 'response': CANARY} | extra)
            expert_queue.record_wait(self.db, 'scope', key, wait_ms)
        self.db.execute("INSERT INTO delegation_stream_chunks VALUES ('scope', ?, 1, 'delta', ?, ?)",
                        (CANARY + '-t0', CANARY, self.clock))
        self.db.execute("INSERT INTO delegation_stream_chunks VALUES ('scope', ?, 2, 'status', 'stream_truncated', ?)",
                        (CANARY + '-t0', self.clock))
        self.db.execute("INSERT INTO delegation_stream_chunks VALUES ('scope', ?, 1, 'delta', 'ok', ?)",
                        (CANARY + '-t1', self.clock))
        result = self.report()
        self.assertEqual(result['transport'], {
            'pool': {'measured': 2, 'hits': 1, 'hit_rate': 0.5},
            'queue': {'measured': 3, 'waited': 2, 'waited_median_ms': 300.0, 'waited_p90_ms': 480.0, 'max_ms': 480.0},
            'streams': {'total': 2, 'truncated': 1},
        })
        text = dr.render(result)
        self.assertIn('Pool Codex : 1 réutilisation(s) sur 2 mesurée(s) (50 %)', text)
        self.assertIn('File FIFO : 2 attente(s) sur 3 mesurée(s) (médiane 300 ms, 9 sur 10 480 ms, max 480 ms)', text)
        self.assertIn('Flux rédigés : 1 tronqué(s) sur 2', text)
        self.assertNotIn(CANARY, text + json.dumps(result))

    def test_command_line(self):
        environment = os.environ | {'REPRISE_STATE': str(self.state)}
        run = lambda: subprocess.run([sys.executable, str(HELPERS / 'reprise'), 'delegation-report'],
                                     capture_output=True, text=True, env=environment)
        self.db.commit()
        self.assertEqual(run().stdout.strip(), 'Aucune délégation enregistrée.')
        environment['REPRISE_STATE'] = str(self.state / 'absent')
        missing = run()
        self.assertEqual(missing.returncode, 1)
        self.assertIn('Base expert.sqlite absente', missing.stderr)
        self.assertFalse((self.state / 'absent').exists())


if __name__ == '__main__':
    unittest.main()
