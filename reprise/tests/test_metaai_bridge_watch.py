# -*- coding: utf-8 -*-
"""#318 — tests unitaires de parse_kv multi-lignes dans metaai_bridge_watch."""
import sys
import tempfile
import unittest
from pathlib import Path

from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
import metaai_bridge_watch as watch


class ParseKvTests(unittest.TestCase):
    def test_single_line_compatibility(self):
        raw = 'task_id: tache-0002\nreponse: Montevideo\nconfiance: 1\n'
        self.assertEqual(
            watch.parse_kv(raw),
            {'task_id': 'tache-0002', 'reponse': 'Montevideo', 'confiance': '1'},
        )

    def test_multiline_value_and_blank_paragraphs(self):
        raw = (
            'commentaire ignore avant premiere cle\n'
            'task_id: tache-318\n'
            'reponse: Premier constat\n'
            '  - detail indente\n'
            '\n'
            'Deuxieme paragraphe\n'
            '\n'
            'confiance: 0.95\n'
        )
        parsed = watch.parse_kv(raw)
        self.assertEqual(parsed['task_id'], 'tache-318')
        self.assertEqual(
            parsed['reponse'],
            'Premier constat\n  - detail indente\n\nDeuxieme paragraphe',
        )
        self.assertEqual(parsed['confiance'], '0.95')

    def test_header_without_inline_value_reads_following_lines(self):
        raw = (
            'task_id: tache-318-b\r\n'
            'reponse:\r\n'
            'Ligne 1\r\n'
            'Ligne 2\r\n'
            'confiance: 0.8\r\n'
        )
        parsed = watch.parse_kv(raw)
        self.assertEqual(parsed, {
            'task_id': 'tache-318-b',
            'reponse': 'Ligne 1\nLigne 2',
            'confiance': '0.8',
        })

    def test_empty_key_without_continuation_omitted(self):
        raw = 'task_id: tache-1\nvide:\nconfiance: 1\n'
        self.assertEqual(watch.parse_kv(raw), {'task_id': 'tache-1', 'confiance': '1'})

    def test_urls_in_multiline_value_do_not_open_new_keys(self):
        raw = (
            'task_id: tache-url\n'
            'reponse: Voir la reference suivante\n'
            'https://github.com/heraisys-sas/reprise-harness/issues/318\n'
            'http://localhost:8080/health\n'
            'confiance: 0.9\n'
        )
        parsed = watch.parse_kv(raw)
        self.assertEqual(parsed, {
            'task_id': 'tache-url',
            'reponse': (
                'Voir la reference suivante\n'
                'https://github.com/heraisys-sas/reprise-harness/issues/318\n'
                'http://localhost:8080/health'
            ),
            'confiance': '0.9',
        })

    def test_markdown_colons_and_code_blocks_preserved_in_reponse(self):
        raw = (
            'task_id: tache-409-md\n'
            'confiance: 0.92\n'
            'reponse:\n'
            '## Synthese\n'
            'Docs: https://developer.apple.com/documentation/foundationmodels\n'
            'Open-source: LangExtract\n'
            'URL: /Users/test/repo/file.swift\n'
            '```swift\n'
            'func respond(to prompt: String) -> Response\n'
            'confiance: 0.10\n'
            'task_id: faux-dans-code\n'
            '```\n'
            'Rappel dans le texte — task_id: tache-409-md et confiance: 0.5\n'
        )
        parsed = watch.parse_kv(raw)
        self.assertEqual(parsed['task_id'], 'tache-409-md')
        self.assertEqual(parsed['confiance'], '0.92')
        self.assertEqual(set(parsed.keys()), {'task_id', 'confiance', 'reponse'})
        self.assertIn('Docs: https://developer.apple.com/documentation/foundationmodels', parsed['reponse'])
        self.assertIn('Open-source: LangExtract', parsed['reponse'])
        self.assertIn('func respond(to prompt: String) -> Response', parsed['reponse'])
        self.assertIn('task_id: faux-dans-code', parsed['reponse'])
        self.assertIn('Rappel dans le texte — task_id: tache-409-md et confiance: 0.5', parsed['reponse'])

    def test_v2_order_keeps_unknown_colon_headers_and_code_fence_safe(self):
        raw = (
            'task_id: tache-409-v2\n'
            'reponse:\n'
            'Docs: reference interne\n'
            '```inline_code```\n'
            '```python\n'
            'confiance: 0.0\n'
            '```\n'
            'confiance: 0.85\n'
        )
        parsed = watch.parse_kv(raw)
        self.assertEqual(parsed['task_id'], 'tache-409-v2')
        self.assertEqual(parsed['confiance'], '0.85')
        self.assertEqual(
            parsed['reponse'],
            'Docs: reference interne\n```inline_code```\n```python\nconfiance: 0.0\n```',
        )

    def test_consume_outbox_handles_multiline_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'inbox').mkdir()
            (root / 'outbox').mkdir()
            (root / 'outbox' / 'tache-ml.txt').write_text(
                'task_id: tache-ml\nreponse: L1\nL2\nconfiance: 1\n',
                encoding='utf-8',
            )
            prev_root, prev_store = watch.ROOT, watch._TASKSTORE
            watch.ROOT = root
            watch._TASKSTORE = None
            try:
                watch.consume_outbox(root / 'outbox')
            finally:
                watch.ROOT = prev_root
                watch._TASKSTORE = prev_store
            self.assertEqual(list((root / 'outbox').iterdir()), [])
            archived = list((root / 'processed').iterdir())
            self.assertEqual(len(archived), 1)

    def test_handle_result_rejects_unsafe_task_ids_before_glob_or_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inbox = root / 'inbox'
            outbox = root / 'outbox'
            inbox.mkdir()
            outbox.mkdir()
            victim = inbox / 'tache-001.json'
            victim.write_text('{"task_id": "tache-001"}', encoding='utf-8')
            outside = root / 'secret.json'
            outside.write_text('secret', encoding='utf-8')
            out_file = outbox / 'bad.txt'
            out_file.write_text('reponse: ok', encoding='utf-8')

            class RecordingStore:
                def __init__(self):
                    self.calls = []

                def record_result(self, *args):
                    self.calls.append(args)
                    return 'answered'

            prev_root, prev_store = watch.ROOT, watch._TASKSTORE
            watch.ROOT = root
            watch._TASKSTORE = RecordingStore()
            try:
                for bad_tid in (None, '', 123, '*', 'tache-*', '../secret', '/etc/passwd',
                                '..', '.hidden', 'tache-001\n'):
                    with self.subTest(bad_tid=bad_tid):
                        ok = watch.handle_result({'task_id': bad_tid, 'reponse': 'ok'}, 'raw', out_file)
                        self.assertFalse(ok)
                self.assertEqual(watch._TASKSTORE.calls, [])
            finally:
                store_ref = watch._TASKSTORE
                watch.ROOT = prev_root
                watch._TASKSTORE = prev_store
            self.assertEqual(store_ref.calls, [])
            self.assertTrue(victim.exists())
            self.assertTrue(outside.exists())
            self.assertFalse((root / 'processed').exists())


class ConsumeInboxDedupTests(unittest.TestCase):
    def setUp(self):
        self._prev_seen = dict(watch._SEEN_INBOX)
        watch._SEEN_INBOX.clear()
        self.addCleanup(self._restore_seen)

    def _restore_seen(self):
        watch._SEEN_INBOX.clear()
        watch._SEEN_INBOX.update(self._prev_seen)

    def test_consume_inbox_logs_once_until_removed_or_modified(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox = Path(tmp) / 'inbox'
            inbox.mkdir()
            task_file = inbox / 'tache-001.json'
            task_file.write_text('{"task_id": "tache-001"}', encoding='utf-8')
            with mock.patch.object(watch, 'handle_task_visible') as spy:
                watch.consume_inbox(inbox)
                watch.consume_inbox(inbox)
                self.assertEqual(spy.call_count, 1)

                # Modifié sur place : journalisé à nouveau.
                task_file.write_text('{"task_id": "tache-001", "v": 2}', encoding='utf-8')
                watch.consume_inbox(inbox)
                watch.consume_inbox(inbox)
                self.assertEqual(spy.call_count, 2)

                # Retiré puis réajouté avec le même contenu : l'entrée a été purgée.
                task_file.unlink()
                watch.consume_inbox(inbox)
                self.assertEqual(watch._SEEN_INBOX, {})
                task_file.write_text('{"task_id": "tache-001", "v": 2}', encoding='utf-8')
                watch.consume_inbox(inbox)
                self.assertEqual(spy.call_count, 3)

    def test_consume_inbox_prunes_only_missing_directory_entries(self):
        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            inbox1 = Path(tmp1) / 'inbox'
            inbox2 = Path(tmp2) / 'inbox'
            inbox1.mkdir()
            inbox2.mkdir()
            (inbox1 / 'a.json').write_text('{"task_id": "a"}', encoding='utf-8')
            (inbox2 / 'b.json').write_text('{"task_id": "b"}', encoding='utf-8')
            with mock.patch.object(watch, 'handle_task_visible') as spy:
                watch.consume_inbox(inbox1)
                watch.consume_inbox(inbox2)
                self.assertEqual(spy.call_count, 2)

                (inbox1 / 'a.json').unlink()
                inbox1.rmdir()
                watch.consume_inbox(inbox1)
                watch.consume_inbox(inbox2)
                self.assertEqual(spy.call_count, 2)
                self.assertEqual(len(watch._SEEN_INBOX), 1)

    def test_consume_inbox_dedups_repeated_invalid_json_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox = Path(tmp) / 'inbox'
            inbox.mkdir()
            bad_file = inbox / 'bad.json'
            bad_file.write_text('{invalid', encoding='utf-8')
            with mock.patch.object(watch, 'log') as log_spy:
                watch.consume_inbox(inbox)
                watch.consume_inbox(inbox)
                self.assertEqual(log_spy.call_count, 1)


if __name__ == '__main__':
    unittest.main()
