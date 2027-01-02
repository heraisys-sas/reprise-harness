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

import hashlib
import json
import os
import re
import stat
import subprocess
import threading
import time
from pathlib import Path

_SAFE_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 20 * 1024 * 1024
QUARANTINE_FILE = ".dirty-quarantine.json"
_LOGGED_QUARANTINE: dict = {}
_MEM_QUARANTINE: dict = {}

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


class PreDispatchRefusal(UiDispatchError):
    """Refus survenu avant tout effet de bord dans le composer UI (#892)."""


class SocketUnavailableError(UiDispatchError):
    """Socket absente ou connexion impossible avant tout envoi de commande (#892)."""


def log(msg: str) -> None:
    from datetime import datetime
    print(f"[ui-dispatch {datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def send_command(socket_path: Path, payload: dict, timeout_s: float = 10.0) -> dict:
    """Commande JSON newline vers la socket de contrôle de la copie."""
    import socket as _socket
    path = Path(socket_path)
    if not path.exists():
        raise SocketUnavailableError(f"socket absente: {path}")
    sock = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    sock.settimeout(timeout_s)
    try:
        try:
            sock.connect(str(path))
        except OSError as exc:
            raise SocketUnavailableError(f"socket inaccessible: {path} ({exc})") from exc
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
    """Résout, confine et vérifie taille/SHA-256 de payload['images'] sous inbox/<task_id>/images/ (#319)."""
    if not isinstance(payload, dict) or "images" not in payload or payload["images"] is None:
        return []
    images = payload["images"]
    if not isinstance(images, list) or not images or len(images) > 10:
        raise PreDispatchRefusal("images invalides dans le payload (1 à 10 attendues)")
    if not bridge_root:
        raise PreDispatchRefusal("bridge_root requis pour joindre des images")
    if not isinstance(task_id, str) or not _SAFE_TASK_ID.match(task_id):
        raise PreDispatchRefusal(f"task_id invalide pour images : {task_id!r}")
    try:
        base = (Path(bridge_root).expanduser() / "inbox" / task_id).resolve()
        images_root = (base / "images").resolve()
    except OSError as exc:
        raise PreDispatchRefusal(f"dossier images inaccessible : {exc}") from exc
    if not images_root.is_relative_to(base):
        raise PreDispatchRefusal("dossier images hors du paquet de tâche")
    resolved = []
    total_bytes = 0
    for entry in images:
        if not isinstance(entry, dict):
            raise PreDispatchRefusal("entrée image invalide dans le payload")
        name = entry.get("name")
        expected_bytes = entry.get("bytes")
        expected_sha = entry.get("sha256")
        if (not isinstance(name, str) or not name.startswith("images/")
                or "\0" in name or "\\" in name or ".." in name.split("/")):
            raise PreDispatchRefusal(f"nom d'image invalide : {name!r}")
        if (isinstance(expected_bytes, bool) or not isinstance(expected_bytes, int)
                or expected_bytes <= 0 or expected_bytes > MAX_IMAGE_BYTES):
            raise PreDispatchRefusal(f"taille attendue invalide pour {name}")
        if not isinstance(expected_sha, str) or not _SHA256_RE.match(expected_sha.lower()):
            raise PreDispatchRefusal(f"sha256 attendu manquant ou invalide pour {name}")
        candidate = Path(os.path.normpath(str(base / name)))
        if not candidate.is_relative_to(images_root):
            raise PreDispatchRefusal(f"image hors de inbox/{task_id}/images/ : {name}")
        try:
            st = os.lstat(str(candidate))
        except OSError:
            raise PreDispatchRefusal(f"image absente : {name}") from None
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise PreDispatchRefusal(f"image non régulière ou lien symbolique : {name}")
        try:
            real = candidate.resolve(strict=True)
        except OSError as exc:
            raise PreDispatchRefusal(f"image inaccessible : {name} ({exc})") from exc
        if not real.is_relative_to(images_root):
            raise PreDispatchRefusal(f"image résolue hors de inbox/{task_id}/images/ : {name}")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(str(real), flags)
        except OSError:
            raise PreDispatchRefusal(f"image illisible : {name}") from None
        try:
            try:
                fst = os.fstat(fd)
                if not stat.S_ISREG(fst.st_mode) or fst.st_size != expected_bytes:
                    raise PreDispatchRefusal(f"taille d'image différente du payload pour {name}")
                if fst.st_size <= 0 or fst.st_size > MAX_IMAGE_BYTES:
                    raise PreDispatchRefusal(f"taille d'image hors limite pour {name}")
                total_bytes += fst.st_size
                if total_bytes > MAX_TOTAL_IMAGE_BYTES:
                    raise PreDispatchRefusal("total d'images supérieur à 20 Mio")
                digest = hashlib.sha256()
                remaining = MAX_IMAGE_BYTES + 1
                while remaining:
                    chunk = os.read(fd, min(65536, remaining))
                    if not chunk:
                        break
                    digest.update(chunk)
                    remaining -= len(chunk)
                if remaining == 0:
                    raise PreDispatchRefusal(f"image supérieure à 10 Mio : {name}")
            except OSError as exc:
                raise PreDispatchRefusal(f"lecture d'image échouée pour {name} : {exc}") from exc
        finally:
            os.close(fd)
        if digest.hexdigest() != expected_sha.lower():
            raise PreDispatchRefusal(f"empreinte sha256 différente du payload pour {name}")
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
    """attach (si images) + inject + send pour une tâche ; refuse tout marker si composer non vidé."""
    image_paths = _resolve_image_paths(bridge_root, task_id, payload)
    started = False

    def _send(cmd_payload):
        nonlocal started
        try:
            resp = send_command(socket_path, cmd_payload)
        except SocketUnavailableError as exc:
            if started:
                raise UiDispatchError(f"socket perdue après début d'injection: {exc}") from exc
            raise
        started = True
        return resp

    if image_paths:
        att = _send({"cmd": "attach", "paths": image_paths})
        if not att.get("ok"):
            if att.get("stage") == "validation":
                raise PreDispatchRefusal(f"attach refusé (validation): {att}")
            raise UiDispatchError(f"attach refusé (état composer incertain): {att}")
        attached_count = att.get("attached")
        if attached_count != len(image_paths):
            # Effet de bord partiel possible : ne pas continuer vers la tâche suivante.
            raise UiDispatchError(
                f"attach incomplet: {attached_count!r} sur {len(image_paths)} image(s) attendue(s)"
            )
        settle = min(2.0, 0.4 * len(image_paths)) if attach_settle_s is None else float(attach_settle_s)
        if settle > 0:
            time.sleep(settle)
    prompt = build_prompt(task_id, payload=payload, template=template)
    ins = _send({"cmd": "insert", "text": prompt})
    if not ins.get("ok"):
        raise UiDispatchError(f"insert refusé: {ins}")
    snd = _send({"cmd": "send"})
    if not snd.get("ok"):
        raise UiDispatchError(f"send refusé: {snd}")
    time.sleep(0.6)
    st = _send({"cmd": "len"})
    cleared = st.get("len") == 0
    if not cleared and image_paths:
        # Quirk double-Enter / upload des vignettes (#319) : un seul retry send si non vidé.
        retry_wait = min(3.0, 1.0 + 0.5 * len(image_paths)) if attach_settle_s is None else float(attach_settle_s)
        if retry_wait > 0:
            time.sleep(retry_wait)
        snd2 = _send({"cmd": "send"})
        if not snd2.get("ok"):
            raise UiDispatchError(f"send (retry) refusé: {snd2}")
        time.sleep(0.8)
        st = _send({"cmd": "len"})
        cleared = st.get("len") == 0
    if not cleared:
        raise UiDispatchError(f"composer non vidé après envoi pour {task_id} (len={st.get('len')!r})")
    result = {"inserted": True, "sent": True, "composer_cleared": True}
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


def _quarantine_path(bridge_root: Path) -> Path:
    return Path(bridge_root) / ".ui-state" / QUARANTINE_FILE


def read_quarantine(bridge_root: Path):
    """Retourne l'état de quarantaine persisté (dict) ou None."""
    path = _quarantine_path(bridge_root)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"raw": True}
    except Exception:
        return {"unreadable": True}


def write_quarantine(bridge_root: Path, task_id: str, reason: str) -> Path:
    """Persiste la quarantaine UI (écriture atomique 0600) tant que non nettoyée (#892)."""
    path = _quarantine_path(bridge_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    payload = {"task_id": task_id, "reason": str(reason)[:500], "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(str(tmp), str(path))
    return path


def clear_quarantine(bridge_root: Path) -> bool:
    """Lève explicitement la quarantaine UI après nettoyage manuel du composer."""
    path = _quarantine_path(bridge_root)
    qkey = str(path)
    _LOGGED_QUARANTINE.pop(qkey, None)
    had_mem = _MEM_QUARANTINE.pop(qkey, None) is not None
    if path.exists():
        path.unlink()
        return True
    return had_mem


def dispatch_pending(bridge_root: Path, socket_path: Path, template=None, app_binary=None) -> int:
    """Injecte toutes les inbox non marquées ; pose le marker .ui-state/<id>."""
    root = Path(bridge_root)
    inbox = root / "inbox"
    state = root / ".ui-state"
    if not inbox.is_dir():
        return 0
    state.mkdir(parents=True, exist_ok=True)
    qpath = _quarantine_path(root)
    qkey = str(qpath)
    quarantine = read_quarantine(root) or _MEM_QUARANTINE.get(qkey)
    if quarantine is not None:
        if _LOGGED_QUARANTINE.get(qkey) != quarantine:
            _LOGGED_QUARANTINE[qkey] = quarantine
            log(
                f"⚠ dispatch UI en quarantaine après {quarantine.get('task_id')!r} "
                f"({quarantine.get('reason')}) — vérifier/vider texte et pièces jointes "
                f"dans ReMetaAI puis supprimer {qpath.name} (ou clear_quarantine)."
            )
        if app_binary and not ping(socket_path, timeout_s=1.0):
            relaunch_if_mute(socket_path, app_binary)
        return 0
    _LOGGED_QUARANTINE.pop(qkey, None)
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
        except PreDispatchRefusal as e:
            # Aucun effet de bord UI : les tâches suivantes peuvent être traitées.
            log(f"⚠ refus avant injection UI pour {task_id}: {e}")
            continue
        except SocketUnavailableError as e:
            log(f"⚠ injection UI impossible pour {task_id}: {e}")
            if app_binary:
                relaunch_if_mute(socket_path, app_binary)
            break  # socket muette : aucun effet de bord envoyé, pas de quarantaine
        except Exception as e:
            # Effet de bord partiel ou composer non vidé : quarantaine persistante
            # (jamais levée sur le seul len==0, qui ignore les pièces jointes, #892).
            log(f"⚠ injection UI interrompue pour {task_id} (quarantaine persistée): {e}")
            _MEM_QUARANTINE[qkey] = {"task_id": task_id, "reason": str(e)}
            try:
                write_quarantine(root, task_id, str(e))
            except Exception as qerr:
                log(f"⚠ CRITIQUE écriture quarantaine impossible ({qerr}) — blocage mémoire actif")
            if app_binary and not ping(socket_path, timeout_s=1.0):
                relaunch_if_mute(socket_path, app_binary)
            break
    return count
