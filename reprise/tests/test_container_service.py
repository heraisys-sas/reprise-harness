import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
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

    def test_ready_program_starts_a_service_stopped_since_launch(self):
        self.assertEqual(container_service.ready_program(dict(os.environ)), str(self.program))
        self.assertIn('system start --enable-kernel-install', self.calls())

    def test_ready_program_is_none_when_start_fails(self):
        (self.bin / 'broken').touch()
        self.assertIsNone(container_service.ready_program(dict(os.environ)))

    def test_missing_tool_is_not_a_failure(self):
        self.program.unlink()
        with patch.object(container_service, 'DEFAULT_PROGRAM', str(self.program)):
            self.assertEqual(container_service.startup()['status'], 'absent')


if __name__ == '__main__':
    unittest.main()
