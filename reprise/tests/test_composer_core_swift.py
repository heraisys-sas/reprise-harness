"""Compiles ComposerCore.swift alone with a test main and runs it (#314 L1).

Covers the rule/model merge, the card within 1024 bytes, gauges, the ~100 ms
coalescing of volatile results and the issue mapping; no mic, no model.
"""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from support_portability import requires_apple_sdk

ROOT = Path(__file__).resolve().parents[1]


@requires_apple_sdk
class ComposerCoreSwiftTests(unittest.TestCase):
    def test_pure_core_assertions(self):
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / 'core-tests'
            main = Path(folder) / 'main.swift'  # top-level code needs this file name
            shutil.copyfile(ROOT / 'tests/swift/composer_core_main.swift', main)
            arch = subprocess.check_output(['uname', '-m'], text=True).strip()
            subprocess.run(['xcrun', 'swiftc', '-target', f'{arch}-apple-macosx26.0',
                            '-module-cache-path', str(Path(folder) / 'cache'),
                            str(ROOT / 'swift/Composer/ComposerCore.swift'),
                            str(main), '-o', str(binary)],
                           check=True, capture_output=True, text=True, timeout=300)
            result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn('OK composer core', result.stdout)


if __name__ == '__main__':
    unittest.main()
