"""Agent joint par SSH (#770) : fiches, commande, relais, erreurs et container, sans réseau."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dsh_jobs
import dsh_vm
import remote_agent
from expert_mcp import Bridge
from support_tmp import short_tmp

DSH_OK = '\n'.join(json.dumps(event) for event in (
    {'type': 'session', 'sessionId': 's-1', 'cwd': '/tmp/x'},
    {'type': 'final', 'sessionId': 's-1', 'reason': {'kind': 'completed'}, 'text': 'OK'}))


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=short_tmp())
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.root, self.state, sheets = (self.folder / name for name in ('p', 's', 'f'))
        for path in (self.root, self.state, sheets):
            path.mkdir(mode=0o700)
        self.seen = self.folder / 'seen'
        self.seen.mkdir()
        for target, value in (('CONFIG_ROOT', sheets), ('SSH', str(self.folder / 'ssh'))):
            patcher = patch.object(remote_agent, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.ssh(DSH_OK)

    def ssh(self, stdout='', stderr='', code=0):
        """Faux ssh : garde ses arguments et son entrée, puis rend la réponse voulue."""
        (self.seen / 'out').write_text(stdout)
        (self.seen / 'err').write_text(stderr)
        program = self.folder / 'ssh'
        program.write_text('#!/bin/sh\nprintf "%%s\\n" "$@" > %s/args\ncat > %s/stdin\ncat %s/out\ncat %s/err >&2\nexit %d\n'
                           % (*[self.seen] * 4, code))
        program.chmod(0o700)

    def sheet(self, name='box', **fields):
        path = remote_agent.sheet_path(name)
        path.write_text(json.dumps({'host': 'machine.invalid', 'user': 'agent'} | fields))
        path.chmod(0o600)
        return path

    def review(self, name='box', question='Bonjour', **options):
        return remote_agent.review(name, self.root, question, state=self.state, **options)

    def args(self):
        return (self.seen / 'args').read_text().splitlines()


class RemoteAgentTest(Base):
    def test_question_goes_to_stdin_and_command_comes_from_the_sheet(self):
        self.sheet(command='mon-agent -', output='text', billing='included', port=2222)
        self.ssh('Réponse\n')
        (self.root / 'a.txt').write_text('contenu joint')
        result = self.review(question='Secret $(rm -rf /)', paths=['a.txt'])
        self.assertEqual((result['status'], result['response'], result['billing_class']), ('finished', 'Réponse', 'included'))
        args = self.args()
        self.assertEqual(args[-3:], ['--', 'machine.invalid', 'mon-agent -'])
        self.assertNotIn('Secret', '\n'.join(args))
        for expected in ('StrictHostKeyChecking=yes', 'IdentityAgent=none', 'BatchMode=yes', '2222', '/dev/null'):
            self.assertIn(expected, args)
        self.assertNotIn('-R', args)
        sent = (self.seen / 'stdin').read_text()
        self.assertIn('Secret $(rm -rf /)', sent)
        self.assertIn('contenu joint', sent)

    def test_default_sheet_reads_dsh_events(self):
        self.sheet()
        result = self.review()
        self.assertEqual((result['status'], result['response'], result['resumable'], result['billing_class']),
                         ('finished', 'OK', False, 'unknown'))

    def test_connection_failures_say_what_to_fix(self):
        self.sheet(output='text')
        for stderr, status, word in (('Host key verification failed.', 'blocked_auth', 'hôte'),
                                     ('agent@x: Permission denied (publickey).', 'blocked_auth', 'Clé SSH'),
                                     ('Error: remote port forwarding failed for listen port 8900', 'engine_unavailable', '8900'),
                                     ('ssh: connect to host x port 22: Connection refused', 'engine_unavailable', 'injoignable')):
            with self.subTest(stderr):
                self.ssh('', stderr, 255)
                result = self.review()
                self.assertEqual(result['status'], status)
                self.assertIn(word, result['reason'])
        self.ssh('', 'agent: not found', 127)
        self.assertEqual(self.review()['status'], 'failed')
        self.ssh('  \n')
        self.assertEqual(self.review()['status'], 'needs_review')

    def test_timeout_is_not_retried(self):
        self.sheet(output='text')
        (self.folder / 'ssh').write_text('#!/bin/sh\nsleep 30\n')
        self.assertEqual(self.review(timeout=.3)['status'], 'timed_out')

    def test_relay_reaches_the_machine_and_keeps_the_key(self):
        self.sheet(relay={})
        with patch.object(dsh_vm, 'read_key', return_value='cle-factice'), \
                patch.object(remote_agent.runtime_paths, 'ensure_run_dir', return_value=self.folder):
            result = self.review()
        self.assertEqual((result['status'], result['billing_class']), ('finished', 'free'))
        args = self.args()
        self.assertRegex(args[args.index('-R') + 1], r'^127\.0\.0\.1:8900:/.*r\.sock$')
        self.assertNotIn('cle-factice', '\n'.join(args) + (self.seen / 'stdin').read_text() + json.dumps(result))
        self.assertEqual(list(self.folder.glob('ra-*')), [])

    def test_invalid_sheets_are_refused_before_ssh(self):
        for fields in ({'host': '-oProxyCommand=x'}, {'user': 'a b'}, {'port': 0}, {'command': ' '}, {'output': 'xml'},
                       {'billing': 'gratuit'}, {'inconnu': 1}, {'relay': {'base_url': 'http://x'}}, {'identity_file': 'rel'}):
            with self.subTest(fields):
                self.sheet(**fields)
                self.assertEqual(self.review()['status'], 'engine_unavailable')
        self.sheet().chmod(0o666)
        self.assertIn('chmod 600', self.review()['reason'])
        self.assertFalse((self.seen / 'args').exists())
        self.assertFalse(remote_agent.status()['machines'][0]['valid'])

    def test_choose_names_the_machines(self):
        with self.assertRaisesRegex(ValueError, 'Aucune machine'):
            remote_agent.choose()
        self.sheet('a')
        self.assertEqual(remote_agent.choose(), 'a')
        self.sheet('b')
        for name in (None, 'c'):
            with self.assertRaisesRegex(ValueError, 'a, b'):
                remote_agent.choose(name)
        with self.assertRaises(ValueError):
            remote_agent.choose('../a')

    def test_bridge_serves_a_named_machine_and_never_elects_it(self):
        bridge = Bridge(self.root, {}, self.state)
        self.addCleanup(bridge.close)
        ask = {'question': 'Bonjour', 'kind': 'chat', 'backend': 'remote-ssh'}
        self.assertEqual(bridge.call('reprise_delegate', ask | {'request_key': 'k0'})['status'], 'engine_unavailable')
        self.sheet()
        result = bridge.call('reprise_delegate', ask | {'request_key': 'k1'})
        self.assertEqual((result['status'], result['machine'], result['response']), ('finished', 'box', 'OK'))
        self.assertEqual(bridge.call('reprise_delegate', ask | {'request_key': 'k2', 'question': 'Encore',
                                                              'machine': 'box'})['status'], 'finished')
        for wrong in ({'machine': 'autre'}, {'machine': 'box', 'backend': 'codex'}):
            with self.assertRaises(ValueError):
                bridge.call('reprise_delegate', ask | wrong | {'request_key': 'k3'})
        listed = {row['id']: row for row in bridge.call('reprise_backends', {})['backends']}
        self.assertEqual((listed['remote-ssh']['configured'], listed['remote-ssh']['machines']), (True, ['box']))
        import expert_router
        self.assertNotIn('remote-ssh', expert_router._configured_backends(bridge))
        self.assertIn('remote-ssh', expert_router.NEVER_AUTO_BACKENDS)


    def test_substituted_machine_is_said(self):
        bridge = Bridge(self.root, {}, self.state)
        self.addCleanup(bridge.close)
        self.sheet()
        self.ssh('', 'ssh: connect to host x port 22: No route to host', 255)
        with patch('expert_router.substitute_for_target', return_value='claude-code'), \
                patch.object(bridge, '_acquire_slot', return_value='s'), patch.object(bridge, '_release_slot'):
            call = bridge._call
            with patch.object(bridge, '_call', side_effect=lambda name, args, **options: (
                    {'status': 'finished', 'response': 'autre'} if args['backend'] == 'claude-code'
                    else call(name, args, **options))):
                result = bridge.call('reprise_delegate', {'question': 'Bonjour', 'kind': 'chat', 'backend': 'remote-ssh',
                                                          'request_key': 'k'})
        self.assertEqual((result['requested_route'], result['served_route']), ('remote-ssh', 'claude-code'))
        self.assertIn('injoignable', result['substitution_warning'])

    def test_detached_turn_uses_the_same_sheet(self):
        self.sheet()
        result = dsh_jobs.run_turn(None, {'backend': 'remote-ssh', 'root': str(self.root), 'question': 'Bonjour',
                                         'thread_id': None, 'program': 'ssh', 'route': {'machine': 'box'},
                                         'state': str(self.state), 'paths': None, 'timeout': 20, 'expert_scope': 's'})
        self.assertEqual((result['status'], result['response']), ('finished', 'OK'))


class ContainerTest(Base):
    """Faux outil `container` : garde ses appels ; un dossier tient lieu de liste."""

    def setUp(self):
        super().setUp()
        self.boxes = self.folder / 'boxes'
        self.boxes.mkdir()
        program = self.folder / 'container'
        program.write_text('''#!/bin/sh
echo "$*" >> %(seen)s/calls
case "$1" in
  list) ls %(boxes)s ;;
  image) exit 1 ;;
  run) touch %(boxes)s/reprise-remote-local ;;
  delete) rm -f %(boxes)s/"$3" ;;
  exec) case "$*" in *authorized_keys*) cat > %(seen)s/authorized ;; *) echo "ssh-ed25519 AAAAHOTE root@x" ;; esac ;;
esac
''' % {'seen': self.seen, 'boxes': self.boxes})
        program.chmod(0o700)
        patcher = patch.object(remote_agent, 'container_program', return_value=str(program))
        patcher.start()
        self.addCleanup(patcher.stop)

    @unittest.skipUnless(os.access('/usr/bin/ssh-keygen', os.X_OK), 'ssh-keygen absent')
    def test_container_is_created_once_then_removed(self):
        with patch.object(dsh_vm.time, 'sleep'), patch('sys.stderr'):
            self.assertTrue(remote_agent.container_up()['created'])
            sheet = remote_agent.load('local')
            self.assertEqual((sheet['host'], sheet['user'], sheet['billing']), ('reprise-remote-local', 'node', 'free'))
            self.assertEqual(Path(sheet['known_hosts']).read_text(), 'reprise-remote-local ssh-ed25519 AAAAHOTE\n')
            self.assertEqual((self.seen / 'authorized').read_text(), Path(sheet['identity_file'] + '.pub').read_text())
            calls = (self.seen / 'calls').read_text()
            self.assertNotIn('--publish', calls)
            self.assertNotIn('--ssh', calls)
            self.assertFalse(remote_agent.container_up()['created'])
            self.assertEqual((self.seen / 'calls').read_text().count('run --detach'), 1)
            self.assertEqual(remote_agent.container_remove()['status'], 'removed')
        self.assertEqual(list(remote_agent.CONFIG_ROOT.iterdir()), [])

    def test_a_sheet_written_by_the_operator_is_never_replaced(self):
        path = self.sheet('local')
        before = path.read_text()
        for action in (remote_agent.container_up, remote_agent.container_remove):
            with self.assertRaisesRegex(dsh_vm.Refused, 'autre machine'):
                action()
        self.assertEqual(path.read_text(), before)
        self.assertFalse((self.seen / 'calls').exists())

    def test_container_is_reached_without_network(self):
        # Fiche écrite avant ce changement (port publié) : elle passe aussi par l'outil container.
        for fields in ({'host': 'reprise-remote-local'}, {'host': '127.0.0.1', 'port': 50022}):
            self.sheet(container='reprise-remote-local', **fields)
            (self.boxes / 'reprise-remote-local').touch()
            self.assertEqual(self.review()['response'], 'OK')
            self.assertIn('ProxyCommand=%s exec --interactive reprise-remote-local /usr/sbin/sshd -i'
                          % (self.folder / 'container'), self.args())
            self.assertIn('StrictHostKeyChecking=yes', self.args())

    def test_missing_container_is_reported_not_created(self):
        self.sheet(container='reprise-remote-local')
        result = self.review()
        self.assertEqual(result['status'], 'engine_unavailable')
        self.assertIn('absent', result['reason'])
        self.assertFalse((self.seen / 'args').exists())


if __name__ == '__main__':
    unittest.main()
