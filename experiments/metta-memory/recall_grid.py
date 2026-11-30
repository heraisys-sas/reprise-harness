"""Grille de rappel du spike #328 : déterministe, identique pour tous les contextes.

Une question = groupes regex (tous requis, texte normalisé : casse, accents, espaces)
ou identifiants verbatim (texte NON normalisé). Issue : correct / absent / inverse
(un motif d'inversion préécrit est présent alors que la réponse correcte manque).
"""
import re
import unicodedata

APOSTROPHE = chr(0x2019)


def normalize(text):
    text = unicodedata.normalize('NFKD', text.replace(APOSTROPHE, "'"))
    text = ''.join(c for c in text if not unicodedata.combining(c)).lower()
    return re.sub(r'\s+', ' ', text)


def grade(question, context, folded=None):
    folded = normalize(context) if folded is None else folded
    if question.get('verbatim'):
        ok = all(v in context for v in question['verbatim'])
    else:
        ok = all(re.search(g, folded, re.S) for g in question['g'])
    if ok:
        return 'correct'
    target = context if question.get('verbatim') else folded
    if any(re.search(f, target, re.S) for f in question.get('flip', [])):
        return 'inverse'
    return 'absent'


def score(questions, context):
    folded = normalize(context)
    return {q['id']: grade(q, context, folded) for q in questions}
