"""Score d'un second jeu de questions (tenu à part) sur les contextes déjà produits par run_eval.py."""
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from recall_grid import score  # noqa: E402


def main(corpus, questions):
    Q = json.load(open(questions, encoding='utf-8'))
    tot = {}
    for sid, qs in Q.items():
        for path in glob.glob(os.path.join(corpus, 'contexts', sid + '.*.txt')):
            kind = os.path.basename(path)[len(sid) + 1:-4]
            rows = score(qs, open(path, encoding='utf-8').read())
            t = tot.setdefault(kind, [0, 0])
            t[0] += sum(v == 'correct' for v in rows.values())
            t[1] += len(rows)
    for kind, (ok, n) in sorted(tot.items()):
        print('| %s | %d/%d |' % (kind, ok, n))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
