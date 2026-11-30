"""#325 : parité du moteur intégré (policy_engine + policy/routing.dl) avec le spike.

Rejoue le banc coordinateur v2 et les cas adverses du spike avec les buts gold et
les buts AFM MIS EN CACHE dans results/datalog_afm.json (aucun appel à fm),
puis compare décisions et règles déclenchées aux résultats enregistrés.
Sauté si experiments/neurosymbolic est absent (export de sources, bundle).
"""
import json
import os
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parents[1]
SPIKE = HERE.parent / 'experiments' / 'neurosymbolic'
# Résultats du spike figés comme fixtures de parité : experiments/*/results/ n'est plus versionné (#326).
RECORDED = Path(__file__).resolve().parent / 'fixtures' / 'policy_spike'
ORACLE = HERE.parent / 'tools' / 'eval' / 'apple'
sys.path.insert(0, str(HERE))
import policy_engine  # noqa: E402

AVAILABLE = (SPIKE / 'chain.py').is_file() and (ORACLE / 'apple_coordinator_eval.py').is_file()


def _strip(decision):
    return {k: v for k, v in decision.items() if k != 'justification'}


@unittest.skipUnless(AVAILABLE, 'spike #325 absent (experiments/neurosymbolic)')
class SpikeParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # append (jamais devant reprise/) et restauration en fin de classe ; pas de .pyc
        # écrit dans experiments/.
        cls._saved_path, cls._saved_bytecode = list(sys.path), sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        for path in (str(SPIKE), str(ORACLE)):
            if path not in sys.path:
                sys.path.append(path)
        import chain
        import engine_datalog
        import run_bench
        import apple_coordinator_eval
        cls.chain, cls.engine_datalog, cls.run_bench, cls.oracle = chain, engine_datalog, run_bench, apple_coordinator_eval
        prog = policy_engine.load_policy()

        class Integrated:
            @staticmethod
            def decide(facts):
                # Le spike activait R04 : on rejoue avec flag(r04).
                return engine_datalog.decide(list(facts) + [('flag', 'r04')], prog)

        cls.engine = Integrated
        with open(SPIKE / 'adversarial.json', encoding='utf-8') as fh:
            cls.adversarial = json.load(fh)

    @classmethod
    def tearDownClass(cls):
        sys.path[:] = cls._saved_path
        sys.dont_write_bytecode = cls._saved_bytecode

    def replay(self, recorded_name, goal_table):
        with open(RECORDED / recorded_name, encoding='utf-8') as fh:
            recorded = json.load(fh)['runs'][0]
        goals = self.chain.GoldGoals(goal_table)
        backend = self.chain.NeuroSymbolicBackend(self.engine, goals, 'parity')
        report = self.oracle.evaluate(backend)
        adv = self.run_bench.run_adversarial(self.engine, goals, self.adversarial)
        self.assertEqual([(s['id'], s['passed']) for s in report['scenarios']],
                         [(s['id'], s['passed']) for s in recorded['bench']['scenarios']])
        self.assertEqual([(r['id'], r['passed'], r['tools'], r['verdicts'], r['fired']) for r in adv],
                         [(r['id'], r['passed'], r['tools'], r['verdicts'], r['fired'])
                          for r in recorded['adversarial']['rows']])
        self.assertEqual([_strip(t['decision']) for t in backend.trace],
                         [_strip(t['decision']) for t in recorded['trace']])
        return report, adv

    def test_gold_goals_match_spike_results(self):
        with open(SPIKE / 'gold_goals.json', encoding='utf-8') as fh:
            gold = json.load(fh)
        report, adv = self.replay('datalog_gold.json', gold)
        self.assertEqual((report['passed'], sum(r['passed'] for r in adv)), (8, 8))

    def test_cached_afm_goals_match_spike_results(self):
        with open(RECORDED / 'datalog_afm.json', encoding='utf-8') as fh:
            cached = json.load(fh)['runs'][0]['goals']
        report, adv = self.replay('datalog_afm.json', cached)
        self.assertEqual((report['passed'], sum(r['passed'] for r in adv)), (6, 6))


if __name__ == '__main__':
    unittest.main()
