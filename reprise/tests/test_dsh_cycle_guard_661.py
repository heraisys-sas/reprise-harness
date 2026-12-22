"""#661 : garde anti-auto-délégation, anti-cycle, profondeur max 3 sauts et reprise-dsh."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dsh_expert  # noqa: E402
import expert_mcp  # noqa: E402
import expert_router  # noqa: E402
import harness_integration  # noqa: E402


class CycleGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'proj'
        self.root.mkdir()
        self.state = Path(self.tmp.name) / 'state'

    def bridge(self, **kw):
        return expert_mcp.Bridge(str(self.root), {}, str(self.state), **kw)

    def test_parse_call_chain_deduplicates_and_preserves_order(self):
        self.assertEqual(expert_mcp.parse_call_chain('dsh, claude-code, dsh, , codex'), ('dsh', 'claude-code', 'codex'))
        self.assertEqual(expert_mcp.parse_call_chain(['dsh', 'dsh', 'chatgpt']), ('dsh', 'chatgpt'))
        self.assertEqual(expert_mcp.parse_call_chain(''), ())

    def test_self_delegation_refused_without_admission(self):
        b = self.bridge(caller_backend='dsh')
        self.addCleanup(b.db.close)
        res = b._call('reprise_delegate', {'question': 'hi', 'kind': 'expertise', 'backend': 'dsh'})
        self.assertEqual(res['status'], 'refused')
        self.assertEqual(res['reason_code'], 'self_delegation_refused')
        self.assertFalse(res['dispatched'])
        self.assertEqual(b.db.execute('SELECT COUNT(*) FROM delegation_requests').fetchone()[0], 0)

    def test_indirect_cycle_refused(self):
        b = self.bridge(caller_backend='claude-code', call_chain=('dsh',))
        self.addCleanup(b.db.close)
        res = b._call('reprise_delegate', {'question': 'hi', 'kind': 'expertise', 'backend': 'dsh'})
        self.assertEqual(res['status'], 'refused')
        self.assertEqual(res['reason_code'], 'delegation_cycle_refused')
        self.assertFalse(res['dispatched'])

    def test_depth_limit_allows_hop_3_and_refuses_hop_4(self):
        b3 = self.bridge(caller_backend='claude-code', call_chain=('dsh',))
        self.addCleanup(b3.db.close)
        self.assertIsNone(b3._delegation_guard('codex'))
        self.assertEqual(b3._next_call_chain('codex'), ('dsh', 'claude-code', 'codex'))

        b4 = self.bridge(caller_backend='codex', call_chain=('dsh', 'claude-code'))
        self.addCleanup(b4.db.close)
        res = b4._delegation_guard('chatgpt')
        self.assertEqual(res['status'], 'refused')
        self.assertEqual(res['reason_code'], 'delegation_depth_exceeded')
        self.assertEqual(res['max_depth'], 3)
        self.assertEqual(res['depth'], 3)

    def test_router_excludes_caller_and_call_chain(self):
        b = self.bridge(caller_backend='dsh', call_chain=('codex',))
        self.addCleanup(b.db.close)
        with mock.patch.object(expert_router, '_configured_backends',
                               return_value=['codex', 'dsh', 'claude-code']), \
             mock.patch.object(expert_router, 'auto_route_ready', return_value={}):
            excluded = expert_router.excluded_backends(b, 'chatgpt')
            self.assertEqual(excluded, {'dsh', 'codex', 'chatgpt'})
            self.assertEqual(
                expert_router._exclude(b, None, ['codex', 'dsh', 'claude-code']),
                ['claude-code'],
            )

    def test_dsh_child_environment_propagates_call_chain(self):
        with mock.patch.dict(os.environ, {'REPRISE_CALL_CHAIN': 'codex,claude-code'}, clear=False):
            env = dsh_expert.child_environment(checkpoint_run_root=self.tmp.name)
            self.assertEqual(env['REPRISE_CALL_CHAIN'], 'codex,claude-code,dsh')
        env2 = dsh_expert.child_environment(checkpoint_run_root=self.tmp.name, call_chain=('dsh', 'claude-code'))
        self.assertEqual(env2['REPRISE_CALL_CHAIN'], 'dsh,claude-code')

    def test_verify_detects_missing_caller_backend_on_reprise_dsh(self):
        home = Path(self.tmp.name) / '.dsh'
        folder = home / 'profiles' / 'reprise-dsh'
        managed = folder / '.reprise'
        managed.mkdir(parents=True, mode=0o700)
        entries = harness_integration._bridge_entries(
            Path('/rel'), str(self.state), harness_integration.OBSERVE + harness_integration.DELEGATE,
            str(self.root), 'desktop', managed)  # volontairement sans --caller-backend dsh
        block = (harness_integration.START + '\n- insert: '
                 + json.dumps(entries, ensure_ascii=False) + '\n'
                 + harness_integration.END + '\n')
        (folder / 'cordis.patch.yml').write_text(block, encoding='utf-8')
        manifest = {
            'format': 1, 'status': 'installed', 'profile': 'reprise-dsh',
            'project': str(self.root.resolve()), 'state': str(self.state),
            'release': '/rel', 'tools': list(harness_integration.OBSERVE + harness_integration.DELEGATE),
            'block_sha256': harness_integration.digest(block.encode('utf-8')),
            'managed_files': {},
        }
        (managed / 'managed.json').write_text(json.dumps(manifest), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '--caller-backend dsh'):
            harness_integration.verify(home, 'reprise-dsh')


if __name__ == '__main__':
    unittest.main()
