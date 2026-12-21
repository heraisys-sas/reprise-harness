"""#520 : « Déjà traité ? » — rappel en lecture seule de la mémoire projet."""
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import project_recall as pr


class FakeMemory:
    def __init__(self, facts):
        self.facts = facts
        self.queries = []

    def search_facts(self, project_id, query, limit=50):
        self.queries.append(query)
        return [f for f in self.facts if query in f['text'].casefold()][:limit]


FACTS = [
    {'id': 'a', 'text': 'Le relevé des classements écrivait dans tasks.sqlite', 'updated_at': 1},
    {'id': 'b', 'text': 'Classements : correspondance des modèles posée au setup', 'updated_at': 2},
    {'id': 'c', 'text': 'Logo : cercle et prise française', 'updated_at': 3},
]


class RecallTests(unittest.TestCase):
    def test_keywords_drop_short_and_stop_words(self):
        self.assertEqual(pr.keywords('Pourquoi le relevé des classements ne marche pas ?'), ['relevé', 'classements', 'marche'])

    def test_ranks_by_matched_keywords(self):
        result = pr.recall(FakeMemory(FACTS), 'p', 'relevé des classements cassé')
        self.assertEqual([f['id'] for f in result['facts']], ['a', 'b'])
        self.assertEqual(result['facts'][0]['matched'], ['relevé', 'classements'])

    def test_nothing_found_is_an_empty_list(self):
        self.assertEqual(pr.recall(FakeMemory(FACTS), 'p', 'quantique paramétrique')['facts'], [])

    def test_cli_reports_unavailable_memory_never_empty_success(self):
        out = io.StringIO()
        with mock.patch('orchestrator_memory.Memory', side_effect=ValueError('Coffre Reprise indisponible')), \
             mock.patch('project_recall.state_directory', return_value=Path('/tmp')), mock.patch('sys.stdout', out):
            code = pr.main(ROOT, ['memory-recall', '--project-id', 'x'], stdin=io.StringIO(json.dumps({'text': 'relevé'})))
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue())['status'], 'unavailable')

    def test_cli_ok(self):
        out = io.StringIO()
        pid = '11111111-1111-4111-8111-111111111111'
        with mock.patch('orchestrator_memory.Memory', return_value=FakeMemory(FACTS)), \
             mock.patch('project_recall.state_directory', return_value=Path('/tmp')), mock.patch('sys.stdout', out):
            code = pr.main(ROOT, ['memory-recall', '--project-id', pid], stdin=io.StringIO(json.dumps({'text': 'logo français'})))
        self.assertEqual(code, 0)
        self.assertEqual([f['id'] for f in json.loads(out.getvalue())['facts']], ['c'])


if __name__ == '__main__':
    unittest.main()
