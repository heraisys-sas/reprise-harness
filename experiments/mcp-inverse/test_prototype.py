"""Tests du prototype #685, sans réseau, sans Claude Code ni mcp-server-git.

    python3 -m unittest discover -s experiments/mcp-inverse -p 'test_*.py' -q
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import journal  # noqa: E402
import receiver  # noqa: E402

FAKE = '''
import json, sys, time
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m: continue
    if m["method"] == "tools/list":
        r = {"tools": [{"name": "git_status"}, {"name": "git_commit"}]}
    else:
        mode = m.get("params", {}).get("arguments", {}).get("mode")
        if mode == "exit": sys.exit(1)
        if mode == "slow": time.sleep(.6)
        r = {"content": [], "isError": mode == "error"}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
'''


def call(ident, tool_use_id=None, at=10.0):
    row = {'call_id': ident, 'work_id': 'w', 'tool': 'git_status', 'at': at, 'duration_ms': 100}
    return dict(row, tool_use_id=tool_use_id) if tool_use_id else row


def event(tool_use_id, at=10.1, tool='mcp__git__git_status', work_id='w'):
    return {'kind': 'event', 'work_id': work_id, 'tool_use_id': tool_use_id, 'tool': tool, 'at': at, 'duration_ms': 100}


class Matching(unittest.TestCase):
    def how(self, calls, events):
        return {key: value[0] for key, value in journal.match(calls, events, 'git').items()}

    def test_parallel_identical_calls_stay_distinct(self):
        pairs = journal.match([call('a', 't1'), call('b', 't2')], [event('t2'), event('t1')], 'git')
        self.assertEqual({key: value[1]['tool_use_id'] for key, value in pairs.items()}, {'a': 't1', 'b': 't2'})

    def test_same_id_twice_or_in_another_work_is_not_matched(self):
        self.assertEqual(self.how([call('a', 't1')], [event('t1'), event('t1')]), {'a': 'non_rapproche'})
        self.assertEqual(self.how([call('a', 't1')], [event('t1', work_id='x')]), {'a': 'non_rapproche'})

    def test_without_id_only_a_unique_candidate_is_deduced(self):
        self.assertEqual(self.how([call('a')], [event('t1')]), {'a': 'deduction'})
        self.assertEqual(self.how([call('a')], [event('t1', at=99)]), {'a': 'non_rapproche'})
        self.assertEqual(self.how([call('a'), call('b')], [event('t1'), event('t2')]),
                         {'a': 'non_rapproche', 'b': 'non_rapproche'})
        self.assertEqual(self.how([call('a'), call('b')], [event('t1')]),
                         {'a': 'non_rapproche', 'b': 'non_rapproche'})


class Privacy(unittest.TestCase):
    def test_unknown_or_malformed_fields_are_dropped(self):
        row = journal.clean({'kind': 'close', 'error': 'secret', 'tool': '/chemin/secret', 'bytes_in': '12', 'at': 1})
        self.assertEqual(row, {'kind': 'close', 'at': 1.0})

    def test_receiver_keeps_no_argument_nor_error(self):
        values = {'event.name': 'tool_result', 'tool_use_id': 't1', 'success': 'false', 'tool_input': 'SECRET',
                  'error': 'SECRET', 'tool_name': 'mcp_tool', 'user.id': 'SECRET'}
        body = {'resourceLogs': [{'scopeLogs': [{'logRecords': [{'attributes': [
            {'key': key, 'value': {'stringValue': value}} for key, value in values.items()]}]}]}]}
        rows = list(receiver.events(body))
        self.assertEqual((rows[0]['tool_use_id'], rows[0]['state']), ('t1', 'failed'))
        self.assertNotIn('SECRET', json.dumps(rows))


class Relaying(unittest.TestCase):
    def relay(self, messages, timeout='5', path=None):
        with tempfile.TemporaryDirectory() as folder:
            path = path or Path(folder) / 'j.jsonl'
            done = subprocess.run(
                [sys.executable, str(HERE / 'relay.py'), '--journal', str(path), '--work-id', 'w', '--server', 'git',
                 '--tool', 'git_status', '--timeout', timeout, '--', sys.executable, '-c', FAKE],
                input=''.join(json.dumps(dict(row, jsonrpc='2.0')) + '\n' for row in messages),
                capture_output=True, text=True, timeout=20)
            return [json.loads(line) for line in done.stdout.splitlines()], journal.calls(journal.read(path)), done.stderr

    def tool(self, ident, name='git_status', **arguments):
        return {'id': ident, 'method': 'tools/call', 'params': {
            'name': name, 'arguments': arguments, '_meta': {'claudecode/toolUseId': f'toolu_{ident}'}}}

    def test_only_the_relayed_tool_is_listed_and_callable(self):
        replies, calls, _ = self.relay([{'id': 1, 'method': 'tools/list'}, self.tool(2, name='git_commit')])
        by_id = {row['id']: row for row in replies}
        self.assertEqual(by_id[1]['result']['tools'], [{'name': 'git_status'}])
        self.assertIn('error', by_id[2])
        self.assertEqual(calls, [])

    def test_success_and_error_states(self):
        _, calls, _ = self.relay([self.tool(1), self.tool('x', mode='error')])
        self.assertEqual([(row['tool_use_id'], row['state']) for row in calls],
                         [('toolu_1', 'finished'), ('toolu_x', 'failed')])

    def test_dead_server_is_indeterminate_and_answered_once(self):
        replies, calls, _ = self.relay([self.tool(1, mode='exit')])
        self.assertEqual(([row['id'] for row in replies], calls[0]['state']), ([1], 'indeterminate'))

    def test_late_answer_settles_the_state_without_a_second_reply(self):
        replies, calls, _ = self.relay([self.tool(1, mode='slow')], timeout='0.2')
        self.assertEqual((len(replies), 'error' in replies[0], calls[0]['state']), (1, True, 'finished'))

    def test_unavailable_journal_warns_but_relays(self):
        replies, _, stderr = self.relay([self.tool(1)], path=Path('/inexistant/j.jsonl'))
        self.assertIn('result', replies[0])
        self.assertIn('journal_unavailable', stderr)


if __name__ == '__main__':
    unittest.main()
