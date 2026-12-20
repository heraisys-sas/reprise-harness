#!/usr/bin/env python3
"""Module Ansible : applique une intégration Reprise managée.

Invoque plan -> apply -> verify via l'API module du bundle (jamais
d'édition directe des fichiers managés). Un module par intégration,
bouclé depuis les tasks. chatgpt retiré : route fermée (#226), le module
côté bundle n'existe plus sur dev.
"""
from ansible.module_utils.basic import AnsibleModule


def run(helpers, integration, project, harness_project, harness_profile):
    import json
    import pathlib
    import sys

    sys.path.insert(0, helpers)
    home = pathlib.Path.home()

    if integration == "claude":
        from claude_integration import plan, apply, verify

        p = plan(helpers, home, project, action="install")
        r = apply(helpers, p)
        v = verify(helpers, home, project=project)
        return {
            "apply": r.get("status"),
            "verify": v["status"],
            "daemon": v.get("daemon", {}),
        }

    if integration == "harness":
        from harness_integration import plan, apply, verify, metadata, paths

        dsh = home / ".dsh"
        where = paths(dsh, harness_profile)
        old = metadata(where["managed"]) or {}
        p = plan(
            helpers, dsh, harness_profile, old.get("project") or harness_project,
            action="install",
            agent_role=old.get("agent_role") or "standard",
            output_resume=bool(old.get("output_resume", False)),
            output_resume_project=old.get("output_resume_project"),
            asi1_effort=bool(old.get("asi1_effort", False)),
        )
        r = apply(helpers, p)
        v = verify(dsh, harness_profile, root=helpers, project=p["project"])
        return {"apply": r.get("status"), "verify": v["status"]}

    if integration == "claude-code":
        from claude_code_integration import plan, apply, verify, metadata, paths

        where = paths(home)
        old = metadata(where["managed"]) or {}
        p = plan(helpers, home, old.get("project_root") or project, action="install")
        r = apply(helpers, p)
        v = verify(helpers, home, project_root=p["project_root"])
        return {"apply": r.get("status"), "verify": v["status"]}

    if integration == "antigravity":
        from antigravity_integration import plan, apply, verify, metadata, paths

        # #542 : portée globale native ; le plan migre une ancienne installation.
        where = paths(home)
        old = metadata(where["managed"]) or {}
        p = plan(helpers, home, old.get("project_root") or project, action="install")
        r = apply(helpers, p)
        v = verify(helpers, home, project_root=p["project_root"])
        return {
            "apply": r.get("status"),
            "verify": v["status"],
            "client_loaded": v.get("client_loaded", "unknown"),
        }

    raise ValueError("Intégration inconnue : %s" % integration)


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
        }
    )
    params = module.params
    try:
        result = run(
            params["helpers"], params["integration"], params["project"],
            params["harness_project"], params["harness_profile"],
        )
    except Exception as error:
        module.fail_json(msg="Échec %s : %s" % (params["integration"], error))
    verified = result.get("verify") in ("verified", "ok")
    module.exit_json(
        changed=result.get("apply") == "completed",
        result=result,
        verified=verified,
    )


if __name__ == "__main__":
    main()
