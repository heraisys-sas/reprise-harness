#!/usr/bin/python
"""Module Ansible : sonde de vérification des intégrations Reprise.

Appelle uniquement verify() via l'API module du bundle (lecture seule,
supports_check_mode=True). Rapporte `statuses` et `findings`, et échoue si
une intégration requise n'est pas propre ou si une intégration présente remonte
une erreur / des constats bloquants.
"""
from ansible.module_utils.basic import AnsibleModule


def probe(helpers, home, project, harness_project, harness_profile):
    import sys

    if helpers not in sys.path:
        sys.path.insert(0, helpers)
    statuses = {}
    findings = {}

    def record(name, fn):
        try:
            verdict = fn()
            statuses[name] = verdict.get("status", "unknown")
            items = list(verdict.get("findings") or [])
            if items:
                findings[name] = items
        except Exception as error:
            statuses[name] = "error: %s" % error

    def check_claude():
        from claude_integration import verify
        return verify(helpers, home, project=project)

    def check_harness():
        from harness_integration import verify
        return verify(home / ".dsh", harness_profile, root=helpers, project=harness_project or project)

    def check_claude_code():
        from claude_code_integration import metadata, paths, verify
        _, managed = paths(home)
        old = metadata(managed) or {}
        return verify(helpers, home, workspace=old.get("workspace") or project)

    def check_antigravity():
        from antigravity_integration import metadata, paths, verify
        where = paths(home)
        old = metadata(where["managed"]) or {}
        return verify(helpers, home, project_root=old.get("project_root") or project)

    # chatgpt retiré : route fermée (#226), module absent du bundle sur dev.
    record("claude", check_claude)
    record("harness", check_harness)
    record("claude-code", check_claude_code)
    record("antigravity", check_antigravity)

    required = ("claude", "harness")
    bad = [
        name for name, status in statuses.items()
        if (status != "verified" if name in required else status not in ("verified", "absent"))
        or bool(findings.get(name))
    ]
    return statuses, findings, bad


def main():
    import pathlib

    module = AnsibleModule(
        argument_spec={
            "helpers": {"type": "str", "required": True},
            "project": {"type": "str", "required": True},
            "harness_project": {"type": "str", "default": ""},
            "harness_profile": {"type": "str", "default": "desktop"},
        },
        supports_check_mode=True,
    )
    params = module.params
    statuses, findings, bad = probe(
        params["helpers"], pathlib.Path.home(), params["project"],
        params["harness_project"], params["harness_profile"],
    )
    module.exit_json(
        changed=False,
        statuses=statuses,
        findings=findings,
        failed=bool(bad),
        msg=("Intégrations non vérifiées : %s" % ", ".join(bad)) if bad else "Intégrations vérifiées",
    )


if __name__ == "__main__":
    main()
