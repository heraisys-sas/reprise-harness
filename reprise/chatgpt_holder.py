"""Démon chatgpt-holder, framing socket, récupération de profil, serve() et send() (#658)."""
from datetime import datetime, timezone
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import socket as socket_module
import stat
import subprocess
import sys
import threading
import time
import uuid

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claude_cdp_pipe import launch_cdp_process, terminate_chrome
import runtime_paths
from chatgpt_capture import (
    MAX_PROMPT_CHARS,
    MAX_RECEIPT_BYTES,
    MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
    REQUEST_KEY,
    _send_receipt,
)
from chatgpt_cdp import (
    DEFAULT_BINARY,
    DEFAULT_PROFILE_ROOT,
    DIAG_PROBE,
    MAIN_URL,
    PROFILE_NAME,
    RECHATGPT_BINARY,
    _bounded_diag,
    _claim_lock,
    _dispatch,
    _load_receipt,
    _persist_receipt,
    _private_directory,
    _receipt_path,
    _release_lock,
    apply_window_title,
    build_args,
    census,
    dedicated_binary,
    dedicated_profile,
    drain_lifecycle,
    ensure_chatgpt_mode,
    inspect,
    install_stream_observer,
    probe,
    profile_path,
    resolve_binary,
    select_main,
)

def _child_exit_info(runtime):
    """Death of the holder's OWN child, remembered and logged exactly once (#638).

    Returns None while the child is alive (or unknown), else
    {pid, returncode, signal, exited_at[, expected]}: `signal` is the signal
    number when returncode < 0 (killed by signal), otherwise None; `exited_at`
    is the UTC time the holder OBSERVED the exit (poll granularity). The memo
    is keyed by pid and dropped by _holder_relaunch, so a new child starts
    clean. Nothing but numbers is logged (no secret, no profile content).
    """
    proc = runtime.get('proc')
    if proc is None:
        return None
    returncode = proc.poll()
    if not isinstance(returncode, int) or isinstance(returncode, bool):
        return None
    known = runtime.get('child_exit')
    if known is not None and known.get('pid') == proc.pid:
        return known
    info = {'pid': proc.pid, 'returncode': returncode,
            'signal': -returncode if returncode < 0 else None,
            'exited_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
    if runtime.get('child_exit_expected'):
        info['expected'] = True      # arrêt demandé par le holder (release)
    runtime['child_exit'] = info
    print('chatgpt-holder: child exited pid=%s returncode=%s signal=%s%s'
          % (info['pid'], returncode, info['signal'],
             ' (expected)' if info.get('expected') else ''),
          file=sys.stderr, flush=True)
    return info


def _holder_diag(runtime):
    """Read a bounded, conversation-free excerpt from the unique main page.

    `child_exited` (with `child_exit`) is answered only when the owned child is
    dead; a live child with an unusable pipe stays `pipe_unavailable`.
    """
    exit_info = _child_exit_info(runtime)
    if exit_info is not None:
        return {'status': 'child_exited', 'diag': None, 'child_exit': exit_info}
    transport = runtime.get('transport')
    try:
        state = census(transport)
    except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
        return {'status': 'pipe_unavailable', 'diag': None}
    if not isinstance(state, dict) or state.get('status') != 'ready':
        reason = state.get('status') if isinstance(state, dict) else None
        return {'status': reason or 'holder_not_ready', 'diag': None}
    try:
        result = transport.evaluate(DIAG_PROBE)
        diag = _bounded_diag(result)
        return {'status': 'ok', 'diag': diag}
    except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
        return {'status': 'diag_failed', 'diag': None}

def _holder_ensure_result(response):
    """Map an 'ensure' reply to the launch_rechatgpt outcome contract."""
    if not isinstance(response, dict):
        return {'status': 'error', 'verified': False, 'pid': None,
                'detail': 'holder_unavailable'}
    if response.get('status') == 'ready':
        return {'status': 'already_active', 'verified': True, 'pid': None,
                'detail': 'holder_listening'}
    if response.get('status') == 'holder_not_ready':
        return {'status': 'error', 'verified': False, 'pid': None,
                'detail': 'holder_chrome_unrecoverable'}
    return {'status': 'error', 'verified': False, 'pid': None,
            'detail': 'holder_unavailable'}


def holder_command(cmd, *, profile_root=DEFAULT_PROFILE_ROOT):
    """#543 : 'release' ou 'ensure' auprès du holder ; None si aucun n'écoute.

    Un holder antérieur à 'release' répond prompt_required (aucun effet).
    """
    if cmd not in ('release', 'ensure'):
        raise ValueError('holder command must be release or ensure')
    profile = dedicated_profile(profile_root)
    sock = _holder_connect(_holder_socket_path(profile.parent), timeout=2.0)
    if sock is None:
        return None
    return _holder_exchange(sock, {'cmd': cmd})


def launch_rechatgpt(*, timeout=30.0, profile_root=DEFAULT_PROFILE_ROOT):
    """Show the ReChatGPT clone through its holder (#564: never launched here).

    ReChatGPT is a child of the holder (`--remote-debugging-pipe` only works for
    the process that launched it), and the holder is a child of Reprise.app. A
    missing holder opens Reprise without activation (`_request_holder`); the
    holder is then asked 'ensure', which recovers its own instance (bounded
    relaunch) or admits the loss. `timeout` is kept for callers' compatibility.

    'launched' never means the ChatGPT screen is shown; only a census with
    exactly one MAIN_URL page sets verified=True.
    """
    profile = dedicated_profile(profile_root)
    holder, reason = _request_holder(_holder_socket_path(profile.parent), profile.parent)
    if holder is None:
        return {'status': 'error', 'verified': False, 'pid': None, 'detail': reason}
    # _holder_exchange raises the socket timeout itself and closes the socket.
    try:
        response = _holder_exchange(holder, {'cmd': 'ensure'})
    finally:
        try:
            holder.close()
        except OSError:
            pass
    return _holder_ensure_result(response)


def _holder_socket_path(profile_root):
    # #323 : the default holder socket lives in ~/.reprise/run (runtime_paths);
    # an explicit profile root (tests, isolated runs) keeps its socket beside it.
    if Path(profile_root) == DEFAULT_PROFILE_ROOT:
        return runtime_paths.CHATGPT_PIPE_SOCKET
    return Path(profile_root) / runtime_paths.CHATGPT_PIPE_SOCKET_NAME


# Default holder socket: ~/.reprise/run/chatgpt-cdp.sock. The profile lock and
# holder record stay in the profile root.
HOLDER_SOCKET_PATH = _holder_socket_path(DEFAULT_PROFILE_ROOT)

_HOLDER_START_ATTEMPTS = 30

# #564 : le holder est un enfant de Reprise.app (`reprise service-run chatgpt-holder`).
# Plus aucun holder détaché : un client qui le trouve absent ouvre Reprise (`open -g`,
# même modèle que codexd) puis attend son socket (décision opérateur 16/12, #564).
REPRISE_BUNDLE_ID = 'local.reprise.native'
# Lancement de ReChatGPT + recensement (jusqu'à 30 s) + ouverture de Reprise : 60 s.
_HOLDER_REQUEST_ATTEMPTS = 120
LOCK_HELD_EXIT = 73      # holder déjà tenu par un autre processus (ChildService : running_external)
UNAVAILABLE_EXIT = 78    # EX_CONFIG : binaire ChatGPT/ReChatGPT absent, pas de relance
# Verrou vide (holder en tout début de démarrage) considéré vivant pendant ce délai.
_EMPTY_LOCK_GRACE_SECONDS = 60
_SUPERVISED_RUNTIME = {}


def _request_holder(socket_path, profile_root=None, *, opener=None, sleep=None,
                    attempts=_HOLDER_REQUEST_ATTEMPTS):
    """(socket, None) quand le holder répond, sinon (None, raison).

    Le holder n'est jamais lancé ici : Reprise est ouverte sans activation et c'est
    elle qui le lance (#564). Seul connect() prouve qu'il est vivant.
    """
    sock = _holder_connect(socket_path, timeout=2.0)
    if sock is not None:
        return sock, None
    if profile_root is None or Path(profile_root) != Path(DEFAULT_PROFILE_ROOT):
        # Racine de profil explicite (tests, essais isolés) : Reprise ne supervise que le
        # profil par défaut, l'ouvrir n'amènerait aucun holder.
        return None, 'holder_unavailable'
    opener = opener or subprocess.run   # résolus à l'appel (tests : mock.patch)
    sleep = sleep or time.sleep
    try:
        done = opener(['/usr/bin/open', '-g', '-b', REPRISE_BUNDLE_ID], stdin=subprocess.DEVNULL,
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        return None, 'reprise_unavailable'
    if getattr(done, 'returncode', 1) != 0:
        return None, 'reprise_unavailable'
    for attempt in range(attempts):
        sock = _holder_connect(socket_path, timeout=0.5)
        if sock is not None:
            return sock, None
        if attempt != attempts - 1:
            sleep(0.5)
    return None, 'holder_unavailable'


def _process_table(runner=subprocess.run):
    """[(pid, ppid, command)] de l'utilisateur ; liste vide si ps échoue."""
    try:
        done = runner(['/bin/ps', '-axo', 'pid=,ppid=,command='], capture_output=True,
                      text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in (done.stdout or '').splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            rows.append((int(parts[0]), int(parts[1]), parts[2]))
    return rows


def _owns_profile(command, profile):
    """Instance CDP du profil : drapeau pipe et --user-data-dir exact (chemin avec espaces)."""
    flag = '--user-data-dir=' + str(profile)
    index = command.find(flag)
    if index < 0 or '--remote-debugging-pipe' not in command:
        return False
    end = index + len(flag)
    return end == len(command) or command[end] == ' '


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def reclaim_profile(profile_root, name='dedicated', *, table=None, kill=os.kill,
                    alive=_pid_alive, sleep=time.sleep, now=time.time):
    """Avant le lancement d'un holder supervisé (#564) : rendre le profil utilisable.

    - un holder répond, ou le verrou désigne une instance dont le père vit encore
      (holder en démarrage) : 'held', rien n'est touché ;
    - une instance ReChatGPT de ce profil sans père (ppid 1 : holder tué ou planté) n'a
      plus de pipe utilisable et bloquerait la suivante (instance unique) : elle est
      arrêtée (SIGTERM, puis SIGKILL après 5 s) (choix d'agent, à valider, #564) ;
    - un verrou sans propriétaire vivant est retiré.
    Seules les instances dont la ligne de commande porte ce profil exact sont visées.
    """
    profile = profile_path(profile_root, name)
    socket_path = _holder_socket_path(profile.parent)
    probe = _holder_connect(socket_path, timeout=0.5)
    if probe is not None:
        probe.close()
        return {'status': 'held', 'reason': 'holder_already_running'}
    rows = _process_table() if table is None else table
    lock = profile.parent / ('.' + name + '.cdp-pipe.lock')
    lock_pid = None
    try:
        info = lock.lstat()
    except FileNotFoundError:
        info = None
    if info is not None:
        if not stat.S_ISREG(info.st_mode):
            return {'status': 'held', 'reason': 'lock_not_regular'}
        text = lock.read_text(errors='replace').strip()
        if text.isdigit():
            lock_pid = int(text)
        elif now() - info.st_mtime < _EMPTY_LOCK_GRACE_SECONDS:
            return {'status': 'held', 'reason': 'lock_starting'}
    for pid, ppid, command in rows:
        if pid == lock_pid and ppid != 1 and _owns_profile(command, profile):
            return {'status': 'held', 'reason': 'lock_owner_alive'}
    orphans = [pid for pid, ppid, command in rows if ppid == 1 and _owns_profile(command, profile)]
    for pid in orphans:
        try:
            kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    for pid in orphans:
        for _ in range(50):
            if not alive(pid):
                break
            sleep(0.1)
        else:
            try:
                kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    removed = False
    if info is not None:
        try:
            if lock.lstat().st_ino == info.st_ino:
                lock.unlink()
                removed = True
        except FileNotFoundError:
            pass
    return {'status': 'clear', 'terminated': orphans, 'stale_lock_removed': removed}


def guard_exit():
    """Garde-fou d'orphelin du holder supervisé : Reprise est morte (#564).

    Ferme d'abord l'instance ReChatGPT possédée (bornée à 3 s), puis sort : ni holder
    ni copie ne survivent à Reprise.
    """
    proc = (_SUPERVISED_RUNTIME.get('runtime') or {}).get('proc')
    try:
        if proc is not None and proc.poll() is None:
            terminate_chrome(proc, timeout=3)
        lock = _SUPERVISED_RUNTIME.get('lock')
        if lock is not None:
            _release_lock(*lock)   # verrou rendu : le holder suivant n'attend pas
    finally:
        os._exit(75)
# One dispatch is bounded (launch ≤ 30 s + staging + completion ≤ 180 s + margin);
# the reply may take the whole budget, so the client recv must outlive it.
HOLDER_EXCHANGE_TIMEOUT_SECONDS = 240


def _holder_connect(path, timeout=2.0):
    """Return a connected unix socket, or None when nobody listens."""
    sock = socket_module.socket(socket_module.AF_UNIX, socket_module.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(path))
    except OSError:
        try:
            sock.close()
        except OSError:
            pass
        return None
    return sock


def _encode_holder_frame(payload):
    return (json.dumps(payload, sort_keys=True, ensure_ascii=False) + '\n').encode('utf-8')


def _read_holder_frame(sock, limit):
    frame = bytearray()
    while True:
        chunk = sock.recv(min(65536, limit + 1 - len(frame)))
        if not chunk:
            raise EOFError('Incomplete holder frame')
        frame.extend(chunk)
        if len(frame) > limit:
            raise ValueError('Holder frame exceeds byte limit')
        if b'\n' in frame:
            return json.loads(frame.partition(b'\n')[0])


def _holder_exchange(sock, payload):
    try:
        frame = _encode_holder_frame(payload)
        if len(frame) > MAX_REQUEST_BYTES:
            return None
        sock.settimeout(HOLDER_EXCHANGE_TIMEOUT_SECONDS)
        sock.sendall(frame)
        return _read_holder_frame(sock, MAX_RESPONSE_BYTES)
    except (OSError, EOFError, ValueError):
        return None
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _client_replay(profile, prompt, request_key):
    """Read-only durable replay when no holder lives: the receipt files are
    the single source of truth and outlive the holder process. None when no
    receipt exists yet (caller may then start a holder)."""
    prompt_hash = hashlib.sha256(prompt.encode('utf-8')).hexdigest()
    try:
        existing = _load_receipt(_receipt_path(profile, request_key), prompt_hash)
    except (OSError, ValueError, json.JSONDecodeError):
        return _send_receipt() | {'status': 'incertain', 'attempted': True,
                                  'reason': 'receipt_conflict_or_unreadable'}
    if existing is None:
        return None
    return existing | {'replayed': True}


# Issue #305: a holder records which helpers it runs from, so that a managed
# verify can tell a release holder from a source/ one or an outdated release.
_RELEASE_HELPERS = re.compile(
    r'/integration-releases/([0-9a-f]{64})/Contents/Resources/helpers/[^/]+\Z')
# #564 lot 2 : holder enfant de Reprise, servi depuis les helpers du bundle de l'app.
_APP_HELPERS = re.compile(r'/[^/]+\.app/Contents/Resources/helpers/[^/]+\Z')


def _holder_record_path(profile_root):
    return Path(profile_root) / 'dedicated.holder.json'


def holder_identity(script=None):
    """Where this holder code runs from: managed only under a release's helpers."""
    default_script = Path(__file__).resolve().with_name('chatgpt_desktop_pipe.py')
    script = Path(script if script is not None else default_script).resolve()
    match = _RELEASE_HELPERS.search(str(script))
    app_bundle = match is None and _APP_HELPERS.search(str(script)) is not None
    return {'script': str(script), 'python': sys.executable,
            'managed': match is not None or app_bundle,
            'app_bundle': app_bundle,
            'release_identity': match.group(1) if match else None}


def _write_holder_record(profile_root):
    """Best effort, private (0600), atomic (tmp + rename); None on failure."""
    path = _holder_record_path(profile_root)
    record = holder_identity() | {'pid': os.getpid(), 'started_at': time.time()}
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, 'O_NOFOLLOW'):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(tmp, flags, 0o600)
        try:
            os.write(fd, json.dumps(record, sort_keys=True).encode('utf-8'))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        return None
    return record


def _remove_holder_record(profile_root):
    """Remove the record only when this process wrote it."""
    path = _holder_record_path(profile_root)
    try:
        if path.is_symlink():
            return
        record = json.loads(path.read_text())
        if isinstance(record, dict) and record.get('pid') == os.getpid():
            path.unlink()
    except (OSError, ValueError):
        pass


def live_holder_record(profile_root=DEFAULT_PROFILE_ROOT):
    """('absent'|'stale'|'live', record): live only when the socket answers."""
    path = _holder_record_path(profile_root)
    try:
        if path.is_symlink():
            return 'stale', None
        record = json.loads(path.read_text())
    except FileNotFoundError:
        return 'absent', None
    except (OSError, ValueError):
        return 'stale', None
    if not isinstance(record, dict):
        return 'stale', None
    sock = _holder_connect(_holder_socket_path(profile_root), timeout=0.5)
    if sock is None:
        return 'stale', record
    sock.close()
    return 'live', record


def start_managed_holder(profile_root=DEFAULT_PROFILE_ROOT, name='dedicated'):
    """Managed relaunch (#305): spawn serve from these helpers, never source/.

    Refuses when a holder already answers; otherwise waits for the socket the
    same way send() does.
    """
    socket_path = _holder_socket_path(profile_root)
    sock = _holder_connect(socket_path, timeout=2.0)
    if sock is not None:
        sock.close()
        return {'status': 'refused', 'reason': 'holder_already_running'}
    # #564 : plus de holder détaché ; Reprise (ouverte sans activation) le lance.
    sock, reason = _request_holder(socket_path, profile_root)
    if sock is None:
        return {'status': 'refused', 'reason': reason}
    sock.close()
    return {'status': 'started', 'managed_by': 'reprise-app'} | holder_identity()


def holder_start_main(argv):
    """`reprise chatgpt-holder-start [--profile-root DIR]` entrypoint."""
    parser = argparse.ArgumentParser(prog='reprise chatgpt-holder-start')
    parser.add_argument('--profile-root', type=Path, default=DEFAULT_PROFILE_ROOT)
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        outcome = start_managed_holder(args.profile_root)
    except (ValueError, OSError) as exc:
        outcome = {'status': 'refused', 'reason': type(exc).__name__}
    print(json.dumps(outcome, sort_keys=True, ensure_ascii=False))
    return 0 if outcome.get('status') == 'started' else 2


def _holder_sigterm(_signum, _frame):
    # Close the socket and keep Chrome alive: only the holder owns the pipe,
    # and the finally block of serve() performs the bounded cleanup.
    raise SystemExit(0)


def _holder_receipt(receipt, **update):
    receipt.update(update)
    return receipt


def _holder_relaunch(runtime, binary, profile):
    """Bounded recovery: replace the owned Chrome + transport when the pipe died.

    A long-lived pipe dies on owl renderer reload churn (measured 17/11: one
    CDP timeout marks the transport dead forever). Only the holder's OWN child
    is touched — never the operator app — and the lock pid is refreshed so
    diagnostics keep pointing at the live instance.
    """
    old_transport = runtime.get('transport')
    old_proc = runtime.get('proc')
    # #373 (audit ChatGPT, points 1 et 3) : toute relance ouvre une page
    # vierge ; la conversation du dernier envoi n'existe plus pour ce holder.
    runtime.pop('last_request_key', None)
    _child_exit_info(runtime)            # trace la mort éventuelle avant de l'oublier
    runtime.pop('child_exit', None)
    runtime.pop('child_exit_expected', None)
    if old_transport is not None:
        for handle in (old_transport._reader, old_transport._writer):
            try:
                handle.close()
            except OSError:
                pass
    if old_proc is not None:
        terminate_chrome(old_proc, timeout=3)
    transport, proc = launch_cdp_process(binary, build_args(profile),
                                         label='ChatGPT Desktop')
    runtime['transport'] = transport
    runtime['proc'] = proc
    fd = runtime.get('lock_fd')
    if fd is not None:
        try:
            os.pwrite(fd, str(proc.pid).encode('ascii'), 0)
            os.fsync(fd)
        except OSError:
            pass
    return transport


def _holder_release(runtime):
    """#543 : rend la copie ReChatGPT possédée (régénération par app_clones).

    Seul l'enfant du holder est arrêté ; le holder reste à l'écoute et
    ensure/dispatch relancent la copie (relance bornée existante).
    """
    runtime.pop('last_request_key', None)
    transport, proc = runtime.get('transport'), runtime.get('proc')
    if transport is not None:
        for handle in (transport._reader, transport._writer):
            try:
                handle.close()
            except OSError:
                pass
    if proc is not None and proc.poll() is None:
        terminate_chrome(proc, timeout=5)
    if proc is not None and proc.poll() is None:
        return {'status': 'refused', 'reason': 'child_still_running'}
    runtime['child_exit_expected'] = True
    return {'status': 'released'}


def _holder_ensure(runtime, binary, profile):
    """Answer the 'ensure' command: is the owned Chrome actually alive?

    A holder can outlive its Chrome (window closed, pipe dead), so a listening
    socket proves nothing. One bounded relaunch of the OWN child mirrors
    _holder_dispatch's recovery before 'holder_not_ready' is answered.
    """
    transport = runtime.get('transport')
    try:
        state = census(transport)
    except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
        state = None
    if isinstance(state, dict) and state.get('status') == 'ready':
        return {'status': 'ready', 'verified': True}
    try:
        transport = _holder_relaunch(runtime, binary, profile)
    except (OSError, RuntimeError):
        return {'status': 'holder_not_ready', 'verified': False}
    for _attempt in range(60):
        if runtime['proc'].poll() is not None:
            break
        try:
            state = census(transport)
        except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
            state = None
        if isinstance(state, dict) and state.get('status') == 'ready':
            return {'status': 'ready', 'verified': True}
        time.sleep(0.5)
    return {'status': 'holder_not_ready', 'verified': False}


def _holder_dispatch(runtime, binary, profile, payload):
    """Validate, replay or dispatch one request on the holder's LIVE transport.

    A dead pipe or a lagging renderer triggers ONE bounded relaunch of the
    owned Chrome plus a fresh census before the request is refused.
    """
    if not isinstance(payload, dict):
        return _send_receipt() | {'reason': 'invalid_request'}
    prompt = payload.get('prompt')
    request_key = payload.get('request_key')
    if not isinstance(prompt, str) or not prompt.strip():
        return _send_receipt() | {'reason': 'prompt_required'}
    if len(prompt) > MAX_PROMPT_CHARS:
        return _send_receipt() | {'reason': 'prompt_too_large'}
    if request_key is None:
        request_key = hashlib.sha256(prompt.encode('utf-8')).hexdigest()
    if not isinstance(request_key, str) or not REQUEST_KEY.fullmatch(request_key):
        return _send_receipt() | {'reason': 'invalid_request_key'}
    prompt_hash = hashlib.sha256(prompt.encode('utf-8')).hexdigest()
    path = _receipt_path(profile, request_key)
    try:
        existing = _load_receipt(path, prompt_hash)
    except (OSError, ValueError, json.JSONDecodeError):
        return _send_receipt() | {'status': 'incertain', 'attempted': True,
                                  'reason': 'receipt_conflict_or_unreadable'}
    if existing is not None:
        existing['replayed'] = True
        return existing
    # Issue #373 (décision opérateur 12/12) : conversation neuve par défaut,
    # continuation seulement sur demande explicite. 'conversation' absent =
    # comportement historique (conversation courante), conservé pour les
    # appelants directs ; send() envoie toujours 'new' ou 'continue'.
    conversation = payload.get('conversation')
    continue_of = payload.get('continue_of')
    if conversation not in (None, 'new', 'continue'):
        return _send_receipt() | {'reason': 'invalid_conversation'}
    if conversation == 'continue':
        if not isinstance(continue_of, str) or not REQUEST_KEY.fullmatch(continue_of):
            return _send_receipt() | {'reason': 'invalid_continue_of'}
        # La conversation courante n'est celle du tour cité que si ce tour
        # est le dernier envoyé par CE holder ; sinon refus typé, sans repli
        # vers une conversation neuve ni vers la conversation courante.
        if runtime.get('last_request_key') != continue_of:
            return _send_receipt() | {'reason': 'conversation_moved',
                                      'continue_of': continue_of}
    # Quick census on the shared transport; one bounded relaunch on trouble.
    transport = runtime.get('transport')
    relaunched = False
    try:
        state = census(transport)
    except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
        state = None
    if not isinstance(state, dict) or state.get('status') != 'ready':
        try:
            transport = _holder_relaunch(runtime, binary, profile)
        except (OSError, RuntimeError):
            return _send_receipt() | {'reason': 'holder_not_ready'}
        relaunched = True
        ready = False
        for _attempt in range(60):
            if runtime['proc'].poll() is not None:
                break
            try:
                state = census(transport)
            except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
                state = None
            if isinstance(state, dict) and state.get('status') == 'ready':
                ready = True
                break
            time.sleep(0.5)
        if not ready:
            return _send_receipt() | {'reason': 'holder_not_ready'}
    if conversation == 'continue' and relaunched:
        # La relance de récupération a ouvert une page vierge : poursuivre
        # enverrait le followup hors de sa conversation (audit #492, point 1).
        return _send_receipt() | {'reason': 'conversation_moved',
                                  'continue_of': continue_of}
    if conversation == 'new':
        # #568 (décision opérateur 16/12) : conversation neuve par rechargement de la
        # page principale dans l'instance déjà ouverte, jamais par relance (une relance
        # met ReChatGPT au premier plan et rouvre la dernière conversation, mesuré le
        # 16/12). Vérification positive (aucune bulle, accueil « nouveau chat ») ou
        # refus typé, sans relance de repli. Aussi après une relance de récupération.
        transport, fresh_reason = _fresh_conversation(runtime, binary, profile)
        if transport is None:
            return _send_receipt() | {'reason': fresh_reason}
    # Issue #248 LOT 2: pure ChatGPT mode is verified (or switched to) before
    # any irreversible send; without a positive re-read, never dispatch.
    receipt = _send_receipt()
    mode = ensure_chatgpt_mode(transport)
    if not mode.get('verified'):
        receipt.update(reason=mode.get('reason') or 'unknown_state',
                       mode_diag=mode.get('diag'))
        return receipt
    receipt['mode'] = mode['mode']
    receipt['mode_verified'] = True
    if conversation == 'new':
        receipt['fresh_conversation'] = 'reload_verified'   # #568 : sans relance
    if conversation is not None:
        receipt['conversation_mode'] = conversation
        if conversation == 'continue':
            receipt['continue_of'] = continue_of
    try:
        result = _dispatch(transport, prompt, profile, request_key, receipt)
        if result.get('attempted'):
            runtime['last_request_key'] = request_key
        return result
    except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
        # Revue MAJEUR 1 : une exception CDP en staging (avant la frontière
        # irréversible) sortait de _dispatch et tuait la boucle serve() —
        # l'appelant restait sans réception utilisable. La garder ici rend la
        # défaillance explicite et laisse le holder vivre.
        if receipt.get('attempted'):
            # Frontière déjà franchie : jamais de re-dispatch sur incertain.
            runtime['last_request_key'] = request_key
            receipt.update(status='incertain',
                           reason='dispatch_exception_post_boundary')
        else:
            receipt.update(status='refused',
                           reason='dispatch_exception_pre_boundary')
        return receipt


CONVERSATION_MODES = ('new', 'continue')


# #568 : marqueurs mesurés le 16/12 sur ReChatGPT. Une conversation affichée porte des
# bulles (utilisateur, conversation, message) ; l'accueil « nouveau chat » porte le
# composer d'accueil. Lecture de compteurs seulement, jamais du texte de la conversation.
BLANK_CONVERSATION_PROBE = r"""(() => ({
  messages: document.querySelectorAll(
    '[data-user-message-bubble],[data-conversation-bubble],[data-dil-message-id]').length,
  home: document.querySelector('[data-home-feed-composer]') !== null,
  href: location.href
}))()"""
FRESH_RELOAD_READY_ATTEMPTS = 60      # 30 s pour que la page rechargée soit prête
FRESH_VERIFY_ATTEMPTS = 10            # puis 5 s pour constater l'accueil vide


def _blank_conversation(transport):
    try:
        state = transport.evaluate(BLANK_CONVERSATION_PROBE)
    except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
        return False
    return (isinstance(state, dict) and state.get('href') == MAIN_URL
            and state.get('messages') == 0 and state.get('home') is True)


def _fresh_conversation(runtime, binary, profile):
    """Conversation neuve dans l'instance possédée, sans la relancer (#568).

    Recharge la page principale (`location.reload()`) : mesuré le 16/12, l'accueil
    « nouveau chat » revient en moins de 2 s sans que ReChatGPT passe au premier plan.
    Retourne (transport, None) après vérification positive, sinon (None, raison) ;
    jamais de relance de repli (décision opérateur 16/12, #568).
    """
    transport = runtime.get('transport')
    if transport is None:
        return None, 'fresh_conversation_not_ready'
    runtime.pop('last_request_key', None)
    try:
        transport.evaluate('location.reload()')
    except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
        pass   # le contexte d'exécution disparaît avec la page : réponse non garantie
    ready = False
    for _attempt in range(FRESH_RELOAD_READY_ATTEMPTS):
        time.sleep(0.5)
        try:
            state = census(transport)
        except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
            state = None
        if isinstance(state, dict) and state.get('status') == 'ready':
            ready = True
            break
    if not ready:
        return None, 'fresh_conversation_not_ready'
    for _attempt in range(FRESH_VERIFY_ATTEMPTS):
        if _blank_conversation(transport):
            # Le transport a porté le tour précédent : ses trames ws en file
            # (conversation-turn-complete, conversation-created) ne doivent pas
            # clore ni ancrer le nouveau tour. Avec la relance, le transport
            # était neuf ; ici on vide la file explicitement.
            try:
                transport.drain_notifications()
            except (AttributeError, OSError, RuntimeError):
                pass
            return transport, None
        time.sleep(0.5)
    return None, 'fresh_conversation_unverified'


def _close_secondary_pages(transport):
    """One-window policy for the dedicated instance.

    owl restores the companion overlay (avatar) window next to the main chat
    window; close every page target that is not the main surface so the
    operator sees exactly one ReChatGPT window.
    """
    closed = 0
    try:
        infos = transport.call('Target.getTargets', {}).get('targetInfos') or []
        for info in infos:
            if info.get('type') == 'page' and info.get('url') != MAIN_URL:
                transport.call('Target.closeTarget', {'targetId': info.get('targetId')})
                closed += 1
    except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
        return closed
    return closed


def _serve_connection(conn, runtime, binary, profile):
    try:
        payload = _read_holder_frame(conn, MAX_REQUEST_BYTES)
    except (OSError, EOFError):
        return
    except ValueError:
        return
    if isinstance(payload, dict) and payload.get('cmd') == 'ensure' \
            and 'prompt' not in payload:
        receipt = _holder_ensure(runtime, binary, profile)
    elif isinstance(payload, dict) and payload.get('cmd') == 'diag' \
            and 'prompt' not in payload:
        receipt = _holder_diag(runtime)
    elif isinstance(payload, dict) and payload.get('cmd') == 'release' \
            and 'prompt' not in payload:
        receipt = _holder_release(runtime)
    elif isinstance(payload, dict) and payload.get('cmd') == 'capabilities' \
            and 'prompt' not in payload:
        # #373 : un holder antérieur ignore la clé 'conversation' ; send()
        # exige cette déclaration avant tout envoi (audit #492, point 2).
        receipt = {'status': 'ready', 'conversation_modes': list(CONVERSATION_MODES)}
    else:
        receipt = _holder_dispatch(runtime, binary, profile, payload)
    try:
        frame = _encode_holder_frame(receipt)
        if len(frame) > MAX_RESPONSE_BYTES:
            return
        conn.sendall(frame)
    except (OSError, ValueError):
        pass


def serve(binary=None, profile_root=DEFAULT_PROFILE_ROOT,
          name='dedicated', stop=None, supervised=False):
    """Long-lived holder: owns Chrome, the CDP pipe, and serves send requests.

    Chrome is owned for the holder's lifetime and is replaced (bounded relaunch)
    only when its CDP pipe died or the renderer never became ready; the
    operator app is never touched. The pipe constraint (only the launcher may
    use it) is what motivates this process. SIGTERM closes the socket and
    leaves Chrome running.

    supervised=True (#564, `reprise service-run chatgpt-holder`, enfant de Reprise) :
    le profil est d'abord récupéré (`reclaim_profile` : instance orpheline arrêtée,
    verrou périmé retiré) et la fin du holder ferme aussi son instance ReChatGPT
    (choix d'agent, à valider, #564) : rien ne survit au holder ni à Reprise.
    """
    profile = profile_path(profile_root, name)
    binary = resolve_binary(binary, name)
    if binary.is_symlink() or not binary.is_file() or not os.access(binary, os.X_OK):
        return {'status': 'refused', 'reason': 'binary_unavailable'}
    _private_directory(profile.parent)
    _private_directory(profile)
    socket_path = _holder_socket_path(profile.parent)
    if supervised:
        reclaimed = reclaim_profile(profile_root, name)
        if reclaimed['status'] == 'held':
            return {'status': 'refused', 'reason': 'holder_already_running',
                    'detail': reclaimed['reason']}
        if threading.current_thread() is threading.main_thread():
            # Dès le démarrage : un arrêt pendant le recensement passe aussi par finally,
            # qui ferme l'instance possédée (sinon SIGTERM tue le holder et la laisse orpheline).
            signal.signal(signal.SIGTERM, _holder_sigterm)
    lock, fd = _claim_lock(profile.parent, name)
    if supervised:
        _SUPERVISED_RUNTIME['lock'] = (lock, fd)
    transport = proc = server = None
    runtime = None
    bound = False
    try:
        try:
            transport, proc = launch_cdp_process(binary, build_args(profile),
                                                 label='ChatGPT Desktop')
        except (OSError, RuntimeError):
            return {'status': 'refused', 'reason': 'launch_failed'}
        os.write(fd, str(proc.pid).encode('ascii'))
        os.fsync(fd)
        runtime = {'transport': transport, 'proc': proc, 'lock_fd': fd}
        if supervised:
            # Le garde-fou d'orphelin (guard_exit) lit l'instance courante, relances comprises.
            _SUPERVISED_RUNTIME['runtime'] = runtime
        # No `open`/activation here: the owned child registers its app:// page
        # by itself (measured across every 17/11 run), and `open <bundle>`
        # launches or fronts the OPERATOR instance when the bundle id is
        # shared — an operator-visible side effect that never helped census.
        ready = False
        for attempt in range(60):
            try:
                state = census(transport)
            except (TimeoutError, EOFError, RuntimeError):
                state = None
            if isinstance(state, dict) and state.get('status') == 'ready':
                ready = True
                _close_secondary_pages(transport)
                apply_window_title(transport)
                break
            if proc.poll() is not None:
                return {'status': 'refused', 'reason': 'instance_exited'}
            time.sleep(0.5)
        if not ready:
            return {'status': 'refused', 'reason': 'holder_not_ready'}
        try:
            st = os.lstat(socket_path)
        except FileNotFoundError:
            st = None
        if st is not None:
            if not stat.S_ISSOCK(st.st_mode):
                return {'status': 'refused', 'reason': 'socket_path_not_socket'}
            probe = _holder_connect(socket_path, timeout=0.5)
            if probe is not None:
                probe.close()
                return {'status': 'refused', 'reason': 'holder_already_running'}
            # Nobody answers: orphaned socket file, no live holder holds it.
            try:
                if not stat.S_ISSOCK(os.lstat(socket_path).st_mode):
                    return {'status': 'refused', 'reason': 'socket_path_not_socket'}
                socket_path.unlink()
            except FileNotFoundError:
                pass
        try:
            runtime_paths.prepare_socket(socket_path)
        except (runtime_paths.RunDirError, OSError):
            return {'status': 'refused', 'reason': 'run_dir_unsafe'}
        previous_mask = os.umask(0o077)
        try:
            server = socket_module.socket(socket_module.AF_UNIX, socket_module.SOCK_STREAM)
            server.bind(str(socket_path))
            bound = True
        finally:
            os.umask(previous_mask)
        os.chmod(socket_path, 0o600)
        # Written once the socket is ours and before listen(): a holder that
        # answers always has its record, and the holder_already_running path
        # never overwrites a live holder's record (#305).
        _write_holder_record(profile.parent)
        server.listen(8)
        server.settimeout(0.5)
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, _holder_sigterm)
        last_maintenance = 0.0
        while stop is None or not stop.is_set():
            try:
                conn, _ = server.accept()
            except socket_module.timeout:
                _child_exit_info(runtime)    # #638 : mort de l'enfant tracée sans attendre une commande
                # Idle maintenance: owl re-opens the companion overlay after
                # startup and resets document.title on re-render; enforce the
                # one-window ReChatGPT identity while nothing is dispatched.
                if time.monotonic() - last_maintenance >= 10.0:
                    last_maintenance = time.monotonic()
                    _close_secondary_pages(transport)
                    apply_window_title(transport)
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(10.0)
                _serve_connection(conn, runtime, binary, profile)
        return {'status': 'holder_stopped'}
    finally:
        if server is not None:
            try:
                server.close()
            except OSError:
                pass
        if server is not None:
            _remove_holder_record(profile.parent)
        if bound:
            try:
                if stat.S_ISSOCK(os.lstat(socket_path).st_mode):
                    socket_path.unlink()
            except OSError:
                pass
        if supervised:
            # #564 : l'instance possédée suit son holder (relances : runtime['proc']).
            owned = (runtime or {}).get('proc', proc)
            if owned is not None and owned.poll() is None:
                terminate_chrome(owned, timeout=5)
            _SUPERVISED_RUNTIME.clear()
        if lock is not None:
            _release_lock(lock, fd)
        # Unsupervised: Chrome and the transport stay alive (pre-#564 contract).


def send(prompt, binary=None, profile_root=DEFAULT_PROFILE_ROOT,
         name='default', request_key=None, continue_of=None):
    """At-most-once dispatch delegated to the profile's persistent holder.

    send owns no transport: it validates locally, then talks to the holder
    socket (starting the detached holder when absent). Durable receipts are
    the holder's business (same profile folder, single source of truth).
    """
    receipt = _send_receipt()
    binary = resolve_binary(binary, name)
    if not isinstance(prompt, str) or not prompt.strip():
        receipt['reason'] = 'prompt_required'
        return receipt
    if len(prompt) > MAX_PROMPT_CHARS:
        receipt['reason'] = 'prompt_too_large'
        return receipt
    if request_key is None:
        # Repeating identical prompts is intentionally blocked by default.
        request_key = hashlib.sha256(prompt.encode('utf-8')).hexdigest()
    if not isinstance(request_key, str) or not REQUEST_KEY.fullmatch(request_key):
        receipt['reason'] = 'invalid_request_key'
        return receipt
    try:
        profile = profile_path(profile_root, name)
    except ValueError:
        receipt['reason'] = 'invalid_profile'
        return receipt
    socket_path = _holder_socket_path(profile.parent)
    sock = _holder_connect(socket_path, timeout=2.0)
    if sock is None:
        replay = _client_replay(profile, prompt, request_key)
        if replay is not None:
            return replay
        # #564 : le holder est un enfant de Reprise ; on ouvre Reprise, jamais de holder détaché.
        sock, reason = _request_holder(socket_path, profile.parent)
        if sock is None:
            receipt['reason'] = reason
            return receipt
    # Issue #373 (audit #492, point 2) : un holder antérieur ignorerait la clé
    # 'conversation' et enverrait dans la conversation courante. Il répond à
    # 'capabilities' par un refus prompt_required, sans rien envoyer.
    caps = _holder_exchange(sock, {'cmd': 'capabilities'})
    if not isinstance(caps, dict) or 'new' not in (caps.get('conversation_modes') or ()):
        receipt['reason'] = 'holder_outdated'
        return receipt
    sock = _holder_connect(socket_path, timeout=2.0)
    if sock is None:
        receipt['reason'] = 'holder_unavailable'
        return receipt
    # Issue #373 : conversation neuve par défaut ; continue_of (request_key du
    # tour précédent) demande explicitement de poursuivre sa conversation.
    payload = {'prompt': prompt, 'request_key': request_key,
               'conversation': 'new' if continue_of is None else 'continue'}
    if continue_of is not None:
        payload['continue_of'] = continue_of
    response = _holder_exchange(sock, payload)
    if not isinstance(response, dict):
        receipt['reason'] = 'holder_unavailable'
        return receipt
    return response


