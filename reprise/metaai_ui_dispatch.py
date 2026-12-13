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
import subprocess
import threading
import time
from pathlib import Path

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


def build_prompt(task_id: str, payload=None, template=None) -> str:
    tpl = template or PROMPT_TEMPLATE
    prompt = tpl.format(task_id=task_id)
    if isinstance(payload, dict) and payload.get("bundle"):
        prompt += BUNDLE_PROMPT.format(task_id=task_id)
    return prompt


def inject_task(socket_path: Path, task_id: str, template=None, payload=None) -> dict:
    """inject + send pour une tâche ; vérifie le vidage du composer (len=0)."""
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
    return {"inserted": True, "sent": True, "composer_cleared": cleared}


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
            res = inject_task(socket_path, task_id, template=template, payload=task)
            marker.write_text(json.dumps(res), encoding="utf-8")
            count += 1
            log(f"prompt UI injecté pour {task_id} (composer vidé: {res.get('composer_cleared')})")
        except Exception as e:
            log(f"⚠ injection UI impossible pour {task_id}: {e}")
            if app_binary and not ping(socket_path, timeout_s=1.0):
                relaunch_if_mute(socket_path, app_binary)
            break  # socket muette : inutile d'insister sur les suivantes ce cycle
    return count
