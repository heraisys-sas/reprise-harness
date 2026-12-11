import sys
import importlib.util
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).parents[1]))

spec = importlib.util.spec_from_file_location('analysis', Path(__file__).parents[1] / 'local_analysis.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

class AnalysisTests(unittest.TestCase):
    def test_requires_exact_evidence(self):
        value = module.validate('{"status":"partial","reason":"Tests manquants","evidence":"Tests non exécutés"}', 'Tests non exécutés')
        self.assertEqual(value['status'], 'partial')
        with self.assertRaises(ValueError):
            module.validate('{"status":"probable_failure","reason":"Inventé","evidence":"échec"}', 'Tout va bien')

    def test_schema_constrains_status_to_labels(self):
        # #427 : sans enum, le modèle Apple répondait « success » et bloquait l'analyse une heure.
        import json
        schema = json.loads((Path(__file__).parents[1] / 'verdict-schema.json').read_text())
        self.assertEqual(sorted(schema['properties']['status']['enum']), sorted(module.LABELS))
        self.assertEqual(sorted(schema['required']), ['evidence', 'reason', 'status'])

    def test_invalid_status_and_missing_fields(self):
        for raw in ['{}', '{"status":"restart"}', 'pas du JSON']:
            with self.assertRaises((ValueError, KeyError)):
                module.validate(raw, 'source')

    def test_candidates_survives_sqlite_error_and_broken_symlinks(self):
        import json, os, sqlite3, tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            codex_dir = home / '.codex'
            codex_dir.mkdir()
            (codex_dir / 'state_5.sqlite').write_text('not a sqlite db')
            claude_proj = home / '.claude/projects/p1'
            claude_proj.mkdir(parents=True)
            (claude_proj / 'broken.jsonl').symlink_to(home / 'missing-target.jsonl')
            valid = claude_proj / 'good.jsonl'
            valid.write_text(json.dumps({
                'type': 'assistant',
                'message': {'stop_reason': 'end_turn', 'content': [{'type': 'text', 'text': 'Analyse ok'}]},
            }) + '\n')
            with mock.patch.object(module.Path, 'home', return_value=home):
                found = list(module.candidates())
            self.assertEqual([item['id'] for item in found], ['good'])
