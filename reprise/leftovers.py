"""Processus restés après un tour d'agent (#711) : compter et avertir, sans rien arrêter.

Reprise tue le groupe de processus de l'agent en fin de tour. Un descendant qui a ouvert sa
propre session (setsid) n'est plus dans ce groupe et lui survit. Ce module relève les
descendants pendant le tour, puis compte ceux qui tournent encore après l'arrêt du groupe.

- Relevé par `ps` : numéro, parent, état et heure de démarrage. Ni commande, ni dossier, ni
  environnement (il contient des clés, G2).
- Le nombre est un minimum : un parent apparu et disparu entre deux relevés n'est pas vu.
- `processes_left: None` = non mesuré, jamais zéro. Un relevé en échec ne gêne pas le tour.
"""
import subprocess
import threading
import time

INTERVAL = 2.0    # entre deux relevés
SETTLE = 1.0      # délai laissé à un processus en train de mourir
PS_TIMEOUT = 5.0
MAX_LISTED = 20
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


class Watch:
    """À créer juste après le lancement, avant toute récolte de l'agent ; aucune méthode ne lève."""

    def __init__(self, pid):
        self.root, self.known, self.failed = pid, {}, False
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
            family = {pid for pid, started in self.known.items() if pid in rows and rows[pid][1] == started}
            children = {}
            for pid, (parent, _, _) in rows.items():
                children.setdefault(parent, []).append(pid)
            pending = list(family)
            while pending:
                for pid in children.get(pending.pop(), ()):
                    if pid not in family:
                        family.add(pid)
                        self.known[pid] = rows[pid][1]
                        pending.append(pid)
        except Exception:
            self.failed = True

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
