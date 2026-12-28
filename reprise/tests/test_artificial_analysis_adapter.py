import hashlib
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import artificial_analysis_adapter as aa
import external_rankings
import routing_events


class AATests(unittest.TestCase):
    def setUp(self):
        # Toute connexion :memory: créée pendant le test est fermée à la fin.
        self.addCleanup(self._close_dbs)
        self._dbs = []

    def _close_dbs(self):
        while self._dbs:
            self._dbs.pop().close()

    def memory_db(self):
        db = sqlite3.connect(':memory:')
        self._dbs.append(db)
        routing_events.setup(db)
        return db

    def test_transform_writes_ttft_ms_not_latency_ms(self):
        payload = [{'slug': 'reasoner-x',
                    'median_time_to_first_token_seconds': 139.0}]
        records = aa.transform(payload)
        self.assertEqual([r['metric'] for r in records], ['ttft_ms'])
        self.assertEqual(records[0]['value'], 139000.0)
        # Aucun 139 s ne doit atterrir dans latency_ms (latence perçue).
        self.assertNotIn('latency_ms', {r['metric'] for r in records})

    def test_load_key_missing_raises_without_default(self):
        with mock.patch.object(aa, 'key_path', return_value='/nonexistent/key'):
            with self.assertRaises(ValueError):
                aa.load_key()

    def test_save_key_writes_restricted_file_with_backup_and_fingerprint(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'credentials', 'artificial-analysis.key')
            first = aa.save_key('premiere-cle', path)
            self.assertTrue(first['saved'])
            self.assertEqual(
                first['fingerprint'],
                hashlib.sha256(b'premiere-cle').hexdigest()[:12])
            self.assertEqual(oct(os.stat(path).st_mode)[-3:], '600')
            second = aa.save_key('cle-suivante', path)
            backup = path + '.bak'
            self.assertTrue(os.path.exists(backup))
            self.assertEqual(oct(os.stat(backup).st_mode)[-3:], '600')
            with open(backup, encoding='utf-8') as handle:
                self.assertEqual(handle.read().strip(), 'premiere-cle')
            self.assertEqual(aa.load_key(path), 'cle-suivante')
            self.assertNotIn('cle-suivante', str(second))

    def test_save_key_refuses_empty_value(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(ValueError):
                aa.save_key('   ', os.path.join(root, 'k.key'))

    def test_fetch_requires_json_content_type(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.headers = {'Content-Type': 'text/html'}
        with mock.patch.object(aa, 'load_key', return_value='k'), \
             mock.patch('artificial_analysis_adapter.urllib.request.urlopen',
                        return_value=response):
            with self.assertRaises(ValueError):
                aa.fetch()

    def test_model_id_from_slug_rejects_bad_names(self):
        self.assertEqual(aa._model_id({'slug': 'gemini-4-carbon'}), 'gemini-4-carbon')
        # Sans slug, le nom est normalisé (espaces → _) : accepté s'il reste conforme.
        self.assertEqual(aa._model_id({'name': 'Gemini 4 Carbon'}), 'Gemini_4_Carbon')
        self.assertIsNone(aa._model_id({'name': 'bad name / with <script>'}))

    def test_transform_maps_real_structure(self):
        payload = [{
            'slug': 'gemini-4-carbon',
            'pricing': {'price_1m_blended_3_to_1': 8, 'price_1m_input_tokens': 4},
            'median_time_to_first_token_seconds': 65.505,
            'evaluations': {'artificial_analysis_intelligence_index': 59.4},
        }, {'slug': 'minimal-model'}]
        records = aa.transform(payload)
        self.assertEqual(len(records), 3)
        by_metric = {r['metric']: r['value'] for r in records}
        self.assertEqual(by_metric['price_per_mtok'], 8.0)
        self.assertAlmostEqual(by_metric['ttft_ms'], 65505.0)
        self.assertEqual(by_metric['quality_index'], 59.4)
        self.assertNotIn('latency_ms', by_metric)

    def test_free_tier_blends_input_output_and_reads_performance_v3(self):
        # #548 : forme de /api/v2/language/models/free (pas de prix mixte publié).
        records = aa.transform([{
            'slug': 'glm-5-3',
            'pricing': {'price_1m_input_tokens': 1.4, 'price_1m_output_tokens': 4.4},
            'performance': {'median_time_to_first_token_seconds': None},
            'performance_v3': {'mean_time_to_first_token_seconds': 3.45},
            'evaluations': {'artificial_analysis_intelligence_index': 32},
        }])
        by_metric = {r['metric']: r['value'] for r in records}
        self.assertAlmostEqual(by_metric['price_per_mtok'], (3 * 1.4 + 4.4) / 4)
        self.assertAlmostEqual(by_metric['ttft_ms'], 3450.0)
        self.assertEqual(by_metric['quality_index'], 32.0)

    def _pages(self, *pages):
        responses = []
        for body in pages:
            response = mock.MagicMock()
            response.__enter__.return_value = response
            response.headers = {'Content-Type': 'application/json'}
            response.read.return_value = __import__('json').dumps(body).encode()
            responses.append(response)
        return responses

    def test_fetch_follows_pagination_on_free_endpoint(self):
        pages = self._pages(
            {'tier': 'free', 'pagination': {'page': 1, 'has_more': True}, 'data': [{'slug': 'a'}]},
            {'tier': 'free', 'pagination': {'page': 2, 'has_more': False}, 'data': [{'slug': 'b'}]})
        with mock.patch.object(aa, 'load_key', return_value='k'), \
             mock.patch('artificial_analysis_adapter.urllib.request.urlopen', side_effect=pages) as urlopen:
            self.assertEqual([m['slug'] for m in aa.fetch()], ['a', 'b'])
        urls = [call.args[0].full_url for call in urlopen.call_args_list]
        self.assertEqual(urls, [aa.MODELS_URL + '?page=1', aa.MODELS_URL + '?page=2'])
        self.assertTrue(aa.MODELS_URL.endswith('/api/v2/language/models/free'))

    def test_http_error_is_readable_without_url_or_key(self):
        import urllib.error
        error = urllib.error.HTTPError(aa.MODELS_URL, 410, 'Gone', {}, None)
        with mock.patch.object(aa, 'load_key', return_value='secret-key'), \
             mock.patch('artificial_analysis_adapter.urllib.request.urlopen', side_effect=error):
            with self.assertRaises(ValueError) as caught:
                aa.fetch()
        self.assertEqual(str(caught.exception), 'Artificial Analysis HTTP 410')

    def test_end_to_end_ingest(self):
        db = self.memory_db()
        records = aa.transform([{
            'slug': 'gpt-6', 'pricing': {'price_1m_blended_3_to_1': 2.5},
            'evaluations': {'artificial_analysis_intelligence_index': 70.0},
        }])
        accepted, rejected = external_rankings.ingest(db, 'artificial-analysis', records)
        self.assertEqual((accepted, rejected), (2, 0))

    def test_security_load_key_redirect_and_response_bound(self):
        import urllib.error
        import urllib.request
        with tempfile.TemporaryDirectory() as root:
            real = os.path.join(root, 'real.key')
            with open(real, 'w', encoding='utf-8') as handle:
                handle.write('cle\n')
            os.chmod(real, 0o644)
            with self.assertRaises(ValueError):
                aa.load_key(real)
            os.chmod(real, 0o600)
            link = os.path.join(root, 'link.key')
            os.symlink(real, link)
            with self.assertRaises(ValueError):
                aa.load_key(link)
        req = urllib.request.Request(aa.MODELS_URL)
        with self.assertRaises(urllib.error.HTTPError):
            aa._NoRedirect().redirect_request(req, None, 302, 'Found', {}, 'https://evil.invalid/')
        big = mock.MagicMock()
        big.__enter__.return_value = big
        big.headers = {'Content-Type': 'application/json'}
        big.read.return_value = b'x' * (aa.MAX_RESPONSE_BYTES + 1)
        with mock.patch('artificial_analysis_adapter.urllib.request.urlopen', return_value=big):
            with self.assertRaises(ValueError):
                aa._get_page(1, 'k', 5)
        # save_key doit pouvoir reparer un fichier proprietaire vide ou en 0644.
        with tempfile.TemporaryDirectory() as root:
            p = os.path.join(root, 'repair.key')
            with open(p, 'w', encoding='utf-8') as handle:
                handle.write('')
            os.chmod(p, 0o644)
            aa.save_key('nouvelle-cle', p)
            self.assertEqual(os.stat(p).st_mode & 0o777, 0o600)
            self.assertEqual(aa.load_key(p), 'nouvelle-cle')


if __name__ == '__main__':
    unittest.main()
