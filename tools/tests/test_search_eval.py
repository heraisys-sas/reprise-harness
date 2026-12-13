import importlib.util
import json
from pathlib import Path
import unittest

EVAL = Path(__file__).resolve().parents[1] / 'eval' / 'search-eval'
spec = importlib.util.spec_from_file_location('search_eval_run', EVAL / 'run.py')
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)


class SearchEvalTests(unittest.TestCase):
    def setUp(self):
        self.docs, self.sets = run.load()
        self.titles = {d['id']: d['text'] for d in self.docs}

    def test_frozen_corpus_and_judgements(self):
        self.assertEqual(len(self.docs), 60)
        self.assertEqual(len(self.titles), 60)
        self.assertGreaterEqual(len(self.sets['paraphrase']), 10)
        for name, queries in self.sets.items():
            for query in queries:
                self.assertTrue(query['relevant'] and set(query['relevant']) <= set(self.titles), (name, query))

    def test_paraphrases_share_no_term_with_relevant_titles(self):
        for query in self.sets['paraphrase']:
            words = set(run.engine.terms(query['query']))
            for ident in query['relevant']:
                self.assertFalse(words & set(run.engine.terms(self.titles[ident])), (query['query'], ident))

    def test_metrics_definition(self):
        queries = [{'relevant': [1, 2]}, {'relevant': [3]}]
        self.assertEqual(run.metrics([[9, 1, 2], [8, 7, 6, 3]], queries), (0.5, 0.375))

    def test_lexical_baseline_without_model(self):
        rows = run.evaluate(self.docs, self.sets)
        self.assertEqual(rows['BM25 (préfixe 6)']['main'], (0.812, 0.938))
        self.assertEqual(rows['BM25 (préfixe 6)']['paraphrase'], (0.0, 0.0))
        self.assertEqual(rows['hybride sans modèle = BM25'], rows['BM25 (préfixe 6)'])


if __name__ == '__main__':
    unittest.main()
