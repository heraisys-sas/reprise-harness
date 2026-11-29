"""Panel helper (#314 L1): rules and explicit deposit through the inbox boundary."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid
sys.path.insert(0, str(Path(__file__).parents[1]))
import request_composer_cli as cli
import siri_inbox_store
from support_portability import requires_acl


def synthetic(data, purpose, operation):
    assert purpose == 'siri-inbox-v1'
    if operation == 'seal':
        return b'S' + bytes(byte ^ 91 for byte in data)
    if not data.startswith(b'S'):
        raise ValueError('corrupt')
    return bytes(byte ^ 91 for byte in data[1:])


class ComposerCliTests(unittest.TestCase):
    def invoke(self, request, state=lambda: '/nonexistent/state'):
        out = io.StringIO()
        raw = request if isinstance(request, str) else json.dumps(request)
        with patch('sys.stdin', io.StringIO(raw)), patch('sys.stdout', out):
            code = cli.main([], state=state)
        return code, json.loads(out.getvalue())

    def test_route_returns_rule_verdict_or_null(self):
        code, reply = self.invoke({'action': 'route', 'text': 'Déploie la version 0.1.28'})
        self.assertEqual((code, reply['result']['role'], reply['result']['rule']), (0, 'operateur', 'deployment'))
        code, reply = self.invoke({'action': 'route', 'text': 'Corrige le libellé du bouton'})
        self.assertEqual((code, reply), (0, {'status': 'ok', 'result': None}))

    def test_secret_literal_is_never_handed_to_the_store(self):
        def state():
            raise AssertionError('state must not be resolved')
        code, reply = self.invoke({'action': 'deposit', 'id': str(uuid.uuid4()), 'text': 'ghp_' + 'x' * 36}, state)
        self.assertEqual((code, reply), (1, {'status': 'secret_detected'}))
        self.assertNotIn('ghp_', json.dumps(reply))

    def test_invalid_utf8_on_stdin_is_an_invalid_request(self):
        out = io.StringIO()
        with patch('sys.stdin', io.TextIOWrapper(io.BytesIO(b'\xff'), encoding='utf-8')), patch('sys.stdout', out):
            code = cli.main([])
        self.assertEqual((code, json.loads(out.getvalue())), (2, {'status': 'invalid_request'}))

    def test_invalid_requests_and_unresolved_state(self):
        for raw in ('{"action":"route"}', '{"action":"route","text":"a","x":1}', '[]', '{"action":"route","action":"x"}', 'x' * 20000):
            with self.subTest(raw=raw[:20]):
                self.assertEqual(self.invoke(raw), (2, {'status': 'invalid_request'}))
        def blocked():
            raise RuntimeError('Initialisation du prototype bloquée')
        code, reply = self.invoke({'action': 'deposit', 'id': str(uuid.uuid4()), 'text': 'demande'}, blocked)
        self.assertEqual((code, reply), (1, {'status': 'unavailable'}))

    @requires_acl
    def test_deposit_v2_round_trip_through_existing_inbox_boundary(self):
        ident = str(uuid.uuid4())
        with tempfile.TemporaryDirectory() as folder, patch.object(siri_inbox_store.vault, 'crypt', side_effect=synthetic):
            os.chmod(folder, 0o700)
            request = {'action': 'deposit', 'id': ident, 'text': 'Titre\nObjectif : mesurer', 'role': 'chercheur',
                       'reason': 'Besoin flou : étude d’abord.', 'source': 'model'}
            code, reply = self.invoke(request, lambda: folder)
            self.assertEqual((code, reply['result']['status']), (0, 'pending'))
            # Same identity, other role: identity conflict, never a silent overwrite.
            code, reply = self.invoke(dict(request, role='worker'), lambda: folder)
            self.assertEqual((code, reply), (1, {'status': 'identity_conflict'}))
            box = siri_inbox_store.Inbox(folder)
            self.assertEqual(box.list()[0]['role'], 'chercheur')
            self.assertNotIn('reason', box.list()[0])
            self.assertEqual(box.read(ident)['reason'], 'Besoin flou : étude d’abord.')
            code, reply = self.invoke(dict(request, role='refus'), lambda: folder)
            self.assertEqual((code, reply), (2, {'status': 'invalid_request'}))


if __name__ == '__main__':
    unittest.main()
