"""Unit tests for durable redacted incremental delegation streaming (#781)."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import delegation_stream


def _make_db(path=None):
    db = sqlite3.connect(str(path) if path else ':memory:')
    db.execute('CREATE TABLE delegation_requests(scope TEXT, request_key TEXT, state TEXT, PRIMARY KEY(scope, request_key))')
    delegation_stream.install(db)
    db.commit()
    return db


class DelegationStreamTests(unittest.TestCase):
    def test_redacts_secrets_splits_chunks_and_enforces_bounds(self):
        db = _make_db()
        self.addCleanup(db.close)
        db.execute("INSERT INTO delegation_requests VALUES ('s', 'k1', 'running')")
        db.commit()
        emitted = []
        writer = delegation_stream.StreamWriter(db, 's', 'k1', on_emit=emitted.append,
                                                max_chunks=4, max_bytes=1024)
        fake_secret = 'ghp_' + 'a' * 36
        writer.append('delta', 'token=' + fake_secret + ' ')
        writer.append('delta', 'chunk-2 ')
        writer.append('delta', 'chunk-3 ')
        writer.append('delta', 'chunk-4-dropped ')
        writer.finish('finished')

        page = delegation_stream.read(db, 's', 'k1', after_seq=0, limit=10)
        self.assertEqual(page['status'], 'ok')
        self.assertTrue(page['truncated'])
        self.assertNotIn(fake_secret, json.dumps(page))
        self.assertTrue(all(fake_secret not in e['text'] for e in emitted))
        self.assertEqual([c['seq'] for c in page['chunks']], list(range(1, len(page['chunks']) + 1)))

    def test_redacts_secret_split_across_two_deltas(self):
        db = _make_db()
        self.addCleanup(db.close)
        db.execute("INSERT INTO delegation_requests VALUES ('s', 'ks', 'running')")
        db.commit()
        emitted = []
        writer = delegation_stream.StreamWriter(db, 's', 'ks', on_emit=emitted.append)
        full_secret = 'ghp_' + 'b' * 36
        writer.append('delta', 'token=gh')
        writer.append('delta', 'p_' + 'b' * 36)
        writer.append('delta', ' done ')
        writer.finish('finished')
        page = delegation_stream.read(db, 's', 'ks', after_seq=0, limit=50)
        joined = ''.join(c['text'] for c in page['chunks'] if c['kind'] == 'delta')
        emitted_joined = ''.join(e['text'] for e in emitted if e['kind'] == 'delta')
        self.assertNotIn(full_secret, joined)
        self.assertNotIn(full_secret, emitted_joined)
        self.assertIn('done', joined)

    def test_wait_chunks_reads_wal_safe_cursor_and_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'expert.sqlite'
            db = _make_db(db_path)
            try:
                db.execute("INSERT INTO delegation_requests VALUES ('s', 'k2', 'running')")
                db.commit()
                writer = delegation_stream.StreamWriter(db, 's', 'k2')
                writer.append('delta', 'hello ')
                writer.append('delta', 'world')
                writer.finish('finished')

                first = delegation_stream.wait_chunks(db_path, 's', 'k2', after_seq=0, limit=1, wait_seconds=0.0)
                self.assertEqual(first['chunks'][0]['text'], 'hello ')
                self.assertTrue(first['has_more'])
                self.assertFalse(first['done'])

                second = delegation_stream.wait_chunks(db_path, 's', 'k2', after_seq=first['next_seq'],
                                                       limit=5, wait_seconds=0.0)
                self.assertEqual(second['chunks'][0]['text'], 'world')
                self.assertFalse(second['has_more'])

                db.execute("UPDATE delegation_requests SET state='recorded' WHERE scope='s' AND request_key='k2'")
                db.commit()
                done = delegation_stream.wait_chunks(db_path, 's', 'k2', after_seq=second['next_seq'],
                                                     limit=5, wait_seconds=0.0)
                self.assertTrue(done['done'])
            finally:
                db.close()

    def test_parse_jsonl_stream_event_for_cli_backends(self):
        dsh_line = json.dumps({'type': 'text', 'text': 'bonjour'})
        self.assertIn(('delta', 'bonjour'), delegation_stream.parse_jsonl_stream_event(dsh_line, 'dsh'))
        ac_line = json.dumps({'type': 'content_block_delta', 'delta': {'text': 'suite'}})
        self.assertEqual(delegation_stream.parse_jsonl_stream_event(ac_line, 'autoclaw'), [('delta', 'suite')])
        agy_line = json.dumps({'type': 'tool_call', 'name': 'read_file'})
        self.assertEqual(delegation_stream.parse_jsonl_stream_event(agy_line, 'antigravity-cli'),
                         [('activity', 'outil : read_file')])
        self.assertEqual(delegation_stream.parse_jsonl_stream_event('not-json', 'dsh'), [])


if __name__ == '__main__':
    unittest.main()
