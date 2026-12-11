"""Présence de l'opérateur pour une écriture précise (#438).

Décision opérateur 11/12 (#438, https://github.com/heraisys-sas/reprise-harness/issues/438#issuecomment-7629387060) :
confirmation dans l'app par Touch ID / mot de passe macOS liée au sha256 de la proposition.

La CLI appelle elle-même le helper natif Presence (LocalAuthentication) juste avant
d'écrire : la boîte système affiche l'opération et son empreinte, et seule une
réponse positive portant le même sha256 donne auth='presence'. Un agent peut faire
apparaître la demande, jamais la valider à la place de l'humain. Sans helper, sans
Touch ID ni mot de passe, ou sur annulation : refus nommé, aucune écriture.
"""
import json
import re
import subprocess

from app_paths import native_binary
from pathlib import Path

ROOT = Path(__file__).resolve().parent
AUTH = 'presence'


class PresenceRefused(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


MESSAGES = {
    'cancelled': "Confirmation annulée : rien n'a été écrit.",
    'refused': "Confirmation refusée par macOS : rien n'a été écrit.",
    'unavailable': "Ni Touch ID ni mot de passe macOS disponibles pour confirmer : utilisez la commande Terminal.",
    'invalid_request': 'Demande de confirmation invalide.',
    'helper_absent': "Helper Presence absent de cette installation : reconstruisez l'app (native-install) ou utilisez la commande Terminal.",
}


def confirm(sha256, reason, run=subprocess.run, binary=None):
    """True seulement si le helper confirme ce sha256 précis ; sinon PresenceRefused nommé."""
    if not isinstance(sha256, str) or not re.fullmatch(r'[0-9a-f]{64}', sha256):
        raise PresenceRefused('invalid_request', MESSAGES['invalid_request'])
    executable = Path(binary) if binary else native_binary(ROOT, 'Presence')
    if not executable.is_file():
        raise PresenceRefused('helper_absent', MESSAGES['helper_absent'])
    try:
        result = run([str(executable)], input=json.dumps({'reason': reason[:300], 'sha256': sha256}),
                     text=True, capture_output=True, timeout=120)
        answer = json.loads(result.stdout or '{}')
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise PresenceRefused('refused', MESSAGES['refused']) from None
    if result.returncode == 0 and answer.get('confirmed') is True and answer.get('sha256') == sha256:
        return True
    code = answer.get('code') if answer.get('code') in MESSAGES else 'refused'
    raise PresenceRefused(code, MESSAGES[code])


def write_auth(sha256, reason, presence, isatty, confirmer=confirm):
    """'tty' au terminal ; sinon 'presence' après confirmation explicite ; sinon 'no_tty' (refus par reprise_gh)."""
    if isatty():
        return 'tty'
    if presence:
        confirmer(sha256, reason)
        return AUTH
    return 'no_tty'
