import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

# Autonome : ne dépend pas d'un autre module de test pour trouver reprise/ (#423).
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

spec = importlib.util.spec_from_file_location('detect', Path(__file__).parents[1] / 'detect.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

class DetectionTests(unittest.TestCase):
    def inspect(self, events):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'session.jsonl'
            path.write_text('\n'.join(json.dumps({'type': 'event_msg', 'payload': e}) for e in events))
            return module.inspect(path, now=2000)

    def test_complete_and_recent_are_not_interrupted(self):
        self.assertIsNone(self.inspect([{'type': 'task_complete'}]))
        self.assertIsNone(self.inspect([{'type': 'task_started', 'started_at': 1900}]))

    def test_manual_stop_never_becomes_quota_retry(self):
        result = self.inspect([{'type': 'turn_aborted', 'reason': 'interrupted'}])
        self.assertEqual(result['state'], 'stopped')
        self.assertIsNone(result['retry_at'])

    def test_unfinished_without_quota_stays_uncertain(self):
        self.assertEqual(self.inspect([{'type': 'task_started', 'started_at': 1}])['state'], 'unfinished')

    def test_exhausted_windows_use_latest_reset(self):
        events = [{'type': 'task_started', 'started_at': 1}, {'type': 'token_count', 'rate_limits': {'primary': {'used_percent': 100, 'resets_at': 3000}, 'secondary': {'used_percent': 100, 'resets_at': 4000}}}]
        self.assertEqual(self.inspect(events)['retry_at'], 4120)

class QuotaCompletionTests(unittest.TestCase):
    def inspect(self, events):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rollout.jsonl'
            path.write_text('\n'.join(json.dumps({'type': 'event_msg', 'payload': e}) for e in events))
            return module.inspect(path, now=2000)

    def test_actual_quota_error_is_not_success(self):
        failure = {'type': 'task_complete', 'turn_id': 'turn', 'completed_at': 1000,
                   'error': {'codex_error_info': 'usage_limit_exceeded', 'message': 'try again at 4:04 AM'}}
        value = self.inspect([failure])
        self.assertEqual(value['state'], 'quota_confirmed')
        self.assertEqual(value['interrupted_at'], 1000)
        self.assertIsNone(value['retry_at'])
        self.assertIsNone(self.inspect([failure, {'type': 'task_complete'}]))
        self.assertEqual(self.inspect([failure, {'type': 'turn_aborted'}])['state'], 'stopped')
        self.assertIsNone(self.inspect([failure, {'type': 'task_started', 'started_at': 1950}]))

    def test_other_error_never_auto_resumes(self):
        self.assertEqual(self.inspect([{'type': 'task_complete', 'completed_at': 1000,
            'error': {'codex_error_info': 'other'}}])['state'], 'failed')

class GoalModeTests(unittest.TestCase):
    def inspect(self, events, **kwargs):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rollout.jsonl'
            path.write_text('\n'.join(json.dumps({'type': 'event_msg', 'payload': e}) for e in events))
            return module.inspect(path, **kwargs)

    def test_goal_updates_recognized_and_quota_confirmed(self):
        events = [
            {'type': 'task_started', 'started_at': 1},
            {'type': 'token_count', 'rate_limits': {'primary': {'used_percent': 100, 'window_minutes': 300, 'resets_at': 3000},
                                                    'secondary': {'used_percent': 10, 'window_minutes': 10080, 'resets_at': 90000}}},
            {'type': 'thread_goal_updated', 'goal': 'objectif en cours'},
            {'type': 'task_complete', 'turn_id': 'turn', 'completed_at': 1000,
             'error': {'codex_error_info': 'usage_limit_exceeded', 'message': 'quota 5h'}},
        ]
        details = {}
        value = self.inspect(events, now=2000, details=details)
        self.assertEqual(value['state'], 'quota_confirmed')
        self.assertEqual(value['retry_at'], 3120)
        self.assertEqual(value['interrupted_at'], 1000)
        self.assertEqual(details['coverage'], 'recognized')
        self.assertEqual(details['unknown_events'], 0)

    def test_goal_updates_alone_keep_session_recognized(self):
        details = {}
        self.assertIsNone(self.inspect([{'type': 'thread_goal_updated', 'goal': 'objectif en cours'}], now=2000, details=details))
        self.assertEqual(details['coverage'], 'recognized')
        self.assertEqual(details['unknown_events'], 0)


class HarnessDetectionTests(unittest.TestCase):
    def test_output_limit_is_distinct_from_provider_quota(self):
        result = module.harness_status({}, {'kind': 'max-tokens', 'seq': 6598,
                                           'time': 1792784525560, 'turn': 21})
        self.assertEqual(result['state'], 'output_limited')
        self.assertEqual(result['interruption_seq'], 6598)
        self.assertEqual(result['interrupted_at'], 1792784525.560)
        self.assertIsNone(result['retry_at'])
        self.assertIsNone(module.harness_status({}, {'kind': 'pending_input'}))
        self.assertIsNone(module.harness_status({}, {'kind': 'completed'}))

    def test_errors_and_abort(self):
        for code, expected in [('QUOTA', 'quota_candidate'), ('ACCOUNT_QUOTA', 'quota_candidate'), ('RATE_LIMIT', 'rate_limited'), ('AUTH', 'failed')]:
            self.assertEqual(module.harness_status({}, {'kind': 'error', 'code': code})['state'], expected)
        self.assertIsNone(module.harness_status({}, {'kind': 'stop'}))
        self.assertEqual(module.harness_status({}, {'kind': 'aborted'})['state'], 'stopped')

    def test_rate_limit_gets_bounded_local_deadline_from_interruption(self):
        last = {'kind': 'error', 'code': 'RATE_LIMIT', 'time': 1792784525000}
        first, later = (module.harness_status({}, last, now=now) for now in (1792784526, 1792790000))
        self.assertEqual(first, later)
        self.assertEqual(first['retry_at'], 1792784525 + module.RATE_LIMIT_BACKOFF)
        self.assertEqual(first['retry_source'], 'local_backoff')
        self.assertIn('local', first['label'])
        fallback = module.harness_status({}, {'kind': 'error', 'code': 'RATE_LIMIT'}, modified=1000)
        self.assertEqual(fallback['retry_at'], 1000 + module.RATE_LIMIT_BACKOFF)
        unknown = module.harness_status({}, {'kind': 'error', 'code': 'RATE_LIMIT'})
        self.assertIsNone(unknown['retry_at'])
        self.assertNotIn('retry_source', unknown)

    def test_waiting_user_and_open_turn(self):
        record = {'rows': {'userQuestions': {'val': {'questions': {'active': [{}]}}}}}
        self.assertEqual(module.harness_status(record)['state'], 'needs_user')
        record = {'rows': {'turnBoundary': {'val': {'openTurnStartSeq': 1}}}}
        self.assertIsNone(module.harness_status(record, modified=1900, now=2000))
        self.assertEqual(module.harness_status(record, modified=1, now=2000)['state'], 'unfinished')

class ActivityTests(unittest.TestCase):
    def test_active_and_quota_metadata_survive_completed_turn(self):
        import time
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'session.jsonl'
            events = [
                {'type': 'event_msg', 'payload': {'type': 'task_started', 'started_at': time.time()}},
                {'type': 'event_msg', 'timestamp': '2026-10-14T08:00:00Z', 'payload': {'type': 'token_count', 'rate_limits': {'primary': {'used_percent': 25}}}}
            ]
            path.write_text('\n'.join(json.dumps(e) for e in events))
            details = {}
            module.inspect(path, details=details)
            self.assertTrue(details['active'])
            self.assertEqual(details['rates']['primary']['used_percent'], 25)
            events.append({'type': 'event_msg', 'payload': {'type': 'task_complete'}})
            path.write_text('\n'.join(json.dumps(e) for e in events))
            module.inspect(path, details=details)
            self.assertFalse(details['active'])
            self.assertEqual(details['measured_at'], '2026-10-14T08:00:00Z')

class ClaudeTests(unittest.TestCase):
    def inspect(self, events, age=0):
        import os,time
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'session.jsonl'
            path.write_text('\n'.join(json.dumps(e) for e in events))
            now = time.time()
            os.utime(path, (now-age, now-age))
            return module.inspect_claude(path, now)

    def test_activity_completion_and_sidechain(self):
        user = {'type': 'user', 'message': {}}
        self.assertTrue(self.inspect([user])['active'])
        completed = {'type': 'assistant', 'message': {'stop_reason': 'end_turn'}}
        self.assertFalse(self.inspect([user, completed])['active'])
        self.assertFalse(self.inspect([completed, dict(user, isSidechain=True)])['active'])
        self.assertEqual(self.inspect([user], age=1000)['session']['state'], 'unfinished')

    def test_structured_rate_limit(self):
        event = {'type': 'system', 'subtype': 'api_error', 'error': {'type': 'rate_limit_error'}}
        value = self.inspect([event])
        self.assertFalse(value['active'])
        self.assertEqual(value['session']['state'], 'rate_limited')

    def test_transient_claude_errors_get_local_deadline(self):
        for code in ('rate_limit_error', 'overloaded_error'):
            event = {'type': 'system', 'subtype': 'api_error', 'error': {'type': code},
                     'timestamp': '2026-10-14T08:00:00Z'}
            session = self.inspect([event])['session']
            self.assertEqual(session['state'], 'rate_limited')
            self.assertEqual(session['interrupted_at'], 1791964800)
            self.assertEqual(session['retry_at'], 1791964800 + module.RATE_LIMIT_BACKOFF)
            self.assertEqual(session['retry_source'], 'local_backoff')
        untimed = self.inspect([{'type': 'system', 'subtype': 'api_error', 'error': {'type': 'rate_limit_error'}}], age=50)['session']
        self.assertAlmostEqual(untimed['retry_at'], untimed['updated'] + module.RATE_LIMIT_BACKOFF)
        self.assertEqual(self.inspect([{'type': 'system', 'subtype': 'api_error', 'error': {'type': 'api_error'}}])['session']['state'], 'failed')

    def test_subscription_429_uses_provider_reset(self):
        # Forme constatée dans les transcripts Claude Code 2.1.x (#15), valeurs synthétiques :
        # error est une chaîne, apiErrorType porte le type, quotaLimits.resetsAt est en secondes.
        event = {'type': 'assistant', 'isApiErrorMessage': True, 'error': 'rate_limit',
                 'apiErrorType': 'rate_limit_error', 'apiErrorStatus': 429,
                 'timestamp': '2026-10-14T08:00:00Z', 'message': {'stop_reason': 'stop_sequence'},
                 'quotaLimits': {'status': 'rejected', 'resetsAt': 1791964800 + 7200,
                                 'rateLimitType': 'five_hour', 'overageStatus': 'rejected'}}
        session = self.inspect([event])['session']
        self.assertEqual(session['state'], 'rate_limited')
        self.assertEqual(session['retry_source'], 'provider')
        self.assertEqual(session['retry_at'], 1791964800 + 7200)
        self.assertEqual(session['interrupted_at'], 1791964800)
        self.assertEqual(session['rate_limit_type'], 'five_hour')

    def test_string_error_without_usable_reset_keeps_local_backoff(self):
        base = {'type': 'assistant', 'isApiErrorMessage': True, 'error': 'rate_limit',
                'timestamp': '2026-10-14T08:00:00Z', 'message': {'stop_reason': 'stop_sequence'}}
        for limits in (None, {'status': 'allowed', 'resetsAt': 1791964800 + 7200},
                       {'status': 'rejected', 'resetsAt': 1791964800 - 10},
                       {'status': 'rejected', 'resetsAt': (1791964800 + 7200) * 1000}):
            event = dict(base, quotaLimits=limits) if limits else base
            session = self.inspect([event])['session']
            self.assertEqual(session['state'], 'rate_limited')
            self.assertEqual(session['retry_source'], 'local_backoff')

class CoworkTests(unittest.TestCase):
    def test_recent_activity_not_archived_or_completed(self):
        record = {'lastActivityAt': 1950000}
        self.assertTrue(module.cowork_active(record, now=2000))
        self.assertFalse(module.cowork_active(dict(record, isArchived=True), now=2000))
        self.assertFalse(module.cowork_active(dict(record, isAgentCompleted=True), now=2000))
        self.assertFalse(module.cowork_active({'lastActivityAt': 1000000}, now=2000))
        self.assertFalse(module.cowork_active({'lastActivityAt': 3000000}, now=2000))
        self.assertFalse(module.cowork_active({}, now=2000))

    def test_same_session_counted_once(self):
        import time
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for part in ('a', 'b'):
                target = root / 'local-agent-mode-sessions' / part / 'sessions'
                target.mkdir(parents=True)
                (target / 'local_test.json').write_text(json.dumps({'sessionId': 'same', 'lastActivityAt': time.time()*1000}))
            self.assertEqual(module.scan_cowork(root)['active'], 1)

class AutoClawTests(unittest.TestCase):
    def test_running_stopped_failed_and_done(self):
        record = {'sessionId': 'a', 'updatedAt': 1950000, 'status': 'running'}
        self.assertTrue(module.autoclaw_session(record, now=2000)['active'])
        stopped = module.autoclaw_session(dict(record, autoclawUserStoppedAt=1950000), now=2000)
        self.assertFalse(stopped['active'])
        self.assertEqual(stopped['summary']['state'], 'stopped')
        self.assertEqual(module.autoclaw_session(dict(record, status='failed'), now=2000)['summary']['state'], 'failed')
        self.assertIsNone(module.autoclaw_session(dict(record, status='done'), now=2000)['summary'])
        self.assertEqual(module.autoclaw_session(dict(record, updatedAt=1000000), now=2000)['summary']['state'], 'unfinished')

    def test_invalid_time_and_old_sessions(self):
        self.assertIsNone(module.autoclaw_session({'updatedAt': 'invalid'}, now=2000))
        self.assertIsNone(module.autoclaw_session({'updatedAt': 1}, now=40*86400))
        self.assertIsNone(module.autoclaw_session({'updatedAt': 3000000}, now=2000))


class CodexCoverageRegressionTests(unittest.TestCase):
    def test_recognized_unknown_and_unreadable_are_distinct(self):
        import io
        from unittest.mock import patch
        cases = [
            ('{"type":"event_msg","payload":{"type":"task_complete"}}', 'recognized'),
            ('{"type":"event_msg","payload":{"type":"new_event"}}', 'unknown_format'),
            ('{broken', 'unreadable'),
            ('[]', 'unreadable'),
        ]
        for text, expected in cases:
            with self.subTest(expected=expected), patch.object(Path, 'open', return_value=io.StringIO(text)):
                details = {}
                self.assertIsNone(module.inspect('/rollout', now=2000, details=details))
                self.assertEqual(details['coverage'], expected)

    def test_known_metadata_does_not_obscure_quota_completion(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rollout'
            records = [{'type': kind} for kind in
                       ('token_usage_record', 'inter_agent_communication_metadata', 'world_state')]
            records += [{'type': 'event_msg', 'payload': {'type': kind}} for kind in
                        ('item_completed', 'thread_settings_applied')]
            records.append({'type': 'event_msg', 'payload': {
                'type': 'task_complete', 'completed_at': 1000,
                'error': {'codex_error_info': 'usage_limit_exceeded'}}})
            path.write_text('\n'.join(json.dumps(record) for record in records))
            details = {}
            self.assertEqual(module.inspect(path, now=2000, details=details)['state'], 'quota_confirmed')
            self.assertEqual(details['coverage'], 'recognized')

    def test_scan_counts_degraded_coverage_without_claiming_idle(self):
        from unittest.mock import Mock, patch
        rows = [(name, name, '/project', name, 2000, 'cli')
                for name in ('recognized', 'unknown_format', 'unreadable', 'denied')]
        db = Mock()
        db.execute.return_value.fetchall.return_value = rows
        def inspected(path, details):
            if path == 'denied':
                raise PermissionError('unreadable')
            details.update(coverage=path, active=False)
        with patch.object(Path, 'exists', return_value=True), \
                patch.object(module.sqlite3, 'connect', return_value=db), \
                patch.object(module, 'inspect', side_effect=inspected):
            result = module.scan('/codex')
        self.assertEqual(result['coverage'], {'total': 4, 'recognized': 1,
                         'unknown_format': 1, 'unreadable': 2, 'degraded': 3})
        self.assertTrue(result['scan_complete'])
        self.assertEqual(result['session_coverage'], {
            'recognized': 'recognized', 'unknown_format': 'unknown_format',
            'unreadable': 'unreadable', 'denied': 'unreadable'})
        self.assertIsNotNone(result['error'])
        self.assertIsNone(result['active'])
        self.assertEqual(result['sessions'], [])
        db.close.assert_called_once()

    def test_recognized_completed_session_can_be_idle(self):
        from unittest.mock import Mock, patch
        db = Mock()
        db.execute.return_value.fetchall.return_value = [('one', 'one', '/project', 'one', 2000, 'cli')]
        def inspected(path, details):
            details.update(coverage='recognized', active=False)
        with patch.object(Path, 'exists', return_value=True), \
                patch.object(module.sqlite3, 'connect', return_value=db), \
                patch.object(module, 'inspect', side_effect=inspected):
            result = module.scan('/codex')
        self.assertEqual(result['active'], 0)
        self.assertIsNone(result['error'])
        self.assertEqual(result['coverage']['degraded'], 0)
