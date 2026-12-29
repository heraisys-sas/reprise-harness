"""Disposable app/profile fixtures; never starts a client, service or model."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import managed_update as update
import package_helpers
import harness_integration as integration
import integration_kit
import release_build


class ManagedUpdateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.addCleanup(integration._restore_directory_writes, self.base)
        self.home = self.base / 'home'
        self.home.mkdir()
        self.state = self.home / 'Library/Application Support/Reprise/state'
        self.state.mkdir(parents=True)
        (self.state / 'valuable-result').write_text('preserve result and uncertainty barrier')
        self.source = self.fixture(self.base / 'source/Reprise.app', 'new')
        self.target = self.fixture(self.home / 'Applications/Reprise.app', 'old')
        self.running = patch.object(update, 'app_running', return_value=False)
        self.running.start();self.addCleanup(self.running.stop)

    def fixture(self, app, marker):
        helpers = package_helpers.package(SOURCE, app)
        runtime = helpers.parent / 'runtime'
        (runtime / 'bin').mkdir(parents=True)
        python = runtime / 'bin/python3'
        python.write_text('#!/bin/sh\nexit 99\n');python.chmod(0o700)
        (runtime / 'runtime-manifest.json').write_text(json.dumps({'files': integration.tree_files(runtime)}))
        payload = json.loads((helpers / 'payload-manifest.json').read_text())
        payload['runtime'] = {'fixture': True}
        (helpers / 'payload-manifest.json').write_text(json.dumps(payload))
        (app / 'Contents/marker').write_text(marker)
        proof = {'format': 1, 'git_commit': 'fixture', 'bundle': release_build.bundle_files(app)}
        (app / 'Contents/Resources/build-evidence.json').write_text(json.dumps(proof))
        return app

    def plan(self, **kwargs):
        return update.plan(self.source, self.target, self.home, self.state, **kwargs)

    def receipt(self, value):
        return update.operation(value) / 'receipt.json'

    def test_codex_component_uses_shared_plan_apply_verify(self):
        captured = []
        def codex_plan(root, home, state, names, ident=None):
            self.assertEqual(names, ['reprise-harness'])
            return {'id': ident, 'names': names, 'marker': 'shared-plan'}
        def codex_apply(value, root, home, state):
            captured.append(value)
            return {'status': 'written', 'operation': str(self.base / 'codex-operation'), 'client_loaded': 'unknown'}
        def codex_verify(value, root, home, state):
            captured.append(value)
            return {'ok': True, 'configuration_written': True, 'client_loaded': 'unknown'}
        with patch.object(update, 'codex_plan', side_effect=codex_plan), \
             patch.object(update, 'codex_apply', side_effect=codex_apply), \
             patch.object(update, 'codex_verify', side_effect=codex_verify):
            value = self.plan(components=('codex',), codex_entries=('reprise-harness',))
            result = update.apply(value)
            verification = update.verify(result['receipt'])
            self.assertTrue(verification['ok'])
            self.assertEqual(verification['client_loaded'], 'unknown')
            self.assertEqual(captured, [value['nested']['codex'], value['nested']['codex']])
            self.assertEqual(json.loads(Path(result['receipt']).read_text())['backups'], [])

    def test_plan_is_read_only_and_contains_no_user_content(self):
        before = integration.tree_files(self.home)
        value = self.plan()
        self.assertEqual(integration.tree_files(self.home), before)
        self.assertNotIn('preserve result', json.dumps(value))
        self.assertFalse(update.operation(value).exists())
        self.assertEqual(value['components'], ['app'])

    def scheduler_plist(self, release):
        plist = self.home / 'Library/LaunchAgents/local.agent-reprise.plist'
        plist.parent.mkdir(parents=True, exist_ok=True)
        resources = Path(release) / 'Contents/Resources'
        plist.write_bytes(plistlib.dumps({'Label': 'local.agent-reprise', 'ProgramArguments': [
            str(resources / 'runtime/bin/python3'), '-E', '-s', '-B', str(resources / 'helpers/reprise'), 'tick']}))

    def test_app_plan_reports_a_scheduler_on_another_release(self):
        # #604 : signalé dans le plan, jamais appliqué implicitement.
        self.assertNotIn('scheduler_drift', self.plan())
        releases = self.state.parent / 'integration-releases'
        old = releases / ('0' * 64)
        self.scheduler_plist(old)
        before = integration.tree_files(self.home)
        value = self.plan()
        self.assertEqual(integration.tree_files(self.home), before)
        self.assertEqual(str(old), value['scheduler_drift']['configured_release'])
        _, _, identity = integration.bundle_info(self.source / 'Contents/Resources/helpers')
        self.assertEqual(str(releases / identity), value['scheduler_drift']['expected_release'])
        self.assertTrue(any('composant scheduler' in a for a in value['manual_actions']))
        self.scheduler_plist(releases / identity)
        self.assertNotIn('scheduler_drift', self.plan())

    ALL = 'app,scheduler,harness,claude,codex,claude-code,antigravity'

    def cli_plan(self, *extra):
        out = io.StringIO()
        with redirect_stdout(out):
            code = update.main(['plan', '--bundle', str(self.source), '--app', str(self.target), '--home', str(self.home),
                                '--state', str(self.state), '--components', self.ALL, '--profile', 'desktop',
                                '--codex-entry', 'reprise-harness', '--activate-scheduler', *extra])
        return code, json.loads(out.getvalue())

    def test_managed_only_installs_the_app_alone_on_a_new_mac(self):
        # Mac neuf (#679) : ni app, ni état, ni harness, ni dossier Reprise.
        shutil.rmtree(self.target)
        shutil.rmtree(self.state.parent)
        code, refused = self.cli_plan()
        self.assertEqual((1, 'refused'), (code, refused['status']))
        before = integration.tree_files(self.home)
        code, result = self.cli_plan('--managed-only')
        self.assertEqual(0, code, result)
        self.assertEqual(integration.tree_files(self.home), before)
        self.assertEqual(['app'], result['plan']['components'])
        self.assertEqual(self.ALL.split(',')[1:], [s['component'] for s in result['skipped']])
        applied = update.apply(result['plan'])
        self.assertEqual('applied', applied['status'])
        self.assertTrue(update.verify(applied['receipt'])['ok'])
        self.assertFalse(self.state.exists())  # L'état reste à créer ou importer dans l'app.

    def prepared_state(self):
        (self.state / '.reprise-state.json').write_text('{"format": 1, "status": "ready"}')
        (self.state / 'tasks.sqlite').touch()

    def managed(self, folder, status='installed'):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'managed.json').write_text(json.dumps({'format': 1, 'status': status}))

    def managed_only(self):
        return update.managed_only(self.home, self.state, self.ALL.split(','), ['desktop'], ['reprise-harness'])

    def test_managed_only_keeps_everything_already_in_place(self):
        self.prepared_state()
        support = self.home / 'Library/Application Support/Reprise'
        for name in ('claude-integration', 'claude-code-integration', 'antigravity-integration'):
            self.managed(support / name)
        for name in ('desktop', 'autre', 'libre'):
            profile = self.home / '.dsh/profiles' / name
            profile.mkdir(parents=True);(profile / 'cordis.patch.yml').write_text('[]\n')
            if name != 'libre':
                self.managed(profile / '.reprise')
        (self.home / '.codex').mkdir()
        (self.home / '.codex/config.toml').write_text('[mcp_servers.reprise-harness]\ncommand = "x"\n')
        with patch.object(update.engines, 'executable', return_value='/bin/codex'):
            self.assertEqual((self.ALL.split(','), ['desktop'], ['reprise-harness'], []), self.managed_only())
        with patch.object(update.engines, 'executable', return_value=None):
            self.assertEqual(['codex'], [s['component'] for s in self.managed_only()[3]])

    def test_managed_only_skips_absent_or_removed_but_not_broken_integrations(self):
        self.prepared_state()
        claude = self.home / 'Library/Application Support/Reprise/claude-integration'
        self.managed(claude, 'removed')
        kept, profiles, entries, skipped = self.managed_only()
        self.assertEqual((['app', 'scheduler'], [], []), (kept, profiles, entries))
        self.assertEqual(['harness', 'claude', 'codex', 'claude-code', 'antigravity'], [s['component'] for s in skipped])
        (claude / 'managed.json').write_text('{"format": 99}')
        with self.assertRaisesRegex(ValueError, 'Manifeste Claude incompatible'):
            self.managed_only()

    def test_invalid_or_tampered_bundle_rejected_before_replacement(self):
        before = integration.tree_files(self.target)
        (self.source / 'Contents/marker').write_text('tampered')
        with self.assertRaisesRegex(ValueError, 'Bundle modifié'):
            self.plan()
        self.assertEqual(integration.tree_files(self.target), before)

    def test_destination_drift_refused_before_backup(self):
        value = self.plan()
        (self.target / 'Contents/unexpected').write_text('user change')
        with self.assertRaisesRegex(ValueError, 'périmé'):
            update.apply(value)
        self.assertTrue((self.target / 'Contents/unexpected').exists())
        self.assertFalse((update.operation(value) / 'app-before.app').exists())

    def test_log_growth_does_not_expire_the_plan(self):
        log = self.state / 'service-error.log';log.write_text('avant\n')
        value = self.plan()
        with log.open('a') as out:
            out.write('Traceback après le plan\n')
        self.assertEqual(update.apply(value)['status'], 'applied')
        # verify relit depuis le plan : l'erreur écrite entre-temps reste signalée.
        self.assertFalse(update.verify(self.receipt(value))['ok'])

    def test_expired_plan_names_what_changed(self):
        value = self.plan()
        (self.target / 'Contents/unexpected').write_text('user change')
        with self.assertRaisesRegex(ValueError, r'Changé depuis le plan : before_app\.'):
            update.apply(value)
        self.assertFalse(self.receipt(value).exists())
        current = dict(value, nested={'harness': [1], 'codex': 2})
        self.assertEqual(update.plan_changes(dict(value, nested={'harness': [0], 'codex': 2}), current), ['nested.harness'])

    def test_fingerprint_tampering_refused(self):
        value = self.plan();value['destination'] = str(self.home)
        with self.assertRaisesRegex(ValueError, 'altéré'):
            update.apply(value)

    def test_running_app_is_not_stopped_or_replaced(self):
        value = self.plan()
        with patch.object(update,'app_running',return_value=True), patch.object(update.subprocess,'run') as run:
            with self.assertRaisesRegex(ValueError, 'Reprise est ouvert'):
                update.apply(value)
        run.assert_not_called()
        self.assertEqual((self.target/'Contents/marker').read_text(),'old')

    def test_apply_verify_repeat_and_cleanup_preserve_state_and_unrelated_backups(self):
        value = self.plan();receipt = self.receipt(value)
        unrelated = self.state.parent / 'maintenance/unrelated'
        unrelated.mkdir(parents=True);(unrelated/'keep').write_text('keep')
        with patch.object(update.subprocess,'run') as run:
            update.apply(value);update.apply(value)
        non_ls = [c.args[0] for c in run.call_args_list if not (c.args[0] and c.args[0][0] == update.LSREGISTER)]
        self.assertEqual(non_ls, [])
        self.assertEqual((self.target/'Contents/marker').read_text(),'new')
        self.assertEqual((self.state/'valuable-result').read_text(),'preserve result and uncertainty barrier')
        self.assertTrue(update.verify(receipt)['ok'])
        result=update.cleanup(receipt)
        self.assertEqual(len(result['removed']),1)
        self.assertTrue((unrelated/'keep').exists())
        self.assertEqual(update.cleanup(receipt)['removed'],[])
        self.assertEqual(update.verify(receipt)['client_loaded'],'unknown')

    def test_interruption_after_backup_recovers_without_overwriting_backup(self):
        value=self.plan();original=update.remember_backup
        def fail_after_rename(receipt,path):
            original(receipt,path)
            raise OSError('fixture crash after old app rename')
        with patch.object(update,'remember_backup',side_effect=fail_after_rename):
            with self.assertRaises(OSError):update.apply(value)
        self.assertFalse(self.target.exists())
        backup=update.operation(value)/'app-before.app'
        self.assertEqual((backup/'Contents/marker').read_text(),'old')
        update.apply(value)
        self.assertEqual((backup/'Contents/marker').read_text(),'old')
        self.assertEqual((self.target/'Contents/marker').read_text(),'new')

    def test_interruption_after_publication_recovers_exactly_once(self):
        value=self.plan();original=Path.rename
        def rename_then_fail(path,target):
            result=original(path,target)
            if target==self.target and path.name.startswith('.Reprise-'):
                raise OSError('fixture lost publication reply')
            return result
        with patch.object(Path,'rename',rename_then_fail):
            with self.assertRaises(OSError):update.apply(value)
        self.assertEqual((self.target/'Contents/marker').read_text(),'new')
        update.apply(value)
        self.assertEqual(len(json.loads(self.receipt(value).read_text())['backups']),1)
        self.assertTrue(update.verify(self.receipt(value))['ok'])

    def test_changed_backup_blocks_all_cleanup(self):
        value=self.plan();update.apply(value)
        backup=update.operation(value)/'app-before.app'
        (backup/'valuable').write_text('do not remove')
        with self.assertRaisesRegex(ValueError,'Sauvegarde modifiée'):
            update.cleanup(self.receipt(value))
        self.assertTrue((backup/'valuable').exists())

    def test_new_log_errors_keep_backups_but_old_errors_do_not_block(self):
        log=self.state/'service-error.log';log.write_text('old Traceback\n')
        value=self.plan();update.apply(value)
        self.assertTrue(update.verify(self.receipt(value))['ok'])
        with log.open('a') as out:out.write('new Traceback\n')
        self.assertFalse(update.verify(self.receipt(value))['ok'])
        with self.assertRaisesRegex(ValueError,'logs non concluants'):
            update.cleanup(self.receipt(value))
        self.assertTrue((update.operation(value)/'app-before.app').exists())

    def test_outside_backup_and_symlink_refused(self):
        value=self.plan();update.apply(value);file=self.receipt(value)
        receipt=json.loads(file.read_text())
        receipt['backups']=[{'path':str(self.state),'inventory':update.fingerprint(update.inventory(self.state))}]
        file.write_text(json.dumps(receipt))
        with self.assertRaisesRegex(ValueError,'hors périmètre'):
            update.cleanup(file)
        self.assertTrue(self.state.is_dir())
        link=self.base/'link';link.symlink_to(self.home,target_is_directory=True)
        with self.assertRaisesRegex(ValueError,'symbolique'):
            update.safe(link/'any')

    def test_cleanup_does_not_depend_on_disposable_source(self):
        value=self.plan();update.apply(value);shutil.rmtree(self.source)
        self.assertTrue(update.verify(self.receipt(value))['ok'])
        self.assertEqual(update.cleanup(self.receipt(value))['status'],'cleaned')

    def test_explicit_relaunch_is_the_only_launch_action(self):
        value=self.plan(relaunch=True)
        with patch.object(update.subprocess,'run') as run:
            update.apply(value);update.apply(value)
        launches = [c.args[0] for c in run.call_args_list if not (c.args[0] and c.args[0][0] == update.LSREGISTER)]
        self.assertEqual(launches, [['/usr/bin/open', '-a', str(self.target)]])

    def test_target_changed_during_copy_is_preserved(self):
        value=self.plan();original=shutil.copytree
        def copy_then_change(*args,**kwargs):
            result=original(*args,**kwargs)
            if Path(args[0])==self.source:
                (self.target/'Contents/user-edit').write_text('concurrent')
            return result
        with patch.object(update.shutil,'copytree',side_effect=copy_then_change):
            with self.assertRaisesRegex(ValueError,'pendant la préparation'):
                update.apply(value)
        self.assertEqual((self.target/'Contents/user-edit').read_text(),'concurrent')
        self.assertEqual((self.target/'Contents/marker').read_text(),'old')
        self.assertFalse((update.operation(value)/'app-before.app').exists())

    def test_completed_app_drift_is_not_ignored_on_resume(self):
        value=self.plan();update.apply(value)
        (self.target/'Contents/user-change').write_text('preserve')
        with self.assertRaisesRegex(ValueError,'déjà publiée modifiée'):
            update.apply(value)
        self.assertTrue((self.target/'Contents/user-change').exists())

    def test_existing_harness_capabilities_and_project_are_preserved(self):
        profile=self.home/'.dsh/profiles/desktop'
        profile.mkdir(parents=True);(profile/'cordis.patch.yml').write_text('[]\n')
        (self.state/'tasks.sqlite').touch()
        helpers=self.source/'Contents/Resources/helpers'
        with update.settings(self.state):
            original=integration.plan(helpers,self.home/'.dsh','desktop',self.base,
                agent_role='coordinator',output_resume=True,
                output_resume_project=self.home)
            integration.apply(helpers,original)
        value=self.plan(components=('harness',),profiles=('desktop',))
        selected=value['nested']['harness'][0]
        self.assertEqual(selected['agent_role'],'coordinator')
        self.assertTrue(selected['output_resume'])
        self.assertEqual(selected['output_resume_project'],str(self.home))
        self.assertNotIn('codex_workspace_write',selected)
        self.assertEqual(selected['project'],str(self.base))
        self.assertEqual(selected['state'],str(self.state))

    def test_verify_propagates_harness_delegation_gap_without_auto_enable(self):
        profile = self.home / '.dsh/profiles/desktop'
        profile.mkdir(parents=True)
        (profile / 'cordis.patch.yml').write_text('[]\n')
        (self.state / 'tasks.sqlite').touch()
        helpers = self.source / 'Contents/Resources/helpers'
        with update.settings(self.state):
            initial = integration.plan(helpers, self.home / '.dsh', 'desktop',
                                       self.base)
            integration.apply(helpers, initial)
        value = self.plan(components=('harness',), profiles=('desktop',))
        update.apply(value)
        observed = {'status': 'verified', 'update_required': True,
                    'missing_delegation_tools': list(integration.DELEGATE),
                    'bridge_capabilities': {'delegation': {
                        'configured': False, 'advertised': False}}}
        with patch.object(update.harness, 'verify', return_value=observed):
            receipt = update.verify(self.receipt(value))
            self.assertFalse(receipt['ok'])
            self.assertTrue(receipt['connector_update_required'])
            self.assertEqual(receipt['connector_updates'][0]['component'], 'harness')
            self.assertEqual(receipt['connector_updates'][0]['profile'], 'desktop')
            self.assertEqual(set(receipt['connector_updates'][0]['missing_delegation_tools']),
                             set(integration.DELEGATE))
            with self.assertRaises(ValueError):
                update.cleanup(self.receipt(value))

    def test_default_state_does_not_turn_quick_state_into_a_child(self):
        from app_paths import state_location
        with patch.object(Path,'home',return_value=self.home), \
             patch.dict(os.environ,{'REPRISE_STATE':str(self.state)}):
            with update.settings(self.state):
                self.assertNotIn('REPRISE_STATE',os.environ)
                self.assertEqual(state_location(self.source/'Contents/Resources/helpers','quick-state'),
                                 self.state.parent/'quick-state')
            self.assertEqual(os.environ['REPRISE_STATE'],str(self.state))

    def test_harness_update_preserves_asi1_effort_without_enabling_it(self):
        helpers=self.source/'Contents/Resources/helpers'
        (self.state/'tasks.sqlite').touch()
        config=(
            '- id: llm-pi-ai\n'
            "  name: '@deepseek-ai/dsh-llm-pi-ai'\n"
            '  config:\n'
            '    providers:\n'
            '      asi-cloud:\n'
            '        models:\n'
            '          - id: asi1\n'
            '            maxTokens: 4096\n'
            '- insert:\n'
            '    - id: preset-asi1-orchestrator\n'
            "      name: '@deepseek-ai/dsh-agent-preset'\n"
            '      config:\n'
            '        id: asi1-orchestrator\n'
            '        plugins:\n'
            '          - id: persona\n'
            "            name: '@deepseek-ai/dsh-persona'\n"
        )
        for name,option in (('enabled',True),('disabled',False),('absent',None)):
            with self.subTest(option=option):
                profile=self.home/'.dsh/profiles'/name
                profile.mkdir(parents=True)
                (profile/'cordis.patch.yml').write_text(config)
                with update.settings(self.state):
                    initial=integration.plan(helpers,self.home/'.dsh',name,self.base,
                                             asi1_effort=option is True)
                    integration.apply(helpers,initial)
                manifest=profile/'.reprise/managed.json'
                if option is False:
                    stored=json.loads(manifest.read_text())
                    stored['asi1_effort']=False
                    manifest.write_text(json.dumps(stored))
                before=integration.tree_files(profile)
                value=self.plan(components=('harness',),profiles=(name,))
                selected=value['nested']['harness'][0]
                self.assertEqual(selected.get('asi1_effort',False),option is True)
                # Explicit false may normalize to an absent manifest field.
                self.assertTrue(all(change['path'] == str(manifest) for change in selected['changes']))
                if option is True:
                    text=(profile/'cordis.patch.yml').read_text()
                    self.assertLess(text.index('        compat:'),text.index('- insert:'))
                self.assertEqual(integration.tree_files(profile),before)

    def test_plan_refuses_any_implicit_claude_registry_change(self):
        old={'status':'installed','state':str(self.state),'quick_state':str(self.state.parent/'quick-state'),'project':str(self.base)}
        # This is a custom state under the actual HOME, so its implicit quick
        # layout would be a child. Never move an already registered sibling.
        with patch.object(update.claude,'metadata',return_value=old), \
             patch.object(update.claude,'plan') as native_plan:
            with self.assertRaisesRegex(ValueError,'changerait un registre'):
                self.plan(components=('claude',))
        native_plan.assert_not_called()

    def test_observed_daemon_binding_mismatch_blocks_success_and_cleanup(self):
        helpers=self.source/'Contents/Resources/helpers'
        with update.settings(self.state):
            initial=update.claude.plan(helpers,self.home,self.base)
            update.claude.apply(helpers,initial)
        value=self.plan(components=('app','claude'));update.apply(value)
        with patch.object(update.claude,'verify',return_value={'daemon':{'binding':'mismatch'}}):
            self.assertFalse(update.verify(self.receipt(value))['ok'])
            with self.assertRaisesRegex(ValueError,'Vérification ou logs'):
                update.cleanup(self.receipt(value))
        self.assertTrue((update.operation(value)/'app-before.app').exists())

    def test_scheduler_completion_requires_loaded_arguments_not_just_plist(self):
        nested={'home':str(self.home),'activate':True,'plist':str(self.home/'scheduler.plist'),'content':'<plist/>'}
        # Early journal mismatch cannot certify a completed native operation.
        with patch.object(update.scheduler,'read',return_value={'status':'pending'}), \
             patch.object(update.scheduler,'launch',return_value=type('Observed',(),{'returncode':0})()):
            self.assertFalse(update.component_complete('scheduler',nested))


    def test_verify_reports_chatgpt_holder_drift_without_blocking_issue_305(self):
        import chatgpt_desktop_pipe as pipe
        value = self.plan()
        current = value['bundle']['release_identity']
        cases = (
            ('absent', None, {'state': 'unknown'}, None),
            ('stale', {'pid': 7, 'managed': False}, {'state': 'stale'}, None),
            ('live', {'pid': 7, 'managed': True, 'release_identity': current,
                      'script': '/r/integration-releases/x/Contents/Resources/helpers/p.py'},
             {'state': 'live', 'current': True}, None),
            ('live', {'pid': 7, 'managed': False, 'release_identity': None,
                      'script': '/src/reprise/chatgpt_desktop_pipe.py'},
             {'state': 'live', 'current': False}, 'holder_unmanaged_path'),
            ('live', {'pid': 7, 'managed': True, 'release_identity': 'b' * 64,
                      'script': '/r/p.py'},
             {'state': 'live', 'current': False}, 'holder_release_outdated'),
        )
        for state, record, expected, reason in cases:
            with self.subTest(state=state, reason=reason), \
                 patch.object(pipe, 'live_holder_record', return_value=(state, record)) as live:
                observed, entry = update.chatgpt_holder_drift(self.home, current)
                live.assert_called_once_with(
                    self.home / 'Library/Application Support/Reprise/chatgpt-cdp-profiles')
                for key, item in expected.items():
                    self.assertEqual(observed[key], item)
                if reason is None:
                    self.assertIsNone(entry)
                else:
                    self.assertEqual(entry['component'], 'chatgpt-holder')
                    self.assertEqual(entry['reason'], reason)
                    self.assertEqual(entry['pid'], 7)

    def test_verify_holder_drift_is_outside_ok_issue_305(self):
        value = self.plan()
        update.apply(value)
        drift = ({'state': 'live', 'current': False},
                 {'component': 'chatgpt-holder', 'reason': 'holder_unmanaged_path'})
        with patch.object(update, 'chatgpt_holder_drift', return_value=drift) as helper:
            receipt = update.verify(self.receipt(value))
        helper.assert_called_once_with(value['home'], value['bundle']['release_identity'], unittest.mock.ANY)
        self.assertEqual(receipt['results']['chatgpt-holder'], drift[0])
        self.assertIn(drift[1], receipt['connector_updates'])
        others = [u for u in receipt['connector_updates'] if u['component'] != 'chatgpt-holder']
        with patch.object(update, 'chatgpt_holder_drift', return_value=({'state': 'unknown'}, None)):
            baseline = update.verify(self.receipt(value))
        self.assertTrue(baseline['ok'])
        self.assertTrue(receipt['ok'])
        self.assertEqual(receipt['status'], 'verified')
        self.assertEqual(others, baseline['connector_updates'])

    def test_multi_component_operation_cache_deduplicates_bundle_and_release_checks(self):
        profile = self.home / '.dsh/profiles/desktop'
        profile.mkdir(parents=True)
        (profile / 'cordis.patch.yml').write_text('[]\n')
        (self.state / 'tasks.sqlite').touch()
        old_helpers = self.target / 'Contents/Resources/helpers'
        old_payload = json.loads((old_helpers / 'payload-manifest.json').read_text())
        old_payload['runtime'] = {'fixture': 'old'}
        (old_helpers / 'payload-manifest.json').write_text(json.dumps(old_payload))
        old_proof = {'format': 1, 'git_commit': 'fixture', 'bundle': release_build.bundle_files(self.target)}
        (self.target / 'Contents/Resources/build-evidence.json').write_text(json.dumps(old_proof))
        with update.settings(self.state):
            integration.apply(old_helpers, integration.plan(old_helpers, self.home / '.dsh', 'desktop', self.base))
            update.claude.apply(old_helpers, update.claude.plan(old_helpers, self.home, self.base))

        with patch.object(integration_kit, 'bundle_info', wraps=integration_kit.bundle_info) as bundle_calls, \
             patch.object(integration_kit, 'tree_files', wraps=integration_kit.tree_files) as tree_calls:
            value = self.plan(components=('app', 'harness', 'claude'), profiles=('desktop',))
        # source bundle() uses _bundle_info_from_entries and populates operation_cache;
        # harness.plan and claude.plan hit cache instead of re-hashing runtime.
        self.assertEqual(bundle_calls.call_count, 1)
        # tree_files is called only once for inventory(destination), never for source runtime.
        self.assertEqual(tree_calls.call_count, 1)
        with patch.object(integration_kit, 'tree_files', wraps=integration_kit.tree_files) as tree_calls:
            update.bundle(self.source)
        self.assertEqual(tree_calls.call_count, 0)

        with patch.object(integration_kit, '_sync_tree', wraps=integration_kit._sync_tree) as sync_calls:
            applied = update.apply(value)
        # Release is staged and synced once across harness + claude components.
        self.assertEqual(sync_calls.call_count, 1)

        harness_tools = sorted(integration.OBSERVE + integration.DELEGATE + integration.VERIFY + integration.HANDOFF + integration.MEMORY)
        claude_tools = sorted({'get_task', 'submit_result', 'await_task', 'claim_next',
                               'reprise_backends', 'reprise_requests', 'reprise_delegate', 'reprise_followup'})
        def fake_probe(command, *args, **kwargs):
            names = claude_tools if 'claude_mcp.py' in ' '.join(command) else harness_tools
            tools = []
            for name in names:
                schema = {'type': 'object', 'properties': {}}
                if name == 'reprise_requests':
                    schema['properties']['view'] = {'enum': ['receipt', 'page']}
                elif name in ('reprise_delegate', 'reprise_followup'):
                    schema['properties']['return_mode'] = {'enum': ['receipt']}
                tools.append({'name': name, 'inputSchema': schema})
            replies = [
                {'jsonrpc': '2.0', 'id': 1, 'result': {'serverInfo': {'name': 'reprise', 'version': 'fixture'}}},
                {'jsonrpc': '2.0', 'id': 2, 'result': {'tools': tools}},
            ]
            return type('Proc', (), {'returncode': 0, 'stdout': '\n'.join(json.dumps(r) for r in replies) + '\n', 'stderr': ''})()

        with patch.object(integration.subprocess, 'run', side_effect=fake_probe), \
             patch.object(update.claude.subprocess, 'run', side_effect=fake_probe), \
             patch.object(integration_kit, '_release_check_verified', wraps=integration_kit._release_check_verified) as release_verifies:
            verified = update.verify(applied['receipt'])
        self.assertTrue(verified['ok'])
        self.assertEqual(release_verifies.call_count, 1)

    def test_install_app_reuses_backup_inventory_and_cow_copy_function(self):
        value = self.plan()
        seen_copy_fn = []
        inventories = []
        original_copytree = shutil.copytree
        original_inventory = update.inventory

        def spy_copytree(*args, **kwargs):
            if Path(args[0]) == self.source:
                seen_copy_fn.append(kwargs.get('copy_function'))
            return original_copytree(*args, **kwargs)

        def spy_inventory(path):
            inventories.append(Path(path).name)
            return original_inventory(path)

        with patch.object(update.shutil, 'copytree', side_effect=spy_copytree), \
             patch.object(update, 'inventory', side_effect=spy_inventory):
            update.apply(value)
        self.assertEqual(len(seen_copy_fn), 1)
        self.assertTrue(callable(seen_copy_fn[0]))
        self.assertNotIn('app-before.app', inventories)

    def test_verify_wait_tick_polls_scheduler_only_until_tick(self):
        value = self.plan()
        applied = update.apply(value)
        receipt_path = Path(applied['receipt'])
        receipt = json.loads(receipt_path.read_text())
        receipt['plan']['components'] = ['app', 'scheduler']
        receipt['plan']['nested']['scheduler'] = {'activate': True}
        receipt['steps'] = ['app', 'scheduler']
        receipt_path.write_text(json.dumps(receipt))

        ticks = iter([receipt['started_at'] - 5, receipt['started_at'] + 1])
        sleeps = []
        def fake_scheduler_inspect(helpers, home):
            return {
                'runtime_integrity': True,
                'configured_current': True,
                'loaded_current': True,
                'last_error': None,
                'last_tick': next(ticks),
                'loaded': True,
                'loaded_evidence': 'ignored',
            }

        with patch.object(update, 'validate'), \
             patch.object(update.scheduler, 'inspect', side_effect=fake_scheduler_inspect) as sched_calls, \
             patch.object(update, 'bundle', wraps=update.bundle) as bundle_calls:
            res = update.verify(receipt_path, wait_tick=10, _sleep=lambda d: sleeps.append(d))
        self.assertTrue(res['ok'])
        self.assertEqual(res['status'], 'verified')
        self.assertEqual(sched_calls.call_count, 2)
        self.assertEqual(bundle_calls.call_count, 1)
        self.assertEqual(len(sleeps), 1)

    def test_verify_wait_tick_timeout_returns_applied(self):
        value = self.plan()
        applied = update.apply(value)
        receipt_path = Path(applied['receipt'])
        receipt = json.loads(receipt_path.read_text())
        receipt['plan']['components'] = ['scheduler']
        receipt['plan']['nested']['scheduler'] = {'activate': True}
        receipt['steps'] = ['scheduler']
        receipt_path.write_text(json.dumps(receipt))

        clock = [100.0]
        def fake_monotonic():
            return clock[0]
        def fake_sleep(dt):
            clock[0] += dt

        stale_inspect = {
            'runtime_integrity': True,
            'configured_current': True,
            'loaded_current': True,
            'last_error': None,
            'last_tick': receipt['started_at'] - 10,
            'loaded': True,
        }
        with patch.object(update, 'validate'), \
             patch.object(update.time, 'monotonic', side_effect=fake_monotonic), \
             patch.object(update.scheduler, 'inspect', return_value=dict(stale_inspect)):
            res = update.verify(receipt_path, wait_tick=3, _sleep=fake_sleep)
        self.assertFalse(res['ok'])
        self.assertEqual(res['status'], 'applied')

    def test_verify_wait_tick_validation_and_cli(self):
        value = self.plan()
        applied = update.apply(value)
        for bad in (-1, 301, True, '5'):
            with self.assertRaisesRegex(ValueError, '--wait-tick'):
                update.verify(applied['receipt'], wait_tick=bad)
        with redirect_stdout(io.StringIO()):
            rc = update.main(['verify', '--receipt', applied['receipt'], '--wait-tick', '5'])
        self.assertEqual(rc, 0)

    def test_install_app_hides_backup_from_spotlight_and_launchservices(self):
        value = self.plan()
        calls = []
        fake_ls = self.base / 'lsregister'
        fake_ls.write_text('')
        with patch.object(update.sys, 'platform', 'darwin'), \
             patch.object(update, 'LSREGISTER', str(fake_ls)), \
             patch.object(update.subprocess, 'run', side_effect=lambda cmd, **kw: calls.append(cmd)):
            applied = update.apply(value)
        folder = update.operation(value)
        backup = folder / 'app-before.app'
        self.assertTrue(backup.exists())
        self.assertTrue((folder.parent / '.metadata_never_index').is_file())
        self.assertEqual(calls, [[str(fake_ls), '-u', str(backup)]])
        self.assertEqual(applied['status'], 'applied')

    def test_cleanup_handles_superseded_and_active_backup_safely(self):
        import uuid
        old_plan = self.plan()
        applied = update.apply(old_plan)
        old_receipt_path = Path(applied['receipt'])
        old_folder = update.operation(old_plan)
        old_backup = old_folder / 'app-before.app'
        self.assertTrue(old_backup.exists())
        # Non remplacé + verify faux -> toujours refusé.
        with patch.object(update, 'verify', return_value={'ok': False, 'status': 'applied'}), \
             patch.object(update.release_cleanup, 'processes', return_value=[]):
            with self.assertRaisesRegex(ValueError, 'non concluants'):
                update.cleanup(old_receipt_path)
        self.assertTrue(old_backup.exists())
        # Un reçu frère au format invalide (plan non-dict) est ignoré sans AttributeError.
        corrupt_dir = old_folder.parent / '00000000-corrupt'
        corrupt_dir.mkdir(parents=True)
        (corrupt_dir / 'receipt.json').write_text(json.dumps({'status': 'verified', 'plan': 'invalid', 'verification': []}))
        # Ajoute un reçu plus récent vérifié correspondant au bundle installé.
        old_data = json.loads(old_receipt_path.read_text())
        newer_id = str(uuid.uuid4())
        newer_dir = old_folder.parent / newer_id
        newer_dir.mkdir(parents=True)
        newer_receipt = {
            'format': 1, 'status': 'verified', 'started_at': old_data['started_at'] + 10,
            'plan': dict(old_data['plan'], id=newer_id),
            'verification': {'ok': True},
        }
        (newer_dir / 'receipt.json').write_text(json.dumps(newer_receipt))
        # Si un processus tourne depuis app-before.app -> refusé.
        with patch.object(update, 'verify', return_value={'ok': False, 'status': 'applied'}), \
             patch.object(update.release_cleanup, 'processes',
                          return_value=[(10, f'{old_backup}/Contents/MacOS/Reprise')]):
            with self.assertRaisesRegex(ValueError, 'en cours'):
                update.cleanup(old_receipt_path)
        self.assertTrue(old_backup.exists())
        # Sans processus actif, même si verify() lève FileNotFoundError (release déjà purgée) -> nettoyé.
        with patch.object(update, 'verify', side_effect=FileNotFoundError('purged release')), \
             patch.object(update.release_cleanup, 'processes', return_value=[]):
            res = update.cleanup(old_receipt_path)
            again = update.cleanup(old_receipt_path)
        self.assertEqual((res['status'], res['superseded_by']), ('cleaned', newer_id))
        self.assertEqual(again, {'status': 'cleaned', 'removed': []})
        self.assertFalse(old_backup.exists())
        saved = json.loads(old_receipt_path.read_text())
        self.assertEqual((saved['status'], saved['superseded_by']), ('cleaned', newer_id))


if __name__ == '__main__':
    unittest.main()
