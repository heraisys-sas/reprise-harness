from contextlib import closing
import sys
import importlib.util
from pathlib import Path
import unittest
import json
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).parents[1]))
spec = importlib.util.spec_from_file_location('private_search', Path(__file__).parents[1] / 'private_search.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

class SearchTests(unittest.TestCase):
    def test_embeddings_keep_total_twenty_second_budget(self):
        from unittest.mock import patch
        texts = [f'text-{i}' for i in range(205)]
        calls = []

        def run(args, input, **kwargs):
            batch = json.loads(input)
            calls.append((batch, kwargs['timeout']))
            output = [{'language': 'en', 'vector': [int(text[5:])]} for text in batch]
            return SimpleNamespace(returncode=0, stdout=json.dumps(output))

        with patch.object(module, 'native_binary', return_value=Path('/fake/Embedding')), \
             patch.object(module.time, 'monotonic', side_effect=[0, 0, 5, 21]), \
             patch.object(module.subprocess, 'run', side_effect=run):
            results = module.embeddings(Path('/'), texts)

        self.assertEqual([len(batch) for batch, _ in calls], [100, 100])
        self.assertEqual([timeout for _, timeout in calls], [20, 15])
        self.assertEqual(len(results), len(texts))
        self.assertEqual(results[200:], [{'chunks': None}] * 5)

    def test_search_marks_partial_semantic_coverage(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        import sqlite3
        import sys
        import tempfile
        from types import SimpleNamespace

        @contextmanager
        def in_memory_index(_state):
            db = sqlite3.connect(':memory:')
            try:
                yield db
            finally:
                db.close()

        now = module.time.time()
        snapshot = {'sessions': [
            {'provider': 'codex', 'id': 'with-vector', 'title': 'Has vector', 'label': 'shared topic', 'updated': now},
            {'provider': 'codex', 'id': 'without-vector', 'title': 'No vector', 'label': 'other topic', 'updated': now},
            {'provider': 'codex', 'id': 'different-dimensions', 'title': 'Different dimensions', 'label': 'third topic', 'updated': now},
        ]}

        def fake_embeddings(_root, texts, _binary=None):
            if texts == ['shared topic']:
                return [{'model': 'm', 'revision': 1, 'dimension': 2, 'chunks': [[1.0, 0.0]]}]
            return [
                {'model': 'm', 'revision': 1, 'dimension': 2, 'chunks': [[1.0, 0.0]]},
                {'chunks': None},
                {'model': 'm', 'revision': 1, 'dimension': 2, 'chunks': [[1.0, 0.0, 0.0]]},
            ]

        with tempfile.TemporaryDirectory() as folder, \
             patch.dict(sys.modules, {'detect': SimpleNamespace(scan_all=lambda: snapshot)}), \
             patch.object(module, 'encrypted_index', side_effect=in_memory_index), \
             patch.object(module, 'embeddings', side_effect=fake_embeddings):
            result = module.search(Path(folder), Path('/'), 'shared topic')

        self.assertTrue(result['semantic_available'])
        self.assertTrue(result['semantic_partial'])

    def test_embeddings_batches_preserve_order_and_cardinality(self):
        from unittest.mock import patch
        for count, expected_sizes in ((100, [100]), (101, [100, 1]), (205, [100, 100, 5])):
            with self.subTest(count=count):
                texts = [f'text-{i}' for i in range(count)]
                calls = []

                # Make each result identify its original global input position.
                def run(args, input, **kwargs):
                    batch = json.loads(input)
                    calls.append(batch)
                    output = [{'language': 'en', 'vector': [int(text[5:])]} for text in batch]
                    return SimpleNamespace(returncode=0, stdout=json.dumps(output))

                with patch.object(module, 'native_binary', return_value=Path('/fake/Embedding')), \
                     patch.object(module.subprocess, 'run', side_effect=run):
                    results = module.embeddings(Path('/'), texts)

                self.assertEqual([len(batch) for batch in calls], expected_sizes)
                self.assertEqual([item['vector'] for item in results], [[i] for i in range(count)])
                self.assertEqual(len(results), count)

    def test_embeddings_failure_is_limited_to_middle_batch(self):
        from unittest.mock import patch
        texts = [f'text-{i}' for i in range(205)]
        calls = []

        def run(args, input, **kwargs):
            batch = json.loads(input)
            calls.append(batch)
            if len(calls) == 2:
                return SimpleNamespace(returncode=0, stdout='invalid json')
            output = [{'language': 'en', 'vector': [int(text[5:])]} for text in batch]
            return SimpleNamespace(returncode=0, stdout=json.dumps(output))

        with patch.object(module, 'native_binary', return_value=Path('/fake/Embedding')), \
             patch.object(module.subprocess, 'run', side_effect=run):
            results = module.embeddings(Path('/'), texts)

        self.assertEqual([len(batch) for batch in calls], [100, 100, 5])
        self.assertEqual(len(results), len(texts))
        self.assertEqual([item['vector'] for item in results[:100]], [[i] for i in range(100)])
        self.assertEqual(results[100:200], [{'chunks': None}] * 100)
        self.assertEqual([item['vector'] for item in results[200:]], [[i] for i in range(200, 205)])

    def test_cosine_handles_absent_zero_and_different_dimensions(self):
        self.assertEqual(module.cosine([1,0], [1,0]), 1)
        self.assertEqual(module.cosine([0,0], [1,0]), 0)
        self.assertEqual(module.cosine([1], [1,2]), 0)
        self.assertEqual(module.cosine(None, [1]), 0)

    def test_exact_diagnostics_preserved(self):
        self.assertIn('src/parser.rs', module.words('Échec src/parser.rs E0308'))
        self.assertIn('e0308', module.words('Échec src/parser.rs E0308'))
        self.assertEqual(module.words('ÉCHEC'), module.words('echec'))

def vec(model='m', revision=1, *chunks):
    return {'model': model, 'revision': revision, 'dimension': len(chunks[0]), 'chunks': [list(c) for c in chunks]}


class HybridTests(unittest.TestCase):
    def corpus(self):
        # Cinq documents orthogonaux plus un document « voisin » de la requête sans mot commun.
        basis = [[1.0 if j == i else 0.0 for j in range(6)] for i in range(6)]
        texts = ['quota Codex fenêtre', 'pont Claude Desktop', 'fusion branche', 'tests cassés', 'release immuable', 'dictée vocale']
        return [dict(id=str(i), text=text, embedding=vec('m', 1, basis[i])) for i, text in enumerate(texts)]

    def test_terms_fold_accents_drop_stopwords_and_truncate(self):
        self.assertEqual(module.terms("L'échec des fenêtres du quota"), ['echec', 'fenetr', 'quota'])

    def test_bm25_prefers_rare_matching_terms(self):
        docs = [module.terms(t) for t in ('quota codex', 'quota claude', 'codex release')]
        scores = module.bm25(module.terms('quota codex'), docs)
        self.assertGreater(scores[0], scores[1])
        self.assertEqual(module.bm25(module.terms('inconnu'), docs), [0, 0, 0])

    def test_rank_tiers_and_reasons(self):
        docs = self.corpus()
        query = vec('m', 1, [0.1, 0, 0, 0, 0, 1.0])  # proche de « dictée vocale »
        ranked = module.rank('quota parler', docs, query)
        tiers = {docs[r['index']]['id']: (r['tier'], r['reason']) for r in ranked}
        self.assertEqual(tiers['5'][0], 'Proche')
        self.assertEqual(tiers['0'][0], 'Mot-clé')
        self.assertIn('quota', tiers['0'][1])
        both = module.rank('dictée', docs, query)
        self.assertEqual((both[0]['index'], both[0]['tier']), (5, 'Très proche'))
        self.assertEqual(both[0]['score'], 1.0)

    def test_rank_ignores_other_vector_space_and_small_corpus(self):
        docs = self.corpus()
        other = vec('autre', 1, [0, 0, 0, 0, 0, 1.0])
        self.assertEqual(module.rank('parler', docs, other), [])
        query = vec('m', 1, [0, 0, 0, 0, 0, 1.0])
        self.assertEqual(module.rank('parler', docs[4:], query), [])  # moins de SEMANTIC_MIN_CORPUS : lexical seul

    def test_embed_documents_rejects_bad_dimensions(self):
        from unittest.mock import patch
        raw = [{'model': 'm', 'revision': 1, 'dimension': 2, 'chunks': [[0.123456789, 1], [1, 0]]},
               {'model': 'm', 'revision': 1, 'dimension': 2, 'chunks': [[1, 0, 0]]}, {'chunks': None}]
        with patch.object(module, 'embeddings', return_value=raw):
            out = module.embed_documents(Path('/'), ['a', 'b', 'c'])
        self.assertEqual(out[0]['chunks'], [[0.12346, 1], [1, 0]])
        self.assertEqual(out[1:], [{}, {}])

    def test_search_reembeds_legacy_language_vectors(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        import sqlite3
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        module.schema(db)
        now = module.time.time()
        full = 'Titre\nlabel'
        db.execute("INSERT INTO documents ('id','digest','title','provider','text','embedding','updated') VALUES (?,?,?,?,?,?,?)", ('codex:1', module.hashlib.sha256(full.encode()).hexdigest(), 'Titre', 'codex', 'label', json.dumps({'language': 'fr', 'vector': [1.0]}), now))

        @contextmanager
        def index(_state):
            yield db
        calls = []

        def fake(_root, texts, _binary=None):
            calls.append(texts)
            return [{'model': 'm', 'revision': 2, 'dimension': 1, 'chunks': [[1.0]]} for _ in texts]
        snapshot = {'sessions': [{'provider': 'codex', 'id': '1', 'title': 'Titre', 'label': 'label', 'updated': now}]}
        with patch.dict(sys.modules, {'detect': SimpleNamespace(scan_all=lambda: snapshot)}), \
             patch.object(module, 'encrypted_index', side_effect=index), patch.object(module, 'embeddings', side_effect=fake):
            result = module.search(Path('/'), Path('/'), 'titre')
        self.assertEqual(calls, [['titre'], [full]])
        self.assertFalse(result['semantic_partial'])
        self.assertEqual(result['results'][0]['tier'], 'Mot-clé')
        self.assertEqual(json.loads(db.execute('SELECT embedding FROM documents').fetchone()[0])['revision'], 2)

    def test_near_caches_vectors_and_bounds_k(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        import sqlite3
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)

        @contextmanager
        def index(_state):
            yield db
        calls = []

        def fake(_root, texts, _binary=None):
            calls.append(len(texts))
            return [{'model': 'm', 'revision': 1, 'dimension': 2, 'chunks': [[1.0, float(len(t) % 3)]]} for t in texts]
        candidates = [{'id': n, 'title': f'quota numéro {n}', 'state': 'OPEN'} for n in range(30)] + [{'title': 'sans id'}]
        with patch.object(module, 'encrypted_index', side_effect=index), patch.object(module, 'embeddings', side_effect=fake):
            first = module.near(Path('/'), Path('/'), 'quota', candidates, k=99)
            second = module.near(Path('/'), Path('/'), 'quota', candidates, k=2)
        self.assertEqual(calls, [1, 30, 1])  # second appel : vecteurs des candidats lus dans le cache chiffré
        self.assertEqual(len(first['results']), 20)
        self.assertEqual(len(second['results']), 2)
        self.assertEqual(set(second['results'][0]), {'id', 'title', 'state', 'score', 'tier', 'reason'})
        self.assertEqual(second['wording'], 'proche de')

    def test_near_without_cache_or_model_is_lexical(self):
        from unittest.mock import patch
        with patch.object(module, 'embeddings', side_effect=lambda _r, texts, _b=None: [{'chunks': None}] * len(texts)):
            result = module.near(None, Path('/'), 'fusion sans CI', [{'id': 309, 'title': 'Fusion gh sans CI'}, {'id': 1, 'title': 'Autre'}])
        self.assertFalse(result['semantic_available'])
        self.assertEqual([(r['id'], r['tier']) for r in result['results']], [('309', 'Mot-clé')])


class CleanupTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        self.load_patch = patch.object(module, 'load', side_effect=lambda path, purpose: path.read_bytes())
        self.save_patch = patch.object(module, 'save', side_effect=lambda path, data, purpose: path.write_bytes(data))
        self.load_patch.start()
        self.save_patch.start()
        self.addCleanup(self.load_patch.stop)
        self.addCleanup(self.save_patch.stop)

    def test_retention_daily_and_manual_clear(self):
        import tempfile,sqlite3
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            directory = state/'search.noindex'
            directory.mkdir()
            with closing(sqlite3.connect(directory/'index.sqlite')) as db, db:
                module.schema(db)
                for ident,stamp in [('old',1),('recent',900000)]:
                    db.execute("INSERT INTO documents ('id','digest','title','provider','text','embedding','updated') VALUES (?,?,?,?,?,?,?)",(ident,'hash','title','provider','text','{}',stamp))
            self.assertEqual(module.cleanup(state, now=1000000),1)
            self.assertEqual(module.cleanup(state, now=1000010),0)
            self.assertEqual(module.cleanup(state, clear=True, now=1000020),1)
            self.assertEqual(module.cleanup(state, clear=True, now=1000030),0)

    def test_clear_also_drops_vector_cache(self):
        import tempfile,sqlite3
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            (state/'search.noindex').mkdir()
            with closing(sqlite3.connect(state/'search.noindex'/'index.sqlite')) as db, db:
                module.schema(db)
                db.execute('INSERT INTO vectors VALUES (?,?,?)', ('h', '{}', 1))
            module.cleanup(state, clear=True)
            with module.encrypted_index(state) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM vectors').fetchone()[0], 0)

    def test_cleanup_absent_does_not_create_index(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(module.cleanup(Path(folder)),0)
            self.assertFalse((Path(folder)/'search.noindex').exists())

    def test_failed_encryption_keeps_legacy_index(self):
        import tempfile,sqlite3
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder:
            state=Path(folder)
            directory=state/'search.noindex'
            directory.mkdir()
            legacy=directory/'index.sqlite'
            with closing(sqlite3.connect(legacy)) as db, db:
                module.schema(db)
            with patch.object(module, 'save', side_effect=ValueError('locked')):
                with self.assertRaises(ValueError):
                    module.cleanup(state, clear=True)
            self.assertTrue(legacy.exists())
            self.assertFalse((directory/'index.enc').exists())
