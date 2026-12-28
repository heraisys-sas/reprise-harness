#!/usr/bin/python
"""Module Ansible : applique ou simule une intégration Reprise managée.

Invoque plan -> apply -> verify via l'API module du bundle (jamais
d'édition directe des fichiers managés). Supporte check_mode (plan seul).
chatgpt retiré : route fermée (#226), le module n'existe plus sur dev.
"""
from ansible.module_utils.basic import AnsibleModule


def _run_integration(helpers, integration, project, harness_project, harness_profile, check_mode=False):
    import pathlib
    import sys

    if helpers not in sys.path:
        sys.path.insert(0, helpers)
    home = pathlib.Path.home()

    if integration == "claude":
        from claude_integration import apply, plan, verify

        p = plan(helpers, home, project, action="install")
        if check_mode:
            return {"apply": "planned" if p.get("changed", True) else "unchanged", "verify": "skipped", "findings": [], "changed": bool(p.get("changed", True))}
        r = apply(helpers, p)
        v = verify(helpers, home, project=project)
        return {
            "apply": r.get("status"),
            "verify": v.get("status"),
            "findings": list(v.get("findings") or []),
            "daemon": v.get("daemon", {}),
            "changed": r.get("status") == "completed" or bool(p.get("changed")),
        }

    if integration == "harness":
        from harness_integration import apply, metadata, paths, plan, verify

        dsh = home / ".dsh"
        where = paths(dsh, harness_profile)
        old = metadata(where["managed"]) or {}
        target = old.get("project") or harness_project or project
        p = plan(
            helpers, dsh, harness_profile, target,
            action="install",
            agent_role=old.get("agent_role") or "standard",
            output_resume=bool(old.get("output_resume", False)),
            output_resume_project=old.get("output_resume_project"),
            asi1_effort=bool(old.get("asi1_effort", False)),
        )
        if check_mode:
            return {"apply": "planned" if p.get("changed", True) else "unchanged", "verify": "skipped", "findings": [], "changed": bool(p.get("changed", True))}
        r = apply(helpers, p)
        v = verify(dsh, harness_profile, root=helpers, project=p["project"])
        return {
            "apply": r.get("status"),
            "verify": v.get("status"),
            "findings": list(v.get("findings") or []),
            "changed": r.get("status") == "completed" or bool(p.get("changed")),
        }

    if integration == "claude-code":
        from claude_code_integration import apply, metadata, paths, plan, verify

        _, managed = paths(home)
        old = metadata(managed) or {}
        workspace = old.get("workspace") or project
        p = plan(helpers, home, workspace, project_root=old.get("project_root") or workspace, action="install")
        if check_mode:
            return {"apply": "planned" if p.get("changed", True) else "unchanged", "verify": "skipped", "findings": [], "changed": bool(p.get("changed", True))}
        r = apply(helpers, p)
        v = verify(helpers, home, workspace=p["workspace"])
        return {
            "apply": r.get("status"),
            "verify": v.get("status"),
            "findings": list(v.get("findings") or []),
            "changed": r.get("status") == "completed" or bool(p.get("changed")),
        }

    if integration == "antigravity":
        from antigravity_integration import apply, metadata, paths, plan, verify

        # #542 : portée globale native ; le plan migre une ancienne installation.
        where = paths(home)
        old = metadata(where["managed"]) or {}
        p = plan(helpers, home, old.get("project_root") or project, action="install")
        if check_mode:
            return {"apply": "planned" if p.get("changed", True) else "unchanged", "verify": "skipped", "findings": [], "changed": bool(p.get("changed", True))}
        r = apply(helpers, p)
        v = verify(helpers, home, project_root=p["project_root"])
        return {
            "apply": r.get("status"),
            "verify": v.get("status"),
            "findings": list(v.get("findings") or []),
            "client_loaded": v.get("client_loaded", "unknown"),
            "changed": r.get("status") == "completed" or bool(p.get("changed")),
        }

    raise ValueError("Intégration inconnue : %s" % integration)


def run(helpers, integration, project, harness_project, harness_profile, check_mode=False):
    return _run_integration(helpers, integration, project, harness_project, harness_profile, check_mode=check_mode)


def main():
    module = AnsibleModule(
        argument_spec={
            "integration": {
                "type": "str", "required": True,
                "choices": ["claude", "harness", "claude-code", "antigravity"],
            },
            "helpers": {"type": "str", "required": True},
            "project": {"type": "str", "required": True},
            "harness_project": {"type": "str", "default": ""},
            "harness_profile": {"type": "str", "default": "desktop"},
        },
        supports_check_mode=True,
    )
    params = module.params
    try:
        result = run(
            params["helpers"], params["integration"], params["project"],
            params["harness_project"], params["harness_profile"],
            check_mode=module.check_mode,
        )
    except Exception as error:
        module.fail_json(msg="Échec %s : %s" % (params["integration"], error))
    changed = bool(result.pop("changed", False))
    findings = result.get("findings") or []
    verified = (result.get("verify") in ("verified", "ok") and not findings) if not module.check_mode else None
    module.exit_json(changed=changed, result=result, verified=verified)


if __name__ == "__main__":
    main()
