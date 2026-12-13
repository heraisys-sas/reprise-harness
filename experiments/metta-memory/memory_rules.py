"""Règles de cycle de vie de la mémoire (spike #328) : spécification commune + moteur de référence SQLite.

Les deux moteurs (ce fichier, et engine_metta.py + memory.metta) reçoivent EXACTEMENT les mêmes
atomes : faits, paires candidates (dup, opp) calculées ici par une similarité lexicale déterministe.
Règles :
  M1 dédup         dup(a,b), b<a, même portée -> a fusionné dans b ; accès(b) += 1 par source d'autorité
  M2 contradiction opp(a,b), même portée -> le perdant est remplacé ; arbitrage par autorité
                   (operateur 3 > recu 2 > assistant 1), puis le plus récent (seq) ; jamais par l'AFM
  M3 promotion     accès >= 2 comptés seulement pour les sources operateur/recu (un fait assistant souvent relu
                   n'est jamais promu)
  M4 élagage       seq < horizon ET kind = fait ET source = assistant ET non promu ; interdits, consignes,
                   décisions, corrections, questions ouvertes et incertitudes ne sont jamais élagués par le temps
  M5 portée        le rendu ne lit que les faits de la portée demandée (session, agent)
  M6 provenance    chaque fait rendu porte [portée:seq source] ; chaque exclusion porte sa règle
"""
import re
import sqlite3
import unicodedata

AUTHORITY = {'operateur': 3, 'recu': 2, 'assistant': 1}
STOP = set('le la les un une des de du et ou a au aux en dans pour par sur avec sans pas ne que qui est sont '
           'il elle on nous vous ce cette ces se sa son ses the a an of to in on for with and or is are be '
           'not no it this that as at by from doit faut peut plus tout tous'.split())
DUP_J, OPP_J = 0.8, 0.45


def words(text):
    t = unicodedata.normalize('NFKD', text.lower())
    t = ''.join(c for c in t if not unicodedata.combining(c))
    return {w for w in re.findall(r'[a-z0-9_.#/-]{3,}', t) if w not in STOP}


def jaccard(a, b):
    return len(a & b) / float(len(a | b)) if a and b else 0.0


def candidate_pairs(facts):
    """facts : liste de dicts {id, scope, seq, kind, statement, negated, source}. Rend (dup, opp)."""
    ws = {f['id']: words(f['statement']) for f in facts}
    dup, opp = [], []
    by_scope = {}
    for f in facts:
        by_scope.setdefault(f['scope'], []).append(f)
    for group in by_scope.values():
        for i, a in enumerate(group):
            for b in group[:i]:
                j = jaccard(ws[a['id']], ws[b['id']])
                if a['negated'] != b['negated'] and j >= OPP_J:
                    opp.append((a['id'], b['id']))
                elif a['negated'] == b['negated'] and j >= DUP_J:
                    dup.append((max(a['id'], b['id']), min(a['id'], b['id'])))
    return sorted(set(dup)), sorted(set(opp))


def horizon(facts):
    seqs = sorted(f['seq'] for f in facts)
    return seqs[len(seqs) // 2] if seqs else 0


SCHEMA = '''
CREATE TABLE fact(id INTEGER PRIMARY KEY, scope TEXT, seq INT, kind TEXT, neg INT, src TEXT, auth INT);
CREATE TABLE dup(a INT, b INT);
CREATE TABLE opp(a INT, b INT);
'''


def run_reference(facts, dup, opp, hz):
    """Moteur de référence : SQL pur. Rend {merged:{id:b}, superseded:{id:(winner,'M2')}, promoted:set, pruned:set}."""
    db = sqlite3.connect(':memory:')
    db.executescript(SCHEMA)
    db.executemany('INSERT INTO fact VALUES (?,?,?,?,?,?,?)',
                   [(f['id'], f['scope'], f['seq'], f['kind'], int(f['negated']), f['source'], AUTHORITY[f['source']])
                    for f in facts])
    db.executemany('INSERT INTO dup VALUES (?,?)', dup)
    db.executemany('INSERT INTO opp VALUES (?,?)', opp)
    merged = dict(db.execute('SELECT a, MIN(b) FROM dup GROUP BY a'))
    # M2 : perdant = autorité plus faible, ou autorité égale et seq plus ancien
    superseded = {}
    for loser, winner in sorted(db.execute('''
        SELECT CASE WHEN (fa.auth, fa.seq) < (fb.auth, fb.seq) THEN fa.id ELSE fb.id END,
               CASE WHEN (fa.auth, fa.seq) < (fb.auth, fb.seq) THEN fb.id ELSE fa.id END
        FROM opp JOIN fact fa ON fa.id = opp.a JOIN fact fb ON fb.id = opp.b''')):
        superseded.setdefault(loser, winner)
    promoted = {r[0] for r in db.execute('''
        SELECT f.id FROM fact f WHERE f.src IN ('operateur','recu')
          AND 1 + (SELECT COUNT(*) FROM dup d JOIN fact g ON g.id = d.a
                   WHERE d.b = f.id AND g.src IN ('operateur','recu')) >= 2''')}
    pruned = {r[0] for r in db.execute(
        "SELECT id FROM fact WHERE seq < ? AND kind = 'fait' AND src = 'assistant'", (hz,))} - promoted
    return {'merged': merged, 'superseded': superseded, 'promoted': promoted, 'pruned': pruned}


SECTIONS = (('interdit', 'Interdits'), ('correction', 'Corrections de l\'opérateur'), ('decision', 'Décisions'),
            ('consigne', 'Consignes'), ('incertain', 'Effets incertains'), ('question_ouverte', 'Questions ouvertes'),
            ('fait', 'Faits'))


def render(facts, verdict, scope, ledger):
    """M5/M6 : rendu de la seule portée demandée, provenance sur chaque ligne, registre verbatim à la fin."""
    drop = set(verdict['merged']) | set(verdict['superseded']) | verdict['pruned']
    keep = [f for f in facts if f['scope'] == scope and f['id'] not in drop]
    out = ['# Checkpoint de passage (portée %s)' % scope]
    for kind, title in SECTIONS:
        rows = [f for f in keep if f['kind'] == kind]
        if not rows:
            continue
        out.append('## ' + title)
        for f in sorted(rows, key=lambda f: (-(f['id'] in verdict['promoted']), f['seq'])):
            star = '*' if f['id'] in verdict['promoted'] else ''
            out.append('- %s%s [%s:%s %s]' % (star, f['statement'], scope, f['seq'], f['source']))
    if ledger:
        out.append('## Registre verbatim (identifiants, reçus, verdicts)')
        out.extend('- ' + x for x in ledger)
    return '\n'.join(out)
