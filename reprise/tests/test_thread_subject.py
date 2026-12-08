"""Tests des sujets on-device (#393). Le spawn du helper est toujours simulé."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock
import sys
import importlib.util

sys.path.insert(0, str(Path(__file__).parents[1]))
spec = importlib.util.spec_from_file_location('private_search', Path(__file__).parents[1] / 'private_search.py')
ps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ps)
spec2 = importlib.util.spec_from_file_location('thread_subject', Path(__file__).parents[1] / 'thread_subject.py')
ts = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(ts)


OK = {
    'available': True,
    'format': 'thread-subject-v1',
    'subject': "Migration du schéma SQLite de l'index",
    'status': 'en_cours',
    'confidence': 0.8,
}
TEXT = "Corriger la migration sqlite de l'index privé\n\nla colonne updated manque\n\nmigration sqlite terminée"


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        import sqlite3
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        ps.schema(self.db)
        self.addCleanup(self.db.close)
        self.db.execute("INSERT OR REPLACE INTO documents ('id','digest','title','provider','text','embedding','updated','subject','subject_source','subject_digest','subject_version','generated_at') VALUES ('claude:a','d1','New chat','claude',?,NULL,0,NULL,NULL,NULL,NULL,NULL)", (TEXT,))
        self.db.commit()
        self.clock = Clock()

    def refresh(self, spawn, ids=('claude:a',), **kw):
        with mock.patch.object(ts, '_spawn', spawn):
            return ts.refresh_subjects(self.db, list(ids), clock=self.clock, **kw)

    def row(self):
        return self.db.execute("SELECT * FROM documents WHERE id='claude:a'").fetchone()


class GenerationTest(Base):
    def test_model_ok(self):
        spawn = mock.Mock(return_value=dict(OK))
        done = self.refresh(spawn)
        self.assertEqual(spawn.call_count, 1)
        payload = spawn.call_args[0][0]
        self.assertEqual(payload['prompt_format'], 'thread-subject-v1')
        size = len(payload['title']) + len(payload['first_message']) + len(payload['last_message'])
        self.assertLessEqual(size, ts.INPUT_BUDGET)
        self.assertEqual(done[0]['status'], 'en_cours')
        r = self.row()
        self.assertEqual(r[ps.columns()['subject']], OK['subject'])
        self.assertEqual(r[ps.columns()['subject_source']], 'model')
        self.assertEqual(r[ps.columns()['subject_version']], ts.SUBJECT_VERSION)
        self.assertEqual(r[2], 'New chat')  # titre source jamais écrasé (index 2)

    def test_model_output_sanitized(self):
        bad = dict(OK, subject='Sujet : « ' + 'x ' * 60 + '»', status='nimporte', confidence=7)
        done = self.refresh(mock.Mock(return_value=bad))
        self.assertLessEqual(len(done[0]['subject']), ts.MAX_SUBJECT)
        self.assertFalse(done[0]['subject'].lower().startswith('sujet'))
        self.assertEqual(done[0]['status'], 'inconnu')
        self.assertEqual(done[0]['confidence'], 1.0)

    def test_unavailable_falls_back_to_extractive(self):
        resp = {'available': False, 'reason': 'guardrail'}
        done = self.refresh(mock.Mock(return_value=resp))
        self.assertEqual(done[0]['source'], 'extractive')
        self.assertEqual(done[0]['reason'], 'guardrail')
        terms = self.row()[ps.columns()['subject']].split(' : ', 1)[-1].split(', ')
        self.assertLessEqual(len(terms), 4)
        self.assertIn('sqlite', terms)

    def test_extractive_without_verb_uses_terms_only(self):
        out = ts.extractive('New chat', ["la base sqlite de l'index", 'index sqlite chiffré'])
        self.assertEqual(out['source'], 'extractive')
        self.assertNotIn(' : ', out['subject'])
        self.assertLessEqual(len(out['subject'].split(', ')), 4)

    def test_extractive_terms_are_discriminant(self):
        df, n = {'migration': 9, 'sqlite': 9, 'chiffrement': 1}, 10
        out = ts.extractive('', ['Corriger migration sqlite chiffrement'], df, n)
        self.assertEqual(out['subject'].split(' : ')[1].split(', ')[0], 'chiffrement')

    def test_helper_missing_never_raises_and_short_circuits(self):
        self.db.execute("INSERT OR REPLACE INTO documents ('id','digest','title','provider','text','embedding','updated','subject','subject_source','subject_digest','subject_version','generated_at') VALUES ('codex:c','d2','New chat','codex',?,NULL,0,NULL,NULL,NULL,NULL,NULL)",
                        ('Ajouter un test de debounce\n\ndebounce ok',))
        self.db.commit()
        spawn = mock.Mock(side_effect=FileNotFoundError('helper absent'))
        done = self.refresh(spawn, ids=('claude:a', 'codex:c'))
        self.assertEqual(spawn.call_count, 1)  # short-circuit : une seule échéance par appel
        self.assertEqual([d['source'] for d in done], ['extractive', 'extractive'])
        self.assertEqual(done[0]['reason'], 'helper:helper absent')
        self.assertEqual(done[1]['reason'], 'skipped_after_helper_failure')

    def test_content_refusal_does_not_short_circuit(self):
        self.db.execute("INSERT OR REPLACE INTO documents ('id','digest','title','provider','text','embedding','updated','subject','subject_source','subject_digest','subject_version','generated_at') VALUES ('codex:c','d2','New chat','codex',?,NULL,0,NULL,NULL,NULL,NULL,NULL)",
                        ('Ajouter un test de debounce',))
        self.db.commit()
        spawn = mock.Mock(return_value={'available': False, 'reason': 'guardrail'})
        self.refresh(spawn, ids=('claude:a', 'codex:c'))
        self.assertEqual(spawn.call_count, 2)

    def test_unexpected_exception_never_raises(self):
        done = self.refresh(mock.Mock(side_effect=RuntimeError('boom')))
        self.assertEqual(done[0]['source'], 'extractive')
        self.assertEqual(done[0]['reason'], 'error:RuntimeError')

    def test_raw_when_nothing_extractable(self):
        self.db.execute("INSERT OR REPLACE INTO documents ('id','digest','title','provider','text','embedding','updated','subject','subject_source','subject_digest','subject_version','generated_at') VALUES ('codex:e','d3','??','codex','le la de',NULL,0,NULL,NULL,NULL,NULL,NULL)")
        self.db.commit()
        done = self.refresh(mock.Mock(return_value={'available': False}), ids=('codex:e',))
        self.assertEqual(done[0]['source'], 'raw')  # aucun terme ni verbe exploitable
        self.assertEqual(done[0]['subject'], '??')

    def test_timeout_is_infrastructure_failure(self):
        spawn = mock.Mock(side_effect=subprocess.TimeoutExpired('cmd', 20))
        done = self.refresh(spawn)
        self.assertEqual(done[0]['reason'], 'timeout')

    def test_max_n_is_clamped_to_contract(self):
        self.db.execute("INSERT OR REPLACE INTO documents ('id','digest','title','provider','text','embedding','updated','subject','subject_source','subject_digest','subject_version','generated_at') VALUES ('codex:c','d2','New chat','codex',?,NULL,0,NULL,NULL,NULL,NULL,NULL)", ('Ajouter un test de debounce\n\ndebounce ok',))
        self.db.commit()
        spawn = mock.Mock(return_value=dict(OK))
        self.refresh(spawn, ids=('claude:a', 'codex:c'), max_n=100)
        self.assertEqual(spawn.call_count, 2)  # 2 fils éligibles, mais le plafond 3 n'ouvre aucune porte

    def test_stale_digest_is_not_overwritten(self):
        # Un autre processus change le texte pendant la génération : on n'écrit pas.
        def racing(payload):
            self.db.execute("UPDATE documents SET text='changé entre-temps', digest='d2' WHERE id='claude:a'")
            self.db.commit()
            return dict(OK)
        with mock.patch.object(ts, 'store', wraps=ts.store) as store:
            done = self.refresh(racing)
        store.assert_not_called()
        self.assertEqual(done, [])

    def test_badly_typed_title_never_raises(self):
        for title in (None, 123, {}, ['x']):
            out = ts.raw(title)
            self.assertEqual(out['source'], 'raw')
            self.assertIsInstance(out['subject'], str)


class CacheTest(Base):
    def test_idempotent_when_digest_unchanged(self):
        self.refresh(mock.Mock(return_value=dict(OK)))
        self.clock.t += 10 * ts.DEBOUNCE_SECONDS
        spawn = mock.Mock(return_value=dict(OK))
        self.assertEqual(self.refresh(spawn), [])
        self.assertEqual(spawn.call_count, 0)

    def test_debounce_then_regenerate(self):
        self.refresh(mock.Mock(return_value=dict(OK)))
        self.db.execute("UPDATE documents SET text=?, digest='d1b' WHERE id='claude:a'", (TEXT + '\n\nnouveau tour',))
        self.db.commit()
        spawn = mock.Mock(return_value=dict(OK, subject='Nouveau sujet'))
        self.clock.t += ts.DEBOUNCE_SECONDS - 1
        self.refresh(spawn)
        self.assertEqual(spawn.call_count, 0)  # digest changé mais < 10 min
        self.clock.t += 2
        self.refresh(spawn)
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(self.row()[ps.columns()['subject']], 'Nouveau sujet')

    def test_version_bump_regenerates(self):
        self.refresh(mock.Mock(return_value=dict(OK)))
        self.clock.t += ts.DEBOUNCE_SECONDS + 1
        spawn = mock.Mock(return_value=dict(OK))
        with mock.patch.object(ts, 'SUBJECT_VERSION', ts.SUBJECT_VERSION + 1):
            self.refresh(spawn)
        self.assertEqual(spawn.call_count, 1)

    def test_force_ignores_cache(self):
        self.refresh(mock.Mock(return_value=dict(OK)))
        spawn = mock.Mock(return_value=dict(OK))
        self.refresh(spawn, force=True)
        self.assertEqual(spawn.call_count, 1)


class SchemaTest(Base):
    def test_subject_columns_present(self):
        cols = {r[1] for r in self.db.execute('PRAGMA table_info(documents)')}
        for c in ('subject', 'subject_source', 'subject_digest', 'subject_version', 'generated_at'):
            self.assertIn(c, cols)


if __name__ == '__main__':
    unittest.main()
