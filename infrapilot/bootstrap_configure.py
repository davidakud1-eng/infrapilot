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
from infrapilot.jenkins import RejectRedirects, get, jenkins_settings, read_token_file
from infrapilot.preview_job import PreviewJob, preview_job_vault_variables, read_preview_job, stage_preview_job

from infrapilot.terraform_handoff import stage_mapped_inventory


def check_jenkins_ready(settings=None, *, expected_owner=None):
    _, job_url, auth = settings or jenkins_settings()
    tree = "buildable,property[parameterDefinitions[name]]"
    query = urlencode({"tree": f"description,{tree}" if expected_owner else tree})
    metadata = json.loads(get(build_opener(RejectRedirects()), f"{job_url}/api/json?{query}", auth))
    if not isinstance(metadata, dict) or metadata.get("buildable") is not True:
        raise ValueError("The configured Jenkins job is not ready to build.")
    if expected_owner and metadata.get("description") != expected_owner:
        raise ValueError("The Jenkins job is not owned by this InfraPilot preview configuration.")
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


MANAGED_HOST_PREFLIGHT = Path(__file__).with_name("onboarding_templates") / "managed_hosts_preflight.yml"
TOKEN_TEMPLATE = "roles/jenkins/templates/infrapilot-token.groovy.j2"


def supports_generated_token(checkout: Path) -> bool:
    return (checkout / TOKEN_TEMPLATE).is_file()


def run_playbook(
    terraform_output: Path, ansible_repo: Path, *,
    execute: bool = False, require_eks: bool = False, inventory: str = "dev",
    ssh_key_file: Path | None = None, vault_password_file: Path | None = None,
    playbook: str = BOOTSTRAP_PLAYBOOK, preview_job: PreviewJob | None = None,
    token_output_file: Path | None = None, separate_eks_arn: str | None = None,
    inventory_host_addresses: dict[str, str] | None = None,
    check_managed_hosts: bool = False,
    managed_jenkins_addresses: dict[str, str] | None = None,
):
    vault_password_file = vault_password_file or runner_password_file()
    if managed_jenkins_addresses is not None:
        extra_vars = {**managed_jenkins_addresses, "infrapilot_managed_jenkins_only": True}
    else:
        extra_vars = json.loads(render_inventory_vars(terraform_output, require_eks=require_eks))
    if separate_eks_arn:
        extra_vars["infrapilot_selected_eks"] = {
            "arn": separate_eks_arn, "cluster_name": extra_vars["aws_lbc_cluster_name"],
            "region": extra_vars["aws_lbc_region"],
        }
        # Existing infrastructure playbooks may use the current kubeconfig context for
        # Helm. Leave their cluster add-ons disabled for this separately managed target.
        extra_vars["eks_runtime_enabled"] = False
    if preview_job is not None:
        extra_vars.update(preview_job.ansible_variables)
    checkout = ansible_checkout(ansible_repo, playbook)
    if token_output_file is not None and not supports_generated_token(checkout):
        raise ValueError("The selected Ansible template does not generate an InfraPilot Jenkins token.")
    if inventory not in {"dev", "prod"}:
        raise ValueError("Choose the dev or prod Ansible inventory.")
    inventory_path = f"inventory/hosts-{inventory}.yml"
    if not (checkout / inventory_path).is_file():
        raise ValueError(f"The dp-ansible checkout is missing {inventory_path}.")
    if execute and inventory == "prod":
        verify_platform_ops_address(extra_vars["platform_ops_private_ip"])
    if ssh_key_file is not None:
        extra_vars["ansible_ssh_private_key_file"] = str(ssh_key_file.resolve(strict=True))
    if token_output_file is not None:
        if not execute:
            raise ValueError("A Jenkins token can only be exported from an executing playbook.")
        token_output_file = token_output_file.absolute()
        token_output_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    with ExitStack() as secrets:
        if inventory_host_addresses:
            checkout = secrets.enter_context(stage_mapped_inventory(checkout, inventory_host_addresses, inventory_path))
        temp = secrets.enter_context(TemporaryDirectory(prefix="infrapilot-ansible-"))
        if token_output_file is not None:
            # Fetch into a fresh private directory on the same filesystem for an atomic handoff.
            token_temp = secrets.enter_context(TemporaryDirectory(
                prefix=".infrapilot-jenkins-", dir=token_output_file.parent,
            ))
            staged_token = Path(token_temp) / "jenkins-api-token"
            extra_vars["infrapilot_token_destination"] = str(staged_token)
        variables = Path(temp) / "bootstrap-vars.json"
        variables.write_text(json.dumps(extra_vars), encoding="utf-8")
        command = ["ansible-playbook", "-i", inventory_path]
        options = ["--extra-vars", f"@{variables}"]
        if not execute:
            options.append("--list-hosts")
        if vault_password_file is not None:
            options.extend(["--vault-password-file", str(vault_password_file.resolve(strict=True))])
        env = {**os.environ, "ANSIBLE_CONFIG": str(checkout / "ansible.cfg"), "ANSIBLE_HOST_KEY_CHECKING": "True"}
        if execute and check_managed_hosts:
            try:
                subprocess.run([*command, str(MANAGED_HOST_PREFLIGHT), *options], cwd=checkout, check=True, env=env)
            except subprocess.CalledProcessError as error:
                raise ValueError(
                    "Host compatibility check failed. See the Ansible host and task above. "
                    "After correcting host compatibility or access, retry bootstrap-apply with the saved plan approval."
                ) from error
        subprocess.run([*command, playbook, *options], cwd=checkout, check=True, env=env)
        if token_output_file is not None:
            read_token_file(staged_token)
            staged_token.replace(token_output_file)
    return token_output_file


def configure_from_output(
    terraform_output: Path, ansible_repo: Path, *,
    execute: bool = False, require_eks: bool = False, inventory: str = "dev",
    ssh_key_file: Path | None = None, vault_password_file: Path | None = None,
    playbook: str = BOOTSTRAP_PLAYBOOK, project_config: Path | None = None,
    token_output_file: Path | None = None,
):
    preview_job = read_preview_job(project_config)
    vault = project_vault_config(project_config)
    with ExitStack() as working:
        checkout = ansible_checkout(ansible_repo, playbook)
        generated = supports_generated_token(checkout)
        if execute and generated and token_output_file is None:
            raise ValueError("Specify --jenkins-token-file for this generated Jenkins setup.")
        job = preview_job.name if preview_job else None
        settings = jenkins_settings(job, require_auth=not generated) if execute else None
        if preview_job is not None:
            checkout = working.enter_context(stage_preview_job(checkout, preview_job))
            source_variables = preview_job_vault_variables(checkout, preview_job)
            if source_variables:
                vault["vault_variables"] = sorted(set(vault.get("vault_variables", ())) | set(source_variables))
        if vault:
            vault_password_file = vault_password_file or runner_password_file(required=True)
        checkout = working.enter_context(stage_bootstrap_vault(checkout, vault_password_file, **vault))
        exported_token = run_playbook(
            terraform_output, checkout, execute=execute, require_eks=require_eks, inventory=inventory,
            ssh_key_file=ssh_key_file, vault_password_file=vault_password_file, playbook=playbook,
            token_output_file=token_output_file,
            **({"preview_job": preview_job} if preview_job else {}),
        )

    if execute:
        if exported_token is not None:
            settings = (jenkins_settings(preview_job.name, token_file=exported_token) if preview_job
                        else jenkins_settings(token_file=exported_token))
        try:
            ownership = {"expected_owner": preview_job.ansible_variables["infrapilot_job_owner"]} if generated and preview_job else {}
            return check_jenkins_ready(settings, **ownership)
        except (ValueError, OSError) as error:
            raise ValueError(
                f"Ansible completed, but Jenkins readiness failed. {error} "
                "Use bootstrap-check-jenkins to check again after correcting the job or endpoint."
            ) from error
    return None
