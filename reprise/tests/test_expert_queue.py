"""Unit tests for bounded cross-bridge FIFO queue (#781)."""
import sqlite3
import threading
import time
import unittest
from unittest import mock

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import expert_queue
import expert_slots


def _make_db():
    db = sqlite3.connect(':memory:', check_same_thread=False)
    db.execute('''CREATE TABLE expert_active_turns(
        backend TEXT, slot TEXT, thread_id TEXT, request_key TEXT,
        started_at REAL, heartbeat_at REAL, PRIMARY KEY(backend, slot))''')
    expert_queue.install(db)
    db.commit()
    return db


class ExpertQueueTests(unittest.TestCase):
    def test_fast_path_disabled_queue_and_backpressure_full(self):
        db = _make_db()
        self.addCleanup(db.close)
        experts = {'codex': {'capacity': 1, 'queue_depth': 0, 'queue_wait_seconds': 1.0}}
        first = expert_queue.enqueue_or_wait(
            db, experts, 'reprise_delegate', {'backend': 'codex', 'request_key': 'r1'}, owner='p1')
        self.assertEqual(first['status'], 'acquired')
        self.assertFalse(first['queued'])

        busy = expert_queue.enqueue_or_wait(
            db, experts, 'reprise_delegate', {'backend': 'codex', 'request_key': 'r2'}, owner='p1')
        self.assertEqual(busy['status'], 'busy')

        # Bounded queue of depth 1: pre-seed 1 live waiter -> next gets queue_full.
        experts['codex']['queue_depth'] = 1
        with mock.patch('expert_queue.owner_alive', return_value=True):
            now = time.time()
            db.execute('INSERT INTO expert_slot_queue VALUES (?,?,?,?,?,?)',
                       ('codex', 't1', 'w1', 'alive-owner', now, now + 30))
            db.commit()
            full = expert_queue.enqueue_or_wait(
                db, experts, 'reprise_delegate', {'backend': 'codex', 'request_key': 'r3'}, owner='alive-owner')
        self.assertEqual(full['status'], 'queue_full')
        self.assertEqual(full['max_queue_depth'], 1)
        expert_slots.release_slot(db, first['slot'])

    def test_dead_owner_pruned_and_timeout_cleans_ticket(self):
        db = _make_db()
        self.addCleanup(db.close)
        experts = {'codex': {'capacity': 1, 'queue_depth': 1, 'queue_wait_seconds': 0.15}}
        slot = expert_slots.acquire_slot(db, experts, 'reprise_delegate', {'backend': 'codex', 'request_key': 'held'})
        self.assertIsNotNone(slot)
        now = time.time()
        db.execute('INSERT INTO expert_slot_queue VALUES (?,?,?,?,?,?)',
                   ('codex', 'dead-ticket', 'wd', 'dead-owner', now - 5, now + 30))
        db.commit()
        with mock.patch('expert_queue.owner_alive', side_effect=lambda o: o != 'dead-owner'):
            timed_out = expert_queue.enqueue_or_wait(
                db, experts, 'reprise_delegate', {'backend': 'codex', 'request_key': 'r2'}, owner='live-owner')
        self.assertEqual(timed_out['status'], 'queue_timeout')
        self.assertEqual(db.execute('SELECT COUNT(*) FROM expert_slot_queue').fetchone()[0], 0)

    def test_waiter_acquires_slot_once_released_and_cancel_works(self):
        db = _make_db()
        self.addCleanup(db.close)
        experts = {'codex': {'capacity': 1, 'queue_depth': 2, 'queue_wait_seconds': 2.0}}
        slot = expert_slots.acquire_slot(db, experts, 'reprise_delegate', {'backend': 'codex', 'request_key': 'held'})
        self.assertIsNotNone(slot)
        outcome = {}

        def waiter():
            with mock.patch('expert_queue.owner_alive', return_value=True):
                outcome['res'] = expert_queue.enqueue_or_wait(
                    db, experts, 'reprise_delegate', {'backend': 'codex', 'request_key': 'r2'}, owner='live')

        thread = threading.Thread(target=waiter)
        thread.start()
        time.sleep(0.08)
        expert_slots.release_slot(db, slot)
        thread.join(timeout=2.0)
        self.assertEqual(outcome['res']['status'], 'acquired')
        self.assertTrue(outcome['res']['queued'])
        self.assertEqual(db.execute('SELECT COUNT(*) FROM expert_slot_queue').fetchone()[0], 0)

        # Cancel path cleans ticket immediately.
        cancel = threading.Event()
        cancel.set()
        with mock.patch('expert_queue.owner_alive', return_value=True):
            cancelled = expert_queue.enqueue_or_wait(
                db, experts, 'reprise_delegate', {'backend': 'codex', 'request_key': 'r3'},
                owner='live', cancel=cancel)
        self.assertEqual(cancelled['status'], 'cancelled')
        self.assertEqual(db.execute('SELECT COUNT(*) FROM expert_slot_queue').fetchone()[0], 0)

        snap = expert_queue.snapshot(db, experts)
        self.assertEqual((snap['codex']['capacity'], snap['codex']['active'], snap['codex']['queued']), (1, 1, 0))

    def test_newcomer_cannot_jump_ahead_of_live_waiter(self):
        db = _make_db()
        self.addCleanup(db.close)
        experts = {'codex': {'capacity': 1, 'queue_depth': 2, 'queue_wait_seconds': 0.1}}
        now = time.time()
        # No active slot, but a live waiter is already queued at the head.
        db.execute('INSERT INTO expert_slot_queue VALUES (?,?,?,?,?,?)',
                   ('codex', 'head-ticket', 'w1', 'live-owner', now - 1, now + 30))
        db.commit()
        with mock.patch('expert_queue.owner_alive', return_value=True):
            res = expert_queue.enqueue_or_wait(
                db, experts, 'reprise_delegate', {'backend': 'codex', 'request_key': 'newcomer'},
                owner='live-owner')
        self.assertEqual(res['status'], 'queue_timeout')
        self.assertEqual(db.execute('SELECT COUNT(*) FROM expert_active_turns').fetchone()[0], 0)

    def test_first_waiter_is_ticketed_before_acquire_attempt(self):
        db = _make_db()
        self.addCleanup(db.close)
        experts = {'codex': {'capacity': 1, 'queue_depth': 2, 'queue_wait_seconds': 1.0}}
        entered_acquire = threading.Event()
        release_first = threading.Event()
        results = {}

        def fake_acquire(name, args):
            if args.get('request_key') == 'first':
                # Ticket must already be persisted before acquire_fn is invoked.
                count = db.execute('SELECT COUNT(*) FROM expert_slot_queue WHERE request_key=?',
                                   ('first',)).fetchone()[0]
                self.assertEqual(count, 1)
                entered_acquire.set()
                release_first.wait(timeout=2.0)
                return None
            # Second caller must never jump ahead while 'first' holds the head ticket.
            return ('codex', '0', args.get('request_key'))

        def run_first():
            with mock.patch('expert_queue.owner_alive', return_value=True):
                results['first'] = expert_queue.enqueue_or_wait(
                    db, experts, 'reprise_delegate', {'backend': 'codex', 'request_key': 'first'},
                    owner='p1', max_wait_seconds=0.15, acquire_fn=fake_acquire)

        t1 = threading.Thread(target=run_first)
        t1.start()
        self.assertTrue(entered_acquire.wait(timeout=1.0))
        try:
            with mock.patch('expert_queue.owner_alive', return_value=True):
                results['second'] = expert_queue.enqueue_or_wait(
                    db, experts, 'reprise_delegate', {'backend': 'codex', 'request_key': 'second'},
                    owner='p2', max_wait_seconds=0.05, acquire_fn=fake_acquire)
        finally:
            release_first.set()
            t1.join(timeout=2.0)
        self.assertEqual(results['first']['status'], 'queue_timeout')
        self.assertEqual(results['second']['status'], 'queue_timeout')


if __name__ == '__main__':
    unittest.main()
