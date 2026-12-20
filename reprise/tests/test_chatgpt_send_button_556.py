"""#556 : bouton d'envoi absent tant que le composer est vide, libellé évolutif."""
import pathlib
import re
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import chatgpt_desktop_pipe as pipe  # noqa: E402


class SendButton556Tests(unittest.TestCase):
    def test_send_button_matched_by_stable_attributes_first(self):
        helpers = pipe.SEND_HELPERS
        self.assertIn("getAttribute('data-testid') === 'send-button'", helpers)
        self.assertIn("e.id === 'composer-submit-button'", helpers)

    def test_send_label_accepts_current_wordings(self):
        source = re.search(r"const sendLabel = /(.+)/i;", pipe.SEND_HELPERS).group(1)
        label = re.compile(source.replace('\\s', r'\s'), re.I)
        for text in ('Send', 'Send message', 'Send prompt', 'Envoyer',
                     'Envoyer le message', 'Envoyer le prompt', "Envoyer l'invite"):
            self.assertTrue(label.match(text), text)
        for text in ('Send feedback', 'Stop', 'Envoyer un fichier'):
            self.assertIsNone(label.match(text), text)

    def test_precheck_tolerates_missing_button_but_staged_check_requires_one(self):
        helpers = pipe.SEND_HELPERS
        self.assertIn("expected === null ? buttons.length > 1 : buttons.length !== 1", helpers)
        # L'envoi reste gardé : clickUniqueSend exige toujours un bouton unique actif.
        self.assertIn("const buttons = sendButtons().filter(e => !e.disabled);", helpers)

    def test_diag_keeps_bounded_composer_buttons(self):
        buttons = [{'aria_label': 'Send prompt', 'testid': 'send-button', 'id': '',
                    'title': '', 'disabled': True, 'visible': True}] * 30
        diag = pipe._bounded_diag({'href': 'app://-/index.html', 'title': 'ReChatGPT',
                                   'candidates': [], 'editor_count': 1,
                                   'composer_buttons': buttons})
        self.assertEqual(len(diag['composer_buttons']), 20)
        self.assertEqual(diag['editor_count'], 1)
        self.assertIn('composer_buttons', pipe.DIAG_PROBE)


if __name__ == '__main__':
    unittest.main()
