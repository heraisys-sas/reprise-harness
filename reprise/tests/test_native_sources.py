import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Exécutables séparés, compilés un par un par native-install.
STANDALONE = {'Embedding.swift', 'FoundationExplain.swift', 'Vault.swift', 'Presence.swift', 'RelayKey.swift'}


class NativeSourcesTests(unittest.TestCase):
    """#576 : un fichier Swift ajouté sans entrée dans SWIFT_SOURCES passe le typecheck
    (qui prend swift/*.swift) mais casse le vrai build."""

    def test_every_app_swift_file_is_built(self):
        script = (ROOT / 'native-install').read_text(encoding='utf-8')
        listed = set(re.search(r'^SWIFT_SOURCES="([^"]*)"', script, re.M).group(1).split())
        on_disk = {str(p.relative_to(ROOT / 'swift')) for p in (ROOT / 'swift').rglob('*.swift')} - STANDALONE
        self.assertEqual(sorted(on_disk - listed), [], 'absents de SWIFT_SOURCES')
        self.assertEqual(sorted(listed - on_disk), [], 'listés mais absents du disque')
        for name in STANDALONE:
            self.assertIn('swift/' + name, script)


if __name__ == '__main__':
    unittest.main()
