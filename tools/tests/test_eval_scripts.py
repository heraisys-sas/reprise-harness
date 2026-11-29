import importlib.util
from pathlib import Path
import subprocess
import sys
import unittest

EVAL = Path(__file__).resolve().parents[1]/'eval'
# Case solutions are starters fed on stdin, not command-line tools.
SCRIPTS = sorted(p for p in EVAL.rglob('*.py') if p.name != 'solution.py')


class EvalScriptTests(unittest.TestCase):
    def test_every_script_imports_and_shows_help(self):
        self.assertTrue(SCRIPTS)
        for script in SCRIPTS:
            with self.subTest(script=str(script.relative_to(EVAL))):
                p = subprocess.run([sys.executable, str(script), '--help'], capture_output=True, text=True, timeout=30)
                self.assertEqual(p.returncode, 0, p.stderr)

    def test_case_checker_library_holds_project_modules(self):
        spec = importlib.util.spec_from_file_location('routing_case_check', EVAL/'routing-eval'/'cases'/'check.py')
        check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check)
        for module in ('project_policy.py', 'context_pack.py'):
            self.assertTrue((check.LIBRARY/module).is_file(), module)


if __name__ == '__main__':
    unittest.main()
