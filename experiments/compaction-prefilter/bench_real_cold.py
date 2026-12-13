"""Banc à froid sur sessions réelles : pré-filtres de compaction tels qu'en production (#335, 13/12).

Compare, sur le corpus #328 (hors dépôt) et par le chemin de production
(`checkpoint_completions.build_checkpoint`), les bras suivants :

  none-instant          aucun modèle : faits du pré-filtre #406 et repli déterministe (0 appel)
  local-none            AFM local, sans pré-filtre des morceaux
  local-hybrid          AFM local, pré-filtre `hybrid` tel qu'en production (sans score texte)
  local-hybrid-maxent   AFM local, `hybrid` + score texte du `.maxEnt` « statique » de #402
                        (CreateML, entraîné sur chunk_train.json ; exige --coreml-bin)
  pcc-full              PCC, toute la plage envoyée (production)
  pcc-share             PCC, seules les phrases retenues par le pré-filtre (--pcc-share, essai #402)

Tous les bras gardent les autres options du superviseur (density_quartiles, instant-prefilter,
fallback-facts, model-profile asi1), sauf le pré-filtre étudié. Chaque couple (bras, session)
part d'un cache de faits vide. Les bras PCC exigent --i-approve-pcc et le relais Terminal
(décision opérateur 01/12, #324) ; sans relais, ils sont sautés avec leur cause.

Le score est celui du spike #328 (recall_grid) sur le checkpoint rendu : questions principales
et jeu tenu à part. Aucun résultat n'est écrit dans le dépôt : --out doit être hors de l'arbre.

Exemple, depuis la racine du dépôt (Mac, hors sandbox) :
  python3 experiments/compaction-prefilter/bench_real_cold.py \\
      --corpus ~/…/evidence/corpus-328 --out /tmp/bench-real-cold.json \\
      --arms none-instant,local-none,local-hybrid,local-hybrid-maxent \\
      --coreml-bin /tmp/reprise-coreml/coreml_filter
"""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / 'reprise'))
sys.path.insert(0, str(ROOT / 'experiments' / 'metta-memory'))

import checkpoint_completions as cc  # noqa: E402
import handoff_assistant_facts as af  # noqa: E402
import handoff_prefilter as hp  # noqa: E402
import terminal_relay  # noqa: E402
import dsh_corpus as D  # noqa: E402
from recall_grid import score  # noqa: E402

PROD = {'prefilter': 'hybrid', 'fact_ranker': 'density_quartiles', 'instant_prefilter': True,
        'fallback_facts': True, 'model_profile': 'asi1'}
ARMS = {
    'none-instant': ('none', {}),
    'local-none': ('system', {'prefilter': 'none'}),
    'local-hybrid': ('system', {}),
    'local-hybrid-maxent': ('system', {}),
    'pcc-full': ('pcc', {}),
    'pcc-share': ('pcc', {}),
}


def session_messages(raw_path):
    """Plage ombrée par la dernière compaction, en messages wire (opérateur → user, assistant)."""
    _header, ev, order = D.load(raw_path)
    comps = D.compactions(ev, order)
    if not comps:
        return []
    span = D.expand(ev, comps, comps[-1]['data']['shadowedSeqs'])
    units = D.dialog_layer(ev, span, assistant_chars=10 ** 9)
    role = {'operateur': 'user', 'assistant': 'assistant'}
    return [{'role': role[u[1]], 'content': u[2]} for u in units if u[1] in role]


class MaxEntScorer:
    """Score texte P(dense) du `.maxEnt` statique (#402) pour prioritize_jobs (p_text_map)."""

    def __init__(self, bin_path, tmp):
        self.bin = bin_path
        self.model = Path(tmp) / 'chunk_triage.mlmodel'
        run = subprocess.run([bin_path, 'train', '--algo', 'maxent', '--train',
                              str(HERE / 'chunk_train.json'), '--out', str(self.model)],
                             capture_output=True, text=True, timeout=120)
        if run.returncode != 0:
            raise RuntimeError('coreml train : %s' % (run.stderr or run.stdout)[:200])

    def p_dense(self, texts):
        run = subprocess.run([self.bin, 'predict', '--model', str(self.model)],
                             input=json.dumps(texts, ensure_ascii=False),
                             capture_output=True, text=True, timeout=300)
        if run.returncode != 0:
            raise RuntimeError('coreml predict : %s' % (run.stderr or run.stdout)[:200])
        line = next(ln for ln in reversed(run.stdout.splitlines()) if ln.strip().startswith('['))
        rows = {r['text']: r for r in json.loads(line)}
        return [float((rows[t].get('hypotheses') or {}).get('dense', 0.5)) for t in texts]

    @contextlib.contextmanager
    def patched(self):
        original = hp.prioritize_jobs

        def with_text_score(jobs, events=None, *, mode='hybrid', p_text_map=None, noise_floor=0.08):
            probs = self.p_dense([morceau for morceau, _parts in jobs]) if jobs else []
            p_map = {'job:%d' % i: p for i, p in enumerate(probs)}
            return original(jobs, events, mode=mode, p_text_map=p_map, noise_floor=noise_floor)
        hp.prioritize_jobs = with_text_score
        try:
            yield
        finally:
            hp.prioritize_jobs = original


def run_arm(arm, messages, facts_mode, options, max_chars, scorer=None):
    """Un checkpoint à froid ; rend (texte, mesures)."""
    reports = []
    original_extract = af.extract

    def recording_extract(*args, **kwargs):
        report = original_extract(*args, **kwargs)
        reports.append({k: report.get(k) for k in (
            'status', 'calls', 'model', 'failures', 'total_chunks', 'processed_chunks',
            'unread_chunks', 'prefiltered_chunks', 'pcc_prefilter', 'reason')})
        report_facts = report.get('facts') or []
        reports[-1]['facts_extracted'] = len(report_facts)
        return report
    with tempfile.TemporaryDirectory() as cache:
        af.CACHE_DIR = Path(cache)                   # cache vide pour ce couple (bras, session)
        cc.facts_module.extract = recording_extract
        stderr = io.StringIO()
        started = time.monotonic()
        try:
            with contextlib.redirect_stderr(stderr), (scorer.patched() if scorer else contextlib.nullcontext()):
                text = cc.build_checkpoint(messages, max_chars, facts_mode, **{**PROD, **options})
        finally:
            cc.facts_module.extract = original_extract
            af.CACHE_DIR = None
        seconds = round(time.monotonic() - started, 1)
    lines = [json.loads(ln) for ln in stderr.getvalue().splitlines() if ln.startswith('{')]
    return text, {'seconds': seconds, 'extract': reports[0] if reports else None,
                  'chars': len(text), 'log': lines[-4:]}


def grade(questions, text):
    rows = score(questions, text)
    return {'correct': sum(v == 'correct' for v in rows.values()),
            'inverse': sum(v == 'inverse' for v in rows.values()), 'total': len(rows)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--corpus', required=True, help='raw/, picked.json, questions.json, heldout.json')
    ap.add_argument('--out', required=True, help='rapport JSON, hors du dépôt')
    ap.add_argument('--arms', default='none-instant,local-none,local-hybrid')
    ap.add_argument('--sessions', help='identifiants séparés par des virgules (défaut : tous)')
    ap.add_argument('--max-chars', type=int, default=81000)
    ap.add_argument('--pcc-share', type=float, default=0.25)
    ap.add_argument('--coreml-bin', help='binaire coreml_filter compilé (bras local-hybrid-maxent)')
    ap.add_argument('--i-approve-pcc', action='store_true', help='autorise les appels PCC (#324)')
    args = ap.parse_args(argv)

    out = Path(args.out).expanduser().resolve()
    if ROOT in out.parents:
        ap.error('--out : hors du dépôt (USAGE.md : pas de résultats générés dans l\'arbre)')
    arms = [a.strip() for a in args.arms.split(',') if a.strip()]
    unknown = [a for a in arms if a not in ARMS]
    if unknown:
        ap.error('bras inconnus : %s (connus : %s)' % (', '.join(unknown), ', '.join(ARMS)))
    corpus = Path(args.corpus).expanduser()
    picked = json.loads((corpus / 'picked.json').read_text(encoding='utf-8'))
    questions = json.loads((corpus / 'questions.json').read_text(encoding='utf-8'))
    heldout_path = corpus / 'heldout.json'
    heldout = json.loads(heldout_path.read_text(encoding='utf-8')) if heldout_path.is_file() else {}
    wanted = set(args.sessions.split(',')) if args.sessions else None

    skipped = {}
    if any(ARMS[a][0] == 'pcc' for a in arms):
        if not args.i_approve_pcc:
            skipped.update({a: 'PCC non approuvé (--i-approve-pcc, #324)' for a in arms if ARMS[a][0] == 'pcc'})
        elif not terminal_relay.health().get('ok'):
            skipped.update({a: 'relais Terminal PCC indisponible' for a in arms if ARMS[a][0] == 'pcc'})
    with tempfile.TemporaryDirectory() as tmp:
        scorer = None
        if 'local-hybrid-maxent' in arms and 'local-hybrid-maxent' not in skipped:
            if not args.coreml_bin:
                skipped['local-hybrid-maxent'] = '--coreml-bin manquant'
            else:
                scorer = MaxEntScorer(args.coreml_bin, tmp)
        results = {'arms': arms, 'skipped': skipped, 'max_chars': args.max_chars,
                   'pcc_share': args.pcc_share, 'started': time.strftime('%Y-%m-%dT%H:%M:%S'),
                   'sessions': {}}
        for row in picked:
            sid = row['id']
            if wanted and sid not in wanted:
                continue
            messages = session_messages(corpus / 'raw' / row['f'])
            per = results['sessions'][sid] = {'messages': len(messages)}
            for arm in arms:
                if arm in skipped:
                    continue
                facts_mode, options = ARMS[arm]
                options = dict(options)
                if arm == 'pcc-share':
                    options['pcc_prefilter_share'] = args.pcc_share
                text, metrics = run_arm(arm, messages, facts_mode, options, args.max_chars,
                                        scorer if arm == 'local-hybrid-maxent' else None)
                metrics['questions'] = grade(questions.get(sid, []), text)
                metrics['heldout'] = grade(heldout.get(sid, []), text)
                per[arm] = metrics
                print('%s %-20s %6.1f s  Q %d/%d  contrôle %d/%d' % (
                    sid, arm, metrics['seconds'], metrics['questions']['correct'], metrics['questions']['total'],
                    metrics['heldout']['correct'], metrics['heldout']['total']), flush=True)
                out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    totals = {}
    for per in results['sessions'].values():
        for arm in arms:
            if arm in per:
                t = totals.setdefault(arm, {'q': 0, 'qn': 0, 'h': 0, 'hn': 0, 's': 0.0, 'calls': 0})
                t['q'] += per[arm]['questions']['correct']
                t['qn'] += per[arm]['questions']['total']
                t['h'] += per[arm]['heldout']['correct']
                t['hn'] += per[arm]['heldout']['total']
                t['s'] += per[arm]['seconds']
                t['calls'] += ((per[arm]['extract'] or {}).get('calls') or 0)
    results['totals'] = totals
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    print('\n| Bras | Questions | Contrôle | Appels | Durée |\n|---|---|---|---|---|')
    for arm, t in totals.items():
        print('| %s | %d/%d | %d/%d | %d | %.0f s |' % (arm, t['q'], t['qn'], t['h'], t['hn'], t['calls'], t['s']))
    for arm, why in skipped.items():
        print('| %s | sauté : %s | | | |' % (arm, why))
    return 0


if __name__ == '__main__':
    sys.exit(main())
