"""Services enfants de Reprise.app (#564) : `reprise service-run <nom>`.

Reprise.app lance chaque service avec ce point d'entrée et en reste le père
(décision opérateur 16/12, #564). Le service prépare son état (jetons, projet),
arme le garde-fou d'orphelin (parent_guard, kqueue NOTE_EXIT) puis sert au premier
plan dans ce même processus : aucun Popen détaché, aucun start_new_session.
Reprise observe sa fin et le relance elle-même (délai croissant, disjoncteur).
"""
import sys

import parent_guard

SERVICES = ('quick-apply', 'checkpoint-completions')


def _quick_apply():
    import claude_desktop_quick
    import desktop_mode
    argv = desktop_mode.daemon_argv()
    state = argv[argv.index('--state') + 1]
    # Jeton d'arrêt écrit seulement verrou tenu : jamais celui d'un daemon encore vivant.
    return claude_desktop_quick.main(argv + ['--reclaim-stale-socket'],
                                     on_owned=lambda: desktop_mode.prepare_supervised(state))


def _checkpoint():
    import checkpoint_completions
    import service_supervisor
    service_supervisor.checkpoint_prepare()
    return checkpoint_completions.main(service_supervisor.checkpoint_args())


RUNNERS = {'quick-apply': _quick_apply, 'checkpoint-completions': _checkpoint}


def main(argv, environ=None, install=parent_guard.install):
    if len(argv) != 1 or argv[0] not in RUNNERS:
        print('usage : reprise service-run {%s}' % '|'.join(SERVICES), file=sys.stderr)
        return 2
    if parent_guard.parent_pid(environ) is None:
        print('refus : %s est lancé par Reprise.app (%s absent) ; ouvrez Reprise (#564).'
              % (argv[0], parent_guard.ENV), file=sys.stderr)
        return 2
    install(environ)
    return RUNNERS[argv[0]]() or 0
