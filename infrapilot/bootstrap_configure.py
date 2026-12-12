"""Run the DP configuration playbook with the current Terraform addresses."""

import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from urllib.request import build_opener

from infrapilot.bootstrap_inventory import render_inventory_vars
from infrapilot.jenkins import RejectRedirects, get, jenkins_settings


def check_jenkins_ready(settings=None):
    _, job_url, auth = settings or jenkins_settings()
    query = urlencode({"tree": "buildable,property[parameterDefinitions[name]]"})
    metadata = json.loads(get(build_opener(RejectRedirects()), f"{job_url}/api/json?{query}", auth))
    if not isinstance(metadata, dict) or metadata.get("buildable") is not True:
        raise ValueError("The configured Jenkins job is not ready to build.")
    parameters = {
        definition.get("name")
        for prop in (metadata.get("property") or [])
        if isinstance(prop, dict)
        for definition in (prop.get("parameterDefinitions") or [])
        if isinstance(definition, dict)
    }
    missing = {"GIT_COMMIT", "INFRAPILOT_RUN_ID"} - parameters
    if missing:
        raise ValueError(f"The Jenkins job does not declare {', '.join(sorted(missing))}.")
    return job_url


def configure_from_output(
    terraform_output: Path, ansible_repo: Path, *,
    execute: bool = False, require_eks: bool = False,
    ssh_key_file: Path | None = None, vault_password_file: Path | None = None,
):
    extra_vars = json.loads(render_inventory_vars(terraform_output, require_eks=require_eks))
    checkout = ansible_repo.resolve()
    inventory = "inventory/hosts-dev.yml"
    playbook = "playbooks/site.yml"
    for path in ("ansible.cfg", inventory, playbook):
        if not (checkout / path).is_file():
            raise ValueError(f"The dp-ansible checkout is missing {path}.")
    if ssh_key_file is not None:
        extra_vars["ansible_ssh_private_key_file"] = str(ssh_key_file.resolve(strict=True))

    # Validate controller and job configuration before running a mutating play.
    settings = jenkins_settings() if execute else None
    with TemporaryDirectory(prefix="infrapilot-ansible-") as temp:
        variables = Path(temp) / "bootstrap-vars.json"
        variables.write_text(json.dumps(extra_vars), encoding="utf-8")
        args = ["ansible-playbook", "-i", inventory, playbook, "--extra-vars", f"@{variables}"]
        if not execute:
            args.append("--list-hosts")
        if vault_password_file is not None:
            args.extend(["--vault-password-file", str(vault_password_file.resolve(strict=True))])
        subprocess.run(
            args, cwd=checkout, check=True,
            env={**os.environ, "ANSIBLE_CONFIG": str(checkout / "ansible.cfg"), "ANSIBLE_HOST_KEY_CHECKING": "True"},
        )

    if execute:
        try:
            return check_jenkins_ready(settings)
        except (ValueError, OSError) as error:
            raise ValueError(
                f"Ansible completed, but Jenkins readiness failed. {error} "
                "Use bootstrap-check-jenkins to check again after correcting the job or endpoint."
            ) from error
    return None
