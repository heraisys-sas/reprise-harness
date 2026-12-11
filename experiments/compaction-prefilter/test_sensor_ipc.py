"""Tests unitaires de la frontière IPC capteurs (#408)."""
import os
from pathlib import Path
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest

HERE = Path(__file__).resolve().parent
REPRISE_DIR = HERE.parents[1] / 'reprise'
for p in (str(HERE), str(REPRISE_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import handoff_prefilter as pf  # noqa: E402
import sensor_ipc as ipc  # noqa: E402


class FakeBackend:
    def __init__(self, delay_s=0.0, fail=False):
        self.delay_s = delay_s
        self.fail = fail
        self.seen_texts = []

    def embed(self, texts):
        self.seen_texts.append(list(texts))
        if self.delay_s:
            time.sleep(self.delay_s)
        if self.fail:
            raise RuntimeError('simulated_xpc_4099')
        return [[float(len(t)), 1.0] for t in texts], {'model': 'fake'}


class SensorIpcTests(unittest.TestCase):
    def setUp(self):
        # Unix sun_path limit is 104 bytes on macOS; /tmp keeps socket paths short.
        self.tmp = tempfile.TemporaryDirectory(dir='/tmp', prefix='rep_ipc_')
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = Path(self.tmp.name) / 'run'
        self.sock_path = self.run_dir / 'sensor.sock'

    def test_permissions_roundtrip_and_secret_redaction_before_ipc(self):
        backend = FakeBackend()
        secret = 'token ghp_0123456789abcdef0123456789abcdef0123 et sk-ant-abcdefghijklmnopqrstuvwx'
        with ipc.SensorServer(self.sock_path, backend):
            dir_mode = stat.S_IMODE(os.lstat(self.run_dir).st_mode)
            sock_mode = stat.S_IMODE(os.lstat(self.sock_path).st_mode)
            self.assertEqual(dir_mode, 0o700)
            self.assertEqual(sock_mode, 0o600)

            client = ipc.SensorClient(self.sock_path, timeout_s=1.0)
            self.assertTrue(client.ping()['ok'])
            res = client.embed([secret, 'texte normal'])
            self.assertTrue(res['ok'])
            self.assertEqual(res['sensor_status'], 'ok')
            self.assertEqual(len(res['embeddings']), 2)
            self.assertEqual(len(backend.seen_texts), 1)
            sent_first = backend.seen_texts[0][0]
            self.assertNotIn('ghp_0123456789', sent_first)
            self.assertNotIn('sk-ant-abcdef', sent_first)
            self.assertIn('[REDACTED]', sent_first)

    def test_fail_open_on_missing_socket_timeout_backend_error_and_garbage(self):
        # 1. Socket absente → fallback_core immédiat
        missing = ipc.SensorClient(self.run_dir / 'absent.sock', timeout_s=0.3).embed(['bonjour'])
        self.assertFalse(missing['ok'])
        self.assertEqual(missing['sensor_status'], 'fallback_core')
        self.assertIsNone(missing['embeddings'])

        # 2. Lot dépassant MAX_BATCH → fallback_core sans appel réseau
        over = ipc.SensorClient(self.sock_path, max_batch=2).embed(['a', 'b', 'c'])
        self.assertFalse(over['ok'])
        self.assertEqual(over['sensor_status'], 'fallback_core')
        self.assertEqual(over['reason'], 'batch_limit_exceeded')

        # 3. Erreur backend (ex. XPC 4099) → fallback_core
        with ipc.SensorServer(self.sock_path, FakeBackend(fail=True)):
            err_res = ipc.SensorClient(self.sock_path, timeout_s=1.0).embed(['bonjour'])
            self.assertFalse(err_res['ok'])
            self.assertEqual(err_res['sensor_status'], 'fallback_core')
            self.assertIn('simulated_xpc_4099', err_res['reason'])

        # 4. Timeout serveur lent → fallback_core sans exception
        with ipc.SensorServer(self.sock_path, FakeBackend(delay_s=0.5)):
            to_res = ipc.SensorClient(self.sock_path, timeout_s=0.05).embed(['bonjour'])
            self.assertFalse(to_res['ok'])
            self.assertEqual(to_res['sensor_status'], 'fallback_core')
            self.assertEqual(to_res['reason'], 'timeout')

        # 5. JSON invalide émis sur la socket → fallback_core
        self.run_dir.mkdir(parents=True, exist_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(self.sock_path))
        srv.listen(1)

        def accept_garbage():
            conn, _ = srv.accept()
            conn.recv(4096)
            conn.sendall(b'not-json\n')
            conn.close()
            srv.close()

        th = threading.Thread(target=accept_garbage, daemon=True)
        th.start()
        bad_json = ipc.SensorClient(self.sock_path, timeout_s=1.0).embed(['bonjour'])
        th.join(timeout=1.0)
        self.assertFalse(bad_json['ok'])
        self.assertEqual(bad_json['sensor_status'], 'fallback_core')
        self.assertEqual(bad_json['reason'], 'invalid_json')

    def test_fail_open_preserves_prefilter_baseline_when_sensor_down(self):
        cands = [
            {'id': '1', 'seq': 1, 'role': 'assistant', 'text': 'Je regarde le dossier voisin.'},
            {'id': '2', 'seq': 2, 'role': 'assistant', 'text': 'Blocage actif HTTP 429 quota_blocked sur api.'},
            {'id': '3', 'seq': 3, 'role': 'assistant', 'text': 'Question : doit-on garder le mode strict ?'},
        ]
        sensor = ipc.SensorClient(self.run_dir / 'down.sock', timeout_s=0.2)
        probe = sensor.embed([c['text'] for c in cands])
        self.assertEqual(probe['sensor_status'], 'fallback_core')
        baseline = pf.select_candidates(cands, budget_tokens=40)
        self.assertGreaterEqual(len(baseline['retained']), 1)
        retained_ids = {r['id'] for r in baseline['retained']}
        self.assertIn('2', retained_ids)

    def test_fail_open_handles_surrogates_invalid_timeout_and_non_finite_vectors(self):
        # 1. Timeout négatif -> invalid_timeout sans exception
        with ipc.SensorServer(self.sock_path, FakeBackend()):
            neg = ipc.SensorClient(self.sock_path, timeout_s=-1.0).embed(['bonjour'])
            self.assertFalse(neg['ok'])
            self.assertEqual(neg['sensor_status'], 'fallback_core')
            self.assertEqual(neg['reason'], 'invalid_timeout')

            # 2. Surrogate UTF-16 isolé -> encodé proprement avec remplacement, jamais UnicodeEncodeError
            surr = ipc.SensorClient(self.sock_path, timeout_s=1.0).embed(['log \ud800 coupe'])
            self.assertTrue(surr['ok'])
            self.assertEqual(surr['sensor_status'], 'ok')

        # 3. Vecteur NaN renvoyé par un backend défaillant -> rejeté en fallback_core
        class BadVecBackend:
            def embed(self, texts):
                return [[float('nan'), 1.0] for _ in texts], {}

        with ipc.SensorServer(self.sock_path, BadVecBackend()):
            nan_res = ipc.SensorClient(self.sock_path, timeout_s=1.0).embed(['bonjour'])
            self.assertFalse(nan_res['ok'])
            self.assertEqual(nan_res['sensor_status'], 'fallback_core')
            self.assertEqual(nan_res['reason'], 'invalid_embedding_vector')


if __name__ == '__main__':
    unittest.main()
