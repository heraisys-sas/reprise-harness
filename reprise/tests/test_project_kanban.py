"""#418 : kanban des issues en lecture seule (colonnes = étapes, filtre = phase)."""
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import project_commands
import project_kanban as pk
import project_workflow as pw

STEPS = pw.DEFAULT_CYCLE_TEMPLATE['steps']
PHASES = pw.DEFAULT_PROJECT_TEMPLATE['phases']


def issue(number, *labels, title='t'):
    return {'number': number, 'title': title, 'node_id': f'N{number}', 'html_url': f'https://x/{number}',
            'labels': [{'name': name} for name in labels]}


def pull(number, head, body='', sha='s'):
    return {'number': number, 'head': {'ref': head, 'sha': sha}, 'body': body, 'draft': False}


class BoardTests(unittest.TestCase):
    def board(self, issues, pulls=(), **kwargs):
        return pk.build_board(issues, list(pulls), STEPS, PHASES, **kwargs)

    def column(self, board, sid):
        return [card['number'] for card in next(c for c in board['columns'] if c['id'] == sid)['cards']]

    def test_columns_follow_cycle_steps_and_unlabelled_issue_is_unclassified(self):
        board = self.board([issue(1, 'etape:execution', 'agent:claude', 'work:active'), issue(2)])
        self.assertEqual([c['id'] for c in board['columns']], [s['id'] for s in STEPS] + [pk.UNCLASSIFIED])
        self.assertEqual(self.column(board, 'execution'), [1])
        self.assertEqual(self.column(board, pk.UNCLASSIFIED), [2])
        card = board['columns'][4]['cards'][0]
        self.assertEqual((card['agent'], card['work']), (['claude'], ['active']))
        self.assertEqual(board['writes'], 0)

    def test_phase_filter_hides_other_phases(self):
        board = self.board([issue(1, 'etape:revue', 'phase:mvp'), issue(2, 'etape:revue', 'phase:cadrage'), issue(3)],
                           phase='mvp')
        self.assertEqual(self.column(board, 'revue'), [1])
        self.assertEqual(board['hidden_by_phase'], 2)
        with self.assertRaises(ValueError):
            self.board([], phase='inconnue')

    def test_divergent_signals_warn_without_moving(self):
        board = self.board([issue(7, 'etape:specification'), issue(8, 'etape:veille', 'etape:revue'),
                            issue(9, 'etape:nope'), issue(10, 'etape:execution')],
                           [pull(50, 'claude/7-spec'), pull(51, 'x', body='Closes #10')])
        cards = {card['number']: card for column in board['columns'] for card in column['cards']}
        self.assertEqual(cards[7]['step'], 'specification')                 # pas de déplacement automatique
        self.assertIn('PR ouverte', cards[7]['warnings'][0]['message'])
        self.assertEqual(self.column(board, pk.UNCLASSIFIED), [8, 9])
        self.assertTrue(all(w['code'] == 'label_signaux_divergents' for c in cards.values() for w in c['warnings']))
        self.assertEqual(cards[10]['warnings'], [])                        # PR à l'exécution : cohérent
        self.assertEqual([p['number'] for p in cards[10]['pulls']], [51])

    def test_unread_signals_are_declared(self):
        board = self.board([issue(1)])
        self.assertEqual(board['unread'], ['linked_branches', 'claim'])
        card = board['columns'][-1]['cards'][0]
        self.assertEqual((card['linked_branches'], card['claim']), (None, 'non lu'))

    def test_repo_from_origin(self):
        self.assertEqual(pk.repo_from_origin('https://github.com/heraisys-sas/reprise-harness.git'), 'heraisys-sas/reprise-harness')
        self.assertEqual(pk.repo_from_origin('git@github.com:o/r.git'), 'o/r')
        for bad in (None, '', 'https://gitlab.com/o/r', 'https://github.com.evil/o/r'):
            with self.assertRaises(ValueError):
                pk.repo_from_origin(bad)


class ReadTests(unittest.TestCase):
    def test_reads_only_with_get_and_deep_mode_reads_claims(self):
        calls = []
        comments = [{'body': '<!-- agent-claim: claude 2026-12-11T10:00Z branch=claude/3-x -->'}]

        def fetch(path):
            calls.append(path)
            if '/issues?state=open' in path:
                return [issue(3, 'etape:execution'), {'number': 60, 'pull_request': {}, 'labels': []}]
            if '/pulls?state=open' in path:
                return [pull(60, 'claude/3-x', sha='abc')]
            if path.endswith('/comments?per_page=100'):
                return comments
            raise AssertionError(path)

        board = pk.read_board(fetch, 'o/r', STEPS, PHASES, deep=True, ci_state=lambda sha: 'success',
                              linked_branches=lambda node: ['claude/3-x'])
        card = next(c for col in board['columns'] for c in col['cards'])
        self.assertEqual((card['number'], card['pulls'][0]['ci'], card['linked_branches']), (3, 'success', ['claude/3-x']))
        self.assertEqual(card['claim'], {'agent': 'claude', 'at': '2026-12-11T10:00Z', 'branch': 'claude/3-x'})
        self.assertEqual(board['unread'], [])
        self.assertEqual(len(calls), 3)

    def test_pagination_is_bounded_and_flagged(self):
        page = [issue(n) for n in range(100)]
        board = pk.read_board(lambda path: page if 'issues' in path else [], 'o/r', STEPS, PHASES)
        self.assertTrue(board['truncated'])


class MoveTests(unittest.TestCase):
    ALLOWED = [s['id'] for s in STEPS]

    def test_proposal_lists_add_and_remove_and_refuses_unknown_target(self):
        proposal = pk.propose_move(issue(4, 'etape:revue', 'agent:claude'), 'etape', 'integration', self.ALLOWED)
        self.assertEqual((proposal['add'], proposal['remove']), (['etape:integration'], ['etape:revue']))
        with self.assertRaises(ValueError):
            pk.propose_move(issue(4), 'etape', 'inconnue', self.ALLOWED)

    def test_confirmed_move_writes_add_then_remove_and_stale_proposal_is_refused(self):
        state = {'labels': ['etape:revue']}
        writes = []
        get = lambda n: issue(n, *state['labels'])
        proposal = pk.propose_move(get(4), 'etape', 'integration', self.ALLOWED)
        done = pk.apply_move(get, lambda n, labels: writes.append(('add', labels)),
                             lambda n, name: writes.append(('remove', name)), 4, 'etape', 'integration',
                             self.ALLOWED, proposal['sha256'])
        self.assertEqual(writes, [('add', ['etape:integration']), ('remove', 'etape:revue')])
        self.assertEqual(done['writes'], writes)
        state['labels'] = ['etape:verification']
        with self.assertRaises(ValueError):
            pk.apply_move(get, None, None, 4, 'etape', 'integration', self.ALLOWED, proposal['sha256'])

    def test_same_target_is_a_no_op(self):
        get = lambda n: issue(n, 'etape:revue')
        proposal = pk.propose_move(get(4), 'etape', 'revue', self.ALLOWED)
        done = pk.apply_move(get, None, None, 4, 'etape', 'revue', self.ALLOWED, proposal['sha256'])
        self.assertEqual(done['writes'], [])


class PolicyTests(unittest.TestCase):
    def test_reprise_gh_accepts_kanban_labels_and_refuses_others(self):
        import reprise_gh
        for good in ('etape:revue', 'phase:mvp', 'agent:claude', 'work:active'):
            self.assertTrue(reprise_gh.issue_label_ok(good), good)
        for bad in ('bug', 'etape:', 'etape:Revue', 'phase:../x', 'priority:high'):
            self.assertFalse(reprise_gh.issue_label_ok(bad), bad)
        self.assertIsNone(reprise_gh._label_refusal('issue.label', '/repos/o/r/issues/3/labels', {'labels': ['etape:revue']}))
        self.assertEqual(reprise_gh._label_refusal('issue.label', '/repos/o/r/issues/3/labels', {'labels': ['bug']}),
                         'label_prefix')


class CliTests(unittest.TestCase):
    def test_project_kanban_uses_project_origin_and_reprise_gh_reads(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            repo = base / 'repo'
            subprocess.run(['git', 'init', '-q', str(repo)], check=True)
            subprocess.run(['git', '-C', str(repo), 'remote', 'add', 'origin', 'https://github.com/o/r.git'], check=True)
            seen = []

            def fake_request(actor, method, path, body=None, op=None, repo=None, **kwargs):
                seen.append((actor, method, op, repo))
                return 200, ([issue(5, 'etape:revue')] if '/issues?' in path else [])

            out = io.StringIO()
            with patch.dict('os.environ', {'REPRISE_STATE': str(base / 'state')}), \
                    patch('reprise_gh.request', side_effect=fake_request), redirect_stdout(out):
                self.assertEqual(project_commands.main(base, ['project-create', '--name', 'A', '--root', str(repo),
                                                               '--source', str(repo)]), 0)
                project = json.loads(out.getvalue().splitlines()[-1])['project']['id']
                self.assertEqual(project_commands.main(base, ['project-kanban', '--project-id', project]), 0)
            board = json.loads(out.getvalue().splitlines()[-1])
            self.assertEqual((board['repo'], board['columns'][6]['cards'][0]['number']), ('o/r', 5))
            self.assertTrue(seen and all(item == ('operator', 'GET', 'read', 'o/r') for item in seen))

    def test_project_kanban_rejects_unknown_phase_before_github_and_captures_warnings(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            repo = base / 'repo'
            subprocess.run(['git', 'init', '-q', str(repo)], check=True)
            subprocess.run(['git', '-C', str(repo), 'remote', 'add', 'origin', 'https://github.com/o/r.git'], check=True)
            seen = []

            def fake_request(actor, method, path, body=None, op=None, repo=None, **kwargs):
                seen.append(path)
                sys.stderr.write('reprise gh : politique v1 detectee\n')
                return 200, []

            out = io.StringIO()
            err = io.StringIO()
            with patch.dict('os.environ', {'REPRISE_STATE': str(base / 'state')}), \
                    patch('reprise_gh.request', side_effect=fake_request), \
                    redirect_stdout(out), patch('sys.stderr', err):
                self.assertEqual(project_commands.main(base, ['project-create', '--name', 'A', '--root', str(repo),
                                                               '--source', str(repo)]), 0)
                project = json.loads(out.getvalue().splitlines()[-1])['project']['id']
                self.assertEqual(project_commands.main(base, ['project-kanban', '--project-id', project,
                                                               '--phase', 'inexistante']), 1)
                self.assertEqual(seen, [])
                self.assertEqual(project_commands.main(base, ['project-kanban', '--project-id', project]), 0)
            board = json.loads(out.getvalue().splitlines()[-1])
            self.assertEqual(board['warnings'], ['reprise gh : politique v1 detectee'])


if __name__ == '__main__':
    unittest.main()
