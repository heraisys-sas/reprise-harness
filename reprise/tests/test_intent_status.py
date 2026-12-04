"""#314 L2 : résumés en lecture pour les App Intents ; aucune écriture, aucun modèle, aucune délégation."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))
import intent_status


def tree(folder):
    return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(folder).rglob('*')) if p.is_file()}


class IntentStatusTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def tasks(self):
        db = sqlite3.connect(self.state / 'tasks.sqlite')
        db.execute('CREATE TABLE tasks (id TEXT PRIMARY KEY, session TEXT, cwd TEXT, prompt TEXT, due REAL, status TEXT, attempts INTEGER DEFAULT 0)')
        db.execute('CREATE TABLE run_details (task_id TEXT PRIMARY KEY, state TEXT NOT NULL, reason TEXT, started_at REAL, ended_at REAL, last_event_at REAL, exit_code INTEGER)')
        db.execute('CREATE TABLE scheduler_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        db.execute('CREATE TABLE quota_observations(id INTEGER PRIMARY KEY, route_key TEXT NOT NULL, observed_at REAL NOT NULL, data TEXT NOT NULL)')
        return db

    def test_empty_state_and_missing_tables_create_nothing(self):
        self.assertEqual(intent_status.summary(self.state)['status'], 'empty')
        self.assertEqual(intent_status.last_delegation(self.state)['status'], 'empty')
        self.assertEqual(list(self.state.iterdir()), [])
        sqlite3.connect(self.state / 'tasks.sqlite').close()  # Database without any table.
        sqlite3.connect(self.state / 'expert.sqlite').close()
        before = tree(self.state)
        result = intent_status.summary(self.state)
        self.assertEqual((result['sessions'], result['anomalies'], result['quota_used_percent']), (0, 0, None))
        self.assertIn('quotas non observés', result['dialog'])
        self.assertEqual(intent_status.last_delegation(self.state)['status'], 'empty')
        self.assertEqual(tree(self.state), before)

    def test_summary_counts_effective_status_like_the_dashboard(self):
        db = self.tasks()
        rows = [('a', 'running'), ('b', 'paused'), ('c', 'ready'), ('d', 'running')]
        db.executemany("INSERT INTO tasks VALUES (?,'s','/tmp','p',0,?,0)", rows)
        db.execute("INSERT INTO run_details(task_id,state) VALUES ('b','failed')")  # Paused stays paused.
        db.execute("INSERT INTO run_details(task_id,state) VALUES ('d','blocked_auth')")
        db.execute("INSERT INTO run_details(task_id,state) VALUES ('a','running')")
        db.execute("INSERT INTO scheduler_meta VALUES ('health_anomalies',?)",
                   (json.dumps([{'event_id': 1, 'acknowledged': False}, {'event_id': 2, 'acknowledged': True}]),))
        pools = [{'windows': [{'used_percent': 42.4, 'resets_at': None}, {'used_percent': 7, 'resets_at': None}]}]
        db.execute("INSERT INTO quota_observations VALUES (1,'r',?,?)", (1000.0, json.dumps({'pools': [{'windows': [{'used_percent': 99}]}]})))
        db.execute("INSERT INTO quota_observations VALUES (2,'r',?,?)", (1000.0, json.dumps({'pools': pools})))
        db.commit(); db.close()
        before = tree(self.state)
        result = intent_status.summary(self.state, now=1000.0 + 600)
        self.assertEqual((result['sessions'], result['active'], result['blocked'], result['anomalies']), (4, 1, 1, 1))
        self.assertEqual(result['quota_used_percent'], 42.4)  # Latest observation per route only.
        self.assertEqual(result['dialog'], '4 sessions suivies · 1 en cours · 1 bloquée · 1 anomalie · '
                                           'quota le plus entamé : 42 % (lu il y a 10 min).')
        self.assertEqual(tree(self.state), before)

    def test_last_delegation_is_bounded_and_not_acknowledged(self):
        db = sqlite3.connect(self.state / 'expert.sqlite')
        db.execute('''CREATE TABLE delegation_requests(scope TEXT, request_key TEXT, identity TEXT NOT NULL, signature TEXT NOT NULL,
            parent TEXT, root TEXT NOT NULL, depth INTEGER NOT NULL, attempt TEXT NOT NULL, state TEXT NOT NULL, result TEXT,
            acknowledged INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(scope,request_key))''')
        db.execute('CREATE TABLE delegation_turns(scope TEXT, request_key TEXT, phase TEXT, updated_at REAL, PRIMARY KEY(scope,request_key))')
        insert = "INSERT INTO delegation_requests VALUES ('s',?,'i','g',NULL,'r',0,'a',?,?,0)"
        db.execute(insert, ('old', 'recorded', json.dumps({'answer': 'ancien'})))
        db.execute(insert, ('new', 'recorded', json.dumps({'answer': 'mot ' * 200})))
        db.execute("INSERT INTO delegation_turns VALUES ('s','old','completed',10)")
        db.execute("INSERT INTO delegation_turns VALUES ('s','new','completed',20)")
        db.commit(); db.close()
        before = tree(self.state)
        result = intent_status.last_delegation(self.state)
        self.assertEqual(result['request_key'], 'new')
        self.assertEqual(len(result['excerpt']), intent_status.EXCERPT)
        self.assertTrue(result['excerpt'].endswith('…'))
        self.assertTrue(result['dialog'].startswith('Dernière délégation : résultat enregistré — mot'))
        self.assertEqual(tree(self.state), before)

    def run_launcher(self, args, stdin=''):
        env = dict(os.environ, AGENT_RESUME_STATE=str(self.state), PYTHONDONTWRITEBYTECODE='1')
        result = subprocess.run([sys.executable, str(ROOT / 'reprise'), *args], input=stdin, env=env,
                                capture_output=True, text=True, timeout=30)
        return result.returncode, json.loads(result.stdout)

    def test_launcher_reads_without_creating_the_database(self):
        code, result = self.run_launcher(['intent-status'])
        self.assertEqual((code, result['status']), (0, 'empty'))
        code, result = self.run_launcher(['intent-last-delegation'])
        self.assertEqual((code, result['status']), (0, 'empty'))
        self.assertFalse((self.state / 'tasks.sqlite').exists())

    def test_launcher_deposit_reports_invalid_request_as_json(self):
        for stdin in ('{"action":"list"}x', json.dumps({'action': 'put', 'id': 'not-a-uuid', 'text': 'x'})):
            with self.subTest(stdin=stdin):
                self.assertEqual(self.run_launcher(['intent-deposit'], stdin), (0, {'status': 'invalid_request'}))
        self.assertEqual(self.run_launcher(['intent-deposit', 'extra']), (0, {'status': 'invalid_request'}))
        self.assertEqual(self.run_launcher(['intent-status', 'extra'])[1], {'status': 'invalid_request'})

    def test_summary_and_last_delegation_close_db_on_exception(self):
        import sqlite3
        from unittest import mock
        for fn, arg_name in ((intent_status.summary, 'tasks'), (intent_status.last_delegation, 'expert')):
            closed = []
            real_conn = sqlite3.connect(':memory:')
            real_conn.row_factory = sqlite3.Row

            class TrackedConn:
                def __init__(self, conn):
                    self._conn = conn

                def __getattr__(self, name):
                    return getattr(self._conn, name)

                def execute(self, *a, **kw):
                    raise ValueError('boom during query')

                def close(self):
                    closed.append(True)
                    self._conn.close()

            with self.subTest(fn=arg_name), \
                    mock.patch.object(intent_status, '_readonly', return_value=TrackedConn(real_conn)), \
                    mock.patch.object(intent_status.run_status, 'rows', side_effect=ValueError('boom during query')):
                with self.assertRaises(ValueError):
                    fn(self.state)
            self.assertEqual(closed, [True])


if __name__ == '__main__':
    unittest.main()
