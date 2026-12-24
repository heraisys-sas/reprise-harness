#!/usr/bin/env python3
"""Pose question-metaai.md à Meta AI par la voie opérateur de Reprise, puis affiche sa réponse.

Relancer la commande reprend l'attente sans reposer la question, tant que son texte ne change pas.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
REPRISE = HERE.parent.parent / 'reprise' / 'reprise'
QUESTION = HERE / 'question-metaai.md'
ANSWER, KEY = HERE / 'rapport-metaai.txt', HERE / 'rapport-metaai-cle.txt'
WAIT_SECONDS, POLL_SECONDS = 900, 5


def reprise(*args, request=None):
    done = subprocess.run([sys.executable, str(REPRISE), *args], text=True, stdout=subprocess.PIPE,
                          input=None if request is None else json.dumps(request))
    try:
        return json.loads(done.stdout)
    except ValueError:
        sys.exit('Réponse illisible de Reprise (code %d).' % done.returncode)


def read(key):
    """Dernier reçu de la demande et son contenu complet, lu page par page."""
    text, offset = '', 0
    while offset is not None:
        page = reprise('delegate-receipt', '--request-key', key, '--view', 'page', '--offset', str(offset))
        if 'text' not in page:
            sys.exit('Demande illisible : ' + str(page.get('message') or page.get('status')))
        text, offset = text + page['text'], page.get('next_offset')
    return page, json.loads(text)


def send(question, digest):
    """Envoie la question une fois ; la clé n'est gardée que si Meta AI l'a reçue."""
    key = 'avis-acp-metaai-%s-%d' % (digest, time.time())
    sent = reprise('delegate', request={'question': question, 'kind': 'expertise', 'backend': 'metaai',
                                        'request_key': key})
    if sent.get('status') != 'admitted':
        reason = sent.get('message') or sent.get('reason')
        if not reason and sent.get('available'):
            reason = read(key)[1].get('reason')
        sys.exit('Question non transmise : ' + str(reason or sent.get('status')))
    KEY.write_text(key, encoding='utf-8')
    return key


def main():
    question = QUESTION.read_text(encoding='utf-8')
    digest = hashlib.sha256(question.encode()).hexdigest()[:12]
    key = KEY.read_text(encoding='utf-8') if KEY.exists() else ''
    if digest not in key:
        key = send(question, digest)
    print('Question transmise. Attente de Meta AI, 15 minutes au plus…', file=sys.stderr)
    deadline = time.monotonic() + WAIT_SECONDS
    while not (found := read(key))[0].get('completed'):
        if time.monotonic() > deadline:
            sys.exit('Pas encore de réponse. Relancez la même commande : la question ne sera pas reposée.')
        time.sleep(POLL_SECONDS)
    page, result = found
    if page.get('task_status') != 'answered':
        KEY.unlink()
        sys.exit('Meta AI a échoué ; relancer reposera la question. Détail : ' + json.dumps(result, ensure_ascii=False))
    answer = 'Confiance annoncée : %s\n\n%s\n' % (result.get('confiance'), result.get('reponse') or result)
    ANSWER.write_text(answer, encoding='utf-8')
    print(answer)


if __name__ == '__main__':
    main()
