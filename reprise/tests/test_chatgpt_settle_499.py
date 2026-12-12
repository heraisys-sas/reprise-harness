"""#499 : un selectors_stale passager n'est pas refusé sans attendre."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import chatgpt_desktop_pipe as adapter


class TestSettledComposer499(unittest.TestCase):
    def test_transient_stale_then_ready(self):
        seq = [{'status': 'selectors_stale', 'send_button_count': 0},
               {'status': 'selectors_stale', 'send_button_count': 0},
               {'status': 'ready'}]
        with mock.patch.object(adapter, '_evaluate_send', side_effect=seq) as ev, \
                mock.patch.object(adapter.time, 'sleep'):
            out = adapter._settled_composer_status(object(), timeout_s=5, poll_s=0)
        self.assertEqual(out['status'], 'ready')
        self.assertEqual(ev.call_count, 3)
        for call in ev.call_args_list:
            self.assertEqual(call.args[1:], ('composerStatus', None))

    def test_persistent_stale_refused_after_deadline(self):
        with mock.patch.object(adapter, '_evaluate_send', return_value={'status': 'selectors_stale'}) as ev, \
                mock.patch.object(adapter.time, 'sleep'), \
                mock.patch.object(adapter.time, 'monotonic', side_effect=[0.0, 1.0, 2.0, 6.0]):
            out = adapter._settled_composer_status(object(), timeout_s=5, poll_s=0)
        self.assertEqual(out['status'], 'selectors_stale')
        self.assertEqual(ev.call_count, 3)

    def test_draft_conflict_is_not_waited(self):
        with mock.patch.object(adapter, '_evaluate_send', return_value={'status': 'draft_conflict'}) as ev, \
                mock.patch.object(adapter.time, 'sleep') as sleep:
            out = adapter._settled_composer_status(object(), timeout_s=5, poll_s=0)
        self.assertEqual(out['status'], 'draft_conflict')
        self.assertEqual(ev.call_count, 1)
        sleep.assert_not_called()

    def test_dispatch_uses_settled_status(self):
        receipt = {'status': 'refused', 'attempted': False, 'reason': None}
        with mock.patch.object(adapter, 'apply_window_title'), \
                mock.patch.object(adapter, '_settled_composer_status', return_value={'status': 'target_changed'}) as settled:
            adapter._dispatch(object(), 'p', '/nonexistent', 'k', receipt)
        settled.assert_called_once()
        self.assertEqual(receipt['reason'], 'target_changed')
        self.assertFalse(receipt['attempted'])


if __name__ == '__main__':
    unittest.main()
