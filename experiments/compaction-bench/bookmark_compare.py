#!/usr/bin/env python3
"""Marque-pages vers le texte retiré, comparés à la compaction réelle (#335). Hors ligne, lecture seule.

Part des compactions RÉELLES d'un journal DSH en clair (.jsonl, jamais .zstd : le script ne lance
aucun programme). Aucun modèle, aucun réseau. Deux commandes :

  mesure  SESSION.jsonl...  chiffres seulement : ce que l'agent réel a réutilisé ou relu après chaque
                            compaction alors que c'était retiré, et ce qu'un marque-page rendait joignable.
  prepare SESSION.jsonl --out DIR [--compaction N]
                            contextes d'un essai à questions, PRIVÉS : actuel.txt (résumé réel + suite
                            gardée), marque_pages.txt (le même + une ligne par sortie retirée),
                            retire.txt (texte retiré, pour écrire les questions) et store.json.
  charge  DIR ID...         texte intégral d'un marque-page.
  cherche DIR MOTS...       cinq passages retirés contenant le plus de ces mots (équivalent local de
                            session_event_search de DSH, livré mais désactivé).

« Relecture » : appel d'outil identique (nom et arguments) à un appel dont la sortie était retirée du
contexte. Il peut être légitime (fichier modifié entre-temps) : c'est un majorant du coût des oublis.
"""
import argparse
import collections
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from retention_replay import hc, identifiers  # noqa: E402

POINTER_CHARS = 6000        # environ 1 500 tokens de marque-pages
SIGNATURE_CHARS = 110
ARG_KEYS = ('command', 'cmd', 'file_path', 'path', 'filePath', 'pattern', 'query', 'url', 'code', 'script')


def text_of(blocks):
    if isinstance(blocks, str):
        return blocks
    return '\n'.join(b['text'] for b in blocks or () if isinstance(b, dict) and b.get('type') == 'text'
                     and isinstance(b.get('text'), str))


def load(path):
    path = Path(path)
    if path.suffix != '.jsonl':
        raise SystemExit('journal .jsonl en clair requis : %s' % path.name)
    events = []
    with open(path, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict) and isinstance(item.get('seq'), int):
                events.append(item)
    return sorted(events, key=lambda e: e['seq'])


def node(ev, calls):
    """Message de surface : {seq, role, text, calls, call}. calls : id -> (nom, arguments bruts)."""
    data = ev.get('data') or {}
    message = data.get('message') if isinstance(data.get('message'), dict) else data
    blocks = message.get('content')
    out = {'seq': ev['seq'], 'role': ev['type'].split('/')[0], 'text': text_of(blocks), 'calls': [], 'call': None,
           'summary': (data.get('source') or {}).get('kind') == 'compact-checkpoint'}
    if out['role'] == 'assistant':
        for b in blocks if isinstance(blocks, list) else ():
            if isinstance(b, dict) and b.get('type') == 'tool-call':
                call = (str(b.get('name') or ''), str(b.get('arguments') or ''))
                calls[str(b.get('id') or '')] = call
                out['calls'].append(call)
    elif out['role'] == 'tool':
        out['call'] = calls.get(str(message.get('toolCallId') or (message.get('source') or {}).get('callId') or ''))
    return out


def signature(call):
    """Ligne courte et lisible d'un appel : outil et argument principal."""
    name, raw = call or ('outil', '')
    try:
        args = json.loads(raw)
    except ValueError:
        args = {}
    value = next((args[k] for k in ARG_KEYS if isinstance(args, dict) and isinstance(args.get(k), str)), raw)
    value = re.sub(r'\s+', ' ', value).strip()
    return name + ' ' + (value if len(value) <= SIGNATURE_CHARS else value[:SIGNATURE_CHARS] + '…')


def walk(events):
    """Rejoue la surface réelle ; rend (nœuds par seq, surface après chaque compaction, nœuds suivants)."""
    nodes, calls, surface, points = {}, {}, [], []
    for ev in events:
        op = ev.get('surfaceOp')
        if ev.get('type') not in ('user/message', 'assistant/message', 'tool/result') or op is None:
            continue
        n = nodes[ev['seq']] = node(ev, calls)
        if op == 'append':
            surface.append(ev['seq'])
            if points:
                points[-1]['after'].append(ev['seq'])
            continue
        if not isinstance(op, dict) or op.get('startSeq') not in surface or op.get('endSeq') not in surface:
            continue
        i, j = surface.index(op['startSeq']), surface.index(op['endSeq'])
        surface[i:j + 1] = [ev['seq']]
        n['replaced'] = True
        if n['summary']:
            points.append({'seq': ev['seq'], 'surface': list(surface), 'after': []})
    return nodes, points


def retired(nodes, point):
    """Messages d'origine absents de la surface juste après la compaction (résumés exclus)."""
    kept = set(point['surface'])
    return [n for s, n in sorted(nodes.items()) if s < point['seq'] and s not in kept and not n.get('replaced')]


def pointers(gone, budget=POINTER_CHARS):
    """[(id, ligne, nœud)] : une ligne par appel distinct, la sortie la plus récente, au budget."""
    latest = {}
    for n in gone:
        if n['role'] == 'tool' and n['text'].strip():
            latest.pop(n['call'], None)
            latest[n['call']] = n
    out, used = [], 0
    for n in reversed(list(latest.values())):
        line = '- [%d] %s (%d car.)' % (n['seq'], signature(n['call']), len(n['text']))
        if used + len(line) + 1 > budget:
            break
        used += len(line) + 1
        out.append((n['seq'], line, n))
    return out[::-1], len(latest)


def measure(path):
    nodes, points = walk(load(path))
    total = collections.Counter()
    for point in points:
        gone = retired(nodes, point)
        if not gone:
            continue
        marks, distinct = pointers(gone)
        lines = '\n'.join(line for _s, line, _n in marks)
        marked = '\n'.join(n['text'] for _s, _l, n in marks)
        gone_text = '\n'.join(n['text'] + ' ' + ' '.join(a for _c, a in n['calls']) for n in gone)
        context = '\n'.join(nodes[s]['text'] + ' ' + ' '.join(a for _c, a in nodes[s]['calls']) for s in point['surface'])
        gone_calls = {n['call'] for n in gone if n['role'] == 'tool' and n['call']}
        kept_calls = {nodes[s]['call'] for s in point['surface'] if nodes[s]['role'] == 'tool'}
        marked_calls = {n['call'] for _s, _l, n in marks}
        total['compactions'] += 1
        total['car_contexte'] += len(context)
        total['car_marque_pages'] += len(lines)
        total['sorties_retirees'] += distinct
        total['sorties_marquees'] += len(marks)
        reread = set()
        for s in point['after']:
            n = nodes[s]
            if n['role'] == 'assistant':
                total['etapes'] += 1
                for value in identifiers(n['text'] + '\n' + '\n'.join(a for _c, a in n['calls'])):
                    if value in context:
                        total['details_presents'] += 1
                    elif value in gone_text:
                        total['details_retires'] += 1
                        total['retires_nommes_par_marque_page'] += value in lines
                        total['retires_dans_sortie_marquee'] += value in marked
                for call in n['calls']:
                    total['appels'] += 1
                    if call in gone_calls and call not in kept_calls and call not in reread:
                        reread.add(call)
                        total['relectures'] += 1
                        total['relectures_marquees'] += call in marked_calls
            elif n['role'] == 'tool' and n['call'] in reread:
                total['car_relus'] += len(n['text'])
                old = next((g['text'] for g in reversed(gone) if g['role'] == 'tool' and g['call'] == n['call']), None)
                total['relectures_resultat_identique'] += old == n['text']
            context += '\n' + n['text'] + ' ' + ' '.join(a for _c, a in n['calls'])
    return dict(total)


def transcript(nodes, seqs):
    """Texte lisible des messages, secrets masqués."""
    out = []
    for s in seqs:
        n = nodes[s]
        head = 'RÉSUMÉ DE COMPACTION' if n['summary'] else {'user': 'UTILISATEUR', 'assistant': 'AGENT'}.get(
            n['role'], 'SORTIE ' + signature(n['call']))
        body = n['text'] + ''.join('\n(appel) %s %s' % c for c in n['calls'])
        out.append('### [%d] %s\n%s' % (s, head, body.strip()))
    return hc.redact('\n\n'.join(out))


def prepare(path, out, which):
    nodes, points = walk(load(path))
    points = [p for p in points if retired(nodes, p)]
    if not points:
        raise SystemExit('aucune compaction exploitable')
    point = points[which]
    gone = retired(nodes, point)
    marks, distinct = pointers(gone)
    out = Path(out)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    current = transcript(nodes, point['surface'])
    block = ('\n\n### MARQUE-PAGES\nSorties retirées du contexte, relisibles mot pour mot par leur numéro :\n'
             + hc.redact('\n'.join(line for _s, line, _n in marks)))
    files = {'actuel.txt': current, 'marque_pages.txt': current + block, 'retire.txt': transcript(nodes, [n['seq'] for n in gone]),
             'store.json': json.dumps({str(n['seq']): transcript(nodes, [n['seq']]) for n in gone}, ensure_ascii=False)}
    for name, text in files.items():
        (out / name).write_text(text, encoding='utf-8')
        (out / name).chmod(0o600)
    print(json.dumps({'compactions': len(points), 'car_actuel': len(current), 'car_marque_pages': len(block),
                      'car_retires': len(files['retire.txt']), 'sorties_retirees': distinct,
                      'sorties_marquees': len(marks)}))


def search(store, words, limit=5, around=600):
    words = [w.lower() for w in words if len(w) > 2]
    ranked = []
    for seq, text in store.items():
        low = text.lower()
        hits = [w for w in words if w in low]
        if hits:
            ranked.append((len(hits), int(seq), text, min(low.find(w) for w in hits)))
    ranked.sort(key=lambda r: (-r[0], -r[1]))
    return ['[%d] …%s…' % (seq, text[max(0, at - around // 3):at + around]) for _n, seq, text, at in ranked[:limit]]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = parser.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('mesure')
    p.add_argument('sessions', nargs='+')
    p = sub.add_parser('prepare')
    p.add_argument('session')
    p.add_argument('--out', required=True)
    p.add_argument('--compaction', type=int, default=-1, help='rang de la compaction (défaut : la dernière)')
    p = sub.add_parser('charge')
    p.add_argument('dir')
    p.add_argument('ids', nargs='+')
    p = sub.add_parser('cherche')
    p.add_argument('dir')
    p.add_argument('mots', nargs='+')
    args = parser.parse_args(argv)
    if args.cmd == 'mesure':
        total = collections.Counter()
        for n, path in enumerate(args.sessions, 1):
            row = measure(path)
            total.update(row)
            print(json.dumps({'session': 'S%d' % n, **row}, ensure_ascii=False))
        print(json.dumps({'total': dict(total)}, ensure_ascii=False))
    elif args.cmd == 'prepare':
        prepare(args.session, args.out, args.compaction)
    else:
        store = json.loads((Path(args.dir) / 'store.json').read_text(encoding='utf-8'))
        found = ([store.get(i, 'inconnu : ' + i) for i in args.ids] if args.cmd == 'charge'
                 else search(store, args.mots))
        print('\n\n'.join(found) or 'aucun passage')
    return 0


if __name__ == '__main__':
    sys.exit(main())
