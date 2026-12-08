import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import subprocess
import unicodedata
import time
import contextlib
import fcntl
from vault import load, save
from app_paths import native_binary


def words(text):
    text = ''.join(c for c in unicodedata.normalize('NFD', text.lower()) if not unicodedata.combining(c))
    return set(re.findall(r'[\w./-]+', text))


def cosine(a, b):
    if not a or not b or len(a) != len(b):
        return 0
    norm = math.sqrt(sum(v*v for v in a) * sum(v*v for v in b))
    return sum(x*y for x,y in zip(a,b))/norm if norm else 0


def embeddings(root, texts, binary=None):
    binary = binary or native_binary(root, 'Embedding')
    results = []
    started = time.monotonic()
    for offset in range(0, len(texts), 100):
        batch = texts[offset:offset + 100]
        remaining = 20 - (time.monotonic() - started)
        if remaining <= 0:
            results.extend({'chunks': None} for _ in texts[offset:])
            break
        try:
            p = subprocess.run([str(binary)], input=json.dumps(batch), text=True, capture_output=True, timeout=remaining)
            values = json.loads(p.stdout)
            if p.returncode == 0 and isinstance(values, list) and len(values) == len(batch):
                results.extend(values)
                continue
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        results.extend({'chunks': None} for _ in batch)
    return results

STOPWORDS = frozenset('''a au aux avec ce ces cet cette d dans de des du elle en est et il ils je l la le les leur leurs lui mais me meme mes mon n ne ni nos notre nous on ou par pas pour qu que qui s sa sans se ses son sont sur ta te tes ton tu un une vos votre vous y
an and are as at be by for from in is it of on or the to with'''.split())
RRF_K = 60
SEMANTIC_DEPTH = 5  # rangs sémantiques retenus par la fusion
SEMANTIC_Z = 1.5  # plancher : cosinus >= moyenne + Z écarts-types du corpus (cosinus bruts ~0,85-0,95, anisotropes)
SEMANTIC_WEIGHT = 0.5  # poids RRF de la liste sémantique ; réglés sur tools/eval/search-eval (jeu main)
SEMANTIC_MIN_CORPUS = 5  # en dessous, pas de statistique fiable : lexical seul


def fold(text):
    return ''.join(c for c in unicodedata.normalize('NFD', text.lower()) if not unicodedata.combining(c))


def terms(text):
    """Termes BM25 : accents repliés, mots vides retirés, troncature à 6 caractères."""
    return [t[:6] for t in re.findall(r'[a-z0-9]+', fold(text)) if len(t) > 1 and t not in STOPWORDS]


def bm25(query_terms, documents, k1=1.2, b=0.75):
    count = len(documents)
    average = sum(map(len, documents)) / max(1, count)
    frequency = {}
    for document in documents:
        for term in set(document):
            frequency[term] = frequency.get(term, 0) + 1
    scores = []
    for document in documents:
        score = 0.0
        for term in set(query_terms):
            tf = document.count(term)
            if tf:
                idf = math.log(1 + (count - frequency[term] + 0.5) / (frequency[term] + 0.5))
                score += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * len(document) / max(1e-9, average)))
        scores.append(score)
    return scores


def space(embedding):
    """Espace vectoriel (modèle, révision, dimension) ; None sans vecteur."""
    if not isinstance(embedding, dict) or not embedding.get('chunks'):
        return None
    return (embedding.get('model'), embedding.get('revision'), embedding.get('dimension'))


def embed_documents(root, texts, binary=None):
    """Un embedding par texte : {model, revision, dimension, chunks} ou {} si indisponible.

    Le binaire découpe lui-même sur les frontières de tokens du modèle (<= 256 par morceau).
    """
    out = []
    for item in embeddings(root, list(texts), binary):
        vectors = item.get('chunks') if isinstance(item, dict) else None
        if vectors and all(isinstance(v, list) and len(v) == item.get('dimension') for v in vectors):
            out.append({'model': item.get('model'), 'revision': item.get('revision'), 'dimension': item.get('dimension'),
                        'chunks': [[round(x, 5) for x in v] for v in vectors]})
        else:
            out.append({})
    return out


def embed_documents_with(binary, texts):
    return embed_documents(None, texts, binary)


def rank(query, documents, query_embedding=None, limit=8):
    """Fusion par rang (RRF) de BM25 et du cosinus contextuel, dans un seul espace vectoriel.

    documents : [{'id', 'text', 'embedding'}]. Renvoie les documents retenus avec
    score RRF, palier (« Très proche », « Proche », « Mot-clé ») et raison lisible.
    """
    query_terms = terms(query)
    lexical = bm25(query_terms, [terms(d['text']) for d in documents])
    query_space = space(query_embedding)
    vector = query_embedding['chunks'][0] if query_space else None
    semantic = [max(cosine(vector, c) for c in d['embedding']['chunks'])
                if query_space and space(d.get('embedding')) == query_space else None for d in documents]
    comparable = [s for s in semantic if s is not None]
    if len(comparable) >= SEMANTIC_MIN_CORPUS:
        mean = sum(comparable) / len(comparable)
        floor = mean + SEMANTIC_Z * math.sqrt(sum((s - mean) ** 2 for s in comparable) / len(comparable))
    else:
        floor = math.inf
    lexical_order = [i for i in sorted(range(len(documents)), key=lambda i: -lexical[i]) if lexical[i] > 0]
    semantic_order = [i for i in sorted((i for i, s in enumerate(semantic) if s is not None), key=lambda i: -semantic[i])
                      if semantic[i] >= floor][:SEMANTIC_DEPTH]
    fused = {}
    for order, weight in ((lexical_order, 1.0), (semantic_order, SEMANTIC_WEIGHT)):
        for position, i in enumerate(order):
            fused[i] = fused.get(i, 0) + weight / (RRF_K + position + 1)
    lexical_set, semantic_set = set(lexical_order), set(semantic_order)
    query_set = set(query_terms)
    results = []
    for i in sorted(fused, key=lambda i: -fused[i])[:limit]:
        shared = sorted({w for w in re.findall(r'[a-z0-9]+', fold(documents[i]['text'])) if w[:6] in query_set and w not in STOPWORDS})[:4]
        if i in lexical_set and i in semantic_set:
            tier, reason = 'Très proche', 'mots communs (' + ', '.join(shared) + ') et sens voisin'
        elif i in semantic_set:
            tier, reason = 'Proche', 'sens voisin sans mot commun'
        else:
            tier, reason = 'Mot-clé', 'mots communs : ' + ', '.join(shared)
        results.append({'index': i, 'score': round(fused[i] * (RRF_K + 1) / (1 + SEMANTIC_WEIGHT), 4), 'tier': tier, 'reason': reason})
    return results


def search(state, root, query):
    from detect import scan_all
    snapshot = scan_all()
    docs = {}
    for item in snapshot['sessions']:
        ident = item['provider'] + ':' + item['id']
        docs[ident] = {'title': item['title'], 'provider': item['provider'], 'text': item['label'], 'updated': item['updated']}
    for key, item in snapshot.get('analysis', {}).get('results', {}).items():
        docs[key] = {'title': item['title'], 'provider': item['provider'], 'text': item['status'] + ' ' + item['reason'] + ' ' + item['evidence'], 'updated': item['updated']}
    docs = {k:v for k,v in docs.items() if v['updated'] >= time.time() - 7*86400}
    query_embedding = embed_documents(root, [query])[0]
    query_space = space(query_embedding)
    with encrypted_index(state) as db:
        schema(db)
        db.execute('BEGIN IMMEDIATE')
        stored = {r[0]: (r[1], json.loads(r[2] or '{}')) for r in db.execute('SELECT id,digest,embedding FROM documents')}
        changed = []
        for key, doc in docs.items():
            doc['full'] = doc['title'] + '\n' + doc['text']
            doc['digest'] = hashlib.sha256(doc['full'].encode()).hexdigest()
            previous = stored.get(key)
            # Re-embed on new content, missing vectors, or another vector space (model/revision/dimension).
            if previous is None or previous[0] != doc['digest'] or space(previous[1]) is None or (query_space and space(previous[1]) != query_space):
                changed.append(key)
        vectors = embed_documents(root, [docs[k]['full'] for k in changed]) if changed else []
        for key, vector in zip(changed, vectors):
            doc = docs[key]
            db.execute("INSERT OR REPLACE INTO documents ('id','digest','title','provider','text','embedding','updated') VALUES (?,?,?,?,?,?,?)", (key,doc['digest'],doc['title'],doc['provider'],doc['text'],json.dumps(vector),doc['updated']))
        for key in stored.keys() - docs.keys():
            db.execute('DELETE FROM documents WHERE id=?', (key,))
        rows = [dict(id=r[0], title=r[1], provider=r[2], body=r[3], text=r[1] + '\n' + r[3], embedding=json.loads(r[4] or '{}'))
                for r in db.execute('SELECT id,title,provider,text,embedding FROM documents')]
        ranked = rank(query, rows, query_embedding)
        # Sujets on-device (#393) : au plus 3 générations par appel, cache
        # (digest, version) + debounce 10 min, jamais bloquant (cf. thread_subject).
        try:
            from thread_subject import refresh_subjects
            refresh_subjects(db, [rows[r['index']]['id'] for r in ranked[:limit]])
        except Exception:
            pass
        subjects = {}
        try:
            for r in db.execute('SELECT id,subject,subject_source FROM documents'):
                if r[1]:
                    subjects[r[0]] = (r[1], r[2] or 'raw')
        except Exception:
            subjects = {}
    compatible = sum(1 for r in rows if query_space and space(r['embedding']) == query_space)
    results = []
    for r in ranked:
        doc_id = rows[r['index']]['id']
        entry = dict(id=doc_id, title=rows[r['index']]['title'], provider=rows[r['index']]['provider'],
                     text=rows[r['index']]['body'][:600], score=r['score'], tier=r['tier'], reason=r['reason'])
        if doc_id in subjects:
            entry['subject'], entry['subject_source'] = subjects[doc_id]
        results.append(entry)
    return {'results': results, 'semantic_available': bool(query_space), 'semantic_partial': bool(query_space) and compatible < len(rows), 'scope': 'États récents et comptes rendus déjà analysés · index privé'}


def near(state, root, text, candidates, k=3):
    """« Proche de » : top-k des candidats ({id, title, text?, state?}) pour un texte.

    Lecture seule vis-à-vis des sources (aucune écriture GitHub) ; les vecteurs des
    candidats sont mis en cache dans l'index chiffré, par empreinte du texte.
    """
    k = max(1, min(int(k), 20))
    docs = [dict(id=str(c['id']), title=str(c.get('title', '')), state=c.get('state'),
                 text=(str(c.get('title', '')) + '\n' + str(c.get('text') or ''))[:4000]) for c in candidates[:500] if isinstance(c, dict) and 'id' in c]
    query_embedding = embed_documents(root, [text[:4000]])[0]
    query_space = space(query_embedding)
    digests = [hashlib.sha256(d['text'].encode()).hexdigest() for d in docs]
    context = encrypted_index(state) if state is not None else contextlib.nullcontext(None)
    with context as db:
        cached = {}
        if db is not None:
            schema(db)
            db.execute('BEGIN IMMEDIATE')
            cached = {r[0]: json.loads(r[1]) for r in db.execute('SELECT digest,embedding FROM vectors')}
        missing = sorted({h for h in digests if query_space and space(cached.get(h)) != query_space})
        order = {h: i for i, h in enumerate(digests)}
        for h, vector in zip(missing, embed_documents(root, [docs[order[h]]['text'] for h in missing]) if missing else []):
            cached[h] = vector
            if db is not None and space(vector):
                db.execute('INSERT OR REPLACE INTO vectors VALUES (?,?,?)', (h, json.dumps(vector), time.time()))
        if db is not None and digests:
            db.executemany('UPDATE vectors SET used=? WHERE digest=?', [(time.time(), h) for h in set(digests)])
    for d, h in zip(docs, digests):
        d['embedding'] = cached.get(h, {})
    results = [dict(id=docs[r['index']]['id'], title=docs[r['index']]['title'], state=docs[r['index']]['state'],
                    score=r['score'], tier=r['tier'], reason=r['reason']) for r in rank(text, docs, query_embedding, limit=k)]
    return {'results': results, 'semantic_available': bool(query_space), 'wording': 'proche de'}


def schema(db):
    db.execute('PRAGMA secure_delete=ON')
    db.execute('CREATE TABLE IF NOT EXISTS documents (id TEXT PRIMARY KEY, digest TEXT, title TEXT, provider TEXT, text TEXT, embedding TEXT, updated REAL DEFAULT 0)')
    if 'updated' not in {r[1] for r in db.execute('PRAGMA table_info(documents)')}:
        db.execute('ALTER TABLE documents ADD COLUMN updated REAL DEFAULT 0')
    # Sujets on-device (#393) : migration idempotente, le titre source reste intact.
    for name, decl in (('subject', 'TEXT'), ('subject_source', 'TEXT'), ('subject_digest', 'TEXT'),
                       ('subject_version', 'INTEGER'), ('generated_at', 'REAL')):
        if name not in {r[1] for r in db.execute('PRAGMA table_info(documents)')}:
            db.execute('ALTER TABLE documents ADD COLUMN %s %s' % (name, decl))
    db.execute('CREATE TABLE IF NOT EXISTS maintenance (id INTEGER PRIMARY KEY, cleaned REAL)')
    db.execute('CREATE TABLE IF NOT EXISTS vectors (digest TEXT PRIMARY KEY, embedding TEXT, used REAL)')
    db.commit()


def columns():
    """Positions nommées des colonnes d'un row documents (index numériques stables)."""
    names = ('id', 'digest', 'title', 'provider', 'text', 'embedding', 'updated',
             'subject', 'subject_source', 'subject_digest', 'subject_version', 'generated_at')
    return {name: index for index, name in enumerate(names)}


@contextlib.contextmanager
def encrypted_index(state):
    folder = state / 'search.noindex'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / 'index.enc'
    legacy = folder / 'index.sqlite'
    with (folder / 'index.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        db = sqlite3.connect(':memory:')
        try:
            if path.exists():
                db.deserialize(load(path, 'search-index-v1'))
            elif legacy.exists():
                with contextlib.closing(sqlite3.connect(legacy.as_uri() + '?mode=ro', uri=True)) as old:
                    old.backup(db)
            schema(db)
            yield db
            db.commit()
            save(path, db.serialize(), 'search-index-v1')
            if legacy.exists():
                legacy.unlink()
                for suffix in ('-wal', '-shm', '-journal'):
                    Path(str(legacy)+suffix).unlink(missing_ok=True)
        finally:
            db.close()


def cleanup(state, clear=False, now=None):
    now = time.time() if now is None else now
    folder = state / 'search.noindex'
    if not any((folder / name).exists() for name in ('index.enc', 'index.sqlite')):
        return 0
    with encrypted_index(state) as db:
        db.execute('BEGIN IMMEDIATE')
        last = db.execute('SELECT cleaned FROM maintenance WHERE id=1').fetchone()
        if not clear and last and now-last[0] < 86400:
            return 0
        removed = db.execute('DELETE FROM documents' if clear else 'DELETE FROM documents WHERE updated<?', () if clear else (now-7*86400,)).rowcount
        db.execute('DELETE FROM vectors' if clear else 'DELETE FROM vectors WHERE used<?', () if clear else (now-7*86400,))
        db.execute('INSERT OR REPLACE INTO maintenance VALUES (1,?)', (now,))
        db.commit()
        if removed:
            db.execute('VACUUM')
    return removed
