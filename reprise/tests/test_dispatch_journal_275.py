"""#275 : l'événement de routage d'un tour est clos même quand l'adaptateur lève."""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import dsh_jobs
import expert_mcp
import route_confidence
import routing_events


class DispatchJournalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.bridge = expert_mcp.Bridge(temp.name, {}, Path(temp.name) / 'state', ironclaw_values={'key': '/k'})
        self.addCleanup(self.bridge.close)
        self.bridge.program = '/bin/codex'

    def delegate(self, backend='ironclaw', key='k-1', **mock):
        target = 'expert_mcp.review' if backend == 'codex' else 'expert_mcp.ironclaw.review'
        with patch('expert_mcp.ironclaw.validate_values'), patch(target, **mock), \
                patch.object(self.bridge, '_codex_route', return_value={}), \
                patch.object(self.bridge, '_codex_catalog', return_value={}):
            return self.bridge.call('reprise_delegate', {
                'backend': backend, 'kind': 'expertise', 'question': 'Ping ' + key, 'request_key': key})

    def state(self, key='k-1'):
        return self.bridge.db.execute(
            'SELECT terminal_state FROM routing_events WHERE request_key=?', (key,)).fetchone()[0]

    def test_crash_counts_as_a_route_failure(self):
        for index, error in enumerate((RuntimeError('boom'), TimeoutError(), json.JSONDecodeError('x', '', 0))):
            with self.subTest(error=error), self.assertRaises(type(error)):
                self.delegate(key=f'k-{index}', side_effect=error)
            self.assertEqual(self.state(f'k-{index}'), 'error')
        self.assertIs(route_confidence.classify('error'), False)

    def test_refused_input_is_closed_without_counting(self):
        with self.assertRaises(ValueError):
            self.delegate(side_effect=ValueError('Contexte trop long'))
        self.assertEqual(self.state(), 'dispatch_refused')
        self.assertIsNone(route_confidence.classify('dispatch_refused'))

    def test_codex_exception_is_never_a_proof_of_absence_of_dispatch(self):
        with self.assertRaises(ValueError):
            self.delegate('codex', side_effect=ValueError('boom'))
        self.assertEqual(self.state(), 'unknown')
        self.assertNotIn(self.state(), self.bridge.PRE_DISPATCH_REFUSALS)

    def test_bridge_shutdown_leaves_the_event_open(self):
        with self.assertRaises(KeyboardInterrupt):
            self.delegate(side_effect=KeyboardInterrupt)
        self.assertEqual(self.state(), 'dispatched')

    def test_result_status_is_recorded_and_deferred_turns_stay_open(self):
        self.delegate(return_value={'status': 'quota_blocked'})
        self.assertEqual(self.state(), 'quota_blocked')
        for dispatch in ('files_inbox', 'autoclaw_app_queue', dsh_jobs.DISPATCH):
            event = routing_events.record(self.bridge.db, 'explicit', 'reprise_delegate', 'dsh', request_key=dispatch)
            self.bridge._journaled(event, 'dsh', lambda: {'status': 'admitted', 'dispatch': dispatch})
            self.assertEqual(self.state(dispatch), 'dispatched')

    def test_journal_failure_does_not_hide_the_turn_error(self):
        with patch('routing_events.finalize', side_effect=sqlite3.OperationalError('locked')), \
                self.assertRaisesRegex(RuntimeError, 'boom'):
            self.delegate(side_effect=RuntimeError('boom'))


if __name__ == '__main__':
    unittest.main()
