"""#754 : outils Reprise donnés aux sessions DSH lancées par Reprise."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dsh_expert  # noqa: E402
import dsh_tools  # noqa: E402
import expert_mcp  # noqa: E402


class DshToolsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root, self.state, self.home = self.base / 'projet', self.base / 'support' / 'state', self.base / 'dsh'
        self.root.mkdir()

    def grant(self, operator=False, **options):
        bridge = expert_mcp.Bridge(str(self.root), {}, str(self.state), **options)
        self.addCleanup(expert_mcp.close_bridge, bridge)
        bridge.client_source = 'cli' if operator else None
        granted = dsh_tools.grant(bridge)
        return json.loads(json.dumps(granted))  # le runner détaché (#646) la relit en JSON

    def connectors(self, granted, verify=False, chain='dsh'):
        return dsh_tools.connectors(granted, self.root, self.state, chain, 'reprise-dsh', home=self.home, verify=verify)

    @staticmethod
    def tools(entry):
        args = entry['config']['args']
        return set(args[args.index('--tools') + 1].split(','))

    def serve(self, entry, *calls):
        """Lance vraiment le connecteur, comme DSH, sans l'environnement de Reprise."""
        messages = [{'jsonrpc': '2.0', 'id': 0, 'method': 'initialize', 'params': {}}]
        messages += [{'jsonrpc': '2.0', 'id': n, 'method': method, 'params': params}
                     for n, (method, params) in enumerate(calls, 1)]
        done = subprocess.run([entry['config']['command'], *entry['config']['args']], capture_output=True, text=True,
                              input=''.join(json.dumps(m) + '\n' for m in messages), timeout=60,
                              env={'HOME': str(self.base), 'PATH': '/usr/bin:/bin'})
        answers = {a['id']: a for a in map(json.loads, done.stdout.splitlines())}
        return [answers[n]['result'] for n in range(1, len(calls) + 1)]

    def test_operator_turn_gets_a_working_bridge_with_dsh_and_three_hops(self):
        launcher = self.base / 'dsh-launcher'
        launcher.write_text('#!/bin/sh\nexit 1\n')
        launcher.chmod(0o700)
        granted = self.grant(operator=True, allowed_tools=['reprise_delegate'], dsh_program=str(launcher))
        entry, = self.connectors(granted, verify=True)
        listed, backends = self.serve(entry, ('tools/list', {}), ('tools/call', {
            'name': 'reprise_backends', 'arguments': {}}))
        self.assertEqual({tool['name'] for tool in listed['tools']}, set(dsh_tools.TOOLS))
        shown = {item['id']: item for item in json.loads(backends['content'][0]['text'])['backends']}
        self.assertTrue(shown['dsh']['configured'])
        entry, = self.connectors(granted, chain='dsh,dsh,dsh')
        refused, = self.serve(entry, ('tools/call', {
            'name': 'reprise_delegate', 'arguments': {'question': 'q', 'kind': 'expertise', 'backend': 'dsh',
                                                      'request_key': 'k'}}))
        self.assertIn('delegation_depth_exceeded', json.dumps(refused))

    def test_call_chain_reaches_the_bridge_as_an_argument(self):
        entry, = self.connectors(self.grant(operator=True), chain='codex,dsh,dsh')
        refused, = self.serve(entry, ('tools/call', {'name': 'reprise_delegate', 'arguments': {
            'question': 'q', 'kind': 'expertise', 'backend': 'codex', 'request_key': 'k'}}))
        self.assertIn('delegation_depth_exceeded', json.dumps(refused))

    def test_agent_turn_gets_no_more_than_its_caller(self):
        granted = self.grant(allowed_tools=['reprise_backends', 'reprise_memory_get'])
        entry, = self.connectors(granted)
        self.assertEqual(self.tools(entry), {'reprise_backends', 'reprise_memory_get', 'wait_result'})
        self.assertFalse(granted['github'])
        options = granted['options']
        for name in ('--claude-program', '--autoclaw-program', '--agy-program', '--chatgpt-state'):
            self.assertEqual(options[options.index(name) + 1], '')  # absent chez le demandeur : pas détecté

    def test_project_tests_stay_open_without_a_grant(self):
        entry, = self.connectors(None, verify=True)
        self.assertEqual(self.tools(entry), {'reprise_verify', 'wait_result'})
        self.assertEqual(self.connectors(None), [])

    def test_github_is_read_only_and_for_the_operator(self):
        granted = self.grant(operator=True)
        (self.state.parent / 'gh-actors.sqlite').touch()
        found = self.connectors(granted)
        self.assertEqual([entry['id'] for entry in found], ['reprise-codex-expert', 'reprise-gh'])
        self.assertNotIn('--allow-write', found[1]['config']['args'])
        self.assertNotIn('--token-file', found[1]['config']['args'])
        self.assertEqual(len(self.connectors(self.grant())), 1)

    def test_installed_integration_is_not_declared_twice(self):
        patch = self.home / 'profiles' / 'reprise-dsh' / 'cordis.patch.yml'
        patch.parent.mkdir(parents=True)
        patch.write_text(dsh_tools.MANAGED_MARK + '\n')
        self.assertEqual(self.connectors(self.grant(operator=True), verify=True), [])

    def test_groups_match_the_desktop_integration(self):
        import harness_integration as h
        self.assertEqual(dsh_tools.TOOLS, h.OBSERVE + h.DELEGATE + h.VERIFY + h.HANDOFF + h.MEMORY)
        self.assertEqual(dsh_tools.MANAGED_MARK, h.START)

    def test_overlay_holds_each_connector_on_one_json_line(self):
        found = self.connectors(self.grant(operator=True))
        text = dsh_expert.overlay_text('asi-cloud', 'asi1-mini', connectors=found)
        self.assertEqual(json.loads(text.splitlines()[-1].removeprefix('    - ')), found[0])
        self.assertNotIn(found[0]['id'], dsh_expert.overlay_text('asi-cloud', 'asi1-mini'))


if __name__ == '__main__':
    unittest.main()
