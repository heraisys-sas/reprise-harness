#!/usr/bin/env python3
# metaai_bridge_watch.py — adaptateur pont fichiers ↔ Reprise (prototype, 22 nov. 2026)
#
# Contrat de pont (validé en réel) :
#   inbox/  : tâches écrites par REPRISE en JSON (Meta AI lit sans problème)
#   outbox/ : résultats écrits par META AI au format clé/valeur, sans accolades ni
#             guillemets (le tool-call du modèle casse sur les contenus JSON) :
#               task_id: tache-0002
#               reponse: Montevideo
#               confiance: 1
#
# Le watcher consomme les deux sens et déplace les fichiers traités vers
# processed/inbox-<ts>/ et processed/outbox-<ts>/. Les hooks handle_task et
# handle_result sont les points de branchement get_task / submit_result du
# TaskStore SQLite de Reprise.
#
# Usage : python3 metaai_bridge_watch.py [--root ~/Library/Application\ Support/Reprise/metaaid-bridge] [--once]
#         python3 metaai_bridge_watch.py --root <bridge_root> --purge [--retention-days 30] [--dry-run]
#   (#318) purge explicite, jamais automatique : supprime de processed/ et archived/
#   les entrées dont le mtime (lstat) dépasse la rétention ; ne suit aucun lien.

import json, os, re, shutil, stat, sys, time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from metaai_taskstore import TaskStore
except ImportError:
    TaskStore = None

_TASKSTORE = None

def set_taskstore(path):
    """Branche le TaskStore (cœur commun) ; None = hooks sans état (prototype)."""
    global _TASKSTORE
    if path and TaskStore is not None:
        _TASKSTORE = TaskStore(path)
        log(f"TaskStore branché: {path}")
    else:
        _TASKSTORE = None

# Défaut produit : dossier pont standard (partage direct, plus de serveur WebDAV
# depuis le 24/11 — issue #277) ; l'ancien chemin ~/MetaAI-bridge-test/webdav est
# archivé. Le daemon metaaid passe toujours --root explicite depuis sa config.
ROOT = Path.home() / "Library" / "Application Support" / "Reprise" / "metaaid-bridge"
POLL_S = 2.0

def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)

_KV_KEY_RE = re.compile(r"^\s*([A-Za-z_-]+)\s*:(?!//)\s*(.*)$")
_PROTOCOL_KEYS = frozenset({"task_id", "reponse", "confiance"})
_FENCE_OPEN_RE = re.compile(r"^\s*(?:(`{3,})[^`]*|(~{3,}).*)$")


def _opening_fence(line: str):
    m = _FENCE_OPEN_RE.match(line)
    if not m:
        return None
    marker = m.group(1) or m.group(2)
    return (marker[0], len(marker))


def _closing_fence(line: str, fence: tuple[str, int]) -> bool:
    char, min_len = fence
    stripped = line.strip()
    return len(stripped) >= min_len and set(stripped) == {char}


def parse_kv(text: str) -> dict:
    """Parse le format clé/valeur contractuel de l'outbox (tolérant, sans JSON, multi-lignes Markdown)."""
    chunks = {}
    current = None
    fence = None
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r")
        if current == "reponse":
            if fence is not None:
                chunks[current].append(line.rstrip())
                if _closing_fence(line, fence):
                    fence = None
                continue
            opened = _opening_fence(line)
            if opened is not None:
                fence = opened
                chunks[current].append(line.rstrip())
                continue
            m = _KV_KEY_RE.match(line)
            if m and m.group(1) in _PROTOCOL_KEYS and m.group(1) not in chunks:
                current = m.group(1)
                val = m.group(2).strip()
                chunks[current] = [val] if val else []
            else:
                chunks[current].append(line.rstrip())
            continue
        m = _KV_KEY_RE.match(line)
        if m:
            current = m.group(1)
            val = m.group(2).strip()
            chunks[current] = [val] if val else []
        elif current is not None:
            chunks[current].append(line.rstrip())
    d = {}
    for key, lines in chunks.items():
        while lines and not lines[0]:
            lines.pop(0)
        while lines and not lines[-1]:
            lines.pop()
        if lines:
            d[key] = "\n".join(lines)
    return d

def handle_task_visible(task: dict, path: Path) -> None:
    """Observation seule : la tâche de inbox appartient à Meta AI jusqu'à l'arrivée
    de sa réponse. On n'archive PAS ici — la consommation se fait dans handle_result
    (roundtrip complet), comme get_task/submit_result."""
    log(f"tâche visible pour Meta AI: {task.get('task_id')} ({path.name})")

_SAFE_TID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


def _emit_notification(tid: str, raw: str, state_dir=None) -> None:
    """Émet un événement durable dans expert.sqlite pour une tâche pull_review (#832)."""
    try:
        if _TASKSTORE is None:
            return
        task = _TASKSTORE.get(tid)
        if not isinstance(task, dict) or task.get("type") != "pull_review":
            return
        import hashlib
        import sqlite3
        import delegation_notifications
        if state_dir is not None:
            resolved_state = Path(state_dir)
        else:
            env_state = os.environ.get("REPRISE_STATE") or os.environ.get("AGENT_RESUME_STATE")
            resolved_state = (Path(env_state).expanduser() if env_state
                              else Path.home() / "Library" / "Application Support" / "Reprise" / "state")
        db_path = resolved_state / "expert.sqlite"
        if not db_path.is_file():
            return
        digest = hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()
        conn = sqlite3.connect(str(db_path), timeout=5)
        try:
            delegation_notifications.install(conn)
            with conn:
                delegation_notifications.record_event(
                    conn, "metaai", tid, "turn_terminal",
                    event_id="metaai-pull-review:" + tid,
                    result_sha256=digest,
                    terminal_evidence="metaai_outbox",
                    turn_completed=1,
                )
        finally:
            conn.close()
    except Exception as e:
        log(f"⚠ notification pull_review non émise pour {tid}: {e}")


def handle_result(result: dict, raw: str, path: Path) -> None:
    """HOOK REPRISE : consommer le résultat Meta AI (équivalent submit_result).
    Prototype : log seul. Brancher ici la validation + écriture SQLite."""
    tid = result.get("task_id") if isinstance(result, dict) else None
    if not isinstance(tid, str) or not _SAFE_TID.match(tid):
        log(f"⚠ résultat sans task_id valide — laissé sur place: {path.name}")
        return False
    log(f"RÉSULTAT reçu: task_id={tid} reponse={result.get('reponse')} confiance={result.get('confiance')}")
    if _TASKSTORE is not None:
        try:
            status = _TASKSTORE.record_result(tid, result, raw, "metaai")
            log(f"TaskStore ← {tid} → {status}")
            if status == "answered":
                _emit_notification(tid, raw)
        except Exception as e:
            # Ne PAS archiver sur échec du store : le fichier reste en outbox et
            # sera retraité au prochain cycle (perte de résultat sinon définitive).
            log(f"⚠ TaskStore indisponible — {tid} laissé en outbox pour reprise: {e}")
            return False
    # consommation du roundtrip : archiver aussi la tâche source de inbox
    for cand in (ROOT / "inbox").glob(f"{tid}*.json"):
        archive(cand, "task")
    # #318 : et son paquet de revue inbox/<tid>/ (tid écrit par Meta AI : non fiable)
    bundle = ROOT / "inbox" / tid
    if os.path.lexists(str(bundle)) and not bundle.is_symlink() and bundle.is_dir():
        archive(bundle, "bundle")
    return True

def is_meta_file(p: Path) -> bool:
    """Ignore les fichiers AppleDouble et temporaires de macOS (héritage webdavfs)."""
    n = p.name
    return not (n.startswith("._") or n.startswith(".DS_Store") or n.startswith("~"))

def archive(path: Path, kind: str) -> None:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    moved_root = ROOT / "processed"
    moved_root.mkdir(parents=True, exist_ok=True)
    dest = moved_root / f"{kind}-{stamp}-{path.name}"
    shutil.move(str(path), str(dest))
    log(f"archivé → {dest.name}")

def consume_outbox(directory: Path) -> None:
    """L'outbox contractuel = fichiers .txt clé/valeur. Les .json présents sont des
    échecs d'écriture de Meta AI : signalés, jamais consommés ni archivés."""
    if not directory.is_dir():
        return
    for f in sorted(directory.iterdir()):
        if not f.is_file() or not is_meta_file(f):
            continue
        if f.suffix != ".txt":
            log(f"⚠ outbox non-contractuel ignoré: {f.name}")
            continue
        try:
            raw = f.read_text(encoding="utf-8", errors="replace")
            if handle_result(parse_kv(raw), raw, f):
                archive(f, "result")
        except Exception as e:
            log(f"⚠ erreur outbox {f.name}: {e}")

_SEEN_INBOX: dict[tuple[str, str], tuple[int, int, int]] = {}


def consume_inbox(directory: Path) -> None:
    """Observation seule (cf. handle_task_visible), dédupliquée tant que le fichier est inchangé (#868)."""
    dir_key = str(directory.resolve())
    if not directory.is_dir():
        for key in [k for k in _SEEN_INBOX if k[0] == dir_key]:
            del _SEEN_INBOX[key]
        return
    present: set[tuple[str, str]] = set()
    for f in sorted(directory.iterdir()):
        if not f.is_file() or not is_meta_file(f):
            continue
        key = (dir_key, f.name)
        try:
            st = f.stat()
            sig = (st.st_ino, st.st_size, st.st_mtime_ns)
        except OSError as e:
            log(f"⚠ erreur inbox {f.name}: {e}")
            continue
        present.add(key)
        if _SEEN_INBOX.get(key) == sig:
            continue
        _SEEN_INBOX[key] = sig
        try:
            handle_task_visible(json.loads(f.read_text(encoding="utf-8")), f)
        except Exception as e:
            log(f"⚠ erreur inbox {f.name}: {e}")
    for key in [k for k in _SEEN_INBOX if k[0] == dir_key and k not in present]:
        del _SEEN_INBOX[key]

def watch_loop(root: Path, poll_s: float = POLL_S, once: bool = False, taskstore_path=None,
               ui=None) -> None:
    """Boucle de pont exposée pour l'intégration (metaaid la lance en thread).

    ui=None : comportement historique (observation inbox seule). ui=dict
    (socket_path, template?) : dispatcher UI actif — chaque inbox non marquée
    est injectée + soumise dans la copie patchée par la socket de contrôle."""
    global ROOT
    ROOT = Path(root).expanduser()
    set_taskstore(taskstore_path)
    inbox, outbox = ROOT / "inbox", ROOT / "outbox"
    log(f"watcher démarré — root={ROOT}")
    while True:
        consume_inbox(inbox)
        consume_outbox(outbox)
        if ui:
            try:
                import metaai_ui_dispatch as uid
                uid.dispatch_pending(ROOT, Path(ui["socket_path"]),
                                     template=ui.get("template"),
                                     app_binary=ui.get("app"))
            except Exception as e:
                log(f"⚠ dispatch UI: {e}")
        if once:
            return
        time.sleep(poll_s)

PURGE_DIRS = ("processed", "archived")
DEFAULT_RETENTION_DAYS = 30

def _remove_no_follow(path: str) -> None:
    """Supprime une entrée sans jamais suivre de lien (un lien est retiré lui-même)."""
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode):
        os.unlink(path)
        return
    if getattr(shutil.rmtree, "avoids_symlink_attacks", False):
        shutil.rmtree(path)
        return
    for entry in os.scandir(path):
        _remove_no_follow(entry.path)
    os.rmdir(path)

def purge(root, retention_days: float = DEFAULT_RETENTION_DAYS, now=None, dry_run: bool = False) -> list:
    """#318 — purge explicite de processed/ et archived/ (jamais lancée par la boucle).

    Supprime les entrées de premier niveau dont le mtime lstat est antérieur à
    now - retention_days ; shutil.move conserve le mtime : la rétention compte
    depuis l'écriture d'origine. Ne suit aucun lien, ne sort jamais de root :
    processed/ ou archived/ en lien symbolique (ou hors root) = refus."""
    days = float(retention_days)
    if not (days >= 0) or days == float("inf"):
        raise ValueError("rétention invalide (jours >= 0)")
    base = os.path.realpath(str(Path(root).expanduser()))
    if not os.path.isdir(base):
        raise ValueError(f"bridge_root absent: {base}")
    cutoff = (time.time() if now is None else now) - days * 86400
    removed = []
    for name in PURGE_DIRS:
        directory = os.path.join(base, name)
        try:
            st = os.lstat(directory)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"{name}/ refusé : lien symbolique ou non-dossier")
        if os.path.dirname(os.path.realpath(directory)) != base:
            raise ValueError(f"{name}/ refusé : hors de bridge_root")
        with os.scandir(directory) as entries:
            old = [e for e in entries if e.stat(follow_symlinks=False).st_mtime < cutoff]
        for entry in sorted(old, key=lambda e: e.name):
            if not dry_run:
                _remove_no_follow(entry.path)
            removed.append(f"{name}/{entry.name}")
    return removed

def main() -> None:
    args = sys.argv[1:]
    root = Path.home() / "Library" / "Application Support" / "Reprise" / "metaaid-bridge"
    if "--root" in args:
        root = Path(args[args.index("--root") + 1]).expanduser()
    if "--purge" in args:
        days = DEFAULT_RETENTION_DAYS
        if "--retention-days" in args:
            days = float(args[args.index("--retention-days") + 1])
        dry = "--dry-run" in args
        try:
            removed = purge(root, days, dry_run=dry)
        except ValueError as e:
            log(f"⚠ purge refusée: {e}")
            sys.exit(2)
        for entry in removed:
            log(("à supprimer: " if dry else "supprimé: ") + entry)
        log(f"purge {'simulée' if dry else 'terminée'} — {len(removed)} entrée(s), rétention {days:g} j")
        return
    watch_loop(root, POLL_S, "--once" in args)

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("arrêt")
