import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).parents[1]))
from expert_mcp import Bridge
from desktop_task_store import TaskStore


class RequestCalls:
    def call(self, name, args):
        if name not in ('reprise_backends', 'reprise_health', 'reprise_resume', 'reprise_history', 'reprise_requests'):
            args = {'request_key': str(uuid.uuid4()), **args}
        return self.bridge.call(name, args)


class ChatgptBridgeTests(RequestCalls, unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.bridge = Bridge(self.temp.name, {}, Path(self.temp.name)/'state')
        self.bridge.program = 'codex'
        self.addCleanup(self.bridge.close)

    def test_backends_lists_chatgpt_unconfigured_by_default(self):
        # Contrat #222 : chatgpt est listé systématiquement ; configured
        # reflète uniquement l'existence du TaskStore (--chatgpt-state).
        backends = self.call('reprise_backends', {})['backends']
        entry = next(row for row in backends if row['id'] == 'chatgpt')
        self.assertFalse(entry['configured'])

    def test_delegate_chatgpt_without_socket_returns_engine_unavailable(self):
        # #310 : sans prix exigé, foundation-models (free) serait servi en repli ; neutralisé.
        with mock.patch('apple_expert.configured', return_value=False):
            payload = self.call('reprise_delegate', {'question': 'Revue', 'kind': 'review', 'backend': 'chatgpt'})
        self.assertEqual(payload['status'], 'engine_unavailable')
        self.assertEqual(payload['reason'], '--chatgpt-state non configuré')

    def test_implementation_refused_in_v1(self):
        with self.assertRaises(ValueError) as caught:
            self.call('reprise_delegate', {'question': 'Implement', 'backend': 'chatgpt',
                                           'kind': 'batch', 'mode': 'implementation'})
        self.assertIn('consultative expertise/review only', str(caught.exception))

    def test_chatgpt_model_slot_is_empty_and_rejected(self):
        self.bridge.chatgpt_configured = True
        entry = [b for b in self.call('reprise_backends', {})['backends'] if b['id'] == 'chatgpt'][0]
        self.assertEqual(entry['models'], [])
        with self.assertRaises(ValueError) as caught:
            self.call('reprise_delegate', {'question': 'Revue', 'backend': 'chatgpt', 'model': 'gpt-5'})
        self.assertIn('Unknown or unsupported model for backend chatgpt', str(caught.exception))


class ChatgptProjectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / 'chatgpt-state'
        self.store = TaskStore(self.state, self.root)
        self.addCleanup(self.store.close)

    def test_chatgpt_dispatch_flag_drives_holder_capture(self):
        bridge = Bridge(self.root, {}, self.root / 'expert',
                        desktop_state=self.root / 'desktop', chatgpt_state=str(self.state),
                        chatgpt_dispatch=True)
        self.addCleanup(bridge.close)
        captured = {'status': 'confirmed', 'attempted': True, 'click_observed': True,
                    'response_text': 'Réponse capturée.',
                    'response_excerpt': 'Réponse capturée.', 'response_complete': True,
                    'response_chars': 17, 'response_sha256': 'b' * 64}
        with mock.patch('chatgpt_quick.dispatch_to_holder', return_value=captured) as dispatch:
            result = bridge.call('reprise_delegate', {'question': 'Revue', 'kind': 'expertise',
                                                      'backend': 'chatgpt', 'request_key': 'dk'})
        dispatch.assert_called_once()
        self.assertEqual(result['response'], 'Réponse capturée.')
        self.assertFalse(result['admission_only'])
        self.assertEqual(result['delivery'], 'captured')

    def test_chatgpt_tolerates_wait_seconds_only_issue_293(self):
        bridge = Bridge(self.root, {}, self.root / 'expert',
                        desktop_state=self.root / 'desktop', chatgpt_state=str(self.state),
                        chatgpt_dispatch=True)
        self.addCleanup(bridge.close)
        captured = {'status': 'confirmed', 'attempted': True, 'click_observed': True,
                    'response_text': 'R.', 'response_excerpt': 'R.', 'response_complete': True,
                    'response_chars': 2, 'response_sha256': 'c' * 64}
        with mock.patch('chatgpt_quick.dispatch_to_holder', return_value=captured):
            result = bridge.call('reprise_delegate', {'question': 'Revue', 'kind': 'expertise', 'backend': 'chatgpt',
                                                      'request_key': 'ws', 'wait_seconds': 30})
        self.assertEqual(result['response'], 'R.')
        with self.assertRaisesRegex(ValueError, r'Only wait_seconds applies to the chatgpt backend|Budget not supported for backend chatgpt'):
            bridge.call('reprise_delegate', {'question': 'Revue', 'kind': 'expertise', 'backend': 'chatgpt',
                                             'request_key': 'ws2', 'wait_seconds': 30, 'execution_seconds': 10})

    def test_chatgpt_dispatch_refusal_stays_admission_only(self):
        bridge = Bridge(self.root, {}, self.root / 'expert',
                        desktop_state=self.root / 'desktop', chatgpt_state=str(self.state),
                        chatgpt_dispatch=True)
        self.addCleanup(bridge.close)
        refused = {'status': 'refused', 'attempted': False, 'reason': 'holder_unavailable'}
        with mock.patch('chatgpt_quick.dispatch_to_holder', return_value=refused):
            result = bridge.call('reprise_delegate', {'question': 'Revue', 'kind': 'expertise',
                                                      'backend': 'chatgpt', 'request_key': 'dr'})
        self.assertTrue(result['admission_only'])
        self.assertEqual(result['dispatch_receipt']['reason'], 'holder_unavailable')
        # Issue #308: recorded refusal, explicit next action in every view.
        self.assertEqual(result['status'], 'dispatch_refused')
        self.assertEqual(result['next_action'], 'redelegate')
        receipt = bridge.call('reprise_requests', {'request_key': 'dr', 'view': 'receipt'})
        self.assertEqual(receipt['state'], 'recorded')
        self.assertEqual(receipt['next_action'], 'redelegate')
        self.assertNotEqual(receipt['next_action'], 'collect')

    def test_chatgpt_backend_exposes_transport_limit(self):
        bridge = Bridge(self.root, {}, self.root / 'expert',
                        desktop_state=self.root / 'desktop', chatgpt_state=str(self.state))
        self.addCleanup(bridge.close)
        entry = next(b for b in bridge.call('reprise_backends', {})['backends']
                     if b['id'] == 'chatgpt')
        limit = entry['transport_limit']
        self.assertEqual(limit['question_max_chars'], 24000)
        self.assertEqual(limit['holder_prompt_max_chars'], 20000)
        self.assertIsNone(limit['reliable_insert_max_chars'])
        self.assertFalse(limit['measured'])

    def test_chatgpt_dispatch_requires_explicit_grant(self):
        with self.assertRaises(ValueError):
            Bridge(self.root, {}, self.root / 'expert',
                   desktop_state=self.root / 'desktop', chatgpt_state=str(self.state),
                   chatgpt_dispatch='yes')

    def test_chatgpt_projection_routes_requests_and_wait_to_chatgpt_state(self):
        bridge = Bridge(self.root, {}, self.root / 'expert',
                        desktop_state=self.root / 'desktop', chatgpt_state=str(self.state))
        self.addCleanup(bridge.db.close)
        bridge.requests.begin('k', {'backend': 'chatgpt'})
        bridge.requests.finish('k', {'status': 'finished', 'backend': 'chatgpt',
                                     'admission_only': True, 'response': None})
        self.store.admit('k', 'one prompt')
        attempt = self.store.claim('k', 'owner')['attempt_id']
        self.store.submit('k', attempt, 'réponse ChatGPT')
        receipt = bridge.call('reprise_requests', {'request_key': 'k', 'view': 'receipt'})
        self.assertEqual(receipt['source'], 'chatgpt_tasks')
        self.assertEqual(receipt['backend'], 'chatgpt')
        self.assertEqual(receipt['result_sha256'], self.store.result('k')['result_sha256'])
        full = bridge.call('reprise_requests', {'request_key': 'k'})
        self.assertEqual(full['response'], 'réponse ChatGPT')
        waited = bridge.call('wait_result', {'request_key': 'k', 'wait_seconds': 1})
        self.assertEqual(waited['backend'], 'chatgpt')
        self.assertEqual(waited['status'], 'finished')

    def test_request_key_preserved_in_routing_journal(self):
        # Local ChatGPT admission has no inference or remote service dependency.
        # An unconfigured Codex executable can refuse before routing is logged.
        bridge = Bridge(self.root, {}, self.root / 'expert',
                        desktop_state=self.root / 'desktop', chatgpt_state=str(self.state))
        self.addCleanup(bridge.close)
        result = bridge.call('reprise_delegate', {'question': 'Revue', 'kind': 'expertise',
                                                  'backend': 'chatgpt', 'request_key': 'jk'})
        self.assertEqual(result['status'], 'finished')
        self.assertTrue(result['admission_only'])
        row = bridge.db.execute(
            "SELECT request_key FROM routing_events WHERE tool='reprise_delegate' "
            "AND channel='chatgpt' ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], 'jk')

    def test_pre_admission_refusal_does_not_invent_routing_event(self):
        bridge = Bridge(self.root, {}, self.root / 'expert',
                        desktop_state=self.root / 'desktop')
        self.addCleanup(bridge.close)
        with mock.patch('apple_expert.configured', return_value=False):  # #310 : aucun repli
            result = bridge.call('reprise_delegate', {'question': 'Revue', 'kind': 'expertise',
                                                      'backend': 'chatgpt', 'request_key': 'denied'})
        self.assertEqual(result['status'], 'engine_unavailable')
        self.assertIsNone(bridge.db.execute(
            'SELECT id FROM routing_events ORDER BY id DESC LIMIT 1').fetchone())


if __name__ == '__main__':
    unittest.main()
