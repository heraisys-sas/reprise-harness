"""Compile la partie pure du chat Pilotage avec un main de test et la lance (#725).

Contexte envoyé, fichier des conversations et blocs Markdown ; ni interface, ni modèle.

"""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from support_portability import requires_apple_sdk

ROOT = Path(__file__).resolve().parents[1]


@requires_apple_sdk
class PilotageCoreSwiftTests(unittest.TestCase):
    def test_pure_core_assertions(self):
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / 'core-tests'
            main = Path(folder) / 'main.swift'  # top-level code needs this file name
            shutil.copyfile(ROOT / 'tests/swift/pilotage_core_main.swift', main)
            arch = subprocess.check_output(['uname', '-m'], text=True).strip()
            subprocess.run(['xcrun', 'swiftc', '-target', f'{arch}-apple-macosx26.0',
                            '-module-cache-path', str(Path(folder) / 'cache'),
                            str(ROOT / 'swift/Pilotage/PilotageConversation.swift'),
                            str(ROOT / 'swift/Pilotage/PilotageMarkdown.swift'),
                            str(main), '-o', str(binary)],
                           check=True, capture_output=True, text=True, timeout=300)
            result = subprocess.run([str(binary), folder], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn('OK pilotage core', result.stdout)


if __name__ == '__main__':
    unittest.main()
