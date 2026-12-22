"""Issue #373 : conversation neuve par défaut, continuation explicite."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chatgpt_desktop_pipe as adapter  # noqa: E402
import chatgpt_holder as _holder  # noqa: E402


CAPS = {'status': 'ready', 'conversation_modes': ['new', 'continue']}


def _blank_transport(page=None):
    """Faux transport : le rechargement réussit et la sonde lit l'accueil vide."""
    page = {'messages': 0, 'home': True, 'href': adapter.MAIN_URL} if page is None else page
    transport = mock.MagicMock()

    def evaluate(expression):
        if expression == 'location.reload()':
            return None
        if expression == adapter.BLANK_CONVERSATION_PROBE:
            if isinstance(page, Exception):
                raise page
            return page
        return mock.DEFAULT
    transport.evaluate.side_effect = evaluate
    return transport


def _process():
    child = mock.Mock(pid=4242)
    child.poll.return_value = None
    return child


class TestHolderConversation373(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.profile = Path(folder.name) / 'profiles' / 'dedicated'
        self.profile.mkdir(parents=True)
        self.binary = Path(folder.name) / 'ChatGPT'
        self.runtime = {'transport': _blank_transport(), 'proc': _process()}
        sleeper = mock.patch.object(_holder, 'time', mock.Mock(sleep=lambda s: None))
        sleeper.start()
        self.addCleanup(sleeper.stop)

    def dispatch(self, payload, dispatched=None):
        fake = dispatched or (lambda t, p, prof, key, receipt: receipt | {
            'status': 'sent', 'attempted': True})
        with mock.patch.object(_holder, 'census', return_value={'status': 'ready', 'ready': True}), \
             mock.patch.object(_holder, 'ensure_chatgpt_mode',
                               return_value={'verified': True, 'mode': 'chatgpt'}), \
             mock.patch.object(_holder, '_holder_relaunch',
                               return_value=mock.MagicMock()) as relaunch, \
             mock.patch.object(_holder, '_dispatch', side_effect=fake) as sent:
            receipt = adapter._holder_dispatch(self.runtime, self.binary, self.profile, payload)
        return receipt, relaunch, sent

    def test_new_conversation_reloads_in_place_without_relaunch_568(self):
        receipt, relaunch, sent = self.dispatch(
            {'prompt': 'p1', 'request_key': 'k1', 'conversation': 'new'})
        relaunch.assert_not_called()
        self.runtime['transport'].evaluate.assert_any_call('location.reload()')
        sent.assert_called_once()
        self.assertEqual(receipt['fresh_conversation'], 'reload_verified')
        self.assertEqual(receipt['conversation_mode'], 'new')
        self.assertEqual(self.runtime['last_request_key'], 'k1')

    def test_legacy_payload_keeps_current_conversation(self):
        receipt, relaunch, _ = self.dispatch({'prompt': 'p1', 'request_key': 'k1'})
        relaunch.assert_not_called()
        self.assertNotIn('conversation_mode', receipt)

    def test_continue_of_last_turn_reuses_conversation(self):
        self.runtime['last_request_key'] = 'k1'
        receipt, relaunch, sent = self.dispatch(
            {'prompt': 'p2', 'request_key': 'k2', 'conversation': 'continue', 'continue_of': 'k1'})
        relaunch.assert_not_called()
        sent.assert_called_once()
        self.assertEqual(receipt['conversation_mode'], 'continue')
        self.assertEqual(receipt['continue_of'], 'k1')
        self.assertEqual(self.runtime['last_request_key'], 'k2')

    def test_continue_of_other_turn_is_refused_without_dispatch(self):
        self.runtime['last_request_key'] = 'k9'
        receipt, relaunch, sent = self.dispatch(
            {'prompt': 'p2', 'request_key': 'k2', 'conversation': 'continue', 'continue_of': 'k1'})
        self.assertEqual(receipt['reason'], 'conversation_moved')
        self.assertFalse(receipt.get('attempted'))
        relaunch.assert_not_called()
        sent.assert_not_called()

    def test_continue_after_holder_restart_is_refused(self):
        receipt, _, sent = self.dispatch(
            {'prompt': 'p2', 'request_key': 'k2', 'conversation': 'continue', 'continue_of': 'k1'})
        self.assertEqual(receipt['reason'], 'conversation_moved')
        sent.assert_not_called()

    def test_recovery_relaunch_refuses_continue(self):
        self.runtime['last_request_key'] = 'k1'
        calls = {'n': 0}

        def census(_t):
            calls['n'] += 1
            return {'status': 'target_missing'} if calls['n'] == 1 else {'status': 'ready', 'ready': True}

        def relaunch(runtime, *_a):
            runtime.pop('last_request_key', None)
            return mock.MagicMock()

        with mock.patch.object(_holder, 'census', side_effect=census), \
             mock.patch.object(_holder, '_holder_relaunch', side_effect=relaunch), \
             mock.patch.object(_holder, '_dispatch') as sent:
            receipt = adapter._holder_dispatch(self.runtime, self.binary, self.profile,
                                               {'prompt': 'p', 'request_key': 'k2',
                                                'conversation': 'continue', 'continue_of': 'k1'})
        self.assertEqual(receipt['reason'], 'conversation_moved')
        sent.assert_not_called()

    def test_relaunch_forgets_last_conversation(self):
        runtime = {'transport': None, 'proc': None, 'last_request_key': 'k1'}
        with mock.patch.object(_holder, 'launch_cdp_process', return_value=(mock.MagicMock(), _process())):
            adapter._holder_relaunch(runtime, self.binary, self.profile)
        self.assertNotIn('last_request_key', runtime)

    def test_serve_connection_answers_capabilities_without_dispatch(self):
        conn = mock.MagicMock()
        with mock.patch.object(_holder, '_read_holder_frame', return_value={'cmd': 'capabilities'}), \
             mock.patch.object(_holder, '_encode_holder_frame', side_effect=lambda r: b'x') as encode, \
             mock.patch.object(_holder, '_holder_dispatch') as dispatch:
            adapter._serve_connection(conn, self.runtime, self.binary, self.profile)
        dispatch.assert_not_called()
        self.assertEqual(encode.call_args.args[0]['conversation_modes'], ['new', 'continue'])

    def test_invalid_conversation_value_is_refused(self):
        receipt, _, sent = self.dispatch(
            {'prompt': 'p', 'request_key': 'k', 'conversation': 'reuse'})
        self.assertEqual(receipt['reason'], 'invalid_conversation')
        sent.assert_not_called()

    def test_fresh_relaunch_that_never_gets_ready_refuses_before_boundary(self):
        calls = {'n': 0}

        def census(_t):
            calls['n'] += 1
            return {'status': 'ready', 'ready': True} if calls['n'] == 1 else {'status': 'target_missing'}

        with mock.patch.object(_holder, 'census', side_effect=census), \
             mock.patch.object(_holder, '_holder_relaunch') as relaunch, \
             mock.patch.object(_holder, '_dispatch') as sent:
            receipt = adapter._holder_dispatch(self.runtime, self.binary, self.profile,
                                               {'prompt': 'p', 'request_key': 'k', 'conversation': 'new'})
        self.assertEqual(receipt['reason'], 'fresh_conversation_not_ready')
        relaunch.assert_not_called()
        sent.assert_not_called()

    def refused_with_page(self, page):
        self.runtime['transport'] = _blank_transport(page)
        self.runtime['last_request_key'] = 'k0'
        with mock.patch.object(_holder, 'census', return_value={'status': 'ready', 'ready': True}), \
             mock.patch.object(_holder, 'ensure_chatgpt_mode') as mode, \
             mock.patch.object(_holder, '_holder_relaunch') as relaunch, \
             mock.patch.object(_holder, '_dispatch') as sent:
            receipt = adapter._holder_dispatch(self.runtime, self.binary, self.profile,
                                               {'prompt': 'p', 'request_key': 'k', 'conversation': 'new'})
        # Refus typé avant toute étape irréversible, sans relance de repli (#568).
        self.assertEqual(receipt['status'], 'refused')
        self.assertEqual(receipt['reason'], 'fresh_conversation_unverified')
        relaunch.assert_not_called()
        mode.assert_not_called()
        sent.assert_not_called()
        self.assertNotIn('last_request_key', self.runtime)

    def test_reload_still_showing_messages_is_refused_568(self):
        self.refused_with_page({'messages': 3, 'home': False, 'href': adapter.MAIN_URL})

    def test_reload_without_home_composer_is_refused_568(self):
        self.refused_with_page({'messages': 0, 'home': False, 'href': adapter.MAIN_URL})

    def test_reload_on_foreign_page_is_refused_568(self):
        self.refused_with_page({'messages': 0, 'home': True, 'href': 'https://chatgpt.com/'})

    def test_unreadable_probe_is_refused_568(self):
        self.refused_with_page(RuntimeError('cdp lost'))

    def test_previous_turn_frames_are_dropped_before_new_turn_568(self):
        stale = [{'params': {'response': {'payloadData': adapter.TURN_COMPLETE_MARKER}}}]
        transport = self.runtime['transport']
        transport.drain_notifications.side_effect = [stale, []]
        with mock.patch.object(_holder, 'census', return_value={'status': 'ready', 'ready': True}):
            fresh, reason = adapter._fresh_conversation(self.runtime, self.binary, self.profile)
        self.assertIsNone(reason)
        self.assertIs(fresh, transport)
        self.assertEqual(adapter.drain_lifecycle(transport), (False, None, False))

    def test_fresh_conversation_has_no_relaunch_path_568(self):
        import inspect
        source = inspect.getsource(adapter._fresh_conversation)
        self.assertNotIn('_holder_relaunch', source)
        self.assertNotIn('launch_cdp_process', source)

    def test_refused_dispatch_does_not_move_the_conversation_marker(self):
        self.runtime['last_request_key'] = 'k1'
        receipt, _, _ = self.dispatch(
            {'prompt': 'p2', 'request_key': 'k2', 'conversation': 'continue', 'continue_of': 'k1'},
            dispatched=lambda t, p, prof, key, receipt: receipt | {'reason': 'draft_conflict'})
        self.assertEqual(self.runtime['last_request_key'], 'k1')


class TestSendPayload373(unittest.TestCase):
    def payload_for(self, **kwargs):
        sock = mock.MagicMock()
        with mock.patch.object(_holder, '_holder_connect', return_value=sock), \
             mock.patch.object(_holder, 'resolve_binary', return_value=Path('/x')), \
             mock.patch.object(_holder, 'profile_path', return_value=Path('/tmp/p/dedicated')), \
             mock.patch.object(_holder, '_holder_exchange',
                               side_effect=[CAPS, {'status': 'sent'}]) as exchange:
            adapter.send('hello', request_key='k2', name='dedicated', **kwargs)
        self.assertEqual(exchange.call_args_list[0].args[1], {'cmd': 'capabilities'})
        return exchange.call_args.args[1]

    def test_send_defaults_to_new_conversation(self):
        self.assertEqual(self.payload_for(),
                         {'prompt': 'hello', 'request_key': 'k2', 'conversation': 'new'})

    def test_outdated_holder_is_refused_before_any_prompt(self):
        sock = mock.MagicMock()
        with mock.patch.object(_holder, '_holder_connect', return_value=sock), \
             mock.patch.object(_holder, 'resolve_binary', return_value=Path('/x')), \
             mock.patch.object(_holder, 'profile_path', return_value=Path('/tmp/p/dedicated')), \
             mock.patch.object(_holder, '_holder_exchange',
                               return_value={'status': 'refused', 'reason': 'prompt_required'}) as exchange:
            receipt = adapter.send('hello', request_key='k2', name='dedicated')
        self.assertEqual(receipt['reason'], 'holder_outdated')
        self.assertFalse(receipt.get('attempted'))
        exchange.assert_called_once()

    def test_send_continue_of_requests_explicit_continuation(self):
        self.assertEqual(self.payload_for(continue_of='k1'),
                         {'prompt': 'hello', 'request_key': 'k2',
                          'conversation': 'continue', 'continue_of': 'k1'})


class TestQuickContinueOf373(unittest.TestCase):
    def test_finish_passes_continue_of_to_holder_send(self):
        import chatgpt_quick
        with mock.patch.object(chatgpt_quick, 'dispatch_to_holder',
                               return_value={'status': 'refused', 'reason': 'conversation_moved'}) as dispatch:
            result = chatgpt_quick.finish_with_holder_dispatch(
                '/tmp', '/tmp/state', {'request_key': 'k2'}, continue_of='k1')
        dispatch.assert_called_once_with('/tmp', '/tmp/state', 'k2', continue_of='k1')
        self.assertEqual(result['dispatch_receipt']['reason'], 'conversation_moved')

    def test_finish_defaults_to_new_conversation(self):
        import chatgpt_quick
        with mock.patch.object(chatgpt_quick, 'dispatch_to_holder',
                               return_value={'status': 'refused'}) as dispatch:
            chatgpt_quick.finish_with_holder_dispatch('/tmp', '/tmp/state', {'request_key': 'k2'})
        dispatch.assert_called_once_with('/tmp', '/tmp/state', 'k2', continue_of=None)


if __name__ == '__main__':
    unittest.main()
