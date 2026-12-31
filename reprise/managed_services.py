"""Services enfants de Reprise.app (#564) : `reprise service-run <nom>`.

Reprise.app lance chaque service avec ce point d'entrée et en reste le père
(décision opérateur 16/12, #564). Le service prépare son état (jetons, projet),
arme le garde-fou d'orphelin (parent_guard, kqueue NOTE_EXIT) puis sert au premier
plan dans ce même processus : aucun Popen détaché, aucun start_new_session.
Reprise observe sa fin et le relance elle-même (délai croissant, disjoncteur).
"""
import json
import sys

import parent_guard

SERVICES = ('quick-apply', 'checkpoint-completions', 'chatgpt-holder', 'codexd', 'metaaid')
LOCK_HELD_EXIT = 73     # service déjà tenu par un autre processus (ChildService : running_external)
UNAVAILABLE_EXIT = 78   # programme absent (ChildService : absent, sans relance)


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


def _chatgpt_holder():
    # Holder ChatGPT (#564, lot 2) : possède ReChatGPT (pipe CDP), qui devient petit-enfant
    # de Reprise. Un holder détaché d'avant #564 encore vivant → 73, repris à son arrêt.
    import chatgpt_desktop_pipe
    outcome = chatgpt_desktop_pipe.serve(name='dedicated', supervised=True)
    print(json.dumps(outcome, sort_keys=True, ensure_ascii=False), file=sys.stderr)
    reason = outcome.get('reason')
    if reason == 'holder_already_running':
        return LOCK_HELD_EXIT
    if reason == 'binary_unavailable':
        return UNAVAILABLE_EXIT
    return 0 if outcome.get('status') == 'holder_stopped' else 1


def _codexd():
    # codexd (#564 lot 4, décision opérateur 17/12) : intermédiaire qui possède codex
    # app-server (petit-enfant de Reprise) ; garde-fou → arrêt de codex avant la sortie.
    import codex_daemon
    return codex_daemon.serve_supervised()


def _metaaid():
    # #564 lot 3 : pont fichiers Meta AI supervisé par Reprise.app (verrou metaaid.lock ;
    # retourne LOCK_HELD_EXIT si le LaunchAgent hérité app.reprise.metaaid tourne encore).
    import metaaid
    return metaaid.main(supervised=True)


def _codexd_guard_exit():
    import codex_daemon
    codex_daemon.guard_exit()


def _holder_guard_exit():
    import chatgpt_desktop_pipe
    chatgpt_desktop_pipe.guard_exit()


RUNNERS = {'quick-apply': _quick_apply, 'checkpoint-completions': _checkpoint,
           'chatgpt-holder': _chatgpt_holder, 'codexd': _codexd, 'metaaid': _metaaid}
# Sortie du garde-fou propre au service : le holder ferme d'abord sa copie ReChatGPT.
GUARD_EXITS = {'chatgpt-holder': _holder_guard_exit, 'codexd': _codexd_guard_exit}


def main(argv, environ=None, install=parent_guard.install):
    if len(argv) != 1 or argv[0] not in RUNNERS:
        print('usage : reprise service-run {%s}' % '|'.join(SERVICES), file=sys.stderr)
        return 2
    if parent_guard.parent_pid(environ) is None:
        print('refus : %s est lancé par Reprise.app (%s absent) ; ouvrez Reprise (#564).'
              % (argv[0], parent_guard.ENV), file=sys.stderr)
        return 2
    if argv[0] in GUARD_EXITS:
        install(environ, on_exit=GUARD_EXITS[argv[0]])
    else:
        install(environ)
    return RUNNERS[argv[0]]() or 0
