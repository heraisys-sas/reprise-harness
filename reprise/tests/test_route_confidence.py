"""#325 : confiance par route (fiabilité seule, Beta décroissante, borne basse, hystérésis)."""
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import route_confidence as rc  # noqa: E402
import routing_events  # noqa: E402

H = rc.DEFAULT_HALF_LIFE_S


class EstimateTests(unittest.TestCase):
    def test_no_history_is_unknown_never_invented(self):
        est = rc.estimate([], now=1e6)
        self.assertEqual((est['state'], est['trials'], est['lower'], est['mean'], est['last_seen']),
                         ('unknown', 0, None, None, None))
        self.assertEqual(rc.fact('codex', est), ('reliability', 'codex', 'unknown', 0, 0, 0.0, 'none', 'none'))

    def test_minimum_effective_sample_is_five(self):
        est = rc.estimate([(i, True) for i in range(4)], now=4)
        est = rc.estimate([(0, True)] * 4, now=0)
        self.assertEqual((est['state'], est['successes'], est['trials']), ('unknown', 4, 4))
        self.assertIsNotNone(est['lower'])
        self.assertNotEqual(rc.estimate([(i, True) for i in range(8)], now=8)['state'], 'unknown')

    def test_lower_bound_not_mean_drives_the_state(self):
        # 6 succès sur 6 : moyenne 0,875 mais borne basse 10 % ≈ 0,72 -> reliable ;
        # 5 sur 5 : borne 0,68 < 0,7 -> pas encore reliable (bande d'hystérésis).
        est5 = rc.estimate([(0, True)] * 5, now=0)
        self.assertGreater(est5['mean'], 0.8)
        self.assertEqual(est5['state'], 'uncertain')
        self.assertEqual(rc.estimate([(0, True)] * 6, now=0)['state'], 'reliable')
        self.assertAlmostEqual(rc.beta_quantile(6, 1, 0.1), 0.1 ** (1 / 6), places=6)

    def test_hysteresis_enter_point_seven_exit_point_six(self):
        obs = [(0, True)] * 12
        self.assertEqual(rc.estimate(obs, now=0)['state'], 'reliable')
        # Quelques échecs : la borne passe sous 0,7 mais reste >= 0,6 -> toujours reliable.
        mixed = obs + [(0, False)] * 3
        est = rc.estimate(mixed, now=0)
        self.assertLess(est['lower'], 0.7)
        self.assertGreaterEqual(est['lower'], 0.6)
        self.assertEqual(est['state'], 'reliable')
        # Mêmes comptes atteints depuis « unreliable » (échecs d'abord) : reste unreliable.
        fresh = [(0, False)] * 3 + [(0, True)] * 12
        est2 = rc.estimate(fresh, now=0)
        self.assertEqual(est2['lower'], est['lower'])
        self.assertEqual(est2['state'], 'unreliable')
        many_failures = obs + [(0, False)] * 6
        self.assertEqual(rc.estimate(many_failures, now=0)['state'], 'unreliable')

    def test_exponential_decay_and_parameterised_half_life(self):
        old_failures = [(0, False)] * 10
        recent = [(20 * H + i, True) for i in range(8)]
        est = rc.estimate(old_failures + recent, now=20 * H + 8)
        self.assertEqual((est['successes'], est['trials']), (8, 18))
        self.assertLess(est['n_eff'], 8.01)
        self.assertEqual(est['state'], 'reliable')
        # Sans observation récente, le n effectif décroît jusqu'à unknown.
        stale = rc.estimate([(i, True) for i in range(10)], now=3 * H)
        self.assertLess(stale['n_eff'], 5)
        self.assertEqual(stale['state'], 'unknown')
        self.assertEqual(stale['last_seen'], 9.0)
        short = rc.estimate([(i, True) for i in range(10)], now=3 * 3600, half_life_s=3600)
        self.assertLess(short['n_eff'], 1.3)
        with self.assertRaises(ValueError):
            rc.estimate([], now=0, half_life_s=0)

    def test_classification_ignores_availability_and_dispatched(self):
        self.assertTrue(rc.classify('finished'))
        self.assertFalse(rc.classify('timed_out'))
        for state in ('dispatched', 'admitted', 'quota_blocked', 'engine_unavailable', 'billing_unverified', 'busy'):
            self.assertIsNone(rc.classify(state), state)


class HistoryTests(unittest.TestCase):
    def test_history_reads_routing_events(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        db = sqlite3.connect(tmp / 'expert.sqlite')
        self.addCleanup(db.close)
        routing_events.setup(db)
        for state in ('finished', 'dispatched', 'quota_blocked', 'failed'):
            event = routing_events.record(db, 'routed', 'reprise_delegate', 'codex')
            routing_events.finalize(db, event, state)
        ts = db.execute('SELECT MAX(ts) FROM routing_events').fetchone()[0]
        history = rc.history(db, ['codex', 'chatgpt'], now=ts + 1)
        self.assertEqual([ok for _, ok in history['codex']], [True, False])
        self.assertEqual(history['chatgpt'], [])


if __name__ == '__main__':
    unittest.main()
