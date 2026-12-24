"""Run the DP configuration playbook with the current Terraform addresses."""

import json
import os
import subprocess
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from urllib.request import build_opener

from infrapilot.ansible_sources import BOOTSTRAP_PLAYBOOK, ansible_checkout
from infrapilot.bootstrap_inventory import render_inventory_vars
from infrapilot.bootstrap_vault import project_vault_config, runner_password_file, stage_bootstrap_vault
from infrapilot.jenkins import RejectRedirects, get, jenkins_settings
from infrapilot.preview_job import PreviewJob, preview_job_vault_variables, read_preview_job, stage_preview_job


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


def verify_platform_ops_address(expected: str):
    try:
        result = subprocess.run(
            ["ip", "-j", "-4", "address", "show"], capture_output=True, text=True, check=True,
        )
        addresses = {
            address.get("local")
            for interface in json.loads(result.stdout)
            for address in interface.get("addr_info", [])
        }
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise ValueError("Could not check this runner's private IPv4 addresses with iproute2.") from error
    if expected not in addresses:
        raise ValueError("Run the production playbook on the Platform Ops host from the Terraform output.")


def run_playbook(
    terraform_output: Path, ansible_repo: Path, *,
    execute: bool = False, require_eks: bool = False, inventory: str = "dev",
    ssh_key_file: Path | None = None, vault_password_file: Path | None = None,
    playbook: str = BOOTSTRAP_PLAYBOOK, preview_job: PreviewJob | None = None,
):
    vault_password_file = vault_password_file or runner_password_file()
    extra_vars = json.loads(render_inventory_vars(terraform_output, require_eks=require_eks))
    if preview_job is not None:
        extra_vars.update(preview_job.ansible_variables)
    checkout = ansible_checkout(ansible_repo, playbook)
    if inventory not in {"dev", "prod"}:
        raise ValueError("Choose the dev or prod Ansible inventory.")
    inventory_path = f"inventory/hosts-{inventory}.yml"
    if not (checkout / inventory_path).is_file():
        raise ValueError(f"The dp-ansible checkout is missing {inventory_path}.")
    if execute and inventory == "prod":
        verify_platform_ops_address(extra_vars["platform_ops_private_ip"])
    if ssh_key_file is not None:
        extra_vars["ansible_ssh_private_key_file"] = str(ssh_key_file.resolve(strict=True))

    with TemporaryDirectory(prefix="infrapilot-ansible-") as temp:
        variables = Path(temp) / "bootstrap-vars.json"
        variables.write_text(json.dumps(extra_vars), encoding="utf-8")
        args = [
            "ansible-playbook", "-i", inventory_path, playbook,
            "--extra-vars", f"@{variables}",
        ]
        if not execute:
            args.append("--list-hosts")
        if vault_password_file is not None:
            args.extend(["--vault-password-file", str(vault_password_file.resolve(strict=True))])
        subprocess.run(
            args, cwd=checkout, check=True,
            env={**os.environ, "ANSIBLE_CONFIG": str(checkout / "ansible.cfg"), "ANSIBLE_HOST_KEY_CHECKING": "True"},
        )


def configure_from_output(
    terraform_output: Path, ansible_repo: Path, *,
    execute: bool = False, require_eks: bool = False, inventory: str = "dev",
    ssh_key_file: Path | None = None, vault_password_file: Path | None = None,
    playbook: str = BOOTSTRAP_PLAYBOOK, project_config: Path | None = None,
):
    preview_job = read_preview_job(project_config)
    settings = (jenkins_settings(preview_job.name) if preview_job else jenkins_settings()) if execute else None
    vault = project_vault_config(project_config)
    with ExitStack() as working:
        checkout = ansible_checkout(ansible_repo, playbook)
        if preview_job is not None:
            checkout = working.enter_context(stage_preview_job(checkout, preview_job))
            source_variables = preview_job_vault_variables(checkout, preview_job)
            if source_variables:
                vault["vault_variables"] = sorted(set(vault.get("vault_variables", ())) | set(source_variables))
        if vault:
            vault_password_file = vault_password_file or runner_password_file(required=True)
        checkout = working.enter_context(stage_bootstrap_vault(checkout, vault_password_file, **vault))
        run_playbook(
            terraform_output, checkout, execute=execute, require_eks=require_eks, inventory=inventory,
            ssh_key_file=ssh_key_file, vault_password_file=vault_password_file, playbook=playbook,
            **({"preview_job": preview_job} if preview_job else {}),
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
