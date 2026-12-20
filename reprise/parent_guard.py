"""Garde-fou d'orphelin (#564) : un service lancé par Reprise.app meurt avec elle.

Reprise passe son pid dans REPRISE_PARENT_PID. Le service enregistre ce pid dans
kqueue (EVFILT_PROC / NOTE_EXIT) : le noyau le prévient de la fin de Reprise, même
après un crash ou un SIGKILL, sans sondage. Il sort alors aussitôt (os._exit) : un
service sans père n'a plus de superviseur, il ne doit pas survivre (décision
opérateur 16/12, #564). Sans la variable (lancement manuel, tests), rien n'est armé.
"""
import os
import select
import threading

ENV = 'REPRISE_PARENT_PID'
EXIT_CODE = 75  # EX_TEMPFAIL : le superviseur relancera s'il revient


def parent_pid(environ=None):
    """Pid du père déclaré, ou None si absent ou invalide."""
    value = (environ if environ is not None else os.environ).get(ENV, '').strip()
    if not value.isdigit():
        return None
    pid = int(value)
    return pid if pid > 1 else None


def _exit():
    os._exit(EXIT_CODE)


_LOW_FDS = 20


def _kqueue():
    """kqueue sur un descripteur >= 20 (#564 lot 2).

    Le holder ChatGPT réaffecte les fd 3/4 au pipe CDP de ReChatGPT
    (launch_cdp_process) : un kqueue créé sur 3 ou 4 serait écrasé, et le garde-fou
    sortirait à tort. Les descripteurs bas libres sont occupés le temps de la création.
    """
    placeholders = []
    try:
        while True:
            fd = os.open(os.devnull, os.O_RDONLY)
            if fd >= _LOW_FDS:
                os.close(fd)
                break
            placeholders.append(fd)
        return select.kqueue()
    finally:
        for fd in placeholders:
            os.close(fd)


def install(environ=None, on_exit=_exit, getppid=os.getppid):
    """Arme le garde-fou ; retourne le pid surveillé, ou None si rien n'est armé.

    Le pid est enregistré avant la vérification de getppid() : un père déjà mort
    au moment de l'armement (ppid 1, ou kevent ESRCH) déclenche on_exit sans attendre.
    """
    pid = parent_pid(environ)
    if pid is None:
        return None
    if not hasattr(select, 'kqueue'):
        # Hors macOS/BSD (CI Linux) : seul le contrôle du ppid au démarrage reste possible.
        if getppid() != pid:
            on_exit()
        return pid
    try:
        queue = _kqueue()
        event = select.kevent(pid, filter=select.KQ_FILTER_PROC,
                              flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                              fflags=select.KQ_NOTE_EXIT)
        queue.control([event], 0, 0)
    except ProcessLookupError:
        on_exit()
        return pid
    except OSError:
        # kqueue indisponible : repli sur le seul contrôle du ppid au démarrage.
        if getppid() != pid:
            on_exit()
        return pid
    if getppid() != pid:
        queue.close()
        on_exit()
        return pid

    def wait():
        try:
            while True:
                for ready in queue.control(None, 1, None):
                    if ready.ident == pid and ready.fflags & select.KQ_NOTE_EXIT:
                        on_exit()
                        return
        except OSError:
            on_exit()

    threading.Thread(target=wait, name='reprise-parent-guard', daemon=True).start()
    return pid
