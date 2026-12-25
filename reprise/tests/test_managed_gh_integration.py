"""reprise-gh géré pour DSH et Claude Desktop (#270 lot 4a), en fixtures isolées.

L'état gh (S) est un dossier temporaire substitué à DEFAULT_STATE_DIR ; le
runtime délègue à l'interpréteur de test. Aucun client, aucune config réelle,
aucun appel réseau : la sonde se limite à initialize/tools/list.
"""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import claude_integration as claude
import gh_integration
import harness_integration as dsh
import operator_presence
import package_helpers
import reprise_gh_actors
import reprise_gh_pulls
import state_install

WRITE_TOOLS = sorted(gh_integration.WRITE_TOOLS)


class ManagedGhTests(unittest.TestCase):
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
        (self.root.parent / 'native-manifest.json').write_text(json.dumps({'binaries': {}}))
        self.state = self.base / 'state'; state_install.initialize(self.state)
        self.env = patch.dict(os.environ, {'REPRISE_STATE': str(self.state), 'PYTHONDONTWRITEBYTECODE': '1'})
        self.env.start(); self.addCleanup(self.env.stop)
        self.default = patch.object(reprise_gh_actors, 'DEFAULT_STATE_DIR', str(self.base))
        self.default.start(); self.addCleanup(self.default.stop)
        self.presence = patch.object(operator_presence, 'confirm', return_value=True)
        self.presence.start(); self.addCleanup(self.presence.stop)
        self.gh = self.base  # S = parent de l'état Reprise
        self.registry = self.gh / 'gh-actors.sqlite'
        self.audit = self.gh / 'gh-audit.jsonl'
        self.repo = self.base / 'repo'; self.repo.mkdir()
        self.dsh_home = self.base / 'dsh'
        for profile in ('desktop', 'other'):
            folder = self.dsh_home / 'profiles' / profile; folder.mkdir(parents=True)
            (folder / 'cordis.patch.yml').write_text('[]\n')
        self.dsh_config = self.dsh_home / 'profiles/desktop/cordis.patch.yml'
        self.claude_home = self.base / 'claude'; self.claude_home.mkdir()
        _, self.claude_config, self.claude_managed = claude.paths(self.claude_home)
        self.claude_config.parent.mkdir(parents=True)
        self.claude_config.write_text(json.dumps({'mcpServers': {'unrelated': {'command': 'preserve'}}}))
        self.outputs = []

    # -- helpers ---------------------------------------------------------
    def dsh_plan(self, profile='desktop', **kw):
        return dsh.plan(self.root, self.dsh_home, profile, self.repo, **kw)

    def claude_plan(self, **kw):
        return claude.plan(self.root, self.claude_home, self.repo, **kw)

    def token(self, actor='dsh-desktop'):
        return gh_integration.token_path(self.gh, actor)

    def dsh_entry(self, profile='desktop'):
        text = (self.dsh_home / 'profiles' / profile / 'cordis.patch.yml').read_text()
        _, block = dsh.split_block(text)
        rows = [row['config'] for row in dsh.block_entries(block) if row['id'] == 'reprise-gh']
        return {k: rows[0][k] for k in ('command', 'args')} if rows else None

    def claude_entry(self):
        return json.loads(self.claude_config.read_text())['mcpServers'].get('reprise-gh')

    def run_main(self, module, argv, stdin=None):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch('sys.stdin', io.StringIO(stdin or '')):
            code = module.main(self.root, argv)
        self.outputs.append(output.getvalue())
        return code, json.loads(output.getvalue())

    def expected(self, release, actor, access):
        args = ['-E', '-s', '-B', str(Path(release) / 'Contents/Resources/helpers/reprise_gh_mcp.py'),
                '--actor', actor, '--registry', str(self.registry), '--policy', str(self.gh / 'gh-policy.json'),
                '--audit', str(self.audit)]
        if access == 'write':
            args += ['--token-file', str(self.token(actor)), '--allow-write']
        args += ['--verify-state', str(self.state)]  # #327 : même état que --state du pont
        return {'command': str(Path(release) / 'Contents/Resources/runtime/bin/python3'), 'args': args}

    def install_write(self):
        code, planned = self.run_main(dsh, ['harness-integration-plan', '--home', str(self.dsh_home), '--profile',
            'desktop', '--project', str(self.repo), '--action', 'install', '--gh-access', 'write'])
        self.assertEqual(code, 0)
        self.assertEqual(planned['plan']['gh_token']['action'], 'issue')
        self.assertEqual(self.run_main(dsh, ['harness-integration-apply'], json.dumps(planned))[0], 0)
        code, cplanned = self.run_main(claude, ['claude-integration-plan', '--home', str(self.claude_home),
            '--project', str(self.repo), '--gh-access', 'write'])
        self.assertEqual(code, 0)
        self.assertEqual(self.run_main(claude, ['claude-integration-apply'], json.dumps(cplanned))[0], 0)
        return planned['plan'], cplanned['plan']

    def secret(self, actor):
        return self.token(actor).read_text().strip()

    # -- tests -----------------------------------------------------------
    def test_exact_commands_private_tokens_verify_and_no_secret_anywhere(self):
        dplan, cplan = self.install_write()
        self.assertEqual(self.dsh_entry(), self.expected(dplan['release'], 'dsh-desktop', 'write'))
        self.assertEqual(self.claude_entry(), self.expected(cplan['release'], 'claude-desktop', 'write'))
        # #327 : l'entrée gh lit les verdicts dans le même état que --state du pont expert.
        text = (self.dsh_home / 'profiles' / 'desktop' / 'cordis.patch.yml').read_text()
        bridge = [row['config']['args'] for row in dsh.block_entries(dsh.split_block(text)[1])
                  if row['id'] == 'reprise-codex-expert'][0]
        gh_args = self.dsh_entry()['args']
        self.assertEqual(gh_args[gh_args.index('--verify-state') + 1], bridge[bridge.index('--state') + 1])
        self.assertEqual(json.loads(self.claude_config.read_text())['mcpServers']['unrelated'], {'command': 'preserve'})
        tokens = self.gh / 'gh-tokens'
        self.assertEqual(stat.S_IMODE(tokens.stat().st_mode), 0o700)
        for actor in ('dsh-desktop', 'claude-desktop'):
            self.assertEqual(stat.S_IMODE(self.token(actor).stat().st_mode), 0o600)
            self.assertFalse(self.token(actor).resolve().is_relative_to(SOURCE.parent))
        store = reprise_gh_actors.ActorRegistry(str(self.registry))
        rows = {row['actor']: row for row in store.list()}; store.close()
        self.assertEqual(rows['dsh-desktop']['harness'], 'dsh')
        self.assertEqual(rows['claude-desktop']['harness'], 'claude-desktop')
        audit = [json.loads(line) for line in self.audit.read_text().splitlines()]
        issued = [line for line in audit if line['method'] == 'ACTORS_ISSUE']
        self.assertEqual(sorted(line['path'] for line in issued), ['claude-desktop', 'dsh-desktop'])
        self.assertTrue(all(line['channel'] == 'integration' and line['token_id'] for line in issued))
        before_audit = self.audit.read_bytes()
        evidence = [dsh.verify(self.dsh_home, 'desktop', root=self.root, project=self.repo)['gh'],
                    claude.verify(self.root, self.claude_home, project=self.repo)['gh']]
        for probe in evidence:
            self.assertEqual((probe['auth'], probe['tools'], probe['client_loaded']), ('ok', WRITE_TOOLS, 'unknown'))
            self.assertFalse(probe['residual_token_file'])
        self.assertEqual(self.audit.read_bytes(), before_audit)  # sonde : audit temporaire
        secrets = [self.secret('dsh-desktop'), self.secret('claude-desktop')]
        blobs = list(self.outputs) + [json.dumps(dplan), json.dumps(cplan), json.dumps(evidence)]
        for folder in (self.dsh_home, self.claude_home, self.gh / 'integration-releases', self.state):
            for path in folder.rglob('*'):
                if path.is_file() and not path.is_symlink():
                    blobs.append(path.read_bytes().decode('utf-8', 'replace'))
        blobs.append(self.audit.read_text())
        for blob in blobs:
            # Les docs embarquées citent le format « rgh_<token_id>_… » : on cherche une forme réelle.
            self.assertIsNone(re.search(r'rgh_[0-9a-f]{16}_', blob))
            for value in secrets:
                self.assertNotIn(value, blob)
        self.assertTrue((self.dsh_home / 'profiles/desktop/.reprise/operation.json').is_file())

    def test_replan_is_idempotent_and_reuses_token(self):
        self.install_write()
        token_id = reprise_gh_actors.verify(self.secret('dsh-desktop'), str(self.registry))[2]
        again = self.dsh_plan()
        self.assertEqual(again['changes'], [])
        self.assertEqual((again['gh_token']['action'], again['gh_token']['token_id']), ('reuse', token_id))
        self.assertFalse(dsh.apply(self.root, again)['changed'])
        explicit = self.dsh_plan(gh_access='write')
        self.assertEqual(explicit['gh_token']['action'], 'reuse')
        self.assertFalse(claude.apply(self.root, self.claude_plan())['changed'])
        self.assertEqual(reprise_gh_actors.verify(self.secret('dsh-desktop'), str(self.registry))[2], token_id)

    def test_operator_revoke_is_never_undone_without_explicit_write(self):
        self.install_write()
        before = self.secret('dsh-desktop'), self.secret('claude-desktop')
        store = reprise_gh_actors.ActorRegistry(str(self.registry))
        store.revoke('dsh-desktop'); store.revoke('claude-desktop'); store.close()
        # verify signale le repli sans échouer ni révoquer.
        probe = dsh.verify(self.dsh_home, 'desktop', root=self.root)['gh']
        self.assertEqual((probe['effective_access'], probe['reason'], probe['update_required'], probe['tools']),
                         ('read', 'token_revoked', True, ['reprise_gh_read']))
        # Même appel que managed_update.plan : aucune option gh → repli read, plan non refusé.
        dplan = dsh.plan(self.root, self.dsh_home, 'desktop', self.repo, agent_role='standard',
                         output_resume=False, output_resume_project=None, asi1_effort=False)
        cplan = claude.plan(self.root, self.claude_home, self.repo)
        for planned in (dplan, cplan):
            self.assertEqual((planned['gh']['access'], planned['gh']['reason']), ('read', 'token_revoked'))
            self.assertEqual(planned['gh_token']['action'], 'revoke')  # aucune réémission
        self.assertEqual((self.secret('dsh-desktop'), self.secret('claude-desktop')), before)
        dsh.apply(self.root, dplan); claude.apply(self.root, cplan)
        self.assertEqual(self.dsh_entry(), self.expected(dplan['release'], 'dsh-desktop', 'read'))
        self.assertEqual(self.claude_entry(), self.expected(cplan['release'], 'claude-desktop', 'read'))
        self.assertFalse(self.token('dsh-desktop').exists())
        store = reprise_gh_actors.ActorRegistry(str(self.registry))
        self.assertEqual(sorted(row['actor'] for row in store.list()), ['claude-desktop', 'dsh-desktop']); store.close()
        again = self.dsh_plan()
        self.assertEqual((again['gh']['access'], again['changes'], again['gh_token']['action']), ('read', [], 'none'))
        self.assertNotIn('reason', again['gh'])
        self.assertEqual(dsh.verify(self.dsh_home, 'desktop', root=self.root)['gh']['reason'], None)
        rotated = self.dsh_plan(gh_access='write')
        self.assertEqual(rotated['gh_token']['action'], 'issue')
        self.assertTrue(dsh.apply(self.root, rotated)['changed'])
        self.assertNotEqual(self.secret('dsh-desktop'), before[0])
        self.assertEqual(reprise_gh_actors.verify(self.secret('dsh-desktop'), str(self.registry))[0], 'ok')
        claude.apply(self.root, self.claude_plan(gh_access='write'))
        self.assertEqual(reprise_gh_actors.verify(self.secret('claude-desktop'), str(self.registry))[0], 'ok')

    def test_downgrade_and_remove_revoke_before_rewrite_then_unlink(self):
        dplan, cplan = self.install_write()
        old = self.secret('dsh-desktop'), self.secret('claude-desktop')
        seen = []
        original = gh_integration.revoke

        def spy(gh_dir, actor):
            seen.append((actor, '--allow-write' in self.dsh_config.read_text(),
                         'reprise-gh' in json.loads(self.claude_config.read_text())['mcpServers']))
            return original(gh_dir, actor)
        with patch.object(gh_integration, 'revoke', spy):
            down = self.dsh_plan(gh_access='read')
            self.assertEqual(down['gh_token']['action'], 'revoke')
            dsh.apply(self.root, down)
            self.assertEqual(seen[-1][:2], ('dsh-desktop', True))  # entrée write encore en place
            claude.apply(self.root, self.claude_plan(gh_access='off'))
            self.assertEqual(seen[-1], ('claude-desktop', False, True))
        self.assertEqual(reprise_gh_actors.verify(old[0], str(self.registry))[0], 'revoked')
        self.assertEqual(reprise_gh_actors.verify(old[1], str(self.registry))[0], 'revoked')
        self.assertFalse(self.token('dsh-desktop').exists())
        self.assertFalse(self.token('claude-desktop').exists())
        self.assertEqual(self.dsh_entry(), self.expected(dplan['release'], 'dsh-desktop', 'read'))
        self.assertIsNone(self.claude_entry())
        probe = dsh.verify(self.dsh_home, 'desktop', root=self.root)['gh']
        self.assertEqual((probe['tools'], probe['residual_token_file']), (['reprise_gh_read'], False))
        self.assertEqual(claude.verify(self.root, self.claude_home)['gh']['configured'], False)
        # Résidu signalé par verify, jamais masqué.
        descriptor = os.open(self.token('dsh-desktop'), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(descriptor, b'residue\n'); os.close(descriptor)
        self.assertTrue(dsh.verify(self.dsh_home, 'desktop', root=self.root)['gh']['residual_token_file'])
        self.token('dsh-desktop').unlink()
        dsh.apply(self.root, self.dsh_plan(gh_access='write'))
        claude.apply(self.root, self.claude_plan(gh_access='write'))
        dsh.apply(self.root, self.dsh_plan(action='remove'))
        claude.apply(self.root, self.claude_plan(action='remove'))
        self.assertFalse(self.token('dsh-desktop').exists())
        self.assertFalse(self.token('claude-desktop').exists())
        self.assertNotIn('reprise-gh', self.dsh_config.read_text())
        self.assertIsNone(self.claude_entry())
        store = reprise_gh_actors.ActorRegistry(str(self.registry))
        self.assertTrue(all(row['revoked_at'] for row in store.list())); store.close()
        # Retrait : jamais de réactivation implicite.
        self.assertEqual(self.dsh_plan()['gh']['access'], 'off')
        self.assertEqual(self.claude_plan()['gh']['access'], 'off')

    def test_unmanaged_entries_are_never_adopted(self):
        value = json.loads(self.claude_config.read_text())
        value['mcpServers']['reprise-gh'] = {'command': 'foreign'}
        self.claude_config.write_text(json.dumps(value))
        with self.assertRaises(ValueError):
            self.claude_plan(gh_access='read')
        self.dsh_config.write_text('- insert: [{"id": "reprise-gh", "name": "foreign"}]\n')
        with self.assertRaises(ValueError):
            self.dsh_plan(gh_access='read')
        self.assertFalse(self.registry.exists())

    def test_stale_plan_after_concurrent_issue_replace_is_refused(self):
        self.install_write()
        stale = self.dsh_plan(gh_access='write')
        outside = self.base / 'operator-tokens'; outside.mkdir(mode=0o700)
        store = reprise_gh_actors.ActorRegistry(str(self.registry))
        store.issue('dsh-desktop', 'dsh', str(outside / 'manual.token'), replace=True); store.close()
        config = self.dsh_config.read_bytes()
        with self.assertRaises(ValueError):
            dsh.apply(self.root, stale)
        self.assertEqual(self.dsh_config.read_bytes(), config)

    def test_two_dsh_profiles_count_as_one_harness_for_cross_review(self):
        self.install_write()
        dsh.apply(self.root, self.dsh_plan(profile='other', gh_access='write'))
        identities = {}
        for actor in ('dsh-desktop', 'dsh-other', 'claude-desktop'):
            auth, owner, token_id, harness = reprise_gh_actors.verify(self.secret(actor), str(self.registry))
            identities[actor] = reprise_gh_pulls.identity(owner, harness, auth, token_id)
        self.assertEqual(identities['dsh-other']['harness'], 'dsh')
        params = {'min_reviewers': 1, 'min_reviewers_unknown_author': 2, 'distinct_from_author': True}
        same = reprise_gh_pulls.evaluate(params, identities['dsh-desktop'],
                                         [{'harness': identities['dsh-other']['harness'], 'verdict': 'approve'}])
        self.assertFalse(same['satisfied'])
        other = reprise_gh_pulls.evaluate(params, identities['dsh-desktop'],
                                          [{'harness': identities['claude-desktop']['harness'], 'verdict': 'approve'}])
        self.assertTrue(other['satisfied'])

    def test_symlinked_or_nonconforming_token_files_are_refused(self):
        tokens = self.gh / 'gh-tokens'; tokens.mkdir(mode=0o700)
        target = self.base / 'elsewhere'; target.write_text('x\n'); target.chmod(0o600)
        self.token().symlink_to(target)
        with self.assertRaisesRegex(ValueError, 'symbolique'):
            self.dsh_plan(gh_access='write')
        self.token().unlink()
        self.token().write_text('rgh_0000000000000000_' + 'a' * 30 + '\n'); self.token().chmod(0o644)
        with self.assertRaisesRegex(ValueError, 'non conforme'):
            self.dsh_plan(gh_access='write')
        self.token().chmod(0o600)
        with patch.object(reprise_gh_actors.os, 'getuid', return_value=os.getuid() + 1):
            with self.assertRaisesRegex(ValueError, 'non conforme'):
                self.dsh_plan(gh_access='write')
        self.token().unlink(); tokens.rmdir()
        tokens.symlink_to(self.base / 'operator-dir', target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'symbolique'):
            self.dsh_plan(gh_access='write')
        self.assertFalse(self.registry.exists())

    def test_nonstandard_state_and_metaai_write_are_refused(self):
        with patch.object(reprise_gh_actors, 'DEFAULT_STATE_DIR', str(self.base / 'elsewhere')):
            with self.assertRaisesRegex(ValueError, 'emplacement standard'):
                self.dsh_plan(gh_access='read')
            with self.assertRaisesRegex(ValueError, 'emplacement standard'):
                self.claude_plan(gh_access='write')
        with self.assertRaises(ValueError):
            gh_integration.selected(None, 'write', actor=gh_integration.METAAI_ACTOR)
        with self.assertRaises(ValueError):
            gh_integration.dsh_actor('p' * 61)

    def test_reformatted_block_with_gh_entry_is_accepted_and_reconciled(self):
        self.install_write()
        text = self.dsh_config.read_text()
        entries = json.loads(re.search(r'^- insert: (\[.*\])$', text, re.M).group(1))
        pretty = '\n'.join('    ' + line for line in json.dumps(entries, indent=2).splitlines())
        base = text[:text.index(dsh.START)]
        self.dsh_config.write_text(base + dsh.START + '\n- insert:\n' + pretty + '\n' + dsh.END + '\n')
        evidence = dsh.verify(self.dsh_home, 'desktop', root=self.root)
        self.assertTrue(evidence['block_reconciled'])
        self.assertEqual(evidence['gh']['tools'], WRITE_TOOLS)
        proposed = self.dsh_plan()
        self.assertTrue(proposed['block_reconciled'])
        self.assertEqual(proposed['gh_token']['action'], 'reuse')
        dsh.apply(self.root, proposed)
        self.assertEqual(self.dsh_entry()['args'][-3:], ['--allow-write', '--verify-state', str(self.state)])
        self.assertEqual(self.dsh_plan()['changes'], [])

    def test_failed_issue_leaves_readonly_publication_and_explicit_write_recovers(self):
        def refuse(*args, **kwargs):
            raise reprise_gh_actors.ActorError('fixture refusal')
        with patch.object(reprise_gh_actors.ActorRegistry, 'issue', refuse):
            with self.assertRaisesRegex(ValueError, 'Émission gh refusée'):
                dsh.apply(self.root, self.dsh_plan(gh_access='write'))
            with self.assertRaisesRegex(ValueError, 'Émission gh refusée'):
                claude.apply(self.root, self.claude_plan(gh_access='write'))
        self.assertIn('--allow-write', self.dsh_entry()['args'])
        self.assertIn('--allow-write', self.claude_entry()['args'])
        self.assertNotIn('pending_plan', dsh.inspect(self.dsh_home, 'desktop'))
        self.assertFalse(self.token().exists())
        # Sans option : repli read visible, jamais d'émission.
        self.assertEqual((self.dsh_plan()['gh']['reason'], self.dsh_plan()['gh_token']['action']), ('token_missing', 'none'))
        self.assertEqual(self.claude_plan()['gh']['reason'], 'token_missing')
        recovered = self.dsh_plan(gh_access='write')
        self.assertEqual((recovered['changes'], recovered['gh_token']['action']), ([], 'issue'))
        self.assertTrue(dsh.apply(self.root, recovered)['changed'])
        self.assertTrue(claude.apply(self.root, self.claude_plan(gh_access='write'))['changed'])
        self.assertEqual(dsh.verify(self.dsh_home, 'desktop', root=self.root)['gh']['auth'], 'ok')
        self.assertEqual(claude.verify(self.root, self.claude_home)['gh']['auth'], 'ok')

    def test_shared_state_directory_is_refused_at_plan_time(self):
        self.gh.chmod(0o755)
        try:
            with self.assertRaisesRegex(ValueError, 'non privé'):
                self.dsh_plan(gh_access='write')
        finally:
            self.gh.chmod(0o700)

    def test_claude_gh_workspace_exposes_issue_tools_and_is_kept(self):
        """#299 : avec un workspace, Claude Desktop reçoit prendre / enregistrer / terminer."""
        work = self.base / 'work'
        subprocess.run(['git', 'init', '-q', str(work)], check=True)
        with self.assertRaises(ValueError):
            self.claude_plan(gh_access='write', gh_workspace=str(self.repo))  # pas un dépôt git
        code, planned = self.run_main(claude, ['claude-integration-plan', '--home', str(self.claude_home), '--project',
            str(self.repo), '--gh-access', 'write', '--gh-workspace', str(work)])
        self.assertEqual(code, 0)
        self.assertEqual(planned['plan']['gh_workspace'], {'path': str(work), 'requested': str(work), 'active': True})
        self.assertEqual(self.run_main(claude, ['claude-integration-apply'], json.dumps(planned))[0], 0)
        args = self.claude_entry()['args']
        self.assertEqual(args[args.index('--workspace') + 1], str(work))
        probe = claude.verify(self.root, self.claude_home, project=self.repo)['gh']
        self.assertEqual(probe['tools'], sorted(WRITE_TOOLS + list(gh_integration.ISSUE_TOOLS)))
        # Option omise : choix conservé, aucun changement.
        self.assertEqual(self.claude_plan()['changes'], [])
        # En lecture seule, le workspace reste noté mais n'ouvre aucun outil d'issue.
        plan = self.claude_plan(gh_access='read')
        self.assertFalse(plan['gh_workspace']['active'])
        claude.apply(self.root, plan)
        self.assertNotIn('--workspace', self.claude_entry()['args'])
        self.assertEqual(claude.verify(self.root, self.claude_home)['gh']['tools'], ['reprise_gh_read'])
        # Retrait : le choix est oublié.
        claude.apply(self.root, self.claude_plan(action='remove'))
        self.assertNotIn('gh_workspace', json.loads((self.claude_managed / 'managed.json').read_text()))
        self.assertNotIn('gh_workspace', self.claude_plan())

    def test_plans_without_gh_option_are_unchanged(self):
        plan = self.dsh_plan()
        self.assertNotIn('gh', plan); self.assertNotIn('gh_token', plan)
        self.assertNotIn('gh', self.claude_plan())


if __name__ == '__main__':
    unittest.main()
