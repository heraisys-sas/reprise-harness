"""#723 : livraisons à vérifier et issues reprises par un autre agent."""
import contextlib
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

HELPERS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HELPERS))
import delegation_report
import delivery_signals as ds
import reprise_gh

NOW = 1_798_000_000
HOUR, DAY = 3600, 86400
CANARY = 'canari-secret-7f3a'


class DeliverySignalsTests(unittest.TestCase):
    def setUp(self):
        self.pulls, self.events, self.comments, self.files = [], [], [], {}
        self.paths = []

    def pull(self, number, title, *, ago, branch='claude/divers', body='', files=('reprise/a.py',), merged=True):
        when = ds._stamp(NOW - ago)
        self.pulls.append({'number': number, 'title': title, 'body': body, 'head': {'ref': branch},
                           'merged_at': when if merged else None, 'updated_at': when})
        self.files[number] = files

    def event(self, issue, kind, ago):
        self.events.append({'event': kind, 'issue': {'number': issue}, 'created_at': ds._stamp(NOW - ago)})

    def marker(self, issue, text, ago):
        self.comments.append({'issue_url': 'https://api.github.com/repos/o/r/issues/%d' % issue,
                              'created_at': ds._stamp(NOW - ago), 'body': '%s\n%s' % (text, CANARY)})

    def claim(self, issue, agent, ago, branch='b'):
        self.marker(issue, '<!-- agent-claim: %s 2026-12-01T10:00Z branch=%s -->' % (agent, branch), ago)

    def fetch(self, path):
        self.paths.append(path)
        page = int(re.search(r'[?&]page=(\d+)', path).group(1))
        if '/files' in path:
            items = [{'filename': name} for name in self.files[int(path.split('/')[5])]]
        else:
            items = (self.events if '/events' in path else self.comments if '/comments' in path
                     else sorted(self.pulls, key=lambda p: p['updated_at'], reverse=True))
        return items[(page - 1) * 100:page * 100]

    def read(self, days=30):
        return ds.read(self.fetch, 'o/r', NOW, days)

    def flagged(self):
        return {item['pull']: (item['fixed_by'], item['reopened']) for item in self.read()['to_check']}

    def test_linked_fix_is_flagged(self):
        self.pull(1, 'feat: export (#10)', ago=9 * DAY)
        self.pull(2, 'fix: export vide (#10)', ago=8 * DAY)                      # même issue
        self.pull(3, 'feat: import', ago=9 * DAY, files=('reprise/b.py',))
        self.pull(4, 'Corriger la lecture', ago=8 * DAY, body='Suite de #3.', files=('reprise/b.py',))  # cite la PR
        self.assertEqual(self.flagged(), {1: ([2], []), 3: ([4], [])})

    def test_planned_rewrite_late_or_unrelated_fix_is_not_flagged(self):
        self.pull(1, 'feat: export (#10)', ago=20 * DAY)
        self.pull(2, 'refactor: découper en modules (#10)', ago=19 * DAY)        # restructuration
        self.pull(3, 'fix: autre sujet (#11)', ago=19 * DAY)                     # autre issue
        self.pull(4, 'fix: autre fichier (#10)', ago=18 * DAY, files=('reprise/z.py',))
        self.pull(5, 'fix: document (#10)', ago=18 * DAY, files=('docs/a.md',))
        self.pull(6, 'fix: tardif (#10)', ago=12 * DAY)                          # plus de 7 jours
        self.pull(7, 'fix: abandonné (#10)', ago=19 * DAY, merged=False)
        self.assertNotIn(1, self.flagged())

    def test_shared_documentation_is_not_a_link(self):
        self.pull(1, 'feat: export (#10)', ago=9 * DAY, files=('CHANGELOG.md', 'reprise/a.py'))
        self.pull(2, 'fix: autre (#10)', ago=8 * DAY, files=('CHANGELOG.md', 'reprise/z.py'))
        self.assertEqual(self.flagged(), {})

    def test_reopened_issue_is_flagged(self):
        self.pull(1, 'Résidence', ago=9 * DAY, branch='lead/10-residence')
        self.event(10, 'closed', 9 * DAY - 60)
        self.event(10, 'reopened', 8 * DAY)
        self.assertEqual(self.flagged(), {1: ([], [10])})

    def test_author_is_named_only_when_a_single_agent_held_the_issue(self):
        for issue, agents in ((10, ('chatgpt',)), (20, ('codex', 'lead')), (30, ())):
            self.pull(issue + 1, 'feat (#%d)' % issue, ago=9 * DAY, branch='codex/%d-x' % issue)
            self.pull(issue + 2, 'fix (#%d)' % issue, ago=8 * DAY, branch='codex/%d-y' % issue)
            for rank, agent in enumerate(agents):
                self.claim(issue, agent, 12 * DAY - rank * 2 * DAY)
        found = {item['pull']: (item['agent'], item['shared']) for item in self.read()['to_check']}
        self.assertEqual(found, {11: ('chatgpt', False), 21: (None, True), 31: (None, False)})

    def test_author_stays_unnamed_after_a_release_and_unknown_without_a_claim(self):
        self.pull(1, 'feat (#10)', ago=9 * DAY, branch='claude/10-x')
        self.pull(2, 'fix (#10)', ago=8 * DAY, branch='claude/10-y')
        self.claim(10, 'codex', 12 * DAY)
        self.marker(10, '<!-- agent-release: codex 2026-12-01T10:00Z -->', 11 * DAY)
        self.claim(10, 'claude', 10 * DAY)                                       # a pu continuer le travail
        self.pull(3, 'feat (#20)', ago=9 * DAY, branch='claude/20-x', files=('reprise/b.py',))
        self.pull(4, 'fix (#20)', ago=8 * DAY, branch='claude/20-y', files=('reprise/b.py',))
        found = {item['pull']: (item['agent'], item['shared']) for item in self.read()['to_check']}
        self.assertEqual(found, {1: (None, True), 3: (None, False)})
        self.assertEqual(self.read()['takeovers'], [])

    def test_takeover_needs_a_live_claim_of_another_agent(self):
        self.claim(1, 'codex', 5 * DAY, 'x')
        self.claim(1, 'claude', 5 * DAY - 2 * HOUR, 'y')                         # reprise
        self.claim(2, 'codex', 5 * DAY)
        self.marker(2, '<!-- agent-release: codex 2026-12-01T10:00Z -->', 5 * DAY - HOUR)
        self.claim(2, 'claude', 5 * DAY - 2 * HOUR)                              # libérée
        self.claim(3, 'codex', 5 * DAY)
        self.claim(3, 'claude', 4 * DAY)                                         # périmée à 24 h
        self.claim(4, 'codex', 5 * DAY)
        self.event(4, 'closed', 5 * DAY - HOUR)
        self.claim(4, 'claude', 5 * DAY - 2 * HOUR)                              # fermée entre les deux
        self.claim(5, 'codex', 5 * DAY)
        self.claim(5, 'codex', 5 * DAY - 2 * HOUR)                               # même agent
        self.claim(6, '...', 5 * DAY)                                            # gabarit recopié
        self.claim(6, 'claude', 5 * DAY - HOUR)
        found = self.read()['takeovers']
        self.assertEqual([(t['issue'], t['from'], t['to'], t['hours'], t['same_branch']) for t in found],
                         [(1, 'codex', 'claude', 2.0, False)])

    def test_claim_just_before_the_period_still_counts(self):
        self.claim(1, 'codex', 30 * DAY + HOUR)
        self.claim(1, 'claude', 30 * DAY - HOUR)
        self.assertEqual(len(self.read()['takeovers']), 1)

    def test_reading_stops_at_the_period_and_says_when_it_is_cut(self):
        for number in range(1, 251):
            self.pull(number, 'feat', ago=number * DAY)
        result = self.read()
        self.assertEqual((result['merged'], result['recent'], result['truncated']), (30, 6, False))
        self.assertEqual(sum('/pulls?' in path for path in self.paths), 1)
        with patch.object(ds, 'MAX_PAGES', 1):
            self.assertTrue(self.read(days=200)['truncated'])

    def test_output_has_no_title_comment_or_path(self):
        self.pull(1, 'feat %s (#10)' % CANARY, ago=9 * DAY, files=('reprise/%s.py' % CANARY,))
        self.pull(2, 'fix %s (#10)' % CANARY, ago=8 * DAY, files=('reprise/%s.py' % CANARY,))
        self.claim(1, 'codex', 5 * DAY)
        self.claim(1, 'claude', 5 * DAY - HOUR)
        result = self.read()
        text = '\n'.join(ds.render(result))
        self.assertIn('PR #1, agent inconnu : correctif #2', text)
        self.assertIn('#1 : codex, puis claude après 1,0 h, même branche', text)
        self.assertNotIn(CANARY, text + json.dumps(result))


class CommandTests(unittest.TestCase):
    def run_report(self, *argv):
        out = io.StringIO()
        with patch.object(delegation_report, 'report', return_value={'total': {'total': 0}}), \
                contextlib.redirect_stdout(out):
            self.assertEqual(delegation_report.main(HELPERS, ['--state', tempfile.gettempdir(), *argv]), 0)
        return out.getvalue()

    def test_github_is_read_only_on_request(self):
        with patch.object(reprise_gh, 'request', side_effect=AssertionError('réseau')) as request:
            self.assertNotIn('Livraisons', self.run_report())
        request.assert_not_called()

    def test_reads_are_audited_reads(self):
        with patch.object(reprise_gh, 'request', return_value=(200, [])) as request:
            self.assertIn('0 sur 0 PR', self.run_report('--deliveries', '--repo', 'o/r'))
        for call in request.call_args_list:
            self.assertEqual((call.args[1], call.kwargs['op']), ('GET', 'read'))

    def test_unreadable_github_keeps_the_rest_of_the_report(self):
        with patch.object(reprise_gh, 'request', side_effect=reprise_gh.GhError('hors ligne')):
            text = self.run_report('--deliveries', '--repo', 'o/r')
            data = json.loads(self.run_report('--deliveries', '--repo', 'o/r', '--json'))
        self.assertIn('Aucune délégation enregistrée.', text)
        self.assertIn('Livraisons à vérifier : non lues (hors ligne)', text)
        self.assertEqual(data['deliveries'], {'error': 'hors ligne'})


if __name__ == '__main__':
    unittest.main()
