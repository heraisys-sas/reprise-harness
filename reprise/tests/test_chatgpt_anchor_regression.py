import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import chatgpt_desktop_pipe as adapter
import chatgpt_cdp as _cdp
import chatgpt_quick
import test_chatgpt_desktop_pipe as fixtures


class AnchorLossTests(unittest.TestCase):
    def test_extract_reply_multi_turn_keeps_last_sentinel_segment(self):
        # Issue #228: a multi-turn aggregate carries one sentinel per assistant
        # turn; the reply is the text between the previous sentinel and the
        # last one (live dispatchs c2/c3 returned stale earlier turns).
        sentinel = adapter.REPLY_SENTINEL
        body = (
            "Vous avez dit : Q1 ChatGPT a dit : Ancienne reponse ancienne reponse ancienne reponse ancienne reponse ancienne reponse ancienne reponse\n"
            + sentinel + "\nEffort de réflexion\nAuto\nRéponse terminée\n"
            "Vous avez dit : Q2 ChatGPT a dit : Nouvelle reponse fraiche et complete qui doit etre seule capture\n"
            + sentinel + "\nEffort de réflexion\nAuto\nRéponse terminée\n"
            "ChatGPT peut faire des erreurs")
        reply, anchor, total = adapter.extract_reply(body, "Vous avez dit : Q2")
        self.assertEqual(anchor, 'sentinel')
        self.assertIn('Nouvelle reponse fraiche', reply)
        self.assertNotIn('Ancienne', reply)
        self.assertEqual(total, len('Nouvelle reponse fraiche et complete qui doit etre seule capture'))

    def test_extract_reply_multi_turn_dom_anchored_skips_stale_chrome(self):
        # The DOM probe now returns the last assistant container only, but the
        # segment after the previous sentinel still starts with the previous
        # turn's chrome block; the extraction must skip it, not cut on it.
        sentinel = adapter.REPLY_SENTINEL
        dom = ("Vous avez dit : Q1 Ancienne reponse assez longue pour exister dans la capture.\n"
               + sentinel + "\nEffort de réflexion\nAuto\nRéponse terminée\n"
               "Vous avez dit : Q2 Nouvelle reponse dom echo " + "avec contenu " * 10 + sentinel)
        reply, anchor, _ = adapter.extract_reply(None, 'Vous avez dit : Q2', assistant_text=dom)
        self.assertEqual(anchor, 'sentinel')
        self.assertIn('Nouvelle reponse dom echo', reply)
        self.assertNotIn('Ancienne', reply)

    def test_extract_reply_single_sentinel_and_no_sentinel_unchanged(self):
        sentinel = adapter.REPLY_SENTINEL
        body = ("Vous avez dit : Q ChatGPT a dit : " + "Réponse simple avec suffisamment de contenu utile pour la capture. " * 2
                + sentinel + "\nEffort de réflexion\nAuto\nRéponse terminée")
        reply, anchor, _ = adapter.extract_reply(body, "Vous avez dit : Q")
        self.assertEqual(anchor, 'sentinel')
        self.assertIn('Réponse simple', reply)
        plain = ("Vous avez dit : Q ChatGPT a dit : Réponse sans sentinel avec assez de contenu utile pour dépasser le seuil de capture valide.\n"
                 "ChatGPT peut faire des erreurs")
        reply2, anchor2, _ = adapter.extract_reply(plain, "Vous avez dit : Q")
        self.assertEqual(anchor2, 'footer')
        self.assertIn('Réponse sans sentinel', reply2)

    def test_probe_budget_reserves_prompt_and_reply(self):
        self.assertGreaterEqual(adapter.MAX_PROBE_CODE_UNITS,
                                2 * (adapter.MAX_PROMPT_CHARS + adapter.MAX_CAPTURE_CHARS))
        self.assertIn('slice(-%d)' % adapter.MAX_PROBE_CODE_UNITS, adapter.SEND_HELPERS)

    def test_missing_anchor_never_confirms_an_older_fragment(self):
        prompt = 'P' * 5000
        first = prompt + ' ChatGPT a dit : ' + 'A' * 54000
        final = ('A' * 56000 + ' ' + adapter.REPLY_SENTINEL + ' Réponse terminée')[-60000:]
        cases = (final, '', None)
        for latest in cases:
            with self.subTest(latest=type(latest).__name__):
                transport = fixtures.TestGuardedSend().fake(
                    body=[first[-60000:], latest], quiet_ms=lambda _: None)
                with mock.patch.object(_cdp, 'time', fixtures.AcceleratedTime()), \
                     mock.patch.object(_cdp, '_persist_receipt'), \
                     mock.patch.object(_cdp, 'drain_lifecycle',
                                       side_effect=[(False, None, None),
                                                    (True, None, None),
                                                    (False, None, None)]):
                    receipt = adapter._dispatch(transport, prompt, Path('/unused'),
                                                'anchor-loss', adapter._send_receipt())
                self.assertEqual(receipt['status'], 'captured_incomplete')
                self.assertEqual(receipt['reason'], 'capture_anchor_lost')
                self.assertFalse(receipt['response_complete'])
                self.assertFalse(receipt['output_complete'])
                self.assertTrue(receipt['output_truncated'])
                self.assertNotIn('response_full_length', receipt)
                with mock.patch.object(chatgpt_quick, 'dispatch_to_holder',
                                       return_value=receipt):
                    result = chatgpt_quick.finish_with_holder_dispatch(
                        '/unused', '/unused',
                        {'status': 'finished', 'request_key': 'anchor-loss'})
                self.assertEqual(result['status'], 'needs_review')
                self.assertTrue(result['capture_anchor_lost'])
                self.assertFalse(result['work_completed'])

    # Issue #288.2: the echo is not found verbatim on the DOM-anchored path
    # (markdown re-render, mid-prompt sentinel cut). The reply must start
    # after the LAST role label whose preceding text is the prompt echo.
    REAL_REPLY = ('Revue critique — le plan est correct sur le fond, mais la '
                  'garde anti-écho doit juger le préfixe écarté et pas seulement '
                  'la fin conservée ; deux tests manquent pour le cas réel.')

    def test_echo_with_internal_sentinel_is_cut_after_role_label(self):
        sentinel = adapter.REPLY_SENTINEL
        plan = ' '.join('Etape %d verifier le module numero %d du lot.' % (i, i) for i in range(40))
        prompt = ('Termine ta reponse par ' + sentinel + '. Question: Review for correctness '
                  'the following plan. --- PLAN --- ' + plan)
        dom = ('Vous avez dit : ' + prompt + ' ChatGPT a dit : ' + self.REAL_REPLY + ' ' + sentinel)
        reply, anchor, total = adapter.extract_reply(None, prompt, assistant_text=dom)
        self.assertEqual(anchor, 'sentinel')
        self.assertEqual(reply, self.REAL_REPLY)
        self.assertEqual(total, len(self.REAL_REPLY))

    def test_rendered_echo_of_2000_chars_is_cut_after_role_label(self):
        body = ' '.join('**Point %d** : contrôler la branche %d.' % (i, i) for i in range(60))
        prompt = 'Question longue. ' + body
        self.assertGreater(len(prompt), 2000)
        rendered = prompt.replace('**', '')  # markdown re-render breaks rfind
        dom = (rendered + '\nChatGPT a dit :\n' + self.REAL_REPLY
               + '\nChatGPT peut faire des erreurs. Vérifiez les informations importantes.')
        reply, anchor, _ = adapter.extract_reply(None, prompt, assistant_text=dom)
        self.assertEqual(anchor, 'role_label')
        self.assertEqual(reply, self.REAL_REPLY)
        self.assertTrue(adapter._usable_reply(reply, anchor, prompt)[0])

    def test_reply_quoting_role_label_without_echo_is_unchanged(self):
        prompt = 'Explique le libellé affiché par le client de bureau.'
        dom = ('Le client affiche plusieurs libellés de rôle dans la conversation rendue. '
               'Par exemple « ChatGPT a dit » précède chaque réponse de l’assistant, '
               'ce qui sert d’ancre à la capture locale.')
        reply, anchor, _ = adapter.extract_reply(None, prompt, assistant_text=dom)
        self.assertEqual(anchor, 'assistant_container')
        self.assertEqual(reply, dom)

    def test_anchor_loss_with_echo_delivers_reply_only_for_review(self):
        # Real case of 29/11: anchor lost on a later poll; the earlier capture
        # carried the rendered echo before the role label.
        sentinel = adapter.REPLY_SENTINEL
        plan = ' '.join('Etape %d verifier le module numero %d du lot.' % (i, i) for i in range(40))
        prompt = ('Termine ta reponse par ' + sentinel + '. Question: Review for correctness '
                  'the following plan. --- PLAN --- ' + plan)
        first = 'Vous avez dit : ' + prompt + ' ChatGPT a dit : ' + self.REAL_REPLY + ' ' + sentinel
        transport = fixtures.TestGuardedSend().fake(body=[first, ''], quiet_ms=lambda _: None)
        with mock.patch.object(_cdp, 'time', fixtures.AcceleratedTime()), \
             mock.patch.object(_cdp, '_persist_receipt'), \
             mock.patch.object(_cdp, 'drain_lifecycle',
                               side_effect=[(False, None, None), (True, None, None),
                                            (False, None, None)]):
            receipt = adapter._dispatch(transport, prompt, Path('/unused'),
                                        'anchor-echo', adapter._send_receipt())
        self.assertEqual(receipt['reason'], 'capture_anchor_lost')
        self.assertEqual(receipt['response_text'], self.REAL_REPLY)
        self.assertTrue(receipt['response_excerpt'].startswith('Revue critique'))
        self.assertFalse(receipt['output_complete'])
        with mock.patch.object(chatgpt_quick, 'dispatch_to_holder', return_value=receipt):
            result = chatgpt_quick.finish_with_holder_dispatch(
                '/unused', '/unused', {'status': 'finished', 'request_key': 'anchor-echo'})
        self.assertEqual(result['status'], 'needs_review')
        self.assertEqual(result['response'], self.REAL_REPLY)
        self.assertFalse(result['output_complete'])

    def test_captured_incomplete_without_truncation_needs_review(self):
        # Issue #288.2: reread budget exhausted (no output_truncated) used to
        # fall through every branch and stay admission_only without text.
        receipt = {'status': 'captured_incomplete', 'reason': 'capture_reread_budget_exhausted',
                   'click_observed': True, 'capture_reread_exhausted': True,
                   'response_text': self.REAL_REPLY, 'response_sha256': 'd' * 64}
        with mock.patch.object(chatgpt_quick, 'dispatch_to_holder', return_value=receipt):
            result = chatgpt_quick.finish_with_holder_dispatch(
                '/unused', '/unused', {'status': 'finished', 'request_key': 'reread',
                                       'admission_only': True})
        self.assertEqual(result['status'], 'needs_review')
        self.assertFalse(result['admission_only'])
        self.assertEqual(result['response'], self.REAL_REPLY)
        self.assertFalse(result['output_complete'])
        self.assertEqual(result['next_action'], 'reconcile')
        self.assertIn('capture_reread_budget_exhausted', result['reason'])
        for cause in ('capture_is_prompt_echo', 'ui_chrome_capture'):
            with self.subTest(cause=cause), \
                 mock.patch.object(chatgpt_quick, 'dispatch_to_holder',
                                   return_value=dict(receipt, reason=cause)):
                result = chatgpt_quick.finish_with_holder_dispatch(
                    '/unused', '/unused', {'status': 'finished', 'request_key': 'echo'})
                self.assertEqual(result['status'], 'needs_review')
                self.assertNotIn('response', result)
                self.assertIn(cause, result['reason'])
