"""#314 D6 : contrôle explicite des App Intents (les deux processeurs Apple peuvent sortir 0 sans rien produire)."""
import json
from pathlib import Path
import plistlib
import re
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))
import app_intents_build
from native_contract import APP_INTENTS, _training, check_app_intents

FIXTURES = Path(__file__).parent / 'fixtures/app_intents'


class AppIntentsContractTests(unittest.TestCase):
    def app(self, folder, *, yaml='root.ssu.yaml', change=None):
        target = Path(folder) / 'Reprise.app/Contents/Resources/Metadata.appintents'
        target.mkdir(parents=True)
        shutil.copy(FIXTURES / yaml, target / 'root.ssu.yaml')
        data = json.loads((FIXTURES / 'extract.actionsdata').read_text(encoding='utf-8'))
        if change:
            change(data)
        (target / 'extract.actionsdata').write_text(json.dumps(data), encoding='utf-8')
        return Path(folder) / 'Reprise.app'

    def test_real_build_output_passes_with_two_phrases_per_intent(self):
        training = _training((FIXTURES / 'root.ssu.yaml').read_text(encoding='utf-8'))
        self.assertEqual({name.rsplit('_', 1)[0]: count for name, count in training.items()},
                         {name: 2 for name in APP_INTENTS})
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(check_app_intents(self.app(folder))['training_phrases'], 8)

    def test_silent_processor_failures_are_refused(self):
        def no_action(data): data['actions'].pop('LastDelegationIntent')
        def entity(data): data['entities'] = {'IssueEntity': {}}
        def phrase(data): data['autoShortcuts'][0]['phraseTemplates'] = [{'key': 'Parler à Reprise'}]
        cases = {'empty training': {'yaml': 'root-empty.ssu.yaml'}, 'missing action': {'change': no_action},
                 'indexed entity': {'change': entity}, 'phrase without app name': {'change': phrase}}
        for label, options in cases.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as folder, self.assertRaises(ValueError):
                check_app_intents(self.app(folder, **options))
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(ValueError):
            check_app_intents(Path(folder) / 'Reprise.app')  # No Metadata.appintents at all.

    def test_expected_intents_exist_in_source_and_build_list(self):
        source = (ROOT / 'swift/Intents.swift').read_text(encoding='utf-8')
        for name in APP_INTENTS:
            self.assertRegex(source, rf'struct {name}: AppIntent\b')
        self.assertNotRegex(source, r'\b(AppEntity|IndexedEntity)\b')  # D7.
        # Only the read/deposit launcher commands: no delegation route is reachable from Siri.
        self.assertEqual(set(re.findall(r'"(intent-[a-z-]+)"', source)),
                         {'intent-status', 'intent-last-delegation', 'intent-deposit'})
        script = (ROOT / 'native-install').read_text(encoding='utf-8')
        sources = re.search(r'^SWIFT_SOURCES="([^"]+)"$', script, re.M)[1].split()
        self.assertIn('Intents.swift', sources)
        for name in sources:
            self.assertTrue((ROOT / 'swift' / name).is_file(), name)

    def test_native_install_writes_info_plist_before_processing(self):
        script = (ROOT / 'native-install').read_text(encoding='utf-8')
        plist = script.index('cat > "$APP/Contents/Info.plist"')
        compile_reprise = script.index('-module-name Reprise')
        processing = script.index('app_intents_build.py" process')
        self.assertLess(plist, compile_reprise)
        self.assertLess(compile_reprise, processing)
        self.assertLess(processing, script.index('native_contract.py" "$APP"'))
        for flag in ('-Xfrontend -const-gather-protocols-file', '-emit-const-values', '-output-file-map'):
            self.assertIn(flag, script)
        # #509 : option propre aux drivers récents, refusée par celui du runner macos-26.
        self.assertNotIn('-const-gather-protocols-list', script)
        self.assertNotIn('-emit-const-values-path', script)  # Silent failure without -wmo (Q4).
        body = script[plist:script.index('\nPLIST\n', plist)].split('\n', 1)[1]
        values = plistlib.loads(body.replace('$VERSION', '1').encode('utf-8'))
        self.assertEqual(values['CFBundleDevelopmentRegion'], 'fr')
        for key in ('NSMicrophoneUsageDescription', 'NSSpeechRecognitionUsageDescription'):
            self.assertTrue(values[key].strip())

    def test_output_map_is_unique_per_file(self):
        sources = ['/a/Native.swift', '/b/Native.swift', '/a/Intents.swift']
        mapping = app_intents_build.output_map('/work', sources)
        outputs = [value for entry in mapping.values() for value in entry.values()]
        self.assertEqual(set(mapping), set(sources))
        self.assertEqual(len(outputs), len(set(outputs)))
        self.assertTrue(all(entry['const-values'].endswith('.swiftconstvalues') for entry in mapping.values()))

    def test_process_refuses_missing_region_or_const_values_before_any_tool(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(app_intents_build.subprocess, 'run') as run, \
                patch.object(app_intents_build.subprocess, 'check_output') as output:
            app, work = Path(folder) / 'Reprise.app', Path(folder) / 'work'
            (app / 'Contents').mkdir(parents=True)
            source = Path(folder) / 'Intents.swift'
            work.mkdir()
            (work / 'ofm.json').write_text(json.dumps(app_intents_build.output_map(work, [str(source)])))
            plist = app / 'Contents/Info.plist'
            plist.write_bytes(plistlib.dumps({'CFBundleIdentifier': 'local.reprise.native'}))
            with self.assertRaisesRegex(ValueError, 'CFBundleDevelopmentRegion'):
                app_intents_build.process(app, work, 'arm64-apple-macosx26.0', [str(source)])
            plist.write_bytes(plistlib.dumps({'CFBundleDevelopmentRegion': 'fr'}))
            with self.assertRaisesRegex(ValueError, 'constantes'):
                app_intents_build.process(app, work, 'arm64-apple-macosx26.0', [str(source)])
            run.assert_not_called()
            output.assert_not_called()


if __name__ == '__main__':
    unittest.main()
