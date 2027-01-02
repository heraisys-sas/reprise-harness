#!/usr/bin/env python3
# metaai_ui_dispatch.py — dispatcher UI du pont Meta AI (invocation rapide)
#
# Après dispatch_task (inbox/<id>.json écrit dans le dossier partagé du pont),
# ce module pilote la copie patchée « ReMetaAI » par sa socket de contrôle
# (~/.reprise/run/metaai-reprise-trigger.sock, runtime_paths, cf. metaai_reprise.m) :
#   insert(prompt) puis send() — zéro Accessibilité, zéro CDP.
#
# Idempotence : chaque inbox injectée est marquée par un fichier
# .ui-state/<id> sous la racine du pont (hors inbox — Meta AI ne voit que
# inbox/outbox) ; un redémarrage de metaaid ne ré-injecte pas.
#
# Lanceur : ensure_app() ping la socket et lance la copie si muette
# (lancement proposé par le build, exécuté ici par le daemon — la doctrine
# « jamais de démarrage silencieux » s'applique à l'INSTALLATEUR, pas au
# daemon déjà installé explicitement par l'opérateur).

import json
import os
import re
import stat
import subprocess
import threading
import time
from pathlib import Path

_SAFE_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")

# #489 : relance de la copie quand une tâche attend et que la socket est
# muette (ReMetaAI peut s'arrêter seul). Au plus une tentative par fenêtre,
# dans un thread pour ne pas bloquer le watcher (ensure_app attend ~15 s).
RELAUNCH_INTERVAL_S = 60.0
_relaunch_lock = threading.Lock()
_last_relaunch = 0.0

PROMPT_TEMPLATE = (
    "Traite la tâche du fichier inbox/{task_id}.json du dossier partagé : lis-le "
    "(les consignes complètes d'échange sont dans le champ `consignes` du JSON), "
    "calcule la réponse à la question posée, puis écris un fichier outbox/{task_id}.txt "
    "dans le dossier partagé, contenant les trois champs clé/valeur (pas de JSON ; "
    "Markdown multi-lignes autorisé dans `reponse` en dernier) : "
    "task_id: {task_id} — confiance: <0 à 1> — reponse: <ta réponse>."
)
# #318 : ajouté (même avec un gabarit configuré) quand la tâche porte un paquet
# de revue inbox/<id>/ ; sans paquet, le prompt reste inchangé.
BUNDLE_PROMPT = (
    " Cette tâche joint un paquet de revue : après inbox/{task_id}.json, lis les "
    "fichiers du dossier inbox/{task_id}/ en commençant par MANIFEST.txt, et cite "
    "chaque constat au format chemin:ligne."
)
# #319 : ajouté quand la tâche joint des images attachées via ReMetaAI.
IMAGES_PROMPT = (
    " Cette tâche joint {count} image(s) attachée(s) directement à ce message "
    "(copie et empreintes SHA-256 dans inbox/{task_id}/MANIFEST.txt) : analyse "
    "les images jointes visuellement ; si une image manque ou n'est pas visible, "
    "indique-le dans `reponse` et baisse `confiance`."
)


class UiDispatchError(Exception):
    pass


def log(msg: str) -> None:
    from datetime import datetime
    print(f"[ui-dispatch {datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def send_command(socket_path: Path, payload: dict, timeout_s: float = 10.0) -> dict:
    """Commande JSON newline vers la socket de contrôle de la copie."""
    import socket as _socket
    path = Path(socket_path)
    if not path.exists():
        raise UiDispatchError(f"socket absente: {path}")
    sock = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    sock.settimeout(timeout_s)
    try:
        sock.connect(str(path))
        sock.sendall((json.dumps(payload) + "\n").encode())
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
    finally:
        sock.close()
    line = buf.decode(errors="replace").strip()
    if not line:
        raise UiDispatchError("réponse vide de la socket")
    return json.loads(line.splitlines()[0])


def ping(socket_path: Path, timeout_s: float = 5.0) -> bool:
    try:
        return bool(send_command(socket_path, {"cmd": "ping"}, timeout_s).get("ok"))
    except Exception:
        return False


def _resolve_image_paths(bridge_root, task_id: str, payload) -> list:
    """Résout et confine payload['images'] sous <bridge_root>/inbox/<task_id>/images/ (#319)."""
    if not isinstance(payload, dict):
        return []
    images = payload.get("images")
    if not images:
        return []
    if not isinstance(images, list) or len(images) > 10:
        raise UiDispatchError("images invalides dans le payload (1 à 10 attendues)")
    if not bridge_root:
        raise UiDispatchError("bridge_root requis pour joindre des images")
    if not isinstance(task_id, str) or not _SAFE_TASK_ID.match(task_id):
        raise UiDispatchError(f"task_id invalide pour images : {task_id!r}")
    base = (Path(bridge_root).expanduser() / "inbox" / task_id).resolve()
    images_root = (base / "images").resolve()
    if not images_root.is_relative_to(base):
        raise UiDispatchError("dossier images hors du paquet de tâche")
    resolved = []
    for entry in images:
        name = entry.get("name") if isinstance(entry, dict) else None
        if (not isinstance(name, str) or not name.startswith("images/")
                or "\0" in name or "\\" in name or ".." in name.split("/")):
            raise UiDispatchError(f"nom d'image invalide : {name!r}")
        candidate = Path(os.path.normpath(str(base / name)))
        if not candidate.is_relative_to(images_root):
            raise UiDispatchError(f"image hors de inbox/{task_id}/images/ : {name}")
        try:
            st = os.lstat(str(candidate))
        except OSError:
            raise UiDispatchError(f"image absente : {name}") from None
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise UiDispatchError(f"image non régulière ou lien symbolique : {name}")
        real = candidate.resolve(strict=True)
        if not real.is_relative_to(images_root):
            raise UiDispatchError(f"image résolue hors de inbox/{task_id}/images/ : {name}")
        resolved.append(str(real))
    return resolved


def build_prompt(task_id: str, payload=None, template=None) -> str:
    tpl = template or PROMPT_TEMPLATE
    prompt = tpl.format(task_id=task_id)
    if isinstance(payload, dict) and payload.get("bundle"):
        prompt += BUNDLE_PROMPT.format(task_id=task_id)
    if isinstance(payload, dict) and isinstance(payload.get("images"), list) and payload["images"]:
        prompt += IMAGES_PROMPT.format(task_id=task_id, count=len(payload["images"]))
    return prompt


def inject_task(socket_path: Path, task_id: str, template=None, payload=None,
                bridge_root=None, attach_settle_s=None) -> dict:
    """attach (si images) + inject + send pour une tâche ; vérifie le vidage du composer."""
    image_paths = _resolve_image_paths(bridge_root, task_id, payload)
    if image_paths:
        att = send_command(socket_path, {"cmd": "attach", "paths": image_paths})
        if not att.get("ok"):
            raise UiDispatchError(f"attach refusé: {att}")
        settle = min(2.0, 0.4 * len(image_paths)) if attach_settle_s is None else float(attach_settle_s)
        if settle > 0:
            time.sleep(settle)
    prompt = build_prompt(task_id, payload=payload, template=template)
    ins = send_command(socket_path, {"cmd": "insert", "text": prompt})
    if not ins.get("ok"):
        raise UiDispatchError(f"insert refusé: {ins}")
    snd = send_command(socket_path, {"cmd": "send"})
    if not snd.get("ok"):
        raise UiDispatchError(f"send refusé: {snd}")
    time.sleep(0.6)
    st = send_command(socket_path, {"cmd": "len"})
    cleared = st.get("len") == 0
    if not cleared and image_paths:
        # Quirk double-Enter / upload des vignettes (#319) : un seul retry send si non vidé.
        retry_wait = min(3.0, 1.0 + 0.5 * len(image_paths)) if attach_settle_s is None else float(attach_settle_s)
        if retry_wait > 0:
            time.sleep(retry_wait)
        snd2 = send_command(socket_path, {"cmd": "send"})
        if not snd2.get("ok"):
            raise UiDispatchError(f"send (retry) refusé: {snd2}")
        time.sleep(0.8)
        st = send_command(socket_path, {"cmd": "len"})
        cleared = st.get("len") == 0
    result = {"inserted": True, "sent": True, "composer_cleared": cleared}
    if image_paths:
        result["attached"] = len(image_paths)
    return result


def ensure_app(socket_path: Path, app_binary: Path, wait_s: float = 15.0) -> bool:
    """Lanceur : si la socket ne répond pas, lancer la copie et attendre la socket."""
    if ping(socket_path, timeout_s=3.0):
        return True
    binary = Path(app_binary).expanduser()
    if not binary.exists():
        log(f"⚠ copie absente ({binary}) — lancer metaai_reprise_build.py")
        return False
    log("socket muette — lancement de la copie ReMetaAI")
    subprocess.Popen([str(binary)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    deadline = time.time() + wait_s
    while time.time() < deadline:
        time.sleep(1.0)
        if ping(socket_path, timeout_s=2.0):
            log("copie lancée — socket répondante")
            return True
    log("⚠ socket toujours muette après lancement")
    return False


def relaunch_if_mute(socket_path: Path, app_binary, now=None) -> bool:
    """#489 : lance ensure_app en tâche de fond, au plus une fois par
    RELAUNCH_INTERVAL_S. Retourne True si une tentative a été démarrée."""
    global _last_relaunch
    if not app_binary:
        return False
    now = time.time() if now is None else now
    with _relaunch_lock:
        if now - _last_relaunch < RELAUNCH_INTERVAL_S:
            return False
        _last_relaunch = now
    log("socket muette avec une tâche en attente — relance de la copie ReMetaAI")
    threading.Thread(target=ensure_app, args=(Path(socket_path), Path(app_binary)),
                     daemon=True).start()
    return True


def dispatch_pending(bridge_root: Path, socket_path: Path, template=None, app_binary=None) -> int:
    """Injecte toutes les inbox non marquées ; pose le marker .ui-state/<id>."""
    root = Path(bridge_root)
    inbox = root / "inbox"
    state = root / ".ui-state"
    if not inbox.is_dir():
        return 0
    state.mkdir(parents=True, exist_ok=True)
    count = 0
    for f in sorted(inbox.glob("*.json")):
        if f.name.startswith("._") or f.name.startswith("~"):
            continue
        marker = state / f.name
        if marker.exists():
            continue
        try:
            task = json.loads(f.read_text(encoding="utf-8"))
        except Exception as e:
            log(f"⚠ inbox illisible {f.name}: {e}")
            continue
        task_id = task.get("task_id") or f.stem
        try:
            res = inject_task(socket_path, task_id, template=template, payload=task,
                              bridge_root=root)
            marker.write_text(json.dumps(res), encoding="utf-8")
            count += 1
            log(f"prompt UI injecté pour {task_id} (composer vidé: {res.get('composer_cleared')})")
        except Exception as e:
            log(f"⚠ injection UI impossible pour {task_id}: {e}")
            if not ping(socket_path, timeout_s=1.0):
                if app_binary:
                    relaunch_if_mute(socket_path, app_binary)
                break  # socket muette : inutile d'insister sur les suivantes ce cycle
            continue
    return count
