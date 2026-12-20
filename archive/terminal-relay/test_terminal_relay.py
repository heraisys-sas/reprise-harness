"""Relais Terminal (#334) : le vrai relais zsh sur un socket temporaire, un faux fm dans son PATH.

Aucun test n'écrit dans ~/.reprise ni n'ouvre Terminal.app ; chaque relais vit dans un dossier de /tmp
(sun_path : 104 octets, trop court pour les dossiers temporaires profonds).
"""
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent  # archivé (#600) : relais, client et tests dans le même dossier
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT.parents[1] / 'reprise'))
import terminal_relay as tr  # noqa: E402

RELAY = ROOT / 'terminal-relay.zsh'
HAS_ZSH = Path('/bin/zsh').is_file()
REFUSAL = 'Private Cloud Compute is not available in this context. Please use the Terminal app.'
FAKE_FM = f'''#!{sys.executable} -I
import json, os, sys, time
d = os.environ['FAKE_DIR']
text = sys.stdin.read()
json.dump({{'argv': sys.argv[1:], 'stdin': text, 'fds': sorted(int(x) for x in os.listdir('/dev/fd'))}}, open(d + '/fm-call.json', 'w'))
if sys.argv[1] == 'quota-usage': print('PCC: 3 / 100'); sys.exit(0)
if sys.argv[1] == 'models': print('pcc ok'); sys.exit(0)
if 'SLEEP' in text: open(d + '/sleeping', 'w').write(str(os.getpid())); time.sleep(60)
if 'REFUSE' in text: print({REFUSAL!r}, file=sys.stderr); sys.exit(1)
sys.stdout.write(text)
'''


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


class RelayCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='tr', dir='/tmp')).resolve()
        self.addCleanup(subprocess.run, ['rm', '-rf', str(self.root)], check=False)
        (self.root / 'bin').mkdir()
        fm = self.root / 'bin/fm'
        fm.write_text(FAKE_FM)
        fm.chmod(0o700)
        self.sock = self.root / 'run/r.sock'
        self.receipts = self.root / 'receipts.jsonl'

    def launch(self, sock=None, wait=True, read_s='1'):
        env = {'HOME': str(self.root), 'PATH': f'{self.root}/bin:/usr/bin:/bin', 'FAKE_DIR': str(self.root),
               'TMPDIR': str(self.root), 'REPRISE_RELAY_RECEIPTS': str(self.receipts), 'REPRISE_RELAY_READ_S': read_s}
        log = open(self.root / 'relay.log', 'ab')
        self.addCleanup(log.close)
        proc = subprocess.Popen(['/bin/zsh', '-f', str(RELAY), str(sock or self.sock)], env=env,
                                stdout=log, stderr=log, stdin=subprocess.DEVNULL)
        self.addCleanup(lambda: (proc.poll() is None and proc.terminate(), proc.wait(5)))
        deadline = time.monotonic() + 10
        while wait and not tr.health(sock or self.sock)['ok']:
            self.assertIsNone(proc.poll(), (self.root / 'relay.log').read_text())
            self.assertLess(time.monotonic(), deadline, 'relais non prêt')
            time.sleep(0.05)
        return proc

    def call(self, action, **fields):
        return tr.call(action, path=self.sock, **fields)

    def fm_call(self):
        return json.loads((self.root / 'fm-call.json').read_text())

    def raw(self, line):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(10)
            tr._connect(s, self.sock, time.monotonic() + 10)  # file d'attente d'une place : réessai si occupé
            s.sendall(line)
            return json.loads(s.makefile('rb').readline())


@unittest.skipUnless(HAS_ZSH, '/bin/zsh indisponible')
class RoundTripTests(RelayCase):
    def setUp(self):
        super().setUp()
        self.proc = self.launch()

    def test_pcc_respond_round_trip_text_on_stdin_only_and_no_fd_leak(self):
        response = self.call('pcc.respond', instructions='-réponds bref', text='bonjour', schema='{"type":"object"}')
        self.assertEqual((response['status'], response['model'], response['output']), ('ok', 'pcc', 'bonjour'))
        seen = self.fm_call()
        self.assertEqual(seen['stdin'], 'bonjour')
        self.assertNotIn('bonjour', ' '.join(seen['argv']))
        self.assertIn('--model=pcc', seen['argv'])
        self.assertIn('--instructions=-réponds bref', seen['argv'])  # un seul mot : jamais pris pour une option
        schema = next(a for a in seen['argv'] if a.startswith('--schema='))[9:]
        self.assertTrue(schema.startswith(str(self.root)))
        self.assertLessEqual(max(seen['fds']), 3, 'descripteur du relais hérité par fm')  # 3 = listdir
        deadline = time.monotonic() + 5  # nettoyé juste après l'envoi de la réponse
        while Path(schema).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(Path(schema).exists(), 'dossier de travail non nettoyé')

    def test_fm_quota_and_declared_script(self):
        self.assertEqual(self.call('fm.quota')['output'], 'PCC: 3 / 100')
        self.assertIsNone(self.call('fm.quota')['model'])
        self.assertEqual(self.call('script.run', name='pcc-context')['output'], 'pcc ok')
        self.assertEqual(self.fm_call()['argv'], ['models'])

    def test_closed_action_list(self):
        for action, fields, reason in (('script.run', {'name': 'rm'}, 'undeclared_script'),
                                       ('script.run', {'name': '../pcc-context'}, 'undeclared_script'),
                                       ('shell.exec', {'text': 'ls'}, 'unknown_action'),
                                       ('pcc.respond', {'model': 'gpt'}, 'bad_model'),
                                       ('fm.quota', {'text': 'x'}, 'bad_request')):
            with self.subTest(action=action, fields=fields):
                with self.assertRaises(tr.Refused) as caught:
                    self.call(action, **fields)
                self.assertEqual(caught.exception.response['reason'], reason)
        for line in (b'not json\n', b'{"action":"fm.quota","action":"fm.quota"}\n', b'{"action":"fm.quota"} x\n',
                     b'{"action":"fm.quota","cmd":"ls"}\n', b'{"action":1}\n', b'{"action":"pcc.respond","text":"\\u0041"}\n'):
            with self.subTest(line=line):
                self.assertEqual(self.raw(line)['status'], 'refused')
        self.assertEqual(self.call('fm.quota')['status'], 'ok')  # toujours vivant

    def test_hostile_payload_is_data_never_code(self):
        canary = self.root / 'pwned'
        payload = (f'$(touch {canary}) `touch {canary}` ; touch {canary}\n&& touch {canary} | x\n'
                   'guillemets " \\ \t tab é 🙂 \x1b[31m \x01 fin\n')
        response = self.call('pcc.respond', instructions=f'$(touch {canary}); `touch {canary}`', text=payload)
        self.assertEqual(response['output'], payload.rstrip('\n'))  # fidèle, à la fin de ligne finale près
        self.assertEqual(self.fm_call()['stdin'], payload)
        response = self.call('script.run', name='pcc-context', text=payload)
        self.assertEqual(response['status'], 'ok')
        with self.assertRaises(tr.Refused):
            self.call('script.run', name=f'x;touch {canary}')
        self.assertFalse(canary.exists())

    def test_pcc_refusal_surfaces_verbatim_but_never_in_receipts(self):
        with self.assertRaises(tr.ActionFailed) as caught:
            self.call('pcc.respond', text='REFUSE secret-prompt')
        self.assertEqual(caught.exception.stderr, REFUSAL)
        receipts = self.receipts.read_text()
        self.assertNotIn('not available', receipts)
        self.assertNotIn('secret-prompt', receipts + (self.root / 'relay.log').read_text())

    def test_timeout_kills_action_and_relay_survives(self):
        start = time.monotonic()
        with self.assertRaises(tr.Timeout):
            self.call('pcc.respond', text='SLEEP', timeout=1)
        self.assertLess(time.monotonic() - start, 8)
        pid = int((self.root / 'sleeping').read_text())
        self.assertFalse(alive(pid), 'fm non tué au délai')
        self.assertEqual(self.call('fm.quota')['status'], 'ok')

    def test_client_gone_mid_call_and_partial_line_do_not_wedge_the_relay(self):
        with socket.socket(socket.AF_UNIX) as s:
            tr._connect(s, self.sock, time.monotonic() + 10)  # file d'attente d'une place : réessai si occupé
            s.sendall(b'{"action":"pcc.respond","text":"SLEEP","timeout":"1"}\n')
        with socket.socket(socket.AF_UNIX) as s:  # ligne jamais terminée : délai de lecture (1 s ici)
            tr._connect(s, self.sock, time.monotonic() + 10)  # file d'attente d'une place : réessai si occupé
            s.sendall(b'{"action":"fm.quo')
            self.assertTrue(tr.health(self.sock)['ok'])  # occupé (file d'une place) : busy, pas stopped
            self.assertEqual(self.call('fm.quota')['status'], 'ok')
        self.assertIsNone(self.proc.poll())

    def test_receipts_and_permissions(self):
        tr.health(self.sock)  # connexion nue : aucun reçu
        self.call('pcc.respond', text='contenu-privé', model='system')
        lines = [json.loads(line) for line in self.receipts.read_text().splitlines()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(set(lines[0]), {'ts', 'action', 'model', 'status', 'ms'})
        self.assertEqual((lines[0]['action'], lines[0]['model'], lines[0]['status']), ('pcc.respond', 'system', 'ok'))
        self.assertNotIn('contenu-privé', self.receipts.read_text())
        self.assertEqual(stat.S_IMODE(os.lstat(self.sock.parent).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.lstat(self.sock).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.lstat(self.receipts).st_mode), 0o600)

    def test_too_large_request_refused(self):
        # #487 : 1 Mio à lire ; un délai de 1 s donne read_timeout sous charge. Relais relancé avec un délai réaliste.
        self.proc.terminate()
        self.proc.wait(5)
        self.proc = self.launch(read_s='30')
        with self.assertRaises(tr.Refused) as caught:
            self.call('pcc.respond', text='x' * (1024 * 1024 + 10))
        self.assertEqual(caught.exception.response['reason'], 'too_large')

    def test_socket_removed_on_stop(self):
        self.proc.terminate()
        self.proc.wait(5)
        self.assertFalse(self.sock.exists())
        self.assertEqual(tr.health(self.sock)['state'], 'absent')


@unittest.skipUnless(HAS_ZSH, '/bin/zsh indisponible')
class StartupGuardTests(RelayCase):
    def refused(self):
        proc = self.launch(wait=False)
        self.assertEqual(proc.wait(10), 1)
        return (self.root / 'relay.log').read_text()

    def test_open_run_directory_is_refused_not_fixed(self):
        self.sock.parent.mkdir(mode=0o755)
        os.chmod(self.sock.parent, 0o755)
        self.assertIn('0700 requis', self.refused())
        self.assertEqual(stat.S_IMODE(os.lstat(self.sock.parent).st_mode), 0o755)

    def test_orphan_socket_replaced_only_after_proof(self):
        self.sock.parent.mkdir(mode=0o700)
        stale = socket.socket(socket.AF_UNIX)
        stale.bind(str(self.sock))
        stale.close()  # fichier présent, plus d'écouteur
        self.assertEqual(tr.health(self.sock)['state'], 'stopped')
        self.launch()
        self.assertEqual(self.call('fm.quota')['status'], 'ok')

    def test_live_foreign_socket_and_regular_file_left_intact(self):
        self.sock.parent.mkdir(mode=0o700)
        live = socket.socket(socket.AF_UNIX)
        live.bind(str(self.sock))
        live.listen()
        self.addCleanup(live.close)
        self.assertIn('répond déjà', self.refused())
        self.assertTrue(tr.health(self.sock)['ok'])
        live.close()
        self.sock.unlink()
        self.sock.write_text('pas un socket')
        self.assertIn('sans être un socket', self.refused())
        self.assertEqual(self.sock.read_text(), 'pas un socket')

    def test_second_relay_refused_by_lock(self):
        self.launch()
        self.assertIn('tient', self.refused())
        self.assertEqual(self.call('fm.quota')['status'], 'ok')


class ClientTests(RelayCase):
    def test_unavailable_and_health_states(self):
        self.assertEqual(tr.health(self.sock)['state'], 'absent')
        with self.assertRaises(tr.Unavailable):
            self.call('fm.quota')

    @unittest.skipUnless(HAS_ZSH, '/bin/zsh indisponible')
    def test_respond_uses_relay_for_pcc_and_local_fm_otherwise(self):
        self.launch()
        self.assertEqual(tr.respond('i', 'via-relais', model='pcc', path=self.sock), 'via-relais')
        self.assertIn('--model=pcc', self.fm_call()['argv'])
        with mock.patch.object(tr, 'FM', str(self.root / 'bin/fm')), mock.patch.dict(os.environ, {'FAKE_DIR': str(self.root)}):
            self.assertEqual(tr.respond('i', 'local', model='system', path=self.sock), 'local')
            self.assertIn('--model=system', self.fm_call()['argv'])

    @unittest.skipUnless(HAS_ZSH, '/bin/zsh indisponible')
    def test_start_writes_command_and_opens_terminal_only_when_needed(self):
        opened = []
        command = self.root / 'support/terminal-relay.command'
        result = tr.start(self.sock, command, run=lambda argv, check: opened.append(argv))
        self.assertTrue(result['started'])
        self.assertEqual(opened, [['/usr/bin/open', '-a', 'Terminal', str(command)]])
        self.assertEqual(stat.S_IMODE(command.stat().st_mode), 0o700)
        self.assertIn(str(RELAY), command.read_text())
        self.launch()
        self.assertFalse(tr.start(self.sock, command, run=lambda *a, **k: self.fail('open relancé'))['started'])

    @unittest.skipUnless(HAS_ZSH, '/bin/zsh indisponible')
    def test_cli_call_and_status(self):
        self.launch()
        run = lambda *args, data=None: subprocess.run([sys.executable, str(ROOT / 'terminal_relay.py'), '--socket', str(self.sock), *args],
                                                     input=data, capture_output=True, text=True, timeout=30)
        self.assertEqual(run('status').returncode, 0)
        out = run('call', 'pcc.respond', '--model', 'system', data='cli')
        self.assertEqual((out.returncode, json.loads(out.stdout)['output']), (0, 'cli'))
        self.assertEqual(run('call', 'script.run', '--name', 'nope').returncode, 2)


if __name__ == '__main__':
    unittest.main()
