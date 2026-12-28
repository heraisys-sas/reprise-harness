#!/usr/bin/python
"""Module Ansible : preuve du release chargé par le daemon Quick Apply.

Identifie le PID (/usr/bin/pgrep) puis lit le binaire Python via /usr/sbin/lsof —
preuve par lsof, pas par existence de fichier. Depuis #564 le daemon est l'enfant
de Reprise.app (`reprise service-run quick-apply`) : son père est rapporté.
"""
from ansible.module_utils.basic import AnsibleModule


def _run(cmd, timeout=20):
    import subprocess
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        return type("Result", (), {"returncode": 1, "stdout": "", "stderr": str(error)})()


def main():
    module = AnsibleModule(argument_spec={}, supports_check_mode=True)

    pgrep = _run(["/usr/bin/pgrep", "-f", "service-run quick-apply|claude_desktop_quick"])
    pids = pgrep.stdout.split()
    if not pids:
        module.fail_json(msg="Daemon Quick Apply absent (pgrep sans résultat)")

    pid = pids[0]
    lsof = _run(["/usr/sbin/lsof", "-p", pid], timeout=30)
    binary = next(
        (line.split()[-1] for line in lsof.stdout.splitlines()
         if "bin/python3" in line),
        "",
    )
    ppid = _run(["/bin/ps", "-o", "ppid=", "-p", pid]).stdout.strip()
    parent = _run(["/bin/ps", "-o", "comm=", "-p", ppid]).stdout.strip() if ppid.isdigit() else ""
    module.exit_json(
        changed=False,
        pid=int(pid),
        binary=binary,
        ppid=int(ppid) if ppid.isdigit() else None,
        parent=parent,
        parent_is_reprise=parent.endswith("/Reprise"),
    )


if __name__ == "__main__":
    main()
