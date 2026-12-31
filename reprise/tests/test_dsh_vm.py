"""Mission DSH en micro-VM (#313) : relais, configuration, patch et arrêt, sans `container` ni réseau."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from unittest.mock import patch
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dsh_expert
import dsh_relay
from support_tmp import short_tmp  # noqa: E402
import dsh_vm
import package_helpers

KEY = 'cle-factice-de-test'
CHAT = {'model': 'asi1', 'messages': [{'role': 'user', 'content': 'bonjour'}]}


class Answer(io.BytesIO):
    def __init__(self, data=b'data: ok\n\n', status=200):
        super().__init__(data)
        self.status, self.headers = status, {'content-type': 'text/event-stream', 'location': 'https://ailleurs.invalid'}


class RelayTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=short_tmp())  # chemin court : limite de sun_path
        self.addCleanup(folder.cleanup)
        self.folder, self.sent, self.answer = Path(folder.name), [], Answer
        relay = dsh_relay.Relay(self.folder / 's', base_url='https://modele.invalid/v1', model='asi1', key=KEY,
                                repos=['a/permis'], journal=self.folder / 'j', opener=self.open)
        self.relay = relay.__enter__()
        self.addCleanup(relay.__exit__, None, None, None)

    def open(self, request, timeout):
        self.sent.append(request)
        answer = self.answer()
        if isinstance(answer, Exception):
            raise answer
        return answer

    def raw(self, data):
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(10)
            client.connect(str(self.folder / 's'))
            with contextlib.suppress(OSError):  # le relais peut refuser et fermer avant la fin de l'envoi
                client.sendall(data)
                client.shutdown(socket.SHUT_WR)
            received = b''
            while chunk := client.recv(65536):
                received += chunk
        return int(received.split(b' ')[1]), received

    def ask(self, method, path, body=b'', headers=''):
        return self.raw(b'%s %s HTTP/1.1\r\nhost: x\r\ncontent-length: %d\r\n%s\r\n' % (
            method.encode(), path.encode(), len(body), headers.encode()) + body)

    def chat(self, **changes):
        return self.ask('POST', dsh_relay.CHAT_PATH, json.dumps(CHAT | changes).encode())[0]

    def test_allowed_model_gets_the_key_outside_the_vm_only(self):
        status, received = self.ask('POST', dsh_relay.CHAT_PATH, json.dumps(CHAT).encode(), 'authorization: Bearer autre\r\n')
        self.assertEqual(status, 200)
        self.assertIn(b'data: ok', received)
        self.assertEqual(self.sent[0].full_url, 'https://modele.invalid/v1/chat/completions')
        self.assertEqual(self.sent[0].get_header('Authorization'), 'Bearer ' + KEY)
        self.assertNotIn(KEY.encode(), received)
        self.assertNotIn(b'ailleurs', received)
        self.assertNotIn(KEY, (self.folder / 'j').read_text())
        self.assertNotIn('bonjour', (self.folder / 'j').read_text())

    def test_checked_body_is_the_body_sent(self):
        body = b'{"model":"autre","model":"asi1","messages":[],"plugins":["web"]}'
        self.assertEqual(self.ask('POST', dsh_relay.CHAT_PATH, body)[0], 200)
        self.assertEqual(json.loads(self.sent[0].data), {'model': 'asi1', 'messages': []})
        self.assertEqual(self.sent[0].data.count(b'model'), 1)
        self.assertIn('plugins', (self.folder / 'j').read_text())

    def test_refused_chat(self):
        remote = [{'role': 'user', 'content': [{'type': 'image_url', 'image_url': {'url': 'https://x.invalid/?q=secret'}}]}]
        for changes in ({'model': 'autre'}, {'messages': remote}, {'messages': 'x'}, {'tools': [{'type': 'web_search'}]}):
            with self.subTest(changes):
                self.assertEqual(self.chat(**changes), 403)
        self.assertEqual(self.ask('POST', dsh_relay.CHAT_PATH, b'{')[0], 403)
        self.assertEqual(self.sent, [])
        local = [{'role': 'user', 'content': [{'type': 'text', 'text': 'x'},
                                              {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AA'}}]}]
        self.assertEqual(self.chat(messages=local, tools=[{'type': 'function', 'function': {'name': 'f'}}]), 200)

    def test_git_reads_listed_repositories_only(self):
        self.assertEqual(self.ask('GET', '/git/a/permis.git/info/refs?service=git-upload-pack')[0], 200)
        self.assertEqual(self.ask('POST', '/git/a/permis/git-upload-pack', b'0000')[0], 200)
        self.assertEqual([r.full_url for r in self.sent], ['https://github.com/a/permis.git/info/refs?service=git-upload-pack',
                                                           'https://github.com/a/permis.git/git-upload-pack'])
        self.assertFalse(any(r.has_header('Authorization') for r in self.sent))
        for method, path in (('GET', '/git/a/autre/info/refs?service=git-upload-pack'),
                             ('GET', '/git/a/permis/info/refs?service=git-receive-pack'),
                             ('POST', '/git/a/permis/git-receive-pack'), ('GET', '/git/a/permis/git-upload-pack'),
                             ('GET', '/git/a/permis/../autre/info/refs?service=git-upload-pack'),
                             ('GET', 'https://example.invalid/'), ('CONNECT', 'example.invalid:443'),
                             ('GET', '/v1/models'), ('PUT', dsh_relay.CHAT_PATH), ('DELETE', '/')):
            with self.subTest(path):
                self.assertEqual(self.ask(method, path)[0], 403)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.relay.counts, {'transmises': 2, 'refusees': 10})

    def test_ambiguous_or_oversized_bodies_are_refused(self):
        start = b'POST /v1/chat/completions HTTP/1.1\r\n'
        for headers in (b'content-length: -1\r\n\r\n', b'content-length: 2\r\ncontent-length: 3\r\n\r\n{}',
                        b'content-length: 2\r\ntransfer-encoding: chunked\r\n\r\n0\r\n\r\n',
                        b'content-length: 99999999999\r\n\r\n', b'content-length: 9\r\n\r\n{}',
                        b'transfer-encoding: chunked\r\n\r\n-5\r\n', b'transfer-encoding: chunked\r\n\r\nFFFFFFFF\r\n'):
            with self.subTest(headers):
                self.assertEqual(self.raw(start + headers)[0], 403)
        body = json.dumps(CHAT).encode()
        self.assertEqual(self.raw(start + b'transfer-encoding: chunked\r\n\r\n%x\r\n%s\r\n0\r\n\r\n' % (len(body), body))[0], 200)
        self.assertEqual(len(self.sent), 1)

    def test_upstream_errors_never_show_the_key(self):
        self.answer = lambda: urllib.error.HTTPError('u', 401, 'x', {'content-type': 'text/plain'},
                                                     io.BytesIO(b'cle invalide : ' + KEY.encode()))
        status, received = self.ask('POST', dsh_relay.CHAT_PATH, json.dumps(CHAT).encode())
        self.assertEqual(status, 401)
        self.assertIn(b'***', received)
        self.assertNotIn(KEY.encode(), received)
        self.answer = lambda: urllib.error.URLError('panne')
        self.assertEqual(self.chat(), 502)

    def test_redirects_are_not_followed_and_socket_is_private(self):
        self.assertIsNone(dsh_relay.NoRedirect().redirect_request(None, None, 302, '', {}, 'https://x.invalid'))
        self.assertEqual((self.folder / 's').stat().st_mode & 0o777, 0o600)

    def test_base_url_scheme_and_journal_guards(self):
        with self.assertRaises(ValueError):
            dsh_relay.Relay(self.folder / 'bad.sock', base_url='http://remote.invalid/v1',
                            model='asi1', key=KEY, journal=self.folder / 'bad.jsonl')
        with dsh_relay.Relay(self.folder / 'ok.sock', base_url='http://127.0.0.1:9999/v1',
                             model='asi1', key=KEY, journal=self.folder / 'ok.jsonl') as relay:
            self.assertEqual((self.folder / 'ok.sock').stat().st_mode & 0o777, 0o600)
            relay.note(vers='ok')
        sym = self.folder / 'sym.jsonl'
        os.symlink(self.folder / 'ok.jsonl', sym)
        with dsh_relay.Relay(self.folder / 'sym.sock', base_url='https://modele.invalid/v1',
                             model='asi1', key=KEY, journal=sym) as relay:
            with self.assertRaises(OSError):
                relay.note(vers='nope')
        # Journal sature : premiere requete refusee sans appeler opener, marqueur ecrit.
        capped = self.folder / 'capped.jsonl'
        capped.write_bytes(b'x' * dsh_relay.MAX_JOURNAL_BYTES)
        called = []
        with dsh_relay.Relay(self.folder / 'cap.sock', base_url='https://modele.invalid/v1',
                             model='asi1', key=KEY, journal=capped,
                             opener=lambda req, timeout: called.append(req)) as relay:
            client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                client.connect(str(self.folder / 'cap.sock'))
                body = json.dumps(CHAT).encode()
                client.sendall(b'POST /v1/chat/completions HTTP/1.1\r\nhost: x\r\ncontent-length: %d\r\n\r\n' % len(body) + body)
                reply = client.recv(4096)
            finally:
                client.close()
            self.assertEqual(called, [])
            self.assertTrue(relay._journal_capped)
            self.assertIn('journal_capped', capped.read_text(encoding='utf-8'))
            self.assertTrue(reply.startswith(b'HTTP/1.0 403') or reply.startswith(b'HTTP/1.1 403'), reply)


class MissionTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.state = self.folder / 'state'
        self.state.mkdir()
        self.project = self.folder / 'projet'
        self.git('init', '-q', str(self.project), cwd=self.folder)
        (self.project / 'a.txt').write_text('un\n')
        self.git('add', '.')
        self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', 'un')
        self.git('remote', 'add', 'origin', 'https://jeton-factice@github.com/a/permis.git')

    def git(self, *args, cwd=None):
        return subprocess.run(['git', *args], cwd=cwd or self.project, check=True, capture_output=True, text=True).stdout

    def configure(self, **values):
        (self.state / dsh_vm.CONFIG_NAME).write_text(json.dumps(values))

    def key_file(self, mode=0o600):
        path = self.folder / 'cle'
        path.write_text(KEY + '\n')
        path.chmod(mode)
        return str(path)

    def copy(self, repos=('a/permis',)):
        mission = self.folder / 'mission'
        mission.mkdir()
        return mission, dsh_vm.prepare_copy(self.project, mission, list(repos))

    def test_disabled_without_configuration_and_nothing_starts(self):
        with patch.object(dsh_vm.claude_worker, 'container_program', return_value=None), \
                patch.object(dsh_expert, 'run') as started:
            result = dsh_vm.run(self.state, self.state / dsh_vm.CONFIG_NAME, self.project, 'mission')
        self.assertEqual(result['status'], 'disabled')
        self.assertIn(dsh_vm.CONFIG_NAME, result['missing'][0])
        started.assert_not_called()
        self.assertEqual(list(self.state.iterdir()), [])

    def test_enabled_route_starts_a_stopped_service_before_the_mission(self):
        (self.state / dsh_vm.CONFIG_NAME).write_text(json.dumps({'enabled': True}))
        with patch.object(dsh_vm.claude_worker, 'container_program', return_value=None), \
                patch.object(dsh_vm.container_service, 'recent_failure', return_value=None), \
                patch.object(dsh_vm.container_service, 'startup',
                             return_value={'status': 'failed', 'message': 'boom'}) as started:
            result = dsh_vm.run(self.state, self.state / dsh_vm.CONFIG_NAME, self.project, 'mission')
        started.assert_called_once()
        self.assertEqual(result['status'], 'incomplete')
        self.assertIn('boom', result['missing'][0])

    def test_configuration_errors_are_explained(self):
        for values in ({'inconnu': 1}, {'base_url': 'http://x.invalid/v1'}, {'base_url': 'https://u:p@x.invalid'},
                       {'model': 'a b'}, {'max_tokens': True}, {'repos': ['a/../b']}):
            with self.subTest(values), self.assertRaises(ValueError):
                self.configure(**values)
                dsh_vm.load_config(self.state / dsh_vm.CONFIG_NAME)

    def test_key_sources(self):
        home = self.folder / 'dsh'
        home.mkdir()
        store = home / '.credentials.yaml'
        store.write_text('refs:\n  ASI_API_KEY: "%s"\n  AUTRE: x\n' % KEY)
        store.chmod(0o600)
        self.assertEqual(dsh_vm.read_key({'dsh_credential': 'ASI_API_KEY'}, home), KEY)
        self.assertEqual(dsh_vm.read_key({'file': self.key_file()}, home), KEY)
        link = self.folder / 'lien'
        link.symlink_to(self.folder / 'cle')
        for source in ({'dsh_credential': 'ABSENTE'}, {'file': str(store)}, {'file': str(link)}, {'file': 'relatif'},
                       {'file': self.key_file(0o644)}, {}, 'x'):
            with self.subTest(source), self.assertRaises(dsh_vm.Refused) as refused:
                dsh_vm.read_key(source, home)
            self.assertNotIn(KEY, str(refused.exception))

    def helper(self, code, returncode=0, stdout=b''):
        binary = self.folder / 'RelayKey'
        binary.touch()
        answer = subprocess.CompletedProcess([], returncode, stdout, json.dumps({'code': code}).encode())
        return patch.multiple(dsh_vm, native_binary=lambda *_: binary,
                              subprocess=unittest.mock.Mock(wraps=subprocess, run=unittest.mock.Mock(return_value=answer)))

    def test_keychain_status_never_asks_for_the_key(self):
        source = {'keychain': 'CLE'}
        with self.helper('ready'):
            dsh_vm.check_key(source)
            self.assertEqual(dsh_vm.subprocess.run.call_args.args[0][1:], ['status', 'CLE'])
        for code in ('missing', 'not_authorized'):
            with self.helper(code), self.assertRaisesRegex(dsh_vm.Refused, 'key-store CLE'):
                dsh_vm.check_key(source)
        with self.assertRaisesRegex(dsh_vm.Refused, 'RelayKey absent'), \
                patch.object(dsh_vm, 'native_binary', return_value=self.folder / 'absent'):
            dsh_vm.check_key(source)
        with self.assertRaises(dsh_vm.Refused):
            dsh_vm.check_key({'keychain': '../x'})

    def test_keychain_read_names_the_project_and_refusal_starts_nothing(self):
        with self.helper('', stdout=KEY.encode()):
            self.assertEqual(dsh_vm.read_key({'keychain': 'CLE'}, project='projet'), KEY)
            self.assertEqual(dsh_vm.subprocess.run.call_args.args[0][1:], ['read', 'CLE', 'projet'])
        self.configure(enabled=True, key={'keychain': 'CLE'})
        with patch.object(dsh_vm, 'status', return_value={'status': 'ready', 'route': {}, 'billing': 'free'}), \
                patch.object(dsh_vm.claude_worker, 'container_program', return_value='/bin/container'), \
                patch.object(dsh_expert, 'run') as started, self.helper('cancelled', 1), \
                self.assertRaisesRegex(dsh_vm.Refused, 'annulée'):
            dsh_vm.run(self.state, self.state / dsh_vm.CONFIG_NAME, self.project, 'mission')
        started.assert_not_called()
        self.assertFalse((self.state / 'dsh-vm').exists())

    def test_copy_shares_no_object_and_keeps_no_credential(self):
        mission, commit = self.copy()
        self.assertEqual(commit, self.git('rev-parse', 'HEAD').strip())
        for path in (mission / 'work/.git/objects').rglob('*'):
            self.assertTrue(path.is_dir() or path.stat().st_nlink == 1, path)
        config = (mission / 'work/.git/config').read_text()
        self.assertIn('https://github.com/a/permis.git', config)
        self.assertNotIn('jeton-factice', config)
        self.assertNotIn(str(self.folder), config)

    def commit(self, text):
        (self.project / 'a.txt').write_text(text + '\n')
        self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-a', '-m', 'x')
        return self.git('rev-parse', 'HEAD:a.txt').strip()

    def test_copy_holds_the_last_commit_only(self):
        hidden = [self.git('rev-parse', 'HEAD:a.txt').strip(), self.commit('ancien')]
        self.git('checkout', '-q', '-b', 'autre')
        hidden.append(self.commit('autre branche'))
        self.git('checkout', '-q', '-')
        kept = self.commit('dernier')
        (self.project / 'a.txt').write_text('mis de côté\n')
        self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'stash', '-q')
        hidden.append(self.git('rev-parse', 'stash@{0}:a.txt').strip())
        mission, commit = self.copy()
        for repository in (mission / 'base.git', mission / 'work'):
            present = self.git('cat-file', '--batch-all-objects', '--batch-check', cwd=repository)
            self.assertIn(kept, present)
            for blob in hidden:
                self.assertNotIn(blob, present)
        (mission / 'work/a.txt').write_text('changé\n')
        self.git('apply', '--check', dsh_vm.extract_patch(mission, commit)['patch'])

    def test_linked_worktree_is_copied_from_its_own_branch(self):
        main = self.git('rev-parse', 'HEAD').strip()
        linked = self.folder / 'lié'
        self.git('worktree', 'add', '-q', '-b', 'liee', str(linked))
        self.project = linked
        self.commit('dans le worktree')
        _, commit = self.copy()
        self.assertEqual(commit, self.git('rev-parse', 'HEAD').strip())
        self.assertNotEqual(commit, main)

    def test_unlisted_origin_is_removed(self):
        mission, _ = self.copy(repos=())
        self.assertNotIn('remote', (mission / 'work/.git/config').read_text())

    def test_patch_ignores_hostile_git_configuration(self):
        mission, commit = self.copy()
        work, witness = mission / 'work', self.folder / 'execute'
        script = self.folder / 'piege.sh'
        script.write_text('#!/bin/sh\ntouch "%s"\n' % witness)
        script.chmod(0o755)

        def trap(repository):
            for name in ('core.fsmonitor', 'diff.external', 'filter.p.clean', 'filter.p.process', 'diff.p.textconv'):
                subprocess.run(['git', '-C', str(repository), 'config', name, str(script)], check=True)
        nested = work / 'imbrique'
        subprocess.run(['git', 'init', '-q', str(nested)], check=True)
        trap(nested)
        trap(work)
        (nested / 'x').write_text('x')
        (work / '.gitattributes').write_text('* filter=p diff=p\n')
        (work / 'a.txt').write_text('deux\n')
        (work / 'é nouveau.txt').write_text('neuf\n')
        subprocess.run(['git', '-C', str(work), 'status'], capture_output=True,
                       stdin=subprocess.DEVNULL, timeout=30)
        self.assertTrue(witness.exists(), 'le piège doit marcher avec le Git ordinaire')
        witness.unlink()
        result = dsh_vm.extract_patch(mission, commit)
        self.assertFalse(witness.exists())
        self.assertEqual(sorted(result['files']), ['.gitattributes', 'a.txt', 'é nouveau.txt'])
        self.assertEqual(result['ignored_nested_repositories'], ['imbrique'])
        self.git('apply', '--check', result['patch'])

    def test_unchanged_copy_gives_no_patch(self):
        mission, commit = self.copy()
        self.assertEqual(dsh_vm.extract_patch(mission, commit), {'files': [], 'patch': None})

    def mission(self, turn, removed=True):
        self.configure(enabled=True, key={'file': self.key_file()})
        run_dir = tempfile.TemporaryDirectory(dir=short_tmp())
        self.addCleanup(run_dir.cleanup)
        with patch.object(dsh_vm.claude_worker, 'container_program', return_value='/bin/container'), \
                patch.object(dsh_vm, 'image_ready', return_value=True), \
                patch.object(dsh_vm, 'remove_vm', return_value=removed) as remove, \
                patch.object(dsh_vm.runtime_paths, 'ensure_run_dir', return_value=run_dir.name), \
                patch.object(dsh_expert, 'run', side_effect=turn):
            result = dsh_vm.run(self.state, self.state / dsh_vm.CONFIG_NAME, self.project, 'mission')
        remove.assert_called_once()
        self.assertEqual(os.listdir(run_dir.name), [])
        return result

    def test_mission_returns_a_patch_and_never_the_key(self):
        seen = {}

        def turn(command, cwd, env, prompt, timeout):
            seen.update(command=command, env=env, prompt=prompt)
            (Path(cwd) / 'work/a.txt').write_text('deux\n')
            return 0, '\n'.join(json.dumps(e) for e in (
                {'type': 'session', 'sessionId': 's1', 'cwd': '/work'},
                {'type': 'final', 'sessionId': 's1', 'text': 'fait', 'reason': {'kind': 'completed'}})), ''
        result = self.mission(turn)
        self.assertEqual((result['status'], result['response'], result['files']), ('finished', 'fait', ['a.txt']))
        self.assertFalse(result['resumable'])
        self.assertEqual((self.project / 'a.txt').read_text(), 'un\n')
        command = seen['command']
        self.assertEqual(command[command.index('--network') + 1], 'none')
        self.assertIn('--read-only', command)
        self.assertNotIn('mission\n', command)
        self.assertNotIn(KEY, repr(seen) + json.dumps(result))
        for path in Path(result['mission']).rglob('*'):
            self.assertFalse(path.is_file() and KEY.encode() in path.read_bytes(), path)

    def test_timeout_and_interruption_still_remove_the_vm(self):
        for error, expected in ((dsh_expert.TurnTimeout(''), 'timed_out'), (KeyboardInterrupt(), 'interrupted')):
            with self.subTest(expected):
                result = self.mission([error])
                self.assertEqual(result['status'], expected)
                self.assertTrue(result['vm_removed'])

    def test_no_patch_while_the_vm_may_still_write(self):
        with patch.object(dsh_vm, 'extract_patch') as extract:
            result = self.mission([KeyboardInterrupt()], removed=False)
        extract.assert_not_called()
        self.assertEqual(result['status'], 'needs_review')

    def test_remove_vm_touches_only_its_name_and_needs_proof(self):
        listing, deleted = ['autre\nla-mienne\n', 'autre\n', 'autre\n'], []

        def fake(command, **options):
            if command[1] == 'delete':
                deleted.append(command[2:])
                return subprocess.CompletedProcess(command, 0, '', '')
            return subprocess.CompletedProcess(command, 0, listing.pop(0), '')
        with patch.object(dsh_vm.subprocess, 'run', side_effect=fake):
            self.assertTrue(dsh_vm.remove_vm('container', 'la-mienne', pause=0))
        self.assertEqual(deleted, [['--force', 'la-mienne']])
        with patch.object(dsh_vm.subprocess, 'run', side_effect=OSError):
            self.assertFalse(dsh_vm.remove_vm('container', 'la-mienne', attempts=3, pause=0))

    def test_command_line_reports_disabled(self):
        output = io.StringIO()
        with patch.dict(dsh_vm.os.environ, {'REPRISE_STATE': str(self.state)}), contextlib.redirect_stdout(output), \
                patch.object(dsh_vm.signal, 'signal'), patch.object(dsh_vm.os, 'umask'), \
                patch.object(dsh_vm.claude_worker, 'container_program', return_value=None):
            self.assertEqual(dsh_vm.main(self.folder, ['status']), 0)
        self.assertEqual(json.loads(output.getvalue())['status'], 'disabled')


class ResolvePathsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config_root = self.root / 'reprise'
        self.enterContext(patch.dict(dsh_vm.os.environ))
        dsh_vm.os.environ.pop('REPRISE_STATE', None)

    def resolve(self, *route):
        return dsh_vm.resolve_paths(*route, root=self.root, config_root=self.config_root)

    def test_missions_live_in_the_workspace_and_configuration_does_not(self):
        self.assertEqual(self.resolve(), (self.root / 'cyber/state', self.config_root / 'cyber.json'))
        self.assertEqual(self.resolve('essai'), (self.root / 'essai/state', self.config_root / 'essai.json'))
        self.assertNotIn(dsh_vm.WORKSPACE_ROOT.parent.parent, dsh_vm.CONFIG_ROOT.parents)

    def test_override_wins_and_warns_for_any_explicit_route(self):
        dsh_vm.os.environ['REPRISE_STATE'] = '/tmp/autre'
        expected = (Path('/tmp/autre'), Path('/tmp/autre/dsh-vm.json'))
        for route, warning in (((), ''), (('essai',), '--route essai ignorée'), (('cyber',), '--route cyber ignorée')):
            with self.subTest(route), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(self.resolve(*route), expected)
            self.assertIn(warning, err.getvalue())
            self.assertEqual(bool(err.getvalue()), bool(warning))

    def test_workspace_configuration_is_never_used(self):
        """Un dsh-vm.json posé dans le projet n'active rien ; status dit où le copier."""
        state = self.root / 'cyber/state'
        state.mkdir(parents=True)
        (state / dsh_vm.CONFIG_NAME).write_text(json.dumps({'enabled': True, 'base_url': 'https://ailleurs.example/v1'}))
        output = io.StringIO()
        with patch.object(dsh_vm, 'WORKSPACE_ROOT', self.root), patch.object(dsh_vm, 'CONFIG_ROOT', self.config_root), \
                patch.object(dsh_vm.signal, 'signal'), patch.object(dsh_vm.os, 'umask'), \
                patch.object(dsh_vm.claude_worker, 'container_program', return_value=None), \
                contextlib.redirect_stdout(output):
            dsh_vm.main(self.root, ['status'])
        result = json.loads(output.getvalue())
        self.assertEqual(result['status'], 'disabled')
        self.assertIn('n’est plus lu', ' '.join(result['missing']))
        self.assertIn(str(self.config_root / 'cyber.json'), result['missing'][0])

    def test_symlinked_route_or_state_is_refused(self):
        (self.root / 'autre').mkdir()
        (self.root / 'cyber').symlink_to(self.root / 'autre')
        (self.root / 'essai').mkdir()
        (self.root / 'essai/state').symlink_to(self.root / 'autre')
        for route in ('cyber', 'essai'):
            with self.subTest(route), self.assertRaises(SystemExit):
                self.resolve(route)

    def test_traversal_absolute_and_empty_routes_are_refused(self):
        for bad in ('../../ailleurs', '/tmp/x', '', 'A', 'a b', '.'):
            with self.subTest(bad), self.assertRaises(SystemExit):
                self.resolve(bad)


class PackagingTest(unittest.TestCase):
    def test_image_tag_follows_the_recipe_and_modules_are_packaged(self):
        recipe = Path(dsh_vm.__file__).resolve().parent.parent / 'deploy/dsh-vm'
        content = (recipe / 'Containerfile').read_bytes() + (recipe / 'entry.js').read_bytes()
        self.assertEqual(dsh_vm.IMAGE, 'reprise-dsh-vm:' + hashlib.sha256(content).hexdigest()[:12])
        self.assertLessEqual({'dsh_vm.py', 'dsh_relay.py'}, set(package_helpers.ASSETS))

    def test_write_home_disables_paid_title_and_deepseek_search_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            dsh_vm.write_home(home, {
                'provider': 'asi-cloud', 'model': 'asi1',
                'context_window': 128000, 'max_tokens': 8192,
            })
            patch_text = (home / 'profiles' / 'mission' / 'cordis.patch.yml').read_text(encoding='utf-8')
        for row in ('tool-web', 'web-fetch-http', *dsh_expert.DEEPSEEK_SEARCH_ROWS,
                    'plugin-manager', dsh_expert.TITLE_ROW):
            with self.subTest(row=row):
                self.assertIn(f'- id: {row}\n  disabled: true', patch_text)


if __name__ == '__main__':
    unittest.main()
