# -*- coding: utf-8 -*-
"""Tests unitaires de reprise/delegation_history.py (#874)."""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import delegation_history as dh


class DelegationHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / 'state'
        self.state.mkdir()
        self.gh_path = Path(self.tmp.name) / 'gh-state.sqlite'
        self.ex_path = self.state / 'expert.sqlite'
        self._build_fixtures()

    def _build_fixtures(self):
        now = 1_800_000_000.0
        gh = sqlite3.connect(self.gh_path)
        gh.executescript('''
            CREATE TABLE gh_pulls (repo TEXT, number INTEGER, author_actor TEXT, author_harness TEXT, token_id TEXT, created_at REAL);
            CREATE TABLE gh_reviews (repo TEXT, number INTEGER, head_sha TEXT, reviewer_actor TEXT, reviewer_harness TEXT, token_id TEXT, verdict TEXT, ts REAL);
            CREATE TABLE gh_merges (repo TEXT, number INTEGER, merge_sha TEXT, head_sha TEXT, actor TEXT, harness TEXT, override_reason TEXT, ci_state TEXT, merged_at REAL);
            CREATE TABLE gh_review_requests (task_id TEXT, repo TEXT, number INTEGER, head_sha TEXT, harness TEXT, requested_by TEXT, status TEXT, ts REAL);
            CREATE TABLE gh_recorded_delegations (request_key TEXT, repo TEXT, number INTEGER, head_sha TEXT, result_sha256 TEXT, reviewer_harness TEXT, verdict TEXT, recorded_by TEXT, ts REAL);
            CREATE TABLE work_issues (repo TEXT, number INTEGER, harness TEXT, branch TEXT, state TEXT, pull INTEGER);
        ''')
        gh.execute("INSERT INTO gh_pulls VALUES ('o/r', 100, 'agy', 'antigravity', 'rgh_secret_token_1234', ?)", (now - 300,))
        gh.execute("INSERT INTO gh_pulls VALUES ('o/r', 200, 'dsh', 'dsh', 'rgh_secret_token_5678', ?)", (now - 200,))
        gh.execute("INSERT INTO gh_pulls VALUES ('o/other', 300, 'agy', 'antigravity', 'rgh_secret_token_9999', ?)", (now - 100,))
        gh.execute("INSERT INTO gh_pulls VALUES ('o/r', 300, 'agy', 'antigravity', 'rgh_secret_token_8888', ?)", (now - 90,))
        gh.execute("INSERT INTO gh_reviews VALUES ('o/r', 100, 'aaa111', 'meta', 'metaai', 'rgh_rev_1', 'approve', ?)", (now - 20,))
        gh.execute("INSERT INTO gh_reviews VALUES ('o/r', 100, 'aaa111', 'meta', 'metaai', 'rgh_rev_2', 'request_changes', ?)", (now - 10,))
        # PR absente de gh_pulls -> auteur inconnu (null)
        gh.execute("INSERT INTO gh_reviews VALUES ('o/r', 101, 'bbb222', 'claude', 'claude-code', 'rgh_rev_3', 'approve', ?)", (now - 15,))
        # Auto-revue dsh -> dsh
        gh.execute("INSERT INTO gh_reviews VALUES ('o/r', 200, 'ccc333', 'dsh', 'dsh', 'rgh_rev_4', 'approve', ?)", (now - 5,))
        gh.execute("INSERT INTO gh_merges VALUES ('o/r', 100, 'mmm111', 'aaa111', 'agy', 'antigravity', 'Bearer sk-secret-999999999', 'success', ?)", (now - 1,))
        gh.execute("INSERT INTO gh_review_requests VALUES ('t-1', 'o/r', 100, 'aaa111', 'metaai', 'antigravity', 'recorded', ?)", (now - 25,))
        gh.execute("INSERT INTO gh_recorded_delegations VALUES ('agy-100-codex', 'o/r', 100, 'aaa111', 'deadbeef', 'codex', 'approve', 'operator', ?)", (now - 12,))
        gh.execute("INSERT INTO work_issues VALUES ('o/r', 99, 'claude-desktop', 'b', 'open', 100)")
        gh.commit()
        gh.close()

        ex = sqlite3.connect(self.ex_path)
        ex.executescript('''
            CREATE TABLE delegation_requests (scope TEXT, request_key TEXT, parent TEXT, root TEXT, depth INTEGER, state TEXT, result TEXT, acknowledged INTEGER);
            CREATE TABLE delegation_turns (scope TEXT, request_key TEXT, thread_id TEXT, turn_id TEXT, phase TEXT, work_completed INTEGER, terminal_evidence TEXT, started_at REAL, updated_at REAL);
            CREATE TABLE routing_events (ts REAL, type TEXT, tool TEXT, channel TEXT, requested_route TEXT, served_route TEXT, level TEXT, terminal_state TEXT, request_key TEXT, reason TEXT);
        ''')
        secret_payload = json.dumps({
            'backend': 'codex',
            'response': 'SUPER_SECRET_BODY_DO_NOT_LEAK',
            'prompt': 'SUPER_SECRET_PROMPT_DO_NOT_LEAK',
            'error': 'ko avec sk-secret1234567890',
        })
        ex.execute("INSERT INTO delegation_requests VALUES ('/proj', 'agy-100-codex', NULL, 'agy-100-codex', 0, 'recorded', ?, 1)", (secret_payload,))
        ex.execute("INSERT INTO delegation_requests VALUES ('/proj', 'agy-200-follow', 'agy-100-codex', 'agy-100-codex', 1, 'recorded', ?, 0)",
                   (json.dumps({'backend': 'antigravity-cli', 'caller_backend': 'codex'}),))
        # Numéro ambigu (300 présent dans o/r et o/other) -> doit rester 'none'
        ex.execute("INSERT INTO delegation_requests VALUES ('/proj', 'agy-300-ambig', NULL, 'agy-300-ambig', 0, 'recorded', ?, 0)",
                   (json.dumps({'backend': 'dsh'}),))
        # Numéro exact via review_source.issue (sans dépôt)
        ex.execute("INSERT INTO delegation_requests VALUES ('/proj', 'rs-key', NULL, 'rs-key', 0, 'recorded', ?, 0)",
                   (json.dumps({'backend': 'claude-code', 'review_source': {'issue': 77}}),))
        # Cycle + parent absent
        ex.execute("INSERT INTO delegation_requests VALUES ('/proj', 'orphan-child', 'missing-parent', 'orphan-child', 1, 'indeterminate', ?, 0)",
                   (json.dumps({'backend': 'metaai'}),))
        ex.execute("INSERT INTO delegation_requests VALUES ('/proj', 'cyc-a', 'cyc-b', 'cyc-a', 0, 'recorded', ?, 0)",
                   (json.dumps({'backend': 'dsh'}),))
        ex.execute("INSERT INTO delegation_requests VALUES ('/proj', 'cyc-b', 'cyc-a', 'cyc-a', 1, 'recorded', ?, 0)",
                   (json.dumps({'backend': 'dsh'}),))
        # Non datée + non liée
        ex.execute("INSERT INTO delegation_requests VALUES ('/proj', 'plain-key', NULL, 'plain-key', 0, 'recorded', ?, 0)",
                   (json.dumps({'backend': 'dsh'}),))
        # Enfant héritant du lien exact de son parent -> 'inferred' / 'parent_chain'
        ex.execute("INSERT INTO delegation_requests VALUES ('/proj', 'child-of-100', 'agy-100-codex', 'agy-100-codex', 1, 'recorded', ?, 0)",
                   (json.dumps({'backend': 'dsh'}),))

        ex.execute("INSERT INTO delegation_turns VALUES ('/proj', 'agy-100-codex', 'thr-1', 'turn-1', 'finished', 1, 'native:completed', ?, ?)", (now - 30, now - 10))
        ex.execute("INSERT INTO delegation_turns VALUES ('/proj', 'orphan-child', 'thr-2', 'turn-2', 'active', 0, NULL, ?, ?)", (now - 5, now - 4))
        ex.execute("INSERT INTO routing_events VALUES (?, 'routing_substituted', 'reprise_delegate', 'chatgpt', 'metaai', 'chatgpt', 'standard', 'ok', 'plain-key', 'quota avec rgh_leak99999999')", (now - 8,))
        ex.commit()
        ex.close()
        self.now = now

    def test_no_secret_or_raw_payload_leaked_and_read_only(self):
        gh_before = self.gh_path.read_bytes()
        ex_before = self.ex_path.read_bytes()
        res = dh.query_history(self.state, self.gh_path, kind='all', layer='reviews', now=self.now, limit=200)
        blob = json.dumps(res)
        self.assertNotIn('SUPER_SECRET_BODY_DO_NOT_LEAK', blob)
        self.assertNotIn('SUPER_SECRET_PROMPT_DO_NOT_LEAK', blob)
        self.assertNotIn('rgh_secret_token_1234', blob)
        self.assertNotIn('sk-secret1234567890', blob)
        self.assertNotIn('rgh_leak99999999', blob)
        self.assertNotIn('token_id', blob)
        self.assertEqual(res['status'], 'ok')
        self.assertEqual(res['schema_version'], 1)
        self.assertEqual(self.gh_path.read_bytes(), gh_before)
        self.assertEqual(self.ex_path.read_bytes(), ex_before)

    def test_edges_unknown_author_self_review_and_totals(self):
        res = dh.query_history(self.state, self.gh_path, kind='reviews', layer='reviews', now=self.now)
        self.assertEqual(res['totals']['matched'], 4)
        self.assertEqual(res['totals']['unknown_author_reviews'], 1)
        self.assertEqual(sum(e['count'] for e in res['edges']), 4)
        by_pair = {(e['from'], e['to']): e for e in res['edges']}
        self.assertEqual(by_pair[('antigravity', 'metaai')]['verdicts'], {'approve': 1, 'request_changes': 1})
        self.assertIsNone(by_pair[(None, 'claude-code')]['from'])
        self.assertEqual(by_pair[('dsh', 'dsh')]['count'], 1)

    def test_link_honesty_exact_inferred_ambiguous_and_inherited(self):
        res = dh.query_history(self.state, self.gh_path, kind='delegations', layer='chains', now=self.now, limit=200)
        items = {i['request_key']: i for i in res['items']}
        # Exact via gh_recorded_delegations
        self.assertEqual((items['agy-100-codex']['link_source'], items['agy-100-codex']['link_basis']),
                         ('exact', 'gh_recorded_delegations'))
        self.assertEqual(items['agy-100-codex']['issue'], 99)
        self.assertTrue(items['agy-100-codex']['turn_completed'])
        self.assertEqual(items['agy-100-codex']['duration_s'], 20.0)
        # Exact via review_source.issue (sans dépôt)
        self.assertEqual((items['rs-key']['link_source'], items['rs-key']['repo'], items['rs-key']['number']),
                         ('exact', None, 77))
        # Probable via request_key_pattern (unique repo)
        self.assertEqual((items['agy-200-follow']['link_source'], items['agy-200-follow']['link_basis'], items['agy-200-follow']['repo']),
                         ('inferred', 'request_key_pattern', 'o/r'))
        # Ambigu (300 dans 2 dépôts) -> none
        self.assertEqual(items['agy-300-ambig']['link_source'], 'none')
        # Hérité du parent -> inferred / parent_chain
        self.assertEqual((items['child-of-100']['link_source'], items['child-of-100']['link_basis'], items['child-of-100']['number']),
                         ('inferred', 'parent_chain', 100))
        # Normalisation famille sans perdre le brut
        self.assertEqual((items['agy-200-follow']['to'], items['agy-200-follow']['raw_to']),
                         ('antigravity', 'antigravity-cli'))

    def test_detail_chain_orphan_cycle_and_undated(self):
        all_res = dh.query_history(self.state, self.gh_path, kind='delegations', now=self.now, limit=200)
        items = {i['request_key']: i for i in all_res['items']}
        orphan = dh.query_history(self.state, self.gh_path, detail_id=items['orphan-child']['id'], now=self.now)
        self.assertTrue(any(n['absent'] and n['request_key'] == 'missing-parent' for n in orphan['item']['chain']))
        self.assertFalse(orphan['item']['turn_completed'])
        cyc = dh.query_history(self.state, self.gh_path, detail_id=items['cyc-a']['id'], now=self.now)
        self.assertEqual({n['request_key'] for n in cyc['item']['chain']}, {'cyc-a', 'cyc-b'})

        # Filtre temporel : undated reste compté
        recent = dh.query_history(self.state, self.gh_path, kind='delegations', days=1, now=self.now)
        self.assertGreaterEqual(recent['totals']['undated'], 1)

    def test_partial_when_one_source_absent_and_cursor_pagination(self):
        res_partial = dh.query_history(self.state, Path(self.tmp.name) / 'missing-gh.sqlite', now=self.now)
        self.assertEqual(res_partial['status'], 'partial')
        self.assertEqual({s['id']: s['status'] for s in res_partial['sources']},
                         {'gh-state': 'absent', 'expert': 'ok'})
        p1 = dh.query_history(self.state, self.gh_path, kind='all', limit=3, now=self.now)
        self.assertEqual(len(p1['items']), 3)
        self.assertIsNotNone(p1['next_cursor'])
        p2 = dh.query_history(self.state, self.gh_path, kind='all', limit=3, cursor=p1['next_cursor'], now=self.now)
        self.assertTrue(set(i['id'] for i in p1['items']).isdisjoint(i['id'] for i in p2['items']))

    def test_substitutions_layer_only_counts_routing_substituted(self):
        res = dh.query_history(self.state, self.gh_path, kind='substitutions', layer='substitutions', now=self.now)
        self.assertEqual(res['totals']['matched'], 1)
        self.assertEqual(res['edges'][0]['from'], 'metaai')
        self.assertEqual(res['edges'][0]['to'], 'chatgpt')

    def test_json_encoded_routes_normalized_for_edges_and_labels(self):
        ex = sqlite3.connect(self.ex_path)
        ex.execute(
            "INSERT INTO routing_events VALUES (?, 'routing_substituted', 'reprise_delegate', 'chatgpt', ?, ?, 'standard', 'dispatched', 'j-1', 'credit')",
            (
                self.now - 2,
                json.dumps({'backend': 'antigravity-cli', 'model': 'gemini-4'}),
                json.dumps({'backend': 'chatgpt'}),
            ),
        )
        ex.commit()
        ex.close()
        res = dh.query_history(self.state, self.gh_path, kind='substitutions', layer='substitutions', now=self.now)
        j_item = next(i for i in res['items'] if i['request_key'] == 'j-1')
        self.assertEqual((j_item['from'], j_item['raw_from'], j_item['to'], j_item['raw_to']),
                         ('antigravity', 'antigravity-cli (gemini-4)', 'chatgpt', 'chatgpt'))

    def test_p0_chains_edge_filter_uses_parent_to(self):
        # agy-100-codex (codex) -> agy-200-follow (antigravity-cli -> antigravity)
        res = dh.query_history(self.state, self.gh_path, kind='chains', layer='chains',
                               from_h='codex', to_h='antigravity', now=self.now)
        self.assertEqual(res['totals_filtered']['matched'], 1)
        self.assertEqual(res['items'][0]['request_key'], 'agy-200-follow')
        self.assertEqual(res['items'][0]['parent_to'], 'codex')

    def test_p0_parse_route_fallback_never_leaks_raw_json(self):
        self.assertEqual(dh._parse_route('{"model": "mimo-v2.6-pro", "provider": "xiaomi-token-plan-ams"}'),
                         ('xiaomi-token-plan-ams', 'xiaomi-token-plan-ams (mimo-v2.6-pro)'))
        self.assertEqual(dh._parse_route('{"effort": "high", "model": "gpt-5.6-terra"}'),
                         ('gpt-5.6-terra', 'gpt-5.6-terra (high)'))
        self.assertNotIn('{', dh._parse_route('{not json')[1])

    def test_p0_stale_cursor_and_totals_split_and_lazy_sha(self):
        stale = dh.query_history(self.state, self.gh_path, kind='all', cursor='review:999999', now=self.now)
        self.assertTrue(stale['cursor_expired'])
        self.assertEqual(stale['items'], [])
        self.assertIsNone(stale['next_cursor'])

        # Filtre days=1 sur délégations : totals_global garde unlinked total, undated_excluded > 0
        rev = dh.query_history(self.state, self.gh_path, kind='reviews', days=1, now=self.now)
        self.assertEqual(rev['totals_filtered']['unlinked'], 0)
        self.assertGreater(rev['totals_global']['unlinked'], 0)

        # no_facets + sha256 paresseux
        page = dh.query_history(self.state, self.gh_path, kind='delegations', no_facets=True, now=self.now)
        self.assertEqual(page['subjects'], [])
        self.assertEqual(page['edges'], [])
        target = next(i for i in page['items'] if i['request_key'] == 'agy-100-codex')
        self.assertIsNone(target['result_sha256'])
        det = dh.query_history(self.state, self.gh_path, detail_id=target['id'], now=self.now)
        self.assertRegex(det['item']['result_sha256'], r'^[0-9a-f]{64}$')
        self.assertNotIn('_raw_result', json.dumps(det))

    def test_p1_no_repo_filter_french_search_and_dfs_chain(self):
        no_repo = dh.query_history(self.state, self.gh_path, kind='delegations', repo='__none__', number=77, now=self.now)
        self.assertEqual([i['number'] for i in no_repo['items']], [77])

        self.assertEqual(dh.query_history(self.state, self.gh_path, kind='reviews', search='approuvée', now=self.now)['totals_filtered']['matched'], 3)
        self.assertEqual(dh.query_history(self.state, self.gh_path, kind='reviews', search='modifs', now=self.now)['totals_filtered']['matched'], 1)
        self.assertEqual(dh.query_history(self.state, self.gh_path, kind='reviews', search='auto-revue', now=self.now)['totals_filtered']['matched'], 1)
        self.assertEqual(dh.query_history(self.state, self.gh_path, kind='reviews', search='bbb222', now=self.now)['totals_filtered']['matched'], 1)
        self.assertEqual(dh.query_history(self.state, self.gh_path, kind='delegations', search='thr-1', now=self.now)['totals_filtered']['matched'], 1)

        # Chaîne DFS multi-branches : agy-100-codex -> (b1 -> b1a), b2
        ex = sqlite3.connect(self.ex_path)
        ex.execute("INSERT INTO delegation_requests VALUES ('/proj', 'b1', 'agy-100-codex', 'agy-100-codex', 1, 'recorded', ?, 0)", (json.dumps({'backend': 'codex'}),))
        ex.execute("INSERT INTO delegation_requests VALUES ('/proj', 'b1a', 'b1', 'agy-100-codex', 2, 'recorded', ?, 0)", (json.dumps({'backend': 'codex'}),))
        ex.execute("INSERT INTO delegation_requests VALUES ('/proj', 'b2', 'agy-100-codex', 'agy-100-codex', 1, 'recorded', ?, 0)", (json.dumps({'backend': 'codex'}),))
        ex.commit()
        ex.close()
        all_del = dh.query_history(self.state, self.gh_path, kind='delegations', limit=200, now=self.now)
        root_id = next(i['id'] for i in all_del['items'] if i['request_key'] == 'agy-100-codex')
        det = dh.query_history(self.state, self.gh_path, detail_id=root_id, now=self.now)
        order = [n['request_key'] for n in det['item']['chain']]
        self.assertLess(order.index('b1'), order.index('b1a'))
        self.assertLess(order.index('b1a'), order.index('b2'))


if __name__ == '__main__':
    unittest.main()
