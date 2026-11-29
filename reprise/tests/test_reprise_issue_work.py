# -*- coding: utf-8 -*-
"""Tests du socle de travail sur issue (#299 lot L1), sans reseau ni git."""

import itertools
import multiprocessing
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
import reprise_issue_work as w

REPO = 'heraisys-sas/reprise-harness'
CTX = multiprocessing.get_context('spawn')


def _claim_worker(path, actor, harness, barrier, queue):
    store = w.WorkStore(path)
    barrier.wait(10)
    try:
        row = store.claim(REPO, 7, actor, harness, now=1000.0)
        queue.put(('ok', actor, row['state']))
    except w.WorkError as exc:
        queue.put((type(exc).__name__, actor, str(exc)))
    except Exception as exc:  # pragma: no cover - doit rester vide
        queue.put(('crash', actor, repr(exc)))


def _crash_worker(path):
    store = w.WorkStore(path)
    store.begin_op('codex', 'k-crash', 'save', {'message': 'wip'}, REPO, 7, now=1000.0)
    os._exit(1)


def _lock_worker(common_dir, held, release):
    with w.operation_lock(common_dir):
        held.set()
        release.wait(20)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, 'state')
        self.path = os.path.join(self.dir, 'gh-work.sqlite')
        self.store = w.WorkStore(self.path, lease_seconds=100)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def taken(self, actor='codex', harness='codex', now=1000.0):
        self.store.claim(REPO, 7, actor, harness, now=now)
        return self.store.advance(REPO, 7, actor, w.TAKEN, now=now, branch='claude/7-x', base_sha='a' * 40)

    def force_state(self, state, lease_until=10 ** 9):
        self.store.db.execute('UPDATE work_issues SET state=?, lease_until=? WHERE repo=? AND number=?',
                              (state, lease_until, REPO, 7))


class StateMachineTest(Base):
    EXPECTED = {
        ('released', 'claim_pending'), ('claim_pending', 'taken'), ('claim_pending', 'released'),
        ('taken', 'save_pending'), ('save_pending', 'taken'), ('taken', 'finish_pending'),
        ('finish_pending', 'finished'), ('finish_pending', 'handoff'), ('finish_pending', 'taken'),
        ('taken', 'merged'), ('finished', 'merged'), ('merged', 'released'),
        ('taken', 'released'), ('save_pending', 'released'), ('finish_pending', 'released'),
        ('finished', 'released'), ('handoff', 'released'), ('handoff', 'claim_pending'),
    }

    def test_table_is_exactly_the_spec(self):
        table = {(a, b) for a, targets in w.TRANSITIONS.items() for b in targets}
        self.assertEqual(table, self.EXPECTED)
        self.assertEqual(set(w.TRANSITIONS), set(w.STATES))
        for state in w.ACTIVE_STATES:  # invariant : tout etat actif peut etre libere (GC)
            self.assertIn(w.RELEASED, w.TRANSITIONS[state])
        for pending, previous in w.PENDING_PREVIOUS.items():  # invariant : echec -> etat precedent
            self.assertIn(previous, w.TRANSITIONS[pending])

    def test_every_pair_outside_table_is_refused(self):
        for a, b in itertools.product(w.STATES, w.STATES):
            if (a, b) in self.EXPECTED:
                w._check_transition(a, b)
            else:
                with self.assertRaises(w.TransitionRefused, msg=(a, b)):
                    w._check_transition(a, b)
        with self.assertRaises(w.TransitionRefused):
            w._check_transition('taken', 'bogus')

    def test_full_lifecycle(self):
        row = self.store.claim(REPO, 7, 'codex', 'codex', now=1000.0)
        self.assertEqual(row['state'], w.CLAIM_PENDING)
        self.assertEqual(self.store.advance(REPO, 7, 'codex', w.TAKEN, now=1001.0)['state'], w.TAKEN)
        self.store.advance(REPO, 7, 'codex', w.SAVE_PENDING, now=1002.0)
        row = self.store.advance(REPO, 7, 'codex', w.TAKEN, now=1003.0, head_sha='b' * 40)
        self.assertEqual(row['head_sha'], 'b' * 40)
        self.store.advance(REPO, 7, 'codex', w.FINISH_PENDING, now=1004.0)
        self.assertEqual(self.store.advance(REPO, 7, 'codex', w.FINISHED, now=1005.0, pull=12)['state'], w.FINISHED)
        self.assertEqual(self.store.mark_merged(REPO, 7, now=1006.0)['state'], w.MERGED)
        self.assertEqual(self.store.release(REPO, 7, now=1007.0)['state'], w.RELEASED)
        self.assertEqual(self.store.issue(REPO, 7)['pull'], 12)

    def test_handoff_and_refused_db_transitions(self):
        self.taken()
        with self.assertRaises(w.TransitionRefused):
            self.store.advance(REPO, 7, 'codex', w.FINISHED, now=1001.0)  # taken -> finished hors table
        self.store.advance(REPO, 7, 'codex', w.FINISH_PENDING, now=1001.0)
        self.assertEqual(self.store.advance(REPO, 7, 'codex', w.HANDOFF, now=1002.0)['state'], w.HANDOFF)
        with self.assertRaises(w.TransitionRefused):
            self.store.mark_merged(REPO, 7, now=1003.0)  # handoff -> merged hors table
        with self.assertRaises(w.TransitionRefused):
            self.store.advance(REPO, 7, 'codex', w.TAKEN, now=1003.0)
        with self.assertRaises(w.WorkError):
            self.store.advance(REPO, 7, 'codex', w.RELEASED, now=1003.0, lease_until=1)  # champ non modifiable

    def test_failure_returns_to_previous_state(self):
        self.store.claim(REPO, 7, 'codex', 'codex', now=1000.0)
        self.assertEqual(self.store.fail(REPO, 7, 'codex', now=1001.0)['state'], w.RELEASED)
        self.taken(now=1002.0)
        self.store.advance(REPO, 7, 'codex', w.SAVE_PENDING, now=1003.0)
        self.assertEqual(self.store.fail(REPO, 7, 'codex', now=1004.0)['state'], w.TAKEN)
        self.store.advance(REPO, 7, 'codex', w.FINISH_PENDING, now=1005.0)
        self.assertEqual(self.store.fail(REPO, 7, 'codex', now=1006.0)['state'], w.TAKEN)
        with self.assertRaises(w.TransitionRefused):
            self.store.fail(REPO, 7, 'codex', now=1007.0)  # taken n'est pas un etat pending

    def test_unknown_issue(self):
        with self.assertRaises(w.UnknownIssue):
            self.store.advance(REPO, 99, 'codex', w.TAKEN)
        with self.assertRaises(w.UnknownIssue):
            self.store.release(REPO, 99)


class OwnershipAndLeaseTest(Base):
    def handoff(self, now=1000.0):
        self.taken(now=now)
        self.store.advance(REPO, 7, 'codex', w.FINISH_PENDING, now=now)
        self.store.advance(REPO, 7, 'codex', w.HANDOFF, now=now, head_sha='e' * 40)

    def test_handoff_is_claimable_by_another_actor_without_waiting_lease(self):
        self.handoff()
        row = self.store.claim(REPO, 7, 'claude', 'claude-code', now=1001.0)  # bail encore valide
        self.assertEqual((row['state'], row['actor'], row['harness'], row['already'], row['head_sha']),
                         (w.CLAIM_PENDING, 'claude', 'claude-code', False, None))
        self.assertEqual(row['lease_until'], 1101.0)

    def test_handoff_is_claimable_by_previous_owner(self):
        self.handoff()
        row = self.store.claim(REPO, 7, 'codex', 'codex', now=1001.0)
        self.assertEqual((row['state'], row['already']), (w.CLAIM_PENDING, False))
        self.assertEqual(self.store.advance(REPO, 7, 'codex', w.TAKEN, now=1002.0)['state'], w.TAKEN)

    def test_other_actor_gets_fixed_refusal(self):
        self.taken()
        with self.assertRaises(w.IssueTaken) as ctx:
            self.store.claim(REPO, 7, 'claude', 'claude-code', now=1050.0)
        self.assertEqual(str(ctx.exception), 'issue déjà prise par codex')
        with self.assertRaises(w.IssueTaken):
            self.store.advance(REPO, 7, 'claude', w.SAVE_PENDING, now=1050.0)

    def test_owner_reclaim_renews_without_changing_state(self):
        self.taken()
        row = self.store.claim(REPO, 7, 'codex', 'codex', now=1050.0)
        self.assertTrue(row['already'])
        self.assertEqual((row['state'], row['lease_until']), (w.TAKEN, 1150.0))

    def test_lease_renewed_on_success_only(self):
        self.taken(now=1000.0)
        self.assertEqual(self.store.issue(REPO, 7)['lease_until'], 1100.0)
        self.store.advance(REPO, 7, 'codex', w.SAVE_PENDING, now=1050.0)
        self.assertEqual(self.store.issue(REPO, 7)['lease_until'], 1100.0)  # debut d'operation : pas de renouvellement
        self.store.fail(REPO, 7, 'codex', now=1060.0)
        self.assertEqual(self.store.issue(REPO, 7)['lease_until'], 1100.0)  # echec : pas de renouvellement
        self.store.advance(REPO, 7, 'codex', w.SAVE_PENDING, now=1070.0)
        self.store.advance(REPO, 7, 'codex', w.TAKEN, now=1080.0)
        self.assertEqual(self.store.issue(REPO, 7)['lease_until'], 1180.0)  # save reussi
        self.assertEqual(self.store.touch(REPO, 7, 'codex', now=1090.0)['lease_until'], 1190.0)

    def test_lease_boundary_is_strict(self):
        self.taken(now=1000.0)  # bail jusqu'a 1100
        with self.assertRaises(w.IssueTaken):
            self.store.claim(REPO, 7, 'claude', 'claude-code', now=1100.0)
        self.assertEqual(self.store.gc(now=1100.0), [])
        self.store.advance(REPO, 7, 'codex', w.SAVE_PENDING, now=1100.0)  # encore valide a la borne
        with self.assertRaises(w.LeaseExpired):
            self.store.advance(REPO, 7, 'codex', w.TAKEN, now=1100.5)

    def test_expired_lease_takeover_goes_through_released(self):
        self.taken(now=1000.0)
        row = self.store.claim(REPO, 7, 'claude', 'claude-code', now=1200.0)
        self.assertEqual((row['state'], row['actor'], row['harness'], row['branch']),
                         (w.CLAIM_PENDING, 'claude', 'claude-code', None))
        with self.assertRaises(w.IssueTaken):
            self.store.advance(REPO, 7, 'codex', w.SAVE_PENDING, now=1201.0)

    def test_gc_releases_only_expired_leases_never_on_missing_commit(self):
        self.taken(now=1000.0)  # head_sha NULL, bail valide
        self.store.claim(REPO, 8, 'claude', 'claude-code', now=900.0)
        self.store.advance(REPO, 8, 'claude', w.TAKEN, now=900.0, head_sha='c' * 40)  # commit, bail expire a 1000
        self.assertEqual(self.store.gc(now=1050.0), [(REPO, 8)])
        self.assertEqual(self.store.issue(REPO, 7)['state'], w.TAKEN)
        self.assertEqual(self.store.issue(REPO, 8)['state'], w.RELEASED)
        self.assertEqual(self.store.gc(now=1050.0), [])

    def test_gc_releases_every_active_state(self):
        for state in w.ACTIVE_STATES:
            self.store.claim(REPO, 7, 'codex', 'codex', now=1000.0)
            self.force_state(state, lease_until=1000.0)
            self.assertEqual(self.store.gc(now=2000.0), [(REPO, 7)], state)
            self.assertEqual(self.store.issue(REPO, 7)['state'], w.RELEASED)

    def test_concurrent_claim_between_processes_single_winner(self):
        for attempt in range(3):
            number_path = os.path.join(self.dir, 'race-%d.sqlite' % attempt)
            w.WorkStore(number_path).close()
            barrier, queue = CTX.Barrier(2), CTX.Queue()
            procs = [CTX.Process(target=_claim_worker, args=(number_path, a, a + '-h', barrier, queue))
                     for a in ('codex', 'claude')]
            for proc in procs:
                proc.start()
            results = [queue.get(timeout=30) for _ in procs]
            for proc in procs:
                proc.join(30)
                self.assertEqual(proc.exitcode, 0)
            kinds = sorted(r[0] for r in results)
            self.assertEqual(kinds, ['IssueTaken', 'ok'], results)
            winner = [r for r in results if r[0] == 'ok'][0][1]
            loser = [r for r in results if r[0] != 'ok'][0]
            self.assertEqual(loser[2], 'issue déjà prise par %s-h' % winner)
            store = w.WorkStore(number_path)
            self.assertEqual(store.issue(REPO, 7)['actor'], winner)
            store.close()


class IdempotenceTest(Base):
    def test_replay_returns_recorded_result(self):
        self.assertEqual(self.store.begin_op('codex', 'k1', 'save', {'b': 1, 'a': 2}, REPO, 7, now=1.0),
                         {'status': 'new'})
        self.assertEqual(self.store.begin_op('codex', 'k1', 'save', {'a': 2, 'b': 1})['status'], 'pending')
        self.store.finish_op('codex', 'k1', 'succeeded', {'head_sha': 'd' * 40}, now=2.0)
        self.assertEqual(self.store.begin_op('codex', 'k1', 'save', {'a': 2, 'b': 1}),
                         {'status': 'succeeded', 'result': {'head_sha': 'd' * 40}})
        self.assertEqual(self.store.begin_op('claude', 'k1', 'save', {'x': 1})['status'], 'new')  # cle par acteur

    def test_different_args_or_op_refused(self):
        self.store.begin_op('codex', 'k1', 'save', {'a': 1})
        with self.assertRaises(w.IdempotencyConflict):
            self.store.begin_op('codex', 'k1', 'save', {'a': 2})
        with self.assertRaises(w.IdempotencyConflict):
            self.store.begin_op('codex', 'k1', 'finish', {'a': 1})

    def test_finish_op_rules(self):
        with self.assertRaises(w.UnknownOperation):
            self.store.finish_op('codex', 'nope', 'succeeded')
        with self.assertRaises(w.WorkError):
            self.store.begin_op('codex', 'k', 'save', {1, 2})  # non serialisable
        self.store.begin_op('codex', 'k1', 'save', {})
        with self.assertRaises(w.WorkError):
            self.store.finish_op('codex', 'k1', 'pending')
        self.store.finish_op('codex', 'k1', 'unknown')
        self.assertEqual(self.store.begin_op('codex', 'k1', 'save', {})['status'], 'unknown')
        with self.assertRaises(w.TransitionRefused):
            self.store.finish_op('codex', 'k1', 'unknown')
        self.store.finish_op('codex', 'k1', 'failed', {'reason': 'x'})
        self.store.finish_op('codex', 'k1', 'failed', {'reason': 'x'})  # rejeu identique
        with self.assertRaises(w.IdempotencyConflict):
            self.store.finish_op('codex', 'k1', 'succeeded', {'reason': 'y'})

    def test_crash_between_begin_and_finish_leaves_pending(self):
        proc = CTX.Process(target=_crash_worker, args=(self.path,))
        proc.start()
        proc.join(30)
        self.assertEqual(proc.exitcode, 1)
        fresh = w.WorkStore(self.path)
        self.assertEqual(fresh.op('codex', 'k-crash')['state'], 'pending')
        self.assertEqual(fresh.begin_op('codex', 'k-crash', 'save', {'message': 'wip'}),
                         {'status': 'pending', 'result': None})
        fresh.close()


class LockTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.common = os.path.join(self.tmp.name, 'git-common')
        os.mkdir(self.common)

    def tearDown(self):
        self.tmp.cleanup()

    def test_busy_between_processes(self):
        held, release = CTX.Event(), CTX.Event()
        proc = CTX.Process(target=_lock_worker, args=(self.common, held, release))
        proc.start()
        try:
            self.assertTrue(held.wait(30))
            with self.assertRaises(w.OperationBusy) as ctx:
                with w.operation_lock(self.common):
                    pass
            self.assertEqual(str(ctx.exception), 'une autre opération est en cours, réessaie dans une minute')
        finally:
            release.set()
            proc.join(30)
        self.assertEqual(proc.exitcode, 0)
        with w.operation_lock(self.common):  # libere
            pass
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.common, w.LOCK_NAME)).st_mode), 0o600)

    def test_invalid_common_dir_and_symlink(self):
        for bad in ('relative', os.path.join(self.tmp.name, 'missing')):
            with self.assertRaises(w.WorkError) as ctx:
                with w.operation_lock(bad):
                    pass
            self.assertNotIn(self.tmp.name, str(ctx.exception))
        os.symlink(os.path.join(self.tmp.name, 'elsewhere'), os.path.join(self.common, w.LOCK_NAME))
        with self.assertRaises(w.WorkError) as ctx:
            with w.operation_lock(self.common):
                pass
        self.assertNotIn(self.tmp.name, str(ctx.exception))
        link = os.path.join(self.tmp.name, 'link-dir')
        os.symlink(self.common, link)
        with self.assertRaises(w.WorkError):
            with w.operation_lock(link):
                pass


class FileModeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_modes(self):
        path = os.path.join(self.tmp.name, 'state', 'gh-work.sqlite')
        w.WorkStore(path).close()
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode), 0o700)

    def test_refusals_without_private_path(self):
        cases = []
        shared = os.path.join(self.tmp.name, 'shared')
        os.mkdir(shared, 0o755)
        os.chmod(shared, 0o755)
        cases.append(os.path.join(shared, 'gh-work.sqlite'))
        private = os.path.join(self.tmp.name, 'private')
        os.mkdir(private, 0o700)
        os.symlink(os.path.join(private, 'target'), os.path.join(private, 'link.sqlite'))
        cases.append(os.path.join(private, 'link.sqlite'))
        loose = os.path.join(private, 'loose.sqlite')
        with open(loose, 'w'):
            pass
        os.chmod(loose, 0o644)
        cases.append(loose)
        real = os.path.join(self.tmp.name, 'real')
        os.mkdir(real, 0o700)
        os.symlink(real, os.path.join(self.tmp.name, 'dirlink'))
        cases.append(os.path.join(self.tmp.name, 'dirlink', 'gh-work.sqlite'))
        for path in cases:
            with self.assertRaises(w.StoreError, msg=path) as ctx:
                w.WorkStore(path)
            self.assertNotIn(self.tmp.name, str(ctx.exception))
        self.assertFalse(os.path.exists(os.path.join(private, 'target')))

    def test_invalid_lease(self):
        with self.assertRaises(w.WorkError):
            w.WorkStore(os.path.join(self.tmp.name, 's', 'db'), lease_seconds=0)


class MigrationTest(unittest.TestCase):
    """Registre anterieur sans perimeter_json : colonne ajoutee a l'ouverture, idempotent."""

    def test_ajout_colonne_idempotent(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            directory = os.path.join(tmp, 'state')
            os.mkdir(directory, 0o700)
            path = os.path.join(directory, 'gh-work.sqlite')
            old = sqlite3.connect(path)
            old.execute(w.SCHEMA[0].replace(' perimeter_json TEXT,', ''))
            old.execute("INSERT INTO work_issues (repo, number, actor, harness, state, lease_until, created_at, "
                        "updated_at) VALUES (?, 7, 'codex', 'codex', ?, 2000, 1000, 1000)", (REPO, w.TAKEN))
            old.commit()
            old.close()
            os.chmod(path, 0o600)
            for _ in range(2):
                store = w.WorkStore(path)
                try:
                    cols = [r[1] for r in store.db.execute('PRAGMA table_info(work_issues)')]
                    self.assertEqual(cols.count('perimeter_json'), 1)
                    self.assertIsNone(store.issue(REPO, 7)['perimeter_json'])
                finally:
                    store.close()

    def test_reprise_par_un_autre_acteur_efface_le_perimetre(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = w.WorkStore(os.path.join(tmp, 'state', 'gh-work.sqlite'), lease_seconds=100)
            try:
                store.claim(REPO, 7, 'codex', 'codex', now=1000.0)
                store.advance(REPO, 7, 'codex', w.TAKEN, now=1000.0, perimeter_json='{"allowed": [], "prohibited": []}')
                row = store.claim(REPO, 7, 'claude', 'claude', now=5000.0)  # bail expire
                self.assertIsNone(row['perimeter_json'])
            finally:
                store.close()


if __name__ == '__main__':
    unittest.main()
