"""CDP pipe transport for Claude resumption after quota.

Messages are JSON separated by NUL ('\0'). In --remote-debugging-pipe mode
Chrome reads commands from its fd 3 and writes responses to its fd 4
(devtools_pipe_handler.cc, chromium main). The transport attaches to the
browser target with flatten and sends the returned sessionId on every
subsequent message: Target.getTargets, Target.attachToTarget {flatten:true},
Runtime.evaluate (returnByValue + awaitPromise), Input.insertText. No domain
enable call is ever sent.
"""
import fcntl
import json
import os
import select
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

# Per-response wait bound: a CDP command that gets no response frame within
# this many seconds raises TimeoutError and the transport is marked dead.
DEFAULT_CDP_TIMEOUT = 15.0


# ---------------------------------------------------------------------------
# PipeTransport
# ---------------------------------------------------------------------------

class PipeTransport:
    """Speak CDP over a pair of file descriptors framed by NUL."""

    def __init__(self, child_proc, read_fd, write_fd, timeout=DEFAULT_CDP_TIMEOUT):
        """Wrap a Popen plus the parent's pipe ends, passed as parameters.

        In --remote-debugging-pipe mode Chrome reads commands from fd 3 and
        writes responses to fd 4. *read_fd* reads what Chrome writes on fd 4,
        *write_fd* feeds what Chrome reads on fd 3: the parent dup2's
        rA→3 (commands) and wB→4 (responses) around Popen, keeps wA/rB for
        itself and passes (3, 4) via pass_fds — no fd is hard-coded here.
        """
        self._proc = child_proc
        self._id = 0
        self._session_id = None
        self._timeout = timeout
        self._dead = False
        # Reader must be unbuffered: with a BufferedReader, read(1) can be
        # served from bytes already buffered while the fd itself is empty,
        # which would defeat the select() gate below.
        self._reader = os.fdopen(read_fd, 'rb', buffering=0)
        self._writer = os.fdopen(write_fd, 'wb')
        # CDP notifications (no 'id') collected here instead of being dropped;
        # consumers drain via drain_notifications() (issue #156; drained CDP
        # events only, e.g. WS lifecycle frames — never a conversation stream).
        self._notifications = []

    # -- framing -------------------------------------------------------------

    def _send(self, message):
        """Encode *message* as JSON + NUL delimiter."""
        payload = json.dumps(message, ensure_ascii=False).encode('utf-8') + b'\0'
        self._writer.write(payload)
        self._writer.flush()

    def _receive(self):
        """Read one NUL-delimited JSON frame. Skip notifications (no 'id').

        Reads byte-by-byte (unbuffered read(1)) until a NUL is found. Each
        byte read is gated by select(), so the total wait for one response
        frame is bounded by *timeout*. Past the deadline the position in the
        frame stream is unknown: the transport is marked dead and
        TimeoutError is raised. Never reuse the transport after a timeout.
        """
        if self._dead:
            raise RuntimeError("CDP pipe transport dead after a previous timeout")
        deadline = time.monotonic() + self._timeout
        while True:
            raw = bytearray()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([self._reader.fileno()], [], [], remaining)[0]:
                    self._dead = True
                    raise TimeoutError(
                        f"No CDP response within {self._timeout:g}s; transport marked dead")
                chunk = self._reader.read(1)
                if not chunk:
                    raise EOFError("Pipe closed by Chrome")
                if chunk == b'\0':
                    break
                raw.extend(chunk)
            raw = raw.rstrip(b'\0')
            frame = json.loads(raw.decode('utf-8'))
            if not isinstance(frame, dict):
                continue
            # Collect notifications (no 'id' field) instead of dropping them;
            # bounded so a chatty session cannot grow this list indefinitely.
            if 'id' not in frame:
                if len(self._notifications) < 10000:
                    self._notifications.append(frame)
                continue
            return frame

    # -- lifecycle -----------------------------------------------------------

    def pick_and_attach(self, chat_id):
        """One getTargets → the page whose URL contains claude.ai/chat/<chat_id> →
        attachToTarget {flatten:true} on that target only.

        Returns the sessionId, which is then sent on every subsequent message,
        or raises RuntimeError.
        """
        targets_resp = self.call("Target.getTargets", {})
        targets = targets_resp.get("targetInfos", [])
        expected_path = "/chat/" + str(chat_id)
        selected = None
        for info in targets:
            if info.get("type") != "page":
                continue
            url = info.get("url")
            if not isinstance(url, str):
                continue
            try:
                parsed = urlsplit(url)
            except ValueError:
                continue
            if (parsed.scheme == "https" and parsed.netloc == "claude.ai"
                    and (parsed.path == expected_path
                         or parsed.path.startswith(expected_path + "/"))):
                selected = info
                break
        if selected is None:
            raise RuntimeError(f"Page claude.ai/chat/{chat_id} introuvable")
        resp = self.call("Target.attachToTarget",
                         {"targetId": selected.get("targetId"), "flatten": True})
        sid = resp.get("sessionId")
        if isinstance(sid, str):
            self._session_id = sid
        return sid

    def attach_to(self, target_id):
        """attachToTarget {flatten:true} on an explicit target id.

        Public counterpart of pick_and_attach for readers that already know
        the target (e.g. claude_quota_banner scans pages by URL); the
        returned sessionId is then sent on every subsequent message.
        """
        resp = self.call("Target.attachToTarget",
                         {"targetId": target_id, "flatten": True})
        sid = resp.get("sessionId")
        if isinstance(sid, str):
            self._session_id = sid
        return sid

    def call(self, method, params=None):
        """Send a CDP command and return the result dict."""
        if self._dead:
            raise RuntimeError("CDP pipe transport dead after a previous timeout")
        self._id += 1
        msg_id = self._id
        cmd = {"id": msg_id, "method": method, "params": params or {}}
        if self._session_id is not None:
            cmd["sessionId"] = self._session_id
        self._send(cmd)
        resp = self._receive()
        # Electron renderers reload their page shortly after launch, which
        # destroys the attached session. A dead sessionId poisons every later
        # command, including browser-level ones like Target.getTargets, so
        # drop the session and retry once without it: the caller then
        # re-selects and re-attaches a fresh target.
        if (self._session_id is not None and "error" in resp
                and "Session with given id not found" in str(resp["error"].get("message", ""))):
            self._session_id = None
            cmd.pop("sessionId", None)
            self._send(cmd)
            resp = self._receive()
        if resp.get("id") != msg_id:
            raise RuntimeError(f"Unexpected response id: expected {msg_id}, got {resp.get('id')}")
        if "error" in resp:
            raise RuntimeError(resp["error"].get("message", "CDP error"))
        return resp.get("result", {})

    def evaluate(self, expression):
        """Runtime.evaluate with returnByValue + awaitPromise; return value."""
        result = self.call("Runtime.evaluate", {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": True})
        if result.get("exceptionDetails"):
            raise RuntimeError("CDP Runtime.evaluate exception")
        value = result.get("result") or {}
        if not isinstance(value, dict):
            raise RuntimeError("CDP evaluate result not a dict")
        return value.get("value")

    def insert_text(self, text):
        """Input.insertText on the focused element."""
        self.call("Input.insertText", {"text": text})

    def drain_notifications(self):
        """Return and clear notifications collected since the last drain."""
        items, self._notifications = self._notifications, []
        return items

    def close(self):
        """Close the reader side; do NOT kill the child here."""
        try:
            self._reader.close()
        except Exception:
            pass
        try:
            self._writer.close()
        except Exception:
            pass

    @property
    def proc(self):
        return self._proc


# ---------------------------------------------------------------------------
# Profile / lock helpers
# ---------------------------------------------------------------------------

def _profile_dir(profile_name=None):
    """Default profile when profile_name is None or the default 'chrome';
    otherwise an isolated cookie profile per target."""
    if profile_name in (None, '', 'chrome'):
        return Path(os.environ.get(
            "CLAUDE_CDP_PROFILE",
            os.path.expanduser("~/.local/share/claude-cdp/chrome")))
    return Path(os.path.expanduser(f"~/.local/share/claude-cdp/profiles/{profile_name}"))


def _chrome_bin():
    return os.environ.get(
        "CLAUDE_CDP_CHROME",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def _hostname_pid_lock(profile):
    """Return (lock_path, hostname-pid symlink path).

    Non-default per-target profiles share profiles/cdp-state/, so their lock
    names are qualified with the profile name; the default profile keeps the
    historical unqualified name.
    """
    hostname = socket.gethostname()
    state = profile.parent / "cdp-state"
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    suffix = "" if profile.name == "chrome" else f"-{profile.name}"
    lock_path = state / f"{hostname}-pid{suffix}"
    return lock_path, lock_path


def _lock_pid(lock_path):
    """PID read from the lock; <= 1 would make kill(pid, 0) probe a group or launchd (#94)."""
    pid = int(lock_path.read_text().strip())
    if pid <= 1:
        raise ValueError('PID de verrou invalide : %d' % pid)
    return pid


def sweep_dead_lock(lock_path):
    """If the PID file points to a dead process, unlink it. Return True if swept."""
    if not lock_path.exists():
        return False  # nothing to sweep
    try:
        pid = _lock_pid(lock_path)
        os.kill(pid, 0)
        return False  # still alive
    except (ValueError, OSError):
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass
        return True


SINGLETON_LOCK = 'SingletonLock'
SINGLETON_COMPANIONS = ('SingletonSocket', 'SingletonCookie')


def _is_dedicated_profile(profile):
    """True only for Reprise's own Chrome profiles (default, env override or
    ~/.local/share/claude-cdp/...); never a user's regular Chrome profile."""
    candidate = os.path.normpath(os.path.abspath(os.path.expanduser(str(profile))))
    default = os.path.normpath(os.path.abspath(str(_profile_dir())))
    root = os.path.normpath(os.path.expanduser('~/.local/share/claude-cdp'))
    return candidate == default or candidate.startswith(root + os.sep)


def _log_stage(stage, **fields):
    """One JSON line on stderr; the Quick Apply daemon redirects it to quick-apply.log."""
    try:
        sys.stderr.write(json.dumps({'stage': stage, **fields}, ensure_ascii=False) + '\n')
        sys.stderr.flush()
    except (OSError, ValueError):
        pass


def sweep_orphan_singleton_lock(profile):
    """Remove Chrome's SingletonLock only when proven orphan (#105).

    The lock is a symlink to '<hostname>-<pid>'. It is removed only for a
    dedicated Reprise profile, a symlink on this host whose PID is > 1 and for
    which os.kill(pid, 0) raises ProcessLookupError. A live PID (including
    PermissionError), another host or any unparsable value keeps the lock.
    Returns {'decision': ..., ...}.
    """
    profile = Path(profile)
    lock = profile / SINGLETON_LOCK
    if not os.path.lexists(lock):
        return {'decision': 'absent'}
    if not _is_dedicated_profile(profile):
        return {'decision': 'not_dedicated'}
    if not lock.is_symlink():
        return {'decision': 'not_symlink'}
    try:
        target = os.readlink(lock)
    except OSError:
        return {'decision': 'unparsable'}
    host, sep, pid_text = target.rpartition('-')
    if not sep or not host or not pid_text.isdigit():
        return {'decision': 'unparsable', 'target': target}
    if host != socket.gethostname():
        return {'decision': 'foreign_host', 'target': target}
    pid = int(pid_text)
    if pid <= 1:
        return {'decision': 'invalid_pid', 'target': target}
    try:
        os.kill(pid, 0)
        return {'decision': 'alive', 'pid': pid}
    except ProcessLookupError:
        pass
    except PermissionError:
        return {'decision': 'alive', 'pid': pid}
    except OSError:
        return {'decision': 'uncertain', 'pid': pid}
    try:
        lock.unlink()
    except OSError as exc:
        return {'decision': 'unlink_failed', 'pid': pid, 'error': type(exc).__name__}
    removed = [SINGLETON_LOCK]
    for name in SINGLETON_COMPANIONS:
        companion = profile / name
        if companion.is_symlink():
            try:
                companion.unlink()
                removed.append(name)
            except OSError:
                pass
    result = {'decision': 'removed', 'pid': pid, 'removed': removed}
    _log_stage('singleton_lock_orphan_removed', profile=str(profile), **result)
    return result


def check_profile_busy(lock_path):
    """Return {'ok': False, 'status': 'profile_busy', ...} or None if free."""
    try:
        pid = _lock_pid(lock_path)
        os.kill(pid, 0)
        mtime = lock_path.stat().st_mtime
        return {'ok': False, 'status': 'profile_busy', 'pid': pid,
                'lock_mtime': mtime}
    except (ValueError, OSError):
        return None


def write_lock(lock_path, pid):
    """Write current PID to the lock file."""
    lock_path.write_text(str(pid))


# ---------------------------------------------------------------------------
# Chrome launcher
# ---------------------------------------------------------------------------

def build_chrome_args(profile, origin="https://claude.ai"):
    """Return the argument list for Chrome (without the binary itself)."""
    return [
        "--remote-debugging-pipe",
        f"--user-data-dir={profile}",
        f"--app={origin}",
        "--disable-blink-features=AutomationControlled",
        "--no-first-run",
        "--no-default-browser-check",
    ]


def launch_cdp_process(program, arguments, *, label='CDP'):
    """Spawn an owned process with private CDP fd 3/4.

    The launcher preserves the parent's original descriptors 3/4 *before*
    creating any new pipe. It duplicates all pipe ends above fd 19 before
    wiring child descriptors; otherwise os.pipe may itself allocate 3/4 and
    an accidental close() would invalidate pass_fds or the transport.
    """
    program = str(program)
    if not Path(program).is_file() or not os.access(program, os.X_OK):
        raise RuntimeError(f'Binaire {label} introuvable ou non exécutable : {program}')
    if not isinstance(arguments, (list, tuple)) or not all(isinstance(x, str) for x in arguments):
        raise ValueError('Arguments CDP invalides')

    saved = []
    for fd in (3, 4):
        try:
            saved.append((fd, fcntl.fcntl(fd, fcntl.F_DUPFD, 9)))
        except OSError:
            saved.append((fd, None))

    def restore():
        for fd, dup in saved:
            if dup is not None:
                try:
                    os.dup2(dup, fd)
                finally:
                    os.close(dup)
            else:
                try:
                    os.close(fd)
                except OSError:
                    pass

    originals, elevated = [], []
    proc = None
    wiring = False
    try:
        for _ in range(2):
            pair = os.pipe()
            originals.extend(pair)
        # Every endpoint, including parent-side wA/rB, must survive dup2(3/4).
        for fd in originals:
            elevated.append(fcntl.fcntl(fd, fcntl.F_DUPFD, 20))
        for fd in originals:
            os.close(fd)
        originals = []
        rA, wA, rB, wB = elevated
        env = dict(os.environ)
        env.pop('DISPLAY', None)
        env.pop('WAYLAND_DISPLAY', None)
        wiring = True
        os.dup2(rA, 3)
        os.dup2(wB, 4)
        try:
            proc = subprocess.Popen(
                [program, *arguments],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True, close_fds=True,
                pass_fds=(3, 4), env=env,
            )
        except OSError as exc:
            raise RuntimeError(f'Impossible de lancer {label} : {exc}') from exc
    finally:
        if wiring:
            restore()
        else:
            # No process was spawned, but saved parent descriptors must close.
            for _, dup in saved:
                if dup is not None:
                    os.close(dup)
        for fd in originals:
            try:
                os.close(fd)
            except OSError:
                pass
        # The child ends are not owned by the parent after Popen.
        for fd in (elevated[0:1] + elevated[3:4]) if len(elevated) == 4 else elevated:
            try:
                os.close(fd)
            except OSError:
                pass
        if proc is None and len(elevated) == 4:
            for fd in (elevated[1], elevated[2]):
                try:
                    os.close(fd)
                except OSError:
                    pass

    if proc.poll() is not None:
        for fd in (wA, rB):
            try:
                os.close(fd)
            except OSError:
                pass
        raise RuntimeError(f'{label} exited immediately with code {proc.returncode}')
    return PipeTransport(proc, rB, wA), proc

def launch_chrome(profile=None, origin=None):
    """Preserve the historical Chrome API and lock policy on shared CDP pipe."""
    if profile is None:
        profile = _profile_dir()
    lock_path, _ = _hostname_pid_lock(profile)
    sweep_dead_lock(lock_path)
    singleton = sweep_orphan_singleton_lock(profile)
    if singleton['decision'] in ('alive', 'foreign_host', 'invalid_pid',
                                 'unparsable', 'not_symlink', 'uncertain',
                                 'unlink_failed'):
        _log_stage('singleton_lock_kept', profile=str(profile), **singleton)
    transport, proc = launch_cdp_process(
        _chrome_bin(), build_chrome_args(profile, origin or 'https://claude.ai'),
        label='Chrome')
    write_lock(lock_path, proc.pid)
    return transport, proc

def terminate_chrome(proc, timeout=10.0):
    """SIGTERM → wait bounded → SIGKILL."""
    if proc is None:
        return
    try:
        proc.terminate()
    except OSError:
        pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            ret = proc.wait(timeout=0.2)
            return ret
        except subprocess.TimeoutExpired:
            continue
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=2)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Test helper: bidirectional echo without Chrome
# ---------------------------------------------------------------------------

def test_bidirectional():
    """Round-trip test using cat as child (mirrors Chrome pipe protocol)."""
    rA, wA = os.pipe()  # parent writes to wA → child reads from rA (stdin)
    rB, wB = os.pipe()  # child writes to wB (stdout) → parent reads from rB

    proc = subprocess.Popen(
        ['cat'],
        stdin=rA, stdout=wB, stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )

    os.close(rA)
    os.close(wB)

    # Send a JSON frame + NUL via raw write
    payload = json.dumps({"hello": "world"}).encode() + b'\0'
    os.write(wA, payload)
    os.close(wA)

    # Read back via raw read (non-blocking loop to avoid blocking on buffered reader)
    raw = bytearray()
    deadline = time.monotonic() + 3
    while b'\0' not in raw and time.monotonic() < deadline:
        try:
            chunk = os.read(rB, 4096)
            if not chunk:
                break
            raw.extend(chunk)
        except BlockingIOError:
            time.sleep(0.05)

    os.close(rB)
    proc.wait(timeout=5)

    assert b'{"hello": "world"}' in raw, f"Expected echo, got {raw!r}"
    return True


if __name__ == '__main__':
    print("Test aller-retour sans Chrome...")
    test_bidirectional()
    print("OK — pipe framing fonctionne.")
