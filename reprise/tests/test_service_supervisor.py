"""Supervision des services locaux (#338) : faux services injectés, aucune action réelle.

Aucun test ne démarre le vrai serveur checkpoint ni le vrai relais ; le Popen n'est
vérifié que par mock. La persistance utilise un sqlite mémoire avec le schéma scheduler.
"""
import contextlib
import importlib.machinery
import importlib.util
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import re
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

    def test_read_state_unwraps_legacy_envelope(self):
        db = make_db()
        scheduler.put(db, 'service_supervisor', {
            'enabled': True,
            'services': {'fake': {'relaunches': 2, 'backoff_until': 9999.0}},
            'checked_at': 100.0,
        })
        events = []
        report = supervisor.supervise(db, now=500.0, services=[fake_service(ok=False, events=events)])
        self.assertEqual(events, [('health', 'fake')])
        self.assertEqual(report['services']['fake']['relaunches'], 2)
        self.assertEqual(report['services']['fake']['backoff_until'], 9999.0)

    def test_tick_preserves_backoff_until_and_relaunches(self):
        loader = importlib.machinery.SourceFileLoader('reprise_cli_338', str(ROOT / 'reprise'))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        reprise_cli = importlib.util.module_from_spec(spec)
        loader.exec_module(reprise_cli)

        import claude_quota
        import delegation_resume
        import private_search
        import reprise_health

        state = {'ok': False, 'start_ok': True, 'now': 1000.0}
        events = []
        fake = {
            'name': 'fake',
            'health': lambda: (events.append(('health', state['now'])),
                               {'ok': state['ok'], 'state': 'running' if state['ok'] else 'stopped'})[1],
            'start': lambda: (events.append(('start', state['now'])),
                              {'ok': state['start_ok'], 'reason': None if state['start_ok'] else 'boom'})[1],
        }

        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(reprise_cli, 'STATE', Path(folder)), \
                mock.patch.object(supervisor, 'SERVICES', (fake,)):
            db_path = Path(folder) / 'tasks.sqlite'

            def read_meta(key):
                with contextlib.closing(sqlite3.connect(db_path)) as conn:
                    return scheduler.get(conn, key)

            def run_tick(now_ts):
                state['now'] = now_ts
                with mock.patch.object(reprise_cli, 'codex_executable', return_value=None), \
                        mock.patch.object(reprise_cli, 'run_due'), \
                        mock.patch.object(scheduler, 'refresh_external'), \
                        mock.patch.object(claude_quota, 'run_native', return_value={'status': 'observed'}), \
                        mock.patch.object(claude_quota, 'refresh_from_banner'), \
                        mock.patch.object(claude_quota, 'quota_summary', return_value={'status': 'ok'}), \
                        mock.patch.object(claude_quota, 'admit_queue_continuation', return_value={'status': 'none'}), \
                        mock.patch.object(delegation_resume, 'run_due', return_value={'status': 'finished'}), \
                        mock.patch.object(private_search, 'cleanup'), \
                        mock.patch.object(reprise_health, 'watch'), \
                        mock.patch.object(supervisor.time, 'time', side_effect=lambda: state['now']), \
                        mock.patch.object(sys, 'argv', ['reprise', 'tick']):
                    reprise_cli.main()

            # Tick 1 : service arrêté -> démarrage réussi (relaunches=1)
            run_tick(1000.0)
            persisted = read_meta('service_supervisor')
            self.assertEqual(persisted['fake']['relaunches'], 1)
            self.assertEqual(persisted['fake']['backoff_until'], 0)
            last = read_meta('service_supervisor_last')
            self.assertEqual(last['services']['fake']['relaunches'], 1)

            # Tick 2 : échec de relance -> backoff_until posé et relaunches=1 conservé
            state['start_ok'] = False
            run_tick(1010.0)
            expected_backoff = 1010.0 + supervisor.BACKOFF
            persisted = read_meta('service_supervisor')
            self.assertEqual(persisted['fake']['relaunches'], 1)
            self.assertEqual(persisted['fake']['backoff_until'], expected_backoff)

            # Tick 3 : dans la fenêtre de backoff -> pas d'appel start(), état conservé
            run_tick(1020.0)
            persisted = read_meta('service_supervisor')
            self.assertEqual(persisted['fake']['relaunches'], 1)
            self.assertEqual(persisted['fake']['backoff_until'], expected_backoff)
            self.assertEqual([e for e in events if e[0] == 'start'],
                             [('start', 1000.0), ('start', 1010.0)])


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
                             '--assistant-facts', 'auto',   # lot 4 : faits côté assistant
                             '--turn-rank', 'system',       # #385 : classement local des tours
                             '--prefilter', 'hybrid', '--fact-ranker', 'density_quartiles',
                             '--instant-prefilter', '--fallback-facts',
                             '--model-profile', 'asi1'):    # #405–#407/#452 (décision opérateur 13/12)
                self.assertIn(expected, cmd)
            self.assertNotIn('--local-narrow', cmd)
            # La ligne de commande du superviseur est acceptée par le parseur du serveur.
            import checkpoint_completions as cc
            server_args = cmd[cmd.index(str(Path(cmd[4]))) + 1:]   # après le chemin du script
            with mock.patch.object(cc, 'CheckpointServer') as fake_server:
                fake_server.return_value.server_address = ('127.0.0.1', 8778)
                fake_server.return_value.serve_forever.side_effect = KeyboardInterrupt
                with mock.patch('sys.stdout'):
                    # --facts-cache none : ne pas réorienter le cache global de faits vers l'état réel.
                    self.assertEqual(cc.main(server_args + ['--facts-cache', 'none']), 0)
            options = fake_server.call_args.kwargs['build_options']
            self.assertEqual(options['prefilter'], 'hybrid')
            self.assertTrue(options['fallback_facts'])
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

    def test_supervise_start_false_skips_scheduler_put_and_main_closes_db(self):
        db = make_db()
        try:
            with mock.patch.object(scheduler, 'put') as put_mock:
                supervisor.supervise(
                    db, now=1000.0, start=False,
                    services=[fake_service(ok=False)],
                )
            put_mock.assert_not_called()
        finally:
            db.close()

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'tasks.sqlite').touch()
            fake_db = mock.Mock()
            with mock.patch.dict('os.environ', {'REPRISE_STATE': tmp}), \
                    mock.patch.object(sqlite3, 'connect', return_value=fake_db), \
                    mock.patch.object(supervisor, 'supervise', side_effect=RuntimeError('boom')):
                with self.assertRaises(RuntimeError):
                    supervisor.main(['status'])
            fake_db.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()


class TickTestsNeverStartRealServicesTests(unittest.TestCase):
    """#423 : un test qui lance `reprise tick` doit neutraliser SERVICES, sinon il ouvre
    Terminal (relais) et sonde ou lance checkpoint-completions sur le port réel 8778."""

    def test_every_tick_test_module_patches_services(self):
        tests_dir = Path(__file__).parent
        offenders = []
        for path in sorted(tests_dir.glob('test_*.py')):
            text = path.read_text(encoding='utf-8')
            if re.search(r"'reprise',\s*'tick'\]", text) and "'SERVICES'" not in text:
                offenders.append(path.name)
        self.assertEqual(offenders, [], 'tick sans garde des services réels : ' + ', '.join(offenders))
