"""Tests for D07 Phase 2: MCP reprise_memory_* tools, project_recall, apple_pilot_service."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import uuid

sys.path.insert(0, str(Path(__file__).parents[1]))
import apple_pilot_service  # noqa: E402
import claude_mcp  # noqa: E402
import expert_mcp  # noqa: E402
import handoff_checkpoint as hc  # noqa: E402
import memory_mcp  # noqa: E402
import memory_store as ms  # noqa: E402
import project_recall as pr  # noqa: E402
import project_registry  # noqa: E402

FAKE_SK = 'sk-ant-' + 'Q1w2E3r4' * 4


def _init_git(path):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(['git', '-C', str(path), 'init', '-q'], check=True)


class MemoryMCPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.state = self.base / 'state'
        self.state.mkdir(mode=0o700)
        self.root_a = self.base / 'project-a'
        self.root_b = self.base / 'project-b'
        _init_git(self.root_a)
        _init_git(self.root_b)
        with project_registry.ProjectRegistry(self.state) as reg:
            self.pid_a = reg.create('Alpha', self.root_a, self.root_a)['id']
            self.pid_b = reg.create('Beta', self.root_b, self.root_b)['id']
        self.bridge_a = expert_mcp.Bridge(self.root_a, {}, self.state)
        self.bridge_a.client_name = 'claude-code'
        self.bridge_a.client_source = 'clientInfo'
        self.addCleanup(self.bridge_a.close)
        self.bridge_b = expert_mcp.Bridge(self.root_b, {}, self.state)
        self.bridge_b.client_name = 'codex'
        self.addCleanup(self.bridge_b.close)

    def test_tools_exposed_in_bridge_and_claude_mcp_outbound(self):
        listed = {t['name'] for t in self.bridge_a.dispatch({'method': 'tools/list'})['tools']}
        self.assertTrue(set(memory_mcp.MEMORY_ALL) <= listed)
        self.assertTrue(set(memory_mcp.MEMORY_ALL) <= claude_mcp.OUTBOUND)

    def test_readonly_ops_do_not_create_memory_dir(self):
        res = self.bridge_a.call('reprise_memory_search', {'query': 'memoire'})
        self.assertEqual(res['status'], 'finished')
        self.assertEqual(res['items'], [])
        self.assertFalse((self.state / ms.DIR_NAME).exists())
        missing = self.bridge_a.call('reprise_memory_get', {'item_id': str(uuid.uuid4())})
        self.assertEqual(missing['status'], 'refused')
        self.assertEqual(missing['reason'], 'not_found')
        self.assertFalse((self.state / ms.DIR_NAME).exists())

    def test_put_update_idempotence_dedup_and_redaction(self):
        op_id = str(uuid.uuid4())
        created = self.bridge_a.call('reprise_memory_put', {
            'kind': 'decision',
            'title': f'Token {FAKE_SK}',
            'body': f'Utiliser WAL {FAKE_SK}',
            'operation_id': op_id,
        })
        self.assertEqual(created['status'], 'finished')
        self.assertEqual(created['project_id'], self.pid_a)
        item = created['item']
        self.assertEqual(item['trust_level'], 'harness_asserted')
        self.assertEqual(item['recorded_by']['harness_id'], 'claude-code')
        self.assertNotIn(FAKE_SK, item['title'])
        self.assertNotIn(FAKE_SK, item['body'])

        replay = self.bridge_a.call('reprise_memory_put', {
            'kind': 'decision',
            'title': f'Token {FAKE_SK}',
            'body': f'Utiliser WAL {FAKE_SK}',
            'operation_id': op_id,
        })
        self.assertEqual(replay['item']['id'], item['id'])

        dup = self.bridge_a.call('reprise_memory_put', {
            'kind': 'decision',
            'title': item['title'],
            'body': item['body'],
            'deduplicate': True,
        })
        self.assertTrue(dup['item'].get('deduplicated'))
        self.assertEqual(dup['item']['id'], item['id'])

        updated = self.bridge_a.call('reprise_memory_put', {
            'item_id': item['id'],
            'expected_revision': 1,
            'body': 'Utiliser WAL et FTS5',
        })
        self.assertEqual(updated['item']['revision'], 2)
        with self.assertRaises(ValueError):
            self.bridge_a.call('reprise_memory_put', {
                'item_id': item['id'],
                'expected_revision': 1,
                'body': 'stale',
            })
        with self.assertRaises(ValueError):
            self.bridge_a.call('reprise_memory_put', {
                'item_id': item['id'],
                'body': 'missing expected_revision',
            })

    def test_anti_compaction_laundering_and_authoritative_protection(self):
        with self.assertRaises(ValueError):
            self.bridge_a.call('reprise_memory_put', {
                'title': 'Escalation',
                'body': 'tentative',
                'trust_level': 'operator_asserted',
            })
        with ms.MemoryStore(self.state) as store:
            sid = store.ensure_scope('project', scope_id=self.pid_a, project_id=self.pid_a)
            auth = store.put_item(
                sid, kind='constraint', trust_level='operator_asserted',
                title='Regle operateur', body='RegleAuthUnique jamais modifier main')
        refused = self.bridge_a.call('reprise_memory_put', {
            'item_id': auth['id'],
            'expected_revision': 1,
            'body': 'contourner',
        })
        self.assertEqual(refused['status'], 'refused')
        self.assertEqual(refused['reason'], 'insufficient_trust')

        cp = hc.build(
            [{'seq': 1, 'role': 'operator', 'text': 'Interdit de pousser main.'}],
            source='harness:dsh',
            assistant_facts=['FaitCompactionUnique observe dans session.'],
        )
        ing = self.bridge_a.call('reprise_memory_checkpoint', {
            'checkpoint': cp, 'session_id': 'sess-1',
        })
        self.assertEqual(ing['status'], 'finished')
        self.assertGreater(ing['checkpoint']['items_created'], 0)

        all_hits = self.bridge_a.call('reprise_memory_search', {'query': 'FaitCompactionUnique'})
        self.assertTrue(all_hits['items'])
        self.assertTrue(all(i['trust_level'] == 'compaction_observed' for i in all_hits['items']))
        auth_hits = self.bridge_a.call('reprise_memory_search', {
            'query': 'FaitCompactionUnique', 'authoritative_only': True,
        })
        self.assertEqual(auth_hits['items'], [])
        regle_hits = self.bridge_a.call('reprise_memory_search', {
            'query': 'RegleAuthUnique', 'authoritative_only': True,
        })
        self.assertEqual([i['id'] for i in regle_hits['items']], [auth['id']])

    def test_project_scoping_and_link_neighbors(self):
        item_a1 = self.bridge_a.call('reprise_memory_put', {
            'title': 'AlphaOne', 'body': 'Premier fait alpha'})['item']
        item_a2 = self.bridge_a.call('reprise_memory_put', {
            'title': 'AlphaTwo', 'body': 'Second fait alpha'})['item']
        item_b = self.bridge_b.call('reprise_memory_put', {
            'title': 'BetaOnly', 'body': 'Fait prive beta'})['item']

        # Cross-project search/get/update/link must fail closed.
        self.assertEqual(self.bridge_a.call('reprise_memory_search', {'query': 'BetaOnly'})['items'], [])
        for resp in (
            self.bridge_a.call('reprise_memory_get', {'item_id': item_b['id']}),
            self.bridge_a.call('reprise_memory_put', {'item_id': item_b['id'], 'expected_revision': 1, 'body': 'x'}),
            self.bridge_a.call('reprise_memory_link', {'src_id': item_a1['id'], 'dst_id': item_b['id'], 'rel': 'relates_to'}),
        ):
            self.assertEqual(resp['status'], 'refused')
            self.assertEqual(resp['reason'], 'out_of_scope')

        with self.assertRaises(ValueError):
            self.bridge_a.call('reprise_memory_link', {'src_id': item_a1['id'], 'dst_id': item_a1['id'], 'rel': 'relates_to'})

        linked = self.bridge_a.call('reprise_memory_link', {
            'src_id': item_a1['id'], 'dst_id': item_a2['id'], 'rel': 'derived_from', 'weight': 0.8,
        })
        self.assertEqual(linked['status'], 'finished')
        fetched = self.bridge_a.call('reprise_memory_get', {
            'item_id': item_a1['id'], 'include_neighbors': True, 'max_depth': 2,
        })
        self.assertEqual([n['id'] for n in fetched['neighbors']], [item_a2['id']])

    def test_project_recall_prefers_memory_sqlite_without_vault(self):
        with ms.MemoryStore(self.state) as store:
            sid = store.ensure_scope('project', scope_id=self.pid_a, project_id=self.pid_a)
            store.put_item(sid, kind='fact', trust_level='operator_asserted',
                           title='Sécurité mémoire', body='Relevé des classements dans memory unifiée')
        out = io.StringIO()
        with mock.patch('project_recall.state_directory', return_value=self.state), \
             mock.patch('orchestrator_memory.Memory', side_effect=AssertionError('must not touch legacy Vault')), \
             mock.patch('sys.stdout', out):
            code = pr.main(self.root_a, ['memory-recall', '--project-id', self.pid_a],
                           stdin=io.StringIO(json.dumps({'text': 'securite memoire classements'})))
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload['status'], 'ok')
        self.assertEqual(len(payload['facts']), 1)
        self.assertEqual(payload['facts'][0]['trust_level'], 'operator_asserted')

    def test_apple_pilot_memory_unified_search(self):
        replies = []
        service = apple_pilot_service.Service(self.state, replies.append)
        self.addCleanup(service.shutdown)
        service.handle({
            'id': str(uuid.uuid4()), 'op': 'memory_unified_search', 'enabled': False,
            'project_id': self.pid_a, 'query': 'memoire', 'authoritative_only': False, 'limit': 5,
        })
        self.assertEqual(replies[-1]['status'], 'not_enabled')

        service.handle({
            'id': str(uuid.uuid4()), 'op': 'memory_unified_search', 'enabled': True,
            'project_id': self.pid_a, 'query': 'memoire', 'authoritative_only': False, 'limit': 5,
        })
        self.assertEqual(replies[-1]['status'], 'finished')
        self.assertEqual(replies[-1]['items'], [])
        self.assertFalse((self.state / ms.DIR_NAME).exists())

        with ms.MemoryStore(self.state) as store:
            sid = store.ensure_scope('project', scope_id=self.pid_a, project_id=self.pid_a)
            op_item = store.put_item(sid, kind='decision', trust_level='operator_asserted',
                                     title='Rappel unifié', body='DecisionPilotUnique validee')
            store.put_item(sid, kind='session_note', trust_level='harness_asserted',
                           title='Note harness', body='DecisionPilotUnique brouillon')

        service.handle({
            'id': str(uuid.uuid4()), 'op': 'memory_unified_search', 'enabled': True,
            'project_id': self.pid_a, 'query': 'DecisionPilotUnique', 'authoritative_only': False, 'limit': 5,
        })
        self.assertEqual(replies[-1]['count'], 2)
        service.handle({
            'id': str(uuid.uuid4()), 'op': 'memory_unified_search', 'enabled': True,
            'project_id': self.pid_a, 'query': 'DecisionPilotUnique', 'authoritative_only': True, 'limit': 5,
        })
        self.assertEqual([i['id'] for i in replies[-1]['items']], [op_item['id']])

        service.handle({
            'id': str(uuid.uuid4()), 'op': 'memory_unified_search', 'enabled': True,
            'project_id': str(uuid.uuid4()), 'query': 'DecisionPilotUnique', 'authoritative_only': False, 'limit': 5,
        })
        self.assertEqual(replies[-1]['status'], 'invalid_memory_request')


if __name__ == '__main__':
    unittest.main()
