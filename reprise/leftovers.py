"""Processus restés après un tour d'agent (#711) : compter et avertir.

Reprise tue le groupe de processus de l'agent en fin de tour. Un descendant qui a ouvert sa
propre session (setsid) n'est plus dans ce groupe et lui survit. Ce module relève les
descendants pendant le tour, puis compte ceux qui tournent encore après l'arrêt du groupe.

- Relevé par `ps` : numéro, parent, état et heure de démarrage. Ni commande, ni dossier, ni
  environnement (il contient des clés, G2).
- Rien n'est arrêté, sauf la commande en cours d'un tour coupé à sa limite de temps, si
  l'appelant le demande (`stop_current`). Un processus déjà détaché de l'agent peut être
  voulu : il est compté, jamais arrêté.
- Le nombre est un minimum : un parent apparu et disparu entre deux relevés n'est pas vu.
- `processes_left: None` = non mesuré, jamais zéro. Un relevé en échec ne gêne pas le tour.
"""
import os
import signal
import subprocess
import threading
import time

INTERVAL = 2.0    # entre deux relevés
SETTLE = 1.0      # délai laissé à un processus en train de mourir
PS_TIMEOUT = 5.0
MAX_LISTED = 20
STOP_ROUNDS = 3   # une commande arrêtée peut avoir lancé un enfant entre deux relevés
# Heure et langue fixes : `lstart` reste comparable d'un relevé à l'autre.
PS_ENV = {'LC_ALL': 'C', 'TZ': 'UTC'}
NOTE = ("%d processus lancé(s) par l'agent tournent encore. Ils peuvent être voulus : "
        "Reprise ne les arrête pas.")


def table():
    """{pid: (parent, heure de démarrage, en attente de récolte)}."""
    done = subprocess.run(['/bin/ps', '-axo', 'pid=,ppid=,stat=,lstart='], env=PS_ENV, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=PS_TIMEOUT, check=True)
    rows = {}
    for line in done.stdout.splitlines():
        pid, parent, state, started = line.split(None, 3)
        rows[int(pid)] = (int(parent), started.strip(), state.startswith('Z'))
    if not rows:
        raise ValueError('empty process table')
    return rows


def _descendants(rows, start):
    """`start` et tous leurs descendants dans ce relevé."""
    children, found = {}, set(start)
    for pid, row in rows.items():
        children.setdefault(row[0], []).append(pid)
    pending = list(found)
    while pending:
        for pid in children.get(pending.pop(), ()):
            if pid not in found:
                found.add(pid)
                pending.append(pid)
    return found


class Watch:
    """À créer juste après le lancement, avant toute récolte de l'agent ; aucune méthode ne lève."""

    def __init__(self, pid):
        self.root, self.known, self.current, self.failed = pid, {}, {}, False
        self._stop = threading.Event()
        self._sample(first=True)
        self._thread = threading.Thread(target=self._loop, daemon=True)
        try:
            self._thread.start()
        except RuntimeError:  # plus de fil disponible : non mesuré, le tour continue
            self.failed = True

    def _sample(self, first=False):
        try:
            rows = table()
            if first:
                self.known[self.root] = rows[self.root][1]
            family = _descendants(rows, self._same(rows, self.known))
            self.known.update((pid, rows[pid][1]) for pid in family)
            attached = _descendants(rows, self._same(rows, {self.root: self.known[self.root]}))
            self.current = {pid: rows[pid][1] for pid in attached if pid != self.root}
        except Exception:
            self.failed, self.current = True, {}

    @staticmethod
    def _same(rows, processes):
        return {pid for pid, started in processes.items() if pid in rows and rows[pid][1] == started}

    def _loop(self):
        while not self._stop.wait(INTERVAL):
            self._sample()

    def stop(self):
        """Dernier relevé, à faire avant l'arrêt du groupe : après, les filiations sont perdues."""
        self._stop.set()
        if self.failed:
            return
        self._thread.join(PS_TIMEOUT + 1)
        if self._thread.is_alive():
            self.failed = True
        else:
            self._sample()

    def stop_current(self):
        """Après `stop()` et l'arrêt du groupe : arrête ce qui était encore rattaché à l'agent au
        dernier relevé, et ses enfants. Rend le nombre de processus arrêtés ; rien au moindre doute."""
        targets, stopped = dict(self.current), set()
        try:
            for _ in range(STOP_ROUNDS if targets else 0):
                rows = table()
                live = {pid for pid in _descendants(rows, self._same(rows, targets)) if not rows[pid][2]}
                if not live:
                    break
                for pid in live:
                    targets[pid] = self.known[pid] = rows[pid][1]
                    try:
                        os.kill(pid, signal.SIGKILL)
                        stopped.add(pid)
                    except (ProcessLookupError, PermissionError):
                        pass
                time.sleep(.05)
        except Exception:  # relevé illisible : ce qui reste est seulement compté
            pass
        return len(stopped)

    def _alive(self):
        rows = table()
        return [(pid, started) for pid, started in sorted(self.known.items())
                if pid != self.root and pid in rows and rows[pid][1] == started and not rows[pid][2]]

    def result(self):
        """Champs du reçu, à lire après l'arrêt du groupe. Attend SETTLE seulement s'il reste quelque chose."""
        if self.failed:
            return {'processes_left': None}
        try:
            left = self._alive()
            if left:
                time.sleep(SETTLE)
                left = self._alive()
        except Exception:
            return {'processes_left': None}
        if not left:
            return {'processes_left': 0}
        return {'processes_left': len(left), 'processes_left_note': NOTE % len(left),
                'processes_left_ids': [{'pid': pid, 'started_utc': started} for pid, started in left[:MAX_LISTED]]}
