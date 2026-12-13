"""#325 : moteur Datalog durci (policy_engine) et politique policy/routing.dl."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import policy_engine as pe  # noqa: E402
import policy_facts  # noqa: E402


def facts_auto(name, billing, **extra):
    facts = policy_facts.registry_facts() + [('billing', name, billing), ('r_request', name, 'automatic'),
                                             ('configured', name)]
    for key, value in extra.items():
        facts.append(value)
    return facts


class ParserAndLoadTests(unittest.TestCase):
    def test_stratification_is_checked_at_load(self):
        with self.assertRaisesRegex(pe.PolicyError, 'stratifiable'):
            pe.Program('p(X) :- q(X), not r(X).\nr(X) :- q(X), not p(X).')

    def test_unsafe_rules_are_refused(self):
        for text in ('p(X) :- q(Y).', 'p(X) :- q(X), not r(Y).', 'p(X) :- q(X), lt(X, Y).',
                     'p(_) :- q(X).', 'not p(X) :- q(X).'):
            with self.subTest(text=text), self.assertRaises(pe.PolicyError):
                pe.Program(text)

    def test_arity_and_syntax_errors_are_explicit(self):
        with self.assertRaisesRegex(pe.PolicyError, 'arité'):
            pe.Program('p(X) :- q(X).\np(X, Y) :- q(X), q(Y).')
        for text in ('p(X) :- q(X)', '[R01 p(a).', 'p(a) :- .', 'p(a, ).', 'p(a) :- q(X'):
            with self.subTest(text=text), self.assertRaises(pe.PolicyError):
                pe.Program(text)
        prog = pe.Program('p(X) :- q(X).')
        with self.assertRaisesRegex(pe.PolicyError, 'arité'):
            prog.run([('q', 1, 2)])
        with self.assertRaises(pe.PolicyError):
            prog.run([('q', True)])
        with self.assertRaises(pe.PolicyError):
            prog.run(['q'])

    def test_builtin_type_mismatch_is_a_policy_error(self):
        prog = pe.Program('p(X) :- q(X), lt(X, 3).')
        with self.assertRaisesRegex(pe.PolicyError, 'incompatibles'):
            prog.run([('q', 'a')])

    def test_bounds_on_facts_iterations_and_time(self):
        prog = pe.Program('path(X, Y) :- edge(X, Y).\npath(X, Z) :- path(X, Y), edge(Y, Z).')
        edges = [('edge', i, i + 1) for i in range(30)]
        db, _ = prog.run(edges, max_seconds=5)
        self.assertEqual(len(db['path']), 30 * 31 // 2)
        with self.assertRaises(pe.PolicyLimitExceeded):
            prog.run(edges, max_facts=100)
        with self.assertRaises(pe.PolicyLimitExceeded):
            prog.run(edges, max_iterations=3)
        with self.assertRaises(pe.PolicyLimitExceeded):
            prog.run(edges, max_seconds=0)
        with self.assertRaises(pe.PolicyLimitExceeded):
            prog.run([('edge', i, i + 1) for i in range(50)], max_facts=10)

    def test_policy_loads_with_every_rule_label_and_sources(self):
        prog = pe.load_policy()
        labels = {r[0] for r in prog.rules if r[0]}
        self.assertEqual(labels, {'R%02d' % i for i in range(1, 15)} | {'C01'})
        for label in labels:
            self.assertTrue(prog.sources.get(label), label)
        self.assertIn('#310', prog.sources['R04'])

    def test_flat_bundle_layout_is_found(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        shutil.copyfile(pe.policy_path(), tmp / 'routing.dl')
        self.assertEqual(pe.policy_path(str(tmp)), str(tmp / 'routing.dl'))
        os.mkdir(tmp / 'policy')
        shutil.copyfile(pe.policy_path(), tmp / 'policy' / 'routing.dl')
        self.assertEqual(pe.policy_path(str(tmp)), str(tmp / 'policy' / 'routing.dl'))
        with self.assertRaises(pe.PolicyError):
            pe.policy_path(str(tmp / 'none'))


class ProofTests(unittest.TestCase):
    def test_structured_proof_is_json_serializable_with_sources_and_uncertainty(self):
        import route_confidence
        prog = pe.load_policy()
        extra = '[P-test] r_refuse(unreliable_route, "codex") :- r_request("codex", automatic), unreliable("codex").'
        prog = pe.load_policy(extra_rules=(extra,))
        facts = facts_auto('codex', 'included') + [('reliability', 'codex', 'unreliable', 1, 9, 8.5, 100.0, 0.05)]
        db, prov = prog.run(facts)
        self.assertIn(('unreliable_route', 'codex'), db['r_refuse'])
        tree = pe.proof_tree(prov, ('r_refuse', 'unreliable_route', 'codex'), sources=prog.sources,
                             uncertain=route_confidence.uncertain)
        json.dumps(tree)
        self.assertEqual(tree['rule'], 'P-test')
        self.assertEqual(set(tree), {'fact', 'rule', 'text', 'source', 'negated', 'children', 'uncertain'})
        leaves = []

        def walk(node):
            leaves.append(node)
            for child in node['children']:
                walk(child)
        walk(tree)
        unreliable = next(n for n in leaves if n['fact'].startswith('unreliable('))
        self.assertEqual(unreliable['rule'], 'C01')
        self.assertTrue(unreliable['source'])
        obs = next(n for n in leaves if n['uncertain'])
        self.assertEqual(obs['uncertain']['successes'], 1)
        self.assertEqual(obs['uncertain']['trials'], 9)
        self.assertEqual(obs['uncertain']['n_eff'], 8.5)
        self.assertEqual(obs['uncertain']['last_seen'], 100.0)
        self.assertEqual(pe.fired_rules(prov, [('r_refuse', 'unreliable_route', 'codex')]), ['C01', 'P-test'])
        self.assertTrue(any(line.startswith('r_refuse(unreliable_route, codex)') for line in
                            pe.explain(prov, ('r_refuse', 'unreliable_route', 'codex'))))


class RoutingPolicyTests(unittest.TestCase):
    """Politique cible de l'opérateur (30/11/2026)."""

    def verdict(self, facts):
        import policy_shadow
        return policy_shadow.run(facts)[3]

    def test_automatic_election_free_included_only(self):
        for billing, admitted in (('free', True), ('included', True), ('paid', False), ('unknown', False)):
            with self.subTest(billing=billing):
                v = self.verdict(facts_auto('chatgpt', billing))
                self.assertEqual('chatgpt' in v['admitted'], admitted)

    def test_ironclaw_never_automatic_even_free(self):
        v = self.verdict(facts_auto('ironclaw', 'free'))
        reasons = {r['reason']: r['rule'] for r in v['refused']['ironclaw']}
        self.assertEqual(reasons.get('never_auto'), 'R03')
        self.assertEqual(reasons.get('remote_route_not_admissible'), 'R13')

    def test_dsh_autoclaw_elected_only_on_a_declared_free_or_included_route(self):
        for name in ('dsh', 'autoclaw'):
            self.assertNotIn(name, self.verdict(facts_auto(name, 'included'))['admitted'])
            for cls, ok in (('included', True), ('free', True), ('paid', False), ('unknown', False)):
                facts = facts_auto(name, 'unknown') + [('r_route', name, 'r1'), ('route_billing', name, 'r1', cls)]
                self.assertEqual(name in self.verdict(facts)['admitted'], ok, (name, cls))

    def test_named_paid_route_is_admitted_and_its_class_recorded(self):
        facts = policy_facts.registry_facts() + [('billing', 'ironclaw', 'paid'), ('r_request', 'ironclaw', 'explicit')]
        v = self.verdict(facts)
        self.assertIn('ironclaw', v['admitted'])
        self.assertEqual(v['named_billing'], {'ironclaw': 'paid'})

    def test_unknown_backend_and_disabled_manifest_refused(self):
        v = self.verdict(policy_facts.registry_facts() + [('r_request', 'nope', 'explicit')])
        self.assertEqual(v['refused']['nope'][0], {'reason': 'unknown_backend', 'rule': 'R01'})
        v = self.verdict(facts_auto('codex', 'included') + [('manifest_disabled', 'codex')])
        self.assertNotIn('codex', v['admitted'])

    def test_chain_choice_is_first_admitted(self):
        facts = policy_facts.registry_facts() + policy_facts.request_facts(
            ['ironclaw', 'codex', 'chatgpt'], 'automatic', chain=['ironclaw', 'codex', 'chatgpt'],
            configured=['ironclaw', 'codex', 'chatgpt']) + [
            ('billing', 'ironclaw', 'paid'), ('billing', 'codex', 'included'), ('billing', 'chatgpt', 'free')]
        self.assertEqual(self.verdict(facts)['choice'], 'codex')
        facts.append(('veto', 'codex', 'refus-recent'))
        self.assertEqual(self.verdict(facts)['choice'], 'chatgpt')

    def test_take_issue_requires_self_agent_fail_closed_r14(self):
        prog = pe.load_policy()
        base = [('g_intent', 'take_issue'), ('g_issue', 42), ('claim', 42, 'codex', 1.0)]
        db_missing, _ = prog.run(base)
        self.assertNotIn(('issue_available', 42), db_missing.get('final', ()))
        self.assertIn(('unsupported', 'none'), db_missing['final_default'])

        db_self, _ = prog.run(base + [('self_agent', 'codex')])
        self.assertIn(('issue_available', 42), db_self['final'])


if __name__ == '__main__':
    unittest.main()
