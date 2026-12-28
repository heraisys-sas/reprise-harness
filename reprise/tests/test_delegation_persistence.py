import concurrent.futures
import fcntl
import hashlib
import json
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
from expert_mcp import BACKEND_MODELS, Bridge
from claude_desktop_quick import Endpoint, serve, _serve_owned
from delegation_store import ContinuationRequiresSha256, Store
from support_clock import FakeClock
from ux_review_probe import Probe

ID = '12345678-1234-1234-1234-123456789abc'


def seed_catalog(bridge):
    # #242 : admission dynamique codex — chaque bridge de test sème un
    # catalogue live simulé (comportement de refus hors catalogue inchangé).
    bridge._codex_catalog_cache = {
        'models': [{'model': model, 'displayName': model,
                    'supportedReasoningEfforts': ['low', 'medium', 'high']}
                   for model in BACKEND_MODELS['codex']],
        'source': 'live', 'updated_at': '2026-11-20T15:00:00+00:00', 'error': None}
    bridge._codex_catalog_time = time.monotonic()


class DurableTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / 'state'

    def bridge(self):
        bridge = Bridge(self.root, {}, self.state)
        bridge.program = 'codex'
        bridge.default_chain = []
        bridge.default_chains_by_kind = {}
        seed_catalog(bridge)
        self.addCleanup(bridge.close)
        return bridge

    def args(self, key='one', question='Inspect contract', **extra):
        return {'request_key': key, 'question': question, 'kind': 'review', **extra}

    def test_same_key_after_file_change_refused_but_receipt_readable_issue_298(self):
        (self.root / 'a.txt').write_text('v1')
        args = self.args(key='files', paths=['a.txt'])
        with patch('expert_mcp.review', return_value={'status': 'finished', 'response': 'answer'}) as run:
            bridge = self.bridge()
            original = bridge.call('reprise_delegate', dict(args))
            (self.root / 'a.txt').write_text('v2')
            with self.assertRaisesRegex(ValueError, 'already bound'):
                bridge.call('reprise_delegate', dict(args))
            self.assertEqual(bridge.call('reprise_requests', {'request_key': 'files'})['result'], original)
            self.assertEqual(run.call_count, 1)

    def test_lost_ack_restart_recovers_result_without_dispatch(self):
        with patch('expert_mcp.review', return_value={'status': 'finished', 'response': 'answer'}) as run:
            original = self.bridge().call('reprise_delegate', self.args())
            restarted = self.bridge()
            self.assertEqual(restarted.call('reprise_delegate', self.args()), original)
            found = restarted.call('reprise_requests', {'request_key': 'one'})
            self.assertEqual(found['result'], original)
            self.assertEqual(run.call_count, 1)
            for _ in range(2):
                self.assertTrue(restarted.call('reprise_requests', {'request_key': 'one', 'acknowledge': True})['acknowledged'])
            self.assertEqual(len(restarted.call('reprise_requests', {})['requests']), 1)

    def test_listing_exposes_thread_and_backend_for_followup(self):
        # Issue #22 : after a lost answer the caller picks the session to
        # continue from the listing alone, without reading expert_threads.
        result = {'status': 'finished', 'response': 'answer', 'thread_id': 'thread-22', 'resumable': True}
        with patch('expert_mcp.review', return_value=result):
            bridge = self.bridge()
            bridge.call('reprise_delegate', self.args('listed'))
        bridge.requests.begin('pending-22', {'question': 'Autre', 'backend': 'codex'})
        bridge.requests.attach('pending-22', {'phase': 'starting', 'thread_id': 'thread-native', 'turn_id': None})
        rows = {row['request_key']: row for row in bridge.call('reprise_requests', {})['requests']}
        self.assertEqual(rows['listed']['thread_id'], 'thread-22')
        self.assertEqual(rows['listed']['backend'], 'codex')
        self.assertEqual(rows['pending-22']['thread_id'], 'thread-native')
        self.assertEqual(rows['pending-22']['state'], 'indeterminate')

    def test_crash_leaves_uncertain_even_with_a_new_key(self):
        with patch('expert_mcp.review', side_effect=OSError('lost after send')) as run:
            with self.assertRaises(OSError):
                self.bridge().call('reprise_delegate', self.args())
            restarted = self.bridge()
            self.assertEqual(restarted.call('reprise_delegate', self.args())['status'], 'indeterminate')
            self.assertEqual(restarted.call('reprise_delegate', self.args('new'))['status'], 'indeterminate')
            self.assertEqual(run.call_count, 1)
            with self.assertRaises(ValueError):
                restarted.call('reprise_requests', {'request_key': 'one', 'acknowledge': True})

    def test_wait_expiry_is_not_permission_to_execute_again(self):
        with patch('expert_mcp.review', return_value={'status': 'running'}) as run:
            bridge = self.bridge()
            bridge.call('reprise_delegate', self.args())
            self.assertEqual(bridge.call('reprise_delegate', self.args('two'))['status'], 'indeterminate')
            self.assertEqual(run.call_count, 1)

    def test_transport_budget_changes_cannot_bypass_uncertain_attempt(self):
        with patch('expert_mcp.review', return_value={'status': 'running'}) as run:
            bridge = self.bridge()
            bridge.call('reprise_delegate', self.args(wait_seconds=30))
            result = bridge.call('reprise_delegate', self.args('changed-budget', wait_seconds=60, inactivity_seconds=10))
            self.assertEqual(result['status'], 'indeterminate')
            self.assertEqual(run.call_count, 1)

    def test_crash_after_native_attach_keeps_mode_route_and_blocks_followup(self):
        bridge = self.bridge()
        def crash(*args, **kwargs):
            kwargs['on_turn']({'phase': 'active', 'thread_id': ID, 'turn_id': 'turn-1'})
            raise OSError('MCP client disconnected')
        with patch('expert_mcp.review', side_effect=crash) as run:
            with self.assertRaises(OSError):
                bridge.call('reprise_delegate', self.args(mode='implementation', model='gpt-6-astra'))
            manifest = bridge.call('reprise_requests', {'request_key': 'one', 'view': 'receipt'})
            self.assertEqual((manifest['thread_id'], manifest['turn_id']), (ID, 'turn-1'))
            self.assertIsNone(bridge.requests.phase('one')['owner'])
            mode = bridge.db.execute('SELECT mode FROM expert_thread_modes WHERE id=?', (ID,)).fetchone()
            self.assertEqual(mode[0], 'implementation')
            route = bridge.db.execute('SELECT model FROM expert_routes WHERE id=?', (ID,)).fetchone()
            self.assertEqual(route[0], 'gpt-6-astra')
            blocked = bridge.call('reprise_followup', {'request_key': 'child', 'backend': 'codex',
                                                      'thread_id': ID, 'question': 'Continue'})
            self.assertEqual(blocked['status'], 'indeterminate')
            self.assertEqual(blocked['request_key'], 'one')
            self.assertEqual(run.call_count, 1)

    def test_input_change_preserves_original_timeout_diagnostic(self):
        source = self.root / 'input.txt'
        source.write_text('before')
        def run(*args, **kwargs):
            source.write_text('after')
            return {'status': 'needs_review', 'reason': 'Protocol timeout after submission'}
        with patch('expert_mcp.review', side_effect=run):
            result = self.bridge().call('reprise_delegate', self.args(paths=['input.txt']))
        self.assertTrue(result['input_changed'])
        self.assertEqual(result['original_reason'], 'Protocol timeout after submission')

    def test_failure_proven_before_dispatch_does_not_lock_equivalent_requests(self):
        for status in ('blocked_owner', 'blocked_session'):
            with self.subTest(status=status), patch('expert_mcp.review', return_value={'status': status}) as run:
                bridge = self.bridge()
                key = 'one-' + status
                self.assertEqual(bridge.call('reprise_delegate', self.args(key))['status'], status)
                self.assertEqual(bridge.call('reprise_requests', {'request_key': key})['state'], 'recorded')
                self.assertEqual(bridge.call('reprise_delegate', self.args(key))['status'], status)
                self.assertEqual(run.call_count, 1)
                self.assertEqual(bridge.call('reprise_delegate', self.args('again-' + status))['status'], status)
                self.assertEqual(run.call_count, 2)

    def test_status_that_may_follow_dispatch_still_locks_equivalent_requests(self):
        for status in ('blocked_permission', 'needs_review'):
            with self.subTest(status=status), patch('expert_mcp.review', return_value={'status': status}) as run:
                bridge = self.bridge()
                bridge.call('reprise_delegate', self.args('first-' + status, question='Question ' + status))
                # Issue #53 arbitration: blocked_permission persists as awaiting_human,
                # a dedicated reconcilable state; equivalence locking is unchanged.
                expected_state = 'awaiting_human' if status == 'blocked_permission' else 'indeterminate'
                self.assertEqual(bridge.call('reprise_requests', {'request_key': 'first-' + status})['state'], expected_state)
                self.assertEqual(bridge.call('reprise_delegate', self.args('second-' + status, question='Question ' + status))['status'], 'indeterminate')
                self.assertEqual(run.call_count, 1)

    def test_full_mode_result_within_limit_is_delivered_unchanged(self):
        reply = {'status': 'finished', 'response': 'é' * 20000}
        with patch('expert_mcp.review', return_value=reply):
            result = self.bridge().call('reprise_delegate', self.args())
        self.assertEqual(result['response'], reply['response'])
        self.assertNotIn('return_mode_effective', result)

    def test_full_mode_oversized_result_becomes_manifest_and_pages_recover_it(self):
        text = ('é𝄞\\" ligne\n' * 8000)
        with patch('expert_mcp.review', return_value={'status': 'finished', 'response': text}) as run:
            bridge = self.bridge()
            first = bridge.call('reprise_delegate', self.args())
            replay = self.bridge().call('reprise_delegate', self.args())
            explicit = bridge.call('reprise_delegate', self.args(return_mode='receipt'))
        self.assertEqual(run.call_count, 1)
        for answer in (first, replay):
            self.assertEqual((answer['status'], answer['available'], answer['return_mode_effective']), ('finished', True, 'receipt'))
            self.assertTrue(answer['truncated'])
            self.assertIn('view=full', answer['reason'])
            self.assertIn('view=page', answer['reason'])
            self.assertNotIn('response', answer)
            self.assertLess(len(json.dumps(answer, ensure_ascii=False)), 1500)
            self.assertEqual((answer['total_length'], answer['result_sha256']), (explicit['total_length'], explicit['result_sha256']))
        pages, offset = [], 0
        while offset is not None:
            page = bridge.call('reprise_requests', {'request_key': 'one', 'view': 'page', 'offset': offset, 'max_chars': 6000, 'result_sha256': first['result_sha256']})
            pages.append(page['text'])
            offset = page['next_offset']
        recovered = ''.join(pages)
        self.assertEqual(len(recovered), first['total_length'])
        self.assertEqual(hashlib.sha256(recovered.encode('utf-8')).hexdigest(), first['result_sha256'])
        self.assertEqual(json.loads(recovered)['response'], text)

    def test_full_mode_oversized_uncertain_result_is_also_bounded(self):
        with patch('expert_mcp.review', return_value={'status': 'needs_review', 'response': 'x' * 60000, 'output_complete': False}):
            result = self.bridge().call('reprise_delegate', self.args())
        self.assertEqual((result['status'], result['state'], result['return_mode_effective']), ('needs_review', 'indeterminate', 'receipt'))
        self.assertTrue(result['truncated'])
        self.assertNotIn('response', result)

    def test_backends_advertises_both_transport_and_full_result_limits(self):
        import expert_mcp
        backends = self.bridge().call('reprise_backends', {})
        transport = backends['result_transport']
        self.assertEqual(transport['transport_limit'], expert_mcp.TRANSPORT_LIMIT)
        self.assertEqual(transport['full_result_limit'], expert_mcp.FULL_RESULT_LIMIT)

    def test_receipt_reports_the_delegation_status_not_the_lookup_status(self):
        with patch('expert_mcp.review', return_value={'status': 'needs_review', 'response': 'x' * 60000, 'output_complete': False}):
            bridge = self.bridge()
            fresh = bridge.call('reprise_delegate', self.args(return_mode='receipt'))
            replay = bridge.call('reprise_delegate', self.args(return_mode='receipt'))
        for manifest in (fresh, replay):
            self.assertEqual((manifest['status'], manifest['state'], manifest['available']), ('needs_review', 'indeterminate', True))
        from expert_mcp import tool_content
        self.assertTrue(tool_content(fresh)['isError'])

    def test_project_files_accepted_through_a_symlinked_root_and_outside_paths_refused(self):
        real = self.root / 'real'
        real.mkdir()
        (real / 'a.txt').write_text('a')
        (self.root / 'outside.txt').write_text('x')
        link = self.root / 'link'
        link.symlink_to(real, target_is_directory=True)
        from delegation_store import file_evidence
        evidence = file_evidence(link, ['a.txt'])
        self.assertEqual(Path(evidence[0]['path']), (real / 'a.txt').resolve())
        for bad in ('../outside.txt', str(self.root / 'outside.txt')):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                file_evidence(link, [bad])

    def test_outside_paths_give_one_refusal_without_existence_oracle_issue_298(self):
        project = self.root / 'project'
        project.mkdir()
        (self.root / 'present.txt').write_text('x')
        (project / 'dangling').symlink_to(self.root / 'absent-target')
        (project / 'dangling-other').symlink_to(self.root / 'other-missing')
        from delegation_store import file_evidence
        messages = []
        for bad in ('../present.txt', '../absent.txt'):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as refused:
                file_evidence(project, [bad])
            self.assertNotIn(str(self.root), str(refused.exception))
            messages.append(str(refused.exception))
        self.assertEqual(messages[0], messages[1])
        dangling_msgs = []
        for bad, secret in (('dangling', 'absent-target'), ('dangling-other', 'other-missing')):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as refused:
                file_evidence(project, [bad])
            msg = str(refused.exception)
            self.assertTrue(msg.startswith('Project file not found'))
            self.assertNotIn(secret, msg)
            dangling_msgs.append(msg)
        self.assertEqual(dangling_msgs[0], dangling_msgs[1])

    def test_oversized_implementation_result_is_bounded_like_any_full_result(self):
        bridge = Bridge(self.root, {}, self.state)
        bridge.program = 'codex'
        seed_catalog(bridge)
        self.addCleanup(bridge.close)
        reply = {'status': 'finished', 'response': 'é' * 60000, 'thread_id': 'impl-thread'}
        with patch('expert_mcp.review', return_value=reply):
            full = bridge.call('reprise_delegate', self.args(kind='batch', mode='implementation'))
            receipt = bridge.call('reprise_delegate', self.args(kind='batch', mode='implementation', return_mode='receipt'))
        for manifest in (full, receipt):
            self.assertEqual((manifest['status'], manifest['available']), ('finished', True))
            self.assertNotIn('response', manifest)
        self.assertEqual(full['return_mode_effective'], 'receipt')
        self.assertEqual(bridge.call('reprise_requests', {'request_key': 'one'})['result']['mode'], 'implementation')

    def test_same_key_different_content_or_parent_refused(self):
        with patch('expert_mcp.review', return_value={'status': 'finished'}):
            bridge = self.bridge()
            bridge.call('reprise_delegate', self.args())
            with self.assertRaises(ValueError):
                bridge.call('reprise_delegate', self.args(question='Different'))
            with self.assertRaises(ValueError):
                bridge.call('reprise_delegate', self.args('child', parent_request_key='missing'))

    def test_cycle_survives_restart_but_independent_iteration_allowed(self):
        with patch('expert_mcp.review', return_value={'status': 'finished'}) as run:
            bridge = self.bridge()
            bridge.call('reprise_delegate', self.args('a', 'A'))
            bridge.call('reprise_delegate', self.args('b', 'B', parent_request_key='a'))
            restarted = self.bridge()
            blocked = restarted.call('reprise_delegate', self.args('c', 'A', parent_request_key='b'))
            self.assertEqual(blocked['status'], 'cycle_blocked')
            self.assertEqual(blocked['ancestor_request_key'], 'a')
            self.assertEqual(restarted.call('reprise_delegate', self.args('independent', 'A'))['status'], 'finished')
            self.assertEqual(run.call_count, 3)

    def test_read_and_result_return_available_during_active_expertise(self):
        entered, release = threading.Event(), threading.Event()
        probe = Probe(self.root/'probe', 'Review', None)
        self.addCleanup(probe.db.close)
        task = probe.call('get_task', {'claim_key': 'worker'})
        bridge = self.bridge()
        def slow(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(5))
            return {'status': 'finished'}
        def worker():
            active = Bridge(self.root, {}, self.state)
            active.program = 'codex'
            active.default_chain = []
            active.default_chains_by_kind = {}
            seed_catalog(active)
            try:
                return active.call('reprise_delegate', self.args())
            finally:
                active.db.close()
        with patch('expert_mcp.review', side_effect=slow), concurrent.futures.ThreadPoolExecutor() as pool:
            future = pool.submit(worker)
            try:
                self.assertTrue(entered.wait(5))
                # Capacité codex = 3 slots : l'expertise active tient '0',
                # on occupe '1' et '2' (queue_depth=0) pour éprouver le refus d'admission pré-dispatch.
                bridge.experts['codex']['queue_depth'] = 0
                with bridge.db:
                    bridge.db.execute("INSERT INTO expert_active_turns VALUES ('codex','1',NULL,'held-two',?,?)",
                                      (time.time(), time.time()))
                    bridge.db.execute("INSERT INTO expert_active_turns VALUES ('codex','2',NULL,'held-three',?,?)",
                                      (time.time(), time.time()))
                self.assertEqual(bridge.call('reprise_requests', {'request_key': 'one'})['state'], 'indeterminate')
                self.assertEqual(bridge.call('reprise_delegate', self.args('two'))['status'], 'busy')
                self.assertEqual(probe.call('submit_result', {'job_id': task['job_id'], 'attempt_id': task['attempt_id'], 'analysis': 'late result'})['status'], 'accepted')
                self.assertFalse(bridge.db.in_transaction)
            finally:
                release.set()
            self.assertEqual(future.result()['status'], 'finished')

    def test_atomic_same_key_admission_between_connections(self):
        path = self.root/'requests.sqlite'
        barrier = threading.Barrier(2)
        def worker():
            db = sqlite3.connect(path, timeout=5)
            try:
                store = Store(db, 'project')
                barrier.wait(timeout=5)
                return store.begin('key', {'question': 'A'})
            finally:
                db.close()
        with concurrent.futures.ThreadPoolExecutor() as pool:
            results = list(pool.map(lambda _: worker(), range(2)))
        self.assertEqual(sum(result is None for result in results), 1)
        self.assertEqual(next(result for result in results if result)['status'], 'indeterminate')

    def test_open_caller_transaction_cannot_commit_on_begin_or_claim(self):
        # Both file and in-memory SQLite must preserve the caller's transaction.
        for target in (':memory:', str(self.root / 'fresh-tx.sqlite')):
            with self.subTest(target=target):
                db = sqlite3.connect(target)
                try:
                    store = Store(db, 'project')
                    db.execute('CREATE TABLE caller_state(note TEXT NOT NULL)')
                    db.execute("INSERT INTO caller_state VALUES ('uncommitted')")
                    self.assertTrue(db.in_transaction)
                    with self.assertRaisesRegex(sqlite3.OperationalError, 'Active caller transaction'):
                        store.begin('first', {'question': 'A'})
                    self.assertTrue(db.in_transaction)
                    self.assertEqual(store.lookup({'request_key': 'first'})['status'], 'not_found')
                    db.rollback()
                    self.assertEqual(db.execute('SELECT COUNT(*) FROM caller_state').fetchone()[0], 0)

                    self.assertIsNone(store.begin('first', {'question': 'A'}))
                    store.attach('first', {'phase': 'active', 'thread_id': ID, 'turn_id': 'turn-1'})
                    db.execute("INSERT INTO caller_state VALUES ('second')")
                    self.assertTrue(db.in_transaction)
                    before = store.phase('first')['owner']
                    # Pure reads, including paginated receipt views, cannot commit.
                    self.assertEqual(store.lookup({'request_key': 'first'})['state'], 'running')
                    self.assertEqual(store.lookup({'request_key': 'first', 'view': 'receipt'})['state'], 'running')
                    with self.assertRaisesRegex(sqlite3.OperationalError, 'Active caller transaction'):
                        store.lookup({'request_key': 'first', 'acknowledge': True})
                    with self.assertRaisesRegex(sqlite3.OperationalError, 'Active caller transaction'):
                        store.claim('first', 'local:42')
                    self.assertTrue(db.in_transaction)
                    self.assertEqual(store.phase('first')['owner'], before)
                    db.rollback()
                    self.assertEqual(db.execute('SELECT COUNT(*) FROM caller_state').fetchone()[0], 0)

                    self.assertEqual(store.claim('first', 'local:42'), 'owned')
                    self.assertEqual(store.phase('first')['owner'], 'local:42')
                finally:
                    db.close()

    def test_open_caller_transaction_cannot_commit_on_reconcile(self):
        # Issue #194 : reconcile_awaiting_human doit refuser un appelant en
        # transaction (et rester utilisable depuis Store.__init__).
        path = self.root / 'reconcile-tx.sqlite'
        db = sqlite3.connect(str(path))
        self.addCleanup(db.close)
        store = Store(db, 'project')
        db.execute('CREATE TABLE caller_state(note TEXT NOT NULL)')
        db.commit()
        db.execute("INSERT INTO caller_state VALUES ('uncommitted')")
        self.assertTrue(db.in_transaction)
        with self.assertRaisesRegex(sqlite3.OperationalError, 'Active caller transaction'):
            store.reconcile_awaiting_human()
        self.assertTrue(db.in_transaction)
        other = sqlite3.connect(str(path))
        self.addCleanup(other.close)
        self.assertEqual(other.execute('SELECT COUNT(*) FROM caller_state').fetchone()[0], 0)
        db.rollback()
        self.assertEqual(db.execute('SELECT COUNT(*) FROM caller_state').fetchone()[0], 0)
        store.reconcile_awaiting_human()
        self.assertFalse(db.in_transaction)

    def test_open_caller_transaction_cannot_commit_on_attach(self):
        path = self.root / 'attach-tx.sqlite'
        db = sqlite3.connect(str(path))
        self.addCleanup(db.close)
        store = Store(db, 'project')
        self.assertIsNone(store.begin('first', {'question': 'A'}))
        db.execute('CREATE TABLE caller_state(note TEXT NOT NULL)')
        db.commit()
        db.execute("INSERT INTO caller_state VALUES ('uncommitted')")
        self.assertTrue(db.in_transaction)
        with self.assertRaisesRegex(sqlite3.OperationalError, 'Active caller transaction'):
            store.attach('first', {'phase': 'active', 'thread_id': ID, 'turn_id': 'turn-1'})
        self.assertTrue(db.in_transaction)
        self.assertIsNone(store.phase('first'))
        other = sqlite3.connect(str(path))
        self.addCleanup(other.close)
        self.assertEqual(other.execute('SELECT COUNT(*) FROM caller_state').fetchone()[0], 0)
        db.rollback()
        self.assertEqual(db.execute('SELECT COUNT(*) FROM caller_state').fetchone()[0], 0)
        self.assertIsNone(store.phase('first'))

    def test_open_caller_transaction_cannot_commit_on_set_phase(self):
        path = self.root / 'set-phase-tx.sqlite'
        db = sqlite3.connect(str(path))
        self.addCleanup(db.close)
        store = Store(db, 'project')
        self.assertIsNone(store.begin('first', {'question': 'A'}))
        store.attach('first', {'phase': 'active', 'thread_id': ID, 'turn_id': 'turn-1'})
        self.assertEqual(store.phase('first')['phase'], 'active')
        db.execute('CREATE TABLE caller_state(note TEXT NOT NULL)')
        db.commit()
        db.execute("INSERT INTO caller_state VALUES ('uncommitted')")
        self.assertTrue(db.in_transaction)
        with self.assertRaisesRegex(sqlite3.OperationalError, 'Active caller transaction'):
            store.set_phase('first', 'finished')
        self.assertTrue(db.in_transaction)
        self.assertEqual(store.phase('first')['phase'], 'active')
        other = sqlite3.connect(str(path))
        self.addCleanup(other.close)
        self.assertEqual(other.execute('SELECT COUNT(*) FROM caller_state').fetchone()[0], 0)
        db.rollback()
        self.assertEqual(db.execute('SELECT COUNT(*) FROM caller_state').fetchone()[0], 0)
        self.assertEqual(store.phase('first')['phase'], 'active')

    def test_open_caller_transaction_cannot_commit_on_release(self):
        path = self.root / 'release-tx.sqlite'
        db = sqlite3.connect(str(path))
        self.addCleanup(db.close)
        store = Store(db, 'project')
        self.assertIsNone(store.begin('first', {'question': 'A'}))
        store.attach('first', {'phase': 'active', 'thread_id': ID, 'turn_id': 'turn-1'})
        self.assertEqual(store.claim('first', 'local:42'), 'owned')
        self.assertEqual(store.phase('first')['owner'], 'local:42')
        db.execute('CREATE TABLE caller_state(note TEXT NOT NULL)')
        db.commit()
        db.execute("INSERT INTO caller_state VALUES ('uncommitted')")
        self.assertTrue(db.in_transaction)
        with self.assertRaisesRegex(sqlite3.OperationalError, 'Active caller transaction'):
            store.release('first', 'local:42')
        self.assertTrue(db.in_transaction)
        self.assertEqual(store.phase('first')['owner'], 'local:42')
        other = sqlite3.connect(str(path))
        self.addCleanup(other.close)
        self.assertEqual(other.execute('SELECT COUNT(*) FROM caller_state').fetchone()[0], 0)
        db.rollback()
        self.assertEqual(db.execute('SELECT COUNT(*) FROM caller_state').fetchone()[0], 0)
        self.assertEqual(store.phase('first')['owner'], 'local:42')

    def test_open_caller_transaction_cannot_commit_on_finish(self):
        path = self.root / 'finish-tx.sqlite'
        db = sqlite3.connect(str(path))
        self.addCleanup(db.close)
        store = Store(db, 'project')
        self.assertIsNone(store.begin('first', {'question': 'A'}))
        db.execute('CREATE TABLE caller_state(note TEXT NOT NULL)')
        db.commit()
        db.execute("INSERT INTO caller_state VALUES ('uncommitted')")
        self.assertTrue(db.in_transaction)
        with self.assertRaisesRegex(sqlite3.OperationalError, 'Active caller transaction'):
            store.finish('first', {'status': 'finished'})
        self.assertTrue(db.in_transaction)
        self.assertEqual(store.lookup({'request_key': 'first'})['state'], 'indeterminate')
        other = sqlite3.connect(str(path))
        self.addCleanup(other.close)
        self.assertEqual(other.execute('SELECT COUNT(*) FROM caller_state').fetchone()[0], 0)
        db.rollback()
        self.assertEqual(db.execute('SELECT COUNT(*) FROM caller_state').fetchone()[0], 0)
        self.assertEqual(store.lookup({'request_key': 'first'})['state'], 'indeterminate')
        self.assertIsNone(store.lookup({'request_key': 'first'})['result'])

    def test_scope_isolation(self):
        db = sqlite3.connect(self.root/'requests.sqlite')
        self.addCleanup(db.close)
        first, other = Store(db, 'first'), Store(db, 'other')
        first.begin('key', {'question': 'A'})
        self.assertEqual(other.lookup({'request_key': 'key'})['status'], 'not_found')
        with self.assertRaises(ValueError):
            other.begin('child', {'question': 'B'}, 'key')

    def test_quick_ack_lost_and_legacy_counter_ignored_after_restart(self):
        endpoint = Endpoint(self.state)
        self.addCleanup(endpoint.close)
        endpoint.db.execute('INSERT INTO quick_calls VALUES (?,?,?)', (endpoint.scope, 0, 999999))
        endpoint.db.commit()
        payload = {'request_key': 'quick', 'prompt': 'Review this contract'}
        receipt = endpoint.submit(payload)
        other = Endpoint(self.state)
        self.addCleanup(other.close)
        self.assertEqual(other.submit(payload), receipt)
        self.assertTrue(receipt['admission_only'])
        self.assertEqual(other.call('quick_entry/requests', {'request_key': 'quick'})['result'], receipt)
        self.assertEqual(other.db.execute('SELECT count(*) FROM quick_submissions').fetchone()[0], 1)
        for i in range(10):
            self.assertEqual(other.submit(dict(payload, request_key=str(i)))['status'], 'finished')

    def test_reservation_ack_lost_restart_and_late_result(self):
        source = self.root/'file.swift'
        source.write_text('original')
        first = Probe(self.state, 'Review', source, 'request')
        self.addCleanup(first.close)
        task = first.call('get_task', {'claim_key': 'executor'})
        other = Probe(self.state, 'Review', source, 'request')
        self.addCleanup(other.close)
        recovered = other.call('get_task', {'claim_key': 'executor'})
        self.assertEqual(task['attempt_id'], recovered['attempt_id'])
        self.assertTrue(recovered['recovered_reservation'])
        self.assertNotIn('task', other.call('get_task', {'claim_key': 'another'}))
        self.assertEqual(other.db.execute('SELECT claims FROM job').fetchone()[0], 1)
        submission = {'job_id': task['job_id'], 'attempt_id': task['attempt_id'], 'analysis': 'late answer'}
        self.assertEqual(first.call('submit_result', submission), other.call('submit_result', submission))
        result = other.call('get_result', {'request_key': 'request'})
        self.assertEqual(result['analysis'], 'late answer')
        self.assertFalse(result['acknowledged'])
        self.assertTrue(other.call('get_result', {'request_key': 'request', 'acknowledge': True})['acknowledged'])
        with self.assertRaises(ValueError):
            other.call('submit_result', dict(submission, analysis='conflict'))
        source.write_text('changed')
        with self.assertRaises(ValueError):
            Probe(self.state, 'Review', source, 'request')
        recovery = Probe(self.state, None, None, 'request')
        self.addCleanup(recovery.close)
        self.assertEqual(recovery.call('get_result', {'request_key': 'request'})['analysis'], 'late answer')
        self.assertEqual(recovery.attachment, 'original')

    def test_missing_identity_is_generated_and_durable(self):
        # #682 (décision opérateur 23/12) : clé absente générée et rendue ; clé invalide refusée.
        with patch('expert_mcp.review', return_value={'status': 'finished'}) as run:
            bridge = self.bridge()
            for invalid in (7, 'k' * 129):
                with self.assertRaises(ValueError):
                    bridge.call('reprise_delegate', {'question': 'Review', 'kind': 'review', 'request_key': invalid})
            run.assert_not_called()
            result = bridge.call('reprise_delegate', {'question': 'Review', 'kind': 'review'})
            self.assertTrue(result['request_key_generated'])
            replay = bridge.call('reprise_delegate', {'question': 'Review', 'kind': 'review',
                                                      'request_key': result['request_key']})
            self.assertEqual(replay['request_key'], result['request_key'])
            run.assert_called_once()

    def test_changed_file_conflicts_with_key_and_allows_distinct_child(self):
        source = self.root/'source.txt'
        source.write_text('first')
        with patch('expert_mcp.review', return_value={'status': 'finished'}) as run:
            bridge = self.bridge()
            args = self.args(paths=['source.txt'])
            bridge.call('reprise_delegate', args)
            source.write_text('second')
            with self.assertRaises(ValueError):
                bridge.call('reprise_delegate', args)
            self.assertEqual(bridge.call('reprise_delegate', dict(args, request_key='child', parent_request_key='one'))['status'], 'finished')
            self.assertEqual(run.call_count, 2)

    def test_file_changed_during_inference_is_uncertain(self):
        source = self.root/'source.txt'
        source.write_text('first')
        def change(*args, **kwargs):
            source.write_text('second')
            return {'status': 'finished', 'response': 'stale'}
        with patch('expert_mcp.review', side_effect=change):
            bridge = self.bridge()
            result = bridge.call('reprise_delegate', self.args(paths=['source.txt']))
            self.assertEqual(result['status'], 'needs_review')
            self.assertEqual(bridge.call('reprise_requests', {'request_key': 'one'})['state'], 'indeterminate')

    def test_permission_without_stop_confirmation_keeps_barrier(self):
        with patch('expert_mcp.review', return_value={'status': 'blocked_permission', 'turn_id': 'active'}) as run:
            bridge = self.bridge()
            bridge.call('reprise_delegate', self.args())
            self.assertEqual(bridge.call('reprise_delegate', self.args('two'))['status'], 'indeterminate')
            self.assertEqual(run.call_count, 1)

    def test_depth_bound_does_not_limit_independent_roots(self):
        db = sqlite3.connect(self.root/'requests.sqlite')
        self.addCleanup(db.close)
        store = Store(db, 'project')
        parent = None
        for i in range(9):
            self.assertIsNone(store.begin(str(i), {'question': str(i)}, parent))
            store.finish(str(i), {'status': 'finished'})
            parent = str(i)
        self.assertEqual(store.begin('too-deep', {'question': 'different'}, parent)['status'], 'lineage_blocked')
        self.assertIsNone(store.begin('new-root', {'question': 'new'}))

    def running_review(self, status='running', phase='active'):
        def fake(*args, **kwargs):
            kwargs['on_turn']({'phase': phase, 'thread_id': ID, 'turn_id': 'turn-1',
                               'started_at': 1.0, 'deadline_at': None})
            return {'status': status, 'phase': phase, 'turn_completed': False,
                    'thread_id': ID, 'turn_id': 'turn-1', 'next_action': 'reconcile'}
        return fake

    def test_lost_ack_running_receipt_lists_phase_and_next_action(self):
        with patch('expert_mcp.review', side_effect=self.running_review()) as run:
            bridge = self.bridge()
            first = bridge.call('reprise_delegate', self.args())
            self.assertEqual(first['status'], 'running')
            self.assertEqual(bridge.call('reprise_requests', {'request_key': 'one'})['state'], 'running')
            manifest = bridge.call('reprise_requests', {'request_key': 'one', 'view': 'receipt'})
            self.assertEqual((manifest['state'], manifest['phase'], manifest['next_action'],
                              manifest['turn_completed']),
                             ('running', 'active', 'reconcile', False))
            self.assertFalse(manifest['acknowledged'])
            with self.assertRaises(ValueError):
                bridge.call('reprise_requests', {'request_key': 'one', 'acknowledge': True})
            replay = self.bridge().call('reprise_delegate', self.args())
            self.assertEqual(replay['status'], 'running')
            self.assertEqual(run.call_count, 1)

    def test_equivalent_running_attempt_blocks_new_dispatch(self):
        with patch('expert_mcp.review', side_effect=self.running_review()) as run:
            bridge = self.bridge()
            bridge.call('reprise_delegate', self.args('one'))
            blocked = bridge.call('reprise_delegate', self.args('two'))
            self.assertEqual(blocked['status'], 'indeterminate')
            self.assertEqual(blocked['request_key'], 'one')
            self.assertEqual(run.call_count, 1)

    def test_concurrent_claim_is_held_then_taken_over_without_dispatch(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        clock = FakeClock()
        store = Store(db, 'project', now=clock.now)
        store.begin('key', {'question': 'A'})
        store.attach('key', {'phase': 'active', 'thread_id': ID, 'turn_id': 'turn-1',
                             'owner': 'local:999999', 'started_at': 0})
        self.assertEqual(store.claim('key', 'local:2', stale_after=120, alive=lambda owner: True), 'held')
        self.assertEqual(store.phase('key')['owner'], 'local:999999')
        self.assertEqual(store.claim('key', 'local:2', stale_after=120, alive=lambda owner: False),
                         'taken_over')
        self.assertEqual(store.phase('key')['owner'], 'local:2')
        events = json.loads(db.execute('SELECT events FROM delegation_turns WHERE request_key=?',
                                       ('key',)).fetchone()[0])
        self.assertEqual(events[-1]['takeover_from'], 'local:999999')
        self.assertEqual(store.lookup({'request_key': 'key', 'view': 'receipt'})['phase'], 'active')
        self.assertEqual(db.execute('SELECT count(*) FROM delegation_requests').fetchone()[0], 1)

    def test_desktop_receipt_remains_admission_only_after_recovery(self):
        bridge = Bridge(self.root, {}, self.state, desktop_socket='/private/tmp/quick.sock')
        bridge.program = 'codex'
        seed_catalog(bridge)
        self.addCleanup(bridge.close)
        with patch('expert_mcp.claude_desktop.review', return_value={'status': 'finished', 'response': None}):
            bridge.call('reprise_delegate', self.args(backend='claude-desktop'))
            result = bridge.call('reprise_requests', {'request_key': 'one'})['result']
            self.assertTrue(result['admission_only'])
            self.assertIsNone(result['response'])

    def test_quick_second_daemon_refuses_owned_socket(self):
        path = self.root/'quick.sock'
        endpoint = Endpoint(self.state)
        self.addCleanup(endpoint.close)
        with Path(str(path)+'.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch('claude_desktop_quick._serve_owned') as run:
                with self.assertRaises(SystemExit):
                    serve(path, endpoint)
                run.assert_not_called()

    def test_quick_does_not_unlink_live_legacy_socket(self):
        path = self.root/'quick.sock'
        endpoint = Endpoint(self.state)
        self.addCleanup(endpoint.close)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            try:
                listener.bind(str(path))
            except PermissionError:
                self.skipTest('Sandbox denies local socket bind')
            listener.listen(2)
            with self.assertRaises(SystemExit):
                serve(path, endpoint)
            self.assertTrue(path.exists())

    def test_quick_does_not_unlink_preexisting_orphan_socket(self):
        path = self.root/'quick.sock'
        endpoint = Endpoint(self.state)
        self.addCleanup(endpoint.close)
        from types import SimpleNamespace
        with patch('claude_desktop_quick.Path.exists', return_value=True), \
             patch('claude_desktop_quick.Path.lstat', return_value=SimpleNamespace(st_mode=0)), \
             patch('claude_desktop_quick.stat.S_ISSOCK', return_value=True), \
             patch('claude_desktop_quick.Path.unlink') as unlink:
            with self.assertRaisesRegex(SystemExit, 'remplacement interdit'):
                _serve_owned(path, endpoint)
        unlink.assert_not_called()

    def test_non_codex_old_daily_counters_never_block(self):
        bridge = self.bridge()
        bridge.claude_program = '/fixture-claude'
        bridge.claude_subscription_only = True
        bridge.db.execute('INSERT INTO expert_calls VALUES (?,?,?)', (bridge.scope, 0, 999999))
        bridge.db.commit()
        with patch('expert_mcp.claude_review', return_value={'status': 'finished'}) as run:
            for i in range(10):
                result = bridge.call('reprise_delegate', self.args(str(i), backend='claude-code'))
                self.assertEqual(result['status'], 'finished')
            self.assertEqual(run.call_count, 10)
        other = self.bridge()
        self.assertEqual(other.call('reprise_requests', {'request_key': '9'})['state'], 'recorded')


class ReceiptPaginationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.store = Store(self.db, 'project')
        self.store.begin('key', {'question': 'A'})

    def lookup(self, **args):
        return self.store.lookup({'request_key': 'key', **args})

    def test_exact_reconstruction_and_unchanged_full_receipt(self):
        sample = '"\\\n\r\t\x00\x01e\u0301é😀'
        for length in (8850, 12862):
            with self.subTest(length=length):
                saved = self.store.finish('key', {'status': 'finished',
                    'response': (sample * length)[:length], 'details': sample * 1000})
                before = self.db.execute('SELECT * FROM delegation_requests').fetchall()
                manifest = self.lookup(view='receipt')
                expected = json.dumps(saved, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
                parts, offset = [], 0
                while True:
                    args = {'view': 'page', 'offset': offset, 'max_chars': 6000,
                            'result_sha256': manifest['result_sha256']}
                    page = self.lookup(**args)
                    self.assertEqual(page, self.lookup(**args))
                    self.assertEqual(page['offset'], offset)
                    self.assertEqual(page['returned_length'], len(page['text']))
                    parts.append(page['text'])
                    if not page['has_more']:
                        self.assertIsNone(page['next_offset'])
                        break
                    self.assertGreater(page['returned_length'], 0)
                    self.assertEqual(page['next_offset'], offset + len(page['text']))
                    offset = page['next_offset']
                text = ''.join(parts)
                self.assertEqual(text, expected)
                self.assertEqual(json.loads(text), saved)
                self.assertEqual(len(text), manifest['total_length'])
                self.assertEqual(hashlib.sha256(text.encode('utf-8')).hexdigest(),
                                 manifest['result_sha256'])
                full = {'status': 'finished', 'request_key': 'key', 'state': 'recorded',
                        'attempt_id': manifest['attempt_id'], 'acknowledged': False, 'result': saved}
                self.assertEqual(self.lookup(), full)
                self.assertEqual(self.lookup(view='full'), full)
                self.assertEqual(self.db.execute('SELECT * FROM delegation_requests').fetchall(), before)
                self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.store.lookup({}), {'status': 'finished', 'requests': [{
            'request_key': 'key', 'state': 'recorded', 'parent_request_key': None,
            'acknowledged': 0, 'thread_id': None, 'backend': None}], 'limit': 100})
        self.assertEqual(self.store.lookup({'request_key': 'missing'}),
                         {'status': 'not_found', 'request_key': 'missing'})

    def test_absence_boundaries_changed_result_and_scope(self):
        absent = self.lookup(view='page')
        self.assertFalse(absent['available'])
        self.assertIsNone(absent['total_length'])
        self.assertIsNone(absent['result_sha256'])
        self.assertNotIn('text', absent)
        self.store.finish('key', {'status': 'finished', 'response': 'abc'})
        manifest = self.lookup(view='receipt')
        fingerprint, total = manifest['result_sha256'], manifest['total_length']
        first = self.lookup(view='page', offset=0, max_chars=1)
        self.assertEqual((first['returned_length'], first['next_offset']), (1, 1))
        self.assertEqual(self.lookup(view='page', offset=0.0, max_chars=1.0), first)
        terminal = self.lookup(view='page', offset=total, result_sha256=fingerprint.upper())
        self.assertEqual((terminal['text'], terminal['returned_length'],
                          terminal['has_more'], terminal['next_offset']), ('', 0, False, None))
        outside = self.lookup(view='page', offset=total + 1, result_sha256=fingerprint)
        self.assertEqual(outside['status'], 'invalid_offset')
        self.assertNotIn('text', outside)
        self.store.finish('key', {'status': 'finished', 'response': 'changed'})
        for offset in (0, 1):
            changed = self.lookup(view='page', offset=offset, result_sha256=fingerprint)
            self.assertEqual(changed['status'], 'result_changed')
            self.assertNotIn('text', changed)
        other = Store(self.db, 'other')
        for view in ('receipt', 'page'):
            self.assertEqual(other.lookup({'request_key': 'key', 'view': view})['status'], 'not_found')
        self.assertFalse(self.db.in_transaction)

    def test_next_call_and_continuation_error(self):
        self.store.finish('key', {'status': 'finished', 'response': 'abc'})
        manifest = self.lookup(view='receipt')
        sha, total = manifest['result_sha256'], manifest['total_length']
        first = self.lookup(view='page', offset=0, max_chars=1)
        self.assertEqual(first['next_call'], {'request_key': 'key', 'view': 'page', 'offset': 1,
                                              'result_sha256': sha})
        last = self.lookup(view='page', offset=total - 1, max_chars=1, result_sha256=sha)
        self.assertFalse(last['has_more'])
        self.assertIsNone(last['next_call'])
        with self.assertRaises(ContinuationRequiresSha256) as caught:
            self.lookup(view='page', offset=1)
        self.assertIsInstance(caught.exception, ValueError)
        self.assertIn('result_sha256', str(caught.exception))

    def test_invalid_arguments(self):
        invalid = [None, [], {'unknown': 1}, {'view': 'other'}, {'view': None},
                   {'view': 'receipt'}, {'view': 'page'}, {'acknowledge': True},
                   {'request_key': None}, {'request_key': ''}, {'request_key': ' '},
                   {'request_key': 'x' * 129}, {'request_key': 1},
                   {'request_key': 'key', 'acknowledge': 1}]
        for field in ('offset', 'max_chars', 'result_sha256'):
            for view in ('full', 'receipt'):
                invalid.append({'request_key': 'key', 'view': view, field: 1})
        base = {'request_key': 'key', 'view': 'page'}
        for field, values in (
                ('offset', [-1, True, False, 1.5, '0', None]),
                ('max_chars', [0, 6001, True, False, 1.5, '1', None]),
                ('result_sha256', ['', 'a' * 63, 'g' * 64, 'a' * 64 + '\n', None, 1]),
                ('acknowledge', [True, 0, 'false']), ('extra', [False])):
            invalid.extend(dict(base, **{field: value}) for value in values)
        invalid.append(dict(base, offset=1))
        for args in invalid:
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.store.lookup(args)
