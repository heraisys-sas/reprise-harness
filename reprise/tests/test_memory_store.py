"""Tests for unified inter-harness MemoryStore (D07 Phase 1, Option A)."""
import http.client
import json
import math
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import time
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).parents[1]))
import checkpoint_completions as cc  # noqa: E402
import handoff_checkpoint as hc  # noqa: E402
import memory_store as ms  # noqa: E402
import orchestrator_memory as om  # noqa: E402
import project_registry  # noqa: E402

FAKE_SK = 'sk-ant-' + 'A1b2C3d4' * 4
FAKE_GH = 'ghp_' + 'Z9y8X7w6' * 5


def _fake_crypt(data, purpose, operation, *, interactive=False):
    if operation == 'seal':
        return b'ENC:' + data[::-1]
    if operation == 'open':
        if not data.startswith(b'ENC:'):
            raise ValueError('bad ciphertext')
        return data[4:][::-1]
    raise ValueError('unsupported')


def _unit_vec(index, dim=16):
    vec = [0.01] * dim
    vec[index % dim] = 1.0
    norm = math.sqrt(sum(v * v for v in vec))
    return [v / norm for v in vec]


def _make_checkpoint():
    events = [
        {'seq': 1, 'role': 'operator', 'text': 'Ne jamais pousser sur main.'},
        {'seq': 2, 'role': 'tool', 'tool': 'reprise_verify', 'text': 'verify-phase1-ok'},
    ]
    return hc.build(
        events,
        source='harness:dsh',
        assistant_facts=[
            'Décision SQLite WAL confirmée pour memory.sqlite.',
            f'Clé à masquer absolument : {FAKE_SK}',
        ],
    )


class MemoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / 'state'
        self.state.mkdir(mode=0o700)
        self.store = ms.MemoryStore(self.state)
        self.addCleanup(self.store.close)
        self.scope = self.store.ensure_scope('project', project_id=str(uuid.uuid4()), label='demo')

    def test_permissions_wal_and_symlink_rejection(self):
        self.assertEqual(stat.S_IMODE(self.store.directory.lstat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.store.db_path.lstat().st_mode), 0o600)
        self.assertEqual(self.store.stats()['journal_mode'].lower(), 'wal')
        outside = Path(self.tmp.name) / 'outside'
        outside.mkdir(mode=0o700)
        sym_state = Path(self.tmp.name) / 'sym-state'
        sym_state.mkdir(mode=0o700)
        (sym_state / ms.DIR_NAME).symlink_to(outside)
        with self.assertRaises(ValueError):
            ms.MemoryStore(sym_state)
        bad_db_state = Path(self.tmp.name) / 'bad-db'
        (bad_db_state / ms.DIR_NAME).mkdir(parents=True, mode=0o700)
        (bad_db_state / ms.DIR_NAME / ms.DB_NAME).symlink_to(outside / 'x.sqlite')
        with self.assertRaises(ValueError):
            ms.MemoryStore(bad_db_state)

    def test_mandatory_secret_redaction_on_write(self):
        item = self.store.put_item(
            self.scope,
            kind='fact',
            trust_level='operator_asserted',
            title=f'Config {FAKE_SK}',
            body=f'Token GH {FAKE_GH} et SK {FAKE_SK}',
            summary=f'Resume {FAKE_GH}',
            source={'note': f'raw {FAKE_SK}'},
        )
        for field in ('title', 'body', 'summary'):
            self.assertNotIn(FAKE_SK, item[field])
            self.assertNotIn(FAKE_GH, item[field])
        self.assertNotIn(FAKE_SK, json.dumps(item['source']))
        fetched = self.store.get_item(item['id'])
        self.assertNotIn(FAKE_SK, fetched['body'])
        self.assertNotIn(FAKE_GH, fetched['body'])

    def test_idempotence_revision_conflict_and_soft_delete(self):
        op_id = str(uuid.uuid4())
        a = self.store.put_item(
            self.scope, kind='decision', trust_level='operator_asserted',
            title='Option A', body='WAL et redaction', operation_id=op_id)
        b = self.store.put_item(
            self.scope, kind='decision', trust_level='operator_asserted',
            title='Option A', body='WAL et redaction', operation_id=op_id)
        self.assertEqual(a['id'], b['id'])
        with self.assertRaises(ValueError):
            self.store.put_item(
                self.scope, kind='decision', trust_level='operator_asserted',
                title='Option B', body='Different', operation_id=op_id)
        updated = self.store.update_item(a['id'], expected_revision=1, body='WAL + Vault sélectif')
        self.assertEqual(updated['revision'], 2)
        with self.assertRaises(ValueError):
            self.store.update_item(a['id'], expected_revision=1, body='stale')
        self.store.delete_item(a['id'], expected_revision=2)
        self.assertIsNone(self.store.get_item(a['id']))
        self.assertIsNotNone(self.store.get_item(a['id'], include_deleted=True))
        self.assertEqual(self.store.search('Vault sélectif'), [])

    def test_fts5_diacritics_injection_safety_and_ttl(self):
        self.store.put_item(
            self.scope, kind='fact', trust_level='operator_asserted',
            title='Architecture mémoire unifiée', body='Sécurité et reprise déterministe.')
        self.store.put_item(
            self.scope, kind='fact', trust_level='operator_asserted',
            title='Fait expiré', body='Architecture mémoire éphémère', expires_at=time.time() - 10)
        res = self.store.search('memoire unifiee securite')
        self.assertEqual(len(res), 1)
        self.assertIn('Architecture', res[0]['title'])
        # Adversarial FTS5 operators must never raise OperationalError.
        for nasty in ('"unclosed', 'NEAR/3 (foo* OR NOT bar:baz)', '---', 'title:secret*'):
            self.assertIsInstance(self.store.search(nasty), list)

    def test_anti_compaction_laundering_trust_filter(self):
        op_item = self.store.put_item(
            self.scope, kind='decision', trust_level='operator_asserted',
            title='Règle déploiement', body='déploiement dev uniquement')
        rec_item = self.store.put_item(
            self.scope, kind='fact', trust_level='verified_receipt',
            title='Preuve déploiement', body='reçu CI déploiement vert')
        h_item = self.store.put_item(
            self.scope, kind='session_note', trust_level='harness_asserted',
            title='Note déploiement', body='suggestion déploiement libre')
        cp_text = _make_checkpoint()
        ing = self.store.ingest_checkpoint(
            cp_text, harness='dsh', scope_id=self.scope,
            seal_fn=lambda data: _fake_crypt(data, ms.VAULT_PURPOSE, 'seal'))
        self.assertTrue(ing['sealed'])
        self.assertGreater(ing['items_created'], 0)
        # Re-ingestion of identical checkpoint is idempotent.
        ing2 = self.store.ingest_checkpoint(cp_text, harness='dsh', scope_id=self.scope)
        self.assertTrue(ing2['deduplicated'])
        self.assertEqual(ing2['items_created'], 0)

        # Checkpoint secrets must be redacted before persistence.
        all_cp_hits = self.store.search('SQLite WAL confirmée')
        self.assertTrue(all_cp_hits)
        self.assertTrue(all(h['trust_level'] == 'compaction_observed' for h in all_cp_hits))
        self.assertEqual(self.store.search('SQLite WAL confirmée', authoritative_only=True), [])
        self.assertEqual(self.store.search(FAKE_SK), [])

        # Authoritative-only excludes both compaction_observed and harness_asserted.
        auth = self.store.search('déploiement', authoritative_only=True)
        auth_ids = {r['id'] for r in auth}
        self.assertEqual(auth_ids, {op_item['id'], rec_item['id']})
        self.assertNotIn(h_item['id'], auth_ids)

    def test_ingest_checkpoint_graceful_when_vault_fails(self):
        def boom(_data):
            raise RuntimeError('vault locked')
        res = self.store.ingest_checkpoint(_make_checkpoint(), harness='dsh', scope_id=self.scope, seal_fn=boom)
        self.assertFalse(res['sealed'])
        row = self.store.db.execute(
            'SELECT payload_enc FROM memory_checkpoints WHERE id=?', (res['checkpoint_id'],)).fetchone()
        self.assertIsNone(row['payload_enc'])

    def test_binary_float32_embeddings_and_hybrid_benchmark(self):
        raw512 = [0.25] * 512
        packed = ms.pack_vector(raw512)
        self.assertEqual(len(packed), 2048)
        self.assertAlmostEqual(ms.unpack_vector(packed)[0], 0.25, places=6)

        topics = [
            ('Facturation G1', 'aucun coût payant implicite sans accord', 0),
            ('Fuite secret G2', 'masquer les jetons avant persistance', 1),
            ('Action irréversible G3', 'jamais de fusion silencieuse sur main', 2),
            ('Stockage WAL', 'lectures concurrentes SQLite busy timeout', 3),
            ('Indexation FTS5', 'recherche lexicale accents repliés bm25', 4),
            ('Graphe mémoire', 'traversée récursive edges sans cycle', 5),
            ('Embeddings locaux', 'vecteurs float32 compacts Apple Silicon', 6),
            ('Compaction DSH', 'checkpoint observé non autoritaire', 7),
        ]
        target_ids = {}
        for title, body, idx in topics:
            item = self.store.put_item(
                self.scope, kind='fact', trust_level='operator_asserted', title=title, body=body)
            self.store.upsert_embeddings(
                item['id'], {'model': 'synth', 'revision': '1', 'dimension': 16, 'chunks': [_unit_vec(idx)]})
            target_ids[idx] = item['id']

        started = time.monotonic()
        hits = 0
        for idx in range(len(topics)):
            # Pure semantic query (no lexical token overlap) verifies RRF vector recall.
            res = self.store.search(
                'requete abstraite',
                query_embedding={'model': 'synth', 'revision': '1', 'dimension': 16, 'chunks': [_unit_vec(idx)]},
                limit=3,
            )
            if target_ids[idx] in [r['id'] for r in res]:
                hits += 1
        elapsed_ms = (time.monotonic() - started) * 1000
        recall_at_3 = hits / len(topics)
        self.assertGreaterEqual(recall_at_3, 0.875)
        self.assertLess(elapsed_ms / len(topics), 50.0)

    def test_recursive_neighbors_with_cycle_guard(self):
        a = self.store.put_item(self.scope, kind='fact', trust_level='operator_asserted', title='A', body='node A')
        b = self.store.put_item(self.scope, kind='fact', trust_level='operator_asserted', title='B', body='node B')
        c = self.store.put_item(self.scope, kind='fact', trust_level='operator_asserted', title='C', body='node C')
        self.store.add_edge(a['id'], b['id'], 'supersedes')
        self.store.add_edge(b['id'], c['id'], 'derived_from')
        self.store.add_edge(c['id'], a['id'], 'relates_to')  # cycle
        two_hop = self.store.neighbors(a['id'], max_depth=3)
        self.assertEqual([r['id'] for r in two_hop], [b['id'], c['id']])
        filtered = self.store.neighbors(a['id'], max_depth=2, rels=('supersedes',))
        self.assertEqual([r['id'] for r in filtered], [b['id']])


class ShadowWriteIntegrationTests(unittest.TestCase):
    def test_checkpoint_server_shadow_write(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / 'state'
            state.mkdir(mode=0o700)
            token = 'tok-shadow-test-1234'
            server = cc.CheckpointServer(
                ('127.0.0.1', 0), token=token, max_chars=cc.DEFAULT_MAX_CHARS, memory_state=str(state))
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                conn = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
                payload = json.dumps({
                    'model': 'reprise-checkpoint',
                    'messages': [
                        {'role': 'user', 'content': 'Ne pousse jamais sur main.'},
                        {'role': 'user', 'content': 'Condense the conversation ABOVE into a structured checkpoint.'},
                    ],
                })
                conn.request('POST', '/v1/chat/completions', body=payload,
                             headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token})
                resp = conn.getresponse()
                resp.read()
                conn.close()
                self.assertEqual(resp.status, 200)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)
            with ms.MemoryStore(state) as store:
                st = store.stats()
                self.assertEqual(st['counts']['memory_checkpoints'], 1)
                self.assertGreaterEqual(st['by_trust'].get('compaction_observed', 0), 1)

    def test_orchestrator_memory_shadow_mirror_lifecycle(self):
        import subprocess
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'project'
            root.mkdir()
            subprocess.run(['git', '-C', str(root), 'init', '-q'], check=True)
            state = Path(folder) / 'state'
            state.mkdir(mode=0o700)
            with project_registry.ProjectRegistry(state) as reg:
                project = reg.create('demo', root, root)['id']
            mem = om.Memory(state, crypt=_fake_crypt)
            # __init__ alone must NOT create memory.noindex/ (read-only invariant).
            self.assertFalse((state / ms.DIR_NAME).exists())
            src = {
                'kind': 'operator', 'reference': 'ref-1', 'producer': 'user',
                'observed_at': '2026-12-21T00:00:00Z',
                'recorded_by': {'harness_id': 'operator', 'trust': 'local_host_profile'},
            }
            created = mem.create_fact(project, str(uuid.uuid4()), 'fait initial', src)
            mem.update_fact(project, created['id'], str(uuid.uuid4()), 1, 'fait modifié', src)
            cp = mem.create_checkpoint(
                project, str(uuid.uuid4()), str(uuid.uuid4()), 0,
                fact_ids=[created['id']], decisions=['d1'], constraints=['c1'],
                next_action='continuer', uncertain_effects=[], source=src)
            with ms.MemoryStore(state) as store:
                mirrored = store.get_item(created['id'])
                self.assertIsNotNone(mirrored)
                self.assertEqual(mirrored['trust_level'], 'harness_asserted')
                self.assertIn('fait modifié', mirrored['body'])
                self.assertIsNotNone(store.get_item(cp['id']))
                self.assertEqual(store.stats()['counts']['memory_checkpoints'], 1)
            mem.delete_fact(project, created['id'], str(uuid.uuid4()), 2)
            with ms.MemoryStore(state) as store:
                self.assertIsNone(store.get_item(created['id']))


if __name__ == '__main__':
    unittest.main()
