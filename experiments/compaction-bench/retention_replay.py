#!/usr/bin/env python3
"""Rejeu hors ligne : précision du contexte selon la part récente gardée intacte (#335).

Pour chaque session DSH et chaque valeur de rétention, rejoue la conversation avec les règles
de dsh-compaction-basic (seuil, queue gardée, refus « not smaller ») et le vrai compacteur
checkpoint_completions.build_checkpoint, sans faits de modèle : aucun appel, aucun réseau, aucune
écriture hors --json. N'imprime que des comptes, jamais de contenu de session.

Rappel : à chaque message de l'agent après la première compaction, part des identifiants qu'il
emploie, déjà vus plus tôt dans la session, encore lisibles dans le contexte rejoué.
Limites : la session réelle a été produite avec une rétention donnée, ce qui favorise les valeurs
voisines ; un identifiant présent ne prouve pas que l'explication qui l'entourait a survécu.

Usage : retention_replay.py [--retain 15000 22900 30000 45800] [--limit 8] [--project CHEMIN]
        [--sessions-dir DIR] [--node NODE] [--json FICHIER]
        --corpus DIR --picked PICKED.json --questions Q.json [HELDOUT.json] : à la place des sessions,
        note les questions du banc #328 (recall_grid) sur le contexte rejoué jusqu'à la dernière compaction.
"""
import argparse
import collections
import concurrent.futures
import contextlib
import io
import json
import math
import os
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'reprise'))
import checkpoint_completions as cc  # noqa: E402
import handoff_checkpoint as hc  # noqa: E402
import handoff_readers as readers  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'metta-memory'))
from recall_grid import score  # noqa: E402

THRESHOLD = 86400          # 80 % de 108 000 (asi1)
BASE = 26000               # instructions système et outils, relevé du 26/12
RETAIN = (15000, 22900, 30000, 45800)
TRIGGER = {'role': 'user', 'content': cc.TRIGGER_MARKER if hasattr(cc, 'TRIGGER_MARKER')
           else 'You are now acting as a compaction engine'}
OPTIONS = {'prefilter': 'hybrid', 'fact_ranker': 'density_quartiles', 'instant_prefilter': True,
           'fallback_facts': True, 'model_profile': 'asi1'}
# Noms techniques : snake_case, camelCase, noms à tiret avec chiffre, fichiers, nombres d'au moins 4 chiffres.
_NAME = re.compile(r'(?<![\w.-])(?:[A-Za-z]\w*_\w+|[a-z]+[A-Z]\w+|[A-Za-z][\w-]*-\d[\w.-]*'
                   r'|[\w-]+\.(?:py|cjs|js|ts|swift|md|yml|yaml|json|sh|toml|plist)|\d{4,})(?![\w-])')


def tokens(chars):
    return math.ceil(chars / 4) + 4


def identifiers(text):
    found = {value for _kind, value in hc.extract_identifiers(text)}
    found.update(m.group(0) for m in _NAME.finditer(text))
    return {v for v in found if 4 <= len(v) <= 200}


def wire_messages(raw_events):
    """Messages de surface d'origine (sans les remplacements de compaction ou d'élagage), au format wire."""
    out = []
    for ev in sorted((e for e in raw_events if isinstance(e.get('seq'), int)), key=lambda e: e['seq']):
        if ev.get('surfaceOp') != 'append':
            continue
        data = ev.get('data') or {}
        kind = ev.get('type')
        message = data.get('message') if isinstance(data.get('message'), dict) else data
        blocks = message.get('content')
        blocks = blocks if isinstance(blocks, list) else [{'type': 'text', 'text': str(blocks or '')}]
        text = '\n'.join(b['text'] for b in blocks if isinstance(b, dict) and b.get('type') == 'text'
                         and isinstance(b.get('text'), str))
        if kind == 'user/message':
            wire = {'role': 'user', 'content': text}
        elif kind == 'assistant/message':
            calls = [b for b in blocks if isinstance(b, dict) and b.get('type') == 'tool-call']
            wire = {'role': 'assistant', 'content': text, 'tool_calls': [
                {'id': str(b.get('id') or b.get('callId') or b.get('toolCallId') or ''), 'type': 'function',
                 'function': {'name': str(b.get('name') or ''), 'arguments': str(b.get('arguments') or '')}}
                for b in calls]}
        elif kind == 'tool/result':
            wire = {'role': 'tool', 'tool_call_id': str(message.get('toolCallId') or (message.get('source') or {}).get('callId') or ''), 'content': text}
        else:
            continue
        args = ' '.join(c['function']['name'] + ' ' + c['function']['arguments']
                        for c in wire.get('tool_calls', ()))
        size = sum(len(json.dumps(b, ensure_ascii=False)) if b.get('type') not in ('text', 'reasoning', 'tool-call')
                   else len(str(b.get('text') or '')) + len(str(b.get('name') or '')) + len(str(b.get('arguments') or ''))
                   for b in blocks if isinstance(b, dict))
        full = text + '\n' + args
        out.append({'wire': wire, 'text': full, 'tokens': tokens(size) + 4 * max(1, len(blocks)),
                    'ids': identifiers(full)})
    return out


def framing(checkpoint):
    text = '%s\n\n<compacted-summary>\n%s\n</compacted-summary>' % (cc.CHECKPOINT_PREAMBLE, checkpoint)
    return {'wire': {'role': 'user', 'content': text}, 'text': text, 'tokens': tokens(len(text)) + 12, 'summary': True}


def cut_index(context, retain):
    """Premier message gardé : queue d'au moins retain tokens, sans séparer un appel de ses résultats."""
    total, keep = 0, len(context)
    for i in range(len(context) - 1, -1, -1):
        total += context[i]['tokens']
        keep = i
        if total >= retain:
            break
    while keep > 0 and context[keep]['wire']['role'] == 'tool':
        keep -= 1
    return keep


def replay(messages, retain, questions=()):
    context, seen = [], set()
    stats = collections.Counter()
    by_age = {'recent': [0, 0], 'ancien': [0, 0]}
    last_seen = {}
    for step, msg in enumerate(messages):
        if msg['wire']['role'] == 'assistant':
            size = BASE + sum(m['tokens'] for m in context)
            if size >= THRESHOLD:
                keep = cut_index(context, retain)
                if keep > 0:
                    span = context[:keep]
                    with contextlib.redirect_stderr(io.StringIO()):
                        summary = framing(cc.build_checkpoint([m['wire'] for m in span] + [TRIGGER],
                                                              cc.DEFAULT_MAX_CHARS, **OPTIONS))
                    if summary['tokens'] >= sum(m['tokens'] for m in span):
                        stats['refus'] += 1
                    else:
                        context = [summary] + context[keep:]
                        stats['compactions'] += 1
                        stats['somme_apres'] += BASE + sum(m['tokens'] for m in context)
                        stats['somme_resume'] += summary['tokens']
            stats['etapes'] += 1
            stats['somme_contexte'] += BASE + sum(m['tokens'] for m in context)
            stats['max_contexte'] = max(stats['max_contexte'], BASE + sum(m['tokens'] for m in context))
            if stats['compactions'] or stats['refus']:
                needed = msg['ids'] & seen
                blob = '\n'.join(m['text'] for m in context)
                for value in needed:
                    age = 'recent' if step - last_seen[value] <= 20 else 'ancien'
                    by_age[age][1] += 1
                    by_age[age][0] += value in blob
        context.append(msg)
        seen |= msg['ids']
        for value in msg['ids']:
            last_seen[value] = step
    hits, total = (sum(by_age[a][k] for a in by_age) for k in (0, 1))
    done = max(1, stats['compactions'])
    graded = {}
    if questions:
        final = score(questions, '\n'.join(m['text'] for m in context))
        full = score(questions, '\n'.join(m['text'] for m in messages))
        graded = {'questions': len(questions), 'correctes': sum(v == 'correct' for v in final.values()),
                  'inverses': sum(v == 'inverse' for v in final.values()),
                  'correctes_brut': sum(v == 'correct' for v in full.values()),
                  'manquees': sorted(k for k, v in final.items() if v != 'correct')}
    return {**graded, 'retain': retain, 'compactions': stats['compactions'], 'refus': stats['refus'],
            'trouves': hits, 'utiles': total, 'recent': by_age['recent'], 'ancien': by_age['ancien'],
            'apres_moyen': stats['somme_apres'] // done if stats['compactions'] else None,
            'resume_moyen': stats['somme_resume'] // done if stats['compactions'] else None,
            'contexte_moyen': stats['somme_contexte'] // max(1, stats['etapes']),
            'contexte_max': stats['max_contexte'], 'etapes': stats['etapes']}


def load(path, node):
    header, events, _invalid = readers.load(Path(path), node)
    return header, wire_messages(events)


def job(path, node, retain, questions=()):
    start = time.time()
    _header, events, _invalid = readers.load(Path(path), node)
    if questions:   # les questions portent sur la plage couverte par la dernière compaction réelle
        ends = [e['seq'] for e in events if e.get('type') == 'compaction/summary']
        events = [e for e in events if not ends or e['seq'] <= max(ends)]
    messages = wire_messages(events)
    return dict(replay(messages, retain, questions), duree=round(time.time() - start, 1))


def pick(sessions_dir, project, limit, node):
    logs = []
    for folder in Path(sessions_dir).expanduser().glob('*/*'):
        log = readers._log_of(folder) if folder.is_dir() else None
        if log is not None:
            logs.append(log)
    logs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    out = []
    for log in logs:
        try:
            header, messages = load(log, node)
        except Exception as exc:
            print('ignorée : %s' % type(exc).__name__, file=sys.stderr)
            continue
        if header.get('origin') == 'subagent' or header.get('parentSession'):
            continue
        if project and not str(header.get('cwd') or '').startswith(project):
            continue
        if BASE + sum(m['tokens'] for m in messages) < 1.5 * THRESHOLD:
            continue
        out.append(log)
        if len(out) >= limit:
            break
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--retain', type=int, nargs='+', default=list(RETAIN))
    parser.add_argument('--limit', type=int, default=8)
    parser.add_argument('--project', help='ne garder que les sessions dont le cwd commence par ce chemin')
    parser.add_argument('--sessions-dir', default='~/.dsh/sessions')
    parser.add_argument('--node')
    parser.add_argument('--jobs', type=int, default=max(1, (os.cpu_count() or 2) // 2))
    parser.add_argument('--corpus', help='banc #328 : dossier contenant raw/')
    parser.add_argument('--picked')
    parser.add_argument('--questions', nargs='+', help='fichiers {session: [questions]}')
    parser.add_argument('--json', help='rapport chiffré, sans contenu')
    args = parser.parse_args(argv)
    if args.node and '.app/' in args.node and Path(args.node).name != 'node':
        parser.error("--node : il faut un exécutable node, pas l'application (elle s'ouvrirait à chaque lecture)")
    if args.corpus:
        picked = json.loads(Path(args.picked).read_text(encoding='utf-8'))
        sets = [json.loads(Path(q).read_text(encoding='utf-8')) for q in args.questions]
        cases = [(Path(args.corpus) / 'raw' / p['f'],
                  [dict(q, id='%d:%s' % (n, q['id'])) for n, qs in enumerate(sets) for q in qs.get(p['id'], [])])
                 for p in picked]
    else:
        cases = [(log, ()) for log in pick(args.sessions_dir, args.project, args.limit, args.node)]
    print('%d session(s)' % len(cases), flush=True)
    rows = []
    with concurrent.futures.ProcessPoolExecutor(args.jobs) as pool:
        futures = {pool.submit(job, str(log), args.node, r, qs): (n, r)
                   for n, (log, qs) in enumerate(cases, 1) for r in args.retain}
        for future in concurrent.futures.as_completed(futures):
            rows.append(dict(future.result(), session='S%d' % futures[future][0]))
    rows.sort(key=lambda r: (r['session'], r['retain']))
    for row in rows:
        print(json.dumps(row, ensure_ascii=False))
    print('--- total')
    for retain in args.retain:
        sel = [r for r in rows if r['retain'] == retain]
        pct = lambda a, b: round(100 * a / b, 1) if b else None
        print(json.dumps({
            'retain': retain, 'rappel': pct(sum(r['trouves'] for r in sel), sum(r['utiles'] for r in sel)),
            'rappel_recent': pct(*(sum(r['recent'][k] for r in sel) for k in (0, 1))),
            'rappel_ancien': pct(*(sum(r['ancien'][k] for r in sel) for k in (0, 1))),
            **({k: sum(r.get(k, 0) for r in sel) for k in ('correctes', 'inverses', 'correctes_brut', 'questions')}
               if args.corpus else {}),
            'compactions': sum(r['compactions'] for r in sel), 'refus': sum(r['refus'] for r in sel),
            'contexte_moyen': sum(r['contexte_moyen'] * r['etapes'] for r in sel) // max(1, sum(r['etapes'] for r in sel))},
            ensure_ascii=False))
    if args.json:
        Path(args.json).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
