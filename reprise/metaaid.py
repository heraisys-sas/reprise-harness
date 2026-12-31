#!/usr/bin/env python3
# metaaid.py — service LaunchAgent unique du pont Meta AI ↔ Reprise (24 nov. 2026)
#
# Un seul process :
#   1. watcher du pont (thread, sémantique get_task/submit_result de metaai_bridge_watch)
#   2. pont UI (socket de ReMetaAI + dispatcher, cf. metaai_ui_dispatch)
#
# Transport : dossier plat partagé au connecteur fichiers de Meta AI (TCC),
# surveillé en poll local. L'ancien serveur WebDAV embarqué (wsgidav/cheroot)
# et le mount webdavfs ont été retirés le 24/11 : le partage direct du dossier
# rend serveur et montage inutiles (et supprime toute la classe webdavfs :
# zombies de mount, creds d'URL, négociation 40-60 s, fichiers AppleDouble).
#
# Installé par l'installeur Reprise comme LaunchAgent utilisateur :
#   ~/Library/LaunchAgents/app.reprise.metaaid.plist → /usr/bin/python3 metaaid.py
#   RunAtLoad + KeepAlive(Crashed, SuccessfulExit=false) ; logs ~/Library/Logs/reprise/metaaid.log
# NB : launchd Agent (session user) et non daemon système — grants TCC
# appartiennent à l'utilisateur.

import fcntl
import json
import os
import plistlib
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import metaai_bridge_watch as bridge  # noqa: E402
import runtime_paths  # noqa: E402  (#323 : chemins des sockets, source unique)

# Configuration de la connexion « metaai » — convention Reprise (JSON plat, cf.
# metaai-config.example.json) ; l'installeur/l'UI de Reprise écrit ce fichier,
# metaaid le lit au démarrage. Absent → défauts bac à sable.
CONFIG_PATH = Path.home() / "Library/Application Support/Reprise/connections/metaai.json"
LOCK_PATH = Path.home() / "Library/Application Support/Reprise/metaaid.lock"
LOCK_HELD_EXIT = 73  # aligné sur managed_services.LOCK_HELD_EXIT / ChildService.lockHeldExit
LAUNCHAGENT_LABEL = "app.reprise.metaaid"
CONFIG_DEFAULTS = {
    "enabled": True,
    "bridge_root": "~/Library/Application Support/Reprise/metaaid-bridge",
    "poll_s": 2.0,
    "taskstore": "~/Library/Application Support/Reprise/metaai-tasks.sqlite",
    "ui_bridge": False,
    "ui_socket": "~/" + runtime_paths.METAAI_TRIGGER_SOCKET_REL,
    "ui_app": "~/Applications/ReMetaAI.app/Contents/MacOS/Meta AI",
    "purge_retention_days": bridge.DEFAULT_RETENTION_DAYS,
    "purge_interval_s": 86400.0,
}
# Clés de l'ère WebDAV : ignorées, avec un mot dans le log pour la migration.
LEGACY_DAV_KEYS = ("dav_host", "dav_port", "dav_root", "mount_point",
                   "dav_user", "dav_password")


def log(msg: str) -> None:
    print(f"[metaaid {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_config(config_path: Path | None = None) -> dict:
    path = CONFIG_PATH if config_path is None else Path(config_path)
    cfg = dict(CONFIG_DEFAULTS)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        legacy = [k for k in raw if k in LEGACY_DAV_KEYS]
        if legacy:
            # Refus net (#276) : jamais de repli sur les défauts avec une config WebDAV.
            raise SystemExit(f"metaaid : clés WebDAV supprimées à retirer de {path} : {', '.join(legacy)}")
        cfg.update({k: v for k, v in raw.items() if k in CONFIG_DEFAULTS and v is not None})
        log(f"config chargée: {path}")
    except FileNotFoundError:
        log("config absente — défauts bac à sable")
    except Exception as e:
        log(f"⚠ config illisible ({e}) — défauts")
    cfg["bridge_root"] = str(Path(cfg["bridge_root"]).expanduser())
    if runtime_paths.is_legacy_socket(cfg.get("ui_socket")):
        # #323 : la dylib ReMetaAI n'écoute plus l'ancien chemin ; aucune valeur
        # périmée n'est utilisée. Corriger ui_socket dans la connexion metaai.
        log(f"⚠ ui_socket périmé ({cfg['ui_socket']}) dans {path} — "
            f"remplacé par {CONFIG_DEFAULTS['ui_socket']} (#323)")
        cfg["ui_socket"] = CONFIG_DEFAULTS["ui_socket"]
    return cfg


# #330 : ne pas lire CONFIG_PATH (vrai metaai.json utilisateur) à l'import du module ;
# l'initialisation se fait dans main() au démarrage du démon.
CFG: dict | None = None
BRIDGE_ROOT: Path | None = None


def _parse_nonneg(value, label: str, *, warn: bool = True) -> float | None:
    if isinstance(value, bool):
        if warn:
            log(f"⚠ {label} invalide (booléen) — purge automatique ignorée")
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        if warn:
            log(f"⚠ {label} invalide ({value!r}) — purge automatique ignorée")
        return None
    if not (parsed >= 0) or parsed == float("inf"):
        if warn:
            log(f"⚠ {label} invalide ({value!r}) — purge automatique ignorée")
        return None
    return parsed


def maybe_purge(bridge_root: Path, cfg: dict, last_purge_at: float | None,
                monotonic_now: float | None = None, wall_now: float | None = None) -> float | None:
    """Purge périodique de processed/ et archived/ via metaai_bridge_watch.purge (jamais inbox/outbox).

    Une valeur 0 sur purge_interval_s ou purge_retention_days désactive la purge automatique (G3)."""
    mono = time.monotonic() if monotonic_now is None else monotonic_now
    interval = _parse_nonneg(cfg.get("purge_interval_s", 86400.0), "purge_interval_s", warn=last_purge_at is None)
    if interval is None:
        return mono if last_purge_at is None else last_purge_at
    if interval == 0:
        return last_purge_at
    if last_purge_at is not None and mono - last_purge_at < interval:
        return last_purge_at
    days = _parse_nonneg(cfg.get("purge_retention_days", bridge.DEFAULT_RETENTION_DAYS), "purge_retention_days")
    if days is None or days == 0:
        return mono
    try:
        removed = bridge.purge(bridge_root, days, now=wall_now)
    except (ValueError, OSError) as exc:
        log(f"⚠ purge automatique refusée ({exc})")
        return mono
    if removed:
        log(f"purge auto — {len(removed)} entrée(s) supprimée(s) (rétention {days:g} j)")
    return mono


def acquire_lock(path: Path | None = None):
    """Verrou exclusif non bloquant empêchant deux instances metaaid simultanées."""
    target = LOCK_PATH if path is None else Path(path)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle = target.open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


LEGACY_PLIST_PATH = Path.home() / "Library/LaunchAgents/app.reprise.metaaid.plist"


def _legacy_plist_keepalive_always(plist_path: Path | None = None) -> bool:
    """True si le plist hérité impose KeepAlive=true (ou est illisible -> fail-closed)."""
    path = LEGACY_PLIST_PATH if plist_path is None else Path(plist_path)
    if not path.is_file():
        return False
    try:
        with path.open("rb") as handle:
            data = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return True
    return isinstance(data, dict) and data.get("KeepAlive") is True


def legacy_launchagent_running(runner=subprocess.run, plist_path: Path | None = None) -> bool:
    """True si app.reprise.metaaid est actif, en redémarrage ou indéterminé (fail-closed, #564 lot 3).

    Un job chargé sans PID, en attente après sortie propre (`last exit code = 0`) et sans
    `KeepAlive=true` inconditionnel est considéré arrêté (reprise de main possible).
    """
    if sys.platform != "darwin":
        return False
    try:
        done = runner(
            ["/bin/launchctl", "print", f"gui/{os.getuid()}/{LAUNCHAGENT_LABEL}"],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return True  # fail-closed : ne jamais lancer un second watcher sur erreur launchctl
    if done.returncode != 0:
        combined = ((done.stdout or "") + (done.stderr or "")).lower()
        return "could not find service" not in combined
    stdout = done.stdout or ""
    if re.search(r"^\s*pid\s*=\s*\d+\b", stdout, re.M):
        return True
    state_match = re.search(r"^\s*state\s*=\s*(.+)$", stdout, re.M)
    state = state_match.group(1).strip().lower() if state_match else ""
    if state in ("running", "spawn scheduled", "active"):
        return True
    exit_match = re.search(r"^\s*last exit code\s*=\s*(\S+)", stdout, re.M)
    exited_cleanly = bool(exit_match and exit_match.group(1) == "0")
    if state in ("waiting", "not running") and exited_cleanly and not _legacy_plist_keepalive_always(plist_path):
        return False
    return True


def main(*, supervised: bool = False, stop_event: threading.Event | None = None,
         lock_path: Path | None = None, legacy_check=legacy_launchagent_running) -> int:
    global CFG, BRIDGE_ROOT
    if supervised and legacy_check():
        print(f"metaaid : LaunchAgent hérité {LAUNCHAGENT_LABEL} encore actif ou indéterminé ; reprise en main à son arrêt (#564)",
              file=sys.stderr, flush=True)
        return LOCK_HELD_EXIT
    # Verrou acquis en mode supervisé ET non supervisé pour interdire deux watchers simultanés.
    lock_handle = acquire_lock(lock_path)
    if lock_handle is None:
        msg = "metaaid : verrou déjà tenu par un autre processus (#564)"
        print(msg, file=sys.stderr, flush=True)
        return LOCK_HELD_EXIT if supervised else 0
    stop = stop_event if stop_event is not None else threading.Event()
    old_handlers = {}
    try:
        # Installer les handlers AVANT de lancer les threads pour couvrir le démarrage.
        if threading.current_thread() is threading.main_thread():
            def _handle_stop(_signum, _frame):
                stop.set()
            for sig in (signal.SIGTERM, signal.SIGINT):
                old_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, _handle_stop)

        cfg = load_config()
        bridge_root = Path(cfg["bridge_root"])
        CFG = cfg
        BRIDGE_ROOT = bridge_root
        for p in (bridge_root / "inbox", bridge_root / "outbox"):
            p.mkdir(parents=True, exist_ok=True)
        ui = None
        if cfg.get("ui_bridge"):
            import metaai_ui_dispatch as uid
            ui_socket = Path(str(cfg["ui_socket"])).expanduser()
            ui_app = Path(str(cfg["ui_app"])).expanduser()
            # Lanceur : au boot, ping socket → lancement de la copie si muette
            threading.Thread(target=uid.ensure_app, args=(ui_socket, ui_app), daemon=True).start()
            ui = {"socket_path": str(ui_socket), "app": str(ui_app)}  # #489 : relance en cours de route
            log(f"pont UI actif — socket={ui_socket}")
        else:
            log("pont UI désactivé (ui_bridge=false) — transport fichiers seul")
        watcher_failed = threading.Event()

        def _watch():
            try:
                bridge.watch_loop(bridge_root, float(cfg["poll_s"]), False, cfg.get("taskstore"), ui=ui)
            except BaseException as exc:
                log(f"⚠ watcher arrêté sur erreur ({type(exc).__name__}: {exc})")
                if not stop.is_set():
                    watcher_failed.set()
                    stop.set()
            else:
                if not stop.is_set():
                    log("⚠ watcher terminé de façon inattendue")
                    watcher_failed.set()
                    stop.set()

        watcher = threading.Thread(target=_watch, name="metaaid-watcher", daemon=True)
        watcher.start()
        log(f"metaaid prêt ({'supervisé' if supervised else 'watcher'}, root={bridge_root})")
        # #558 (décision opérateur 18/12) : chien de garde supprimé. Relancer en
        # boucle une app qui meurt masquait le bug de résidence au lieu de le
        # corriger. La copie doit demeurer par elle-même (activité persistante
        # NSProcessInfo, cf. metaai_reprise.m) ; si elle meurt malgré tout,
        # dispatch_pending relance à la demande au moment du dispatch.
        last_purge = maybe_purge(bridge_root, cfg, None)
        while not stop.wait(60):  # arrêt immédiat sur SIGTERM / stop_event / mort du watcher
            if not watcher.is_alive():
                watcher_failed.set()
                break
            last_purge = maybe_purge(bridge_root, cfg, last_purge)
        return 1 if watcher_failed.is_set() else 0
    finally:
        for sig, handler in old_handlers.items():
            signal.signal(sig, handler)
        lock_handle.close()


if __name__ == "__main__":
    raise SystemExit(main())
