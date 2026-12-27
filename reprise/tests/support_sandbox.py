"""Tests lancés dans le bac à sable de Reprise (`reprise_verify`, #431).

Deux capacités y manquent, voulu par le profil : `/bin/ps` (programme setuid, que sandbox-exec
refuse de lancer) et le Trousseau. Les processus se lisent donc par libproc ; ce qui exige
vraiment `ps` ou le Trousseau est sauté avec sa raison, et tourne hors du bac à sable.
"""
import ctypes
import os
import unittest

IN_SANDBOX = os.environ.get('REPRISE_VERIFY') == '1'
requires_ps = unittest.skipIf(IN_SANDBOX, 'ps interdit dans le bac à sable de reprise_verify')
requires_keychain = unittest.skipIf(IN_SANDBOX, 'Trousseau interdit dans le bac à sable de reprise_verify')

PROC_PIDTBSDINFO = 3
SZOMB = 5


class _BSDInfo(ctypes.Structure):
    """struct proc_bsdinfo de <sys/proc_info.h>."""
    _fields_ = [(name, ctypes.c_uint32) for name in (
        'flags', 'status', 'xstatus', 'pid', 'ppid', 'uid', 'gid', 'ruid', 'rgid', 'svuid', 'svgid', 'rfu')] + [
        ('comm', ctypes.c_char * 16), ('name', ctypes.c_char * 32)] + [(name, ctypes.c_uint32) for name in (
            'nfiles', 'pgid', 'pjobc', 'tdev', 'tpgid')] + [
        ('nice', ctypes.c_int32), ('start_sec', ctypes.c_uint64), ('start_usec', ctypes.c_uint64)]


def process_table():
    """Même forme que `leftovers.table()`, sans `ps` ; processus de l'utilisateur seulement."""
    libproc = ctypes.CDLL('/usr/lib/libproc.dylib', use_errno=True)
    pids = (ctypes.c_int * 16384)()
    count = libproc.proc_listallpids(pids, ctypes.sizeof(pids))
    rows, info = {}, _BSDInfo()
    for pid in pids[:max(count, 0)]:
        # arg=1 : inclut les processus morts non récoltés.
        if libproc.proc_pidinfo(pid, PROC_PIDTBSDINFO, ctypes.c_uint64(1), ctypes.byref(info),
                                ctypes.sizeof(info)) == ctypes.sizeof(info):
            rows[pid] = (info.ppid, '%d.%06d' % (info.start_sec, info.start_usec), info.status == SZOMB)
    if not rows:
        raise ValueError('empty process table')
    return rows
