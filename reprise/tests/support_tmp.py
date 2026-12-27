"""Dossier temporaire au chemin court (limite AF_UNIX), inscriptible aussi sous reprise_verify."""
import os


def short_tmp(default='/tmp'):
    """TMPDIR dans le bac à sable de Reprise (seul dossier inscriptible, déjà court) ; default ailleurs."""
    return os.environ['TMPDIR'] if os.environ.get('REPRISE_VERIFY') == '1' and os.environ.get('TMPDIR') else default
