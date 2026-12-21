"""#324 : retrait du connecteur reprise-memory des installations gérées.

Fixtures locales isolées : le runtime délègue à l'interpréteur de test et Vault
est un exécutable de test. Une installation antérieure est simulée en écrivant
exactement l'entrée et le manifeste des versions précédentes. Aucun client,
modèle ni configuration réelle n'est utilisé.
"""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import claude_integration as claude
import harness_integration as dsh
import memory_integration
import orchestrator_memory
import package_helpers
from project_registry import ProjectRegistry
import state_install
import test_harness_integration as harness_fixtures

VAULT = r'''
import base64, hashlib, json, sys
request=json.load(sys.stdin)
if request['purpose'] not in ('orchestrator-memory-v1','orchestrator-intent-v1') or request['interactive']:
 raise SystemExit(2)
data=base64.b64decode(request['payload'],validate=True)
if request['operation']=='seal':
 data=b'TEST:'+hashlib.sha256(data).digest()+data
elif request['operation']=='open':
 if not data.startswith(b'TEST:') or hashlib.sha256(data[37:]).digest()!=data[5:37]: raise SystemExit(3)
 data=data[37:]
else: raise SystemExit(4)
print(json.dumps(base64.b64encode(data).decode()))
'''


class MemoryConnectorRetirementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = package_helpers.package(SOURCE, self.base / 'Reprise.app')
        runtime = self.root.parent / 'runtime'
        (runtime / 'bin').mkdir(parents=True)
        executable = runtime / 'bin/python3'
        executable.write_text('#!/bin/sh\nexec ' + shlex.quote(sys.executable) + ' "$@"\n')
        executable.chmod(0o700)
        (runtime / 'runtime-manifest.json').write_text(json.dumps({'files': dsh.tree_files(runtime)}))
        payload = json.loads((self.root / 'payload-manifest.json').read_text())
        payload['runtime'] = {'fixture': True}
        (self.root / 'payload-manifest.json').write_text(json.dumps(payload))
        native = self.root.parent.parent / 'MacOS'; native.mkdir()
        (native / 'Vault').write_text('#!' + sys.executable + '\n' + VAULT)
        (native / 'Vault').chmod(0o700)
        (self.root.parent / 'native-manifest.json').write_text(json.dumps({'binaries': {
            'Vault': {'sha256': hashlib.sha256((native / 'Vault').read_bytes()).hexdigest()}}}))
        self.state = self.base / 'state'; state_install.initialize(self.state)
        self.patch = patch.dict(os.environ, {'REPRISE_STATE': str(self.state), 'PYTHONDONTWRITEBYTECODE': '1'})
        self.patch.start(); self.addCleanup(self.patch.stop)
        self.repo = self.base / 'repo'; self.repo.mkdir()
        self.git(self.repo, 'init', '-q')
        self.git(self.repo, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-q', '--allow-empty', '-m', 'fixture')
        self.claude_project = self.base / 'claude-worktree'
        self.git(self.repo, 'worktree', 'add', '-q', '--detach', str(self.claude_project))
        self.other = self.base / 'other'; self.other.mkdir(); self.git(self.other, 'init', '-q')
        with ProjectRegistry(self.state) as registry:
            self.project_id = registry.create('P', self.repo, self.repo)['id']
            registry.associate_workspace(self.project_id, 'harness', self.repo)
            registry.associate_workspace(self.project_id, 'claude', self.claude_project)
            self.other_id = registry.create('Q', self.other, self.other)['id']
            registry.associate_workspace(self.other_id, 'claude', self.other)
        self.dsh_home = self.base / 'dsh'
        folder = self.dsh_home / 'profiles/desktop'; folder.mkdir(parents=True)
        self.dsh_config = folder / 'cordis.patch.yml'; self.dsh_config.write_text('[]\n')
        self.claude_home = self.base / 'claude'; self.claude_home.mkdir()
        _, self.claude_config, self.claude_managed = claude.paths(self.claude_home)
        self.claude_config.parent.mkdir(parents=True)
        self.claude_config.write_text(json.dumps({'mcpServers': {'unrelated': {'command': 'preserve'}}}))

    def git(self, repo, *args):
        subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, timeout=10)

    @staticmethod
    def memory_crypt(data, purpose, operation):
        if operation == 'seal':
            return b'TEST:' + hashlib.sha256(data).digest() + data
        if operation == 'open' and data.startswith(b'TEST:') and hashlib.sha256(data[37:]).digest() == data[5:37]:
            return data[37:]
        raise ValueError('test vault rejected request')

    def dsh_plan(self, **kw):
        return dsh.plan(self.root, self.dsh_home, 'desktop', self.repo, **kw)

    def claude_plan(self, **kw):
        return claude.plan(self.root, self.claude_home, self.claude_project, **kw)

    def dsh_manifest_path(self):
        return dsh.context(self.dsh_home, 'desktop')[2] / 'managed.json'

    def simulate_legacy_dsh(self, access='write'):
        """Réécrit le bloc et le manifeste comme une version antérieure à #324."""
        dsh.apply(self.root, self.dsh_plan())
        path = self.dsh_manifest_path()
        old = json.loads(path.read_text())
        memory = {'access': access, 'project_id': self.project_id}
        entries = dsh._bridge_entries(Path(old['release']), old['state'], old['tools'], old['project'], 'desktop',
            dsh.context(self.dsh_home, 'desktop')[2], old.get('output_resume', False), old.get('output_resume_project'),
            old.get('desktop_socket'), old.get('bash_sandbox_disabled', False), memory, old.get('chatgpt_state'),
            dsh_program=old.get('dsh_program'), autoclaw_program=old.get('autoclaw_program'))
        self.assertIn('reprise-memory', [row['id'] for row in entries])
        text = self.dsh_config.read_text()
        _, block = dsh.split_block(text)
        new_block = dsh.START + '\n- insert: ' + json.dumps(entries, ensure_ascii=False) + '\n' + dsh.END + '\n'
        self.dsh_config.write_text(text.replace(block, new_block))
        path.write_text(dsh.encoded(dict(old, memory=memory, block_sha256=dsh.digest(new_block.encode()))))

    def simulate_legacy_claude(self, access='read'):
        claude.apply(self.root, self.claude_plan())
        _, _, managed = claude.paths(self.claude_home)
        old = json.loads((managed / 'managed.json').read_text())
        memory = {'access': access, 'project_id': self.project_id}
        entry = memory_integration.legacy_entry(old['release'], old['state'], memory, 'claude-desktop')
        value = json.loads(self.claude_config.read_text())
        value['mcpServers']['reprise-memory'] = entry
        self.claude_config.write_text(json.dumps(value))
        (managed / 'managed.json').write_text(claude.encoded(dict(old, memory=memory, memory_entry_sha256=claude.entry_hash(entry))))

    def test_new_plans_never_propose_memory_connector(self):
        a, b = self.dsh_plan(), self.claude_plan()
        for plan in (a, b):
            self.assertNotIn('memory', plan)
            self.assertNotIn('retired_memory_connector', plan)
        dsh.apply(self.root, a); claude.apply(self.root, b)
        self.assertNotIn('reprise-memory', self.dsh_config.read_text())
        self.assertNotIn('reprise_memory_mcp', self.dsh_config.read_text())
        self.assertNotIn('reprise-memory', json.loads(self.claude_config.read_text())['mcpServers'])
        skill = (dsh.context(self.dsh_home, 'desktop')[2] / 'skills/reprise-delegation/SKILL.md').read_text()
        self.assertNotIn('reprise-memory', skill)
        self.assertNotIn('reprise_memory_mcp', skill)
        self.assertFalse((self.root / 'reprise_memory_mcp.py').exists())
        self.assertFalse((self.root / 'reprise_memory_adapter.py').exists())
        self.assertIsNone(dsh.inspect(self.dsh_home, 'desktop')['memory_connector_legacy'])
        self.assertIsNone(claude.inspect(self.root, self.claude_home)['memory_connector_legacy'])
        # Les options CLI mémoire n'existent plus (argparse refuse).
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                dsh.main(self.root, ['harness-integration-plan', '--home', str(self.dsh_home), '--profile', 'desktop',
                    '--project', str(self.repo), '--memory-access', 'read'])
            with self.assertRaises(SystemExit):
                claude.main(self.root, ['claude-integration-plan', '--home', str(self.claude_home),
                    '--project', str(self.claude_project), '--memory-access', 'read'])

    def test_existing_installs_report_drift_and_next_plan_removes_entry(self):
        store = orchestrator_memory.Memory(self.state, crypt=self.memory_crypt)
        store.create_fact(self.project_id, '1ca68a04-a77c-4db9-9dfa-dfb5017104e8', 'fait conservé',
            {'kind': 'operator', 'reference': 'r', 'producer': 'p', 'observed_at': '2026-11-30'})
        stored = self.state / 'orchestrator-memory.noindex/memory.enc'
        memory_before = stored.read_bytes()
        self.simulate_legacy_dsh('write'); self.simulate_legacy_claude('read')
        # Dérive visible à l'inspection, refusée par verify, jamais retirée hors plan/apply.
        self.assertEqual(dsh.inspect(self.dsh_home, 'desktop')['memory_connector_legacy']['previous_access'], 'write')
        self.assertEqual(claude.inspect(self.root, self.claude_home)['memory_connector_legacy']['previous_access'], 'read')
        with self.assertRaisesRegex(ValueError, '#324'):
            dsh.verify(self.dsh_home, 'desktop', root=self.root, project=self.repo)
        with self.assertRaisesRegex(ValueError, '#324'):
            claude.verify(self.root, self.claude_home, project=self.claude_project)
        _, block = dsh.split_block(self.dsh_config.read_text())
        with self.assertRaisesRegex(ValueError, '#324'):
            dsh.reconcile_plan(self.root, self.dsh_home, 'desktop', self.repo, self.repo, dsh.digest(block.encode()))
        self.assertIn('reprise-memory', self.dsh_config.read_text())
        self.assertIn('reprise-memory', json.loads(self.claude_config.read_text())['mcpServers'])
        a, b = self.dsh_plan(), self.claude_plan()
        self.assertEqual(a['retired_memory_connector']['connector'], 'reprise-memory')
        self.assertEqual(b['retired_memory_connector']['previous_access'], 'read')
        self.assertTrue(a['changes']); self.assertTrue(b['changes'])
        dsh.apply(self.root, a); claude.apply(self.root, b)
        self.assertNotIn('reprise-memory', self.dsh_config.read_text())
        servers = json.loads(self.claude_config.read_text())['mcpServers']
        self.assertNotIn('reprise-memory', servers)
        self.assertEqual(servers['unrelated'], {'command': 'preserve'})
        for path in (self.dsh_manifest_path(), claude.paths(self.claude_home)[2] / 'managed.json'):
            manifest = json.loads(path.read_text())
            self.assertNotIn('memory', manifest); self.assertNotIn('memory_entry_sha256', manifest)
        dsh.verify(self.dsh_home, 'desktop', root=self.root, project=self.repo)
        claude.verify(self.root, self.claude_home, project=self.claude_project)
        # Plans suivants idempotents ; données mémoire intactes.
        self.assertEqual(self.dsh_plan()['changes'], []); self.assertEqual(self.claude_plan()['changes'], [])
        self.assertNotIn('retired_memory_connector', self.dsh_plan())
        self.assertEqual(stored.read_bytes(), memory_before)

    def test_remove_action_also_drops_legacy_memory_keys(self):
        self.simulate_legacy_dsh('read'); self.simulate_legacy_claude('write')
        claude.apply(self.root, self.claude_plan(action='remove'))
        dsh.apply(self.root, self.dsh_plan(action='remove'))
        self.assertNotIn('reprise-memory', self.dsh_config.read_text())
        self.assertNotIn('reprise-memory', json.loads(self.claude_config.read_text())['mcpServers'])
        self.assertNotIn('memory', json.loads(self.dsh_manifest_path().read_text()))
        self.assertNotIn('memory', json.loads((claude.paths(self.claude_home)[2] / 'managed.json').read_text()))

    def test_customized_or_unmanaged_entries_are_never_removed_silently(self):
        value = json.loads(self.claude_config.read_text())
        value['mcpServers']['reprise-memory'] = {'command': 'foreign'}
        self.claude_config.write_text(json.dumps(value))
        before = self.claude_config.read_bytes()
        with self.assertRaises(ValueError): self.claude_plan()
        self.assertTrue(claude.inspect(self.root, self.claude_home)['memory_entry_unmanaged'])
        self.assertEqual(self.claude_config.read_bytes(), before)
        self.dsh_config.write_text('- insert: [{"id": "reprise-memory", "name": "foreign"}]\n')
        with self.assertRaises(ValueError): self.dsh_plan()
        self.assertIn('foreign', self.dsh_config.read_text())
        # Entrée gérée puis personnalisée : refus, aucun écrasement.
        self.claude_config.write_text(json.dumps({'mcpServers': {'unrelated': {'command': 'preserve'}}}))
        self.simulate_legacy_claude('read')
        value = json.loads(self.claude_config.read_text())
        value['mcpServers']['reprise-memory']['args'].append('--foreign')
        self.claude_config.write_text(json.dumps(value))
        changed = self.claude_config.read_bytes()
        with self.assertRaises(ValueError): self.claude_plan()
        self.assertEqual(self.claude_config.read_bytes(), changed)

    def test_cli_plan_preserves_existing_dsh_permissions(self):
        dsh.apply(self.root, self.dsh_plan(output_resume=True, agent_role='coordinator'))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = dsh.main(self.root, ['harness-integration-plan', '--home', str(self.dsh_home), '--profile', 'desktop',
                '--project', str(self.repo), '--action', 'install'])
        self.assertEqual(code, 0)
        plan = json.loads(output.getvalue())['plan']
        self.assertTrue(plan['output_resume'])
        self.assertNotIn('codex_workspace_write', plan); self.assertEqual(plan['agent_role'], 'coordinator')
        self.assertNotIn('memory', plan)

    def test_cli_never_moves_implicit_permissions_to_another_project_and_can_revoke(self):
        self.dsh_config.write_text(harness_fixtures.HarnessIntegrationTests.asi1_profile(None))
        dsh.apply(self.root, self.dsh_plan(
            output_resume=True, asi1_effort=True, bash_sandbox_disabled=True, agent_role='coordinator'))
        before = self.dsh_config.read_bytes()
        output = io.StringIO()
        arguments = ['harness-integration-plan', '--home', str(self.dsh_home), '--profile', 'desktop',
                     '--project', str(self.other), '--action', 'install']
        with contextlib.redirect_stdout(output):
            code = dsh.main(self.root, arguments)
        self.assertEqual(code, 1)
        self.assertEqual(self.dsh_config.read_bytes(), before)
        with self.assertRaises(ValueError):
            dsh.plan(self.root, self.dsh_home, 'desktop', self.other)
        # Explicit inverse flags revoke in-place without removing the integration.
        for project in (self.repo, self.other):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = dsh.main(self.root, ['harness-integration-plan', '--home', str(self.dsh_home),
                    '--profile', 'desktop', '--project', str(project), '--action', 'install',
                    '--no-output-resume',
                    '--no-asi1-effort', '--enable-bash-sandbox', '--agent-role', 'standard'])
            self.assertEqual(code, 0)
            plan = json.loads(output.getvalue())['plan']
            self.assertFalse(plan.get('output_resume', False))
            self.assertFalse(plan.get('asi1_effort', False))
            self.assertFalse(plan.get('bash_sandbox_disabled', False))
            dsh.apply(self.root, plan)
            self.assertNotIn('--codex-workspace-write', self.dsh_config.read_text())
            self.assertNotIn('"disabled": true', self.dsh_config.read_text())
