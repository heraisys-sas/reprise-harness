#!/usr/bin/python
"""Module Ansible : localise un bundle Reprise.app (dernier build ou SHA exact).

Retourne le chemin du bundle, le Python du runtime, le répertoire helpers
et le SHA de release dérivé du dossier builds/<sha>/.
"""
import os
import re

from ansible.module_utils.basic import AnsibleModule

_SAFE_SHA = re.compile(r'^[A-Za-z0-9._-]+$')


def find_bundle(builds_dir, pattern="Reprise.app", release_sha=""):
    if release_sha:
        if not _SAFE_SHA.fullmatch(release_sha) or release_sha in (".", ".."):
            raise ValueError("release_sha invalide : %r" % (release_sha,))
        candidate = os.path.join(builds_dir, release_sha, pattern)
        if os.path.isdir(os.path.join(candidate, "Contents")):
            return candidate
        direct = os.path.join(builds_dir, release_sha)
        if os.path.basename(direct) == pattern and os.path.isdir(os.path.join(direct, "Contents")):
            return direct
        return None
    matches = []
    for root, dirs, _ in os.walk(builds_dir):
        if os.path.basename(root) == pattern and os.path.isdir(
            os.path.join(root, "Contents")
        ):
            matches.append(root)
            dirs[:] = []
    if not matches:
        return None
    return max(matches, key=os.path.getmtime)


def find_newest(builds_dir, pattern):
    return find_bundle(builds_dir, pattern)


def main():
    module = AnsibleModule(
        argument_spec={
            "builds_dir": {"type": "str", "required": True},
            "pattern": {"type": "str", "default": "Reprise.app"},
            "release_sha": {"type": "str", "default": ""},
        },
        supports_check_mode=True,
    )
    release_sha = (module.params["release_sha"] or "").strip()
    try:
        app = find_bundle(module.params["builds_dir"], module.params["pattern"], release_sha)
    except ValueError as error:
        module.fail_json(msg=str(error))
    if app is None:
        detail = " (sha=%s)" % release_sha if release_sha else ""
        module.fail_json(msg="Aucun bundle %s%s sous %s" % (module.params["pattern"], detail, module.params["builds_dir"]))
    helpers = app + "/Contents/Resources/helpers"
    runtime_python = app + "/Contents/Resources/runtime/bin/python3"
    if not os.path.isdir(helpers):
        module.fail_json(msg="Helpers introuvables dans %s" % app)
    # builds/<sha>/Reprise.app -> SHA = nom du dossier parent
    resolved_sha = os.path.basename(os.path.dirname(app))
    module.exit_json(
        changed=False,
        app_path=app,
        helpers=helpers,
        runtime_python=runtime_python,
        release_sha=resolved_sha,
    )


if __name__ == "__main__":
    main()
