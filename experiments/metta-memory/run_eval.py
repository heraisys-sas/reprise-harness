"""Évaluation du spike #328 sur un corpus HORS DÉPÔT (chemins fournis en argument).

Pour chaque session : brut, couche dialogue, natif DSH (dernier compaction/summary), extraction AFM globale (a),
compacteur de référence (SQL) et MeTTa sur (a), puis bras micro-questions (e) MeTTa pilote / (f) Python.
Sortie : métriques agrégées et par session dans OUT (hors dépôt). Aucun texte n'est imprimé.

Usage : python3 -I -B run_eval.py --corpus DIR --questions Q.json --picked PICKED.json --out OUT.json [--micro]
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import dsh_corpus as D  # noqa: E402
import extract as X  # noqa: E402
import ledger as L  # noqa: E402
import memory_rules as R  # noqa: E402
from recall_grid import score  # noqa: E402

SEM = ('interdit', 'decision', 'consigne', 'correction', 'question_ouverte', 'incertain', 'fait')


def afm_global_facts(units, cache_dir, scope, tag='system', fallback=None):
    """fallback=(dossier, étiquette) : cache consulté pour les morceaux absents du premier (bras (a)+perm)."""
    facts, lat, n, missing = [], [], 0, 0
    for key, text, last_seq in X.chunk_records(units, 2200, tag):
        n += 1
        p = os.path.join(cache_dir, key + '.json')
        if not os.path.exists(p) and fallback:
            p = os.path.join(fallback[0], X.chunk_key(fallback[1], text) + '.json')
        if not os.path.exists(p):
            missing += 1
            continue
        rec = json.load(open(p, encoding='utf-8'))
        lat.append(rec['latency_s'])
        for f in rec['facts'] or []:
            facts.append({'id': len(facts) + 1, 'scope': scope, 'seq': last_seq, 'kind': f['kind'],
                          'statement': f['statement'], 'negated': bool(f['negated']), 'source': f['source']})
    return facts, {'chunks': n, 'missing': missing, 'afm_s_total': round(sum(lat), 1),
                   'afm_s_median': round(sorted(lat)[len(lat) // 2], 2) if lat else None}


def fidelity(protected, ctx):
    return (sum(1 for v in protected if v in ctx), len(protected))


def summarize(q, rows):
    cats = {}
    for item in q:
        for name in (item['cat'], '_id' if item.get('verbatim') else '_sem'):
            c = cats.setdefault(name, [0, 0, 0])
            c[0] += rows[item['id']] == 'correct'
            c[1] += 1
            c[2] += rows[item['id']] == 'inverse'
    return cats


def compact(engine, facts, scope, ledger_lines):
    dup, opp = R.candidate_pairs(facts)
    t0 = time.monotonic()
    v = engine(facts, dup, opp, R.horizon(facts))
    dt = time.monotonic() - t0
    return v, R.render(facts, v, scope, ledger_lines), dt


def main():
    ap = argparse.ArgumentParser()
    for a in ('--corpus', '--questions', '--picked', '--out'):
        ap.add_argument(a, required=True)
    ap.add_argument('--micro', action='store_true')
    ap.add_argument('--use-case-arms', action='store_true',
                    help='lot 4 : (a-ct) extraction content-tagging, (a)+perm, (e-ct)/(f-ct) micro-questions content-tagging')
    args = ap.parse_args()
    from engine_metta import run_metta
    Q = json.load(open(args.questions, encoding='utf-8'))
    picked = json.load(open(args.picked, encoding='utf-8'))
    ctx_dir = os.path.join(args.corpus, 'contexts')
    os.makedirs(ctx_dir, exist_ok=True)
    report = {}
    for r in picked:
        sid = r['id']
        header, ev, order = D.load(os.path.join(args.corpus, 'raw', r['f']))
        comps = D.compactions(ev, order)
        last = comps[-1]
        span = D.expand(ev, comps, last['data']['shadowedSeqs'])
        raw = '\n'.join(D.text_of(ev[s]) for s in span)
        native = ''.join(b.get('text', '') for b in last['data']['summary'])
        units = D.dialog_layer(ev, span)
        dialog = '\n'.join(u[2] for u in units)
        ledger_lines = L.extract(units)
        protected = L.protected(units)
        facts, xstats = afm_global_facts(units, os.path.join(args.corpus, 'cache', 'system', sid), sid)
        afm_text = '\n'.join(f['statement'] for f in facts)
        operator = '\n'.join('- %s [%s:%s]' % (u[2], sid, u[0]) for u in units if u[1] == 'operateur')
        ctxs = {'raw': raw, 'dialog': dialog, 'native': native, 'afm_statements': afm_text,
                'ledger_only': '\n'.join(ledger_lines),
                'operator_verbatim+ledger': operator + '\n' + '\n'.join(ledger_lines)}
        res = {'extract_a': xstats, 'n_facts_a': len(facts)}
        engines = {'reference': R.run_reference, 'metta': run_metta}
        verdicts = {}
        for name, eng in engines.items():
            v, text, dt = compact(eng, facts, sid, ledger_lines)
            verdicts[name] = v
            ctxs['a+' + name] = text
            res['engine_s_' + name] = round(dt, 3)
        norm = lambda v: json.dumps({k: sorted(x) if isinstance(x, set) else {str(a): b for a, b in x.items()}
                                     for k, x in v.items()}, sort_keys=True)
        res['parity_a'] = norm(verdicts['reference']) == norm(verdicts['metta'])
        # bras (b) : AFM PCC, extraction globale (cache rempli par run_extract_pcc.zsh), mêmes règles que (a)
        pcc_dir = os.path.join(args.corpus, 'cache', 'pcc', sid)
        if os.path.isdir(pcc_dir):
            pfacts, pstats = afm_global_facts(units, pcc_dir, sid, 'pcc')
            res['extract_b'] = pstats
            res['n_facts_b'] = len(pfacts)
            ctxs['pcc_statements'] = '\n'.join(f['statement'] for f in pfacts)
            pv = {}
            for name, eng in engines.items():
                v, text, dt = compact(eng, pfacts, sid, ledger_lines)
                pv[name] = v
                ctxs['b+' + name] = text
            res['parity_b'] = norm(pv['reference']) == norm(pv['metta'])
            res['rules_b'] = {k: len(x) for k, x in pv['reference'].items()}
        res['rules_a'] = {k: len(x) for k, x in verdicts['reference'].items()}
        if args.use_case_arms:
            ct_dir = os.path.join(args.corpus, 'cache', 'system-ct', sid)
            if os.path.isdir(ct_dir):
                cfacts, cstats = afm_global_facts(units, ct_dir, sid, 'system-ct')
                res['extract_a_ct'], res['n_facts_a_ct'] = cstats, len(cfacts)
                ctxs['act_statements'] = '\n'.join(f['statement'] for f in cfacts)
                ctxs['act+reference'] = compact(R.run_reference, cfacts, sid, ledger_lines)[1]
            perm_dir = os.path.join(args.corpus, 'cache', 'system-perm', sid)
            if os.path.isdir(perm_dir):
                pfacts, pstats = afm_global_facts(units, os.path.join(args.corpus, 'cache', 'system', sid), sid,
                                                  'system', (perm_dir, 'system-perm'))
                res['extract_a_perm'], res['n_facts_a_perm'] = pstats, len(pfacts)
                ctxs['aperm_statements'] = '\n'.join(f['statement'] for f in pfacts)
        if args.micro:
            import microq as M
            from engine_pilot import drive_metta
            afm = M.AFM(os.path.join(args.corpus, 'cache', 'micro'))
            t0 = time.monotonic()
            fm_ = drive_metta(units, sid, afm)
            res['micro_e'] = {'afm_calls_new': afm.calls, 'cache_hits': afm.hits, 'afm_s': round(afm.seconds, 1),
                              'wall_s': round(time.monotonic() - t0, 1)}
            afm2 = M.AFM(os.path.join(args.corpus, 'cache', 'micro'))
            t0 = time.monotonic()
            fp = M.drive_python(units, sid, afm2)
            res['micro_f'] = {'afm_calls_new': afm2.calls, 'cache_hits': afm2.hits, 'afm_s': round(afm2.seconds, 1),
                              'wall_s': round(time.monotonic() - t0, 1)}
            res['parity_micro'] = (fp[0] == fm_[0] and fp[1] == fm_[1] and sorted(fp[2]) == sorted(fm_[2])
                                   and norm(fp[3]) == norm(fm_[3]))
            res['micro_questions'] = afm2.hits + afm2.calls
            res['rules_micro'] = {k: len(x) for k, x in fp[3].items()}
            res['n_facts_micro'] = len(fp[0])
            ctxs['e_metta'] = R.render(fm_[0], fm_[3], sid, ledger_lines)
            ctxs['f_python'] = R.render(fp[0], fp[3], sid, ledger_lines)
            if args.use_case_arms:
                ct_cache = os.path.join(args.corpus, 'cache', 'micro-ct')
                afm3 = M.AFM(ct_cache, use_case='content-tagging')
                t0 = time.monotonic()
                fe = drive_metta(units, sid, afm3)
                res['micro_e_ct'] = {'afm_calls_new': afm3.calls, 'cache_hits': afm3.hits, 'afm_s': round(afm3.seconds, 1),
                                     'failures': afm3.failures, 'wall_s': round(time.monotonic() - t0, 1)}
                afm4 = M.AFM(ct_cache, use_case='content-tagging')
                ff = M.drive_python(units, sid, afm4)
                res['micro_f_ct'] = {'afm_calls_new': afm4.calls, 'cache_hits': afm4.hits, 'afm_s': round(afm4.seconds, 1),
                                     'failures': afm4.failures}
                res['parity_micro_ct'] = (ff[0] == fe[0] and ff[1] == fe[1] and sorted(ff[2]) == sorted(fe[2])
                                          and norm(ff[3]) == norm(fe[3]))
                res['n_facts_micro_ct'] = len(ff[0])
                ctxs['ect_metta'] = R.render(fe[0], fe[3], sid, ledger_lines)
                ctxs['fct_python'] = R.render(ff[0], ff[3], sid, ledger_lines)
        for k, text in ctxs.items():
            with open(os.path.join(ctx_dir, '%s.%s.txt' % (sid, k)), 'w', encoding='utf-8') as fh:
                fh.write(text)
        res['contexts'] = {}
        for k, text in ctxs.items():
            rows = score(Q[sid], text)
            res['contexts'][k] = {'tok': D.toks(text), 'correct': sum(x == 'correct' for x in rows.values()),
                                  'inverse': sum(x == 'inverse' for x in rows.values()), 'n': len(rows),
                                  'by_cat': summarize(Q[sid], rows), 'ids_verbatim': fidelity(protected, text),
                                  'rows': rows}
        report[sid] = res
        print(sid, {k: (v['correct'], v['n'], v['tok'], v['ids_verbatim']) for k, v in res['contexts'].items()},
              'parity', res['parity_a'], res.get('parity_micro'), flush=True)
    with open(args.out, 'w', encoding='utf-8') as fh:
        json.dump(report, fh, ensure_ascii=False, indent=1)


if __name__ == '__main__':
    main()
