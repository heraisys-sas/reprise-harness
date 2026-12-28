"""#325 : mode ombre — jamais d'effet sur la décision réelle, journal borné, lecture seule."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backend_registry  # noqa: E402
import expert_router  # noqa: E402
import policy_facts  # noqa: E402
import policy_shadow  # noqa: E402
import routing_events  # noqa: E402

ON = {policy_shadow.ENV_SWITCH: '1'}


class Bridge:
    def __init__(self, state):
        self.db_path = state / 'expert.sqlite'
        self.db = sqlite3.connect(self.db_path)
        routing_events.setup(self.db)
        self.experts = {}
        self.default_chain = []


def snapshot(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest(), os.stat(path).st_mtime_ns


class ShadowBase(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.state)
        self.bridge = Bridge(self.state)
        self.addCleanup(self.bridge.db.close)
        env = patch.dict(os.environ, ON)
        env.start()
        self.addCleanup(env.stop)

    def journal(self):
        return policy_shadow.read_journal(self.state)

    def chain(self, chain, configured, exclude=None):
        with patch.object(expert_router, '_configured_backends', return_value=list(configured)):
            return expert_router.chain_candidates(self.bridge, chain, exclude=exclude)


class MatrixTests(ShadowBase):
    def test_no_divergence_with_real_router(self):
        """Classes × never_auto × async × vetos : le moteur (politique cible) et
        chain_candidates s'accordent pour TOUS les backends (lot routeur #310 :
        dsh/autoclaw lisent la classe de leur route automatique, pas la table)."""
        names = sorted(backend_registry.BACKENDS)
        # Builtin AutoClaw non installé ici : route automatique supposée présente.
        ready = patch('expert_router.auto_route_ready',
                      side_effect=lambda bridge, name: backend_registry.auto_route(name)
                      if backend_registry.routed(name) else {})
        ready.start()
        self.addCleanup(ready.stop)
        for billing in routing_events.BILLING_CLASSES:
            for veto in (False, True):
                db = self.bridge.db
                db.execute('DELETE FROM route_refusals')
                for name in names:
                    routing_events.declare(db, name, billing)
                    if veto:
                        routing_events.record_refusal(db, name, 'quota_blocked')
                db.commit()
                for name in names:
                    real = self.chain([name], names)
                    effective = (backend_registry.route_billing_of(name, backend_registry.AUTO_ROUTES[name])
                                 if backend_registry.routed(name) else billing)
                    reference = (name not in backend_registry.NEVER_AUTO_BACKENDS
                                 and name not in backend_registry.ASYNC_RESULT_BACKENDS
                                 and effective in ('free', 'included') and not veto)
                    self.assertEqual(real == name, reference, (name, billing, veto))
        entries = self.journal()
        self.assertEqual(len(entries), 4 * 2 * len(names))
        self.assertTrue(all('error' not in e for e in entries), [e for e in entries if 'error' in e][:1])
        self.assertEqual([e for e in entries if not e['agree']], [])

    def test_dsh_autoclaw_divergence_gone(self):
        """#310 : moteur et routeur réel lisent la même facturation par route
        (backend_registry.ROUTE_BILLING) : route automatique included élue des
        deux côtés, paid/unknown refusée des deux côtés, aucune divergence."""
        paid = {'dsh': {'provider': 'deepseek-official', 'model': 'x'},
                'autoclaw': {'provider': 'account:zai-team-coding-plan', 'model': 'GLM-5.3'}}
        with patch('expert_router.auto_route_ready',
                   side_effect=lambda bridge, name: backend_registry.auto_route(name)
                   if backend_registry.routed(name) else {}):
            for name in ('dsh', 'autoclaw'):
                self.assertEqual(self.chain([name], [name]), name)
                with patch.dict(backend_registry.AUTO_ROUTES, {name: paid[name]}):
                    self.assertIsNone(self.chain([name], [name]))
        entries = self.journal()
        self.assertEqual(len(entries), 4)
        self.assertEqual([e for e in entries if not e['agree'] or 'error' in e], [])
        elected = [e for e in entries if e['actual']['choice']]
        self.assertEqual(sorted(e['engine']['choice'] for e in elected), ['autoclaw', 'dsh'])
        facts = {tuple(f) for e in elected for f in e['facts']}
        self.assertIn(('route_billing', 'dsh', 'asi-cloud/asi1', 'free'), facts)

    def test_named_paid_dsh_route_admitted_and_logged(self):
        route = {'provider': 'deepseek-official', 'model': 'deepseek-v4-pro'}
        policy_shadow.observe_bridge(self.bridge, 'explicit_admission', 'explicit', ['dsh'],
                                     {'allowed': True, 'billing': 'paid'}, routes={'dsh': route})
        entry = self.journal()[-1]
        self.assertTrue(entry['agree'], entry)
        self.assertEqual(entry['engine']['named_billing'], {'dsh': 'paid'})

    def test_substitution_compares_admission_of_served_backend(self):
        db = self.bridge.db
        routing_events.declare(db, 'chatgpt', 'free')
        with patch.object(expert_router, '_configured_backends', return_value=['codex', 'chatgpt', 'ironclaw']), \
                patch('external_rankings.route_choice', return_value='chatgpt'):
            self.assertEqual(expert_router.substitute_for_target(self.bridge, 'codex'), 'chatgpt')
        entry = self.journal()[-1]
        self.assertEqual((entry['point'], entry['agree'], entry['actual']), ('substitute_for_target', True, {'choice': 'chatgpt'}))
        self.assertEqual(entry['requested'], ['chatgpt', 'ironclaw'])

    def test_divergence_is_logged_with_structured_proof(self):
        policy_shadow.observe('chain_candidates', state_dir=self.state, db_path=self.bridge.db_path,
                              mode='automatic', requested=['ironclaw'], actual={'choice': 'ironclaw'},
                              chain=['ironclaw'], configured=['ironclaw'], environ=ON)
        entry = self.journal()[-1]
        self.assertFalse(entry['agree'])
        self.assertEqual((entry['kind'], entry['backends']), ('stricter', ['ironclaw']))
        rules = {p['rule'] for p in entry['proof']}
        self.assertTrue({'R03', 'R13', 'R02'} <= rules, rules)
        self.assertTrue(all(p['source'] for p in entry['proof']))
        report = policy_shadow.report(self.state, environ=ON)
        self.assertEqual(report['summary']['stricter'], 1)
        self.assertEqual(report['recent_divergences'][0]['proof'], entry['proof'])

    def test_named_paid_admission_is_counted_apart(self):
        routing_events.declare(self.bridge.db, 'ironclaw', 'paid')
        self.bridge.db.commit()
        policy_shadow.observe_bridge(self.bridge, 'explicit_admission', 'explicit', ['ironclaw'],
                                     {'allowed': True, 'billing': 'paid'})
        entry = self.journal()[-1]
        self.assertTrue(entry['agree'])
        self.assertEqual(entry['engine']['named_billing'], {'ironclaw': 'paid'})
        report = policy_shadow.report(self.state, environ=ON)
        self.assertEqual(report['named_paid']['admissions'], 1)
        self.assertEqual(report['named_paid']['by_class'], {'paid': 1, 'unknown': 0})
        self.assertEqual(report['summary']['divergences'], 0)


class NeverChangesDecisionTests(ShadowBase):
    def baseline(self):
        routing_events.declare(self.bridge.db, 'chatgpt', 'free')
        self.bridge.db.commit()
        with patch.dict(os.environ, {policy_shadow.ENV_SWITCH: '0'}):
            expected = self.chain(['ironclaw', 'chatgpt'], ['ironclaw', 'chatgpt'])
        self.assertEqual(expected, 'chatgpt')
        rows = routing_events.recent(self.bridge.db)
        return expected, rows

    def test_engine_crash_timeout_or_missing_module_never_changes_decision(self):
        expected, rows = self.baseline()
        failures = [
            patch.object(policy_shadow, 'run', side_effect=RuntimeError('boom')),
            patch.object(policy_shadow, 'ENGINE_MAX_SECONDS', 0),
            patch('policy_engine.load_policy', side_effect=Exception('policy file broken')),
            patch.object(policy_facts, 'connect_ro', side_effect=sqlite3.OperationalError('locked')),
            patch.object(policy_shadow, 'append', side_effect=OSError('disk full')),
            patch.dict(sys.modules, {'policy_shadow': None}),
            patch.object(policy_shadow, 'compare', return_value='not a tuple'),
        ]
        for failure in failures:
            with self.subTest(failure=failure), failure:
                self.assertEqual(self.chain(['ironclaw', 'chatgpt'], ['ironclaw', 'chatgpt']), expected)
                self.assertEqual(policy_shadow.observe_bridge(self.bridge, 'explicit_admission', 'explicit',
                                                              ['codex'], {'allowed': True}), None)
        self.assertEqual(routing_events.recent(self.bridge.db), rows)
        errors = [e for e in self.journal() if 'error' in e]
        self.assertIn('PolicyLimitExceeded', {e['error'] for e in errors})  # délai dépassé journalisé
        self.assertTrue(all(set(e) == {'v', 'ts', 'point', 'error'} for e in errors))

    def test_disabled_switch_writes_nothing(self):
        for value in ('0', 'off', 'false', 'no'):
            with patch.dict(os.environ, {policy_shadow.ENV_SWITCH: value}):
                self.chain(['chatgpt'], ['chatgpt'])
        self.assertFalse(policy_shadow.journal_path(self.state).exists())
        self.assertFalse(policy_shadow.enabled({policy_shadow.ENV_SWITCH: 'off'}))
        self.assertTrue(policy_shadow.enabled({}))

    def test_bridge_without_db_path_is_ignored(self):
        class Fake:
            db = None
        self.assertIsNone(policy_shadow.observe_bridge(Fake(), 'chain_candidates', 'automatic', ['codex'], {'choice': None}))


class ReadOnlyAndJournalTests(ShadowBase):
    def test_sqlite_is_opened_read_only_and_never_modified(self):
        routing_events.declare(self.bridge.db, 'codex', 'included')
        routing_events.record(self.bridge.db, 'routed', 'reprise_delegate', 'codex')
        self.bridge.db.commit()
        self.bridge.db.close()
        before = snapshot(self.bridge.db_path)
        listing = sorted(p.name for p in self.state.iterdir())
        policy_shadow.observe('chain_candidates', state_dir=self.state, db_path=self.bridge.db_path, mode='automatic',
                              requested=['codex'], actual={'choice': 'codex'}, chain=['codex'], configured=['codex'],
                              environ=ON)
        self.assertEqual(snapshot(self.bridge.db_path), before)
        self.assertEqual(sorted(p.name for p in self.state.iterdir()),
                         sorted(listing + [policy_shadow.JOURNAL_NAME]))
        self.assertTrue(self.journal()[-1]['agree'])
        db = policy_facts.connect_ro(self.bridge.db_path)
        with self.assertRaises(sqlite3.OperationalError):
            db.execute("INSERT INTO route_refusals VALUES ('codex','x',0)")
        db.close()
        self.assertEqual(snapshot(self.bridge.db_path), before)
        missing = self.state / 'absent.sqlite'
        self.assertIsNone(policy_facts.connect_ro(missing))
        self.assertFalse(missing.exists())
        self.bridge.db = sqlite3.connect(self.bridge.db_path)
        self.addCleanup(self.bridge.db.close)

    def test_delegation_store_states_are_read_only_facts(self):
        import delegation_store
        store = delegation_store.Store(self.bridge.db, 'scope')
        with self.bridge.db:
            for key, state in (('k1', 'recorded'), ('k2', 'indeterminate')):
                self.bridge.db.execute('INSERT INTO delegation_requests(scope, request_key, identity, signature, root, '
                                       'depth, attempt, state) VALUES (?,?,?,?,?,?,?,?)',
                                       ('scope', key, 'i', 's', key, 0, 'a', state))
        self.bridge.db.commit()
        before = snapshot(self.bridge.db_path)
        db = policy_facts.connect_ro(self.bridge.db_path)
        facts = policy_facts.delegation_facts(db)
        db.close()
        self.assertEqual(sorted(facts), [('request_state', 'k1', 'recorded'), ('request_state', 'k2', 'indeterminate')])
        self.assertEqual(policy_facts.delegation_facts(None), [])
        self.assertEqual(policy_shadow.report(self.state, environ=ON)['delegations_to_reconcile'], 1)
        self.assertEqual(snapshot(self.bridge.db_path), before)
        del store

    def test_missing_database_gives_unknown_facts(self):
        facts = policy_facts.route_facts(None, ['codex'], now=1000.0)
        self.assertIn(('billing', 'codex', 'unknown'), facts)
        self.assertIn(('reliability', 'codex', 'unknown', 0, 0, 0.0, 'none', 'none'), facts)

    def test_journal_is_bounded_rotated_private_and_free_of_raw_identifiers(self):
        for i in range(50):
            policy_shadow.append(self.state, {'ts': i, 'agree': True, 'pad': 'x' * 200}, max_bytes=4096)
        path = policy_shadow.journal_path(self.state)
        self.assertLessEqual(path.stat().st_size, 4096)
        self.assertTrue(path.with_name(path.name + '.1').exists())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual([e['ts'] for e in policy_shadow.read_journal(self.state)][-1], 49)
        policy_shadow.observe_bridge(self.bridge, 'explicit_admission', 'explicit', ['codex'], {'allowed': True})
        text = path.read_text()
        self.assertNotIn(str(self.state), text)

    def test_claims_are_read_from_work_registry_read_only(self):
        path = self.state / 'gh-work.sqlite'
        db = sqlite3.connect(path)
        db.execute('CREATE TABLE work_issues (repo TEXT, number INTEGER, actor TEXT, harness TEXT, token_id TEXT, '
                   'branch TEXT, worktree TEXT, base_sha TEXT, head_sha TEXT, state TEXT, pull INTEGER, '
                   'lease_until REAL, created_at REAL, updated_at REAL, perimeter_json TEXT)')
        db.execute("INSERT INTO work_issues VALUES ('r', 7, 'a', 'codex', NULL, NULL, NULL, 'aa', 'bb', 'taken', NULL, 0, 0, ?, NULL)", (0.0,))
        db.execute("INSERT INTO work_issues VALUES ('r', 8, 'a', 'codex', NULL, NULL, NULL, 'aa', 'aa', 'released', NULL, 0, 0, 0, NULL)")
        db.commit()
        db.close()
        before = snapshot(path)
        facts = policy_facts.claim_facts(path, now=7200.0, self_agent='claude')
        self.assertEqual(facts, [('self_agent', 'claude'), ('claim', 7, 'codex', 2.0), ('claim_commit_since', 7)])
        self.assertEqual(snapshot(path), before)
        self.assertEqual(policy_facts.claim_facts(self.state / 'none.sqlite'), [])

    def test_connect_ro_handles_oserror_and_closes_on_pragma_failure(self):
        with patch.object(Path, 'is_file', side_effect=PermissionError('sandbox')):
            self.assertIsNone(policy_facts.connect_ro(self.bridge.db_path))

        fake_db = unittest.mock.MagicMock()
        fake_db.execute.side_effect = sqlite3.OperationalError('pragma failed')
        with patch('policy_facts.sqlite3.connect', return_value=fake_db):
            with self.assertRaises(sqlite3.OperationalError):
                policy_facts.connect_ro(self.bridge.db_path)
        fake_db.close.assert_called_once()

    def test_route_facts_explicit_empty_route_and_now_propagation_and_repo_filter(self):
        # Explicit empty route dict must NOT silently fall back to AUTO_ROUTES.
        facts = policy_facts.route_facts(None, ['dsh'], now=1000.0, routes={'dsh': {}})
        self.assertIn(('billing', 'dsh', 'unknown'), facts)
        self.assertFalse(any(f[0] == 'r_route' for f in facts))

        # route_facts forwards now to routing_events.vetos()
        routing_events.record_refusal(self.bridge.db, 'chatgpt', 'quota_blocked')
        self.bridge.db.commit()
        ts = self.bridge.db.execute("SELECT ts FROM route_refusals WHERE channel='chatgpt'").fetchone()[0]
        facts_recent = policy_facts.route_facts(self.bridge.db, ['chatgpt'], now=ts + 10)
        self.assertIn(('veto', 'chatgpt', 'refus-recent'), facts_recent)
        facts_expired = policy_facts.route_facts(
            self.bridge.db, ['chatgpt'], now=ts + routing_events.REFUSAL_COOLDOWN_S + 10
        )
        self.assertNotIn(('veto', 'chatgpt', 'refus-recent'), facts_expired)

        # claim_facts filters by repo when provided
        path = self.state / 'gh-work-repo.sqlite'
        db = sqlite3.connect(path)
        db.execute('CREATE TABLE work_issues (repo TEXT, number INTEGER, actor TEXT, harness TEXT, token_id TEXT, '
                   'branch TEXT, worktree TEXT, base_sha TEXT, head_sha TEXT, state TEXT, pull INTEGER, '
                   'lease_until REAL, created_at REAL, updated_at REAL, perimeter_json TEXT)')
        db.execute("INSERT INTO work_issues VALUES ('org/a', 1, 'a', 'codex', NULL, NULL, NULL, 'aa', 'aa', 'taken', NULL, 0, 0, 0.0, NULL)")
        db.execute("INSERT INTO work_issues VALUES ('org/b', 2, 'a', 'claude', NULL, NULL, NULL, 'aa', 'aa', 'taken', NULL, 0, 0, 0.0, NULL)")
        db.commit()
        db.close()
        filtered = policy_facts.claim_facts(path, now=3600.0, self_agent='agy', repo='org/a')
        self.assertEqual(filtered, [('self_agent', 'agy'), ('claim', 1, 'codex', 1.0)])


class ReportContractTests(ShadowBase):
    def test_shadow_report_json_contract_is_frozen(self):
        self.chain(['chatgpt'], ['chatgpt'])
        report = policy_shadow.report(self.state, environ=ON)
        json.dumps(report)
        self.assertEqual(set(report), {'schema', 'generated_at', 'window_days', 'enabled', 'decides', 'summary',
                                       'by_point', 'named_paid', 'errors', 'delegations_to_reconcile',
                                       'recent_divergences', 'candidates'})
        self.assertEqual(report['schema'], 'reprise.policy.shadow-report/v1')
        self.assertIs(report['decides'], False)
        self.assertEqual(set(report['summary']), {'decisions', 'agreements', 'divergences', 'stricter', 'looser', 'choice'})
        self.assertEqual(set(report['by_point']), set(policy_shadow.POINTS))
        self.assertEqual(set(report['named_paid']), {'admissions', 'by_class', 'rule', 'decision', 'excluded_from_proposals'})
        self.assertTrue(policy_shadow.render_report(report))


class BridgeIntegrationTests(unittest.TestCase):
    """Chemin réel expert_mcp._call : une entrée par délégation (pas de double au
    preflight), mode explicit seulement si l'appel nomme le backend."""

    def setUp(self):
        import expert_mcp
        self.expert_mcp = expert_mcp
        self.temp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.temp)
        (self.temp / 'project').mkdir()
        manifest = self.temp / 'experts-manifest.json'
        manifest.write_text(json.dumps({'schema_version': 1, 'default_chain': ['codex', 'foundation-models'], 'backends': {
            'codex': {'session': 'stdio_thread', 'capacity': 2, 'resumable': True},
            'foundation-models': {'session': 'push_only'}}}), encoding='utf-8')
        with patch.object(expert_mcp, 'EXPERTS_MANIFEST_PATH', manifest):
            self.bridge = expert_mcp.Bridge(self.temp / 'project', {}, self.temp / 'state',
                                            automatic_fallback_enabled=False)
        self.bridge.program = 'codex'
        self.bridge._codex_catalog_cache = {
            'models': [{'model': m, 'displayName': m, 'supportedReasoningEfforts': ['low', 'medium', 'high']}
                       for m in expert_mcp.BACKEND_MODELS['codex']],
            'source': 'live', 'updated_at': '2026-11-20T15:00:00+00:00', 'error': None}
        self.bridge._codex_catalog_time = time.monotonic()
        self.addCleanup(self.bridge.close)

    def delegate(self, key, **extra):
        import apple_expert
        args = {'question': 'Q', 'kind': 'expertise', 'request_key': key}
        args.update(extra)
        with patch.object(self.expert_mcp, 'review', return_value={'status': 'finished', 'result': 'ok'}), \
                patch.object(apple_expert, 'configured', return_value=True), \
                patch.object(apple_expert, 'review', return_value={'status': 'finished', 'result': 'ok'}):
            return self.bridge.call('reprise_delegate', args)

    def test_default_and_named_delegations_are_observed_once_and_unchanged(self):
        with patch.dict(os.environ, {policy_shadow.ENV_SWITCH: '0'}):
            off = self.delegate('k-off', backend='foundation-models')
        self.assertFalse(policy_shadow.journal_path(self.temp / 'state').exists())
        with patch.dict(os.environ, ON):
            default = self.delegate('k-default')
            named = self.delegate('k-named', backend='foundation-models')
        self.assertEqual(named['status'], off['status'])
        self.assertEqual(default['status'], 'finished')
        entries = [e for e in policy_shadow.read_journal(self.temp / 'state') if e.get('point') == 'explicit_admission']
        # #827 : codex est unknown (fail-closed), donc chain_candidates choisit foundation-models (free)
        # pour la délégation sans backend au lieu de forcer codex.
        self.assertEqual([(e['mode'], e['requested'], e['agree']) for e in entries],
                         [('default', ['foundation-models'], True), ('explicit', ['foundation-models'], True)])
        report = policy_shadow.report(self.temp / 'state', environ=ON)
        self.assertEqual(report['named_paid']['admissions'], 0)
        db_entries = [e for e in policy_shadow.read_journal(self.temp / 'state') if 'error' in e]
        self.assertEqual(db_entries, [])


if __name__ == '__main__':
    unittest.main()
