import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import claude_worker
import container_service

# Faux CLI : `status` suit un fichier témoin, comme le service launchd réel.
FAKE = '''#!/bin/sh
here=$(dirname "$0")
echo "$@" >> "$here/calls"
case "$2" in
  status) if [ -e "$here/up" ]; then printf 'FIELD   VALUE\\nstatus  running\\n'; else
          echo 'apiserver is not running and not registered with launchd'; exit 1; fi ;;
  start) if [ -e "$here/broken" ]; then echo 'boom' >&2; exit 1; fi
         if read -r answer; then exit 9; fi
         touch "$here/up"; [ ! -e "$here/noisy" ] ;;
esac
'''


class ContainerServiceStartupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bin = Path(folder.name)
        self.program = self.bin / 'container'
        self.program.write_text(FAKE)
        self.program.chmod(0o755)
        path = patch.dict(os.environ, {'PATH': '%s:/usr/bin:/bin' % self.bin})
        path.start()
        self.addCleanup(path.stop)
        run_dir = patch.object(container_service.runtime_paths, 'RUN_DIR', self.bin / 'run')   # jamais ~/.reprise
        run_dir.start()
        self.addCleanup(run_dir.stop)

    def calls(self):
        return (self.bin / 'calls').read_text().splitlines()

    def test_stopped_service_is_started_without_prompt(self):
        self.assertEqual(container_service.startup()['status'], 'started')
        self.assertEqual(self.calls(), ['system status', 'system start --enable-kernel-install', 'system status'])

    def test_running_service_is_left_alone(self):
        (self.bin / 'up').touch()
        self.assertEqual(container_service.startup()['status'], 'already_running')
        self.assertEqual(self.calls(), ['system status'])

    def test_failure_is_reported_with_its_cause(self):
        (self.bin / 'broken').touch()
        result = container_service.startup()
        self.assertEqual(result['status'], 'failed')
        self.assertIn('boom', result['message'])

    def test_observed_state_wins_over_exit_code(self):
        (self.bin / 'noisy').touch()
        self.assertEqual(container_service.startup()['status'], 'started')

    def test_ready_starts_a_service_stopped_since_launch(self):
        self.assertEqual(container_service.ready(dict(os.environ)), (str(self.program), ''))
        self.assertIn('system start --enable-kernel-install', self.calls())

    def starts(self):
        return self.calls().count('system start --enable-kernel-install')

    def test_recent_failure_keeps_its_cause_without_a_new_attempt(self):
        (self.bin / 'broken').touch()
        for _ in range(2):
            program, cause = container_service.ready(dict(os.environ))
            self.assertIsNone(program)
            self.assertIn('boom', cause)
        self.assertEqual(self.starts(), 1)
        self.assertEqual(container_service.failure_file().stat().st_mode & 0o777, 0o600)

    def test_old_or_unreadable_failure_is_ignored(self):
        (self.bin / 'broken').touch()
        container_service.ready(dict(os.environ))
        saved = json.loads(container_service.failure_file().read_text())
        saved['at'] -= container_service.RETRY_AFTER
        for content in (json.dumps(saved), 'illisible', '[]'):
            container_service.failure_file().write_text(content)
            self.assertIsNone(container_service.recent_failure())
        container_service.ready(dict(os.environ))
        self.assertEqual(self.starts(), 2)

    def test_explicit_startup_retries_and_success_clears_the_failure(self):
        (self.bin / 'broken').touch()
        container_service.ready(dict(os.environ))
        (self.bin / 'broken').unlink()
        self.assertEqual(container_service.startup()['status'], 'started')
        self.assertFalse(container_service.failure_file().exists())

    def test_service_seen_running_clears_the_failure(self):
        (self.bin / 'broken').touch()
        container_service.ready(dict(os.environ))
        (self.bin / 'up').touch()   # démarré hors de Reprise
        self.assertEqual(container_service.ready(dict(os.environ)), (str(self.program), ''))
        (self.bin / 'up').unlink()
        self.assertIn('boom', container_service.ready(dict(os.environ))[1])
        self.assertEqual(self.starts(), 2)

    def test_worker_receipt_names_the_cause(self):
        (self.bin / 'broken').touch()
        with patch.object(claude_worker, 'targeted_tests', return_value=[Path('tests/test_a.py')]):
            result = claude_worker.tests(self.bin, ['a.py'])
        self.assertEqual(result['status'], 'not_run')
        self.assertIn('boom', result['reason'])

    def test_missing_tool_is_not_a_failure(self):
        self.program.unlink()
        with patch.object(container_service, 'DEFAULT_PROGRAM', str(self.program)):
            self.assertEqual(container_service.startup()['status'], 'absent')


if __name__ == '__main__':
    unittest.main()
