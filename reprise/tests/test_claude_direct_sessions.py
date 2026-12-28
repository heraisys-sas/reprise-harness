"""#690 : sessions Claude Code absentes du registre de délégations."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import claude_direct_sessions as direct
import claude_expert
import dsh_jobs
from delegation_store import Store

NOW = 1_798_000_000.0
START = '2026-12-23T04:00:00.000Z'


class DirectSessionsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.state, self.home = self.root / 'state', self.root / 'claude'
        self.state.mkdir()
        (self.home / 'projects/p').mkdir(parents=True)
        self.db = sqlite3.connect(self.state / 'expert.sqlite')
        self.addCleanup(self.db.close)
        os.chmod(self.state / 'expert.sqlite', 0o600)
        Store(self.db, 'scope')
        dsh_jobs.setup(self.db)
        self.db.commit()

    def session(self, ident, entrypoint='sdk-cli', cwd='/work', age=3600, later=()):
        path = self.home / 'projects/p' / (ident + '.jsonl')
        events = [{'type': 'queue-operation', 'timestamp': START},
                  {'type': 'user', 'entrypoint': entrypoint, 'cwd': cwd, 'timestamp': START,
                   'message': {'content': 'texte privé'}}]
        events += [{'type': 'user', 'entrypoint': name, 'cwd': cwd} for name in later]
        path.write_text('\n'.join(map(json.dumps, events)) + '\n', encoding='utf-8')
        os.utime(path, (NOW - age, NOW - age))

    def request(self, key, result):
        with self.db:
            self.db.execute('INSERT INTO delegation_requests(scope,request_key,identity,signature,root,depth,attempt,state,result)'
                            " VALUES ('scope',?,'i','s','r',0,'a','recorded',?)", (key, json.dumps(result)))

    def scan(self):
        return direct.scan(self.state, self.home, NOW)

    def ids(self):
        return {row['id'] for row in self.scan()['sessions']}

    def test_unregistered_headless_session_is_reported_without_content(self):
        self.session('direct')
        report = self.scan()
        self.assertEqual([row['id'] for row in report['sessions']], ['direct'])
        self.assertEqual(report['sessions'][0]['started'], direct._epoch(START))
        self.assertIsNone(report['error'])
        self.assertNotIn('privé', json.dumps(report, ensure_ascii=False))

    def test_sessions_opened_by_the_operator_are_never_reported(self):
        for name in ('cli', 'claude-vscode', 'claude-desktop', 'inconnu'):
            self.session(name, entrypoint=name)
        self.session('reprise-ensuite', entrypoint='cli', later=('sdk-cli',))
        self.assertEqual(self.ids(), set())

    def test_delegations_are_recognised_even_after_a_timeout(self):
        self.request('ok', {'status': 'finished', 'thread_id': 'fini'})
        self.request('ko', {'status': 'timed_out', 'session_id': 'expire'})
        with self.db:
            self.db.execute("INSERT INTO delegation_turns(scope,request_key,attempt,thread_id,phase)"
                            " VALUES ('scope','w','a','worker','active')")
        for ident in ('fini', 'expire', 'worker', 'direct'):
            self.session(ident)
        self.assertEqual(self.ids(), {'direct'})

    def test_running_session_waits_before_being_reported(self):
        self.session('en-cours', age=60)
        self.session('ancienne', age=direct.MAX_AGE + 60)
        self.assertEqual(self.ids(), set())

    def test_lost_detached_turn_matches_folder_and_time_only(self):
        start = direct._epoch(START)
        with self.db:
            self.db.execute('INSERT INTO dsh_jobs(scope,request_key,status,started_at,deadline_at,backend)'
                            " VALUES ('/work','k','lost',?,?,'claude-code')", (start - 5, start + 300))
        self.session('perdue')
        self.session('ailleurs', cwd='/other')
        self.assertEqual(self.ids(), {'ailleurs'})

    def test_automatic_review_is_not_reported(self):
        self.session('revue', cwd='/tmp/' + direct.AUTOREVIEW_PREFIX + 'abc')
        self.assertEqual(self.ids(), set())
        source = (Path(direct.__file__).parent / 'reprise_gh_autoreview.py').read_text(encoding='utf-8')
        self.assertIn("prefix='%s'" % direct.AUTOREVIEW_PREFIX, source)

    def test_unavailable_registry_accuses_nobody(self):
        self.session('direct')
        for content in (None, b'illisible' * 200):
            state = self.root / ('s%s' % bool(content))
            state.mkdir()
            if content:
                (state / 'expert.sqlite').write_bytes(content)
                os.chmod(state / 'expert.sqlite', 0o600)
            report = direct.scan(state, self.home, NOW)
            self.assertIsNone(report['sessions'])
            self.assertIn('comparaison impossible', report['error'])

    def test_expertise_keeps_its_session_id_when_it_times_out(self):
        with patch.object(claude_expert, 'preflight', return_value=None), \
                patch.object(claude_expert, 'run', side_effect=TimeoutError):
            result = claude_expert.review('/bin/claude', self.root, 'question', model='sonnet', effort='medium',
                                          subscription_only=True)
        self.assertEqual(result['status'], 'timed_out')
        self.assertTrue(result['session_id'])
        self.assertNotIn('thread_id', result)


if __name__ == '__main__':
    unittest.main()
