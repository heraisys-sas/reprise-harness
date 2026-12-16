#!/usr/bin/env python3
"""Module Ansible : preuve du release chargé par le daemon Quick Apply.

Identifie le PID (pgrep) puis lit le binaire Python via lsof — preuve
par lsof, pas par existence de fichier. Depuis #564 le daemon est l'enfant
de Reprise.app (`reprise service-run quick-apply`) : son père est rapporté.
"""
from ansible.module_utils.basic import AnsibleModule


def main():
    module = AnsibleModule(argument_spec={})
    import subprocess

    pgrep = subprocess.run(
        ["pgrep", "-f", "service-run quick-apply|claude_desktop_quick"],
        capture_output=True, text=True,
    )
    pids = pgrep.stdout.split()
    if not pids:
        module.fail_json(msg="Daemon Quick Apply absent (pgrep sans résultat)")

    lsof = subprocess.run(
        ["lsof", "-p", pids[0]], capture_output=True, text=True
    )
    binary = next(
        (line.split()[-1] for line in lsof.stdout.splitlines()
         if "bin/python3" in line),
        "",
    )
    ppid = subprocess.run(["ps", "-o", "ppid=", "-p", pids[0]], capture_output=True, text=True).stdout.strip()
    parent = subprocess.run(["ps", "-o", "comm=", "-p", ppid], capture_output=True, text=True).stdout.strip() if ppid.isdigit() else ""
    module.exit_json(changed=False, pid=int(pids[0]), binary=binary,
                     ppid=int(ppid) if ppid.isdigit() else None, parent=parent,
                     parent_is_reprise=parent.endswith("/Reprise"))


if __name__ == "__main__":
    main()
