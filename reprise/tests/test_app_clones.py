import json
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
import app_clones
from support_portability import requires_tools


def make_fake_app(root, name='FakeSource', bundle_id='com.fake.source', version='1.0', sign=True):
    """Minimal Electron-like bundle (no app launch, optional ad-hoc signature)."""
    app = root / f'{name}.app'
    (app / 'Contents/MacOS').mkdir(parents=True)
    exe = app / 'Contents/MacOS/Dummy'
    exe.write_text('#!/bin/sh\nexit 0\n')
    exe.chmod(0o755)
    (app / 'Contents/Resources').mkdir()
    (app / 'Contents/Resources/app.asar').write_bytes(b'fake asar payload')
    plist = {'CFBundleName': name, 'CFBundleDisplayName': name,
             'CFBundleIdentifier': bundle_id,
             'CFBundleShortVersionString': version,
             'CFBundleExecutable': 'Dummy'}
    with open(app / 'Contents/Info.plist', 'wb') as handle:
        plistlib.dump(plist, handle)
    if sign:
        subprocess.run(['codesign', '--force', '--deep', '--sign', '-', str(app)],
                       check=True, capture_output=True, timeout=120)
    return app


class AppClonesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.source = make_fake_app(self.base / 'src')
        self.target = self.base / 'home' / 'Applications' / 'FakeClone.app'
        self.home = self.base / 'home'
        self.manifest_path = self.base / 'state' / 'app-clones.json'
        self.specs = {'testclone': {'source': self.source, 'target': self.target,
                                    'bundle_id': 'com.reprise.testclone',
                                    'display_name': 'FakeClone', 'kind': 'clone'}}
        self.written = []
        self.writer = lambda bid, key, value: self.written.append((bid, key, value))
        self.reader = lambda bid: any(k == 'SUEnableAutomaticChecks' and v is False
                                      for b, k, v in self.written if b == bid)

    def invoke(self, action, names=None):
        if action == 'plan':
            return app_clones.plan(self.home, specs=self.specs,
                                   manifest_path=self.manifest_path)
        if action == 'apply':
            return app_clones.apply(self.home, names=names, specs=self.specs,
                                    manifest_path=self.manifest_path,
                                    defaults_writer=self.writer)
        if action == 'inventory':
            return app_clones.inventory(self.home, specs=self.specs,
                                        manifest_path=self.manifest_path,
                                        defaults_state=self.reader)
        return app_clones.verify(self.home, specs=self.specs,
                                 manifest_path=self.manifest_path,
                                 defaults_state=self.reader)

    @requires_tools('codesign')
    def test_plan_missing_clone_lists_full_pipeline(self):
        planned = self.invoke('plan')
        self.assertEqual(planned['testclone'],
                         ['clone', 'identity', 'sign', 'update-off', 'freeze-record'])

    @requires_tools('codesign')
    def test_apply_creates_frozen_reidentified_clone_and_source_stays_pristine(self):
        receipt = self.invoke('apply')
        self.assertEqual(receipt['testclone']['status'], 'applied')
        self.assertTrue(self.target.is_dir())
        with open(self.target / 'Contents/Info.plist', 'rb') as handle:
            plist = plistlib.load(handle)
        self.assertEqual(plist['CFBundleIdentifier'], 'com.reprise.testclone')
        self.assertEqual(plist['CFBundleName'], 'FakeClone')
        with open(self.source / 'Contents/Info.plist', 'rb') as handle:
            source_plist = plistlib.load(handle)
        self.assertEqual(source_plist['CFBundleIdentifier'], 'com.fake.source')
        self.assertIn('freeze-record', receipt['testclone']['steps'])
        manifest = json.loads(self.manifest_path.read_text())
        self.assertEqual(manifest['clones']['testclone']['version'], '1.0')
        self.assertEqual(self.written, [
            ('com.reprise.testclone', 'SUEnableAutomaticChecks', False),
            ('com.reprise.testclone', 'SUAutomaticallyUpdate', False)])

    @requires_tools('codesign')
    def test_inventory_and_verify_green_after_apply(self):
        self.invoke('apply')
        state = self.invoke('inventory')['testclone']
        self.assertTrue(state['present'])
        self.assertTrue(state['bundle_id_ok'])
        self.assertTrue(state['signature_valid'])
        self.assertTrue(state['su_off'])
        self.assertEqual(state['issues'], [])
        verdict = self.invoke('verify')
        self.assertTrue(verdict['ok'], verdict)

    @requires_tools('codesign')
    def test_tolerated_updates_are_not_an_issue_but_version_drift_is(self):
        """#584 : la copie réactive Sparkle sans être remplacée ; pas de fausse alerte."""
        self.specs['testclone']['updates_tolerated'] = True
        self.invoke('apply')
        self.written.clear()   # la copie a remis ses mises à jour à vrai
        state = self.invoke('inventory')['testclone']
        self.assertFalse(state['su_off'])
        self.assertEqual(state['issues'], [])
        self.assertEqual(self.invoke('plan')['testclone'], [])
        self.assertTrue(self.invoke('verify')['ok'])
        del self.specs['testclone']['updates_tolerated']
        self.assertEqual(self.invoke('inventory')['testclone']['issues'], ['update-off'])

    @requires_tools('codesign')
    def test_updater_module_is_removed_from_the_copy_before_signing(self):
        """#586 : sparkle.node retiré de la copie seule, signature valide, retour détecté."""
        rel = 'Contents/Resources/native/sparkle.node'
        (self.source / rel).parent.mkdir(parents=True)
        (self.source / rel).write_bytes(b'fake napi module')
        subprocess.run(['codesign', '--force', '--deep', '--sign', '-', str(self.source)],
                       check=True, capture_output=True, timeout=120)
        self.specs['testclone']['updater_module'] = rel
        self.assertEqual(self.invoke('plan')['testclone'],
                         ['clone', 'identity', 'updater-off', 'sign', 'update-off', 'freeze-record'])
        receipt = self.invoke('apply')['testclone']
        self.assertIn('updater-off', receipt['steps'])
        self.assertFalse((self.target / rel).exists())
        self.assertTrue((self.source / rel).exists())
        state = self.invoke('inventory')['testclone']
        self.assertTrue(state['updater_removed'])
        self.assertTrue(state['signature_valid'])
        self.assertEqual(state['issues'], [])
        (self.target / rel).write_bytes(b'fake napi module')
        self.assertEqual(self.invoke('inventory')['testclone']['issues'], ['sign', 'updater-off'])
        # plan lit les vrais defaults (update-off peut suivre) : seul l'ordre compte ici.
        self.assertEqual(self.invoke('plan')['testclone'][:2], ['updater-off', 'sign'])
        self.invoke('apply')
        state = self.invoke('inventory')['testclone']
        self.assertEqual((state['updater_removed'], state['issues']), (True, []))

    @requires_tools('codesign')   # setUp signe une fausse app
    def test_copies_without_updater_module_never_plan_its_removal(self):
        spec = {'kind': 'clone'}
        self.assertEqual(app_clones._for_spec(app_clones.FULL_REGENERATION, spec),
                         ['refresh', 'clone', 'identity', 'sign', 'update-off', 'freeze-record'])

    @requires_tools('codesign')
    def test_patched_clone_preserves_electron_helper_bundle_name(self):
        self.specs['testclone']['kind'] = 'patched'

        self.invoke('apply')

        plist = app_clones._read_plist(self.target)
        self.assertEqual(plist['CFBundleName'], 'FakeSource')
        self.assertEqual(plist['CFBundleDisplayName'], 'FakeClone')
        self.assertTrue(self.invoke('verify')['ok'])

    @requires_tools('codesign')
    def test_existing_patched_clone_repairs_internal_name_and_resigns_in_place(self):
        self.invoke('apply')
        self.specs['testclone']['kind'] = 'patched'
        asar = self.target / 'Contents/Resources/app.asar'
        asar.write_bytes(b'already patched')
        app_clones._sign(self.target)
        before = self.invoke('inventory')['testclone']

        self.assertTrue(before['signature_valid'])
        self.assertTrue(before['display_name_ok'])
        self.assertFalse(before['bundle_name_ok'])
        self.assertEqual(before['issues'], ['identity'])
        receipt = self.invoke('apply')['testclone']

        self.assertEqual(receipt['steps'][:2], ['identity', 'sign'])
        self.assertNotIn('clone', receipt['steps'])
        self.assertEqual(asar.read_bytes(), b'already patched')
        self.assertTrue(self.invoke('verify')['ok'])

    @requires_tools('codesign')
    def test_upstream_bump_plans_refresh_and_apply_replaces_clone(self):
        self.invoke('apply')
        with open(self.source / 'Contents/Info.plist', 'rb') as handle:
            plist = plistlib.load(handle)
        plist['CFBundleShortVersionString'] = '2.0'
        with open(self.source / 'Contents/Info.plist', 'wb') as handle:
            plistlib.dump(plist, handle)
        subprocess.run(['codesign', '--force', '--deep', '--sign', '-', str(self.source)],
                       check=True, capture_output=True, timeout=120)
        planned = self.invoke('plan')['testclone']
        self.assertIn('refresh', planned)
        receipt = self.invoke('apply')
        self.assertEqual(receipt['testclone']['status'], 'applied')
        self.assertIn('old_clone_removed', receipt['testclone']['steps'])
        self.assertEqual(receipt['testclone']['target_version'], '2.0')
        manifest = json.loads(self.manifest_path.read_text())
        self.assertEqual(manifest['clones']['testclone']['version'], '2.0')

    @requires_tools('codesign')
    def test_apply_refuses_when_target_is_running_on_refresh(self):
        self.invoke('apply')
        with open(self.source / 'Contents/Info.plist', 'rb') as handle:
            plist = plistlib.load(handle)
        plist['CFBundleShortVersionString'] = '2.0'
        with open(self.source / 'Contents/Info.plist', 'wb') as handle:
            plistlib.dump(plist, handle)
        subprocess.run(['codesign', '--force', '--deep', '--sign', '-', str(self.source)],
                       check=True, capture_output=True, timeout=120)
        with mock.patch.object(app_clones, '_running_pid', return_value=4242):
            receipt = self.invoke('apply')
        self.assertEqual(receipt['testclone']['status'], 'refused')
        self.assertEqual(receipt['testclone']['reason'], 'target_running:4242')

    @requires_tools('codesign')
    def test_force_regenerates_a_conforming_clone(self):
        """#543 : « Régénérer » refait la copie même quand le plan est vide."""
        self.invoke('apply')
        receipt = app_clones.apply(self.home, specs=self.specs, manifest_path=self.manifest_path,
                                   defaults_writer=self.writer, force=True)['testclone']
        self.assertEqual(receipt['status'], 'applied')
        self.assertTrue(receipt['forced'])
        self.assertEqual(receipt['actions'], app_clones._for_spec(app_clones.FULL_REGENERATION, self.specs['testclone']))
        self.assertIn('old_clone_removed', receipt['steps'])
        self.assertIn('clone', receipt['steps'])
        self.assertEqual(self.invoke('verify')['ok'], True)

    @requires_tools('codesign')
    def test_force_refuses_while_clone_is_open(self):
        self.invoke('apply')
        with mock.patch.object(app_clones, '_running_pid', return_value=4242):
            receipt = app_clones.apply(self.home, specs=self.specs, manifest_path=self.manifest_path,
                                       defaults_writer=self.writer, force=True)['testclone']
        self.assertEqual((receipt['status'], receipt['reason']), ('refused', 'target_running:4242'))
        self.assertTrue(self.target.is_dir())

    @requires_tools('codesign')
    def test_force_asks_the_holder_to_release_then_relaunches_it(self):
        """#543 : copie lancée par le holder ChatGPT, fenêtre fermée côté opérateur."""
        self.invoke('apply')
        self.specs['testclone']['holder'] = 'chatgpt'
        calls = []

        def holder(name, cmd):
            calls.append((name, cmd))
            return {'status': 'released'} if cmd == 'release' else {'status': 'ready'}
        # La copie tourne tant que le holder ne l'a pas rendue.
        running = lambda _t: None if ('chatgpt', 'release') in calls else 4242
        with mock.patch.object(app_clones, '_running_pid', side_effect=running):
            receipt = app_clones.apply(self.home, specs=self.specs, manifest_path=self.manifest_path,
                                       defaults_writer=self.writer, force=True, holder_call=holder)['testclone']
        self.assertEqual(receipt['status'], 'applied', receipt)
        self.assertEqual(calls, [('chatgpt', 'release'), ('chatgpt', 'ensure')])
        self.assertEqual(receipt['steps'][0], 'holder_released')
        self.assertEqual(receipt['steps'][-1], 'holder_relaunched')

    @requires_tools('codesign')
    def test_holder_is_relaunched_even_when_regeneration_is_refused(self):
        self.invoke('apply')
        self.specs['testclone']['holder'] = 'chatgpt'
        calls = []

        def holder(name, cmd):
            calls.append(cmd)
            return {'status': 'released'} if cmd == 'release' else {'status': 'ready'}
        with mock.patch.object(app_clones, '_running_pid', return_value=4242), \
                mock.patch.object(app_clones.time, 'sleep'):
            receipt = app_clones.apply(self.home, specs=self.specs, manifest_path=self.manifest_path,
                                       defaults_writer=self.writer, force=True, holder_call=holder)['testclone']
        self.assertEqual(receipt['status'], 'refused')
        self.assertEqual(calls, ['release', 'ensure'])
        self.assertTrue(self.target.is_dir())

    @requires_tools('codesign')
    def test_apply_refuses_refresh_when_target_state_is_unknown(self):
        self.invoke('apply')
        with open(self.source / 'Contents/Info.plist', 'rb') as handle:
            plist = plistlib.load(handle)
        plist['CFBundleShortVersionString'] = '2.0'
        with open(self.source / 'Contents/Info.plist', 'wb') as handle:
            plistlib.dump(plist, handle)
        subprocess.run(['codesign', '--force', '--deep', '--sign', '-', str(self.source)],
                       check=True, capture_output=True, timeout=120)
        with mock.patch.object(app_clones, '_running_pid', return_value='unknown'), \
                mock.patch.object(app_clones.shutil, 'rmtree', side_effect=AssertionError('rmtree interdit')):
            receipt = self.invoke('apply')
        self.assertEqual(receipt['testclone']['status'], 'refused')
        self.assertEqual(receipt['testclone']['reason'], 'target_state_unknown')


class RunningPidTests(unittest.TestCase):
    """Portabilité #447 : _running_pid() n'exige pas codesign dans setUp."""

    def test_running_pid_ignores_a_process_that_only_names_the_binary(self):
        """Le holder (python … --binary <copie>) n'est pas la copie."""
        with tempfile.TemporaryDirectory() as tmp:
            source = make_fake_app(Path(tmp) / 'src', sign=False)
            self._check_running_pid(source)

    def _check_running_pid(self, source):
        exe = str(app_clones._executable(source))
        def run(argv, **_kw):
            if argv[0] == 'pgrep':
                return subprocess.CompletedProcess(argv, 0, stdout='111\n', stderr='')
            return subprocess.CompletedProcess(argv, 0, stdout='/usr/bin/python3 pipe.py serve --binary ' + exe, stderr='')
        with mock.patch.object(app_clones.subprocess, 'run', side_effect=run):
            self.assertIsNone(app_clones._running_pid(source))
        def run_child(argv, **_kw):
            if argv[0] == 'pgrep':
                return subprocess.CompletedProcess(argv, 0, stdout='222\n', stderr='')
            return subprocess.CompletedProcess(argv, 0, stdout=exe + ' --remote-debugging-pipe', stderr='')
        with mock.patch.object(app_clones.subprocess, 'run', side_effect=run_child):
            self.assertEqual(app_clones._running_pid(source), 222)

    def test_plan_has_each_action_once(self):
        self.assertEqual(app_clones._dedupe_keep_last(
            ['update-off', 'refresh', 'clone', 'identity', 'updater-off', 'sign', 'update-off', 'freeze-record']),
            app_clones.FULL_REGENERATION)


    def test_running_pid_unknown_on_error_and_apply_refuses_refresh_without_rmtree(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = make_fake_app(Path(tmp) / 'src', sign=False)
            with mock.patch.object(app_clones.subprocess, 'run', side_effect=OSError('pgrep failed')):
                self.assertEqual(app_clones._running_pid(source), 'unknown')
            with mock.patch.object(app_clones.subprocess, 'run',
                                   return_value=mock.Mock(returncode=2, stdout='')):
                self.assertEqual(app_clones._running_pid(source), 'unknown')
            with mock.patch.object(app_clones.subprocess, 'run',
                                   return_value=mock.Mock(returncode=1, stdout='')):
                self.assertIsNone(app_clones._running_pid(source))


if __name__ == '__main__':
    unittest.main()
