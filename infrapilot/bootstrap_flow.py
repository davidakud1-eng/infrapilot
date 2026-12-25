"""Run the reviewed Terraform plan, then configure the platform and check Jenkins."""

import hashlib
import json
import os
import re
import shutil
import subprocess
from contextlib import ExitStack, contextmanager
from pathlib import Path

from infrapilot.ansible_sources import BOOTSTRAP_PLAYBOOK, ansible_checkout
from infrapilot.bootstrap_configure import check_jenkins_ready, run_playbook
from infrapilot.bootstrap_inventory import render_inventory_vars
from infrapilot.bootstrap_vault import (
    VAULT_EXAMPLE_PATH, inventory_vault, project_vault_config, runner_password_file,
    stage_bootstrap_vault, verify_bootstrap_vault,
)
from infrapilot.jenkins import jenkins_settings
from infrapilot.preview_job import (
    PreviewJob, preview_job_vault_variables, read_preview_job, stage_preview_job, verify_preview_checkout,
)


@contextmanager
def bootstrap_lock(directory):
    if os.name != "posix":
        raise ValueError("Run bootstrap from Linux or WSL.")
    import fcntl

    with (directory / ".bootstrap.lock").open("a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("Another process is working on this bootstrap run.") from error
        yield


def save_progress(directory, state, stage, **values):
    state.update(values, stage=stage)
    temporary = directory / "bootstrap.json.tmp"
    temporary.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    temporary.replace(directory / "bootstrap.json")


def plan_digest(plan):
    with plan.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def terraform(directory, state, *arguments, capture=False):
    stage = arguments[0]
    env = {
        key: value for key, value in os.environ.items()
        if key != "TF_CLI_ARGS" and not key.startswith("TF_CLI_ARGS_")
    }
    env.update(TF_DATA_DIR=str(directory / "terraform-data"), TF_WORKSPACE=state["workspace"])
    try:
        result = subprocess.run(
            ["terraform", *arguments], cwd=state["terraform_repo"], env=env, check=True,
            stdout=subprocess.PIPE if capture else None,
        )
    except subprocess.CalledProcessError as error:
        raise ValueError(f"Terraform {stage} stopped with exit code {error.returncode}.") from error
    return result.stdout


def create_plan(terraform_repo, ansible_repo, run_dir, *, workspace, backend_config, enable_eks,
                playbook=BOOTSTRAP_PLAYBOOK, project_config=None):
    if os.name != "posix":
        raise ValueError("Run bootstrap from Linux or WSL.")
    terraform_repo = terraform_repo.resolve()
    if not (terraform_repo / "outputs.tf").is_file():
        raise ValueError("Select the dp-platform-infra checkout containing outputs.tf.")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", workspace):
        raise ValueError("Provide a valid Terraform workspace name.")
    init_args = ["init", "-input=false", "-lockfile=readonly"]
    if backend_config:
        init_args.append(f"-backend-config={backend_config.resolve(strict=True)}")

    checkout = ansible_checkout(ansible_repo, playbook)
    preview_job = read_preview_job(project_config)
    if preview_job is not None:
        verify_preview_checkout(checkout, preview_job)

    vault = project_vault_config(project_config)
    source_variables = preview_job_vault_variables(checkout, preview_job)
    if source_variables:
        vault["vault_variables"] = sorted(set(vault.get("vault_variables", ())) | set(source_variables))
    state = {
        "terraform_repo": str(terraform_repo),
        "ansible_repo": str(checkout),
        "ansible_playbook": playbook,
        "workspace": workspace, "enable_eks": enable_eks,
        **vault,
        **({"preview_job": preview_job.model_dump()} if preview_job else {}),
    }
    directory = run_dir.resolve()
    directory.mkdir(mode=0o700, exist_ok=False)
    with bootstrap_lock(directory):
        save_progress(directory, state, "planning")
        plan = directory / "platform.tfplan"
        terraform(directory, state, *init_args)
        terraform(
            directory, state, "plan", "-input=false", "-lock-timeout=30s", f"-out={plan}",
            f"-var=enable_eks_runtime={str(enable_eks).lower()}",
        )
        save_progress(directory, state, "planned", plan_sha256=plan_digest(plan))
    return state


def apply_plan(run_dir, approved_sha256, *, ssh_key_file=None, vault_password_file=None):
    directory = run_dir.resolve(strict=True)
    with bootstrap_lock(directory), ExitStack() as temporary:
        state = json.loads((directory / "bootstrap.json").read_text(encoding="utf-8"))
        stage = state["stage"]
        if stage == "applying":
            raise ValueError("Terraform apply started without a completion record. Review Terraform state before proceeding.")
        if stage not in {"planned", "terraform_applied", "ansible_configured", "ready"}:
            raise ValueError(f"This bootstrap cannot continue from stage {stage}.")
        plan = directory / "platform.tfplan"
        if approved_sha256 != state["plan_sha256"] or approved_sha256 != plan_digest(plan):
            raise ValueError("The approved SHA-256 does not match the saved Terraform plan.")
        if stage == "ready":
            return state

        playbook = state.get("ansible_playbook", BOOTSTRAP_PLAYBOOK)
        checkout = ansible_checkout(Path(state["ansible_repo"]), playbook)
        preview_job = PreviewJob.model_validate(state["preview_job"]) if "preview_job" in state else None
        settings = jenkins_settings(preview_job.name) if preview_job else jenkins_settings()
        job_url = settings[1]
        if state.get("jenkins_job", job_url) != job_url:
            raise ValueError("The configured Jenkins job has changed since this bootstrap started.")
        if stage in {"planned", "terraform_applied"}:
            configured_vault = any(state.get(key) for key in ("vault_file", "github_vault", "vault_variables"))
            vault_password_file = vault_password_file or runner_password_file(required=configured_vault)
            if shutil.which("ansible-playbook") is None:
                raise ValueError("Install ansible-playbook on the bootstrap runner.")
            for path in (ssh_key_file, vault_password_file):
                if path is not None and not path.is_file():
                    raise ValueError(f"Required configuration file is missing: {path}")
            if preview_job:
                checkout = temporary.enter_context(stage_preview_job(checkout, preview_job))
            if configured_vault:
                checkout = temporary.enter_context(stage_bootstrap_vault(
                    checkout, vault_password_file, vault_file=state.get("vault_file"),
                    github_vault=state.get("github_vault"), vault_variables=state.get("vault_variables", ()),
                ))
            elif inventory_vault(checkout) is not None or (checkout / VAULT_EXAMPLE_PATH).is_file():
                verify_bootstrap_vault(checkout, vault_password_file)

        if stage == "planned":
            save_progress(directory, state, "applying", jenkins_job=job_url)
            terraform(directory, state, "apply", "-input=false", "-lock-timeout=30s", str(plan))
            save_progress(directory, state, "terraform_applied")

        if state["stage"] == "terraform_applied":
            output = directory / "terraform-output.json"
            temporary = output.with_suffix(".tmp")
            temporary.write_bytes(terraform(
                directory, state, "output", "-json", "infrapilot_bootstrap", capture=True,
            ))
            render_inventory_vars(temporary, require_eks=state["enable_eks"])
            temporary.replace(output)
            run_playbook(
                output, checkout, execute=True, require_eks=state["enable_eks"],
                ssh_key_file=ssh_key_file, vault_password_file=vault_password_file, playbook=playbook,
                **({"preview_job": preview_job} if preview_job else {}),
            )
            save_progress(directory, state, "ansible_configured")

        check_jenkins_ready(settings)
        save_progress(directory, state, "ready")
        return state
