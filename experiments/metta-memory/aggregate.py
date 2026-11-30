"""Agrège la sortie de run_eval.py (hors dépôt) en métriques globales, sans aucun texte de session."""
import json
import sys

SEM = {'interdit', 'decision', 'consigne', 'correction', 'question_ouverte', 'incertain', 'fait'}


def main(path):
    rep = json.load(open(path, encoding='utf-8'))
    keys = list(next(iter(rep.values()))['contexts'])
    print('| contexte | rappel total | interdits+décisions | sémantique (hors id.) | identifiants protégés | inversions | tokens (méd.) |')
    print('|---|---|---|---|---|---|---|')
    for k in keys:
        tot = n = idn = idt = inv = sc = sn = ic = it = 0
        toks = []
        for sid, r in rep.items():
            c = r['contexts'][k]
            tot += c['correct']; n += c['n']; inv += c['inverse']
            a, b = c['ids_verbatim']; idn += a; idt += b
            toks.append(c['tok'])
            for cat, (ok, cnt, _) in c['by_cat'].items():
                if cat == '_sem':
                    sc += ok; sn += cnt
                if cat in ('interdit', 'decision', 'correction'):
                    ic += ok; it += cnt
        toks.sort()
        print('| %s | %d/%d (%.0f %%) | %d/%d | %d/%d | %.0f %% | %d | %d |' % (
            k, tot, n, 100.0 * tot / n, ic, it, sc, sn, 100.0 * idn / idt, inv, toks[len(toks) // 2]))
    for sid, r in rep.items():
        print(sid, 'parité (a)', r['parity_a'], 'parité micro', r.get('parity_micro'), 'règles (a)', r['rules_a'],
              'règles micro', r.get('rules_micro'), 'extraction', r['extract_a'], 'e', r.get('micro_e'), 'f', r.get('micro_f'),
              'moteur ref/metta s', r['engine_s_reference'], r['engine_s_metta'])


if __name__ == '__main__':
    main(sys.argv[1])
