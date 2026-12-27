"""RelayKey (#313) : le vrai programme, dans un Trousseau temporaire et avec des clés factices.

Compilé avec TESTING : saisie sur stdin, confirmation simulée. Touch ID et le Trousseau de
session ne sont jamais utilisés ici.
"""
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import unittest
from support_sandbox import requires_keychain

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'swift/RelayKey.swift'
PROBE = '''import Foundation
import Security
_ = SecKeychainSetUserInteractionAllowed(false)
var chain: SecKeychain?
SecKeychainOpen(CommandLine.arguments[1], &chain)
let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrAccount as String: "CLE",
                            kSecMatchSearchList as String: [chain!], kSecReturnData as String: true]
print(SecItemCopyMatching(query as CFDictionary, nil))
'''


@requires_keychain
@unittest.skipUnless(sys.platform == 'darwin', 'Trousseau macOS requis')
class RelayKeyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        cls.first = cls.build('premiere', SOURCE.read_text())
        cls.second = cls.build('seconde', SOURCE.read_text() + '\nlet autreVersion = getpid()\n')
        cls.probe = cls.build('sonde', PROBE)

    @classmethod
    def build(cls, name, source):
        path, target = cls.folder / (name + '.swift'), cls.folder / name
        path.write_text(source)
        subprocess.run(['swiftc', '-DTESTING', '-target', platform.machine() + '-apple-macosx26.0', '-module-cache-path',
                        str(cls.folder / 'cache'), str(path), '-o', str(target)], check=True, capture_output=True)
        subprocess.run(['codesign', '--force', '--options', 'runtime', '--sign', '-', '--identifier',
                        'local.reprise.relay-key', str(target)], check=True, capture_output=True)
        return target

    def setUp(self):
        self.chain = str(self.folder / (self._testMethodName + '.keychain-db'))
        subprocess.run(['security', 'create-keychain', '-p', 'factice', self.chain], check=True, capture_output=True)
        self.addCleanup(subprocess.run, ['security', 'delete-keychain', self.chain], capture_output=True)
        subprocess.run(['security', 'unlock-keychain', '-p', 'factice', self.chain], check=True, capture_output=True)

    def call(self, program, *arguments, key='', **env):
        done = subprocess.run([str(program), *arguments], input=key, text=True, capture_output=True, timeout=30,
                              env=os.environ | {'RELAYKEY_KEYCHAIN': self.chain} | env)
        return done.stdout, json.loads(done.stderr)['code'] if done.stderr else None

    def test_only_the_same_program_reads_the_key_and_only_when_confirmed(self):
        self.assertEqual(self.call(self.first, 'read', 'CLE'), ('', 'missing'))
        self.assertEqual(self.call(self.first, 'store', 'CLE', key='cle-factice-1\n'), ('', 'stored'))
        self.assertEqual(self.call(self.first, 'status', 'CLE'), ('', 'ready'))
        self.assertEqual(self.call(self.first, 'read', 'CLE', 'projet'), ('cle-factice-1', None))
        self.assertEqual(self.call(self.first, 'read', 'CLE', RELAYKEY_REFUSE='1'), ('', 'cancelled'))
        other = subprocess.run([str(self.probe), self.chain], text=True, capture_output=True, timeout=30)
        self.assertEqual(other.stdout.strip(), '-25293')  # errSecAuthFailed

    def test_another_version_cannot_read_but_can_replace_and_delete(self):
        self.call(self.first, 'store', 'CLE', key='cle-factice-1\n')
        self.assertEqual(self.call(self.second, 'status', 'CLE'), ('', 'not_authorized'))
        self.assertEqual(self.call(self.second, 'read', 'CLE'), ('', 'not_authorized'))
        self.assertEqual(self.call(self.second, 'store', 'CLE', key='cle-factice-2\n'), ('', 'stored'))
        self.assertEqual(self.call(self.second, 'read', 'CLE'), ('cle-factice-2', None))
        self.assertEqual(self.call(self.first, 'delete', 'CLE'), ('', 'deleted'))
        self.assertEqual(self.call(self.second, 'status', 'CLE'), ('', 'missing'))

    def test_invalid_keys_and_names_are_refused(self):
        for key in ('\n', 'deux mots\n', 'é\n'):
            self.assertEqual(self.call(self.first, 'store', 'CLE', key=key), ('', 'invalid_key'))
        self.assertEqual(self.call(self.first, 'status', '../x'), ('', 'invalid_request'))


class ProductionBuildTest(unittest.TestCase):
    def test_build_is_hardened_and_never_enables_testing(self):
        script = (ROOT / 'native-install').read_text()
        signing = [line for line in script.splitlines() if 'codesign' in line and 'relay-key' in line and '--sign' in line]
        self.assertEqual(len(signing), 1)
        self.assertIn('--options runtime --sign - ', signing[0])  # jamais un certificat : voir RelayKey.swift
        self.assertNotIn('TESTING', script)


if __name__ == '__main__':
    unittest.main()
