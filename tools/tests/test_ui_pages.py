import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def ids(pattern, text):
    return re.findall(r'"([a-z-]+)"', re.search(pattern, text, re.S).group(1))


class UIPagesContractTests(unittest.TestCase):
    """#463 : les pages navigables de l'extérieur suivent la barre latérale."""

    def test_pages_align_with_sidebar(self):
        dashboard = (ROOT / 'reprise/swift/Dashboard.swift').read_text()
        native = (ROOT / 'reprise/swift/Native.swift').read_text()
        tool = (ROOT / 'tools/ui_pages.swift').read_text()
        sidebar = re.findall(r'\("([a-z-]+)", "[^"]+", "[^"]+"\)', re.search(r'let allSections = \[(.*?)\]\n', dashboard, re.S).group(1))
        self.assertEqual(sorted(ids(r'navigablePages: Set<String> = \[(.*?)\]', native)), sorted(sidebar))
        self.assertEqual(ids(r'let pages = \[(.*?)\]', tool), sidebar)

    def test_navigation_only(self):
        native = (ROOT / 'reprise/swift/Native.swift').read_text()
        handler = re.search(r'func showPageRequested.*?\n    }\n', native, re.S).group(0)
        self.assertIn('navigablePages.contains', handler)
        self.assertIn('experimentalPilot', handler)
        self.assertNotRegex(handler, r'run|start|apply|send|delete')
        self.assertIn('"local.reprise.native.showPage"', native)


if __name__ == '__main__':
    unittest.main()
