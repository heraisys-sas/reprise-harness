"""Compile la partie pure du chat Pilotage avec un main de test et la lance (#725).

Contexte envoyé, calculatrice, fichier des conversations et blocs Markdown ; ni interface, ni modèle.

"""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from support_portability import requires_apple_sdk
from support_sandbox import requires_foundation_files

ROOT = Path(__file__).resolve().parents[1]


@requires_apple_sdk
class PilotageCoreSwiftTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.folder = Path(temporary.name)
        cls.binary = cls.folder / 'core-tests'
        main = cls.folder / 'main.swift'  # top-level code needs this file name
        shutil.copyfile(ROOT / 'tests/swift/pilotage_core_main.swift', main)
        arch = subprocess.check_output(['uname', '-m'], text=True).strip()
        subprocess.run(['xcrun', 'swiftc', '-target', f'{arch}-apple-macosx26.0',
                        '-module-cache-path', str(cls.folder / 'cache'),
                        str(ROOT / 'swift/Pilotage/PilotageCalculator.swift'),
                        str(ROOT / 'swift/Pilotage/PilotageConversation.swift'),
                        str(ROOT / 'swift/Pilotage/PilotageMarkdown.swift'),
                        str(main), '-o', str(cls.binary)],
                       check=True, capture_output=True, text=True, timeout=300)

    def check(self, *arguments):
        result = subprocess.run([str(self.binary), *arguments], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('OK pilotage core', result.stdout)

    def test_context_and_markdown(self):
        self.check()

    @requires_foundation_files
    def test_conversation_file(self):
        self.check(str(self.folder))


if __name__ == '__main__':
    unittest.main()
