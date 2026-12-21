#!/usr/bin/env python3
"""Module Ansible : services de Reprise par Reprise.app, leur seul père (#564).

claude-desktopd et checkpoint-completions sont des processus enfants de Reprise.app
(décision opérateur 16/12, #564) : ce module ne lance jamais un daemon lui-même.
- started   : ouvre Reprise en arrière-plan (`open -g -b`) si elle ne tourne pas ;
- restarted : demande à Reprise de quitter (Apple Event « quit », arrêt propre de ses
  enfants), arrête par jeton un claude-desktopd détaché d'avant #564 s'il en reste un,
  puis rouvre Reprise.
Puis attend le socket Quick Apply par connect() — jamais par existence du fichier — et
rapporte le père du daemon (`parent_is_reprise`).
"""
from ansible.module_utils.basic import AnsibleModule

SOCKET = "~/.reprise/run/quick-entry.sock"  # miroir de reprise/runtime_paths.py (#323)
CHECKPOINT_PORT = 8778                      # miroir de service_supervisor.PORT_CHECKPOINT


def socket_alive(path):
    import socket
    try:
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(2)
        s.connect(path)
        s.close()
        return True
    except OSError:
        return False


def tcp_alive(port):
    import socket
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            return True
    except OSError:
        return False


def run(cmd, timeout=20):
    import subprocess
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as error:
        return 1, "", str(error)


def _valid_bundle_id(bundle_id):
    import re
    if not isinstance(bundle_id, str) or not re.fullmatch(r'[A-Za-z0-9._-]+', bundle_id):
        raise ValueError("bundle_id invalide : %r" % (bundle_id,))
    return bundle_id


def reprise_running(bundle_id):
    bundle_id = _valid_bundle_id(bundle_id)
    rc, out, _ = run(["/usr/bin/osascript", "-e", 'application id "%s" is running' % bundle_id])
    return rc == 0 and out == "true"


def reprise_pid(bundle_id):
    rc, out, _ = run(["/usr/bin/lsappinfo", "info", "-only", "pid", "-app", bundle_id])
    digits = "".join(c for c in out.split("=")[-1] if c.isdigit()) if rc == 0 else ""
    return int(digits) if digits else None


def socket_owner(path):
    """PID qui tient le socket (lsof) et son père, ou (None, None)."""
    rc, out, _ = run(["/usr/sbin/lsof", "-t", path])
    pids = [int(p) for p in out.split() if p.isdigit()] if rc == 0 else []
    if not pids:
        return None, None
    rc, out, _ = run(["/bin/ps", "-o", "ppid=", "-p", str(pids[0])])
    return pids[0], (int(out) if out.strip().isdigit() else None)


def main():
    import os
    import time

    module = AnsibleModule(
        argument_spec={
            "state": {"type": "str", "choices": ["started", "restarted"], "default": "started"},
            "bundle_id": {"type": "str", "default": "local.reprise.native"},
            "runtime_python": {"type": "str", "required": True},
            "helpers": {"type": "str", "required": True},
            "wait_timeout": {"type": "int", "default": 60},
        },
        supports_check_mode=False,
    )
    params = module.params
    try:
        bundle_id = _valid_bundle_id(params["bundle_id"])
    except ValueError as error:
        module.fail_json(msg=str(error))
    sock = os.path.expanduser(SOCKET)
    changed = False
    steps = []

    if params["state"] == "restarted" and reprise_running(bundle_id):
        rc, _, err = run(["/usr/bin/osascript", "-e", 'tell application id "%s" to quit' % bundle_id], timeout=30)
        if rc != 0:
            module.fail_json(msg="Reprise n'a pas accepté de quitter : %s" % err, steps=steps)
        deadline = time.time() + 30
        while reprise_running(bundle_id) and time.time() < deadline:
            time.sleep(0.5)
        if reprise_running(bundle_id):
            module.fail_json(msg="Reprise tourne encore 30 s après la demande de fermeture ; aucun kill.", steps=steps)
        steps.append("reprise_quit")
        changed = True

    if params["state"] == "restarted" and socket_alive(sock):
        # Reprise fermée et socket vivant : daemon détaché d'avant #564 -> arrêt authentifié.
        rc, out, err = run([params["runtime_python"], "-E", "-s", "-B",
                            params["helpers"] + "/reprise", "quick-apply-daemon-stop"], timeout=30)
        steps.append("legacy_daemon_stop: " + (out or err)[-300:])
        if socket_alive(sock):
            module.fail_json(msg="claude-desktopd détaché toujours actif après l'arrêt authentifié ; "
                                 "voir docs/runbooks/MANAGED-UPDATE.md.", steps=steps)
        changed = True

    if not reprise_running(bundle_id):
        rc, _, err = run(["/usr/bin/open", "-g", "-b", bundle_id], timeout=30)
        if rc != 0:
            module.fail_json(msg="Ouverture de Reprise impossible (open -b %s) : %s" % (bundle_id, err), steps=steps)
        steps.append("reprise_opened")
        changed = True

    deadline = time.time() + params["wait_timeout"]
    while time.time() < deadline and not socket_alive(sock):
        time.sleep(0.5)
    if not socket_alive(sock):
        module.fail_json(msg="Socket Quick Apply non prêt après %ss : %s (réglage « Démarrer claude-desktopd "
                             "à l'ouverture de Reprise » ?)" % (params["wait_timeout"], sock), steps=steps)
    owner, parent = socket_owner(sock)
    app_pid = reprise_pid(bundle_id)
    module.exit_json(changed=changed, socket=sock, ready=True, steps=steps,
                     daemon_pid=owner, daemon_ppid=parent, reprise_pid=app_pid,
                     parent_is_reprise=(parent is not None and parent == app_pid),
                     checkpoint_ready=tcp_alive(CHECKPOINT_PORT))


if __name__ == "__main__":
    main()
