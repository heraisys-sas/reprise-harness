"""Supervision des services locaux (#338) : faux services injectés, aucune action réelle.

Aucun test ne démarre le vrai serveur checkpoint ni le vrai relais ; le Popen n'est
vérifié que par mock. La persistance utilise un sqlite mémoire avec le schéma scheduler.
"""
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import service_supervisor as supervisor  # noqa: E402
import scheduler  # noqa: E402


def make_db():
    db = sqlite3.connect(':memory:')
    scheduler.setup(db)
    return db


def fake_service(name='fake', ok=True, start_ok=True, events=None):
    """Service de test : health() et start() enregistrent leurs appels dans events."""
    events = events if events is not None else []
    state = 'running' if ok else 'stopped'
    health = lambda: (events.append(('health', name)),  # noqa: E731
                      {'ok': ok, 'state': state})[1]
    start = lambda: (events.append(('start', name)),  # noqa: E731
                     {'ok': start_ok, 'reason': None if start_ok else 'test'})[1]
    return {'name': name, 'health': health, 'start': start}


class SuperviseTests(unittest.TestCase):
    def test_healthy_service_never_started(self):
        events = []
        report = supervisor.supervise(services=[fake_service(ok=True, events=events)])
        self.assertTrue(report['enabled'])
        self.assertEqual(report['services']['fake']['state'], 'running')
        self.assertEqual(events, [('health', 'fake')])

    def test_stopped_service_is_started_then_ok(self):
        events = []
        report = supervisor.supervise(now=100.0, services=[fake_service(ok=False, events=events)])
        self.assertEqual(report['services']['fake']['state'], 'running')
        self.assertEqual(report['services']['fake']['relaunches'], 1)
        self.assertEqual(events, [('health', 'fake'), ('start', 'fake')])

    def test_failed_start_sets_backoff_and_second_call_skips(self):
        db = make_db()
        events = []
        service = fake_service(ok=False, start_ok=False, events=events)
        first = supervisor.supervise(db, now=100.0, services=[service])
        self.assertEqual(first['services']['fake']['state'], 'stopped')
        self.assertIn('test', first['services']['fake']['last_start_error'])
        self.assertGreater(first['services']['fake']['backoff_until'], 100.0)
        second = supervisor.supervise(db, now=200.0, services=[service])
        self.assertEqual(second['services']['fake']['relaunches'], 0)
        self.assertEqual([e for e in events if e[0] == 'start'], [('start', 'fake')])

    def test_backoff_expired_retries(self):
        db = make_db()
        events = []
        calls = {'n': 0}
        def start():
            events.append(('start', 'fake'))
            calls['n'] += 1
            return {'ok': calls['n'] >= 2, 'reason': None if calls['n'] >= 2 else 'test'}
        service = {'name': 'fake',
                   'health': lambda: (events.append(('health', 'fake')),
                                      {'ok': calls['n'] >= 2, 'state': 'running' if calls['n'] >= 2 else 'stopped'})[1],
                   'start': start}
        supervisor.supervise(db, now=100.0, services=[service])   # échec, backoff jusqu'à 400 s
        skipped = supervisor.supervise(db, now=200.0, services=[service])  # dans le backoff
        self.assertEqual(skipped['services']['fake']['relaunches'], 0)
        report = supervisor.supervise(db, now=500.0, services=[service])   # au-delà : nouvel essai
        self.assertEqual(report['services']['fake']['state'], 'running')
        self.assertEqual(report['services']['fake']['relaunches'], 1)
        self.assertEqual([e for e in events if e[0] == 'start'], [('start', 'fake'), ('start', 'fake')])

    def test_start_false_probes_only(self):
        events = []
        report = supervisor.supervise(now=100.0, start=False,
                                      services=[fake_service(ok=False, events=events)])
        self.assertEqual(events, [('health', 'fake')])
        self.assertEqual(report['services']['fake']['state'], 'stopped')

    def test_disabled_by_scheduler_setting(self):
        db = make_db()
        scheduler.put(db, 'service_supervisor_enabled', False)
        events = []
        report = supervisor.supervise(db, services=[fake_service(ok=False, events=events)])
        self.assertFalse(report['enabled'])
        self.assertEqual(events, [])

    def test_persistence_roundtrip(self):
        db = make_db()
        events = []
        supervisor.supervise(db, now=100.0, services=[fake_service(ok=False, events=events)])
        stored = scheduler.get(db, 'service_supervisor')
        self.assertIn('fake', stored)
        self.assertEqual(stored['fake']['relaunches'], 1)
        # un service qui reste sain conserve son compteur de relances
        supervisor.supervise(db, now=110.0, services=[fake_service(ok=True, events=[])])
        stored = scheduler.get(db, 'service_supervisor')
        self.assertEqual(stored['fake']['relaunches'], 1)

    def test_raising_health_is_indeterminate(self):
        def boom():
            raise RuntimeError('sonde cassée')
        service = {'name': 'fake', 'health': boom, 'start': lambda: {'ok': False}}
        report = supervisor.supervise(now=100.0, services=[service])
        self.assertIn('indeterminate', report['services']['fake']['state'])

    def test_default_services_registry_shape(self):
        self.assertEqual([s['name'] for s in supervisor.SERVICES],
                         ['checkpoint-completions', 'terminal-relay'])


class CheckpointStartTests(unittest.TestCase):
    def test_command_and_token_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            token = Path(tmp) / 'token'
            log_dir = Path(tmp) / 'state'
            recorded = {}
            def fake_popen(cmd, **kwargs):
                recorded['cmd'] = cmd
                recorded['kwargs'] = kwargs
                return mock.Mock()
            with mock.patch.object(supervisor.time, 'sleep'), \
                    mock.patch.object(supervisor, '_tcp_health', return_value='running'):
                result = supervisor.checkpoint_start(token_path=token, state=log_dir,
                                                     runner=fake_popen)
            self.assertTrue(result['ok'])
            cmd = recorded['cmd']
            for expected in ('-E', '-s', '-B', '--token-file', str(token),
                             '--assistant-facts', 'auto'):  # lot 4 : faits côté assistant
                self.assertIn(expected, cmd)
            self.assertIn('--port', cmd)
            self.assertTrue(token.is_file())
            mode = token.stat().st_mode & 0o777
            self.assertEqual(oct(mode), '0o600')
            self.assertTrue(log_dir.joinpath('checkpoint-completions.log').exists())

    def test_start_failure_when_connect_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(supervisor.time, 'sleep'), \
                    mock.patch.object(supervisor, '_tcp_health', return_value='stopped'):
                result = supervisor.checkpoint_start(token_path=Path(tmp) / 't',
                                                     state=Path(tmp) / 's',
                                                     runner=lambda *a, **k: mock.Mock())
            self.assertFalse(result['ok'])
            self.assertEqual(result['state'], 'stopped')

    def test_missing_server_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(Path, 'is_file', return_value=False):
                result = supervisor.checkpoint_start(token_path=Path(tmp) / 't',
                                                     state=Path(tmp) / 's')
        self.assertFalse(result['ok'])
        self.assertIn('absent', result['reason'])


if __name__ == '__main__':
    unittest.main()
