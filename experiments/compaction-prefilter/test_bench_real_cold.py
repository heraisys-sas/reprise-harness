"""Banc à froid (bench_real_cold.py) sur un corpus 100 % synthétique, sans modèle ni PCC."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import bench_real_cold as B  # noqa: E402


def _event(seq, kind, text):
    if kind == 'user':
        return {'seq': seq, 'type': 'user/message',
                'data': {'source': {'kind': 'user'}, 'content': [{'type': 'text', 'text': text}]}}
    return {'seq': seq, 'type': 'assistant/message',
            'data': {'message': {'content': [{'type': 'text', 'text': text}]}}}


def _corpus(root):
    events = [_event(1, 'user', 'Ne jamais pousser sur main. Travaille sur claude/9-demo-synthetique.'),
              _event(2, 'assistant', 'Les tests passent : Ran 12 tests OK. Commit ea8ab7c poussé.'),
              _event(3, 'assistant', "D'accord, je continue."),
              _event(4, 'assistant', 'Blocage : HTTP 429 sur la route, quota_blocked jusqu’à 18h.'),
              {'seq': 5, 'type': 'compaction/summary', 'data': {'shadowedSeqs': [1, 2, 3, 4], 'summary': []}}]
    raw = root / 'raw'
    raw.mkdir(parents=True)
    with open(raw / 's1.jsonl', 'w', encoding='utf-8') as fh:
        fh.write(json.dumps({'sessionId': 'synthetique'}) + '\n')
        for e in events:
            fh.write(json.dumps(e, ensure_ascii=False) + '\n')
    (root / 'picked.json').write_text(json.dumps([{'id': 'S1', 'f': 's1.jsonl'}]))
    (root / 'questions.json').write_text(json.dumps({'S1': [
        {'id': 'q1', 'g': ['jamais pousser sur main']}, {'id': 'q2', 'verbatim': ['claude/9-demo-synthetique']}]}))
    (root / 'heldout.json').write_text(json.dumps({'S1': [{'id': 'h1', 'g': ['http 429']}]}))


class BenchRealColdTest(unittest.TestCase):
    def test_none_instant_end_to_end_without_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'corpus'
            _corpus(root)
            out = Path(tmp) / 'out.json'
            with mock.patch.object(B, 'ROOT', Path(tmp) / 'ailleurs'), \
                    mock.patch('sys.stdout'):
                self.assertEqual(B.main(['--corpus', str(root), '--out', str(out), '--arms', 'none-instant']), 0)
            report = json.loads(out.read_text())
            s1 = report['sessions']['S1']['none-instant']
            self.assertEqual(s1['questions'], {'correct': 2, 'inverse': 0, 'total': 2})
            self.assertEqual(s1['heldout']['correct'], 1)       # faits du pré-filtre #406, sans modèle
            self.assertIsNone(s1['extract'])                    # aucun appel d'extraction

    def test_pcc_arms_skipped_without_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'corpus'
            _corpus(root)
            out = Path(tmp) / 'out.json'
            with mock.patch.object(B, 'ROOT', Path(tmp) / 'ailleurs'), mock.patch('sys.stdout'):
                B.main(['--corpus', str(root), '--out', str(out), '--arms', 'pcc-full,pcc-share'])
            report = json.loads(out.read_text())
            self.assertIn('#324', report['skipped']['pcc-full'])
            self.assertNotIn('pcc-full', report['sessions']['S1'])

    def test_out_inside_repo_refused(self):
        with self.assertRaises(SystemExit), mock.patch('sys.stderr'):
            B.main(['--corpus', '/nonexistent', '--out', str(B.ROOT / 'results.json')])

    def test_maxent_patch_restores_prioritize_jobs(self):
        scorer = B.MaxEntScorer.__new__(B.MaxEntScorer)
        scorer.p_dense = lambda texts: [0.9 for _ in texts]
        original = B.hp.prioritize_jobs
        seen = {}

        def spy(jobs, events=None, *, mode='hybrid', p_text_map=None, noise_floor=0.08):
            seen['p'] = p_text_map
            return jobs, []
        with mock.patch.object(B.hp, 'prioritize_jobs', spy):
            with scorer.patched():
                B.hp.prioritize_jobs([('texte', [(1, 'texte')])])
            self.assertIs(B.hp.prioritize_jobs, spy)
        self.assertEqual(seen['p'], {'job:0': 0.9})
        self.assertIs(B.hp.prioritize_jobs, original)


if __name__ == '__main__':
    unittest.main()
