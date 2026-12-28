"""#538 : graphe des liaisons entre applications, en lecture seule."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parents[1]))
import links_status


def row(ident, role, state, reason='raison'):
    return {'id': ident, 'role': role, 'state': state, 'reason': reason, 'next_action': None}


def relays(**levels):
    out = {}
    for ident, (name, config, required) in links_status.RELAYS.items():
        level = levels.get(ident.replace('-', '_'), 'ready')
        out[ident] = links_status.node(ident, 'relays', name, level, 'détail', config=config)
    return out


class LinksStatusTests(unittest.TestCase):
    def test_stopped_required_relay_blocks_its_route_never_green(self):
        nodes = links_status.build([row('codex', 'route', 'ok'), row('claude-desktop', 'route', 'ok')],
                                   relays(codexd='problem'), [])
        by_id = {n['id']: n for n in nodes}
        self.assertEqual(by_id['route:codex']['level'], 'blocked')
        self.assertEqual(by_id['route:codex']['depends_on'], ['codexd'])
        self.assertIn('arrêté', by_id['route:codex']['detail'])
        self.assertEqual(by_id['route:claude-desktop']['level'], 'configured')
        self.assertEqual(by_id['codexd']['level'], 'problem')

    def test_configured_is_not_ready_and_absent_route_hides_its_relay(self):
        nodes = links_status.build([row('chatgpt', 'route', 'absent'), row('dsh', 'route', 'ok')], relays(), [])
        ids = [n['id'] for n in nodes]
        self.assertNotIn('chatgpt-holder', ids)
        dsh = next(n for n in nodes if n['id'] == 'route:dsh')
        self.assertEqual(dsh['level'], 'configured')
        self.assertEqual(dsh['label'], 'Configuré · non testé')

    def test_clients_depend_on_mcp_bridge_and_carry_config_target(self):
        nodes = links_status.build([row('dsh:desktop', 'client', 'ok'), row('codex', 'client', 'todo'),
                                    row('reprise-state', 'base', 'ok')], relays(), [])
        self.assertEqual([n['id'] for n in nodes], ['client:dsh:desktop', 'client:codex'])
        self.assertEqual(nodes[0]['name'], 'DeepSeek Harness · profil desktop')
        self.assertEqual(nodes[0]['config'], 'connector:harness')
        self.assertEqual(nodes[1]['level'], 'todo')
        self.assertTrue(all(n['depends_on'] == ['reprise-mcp'] for n in nodes))

    def test_every_route_of_setup_check_has_a_name(self):
        import ast
        import setup_check
        names = {ident for ident, _ in setup_check.ROUTES}
        tree = ast.parse((Path(__file__).parents[1] / 'setup_check.py').read_text(encoding='utf-8'))
        for call in ast.walk(tree):
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == 'item'
                    and len(call.args) >= 2 and isinstance(call.args[1], ast.Constant)
                    and call.args[1].value == 'route' and isinstance(call.args[0], ast.Constant)):
                names.add(call.args[0].value)
        self.assertIn('claude-code-worker', names)
        self.assertEqual(names - set(links_status.ROUTES), set())

    def test_clients_without_route_and_multiple_dsh_profiles_preserved(self):
        nodes = links_status.build([row('dsh:desktop', 'client', 'ok'), row('dsh:reprise-dsh', 'client', 'todo'),
                                    row('claude-desktop', 'client', 'ok')], relays(), [])
        ids = [n['id'] for n in nodes]
        self.assertEqual(ids, ['client:dsh:desktop', 'client:dsh:reprise-dsh', 'client:claude-desktop'])
        self.assertEqual(nodes[0]['name'], 'DeepSeek Harness · profil desktop')
        self.assertEqual(nodes[1]['name'], 'DeepSeek Harness · profil reprise-dsh')

    def test_fm_serve_states_mapped_faithfully_without_fake_config(self):
        expected = {
            'running': ('ready', 'Joignable'),
            'pcc_unavailable': ('todo', 'Sans PCC'),
            'wedged': ('problem', 'Bloqué ?'),
            'stopped': ('problem', 'Arrêté'),
            'absent': ('absent', 'Absent'),
        }
        for state, (level, label) in expected.items():
            with self.subTest(state=state):
                services = links_status.service_nodes(tcp_health=lambda port: 'running',
                                                      relay=lambda s=state: {'state': s})
                fm = next(n for n in services if n['id'] == 'fm-serve')
                self.assertEqual((fm['level'], fm['label'], fm['config']), (level, label, None))

    def test_relay_probe_on_demand_relay_is_not_a_failure(self):
        ctx = {'home': '/nonexistent', 'codex_socket': '/nonexistent/codexd.sock', 'quick_socket': '/nonexistent/q.sock'}
        nodes = links_status.relay_nodes(ctx, alive=lambda path: False)
        self.assertEqual(nodes['codexd']['level'], 'problem')
        self.assertEqual(nodes['chatgpt-holder']['level'], 'todo')
        up = links_status.relay_nodes(ctx, alive=lambda path: True)
        self.assertEqual(up['claude-desktopd']['level'], 'ready')

    def test_services_use_connect_probes(self):
        services = links_status.service_nodes(tcp_health=lambda port: 'stopped', relay=lambda: {'state': 'running'})
        by_id = {n['id']: n for n in services}
        self.assertEqual(by_id['reprise-checkpoint']['level'], 'todo')
        self.assertEqual(by_id['reprise-checkpoint']['label'], 'Arrêté')
        self.assertEqual(by_id['fm-serve']['level'], 'ready')

    def test_every_config_target_has_an_anchor_in_the_app(self):
        swift = '\n'.join(p.read_text(encoding='utf-8') for p in (Path(__file__).parents[1] / 'swift').glob('*.swift'))
        targets = {c for _, c, _ in links_status.ROUTES.values() if c} | {c for _, c in links_status.CLIENTS.values()} \
            | {c for _, c, _ in links_status.RELAYS.values()} | {'scheduler'}
        for target in sorted(targets):
            if target.startswith('connection:'):
                anchor = 'cfg-connections'
                self.assertIn('"%s"' % target.split(':', 1)[1], swift)
            elif target.startswith('connector:'):
                anchor = 'cfg-' + target.replace(':', '-')
            else:
                anchor = 'cfg-' + target
            self.assertIn('.id("%s")' % anchor, swift, target)


if __name__ == '__main__':
    unittest.main()
