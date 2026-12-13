#!/usr/bin/env python3
"""Banc de recherche Reprise (#314, D9) : rappel@3 et MRR, hors ligne et reproductible.

Usage :
  python3 tools/eval/search-eval/run.py                       # lexical seul (sans binaire)
  python3 tools/eval/search-eval/run.py --embedding reprise/Reprise.app/Contents/MacOS/Embedding
  python3 tools/eval/search-eval/run.py --embedding NEW --before-embedding OLD [--sweep] [--json]

Le classement mesuré est celui de reprise/private_search.py (importé, pas réimplémenté).
Seule la formule « avant » (0,65 recouvrement + 0,35 NLEmbedding sentence, seuil 0,55)
est recopiée ici, car elle n'existe plus en production.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / 'reprise'))
import private_search as engine  # noqa: E402

_CACHE = {}


def embed(binary, texts):
    """Vecteurs mémorisés par (binaire, texte) : le balayage ne ré-interroge pas le modèle."""
    missing = [t for t in dict.fromkeys(texts) if (binary, t) not in _CACHE]
    if missing:
        _CACHE.update({(binary, t): v for t, v in zip(missing, engine.embed_documents_with(binary, missing))})
    return [_CACHE[(binary, t)] for t in texts]


def load():
    issues = json.loads((HERE / 'issues.json').read_text())
    queries = json.loads((HERE / 'queries.json').read_text())
    docs = [{'id': i['number'], 'text': i['title']} for i in issues]
    return docs, {k: queries[k] for k in ('main', 'paraphrase')}


def metrics(rankings, queries):
    """rankings : liste d'identifiants ordonnés par requête. Rappel@3 = |top3 ∩ pertinents| / min(3, |pertinents|)."""
    recall = mrr = 0.0
    for ranked, query in zip(rankings, queries):
        relevant = set(query['relevant'])
        recall += len(set(ranked[:3]) & relevant) / min(3, len(relevant))
        mrr += next((1 / (p + 1) for p, ident in enumerate(ranked) if ident in relevant), 0)
    n = max(1, len(queries))
    return round(recall / n, 3), round(mrr / n, 3)


def raw(binary, texts):
    out = subprocess.run([str(binary)], input=json.dumps(texts), text=True, capture_output=True, timeout=120, check=True)
    return json.loads(out.stdout)


def legacy_rank(query, docs, query_vector, doc_vectors):
    tokens = engine.words(query)
    scored = []
    for doc, vector in zip(docs, doc_vectors):
        lexical = len(tokens & engine.words(doc['text'])) / max(1, len(tokens))
        compatible = query_vector.get('vector') and vector.get('vector') and query_vector.get('language') == vector.get('language')
        semantic = max(0, engine.cosine(query_vector['vector'], vector['vector'])) if compatible else 0
        if lexical > 0 or semantic >= 0.55:
            scored.append((lexical * 0.65 + semantic * 0.35, doc['id']))
    return [ident for _, ident in sorted(scored, key=lambda s: -s[0])]


def evaluate(docs, sets, binary=None, before=None):
    rows = {}
    texts = [d['text'] for d in docs]
    if before:
        vectors = raw(before, texts)
        for name, queries in sets.items():
            qv = raw(before, [q['query'] for q in queries])
            rows.setdefault('avant : recouvrement + sentence', {})[name] = metrics(
                [legacy_rank(q['query'], docs, v, vectors) for q, v in zip(queries, qv)], queries)
    embedded = embed(binary, texts) if binary else [{} for _ in texts]
    indexed = [dict(d, embedding=e) for d, e in zip(docs, embedded)]
    for name, queries in sets.items():
        qe = embed(binary, [q['query'] for q in queries]) if binary else [{} for _ in queries]
        lexical, semantic, hybrid = [], [], []
        for query, vector in zip(queries, qe):
            scores = engine.bm25(engine.terms(query['query']), [engine.terms(t) for t in texts])
            lexical.append([docs[i]['id'] for i in sorted(range(len(docs)), key=lambda i: -scores[i]) if scores[i] > 0])
            if engine.space(vector):
                cos = [max(engine.cosine(vector['chunks'][0], c) for c in e['chunks']) for e in embedded]
                semantic.append([docs[i]['id'] for i in sorted(range(len(docs)), key=lambda i: -cos[i])])
            hybrid.append([docs[r['index']]['id'] for r in engine.rank(query['query'], indexed, vector, limit=10)])
        rows.setdefault('BM25 (préfixe 6)', {})[name] = metrics(lexical, queries)
        if semantic:
            rows.setdefault('contextuel seul (moyenne)', {})[name] = metrics(semantic, queries)
        rows.setdefault('hybride (production)' if binary else 'hybride sans modèle = BM25', {})[name] = metrics(hybrid, queries)
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--embedding', help='binaire Embedding actuel (NLContextualEmbedding)')
    parser.add_argument('--before-embedding', help='binaire Embedding historique (NLEmbedding sentence fr/en)')
    parser.add_argument('--sweep', action='store_true', help='balaye plancher, profondeur et poids sémantiques')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    docs, sets = load()
    rows = evaluate(docs, sets, args.embedding, args.before_embedding)
    if args.sweep and args.embedding:
        # Choix sur 'main' seulement ; 'paraphrase' est affiché pour information, jamais pour régler.
        saved = engine.SEMANTIC_Z, engine.SEMANTIC_DEPTH, engine.SEMANTIC_WEIGHT
        for z in (1.0, 1.5, 2.0):
            for depth in (3, 5, 10):
                for weight in (0.5, 1.0):
                    engine.SEMANTIC_Z, engine.SEMANTIC_DEPTH, engine.SEMANTIC_WEIGHT = z, depth, weight
                    result = evaluate(docs, sets, args.embedding)['hybride (production)']
                    rows[f'balayage z={z} profondeur={depth} poids={weight}'] = result
        engine.SEMANTIC_Z, engine.SEMANTIC_DEPTH, engine.SEMANTIC_WEIGHT = saved
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return
    print(f'| méthode | rappel@3 main ({len(sets["main"])}) | MRR main | rappel@3 paraphrases ({len(sets["paraphrase"])}) | MRR paraphrases |')
    print('|---|---|---|---|---|')
    for name, values in rows.items():
        m, p = values.get('main', ('-', '-')), values.get('paraphrase', ('-', '-'))
        print(f'| {name} | {m[0]} | {m[1]} | {p[0]} | {p[1]} |')


if __name__ == '__main__':
    main()
