"""#429 : journaux Codex compressés <rollout>.jsonl.zst lus par detect et local_analysis."""
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import detect

NODE = detect._node()


def compress(node, source, target):
    script = "const z=require('node:zlib'),fs=require('node:fs');fs.writeFileSync(process.argv[2],z.zstdCompressSync(fs.readFileSync(process.argv[1])))"
    subprocess.run([node, '-e', script, str(source), str(target)], check=True)


def quota_rollout():
    stamp = time.time() - 60
    lines = [{'type': 'event_msg', 'timestamp': '2026-12-11T10:00:00Z', 'payload': {'type': 'task_started', 'started_at': stamp}},
             {'type': 'event_msg', 'timestamp': '2026-12-11T10:01:00Z', 'payload': {
                 'type': 'task_complete', 'completed_at': stamp + 30, 'turn_id': 't1',
                 'error': {'codex_error_info': 'usage_limit_exceeded', 'message': 'limit'}}}]
    return ''.join(json.dumps(line) + '\n' for line in lines)


class CodexZstTests(unittest.TestCase):
    def test_missing_plain_and_packed_raises_file_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                detect.open_rollout(Path(tmp) / 'rollout-x.jsonl')

    def test_plain_log_tolerates_invalid_utf8(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'rollout-x.jsonl'
            path.write_bytes(quota_rollout().encode() + b'\xb5\n')
            details = {}
            self.assertEqual(detect.inspect(str(path), details=details)['state'], 'quota_confirmed')

    @unittest.skipUnless(NODE, 'node indisponible')
    def test_compressed_log_is_decoded_when_plain_path_is_gone(self):
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / 'rollout-x.jsonl'
            plain.write_text(quota_rollout())
            compress(NODE, plain, Path(str(plain) + '.zst'))
            plain.unlink()
            source, stream = detect.open_rollout(str(plain))
            stream.close()
            self.assertEqual(source.name, 'rollout-x.jsonl.zst')
            details = {}
            status = detect.inspect(str(plain), details=details)
            self.assertEqual((status['state'], details['coverage']), ('quota_confirmed', 'recognized'))

    def test_decoder_failure_is_an_os_error_never_a_guess(self):
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / 'rollout-x.jsonl'
            Path(str(plain) + '.zst').write_bytes(b'not zstd')
            with self.assertRaises(OSError):
                detect.open_rollout(str(plain), node='/usr/bin/false')


if __name__ == '__main__':
    unittest.main()
