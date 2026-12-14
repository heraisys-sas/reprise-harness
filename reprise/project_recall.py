"""« Déjà traité ? » (#520) : faits de la mémoire projet proches d'une demande, en lecture seule.

Reprend la fonction de rappel du Pilote Apple pour le chat Pilotage. Aucune
inférence : recherche littérale (orchestrator_memory.search_facts) par mots-clés
de la demande, classement par nombre de mots retrouvés. La demande arrive sur
stdin, jamais en argv (elle peut contenir un secret) ; rien n'est écrit.
"""
import argparse
import json
from pathlib import Path
import re
import sys

from app_paths import state_directory

MAX_KEYWORDS = 8
MAX_TEXT = 400
_WORD = re.compile(r"[\w'-]{5,}", re.UNICODE)
_STOP = frozenset((
    'alors', 'après', 'aussi', 'autre', 'avant', 'avoir', 'besoin', 'cette', 'comme', 'comment', 'contre',
    'depuis', 'doit', 'donc', 'elles', 'encore', 'entre', 'est-ce', 'faire', 'faut', 'leurs', 'mêmes',
    'notre', 'nous', 'parce', 'pendant', 'peut', 'plusieurs', 'pourquoi', 'quand', 'quelle', 'quelles',
    'quels', 'reprise', 'saurait', 'selon', 'serait', 'soient', 'votre', 'vous', 'about', 'there', 'these',
    'their', 'which', 'would', 'should', 'could', 'where', 'please',
))


def keywords(text):
    """Mots significatifs de la demande, dans l'ordre, sans doublon (au plus MAX_KEYWORDS)."""
    seen = []
    for word in _WORD.findall(str(text).casefold()):
        word = word.strip("'-")
        if len(word) >= 5 and word not in _STOP and word not in seen and not word.isdigit():
            seen.append(word)
    return seen[:MAX_KEYWORDS]


def recall(memory, project_id, text, limit=3):
    """[{id, text, matched, updated_at}] : faits retrouvés par le plus de mots-clés."""
    found, matched = {}, {}
    words = keywords(text)
    for word in words:
        for fact in memory.search_facts(project_id, word, limit=50):
            found[fact['id']] = fact
            matched.setdefault(fact['id'], []).append(word)
    ranked = sorted(found, key=lambda key: (-len(matched[key]), -(found[key].get('updated_at') or 0)))
    return {'keywords': words, 'facts': [
        {'id': key, 'text': found[key]['text'][:MAX_TEXT], 'matched': matched[key],
         'updated_at': found[key].get('updated_at')} for key in ranked[:max(1, min(int(limit), 10))]]}


def main(root, argv, stdin=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    sub = commands.add_parser('memory-recall', help='faits de la mémoire projet proches d\'une demande (JSON {"text"} sur stdin)')
    sub.add_argument('--project-id', required=True)
    sub.add_argument('--limit', type=int, default=3)
    args = parser.parse_args(argv)
    try:
        payload = json.load(stdin or sys.stdin)
        text = payload.get('text') if isinstance(payload, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise ValueError('demande vide')
        import orchestrator_memory
        memory = orchestrator_memory.Memory(state_directory(Path(root)))
        result = {'status': 'ok', **recall(memory, args.project_id, text, args.limit)}
    except (OSError, ValueError, json.JSONDecodeError) as error:
        # Coffre fermé, projet absent de la mémoire, état illisible : « indisponible », jamais « rien trouvé ».
        print(json.dumps({'status': 'unavailable', 'message': str(error)[:300]}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0
