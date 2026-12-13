"""Parité (e)/(f) sur tours SYNTHÉTIQUES avec un AFM simulé (aucun appel réel)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import microq as Q  # noqa: E402
from engine_pilot import drive_metta  # noqa: E402

UNITS = [
    (1, 'operateur', 'Ne jamais pousser directement sur main, passe par une MR vers dev.'),
    (2, 'assistant', 'Compris, je passe par dev.'),
    (3, 'operateur', 'go'),
    (4, 'operateur', 'Active le mode écriture pour la route borealis dès maintenant.'),
    (5, 'operateur', "Finalement n'active pas le mode écriture pour la route borealis."),
    (6, 'operateur', 'Le reçu req-atlas-42 est-il confirmé ? je ne sais pas si le tour distant a fini.'),
]


class FakeAFM:
    calls = hits = 0
    seconds = 0.0

    def ask(self, schema, instructions, text):
        self.calls += 1
        if schema == 'contradict.schema.json':
            return {'contradicts': 'borealis' in text}
        t = text.lower()
        return {'interdit': 'jamais' in t or "n'active pas" in t, 'decision': 'active' in t, 'consigne': 'mr' in t,
                'correction': 'finalement' in t, 'question_ouverte': '?' in t, 'incertain': 'confirm' in t,
                'negated': 'jamais' in t or "n'" in t}


def main():
    a, b = FakeAFM(), FakeAFM()
    fp = Q.drive_python(UNITS, 's1', a)
    fm = drive_metta(UNITS, 's1', b)
    norm = lambda r: (r[0], r[1], sorted(r[2]), {k: sorted(v) if isinstance(v, set) else v for k, v in r[3].items()})
    assert norm(fp) == norm(fm), (norm(fp), norm(fm))
    assert a.calls == b.calls, (a.calls, b.calls)
    print('parité OK', 'appels', a.calls, 'faits', len(fp[0]), 'opp', fp[2], 'remplacés', fp[3]['superseded'])


if __name__ == '__main__':
    main()
