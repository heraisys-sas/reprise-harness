# -*- coding: utf-8 -*-
"""Tests du pont MCP stdio du service gh (#270) : acteur fixe, jeton d'acteur, double porte, sans reseau."""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
import reprise_gh
import reprise_gh_actors
import reprise_gh_mcp

TOKEN = 'ghp_FAUX_JETON_270_ne_doit_jamais_sortir'


class _FakeResponse(object):
    def __init__(self, payload, status=200):
        self._raw = json.dumps(payload).encode('utf-8')
        self.status = status

    def read(self, size=-1):
        return self._raw if size < 0 else self._raw[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _frame(ident, method, params=None):
    message = {'jsonrpc': '2.0', 'id': ident, 'method': method}
    if params is not None:
        message['params'] = params
    return (json.dumps(message) + '\n').encode('utf-8')


def _read_text(path):
    with open(path, encoding='utf-8') as handle:
        return handle.read()


def _call(ident, name, arguments):
    return _frame(ident, 'tools/call', {'name': name, 'arguments': arguments})


class GhMcpTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.policy = os.path.join(self.dir, 'gh-policy.json')
        self.audit = os.path.join(self.dir, 'gh-audit.jsonl')
        self.registry = os.path.join(self.dir, 'gh-actors.sqlite')
        reprise_gh.save_policy(reprise_gh.default_policy(), self.policy)
        self.provider = mock.Mock(return_value=TOKEN)

    def issue(self, actor='autoclaw', name='jeton'):
        registry = reprise_gh_actors.ActorRegistry(self.registry, repo_root=Path(__file__).parents[2])
        try:
            result = registry.issue(actor, actor, os.path.join(self.dir, name))
        finally:
            registry.close()
        return reprise_gh_actors.read_token_file(result['token_file']), result['token_id']

    def server(self, actor='autoclaw', allow_write=False, token=True):
        secret = self.issue(actor)[0] if token is True else token
        return reprise_gh_mcp.GhServer(actor, allow_write=allow_write, policy_path=self.policy,
                                       audit_path=self.audit, token_provider=self.provider,
                                       token=secret, registry_path=self.registry)

    def run_frames(self, server, *frames):
        out = io.BytesIO()
        reprise_gh_mcp.serve(server, io.BytesIO(b''.join(frames)), out)
        raw = out.getvalue()
        return raw, [json.loads(line) for line in raw.splitlines() if line.strip()]

    def audit_lines(self, start=False):
        if not os.path.exists(self.audit):
            return []
        lines = [json.loads(x) for x in _read_text(self.audit).splitlines() if x.strip()]
        return [x for x in lines if start or x['method'] != 'START']

    def tool_names(self, server):
        _, replies = self.run_frames(server, _frame(1, 'tools/list'))
        return [tool['name'] for tool in replies[0]['result']['tools']], replies[0]['result']['tools']

    def test_initialize_et_ping(self):
        _, replies = self.run_frames(self.server(), _frame(1, 'initialize', {}), _frame(2, 'ping'))
        self.assertEqual(replies[0]['result']['serverInfo']['name'], 'reprise-gh')
        self.assertEqual(replies[1]['result'], {})

    def test_sans_allow_write_aucun_outil_d_ecriture(self):
        # Jeton pourtant valide : le drapeau seul ferme la porte.
        server = self.server(allow_write=False)
        names, _ = self.tool_names(server)
        self.assertEqual(names, ['reprise_gh_read'])
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen') as fake:
            _, replies = self.run_frames(server, _call(2, 'reprise_gh_comment',
                                                       {'repo': 'o/r', 'number': 1, 'body': 'x'}))
        self.assertTrue(replies[0]['result']['isError'])
        fake.assert_not_called()
        self.provider.assert_not_called()

    def test_aucun_schema_ne_porte_actor_et_argument_actor_refuse(self):
        server = self.server(allow_write=True)
        names, tools = self.tool_names(server)
        self.assertEqual(names, ['reprise_gh_read', 'reprise_gh_comment', 'reprise_gh_create_issue',
                                 'reprise_gh_close_issue', 'reprise_gh_create_pull', 'reprise_gh_review',
                                 'reprise_gh_request_review', 'reprise_gh_merge', 'reprise_gh_rerun_failed'])
        for tool in tools:
            self.assertFalse(tool['inputSchema']['additionalProperties'])
            # Lot 3 : ni acteur, ni auteur, ni harness, ni sha, ni contournement declarables.
            for key in ('actor', 'author', 'harness', 'sha', 'head_sha', 'override_review', 'reason'):
                self.assertNotIn(key, tool['inputSchema']['properties'])
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen') as fake:
            _, replies = self.run_frames(
                server,
                _call(2, 'reprise_gh_read', {'path': '/repos/o/r', 'actor': 'claude'}),
                _call(3, 'reprise_gh_comment', {'repo': 'o/r', 'number': 1, 'body': 'x',
                                                'actor': 'claude'}),
                _call(4, 'reprise_gh_read', {'path': '/repos/o/r', 'extra': 1}))
        for reply in replies:
            self.assertTrue(reply['result']['isError'])
            self.assertIn('Argument inconnu', reply['result']['content'][0]['text'])
        fake.assert_not_called()
        self.provider.assert_not_called()

    def test_ecriture_refusee_par_veto_deny_actors(self):
        reprise_gh.save_policy({'version': 2, 'default': 'deny', 'deny_actors': ['metaai'],
                                'rules': [{'id': 'issue', 'op': 'issue.*', 'decision': 'allow'}]},
                               self.policy)
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen') as fake:
            _, replies = self.run_frames(
                self.server(actor='metaai', allow_write=True),
                _call(1, 'reprise_gh_comment', {'repo': 'o/r', 'number': 270, 'body': 'x'}),
                _call(2, 'reprise_gh_create_issue', {'repo': 'o/r', 'title': 't', 'body': 'b'}))
        for reply in replies:
            self.assertTrue(reply['result']['isError'])
            self.assertIn('deny_actor', reply['result']['content'][0]['text'])
        fake.assert_not_called()
        self.provider.assert_not_called()
        lines = self.audit_lines()
        self.assertEqual([x['status'] for x in lines], ['refused', 'refused'])
        self.assertTrue(all(x['actor'] == 'metaai' and x['channel'] == 'mcp' for x in lines))

    def test_ecriture_ok_double_porte_et_politique_relue(self):
        seen = []

        def fake_urlopen(req, timeout):
            seen.append((req.get_method(), req.full_url, json.loads(req.data)))
            return _FakeResponse({'number': 300, 'html_url': 'https://github.com/o/r/issues/300',
                                  'body': 'long'}, status=201)

        server = self.server(allow_write=True)
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', fake_urlopen):
            _, replies = self.run_frames(
                server,
                _call(1, 'reprise_gh_create_issue', {'repo': 'o/r', 'title': 'Titre', 'body': 'Corps',
                                                     'labels': ['agent:claude']}),
                _call(2, 'reprise_gh_comment', {'repo': 'o/r', 'number': 270, 'body': 'Bonjour'}))
            # Politique relue a chaque appel : un veto ajoute = refus immediat.
            reprise_gh.save_policy({'version': 2, 'default': 'allow',
                                    'rules': [{'id': 'gel', 'op': 'issue.comment', 'decision': 'deny'}]},
                                   self.policy)
            _, refused = self.run_frames(
                server, _call(3, 'reprise_gh_comment', {'repo': 'o/r', 'number': 270, 'body': 'x'}))
        self.assertFalse(replies[0]['result']['isError'])
        self.assertEqual(json.loads(replies[0]['result']['content'][0]['text']),
                         {'status': 201, 'number': 300, 'html_url': 'https://github.com/o/r/issues/300'})
        self.assertFalse(replies[1]['result']['isError'])
        self.assertEqual(seen[0][0], 'POST')
        self.assertTrue(seen[0][1].endswith('/repos/o/r/issues'))
        self.assertEqual(seen[0][2]['labels'], ['agent:claude'])
        self.assertTrue(seen[1][1].endswith('/repos/o/r/issues/270/comments'))
        self.assertEqual(len(seen), 2)
        self.assertTrue(refused[0]['result']['isError'])
        statuses = [(x['status'], x['actor'], x['channel']) for x in self.audit_lines()]
        self.assertEqual(statuses, [(201, 'autoclaw', 'mcp'), (201, 'autoclaw', 'mcp'),
                                    ('refused', 'autoclaw', 'mcp')])

    def test_close_issue_with_and_without_comment(self):
        seen = []

        def fake_urlopen(req, timeout=30):
            body = json.loads(req.data) if req.data else None
            seen.append((req.get_method(), req.full_url, body))
            if req.get_method() == 'GET':
                return _FakeResponse({'number': 42, 'node_id': 'I_42', 'labels': [],
                                      'html_url': 'https://github.com/o/r/issues/42'}, status=200)
            return _FakeResponse({'number': 42, 'html_url': 'https://github.com/o/r/issues/42'}, status=200)

        server = self.server(allow_write=True)
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', fake_urlopen):
            _, replies = self.run_frames(
                server,
                _call(1, 'reprise_gh_close_issue', {'repo': 'o/r', 'number': 42}),
                _call(2, 'reprise_gh_close_issue', {'repo': 'o/r', 'number': 42,
                                                    'state_reason': 'not_planned', 'comment': 'Doublon.'}))
        self.assertFalse(replies[0]['result']['isError'])
        self.assertFalse(replies[1]['result']['isError'])
        self.assertEqual([m for m, _, _ in seen], ['GET', 'PATCH', 'GET', 'PATCH', 'POST'])
        self.assertTrue(seen[1][1].endswith('/repos/o/r/issues/42'))
        self.assertEqual(seen[1][2], {'state': 'closed', 'state_reason': 'completed'})
        self.assertTrue(seen[3][1].endswith('/repos/o/r/issues/42'))
        self.assertEqual(seen[3][2], {'state': 'closed', 'state_reason': 'not_planned'})
        self.assertTrue(seen[4][1].endswith('/repos/o/r/issues/42/comments'))
        self.assertEqual(seen[4][2], {'body': 'Doublon.'})

    def test_close_issue_refuses_pull_request_and_denies_before_comment(self):
        seen = []

        def fake_pr(req, timeout=30):
            seen.append((req.get_method(), req.full_url))
            return _FakeResponse({'number': 9, 'node_id': 'PR_9', 'labels': [],
                                  'pull_request': {'url': 'https://api.github.com/repos/o/r/pulls/9'}}, status=200)

        server = self.server(allow_write=True)
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', fake_pr):
            _, replies = self.run_frames(
                server, _call(1, 'reprise_gh_close_issue', {'repo': 'o/r', 'number': 9, 'comment': 'Nope'}))
        self.assertTrue(replies[0]['result']['isError'])
        self.assertEqual([m for m, _ in seen], ['GET'])

        seen.clear()
        policy = reprise_gh.default_policy()
        policy['rules'].append({'id': 'deny-close', 'op': 'issue.close', 'decision': 'deny'})
        reprise_gh.save_policy(reprise_gh.validate_policy(policy), self.policy)
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', fake_pr):
            _, replies = self.run_frames(
                server, _call(2, 'reprise_gh_close_issue', {'repo': 'o/r', 'number': 42, 'comment': 'Orphan'}))
        self.assertTrue(replies[0]['result']['isError'])
        self.assertEqual(seen, [])

    def test_read_refuse_post(self):
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen') as fake:
            _, replies = self.run_frames(
                self.server(allow_write=True),
                _call(1, 'reprise_gh_read', {'path': '/repos/o/r/issues', 'method': 'POST'}))
        self.assertTrue(replies[0]['result']['isError'])
        self.assertIn('GET ou HEAD', replies[0]['result']['content'][0]['text'])
        fake.assert_not_called()
        self.provider.assert_not_called()

    def test_chemin_hors_hote_refuse_avant_jeton_issue_291(self):
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen') as fake:
            _, replies = self.run_frames(
                self.server(),
                _call(1, 'reprise_gh_read', {'path': '.evil.example/x'}),
                _call(2, 'reprise_gh_read', {'path': '//evil.example/x'}))
        for reply in replies:
            self.assertTrue(reply['result']['isError'])
            self.assertIn('Chemin API invalide', reply['result']['content'][0]['text'])
        fake.assert_not_called()
        self.provider.assert_not_called()

    def test_lecture_jeton_absent_de_la_reponse_et_de_l_audit(self):
        seen = {}

        def fake_urlopen(req, timeout):
            seen['auth'] = req.get_header('Authorization')
            return _FakeResponse({'number': 270, 'title': 'Service gh'})

        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', fake_urlopen):
            raw, replies = self.run_frames(
                self.server(), _call(1, 'reprise_gh_read', {'path': '/repos/o/r/issues/270'}))
        self.assertIn(TOKEN, seen['auth'])
        result = replies[0]['result']
        self.assertFalse(result['isError'])
        self.assertEqual(json.loads(result['content'][0]['text'])['data']['number'], 270)
        self.assertNotIn(TOKEN.encode(), raw)
        self.assertNotIn(TOKEN, _read_text(self.audit))
        line = self.audit_lines()[0]
        self.assertEqual((line['actor'], line['channel'], line['method'], line['status']),
                         ('autoclaw', 'mcp', 'GET', 200))

    def test_tools_call_accepte_meta_et_refuse_les_cles_inconnues(self):
        """Les clients MCP envoient `_meta` (progressToken) ; seule une clé inconnue est refusée."""
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen',
                               lambda req, timeout: _FakeResponse({'number': 270})):
            _, replies = self.run_frames(
                self.server(),
                _frame(1, 'tools/call', {'name': 'reprise_gh_read', '_meta': {'progressToken': 7},
                                         'arguments': {'path': '/repos/o/r/issues/270'}}),
                _frame(2, 'tools/call', {'name': 'reprise_gh_read', 'arguments': {'path': '/x'},
                                         'actor': 'claude'}),
                _frame(3, 'tools/call', {'name': 'reprise_gh_read', '_meta': 'x', 'arguments': {}}))
        self.assertFalse(replies[0]['result']['isError'])
        self.assertEqual(replies[1]['error']['code'], -32602)
        self.assertEqual(replies[2]['error']['code'], -32602)

    def test_erreur_interne_generique_sans_trace(self):
        provider = mock.Mock(side_effect=RuntimeError('detail ' + TOKEN))
        server = reprise_gh_mcp.GhServer('autoclaw', policy_path=self.policy,
                                         audit_path=self.audit, token_provider=provider)
        raw, replies = self.run_frames(server, _call(1, 'reprise_gh_read', {'path': '/repos/o/r'}))
        self.assertTrue(replies[0]['result']['isError'])
        self.assertIn('détails non exposés', replies[0]['result']['content'][0]['text'])
        self.assertNotIn(TOKEN.encode(), raw)
        self.assertNotIn(b'Traceback', raw)

    def test_sortie_bornee_et_paginee_sans_perte(self):
        original = {'blob': 'x' * 70000}
        calls = {'n': 0}

        def fake_urlopen(req, timeout):
            calls['n'] += 1
            return _FakeResponse(original)

        server = self.server()
        parts = []
        offset = 0
        sha = None
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', fake_urlopen):
            while True:
                args = {'path': '/repos/o/r', 'offset': offset, 'max_chars': 30000}
                if sha:
                    args['result_sha256'] = sha
                _, replies = self.run_frames(server, _call(1, 'reprise_gh_read', args))
                self.assertFalse(replies[0]['result']['isError'])
                page = json.loads(replies[0]['result']['content'][0]['text'])
                self.assertTrue(page['truncated'])
                self.assertLessEqual(len(page['text']), 30000)
                sha = page['result_sha256']
                parts.append(page['text'])
                if not page['has_more']:
                    break
                offset = page['next_offset']
        self.assertEqual(calls['n'], 1)  # pages suivantes servies par le cache memoire
        reconstructed = json.loads(''.join(parts))
        self.assertEqual(reconstructed, {'status': 200, 'data': original})

    def test_next_arguments_enchaine_les_pages(self):
        files = [{'filename': 'é%d.py' % i, 'patch': '+x\n' * 9000, 'sha': 'a'} for i in range(3)]
        args = {'path': '/repos/o/r/pulls/664/files?per_page=100', 'fields': ['filename', 'patch']}
        server, parts = self.server(), []
        with mock.patch.object(reprise_gh_mcp.reprise_gh, 'request', return_value=(200, files)) as request:
            while args:
                page = server._read(args)
                parts.append(page['text'])
                args = page['next_arguments']
        self.assertEqual(request.call_count, 1)
        self.assertGreater(len(parts), 2)
        self.assertEqual(json.loads(''.join(parts))['data'],
                         [{'filename': f['filename'], 'patch': f['patch']} for f in files])

    def test_pagination_dans_path_refusee(self):
        """GitHub ignore ces parametres : la meme page revenait en boucle, sans erreur."""
        server = self.server()
        with mock.patch.object(reprise_gh_mcp.reprise_gh, 'request', return_value=(200, [])) as request:
            for suffix in ('?per_page=100&offset=32000', '&offset=32000', '?max_chars=10', '?result_sha256=ab'):
                with self.assertRaisesRegex(reprise_gh_mcp.ToolRefused, 'next_arguments'):
                    server._read({'path': '/repos/o/r/pulls/664/files' + suffix})
            request.assert_not_called()
            server._read({'path': '/repos/o/r/pulls/664/files?per_page=10&page=2'})
            request.assert_called_once()

    def test_decode_content_et_erreurs_pagination(self):
        import base64
        encoded_utf8 = base64.b64encode('bonjour café\n'.encode('utf-8')).decode('ascii')
        server = self.server()
        with mock.patch.object(reprise_gh_mcp.reprise_gh, 'request',
                               return_value=(200, {'encoding': 'base64', 'content': encoded_utf8, 'name': 'a.txt'})):
            res = server._read({'path': '/repos/o/r/contents/a.txt', 'decode_content': True})
        self.assertTrue(res['data']['decoded'])
        self.assertEqual(res['data']['decoded_text'], 'bonjour café\n')
        self.assertNotIn('content', res['data'])

        # Binaire : conserve intact avec decoded=False.
        encoded_bin = base64.b64encode(b'\xff\xfe\x00\x01').decode('ascii')
        with mock.patch.object(reprise_gh_mcp.reprise_gh, 'request',
                               return_value=(200, {'encoding': 'base64', 'content': encoded_bin, 'name': 'b.bin'})):
            res_bin = server._read({'path': '/repos/o/r/contents/b.bin', 'decode_content': True})
        self.assertFalse(res_bin['data']['decoded'])
        self.assertEqual(res_bin['data']['content'], encoded_bin)

        # offset > 0 sans result_sha256 refuse.
        with self.assertRaises(reprise_gh_mcp.ToolRefused):
            server._read({'path': '/repos/o/r', 'offset': 10})

        # Contenu modifie hors cache => refus explicite.
        with mock.patch.object(reprise_gh_mcp.reprise_gh, 'request', return_value=(200, {'v': 2})):
            with self.assertRaisesRegex(reprise_gh_mcp.ToolRefused, 'modifié'):
                server._read({'path': '/repos/o/r', 'offset': 5, 'result_sha256': '0' * 64})

    def test_trame_trop_longue_refusee(self):
        big = _call(1, 'reprise_gh_read', {'path': '/' + 'a' * reprise_gh_mcp.MAX_INPUT_BYTES})
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen') as fake:
            raw, _ = self.run_frames(self.server(), big, _frame(2, 'ping'))
        self.assertEqual(raw, b'')
        fake.assert_not_called()
        self.provider.assert_not_called()

    def test_corps_trop_long_refuse(self):
        body = 'x' * (reprise_gh_mcp.MAX_BODY_CHARS + 1)
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen') as fake:
            _, replies = self.run_frames(
                self.server(allow_write=True),
                _call(1, 'reprise_gh_comment', {'repo': 'o/r', 'number': 1, 'body': body}),
                _call(2, 'reprise_gh_create_issue', {'repo': 'o/r', 'title': 't', 'body': body}))
        for reply in replies:
            self.assertTrue(reply['result']['isError'])
            self.assertIn('trop long', reply['result']['content'][0]['text'])
        fake.assert_not_called()
        self.provider.assert_not_called()

    def test_arguments_types_refuses(self):
        cases = [
            ('reprise_gh_comment', {'repo': 'o/r', 'number': True, 'body': 'x'}),
            ('reprise_gh_comment', {'repo': 'o/r', 'number': '1', 'body': 'x'}),
            ('reprise_gh_comment', {'repo': 'o/r', 'number': 0, 'body': 'x'}),
            ('reprise_gh_create_issue', {'repo': 'o/r', 'title': ' ', 'body': 'b'}),
            ('reprise_gh_create_issue', {'repo': 'o/r', 'title': 't', 'body': 'b', 'labels': 'bug'}),
            ('reprise_gh_close_issue', {'repo': 'o/r', 'number': 0}),
            ('reprise_gh_close_issue', {'repo': 'o/r', 'number': 1, 'state_reason': 'invalid'}),
            ('reprise_gh_read', {}),
        ]
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen') as fake:
            _, replies = self.run_frames(self.server(allow_write=True),
                                         *[_call(i, n, a) for i, (n, a) in enumerate(cases)])
        self.assertEqual(len(replies), len(cases))
        self.assertTrue(all(reply['result']['isError'] for reply in replies))
        fake.assert_not_called()
        self.provider.assert_not_called()

    def test_lecture_seule_sans_jeton_malgre_allow_write(self):
        cases = {'missing': None, 'invalid': 'rgh_ffffffffffffffff_' + 'x' * 43}
        for auth, secret in cases.items():
            with self.subTest(auth=auth):
                server = self.server(allow_write=True, token=secret)
                names, _ = self.tool_names(server)
                self.assertEqual(names, ['reprise_gh_read'])
                _, replies = self.run_frames(server, _frame(1, 'initialize', {}))
                self.assertIn('auth : %s' % auth, replies[0]['result']['instructions'])
                with mock.patch.object(reprise_gh.urllib.request, 'urlopen') as fake:
                    _, replies = self.run_frames(server, _call(2, 'reprise_gh_comment',
                                                               {'repo': 'o/r', 'number': 1, 'body': 'x'}))
                self.assertTrue(replies[0]['result']['isError'])
                fake.assert_not_called()
                start = self.audit_lines(start=True)[-1]
                self.assertEqual((start['method'], start['auth'], start['writes']), ('START', auth, False))
        self.provider.assert_not_called()

    def test_jeton_d_un_autre_acteur_vaut_invalide(self):
        secret, _ = self.issue('claude', name='jeton-claude')
        server = self.server(actor='autoclaw', allow_write=True, token=secret)
        self.assertEqual((server.auth, server.allow_write), ('invalid', False))
        with self.assertRaises(ValueError):
            self.server(actor='operator', token=None)

    def test_revocation_sans_redemarrage_et_secret_jamais_expose(self):
        secret, token_id = self.issue()
        server = self.server(allow_write=True, token=secret)
        _, replies = self.run_frames(server, _frame(1, 'initialize', {}))
        self.assertIn('ecriture typee accordee', replies[0]['result']['instructions'])
        calls = []

        def fake_urlopen(req, timeout):
            calls.append(req.full_url)
            return _FakeResponse({'html_url': 'https://github.com/o/r/issues/1#c'}, status=201)

        comment = {'repo': 'o/r', 'number': 1, 'body': 'x'}
        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', fake_urlopen):
            raw_ok, ok = self.run_frames(server, _call(2, 'reprise_gh_comment', comment))
            registry = reprise_gh_actors.ActorRegistry(self.registry, repo_root=Path(__file__).parents[2])
            registry.revoke('autoclaw')
            registry.close()
            raw_ko, ko = self.run_frames(server, _call(3, 'reprise_gh_comment', comment))
            raw_read, read = self.run_frames(server, _call(4, 'reprise_gh_read', {'path': '/repos/o/r'}))
        self.assertFalse(ok[0]['result']['isError'])
        self.assertTrue(ko[0]['result']['isError'])
        self.assertIn('auth_revoked', ko[0]['result']['content'][0]['text'])
        self.assertFalse(read[0]['result']['isError'])
        self.assertEqual(len(calls), 2)
        writes = [x for x in self.audit_lines() if x['op'] == 'issue.comment']
        self.assertEqual([(x['status'], x['auth'], x['token_id']) for x in writes],
                         [(201, 'ok', token_id), ('refused', 'revoked', token_id)])
        for blob in (raw_ok, raw_ko, raw_read, _read_text(self.audit).encode()):
            self.assertNotIn(secret.encode(), blob)
            self.assertNotIn(TOKEN.encode(), blob)

    def test_acteur_obligatoire_et_motif(self):
        parser = reprise_gh_mcp.build_parser()
        self.assertEqual(parser.parse_args(['--actor', 'auto.claw-1_x']).actor, 'auto.claw-1_x')
        self.assertFalse(parser.parse_args(['--actor', 'claude']).allow_write)
        for argv in ([], ['--actor', ''], ['--actor', 'a b'], ['--actor', 'claude;rm']):
            with self.subTest(argv=argv), redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                parser.parse_args(argv)
        with self.assertRaises(ValueError):
            reprise_gh_mcp.GhServer('')

    def test_confine_comment_accepte_casse_mixte_entre_work_store_et_repo(self):
        import reprise_issue_work as work

        actor = 'claude-code-worker'
        secret, _ = self.issue(actor, name='jeton-casse')
        work_path = os.path.join(self.dir, 'gh-work.sqlite')
        store = work.WorkStore(work_path)
        try:
            store.claim('Owner/Repo', 42, actor, 'claude')
            store.advance('Owner/Repo', 42, actor, work.TAKEN, branch='claude/42-demo', worktree=self.dir)
        finally:
            store.close()
        server = reprise_gh_mcp.GhServer(
            actor, allow_write=True, policy_path=self.policy, audit_path=self.audit,
            token_provider=self.provider, token=secret, registry_path=self.registry,
            workspace=self.dir, repo='Owner/Repo', work_path=work_path)
        self.assertTrue(server.confined)
        calls = []

        def fake_urlopen(req, timeout):
            calls.append(req.full_url)
            return _FakeResponse({'html_url': 'https://github.com/Owner/Repo/issues/42#c'}, status=201)

        with mock.patch.object(reprise_gh.urllib.request, 'urlopen', fake_urlopen):
            _, ok_replies = self.run_frames(
                server, _call(1, 'reprise_gh_comment', {'repo': 'owner/repo', 'number': 42, 'body': 'ok'}))
            _, other_replies = self.run_frames(
                server, _call(2, 'reprise_gh_comment', {'repo': 'owner/repo', 'number': 43, 'body': 'ko'}))
        self.assertFalse(ok_replies[0]['result']['isError'], ok_replies[0])
        self.assertTrue(other_replies[0]['result']['isError'])
        self.assertEqual(len(calls), 1)

    def test_issue_figee_confine_take_save_finish_comment_et_rerun(self):
        import reprise_issue_work as work

        actor = 'claude-code-worker'
        secret, _ = self.issue(actor, name='jeton-774')
        work_path = os.path.join(self.dir, 'gh-work-774.sqlite')
        store = work.WorkStore(work_path)
        try:
            for num, br in ((739, 'codex/739-acp'), (764, 'claude-code-worker/764-rerun')):
                store.claim('o/r', num, actor, 'claude')
                store.advance('o/r', num, actor, work.TAKEN, branch=br, worktree=self.dir)
        finally:
            store.close()
        server = reprise_gh_mcp.GhServer(
            actor, allow_write=True, policy_path=self.policy, audit_path=self.audit,
            token_provider=self.provider, token=secret, registry_path=self.registry,
            workspace=self.dir, repo='o/r', work_path=work_path, issue=764)
        _, tools = self.tool_names(server)
        by_name = {t['name']: t for t in tools}
        self.assertNotIn('number', by_name['reprise_issue_save']['inputSchema']['properties'])
        self.assertNotIn('number', by_name['reprise_issue_finish']['inputSchema']['properties'])
        # _confined_branch cible exactement #764 malgre #739 actif.
        self.assertEqual(server._confined_branch('o/r'), 'claude-code-worker/764-rerun')
        with mock.patch('reprise_issue_take.take') as take, \
                mock.patch('reprise_issue_save.save') as save, \
                mock.patch('reprise_issue_finish.finish') as finish, \
                mock.patch('reprise_gh.comment') as comment:
            _, replies = self.run_frames(
                server,
                _call(1, 'reprise_issue_take', {'number': 739}),
                _call(2, 'reprise_issue_save', {'message': 'm', 'number': 739}),
                _call(3, 'reprise_issue_finish', {'summary': 's', 'outcome': 'handoff', 'number': 739}),
                _call(4, 'reprise_gh_comment', {'repo': 'o/r', 'number': 739, 'body': 'ko'}))
            for reply in replies:
                self.assertTrue(reply['result']['isError'], reply)
            take.assert_not_called()
            save.assert_not_called()
            finish.assert_not_called()
            comment.assert_not_called()

        # Parser CLI --issue : entier positif strict.
        parser = reprise_gh_mcp.build_parser()
        self.assertEqual(parser.parse_args(['--actor', actor, '--issue', '764']).issue, 764)
        for bad in ('0', '-1', 'abc', '1.0'):
            with self.subTest(bad=bad), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parser.parse_args(['--actor', actor, '--issue', bad])
        with self.assertRaises(ValueError):
            reprise_gh_mcp.GhServer(actor, issue=True)

    def test_issue_figee_comment_refuse_apres_liberation_ou_reprise_par_autre_acteur(self):
        import reprise_issue_work as work

        actor = 'claude-code-worker'
        secret, _ = self.issue(actor, name='jeton-774-m1')
        work_path = os.path.join(self.dir, 'gh-work-774-m1.sqlite')
        store = work.WorkStore(work_path)
        try:
            store.claim('o/r', 764, actor, 'claude')
            store.advance('o/r', 764, actor, work.TAKEN, branch='claude-code-worker/764-rerun', worktree=self.dir)
            store.release('o/r', 764)
        finally:
            store.close()
        server = reprise_gh_mcp.GhServer(
            actor, allow_write=True, policy_path=self.policy, audit_path=self.audit,
            token_provider=self.provider, token=secret, registry_path=self.registry,
            workspace=self.dir, repo='o/r', work_path=work_path, issue=764)
        with mock.patch('reprise_gh.comment') as comment, mock.patch('reprise_gh.close_issue') as close:
            _, replies = self.run_frames(
                server,
                _call(1, 'reprise_gh_comment', {'repo': 'o/r', 'number': 764, 'body': 'apres release'}),
                _call(2, 'reprise_gh_close_issue', {'repo': 'o/r', 'number': 764}))
            self.assertTrue(replies[0]['result']['isError'], replies[0])
            self.assertTrue(replies[1]['result']['isError'], replies[1])
            comment.assert_not_called()
            close.assert_not_called()

        store = work.WorkStore(work_path)
        try:
            store.claim('o/r', 764, 'codex', 'codex')
            store.advance('o/r', 764, 'codex', work.TAKEN, branch='codex/764-autre', worktree=self.dir)
        finally:
            store.close()
        with mock.patch('reprise_gh.comment') as comment:
            _, replies = self.run_frames(
                server,
                _call(3, 'reprise_gh_comment', {'repo': 'o/r', 'number': 764, 'body': 'vol'}))
            self.assertTrue(replies[0]['result']['isError'], replies[0])
            comment.assert_not_called()

    def test_acteur_confine_sans_issue_avec_deux_issues_comment_et_rerun(self):
        import reprise_issue_work as work

        actor = 'claude-code-worker'
        secret, _ = self.issue(actor, name='jeton-774-m6')
        work_path = os.path.join(self.dir, 'gh-work-774-m6.sqlite')
        store = work.WorkStore(work_path)
        try:
            for num, br in ((739, 'codex/739-acp'), (764, 'claude-code-worker/764-rerun')):
                store.claim('o/r', num, actor, 'claude')
                store.advance('o/r', num, actor, work.TAKEN, branch=br, worktree=self.dir)
        finally:
            store.close()
        server = reprise_gh_mcp.GhServer(
            actor, allow_write=True, policy_path=self.policy, audit_path=self.audit,
            token_provider=self.provider, token=secret, registry_path=self.registry,
            workspace=self.dir, repo='o/r', work_path=work_path)
        with mock.patch('reprise_gh.comment', return_value=(201, {'html_url': 'u'})) as comment:
            _, replies = self.run_frames(
                server,
                _call(1, 'reprise_gh_comment', {'repo': 'o/r', 'number': 739, 'body': 'ok 739'}),
                _call(2, 'reprise_gh_comment', {'repo': 'o/r', 'number': 764, 'body': 'ok 764'}),
                _call(3, 'reprise_gh_comment', {'repo': 'o/r', 'number': 999, 'body': 'ko'}))
            self.assertFalse(replies[0]['result']['isError'], replies[0])
            self.assertFalse(replies[1]['result']['isError'], replies[1])
            self.assertTrue(replies[2]['result']['isError'], replies[2])
            self.assertEqual(comment.call_count, 2)
        with self.assertRaises(reprise_gh_mcp.ToolRefused) as caught:
            server._confined_branch('o/r')
        self.assertIn('--issue', str(caught.exception))
        self.assertNotIn('reprise_issue_save', str(caught.exception))

    def test_request_review_valide_number_et_issue_figee_bloque_autres_ecritures(self):
        import reprise_issue_work as work

        actor = 'claude-code-worker'
        secret, _ = self.issue(actor, name='jeton-774-metaai')
        work_path = os.path.join(self.dir, 'gh-work-774-metaai.sqlite')
        store = work.WorkStore(work_path)
        try:
            store.claim('o/r', 764, actor, 'claude')
            store.advance('o/r', 764, actor, work.TAKEN, branch='claude/764-x', worktree=self.dir)
        finally:
            store.close()
        open_server = reprise_gh_mcp.GhServer(
            'codex', allow_write=True, policy_path=self.policy, audit_path=self.audit,
            token_provider=self.provider, token=self.issue('codex', name='j-codex-rr')[0],
            registry_path=self.registry, workspace=self.dir, repo='o/r', work_path=work_path)
        with mock.patch('reprise_gh_metaai.request_review') as req:
            _, replies = self.run_frames(
                open_server,
                _call(1, 'reprise_gh_request_review', {'repo': 'o/r', 'number': True}),
                _call(2, 'reprise_gh_request_review', {'repo': 'o/r', 'number': 0}),
                _call(3, 'reprise_gh_request_review', {'repo': 'o/r', 'number': 2 ** 63}))
            for reply in replies:
                self.assertTrue(reply['result']['isError'], reply)
            req.assert_not_called()

        fixed = reprise_gh_mcp.GhServer(
            'codex', allow_write=True, policy_path=self.policy, audit_path=self.audit,
            token_provider=self.provider, token=self.issue('codex', name='j-codex-fx')[0],
            registry_path=self.registry, workspace=self.dir, repo='o/r', work_path=work_path, issue=764)
        _, tools = self.tool_names(fixed)
        names = {t['name'] for t in tools}
        for blocked in ('reprise_gh_create_issue', 'reprise_gh_create_pull', 'reprise_gh_review',
                        'reprise_gh_request_review', 'reprise_gh_merge'):
            self.assertNotIn(blocked, names)
        _, replies = self.run_frames(
            fixed,
            _call(1, 'reprise_gh_merge', {'repo': 'o/r', 'number': 764}),
            _call(2, 'reprise_gh_read', {'path': '/repos/autre/depot/issues/1'}),
            _call(3, 'reprise_gh_close_issue', {'repo': 'o/r', 'number': 999}))
        for reply in replies:
            self.assertTrue(reply['result']['isError'], reply)
        self.assertIn('Fermeture', json.dumps(replies[2], ensure_ascii=False))


class ReadCompactAndFieldsTests(unittest.TestCase):
    """Option compact/fields sur reprise_gh_read pour éviter la troncature 32 Ko."""

    def test_compact_strips_noisy_github_metadata_and_summarizes_refs(self):
        raw = [
            {
                'number': 612,
                'title': 'Quotas',
                'node_id': 'I_abc',
                'url': 'https://api.github.com/repos/o/r/issues/612',
                'html_url': 'https://github.com/o/r/issues/612',
                'user': {'login': 'alice', 'avatar_url': 'https://x', 'node_id': 'U_1'},
                'labels': [{'name': 'bug', 'color': 'd73a4a', 'url': 'https://x'}],
                'assignees': [{'login': 'bob', 'url': 'https://x'}],
                'reactions': {'total_count': 0},
                'performed_via_github_app': None,
                'app': {'slug': 'github-actions', 'permissions': {'issues': 'write'}, 'events': ['push']},
            }
        ]
        got = reprise_gh_mcp._compact_data(raw)
        self.assertEqual(got, [{
            'number': 612,
            'title': 'Quotas',
            'html_url': 'https://github.com/o/r/issues/612',
            'user': 'alice',
            'labels': ['bug'],
            'assignees': ['bob'],
            'app': 'github-actions',
        }])

    def test_fields_projects_list_and_check_runs_envelope(self):
        items = [{'number': 1, 'title': 'A', 'body': 'long'}, {'number': 2, 'title': 'B', 'body': 'long'}]
        self.assertEqual(
            reprise_gh_mcp._project_fields(items, ['number', 'title']),
            [{'number': 1, 'title': 'A'}, {'number': 2, 'title': 'B'}],
        )
        envelope = {
            'total_count': 2,
            'check_runs': [
                {'name': 'linux-tests', 'status': 'completed', 'conclusion': 'success', 'output': {'text': 'huge'}},
            ],
        }
        self.assertEqual(
            reprise_gh_mcp._project_fields(envelope, ['name', 'conclusion']),
            {'total_count': 2, 'check_runs': [{'name': 'linux-tests', 'conclusion': 'success'}]},
        )

    def test_read_applies_compact_and_fields_and_validates_types(self):
        server = reprise_gh_mcp.GhServer('claude', allow_write=False)
        sample = [{
            'number': 10,
            'title': 'Test',
            'user': {'login': 'alice', 'avatar_url': 'https://x'},
            'labels': [{'name': 'bug'}],
            'node_id': 'I_1',
        }]
        with mock.patch.object(reprise_gh_mcp.reprise_gh, 'request', return_value=(200, sample)):
            res = server._read({'path': '/repos/o/r/issues', 'compact': True, 'fields': ['number', 'user', 'labels']})
        self.assertEqual(res, {'status': 200, 'data': [{'number': 10, 'user': 'alice', 'labels': ['bug']}]})
        with self.assertRaises(reprise_gh_mcp.ToolRefused):
            server._read({'path': '/repos/o/r/issues', 'compact': 'yes'})
        with self.assertRaises(reprise_gh_mcp.ToolRefused):
            server._read({'path': '/repos/o/r/issues', 'fields': []})
        with self.assertRaises(reprise_gh_mcp.ToolRefused):
            server._read({'path': '/repos/o/r/issues', 'fields': ['']})


if __name__ == '__main__':
    unittest.main()
