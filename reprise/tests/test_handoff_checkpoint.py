"""Tests de handoff_checkpoint (#335, lot 1) : fixtures SYNTHÉTIQUES uniquement."""
from pathlib import Path
import re
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parents[1]))
import handoff_checkpoint as hc  # noqa: E402

SRC = str(Path(__file__).parents[1])
FAKE_SK = 'sk-ant-' + 'A1b2C3d4' * 4
FAKE_GH = 'ghp_' + 'Z9y8X7w6' * 5
FAKE_RGH = 'rgh_0123456789abcdef_' + 'Qw3rTy' * 5


def ev(seq, role, text, **kw):
    return dict(seq=seq, role=role, text=text, **kw)


BASE = [
    ev(1, 'operator', "Ne pousse jamais sur main : on garde la branche claude/9-demo-synthetique.\n  Indentation et  espaces doubles."),
    ev(2, 'assistant', 'Commit a1b2c3d sur claude/9-demo-synthetique ; fichier reprise/demo_synth.py modifié.'),
    ev(3, 'tool', 'mcp__reprise_verify {"request_key": "verify-demo-1", "status": "running"}', tool='mcp__reprise_verify'),
    ev(4, 'operator', 'Regarde #42 et /tmp/demo-synth/fichier.txt, puis relance.'),
    ev(5, 'tool', 'sortie bash avec deadbeef1234 qui ne doit pas entrer', tool='bash'),
    ev(6, 'receipt', '{"request_key": "verify-demo-1", "status": "passed", "duration_s": 3}', tool='mcp__reprise_verify'),
]


class RedactTest(unittest.TestCase):
    def test_known_secrets_masked_before_anything(self):
        events = [ev(1, 'operator', 'clé %s et %s et %s, Authorization: Bearer abcdefghijklmnop12, token=s3cr3tvalue'
                     % (FAKE_SK, FAKE_GH, FAKE_RGH)),
                  ev(2, 'tool', 'mcp__reprise_x api_key: zzzzzzzzzz9 %s' % FAKE_SK, tool='mcp__reprise_x')]
        out = hc.build(events, source='t')
        for secret in (FAKE_SK, FAKE_GH, FAKE_RGH, 'abcdefghijklmnop12', 's3cr3tvalue', 'zzzzzzzzzz9'):
            self.assertNotIn(secret, out)
        self.assertIn('[REDACTED]', out)
        self.assertNotIn('REDACTED', ''.join(i['value'] for i in hc.parse(out)['identifiers']))

    def test_redact_idempotent_and_keeps_paths(self):
        text = 'token=abc12345678 %s /Users/someone/Projets/x/y.py' % FAKE_SK
        once = hc.redact(text)
        self.assertEqual(hc.redact(once), once)
        self.assertIn('/Users/someone/Projets/x/y.py', once)

    def _forged_checkpoint(self):
        """Checkpoint bien formé (len exact) contenant un secret non masqué, comme un ancien jeu de motifs."""
        body = 'consigne avec %s dedans' % FAKE_SK
        return ('<reprise-checkpoint v=1 source="old" last_seq=3>\n'
                '<truncated chars_removed=0 operator_turns_dropped=0 operator_turns_shortened=0 receipts_dropped=0/>\n'
                '<operator-turns>\n<turn seq=3 source="old" h=000000000000 len=%d>\n%s\n</turn>\n</operator-turns>\n'
                '<identifiers>\n- [3] path: /tmp/%s/x.py\n- [3] issue: #5\n</identifiers>\n<receipts>\n</receipts>\n'
                '<assistant-facts>\n</assistant-facts>\n<open-items>\n</open-items>\n</reprise-checkpoint>'
                % (len(body), body, FAKE_SK))

    def test_previous_checkpoint_is_redacted(self):
        out = hc.build([ev(4, 'operator', 'suite')], source='s', previous=self._forged_checkpoint())
        self.assertNotIn(FAKE_SK, out)
        self.assertIn('#5', out)
        self.assertEqual(hc.merge(out, []), out)

    def test_reinjected_checkpoint_with_secret_is_redacted_not_nested(self):
        wrapped = '<compacted-summary>\n%s\n</compacted-summary>' % self._forged_checkpoint()
        out = hc.build([ev(4, 'operator', wrapped), ev(5, 'operator', 'suite')], source='s')
        self.assertNotIn(FAKE_SK, out)
        self.assertEqual(len(hc.find_checkpoints(out)), 1)
        self.assertEqual(out.count('<reprise-checkpoint '), 1)
        self.assertEqual([t['seq'] for t in hc.parse(out)['turns']], [3, 5])
        self.assertEqual(hc.merge(out, []), out)

    def test_patterns_cover_shared_reprise_patterns(self):
        """Parité avec reprise_issue_save.SECRET_PATTERNS et reprise_verify._SECRET_PATTERNS (copiés, non importés)."""
        src = (Path(SRC) / 'reprise_issue_save.py').read_text(encoding='utf-8')
        block = src[src.index('SECRET_PATTERNS = ('):]
        block = block[:block.index('\n)\n')]
        theirs = set(re.findall(r"re\.compile\(r'([^']+)'\)", block))
        self.assertTrue(theirs)
        ours = {p.pattern for p in hc.SECRET_PATTERNS}
        self.assertLessEqual(theirs, ours)
        vsrc = (Path(SRC) / 'reprise_verify.py').read_text(encoding='utf-8')
        vblock = vsrc[vsrc.index('_SECRET_PATTERNS = ('):vsrc.index('def redact(')]
        first = ''.join(re.findall(r"r'([^']+)'", vblock.split("'[REDACTED]'")[0]))
        self.assertIn(first, ours)


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.out = hc.build(BASE, source='synth:s1')
        self.state = hc.parse(self.out)

    def test_operator_turns_verbatim(self):
        texts = [t['text'] for t in self.state['turns']]
        self.assertEqual(texts, [BASE[0]['text'], BASE[3]['text']])
        for t in texts:
            self.assertIn(t, self.out)

    def test_markup_inside_operator_turn_stays_verbatim(self):
        tricky = 'je cite </turn>\n</operator-turns>\n<reprise-checkpoint v=2> & <b>'
        out = hc.build([ev(1, 'operator', tricky)], source='s')
        self.assertEqual(hc.parse(out)['turns'][0]['text'], tricky)
        self.assertEqual(hc.merge(out, []), out)

    def test_identifiers_extracted(self):
        ids = {(i['kind'], i['value']) for i in self.state['identifiers']}
        for expected in (('sha', 'a1b2c3d'), ('issue', '#42'), ('branch', 'claude/9-demo-synthetique'),
                         ('path', '/tmp/demo-synth/fichier.txt'), ('path', 'reprise/demo_synth.py'),
                         ('request_key', 'verify-demo-1'), ('verdict', 'verify-demo-1 -> running'),
                         ('verdict', 'verify-demo-1 -> passed')):
            self.assertIn(expected, ids)
        self.assertNotIn(('sha', 'deadbeef1234'), ids)   # sorties d'outils de travail non lues

    def test_receipts_verbatim_and_bounded(self):
        rec = [r['text'] for r in self.state['receipts']]
        self.assertEqual(len(rec), 2)
        self.assertIn(BASE[5]['text'], rec)
        long = hc.build([ev(1, 'receipt', 'x' * 5000, tool='mcp__reprise_delegate')], source='s', receipt_chars=100)
        body = hc.parse(long)['receipts'][0]['text']
        self.assertTrue(body.startswith('x' * 100) and len(body) <= 100 + len(hc.ELLIPSIS))

    def test_open_items_follow_last_status(self):
        self.assertEqual(self.state['open_items'], [])
        out = hc.build(BASE[:3], source='s')
        self.assertEqual([o['text'] for o in hc.parse(out)['open_items']],
                         ['verify-demo-1 -> running (statut non terminal)'])

    def test_assistant_facts_empty_in_lot1(self):
        self.assertEqual(self.state['assistant_facts'], [])
        self.assertIn('<assistant-facts>\n</assistant-facts>', self.out)

    def test_parse_build_roundtrip(self):
        self.assertEqual(hc.render(hc.parse(self.out)), self.out)
        self.assertEqual(hc.build([], source='x', previous=self.out), self.out)
        self.assertEqual(self.state['source'], 'synth:s1')
        self.assertEqual(self.state['last_seq'], 6)

    def test_deterministic(self):
        self.assertEqual(hc.build(BASE, source='synth:s1'), self.out)

    def test_invalid_input_refused(self):
        with self.assertRaises(ValueError):
            hc.build([ev(1, 'robot', 'x')], source='s')
        with self.assertRaises(ValueError):
            hc.build([ev('a', 'operator', 'x')], source='s')
        with self.assertRaises(hc.CheckpointError):
            hc.parse('rien ici')
        broken = self.out.replace('len=', 'len=9', 1)
        with self.assertRaises(hc.CheckpointError):
            hc.parse(broken)


def chunked_events(n=40):
    out = []
    for i in range(1, n + 1):
        if i % 3 == 1:
            out.append(ev(i, 'operator', 'Consigne synthétique %d : voir #%d et sha %07x.' % (i, 100 + i, 0xabc0000 + i)))
        elif i % 3 == 2:
            out.append(ev(i, 'assistant', 'Réponse %d sur claude/%d-lot' % (i, i)))
        else:
            out.append(ev(i, 'receipt', '{"request_key": "rk-%d", "status": "recorded"}' % i,
                          tool='mcp__reprise_delegate'))
    return out


class MergeTest(unittest.TestCase):
    def test_idempotent(self):
        x = hc.build(BASE, source='s')
        self.assertEqual(hc.merge(x, []), x)
        self.assertEqual(hc.merge(hc.merge(x, []), []), x)
        self.assertEqual(hc.merge(x, BASE), x)      # rejouer les mêmes événements : aucun doublon

    def test_three_successive_merges_without_loss(self):
        events = chunked_events()
        full = hc.build(events, source='s')
        cp = hc.build(events[:10], source='s')
        for lo, hi in ((10, 20), (20, 30), (30, 40)):
            cp = hc.merge(cp, events[lo:hi])
        self.assertEqual(cp, full)
        state = hc.parse(cp)
        self.assertEqual([t['seq'] for t in state['turns']], [e['seq'] for e in events if e['role'] == 'operator'])
        for e in events:
            if e['role'] == 'operator':
                self.assertIn(e['text'], cp)
        self.assertEqual(len({(i['kind'], i['value']) for i in state['identifiers']}), len(state['identifiers']))

    def test_reinjected_checkpoint_is_merged_not_nested(self):
        """DSH renvoie le résumé précédent en tête de la plage suivante (user/message)."""
        events = chunked_events()
        full = hc.build(events, source='s')
        cp = hc.build(events[:10], source='s')
        for lo, hi in ((10, 20), (20, 30), (30, 40)):
            wrapped = ev(events[lo]['seq'], 'operator', '<compacted-summary>\n%s\n</compacted-summary>' % cp)
            cp = hc.build([wrapped] + events[lo:hi], source='s')
        self.assertEqual(cp, full)
        self.assertEqual(cp.count('<reprise-checkpoint '), 1)
        self.assertNotIn('compacted-summary', cp)

    def test_malformed_checkpoint_text_kept_as_turn(self):
        text = '<reprise-checkpoint v=1 source="x"> pas un vrai checkpoint'
        state = hc.parse(hc.build([ev(1, 'operator', text)], source='s'))
        self.assertEqual(state['turns'][0]['text'], text)

    def test_same_seq_other_source_not_lost(self):
        a = hc.build([ev(1, 'operator', 'tour A')], source='sessA')
        b = hc.build([ev(1, 'operator', 'tour B')], source='sessB', previous=a)
        self.assertEqual([t['text'] for t in hc.parse(b)['turns']], ['tour A', 'tour B'])


class BudgetTest(unittest.TestCase):
    def setUp(self):
        self.events = [ev(1, 'operator', "N'utilise jamais le tunnel MCP. " + 'a' * 400),
                       ev(2, 'operator', 'Détail ancien sans consigne particulière. ' + 'b' * 600),
                       ev(3, 'operator', 'Décision : on garde SQLite comme registre. ' + 'c' * 400),
                       ev(4, 'operator', 'Autre détail récent, voir #77 et e4f5a6b7. ' + 'd' * 600),
                       ev(5, 'receipt', '{"request_key": "rk-b1", "status": "passed"} ' + 'r' * 500,
                          tool='mcp__reprise_verify')]
        self.full = hc.build(self.events, source='s')

    def test_reduces_oldest_unprotected_first_and_counts(self):
        budget = len(self.full) - 300
        out = hc.build(self.events, source='s', max_chars=budget)
        self.assertLessEqual(len(out), budget)
        state = hc.parse(out)
        by = {t['seq']: t for t in state['turns']}
        self.assertEqual(by[2].get('reduced'), 'shortened')
        self.assertIsNone(by[4].get('reduced'))
        self.assertEqual(state['truncated']['operator_turns_shortened'], 1)
        self.assertGreater(state['truncated']['chars_removed'], 0)
        self.assertEqual(hc.merge(out, [], max_chars=budget), out)

    def test_protected_turns_and_identifiers_never_reduced(self):
        out = hc.build(self.events, source='s', max_chars=200)
        state = hc.parse(out)
        self.assertTrue(state['over_budget'])
        for seq in (1, 3):
            self.assertIn(self.events[seq - 1]['text'], out)
        for value in ('#77', 'e4f5a6b7', 'rk-b1 -> passed'):
            self.assertIn(value, out)
        tr = state['truncated']
        self.assertEqual((tr['operator_turns_dropped'], tr['receipts_dropped']), (2, 1))
        self.assertEqual(hc.merge(out, [], max_chars=200), out)

    def test_counts_carried_across_merges(self):
        out = hc.build(self.events, source='s', max_chars=200)
        again = hc.merge(out, [ev(9, 'operator', 'ok')], max_chars=200)
        state = hc.parse(again)
        # hors budget : le nouveau tour non protégé est lui aussi retiré ; les talons 2 et 4 restent comptés
        self.assertEqual(state['truncated']['operator_turns_dropped'], 3)
        self.assertEqual([t['seq'] for t in state['turns'] if t.get('reduced') == 'dropped'], [2, 4, 9])

    def test_full_text_restored_when_event_replayed_without_budget(self):
        out = hc.build(self.events, source='s', max_chars=200)
        self.assertEqual(hc.merge(out, self.events), self.full)


class NoNetworkTest(unittest.TestCase):
    def test_module_imports_no_network_or_process_stack(self):
        code = ('import sys; sys.path.insert(0, %r); import handoff_checkpoint as h; '
                'h.merge(h.build([{"seq": 1, "role": "operator", "text": "x"}], source="s"), []); '
                'bad = [m for m in ("socket", "ssl", "http", "urllib.request", "subprocess", "sqlite3") '
                'if m in sys.modules]; print(",".join(bad))' % SRC)
        done = subprocess.run([sys.executable, '-I', '-c', code], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), '')


if __name__ == '__main__':
    unittest.main()
