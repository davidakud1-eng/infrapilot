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
from infrapilot.bootstrap_configure import check_jenkins_ready, run_playbook, supports_generated_token
from infrapilot.bootstrap_inventory import render_inventory_vars
from infrapilot.bootstrap_vault import (
    VAULT_EXAMPLE_PATH, VAULT_PATH, inventory_vault, project_vault_config, runner_password_file,
    stage_bootstrap_vault, verify_bootstrap_vault,
)
from infrapilot.jenkins import jenkins_settings
from infrapilot.existing_pair import (
    MANAGED_CHECKOUT, MANAGED_VAULT_VARIABLES, ExistingPair, checkout_root, run_pair_playbook, verify_pair_ansible,
)
from infrapilot.provisioning_progress import track_provisioning
from infrapilot.preview_job import (
    PreviewJob, preview_job_vault_variables, read_preview_job, stage_preview_job, verify_preview_checkout,
)

from infrapilot.separate_eks import (
    AppliedEKS, AttachedEKS, SeparateEKS, base_plan_mode, configure_managed_addons, load_eks_selection,
    stage_cluster_root, verify_preservation_plan, verify_selected_root,
)
from infrapilot.terraform_handoff import (
    DEFAULT_INVENTORY, HandoffMapping, check_output_paths, mapped_inventory, read_handoff, read_inventory,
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


def terraform(directory, state, *arguments, capture=False, separate_eks=False):
    stage = arguments[0]
    env = {
        key: value for key, value in os.environ.items()
        if key != "TF_CLI_ARGS" and not key.startswith("TF_CLI_ARGS_")
    }
    data_dir = "eks-terraform-data" if separate_eks else "terraform-data"
    workspace = "default" if separate_eks else state["workspace"]
    root = directory / "separate-eks" if separate_eks else state["terraform_repo"]
    env.update(TF_DATA_DIR=str(directory / data_dir), TF_WORKSPACE=workspace)
    try:
        result = subprocess.run(
            ["terraform", *arguments], cwd=root, env=env, check=True,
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
    manifest = json.loads(project_config.read_text(encoding="utf-8")) if project_config else {}
    pair = ExistingPair.model_validate(manifest["existing_pair"]) if "existing_pair" in manifest else None
    mapping = read_handoff(project_config)
    sources = manifest.get("platform_sources", {})
    check_managed_hosts = (
        sources.get("terraform", {}).get("mode") == "existing"
        and sources.get("ansible", {}).get("mode") == "generate"
    )
    if mapping is None and pair is None and not (terraform_repo / "outputs.tf").is_file():
        raise ValueError("Select the dp-platform-infra checkout containing outputs.tf.")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", workspace):
        raise ValueError("Provide a valid Terraform workspace name.")
    selected = load_eks_selection(project_config)
    if selected:
        if not enable_eks:
            raise ValueError("Pass --enable-eks when using the selected EKS target from Project Setup.")
        selection, source = selected
        if source and mapping is None and pair is None and not check_managed_hosts:
            verify_selected_root(terraform_repo, source)
    init_args = ["init", "-input=false", "-lockfile=readonly"]
    if backend_config:
        init_args.append(f"-backend-config={backend_config.resolve(strict=True)}")

    if pair:
        sources = manifest["platform_sources"]
        checkout_root(terraform_repo, sources["terraform"], component="Terraform")
        checkout = ansible_repo.resolve()
        root = checkout_root(checkout, sources["ansible"], component="Ansible")
        if playbook != sources["ansible"].get("playbook", BOOTSTRAP_PLAYBOOK):
            raise ValueError("Use the Ansible playbook selected in project.json.")
        verify_pair_ansible(checkout, playbook, pair, root=root, commit=sources["ansible"]["commit"])
        pair.paths(require_eks=enable_eks and not selected)
        if pair.inventory_hosts:
            mapped_inventory(read_inventory(checkout, pair.inventory),
                             dict.fromkeys(pair.inventory_hosts, "192.0.2.1"))
        if not (terraform_repo / ".terraform.lock.hcl").is_file():
            init_args.remove("-lockfile=readonly")
    else:
        checkout = ansible_checkout(ansible_repo, playbook)
    if mapping or check_managed_hosts:
        from infrapilot.onboarding import ExistingSource

        source = ExistingSource.model_validate({
            key: sources["terraform"].get(key) for key in ("repository", "commit", "directory")
        })
        verify_selected_root(terraform_repo, source)
    if mapping:
        mapping.paths(require_eks=enable_eks and not selected)
        if mapping.inventory_hosts:
            mapped_inventory(read_inventory(checkout, DEFAULT_INVENTORY),
                             dict.fromkeys(mapping.inventory_hosts, "192.0.2.1"))
    managed = pair.managed_jenkins if pair else None
    preview_job = read_preview_job(project_config) if not pair or managed else None
    if managed:
        managed_checkout = ansible_checkout(project_config.resolve().parent / MANAGED_CHECKOUT)
        if preview_job is None or not supports_generated_token(managed_checkout):
            raise ValueError("Use the generated managed Jenkins checkout and preview job from the bundle.")
        verify_preview_checkout(managed_checkout, preview_job)
    elif preview_job is not None:
        verify_preview_checkout(checkout, preview_job)

    vault = {} if pair else project_vault_config(project_config)
    source_variables = preview_job_vault_variables(checkout, preview_job)
    if source_variables:
        vault["vault_variables"] = sorted(set(vault.get("vault_variables", ())) | set(source_variables))
    state = {
        "terraform_repo": str(terraform_repo),
        "ansible_repo": str(checkout),
        "ansible_playbook": playbook,
        "workspace": workspace, "enable_eks": enable_eks,
        **({"existing_pair": pair.model_dump(), "platform_sources": sources} if pair else {}),
        **({"check_managed_hosts": True} if check_managed_hosts else {}),
        **({"managed_checkout": str(managed_checkout)} if managed else {}),
        **({"terraform_handoff": mapping.model_dump()} if mapping else {}),
        **vault,
        **({"preview_job": preview_job.model_dump()} if preview_job else {}),
    }
    directory = run_dir.resolve()
    directory.mkdir(mode=0o700, exist_ok=False)
    with bootstrap_lock(directory), track_provisioning(
        directory, "jenkins_eks" if enable_eks else "jenkins_hosts",
        separate_eks=bool(selected and isinstance(selection, SeparateEKS)), managed_jenkins=bool(managed),
    ) as progress:
        progress.update("plan")
        save_progress(directory, state, "planning")
        plan = directory / "platform.tfplan"
        terraform(directory, state, *init_args)
        if selected and isinstance(selection, AttachedEKS):
            uid = selection.verify_target()
            state.update(
                attached_eks=selection.model_dump(), attached_namespace_uid=uid,
                base_eks_mode=plan_base_with_independent_eks(directory, state, plan),
            )
        elif selected:
            state.update(plan_separate_eks(directory, state, plan, selection))
        else:
            terraform(
                directory, state, "plan", "-input=false", "-lock-timeout=30s", f"-out={plan}",
                *eks_switch_args(pair or mapping, enable_eks),
            )
        if pair or mapping or check_managed_hosts:
            reviewed_plan = json.loads(terraform(directory, state, "show", "-json", str(plan), capture=True))
            if pair or mapping:
                (pair or mapping).check_plan(reviewed_plan, require_eks=enable_eks and not selected)
            else:
                check_output_paths(reviewed_plan, ["infrapilot_bootstrap"])
        save_progress(directory, state, "planned", plan_sha256=plan_digest(plan))
        progress.update("approval", "waiting")
    return state



def eks_switch_args(mapping, enabled):
    switch = mapping.eks_switch if mapping else "enable_eks_runtime"
    return (f"-var={switch}={str(enabled).lower()}",) if switch else ()


def plan_base_with_independent_eks(directory, state, plan):
    plan_arguments = ("plan", "-input=false", "-lock-timeout=30s", f"-out={plan}")
    mapping = HandoffMapping.model_validate(state["terraform_handoff"]) if "terraform_handoff" in state else None
    if "existing_pair" in state:
        mapping = ExistingPair.model_validate(state["existing_pair"])
    terraform(directory, state, *plan_arguments, *eks_switch_args(mapping, False))
    disabled = json.loads(terraform(directory, state, "show", "-json", str(plan), capture=True))
    mode = base_plan_mode(disabled, require_bootstrap_output=mapping is None)
    if mode == "preserve_existing":
        if eks_switch_args(mapping, True):
            terraform(directory, state, *plan_arguments, *eks_switch_args(mapping, True))
            protected = json.loads(terraform(directory, state, "show", "-json", str(plan), capture=True))
        else:
            protected = disabled
        verify_preservation_plan(protected)
    return mode


def plan_separate_eks(directory, state, plan, selection):
    mode = plan_base_with_independent_eks(directory, state, plan)
    stage_cluster_root(directory, selection)
    terraform(directory, state, "init", "-input=false", "-lockfile=readonly", separate_eks=True)
    eks_plan = directory / "separate-eks.tfplan"
    terraform(directory, state, "plan", "-input=false", "-lock-timeout=30s",
              "-var-file=preview.tfvars.json", f"-out={eks_plan}", separate_eks=True)
    return {"separate_eks": selection.model_dump(), "base_eks_mode": mode,
            "eks_plan_sha256": plan_digest(eks_plan), "managed_eks_addons": True}


def read_platform_outputs(directory, state, mapping, *, require_eks):
    if mapping is None:
        return terraform(directory, state, "output", "-json", "infrapilot_bootstrap", capture=True), {}
    outputs = json.loads(terraform(directory, state, "output", "-json", capture=True)) if mapping.paths(require_eks=require_eks) else {}
    normalized, host_addresses = mapping.resolve(outputs, require_eks=require_eks)
    return (json.dumps(normalized, indent=2) + "\n").encode(), host_addresses


def apply_plan(run_dir, approved_sha256, *, ssh_key_file=None, vault_password_file=None, approved_eks_sha256=None,
               managed_jenkins_password_file=None):
    directory = run_dir.resolve(strict=True)
    with bootstrap_lock(directory), ExitStack() as temporary:
        state = json.loads((directory / "bootstrap.json").read_text(encoding="utf-8"))
        stage = state["stage"]
        progress = temporary.enter_context(track_provisioning(
            directory, "jenkins_eks" if state.get("enable_eks") else "jenkins_hosts",
            separate_eks="separate_eks" in state, managed_jenkins="managed_checkout" in state,
        ))
        if stage in {"applying", "eks_applying"}:
            progress.update("separate_eks" if stage == "eks_applying" else "terraform")
            raise ValueError("Terraform apply started without a completion record. Review Terraform state before proceeding.")
        if stage not in {"planned", "terraform_applied", "eks_applied", "ansible_configured", "jenkins_configured", "ready"}:
            raise ValueError(f"This bootstrap cannot continue from stage {stage}.")
        progress.update("approval")
        plan = directory / "platform.tfplan"
        if approved_sha256 != state["plan_sha256"] or approved_sha256 != plan_digest(plan):
            raise ValueError("The approved SHA-256 does not match the saved Terraform plan.")
        separate = SeparateEKS.model_validate(state["separate_eks"]) if "separate_eks" in state else None
        attached = AttachedEKS.model_validate(state["attached_eks"]) if "attached_eks" in state else None
        mapping = HandoffMapping.model_validate(state["terraform_handoff"]) if "terraform_handoff" in state else None
        pair = ExistingPair.model_validate(state["existing_pair"]) if "existing_pair" in state else None
        eks_plan = directory / "separate-eks.tfplan"
        if separate and (not approved_eks_sha256 or approved_eks_sha256 != state.get("eks_plan_sha256")
                         or approved_eks_sha256 != plan_digest(eks_plan)):
            raise ValueError("Approve the saved separate EKS plan with its own SHA-256 before applying either plan.")
        if not separate and approved_eks_sha256 is not None:
            raise ValueError("This bootstrap run has no separate EKS plan to approve.")
        if stage == "ready":
            progress.update("readiness", "complete")
            return state
        progress.update("preflight")
        if attached:
            attached.verify_target(state["attached_namespace_uid"])
        if separate and state.get("managed_eks_addons") and not state.get("eks_addons_configured"):
            if not all(shutil.which(executable) for executable in ("aws", "kubectl", "helm")):
                raise ValueError("Install aws, kubectl and Helm on the bootstrap runner for the separate EKS add-ons.")

        playbook = state.get("ansible_playbook", BOOTSTRAP_PLAYBOOK)
        if pair:
            sources = state["platform_sources"]
            checkout_root(Path(state["terraform_repo"]), sources["terraform"], component="Terraform")
            checkout = Path(state["ansible_repo"])
            root = checkout_root(checkout, sources["ansible"], component="Ansible")
            verify_pair_ansible(checkout, playbook, pair, root=root, commit=sources["ansible"]["commit"])
            if pair.inventory_hosts:
                mapped_inventory(read_inventory(checkout, pair.inventory),
                                 dict.fromkeys(pair.inventory_hosts, "192.0.2.1"))
        else:
            checkout = ansible_checkout(Path(state["ansible_repo"]), playbook)
        if mapping and mapping.inventory_hosts and stage in {"planned", "terraform_applied", "eks_applied"}:
            mapped_inventory(read_inventory(checkout, DEFAULT_INVENTORY),
                             dict.fromkeys(mapping.inventory_hosts, "192.0.2.1"))
        preview_job = PreviewJob.model_validate(state["preview_job"]) if "preview_job" in state else None
        managed = pair.managed_jenkins if pair else None
        generated = bool(managed) or (not pair and supports_generated_token(checkout))
        job = pair.jenkins_job if pair else preview_job.name if preview_job else None
        settings = jenkins_settings(job, require_auth=not generated)
        job_url = settings[1]
        token_file = directory / "jenkins-api-token"
        if state.get("jenkins_job", job_url) != job_url:
            raise ValueError("The configured Jenkins job has changed since this bootstrap started.")
        if managed_jenkins_password_file and not managed:
            raise ValueError("This bootstrap run does not provision a managed Jenkins controller.")
        if managed and stage != "jenkins_configured":
            managed_checkout = ansible_checkout(Path(state["managed_checkout"]))
            if preview_job is None or not supports_generated_token(managed_checkout):
                raise ValueError("The managed Jenkins checkout or preview job is missing from this run.")
            verify_preview_checkout(managed_checkout, preview_job)
            managed_password = managed_jenkins_password_file or vault_password_file or runner_password_file(required=True)
            managed_checkout = temporary.enter_context(stage_bootstrap_vault(
                managed_checkout, managed_password, vault_file=managed.vault_file,
                vault_variables=MANAGED_VAULT_VARIABLES,
            ))
        if stage in {"planned", "terraform_applied", "eks_applied"}:
            configured_vault = any(state.get(key) for key in ("vault_file", "github_vault", "vault_variables"))
            vault_password_file = vault_password_file or runner_password_file(required=configured_vault)
            if shutil.which("ansible-playbook") is None:
                raise ValueError("Install ansible-playbook on the bootstrap runner.")
            for path in (ssh_key_file, vault_password_file):
                if path is not None and not path.is_file():
                    raise ValueError(f"Required configuration file is missing: {path}")
            if preview_job and not managed:
                checkout = temporary.enter_context(stage_preview_job(checkout, preview_job))
            if configured_vault:
                checkout = temporary.enter_context(stage_bootstrap_vault(
                    checkout, vault_password_file, vault_file=state.get("vault_file"),
                    github_vault=state.get("github_vault"), vault_variables=state.get("vault_variables", ()),
                ))
            elif not pair and (inventory_vault(checkout) is not None or (checkout / VAULT_EXAMPLE_PATH).is_file()):
                verify_bootstrap_vault(checkout, vault_password_file)

        if pair and pair.jenkins_skip_tag and not managed and stage in {"planned", "terraform_applied", "eks_applied"}:
            check_jenkins_ready(settings)

        if stage == "planned":
            progress.update("terraform")
            save_progress(directory, state, "applying", jenkins_job=job_url)
            terraform(directory, state, "apply", "-input=false", "-lock-timeout=30s", str(plan))
            save_progress(directory, state, "terraform_applied")

        if separate and state["stage"] == "terraform_applied":
            progress.update("separate_eks")
            base_output = directory / "base-terraform-output.json"
            content, inventory_addresses = read_platform_outputs(directory, state, pair or mapping, require_eks=False)
            base_output.write_bytes(content)
            if inventory_addresses:
                (directory / "inventory-addresses.json").write_text(json.dumps(inventory_addresses), encoding="utf-8")
            if not pair:
                render_inventory_vars(base_output)
            save_progress(directory, state, "eks_applying")
            terraform(directory, state, "apply", "-input=false", "-lock-timeout=30s", str(eks_plan), separate_eks=True)
            save_progress(directory, state, "eks_applied")

        if state["stage"] in {"terraform_applied", "eks_applied"}:
            progress.update("separate_eks" if separate else "ansible")
            inventory_addresses = {}
            output = directory / "terraform-output.json"
            temporary = output.with_suffix(".tmp")
            if separate:
                content = (directory / "base-terraform-output.json").read_bytes()
                if (pair or mapping) and (pair or mapping).inventory_hosts:
                    inventory_addresses = json.loads((directory / "inventory-addresses.json").read_text(encoding="utf-8"))
                applied = AppliedEKS.model_validate_json(terraform(
                    directory, state, "output", "-json", "infrapilot_eks", capture=True, separate_eks=True,
                ))
                applied.verify_selection(separate)
                save_progress(directory, state, "eks_applied", separate_eks_arn=applied.arn)
                if state.get("managed_eks_addons") and not state.get("eks_addons_configured"):
                    configure_managed_addons(applied)
                    save_progress(directory, state, "eks_applied", eks_addons_configured=True)
            else:
                content, inventory_addresses = read_platform_outputs(
                    directory, state, pair or mapping, require_eks=state["enable_eks"] and not attached,
                )
                applied = attached.applied_identity() if attached else None
            if applied:
                original = json.loads(content)
                original["aws_region"] = applied.aws_region
                original["eks"] = {"cluster_name": applied.cluster_name}
                content = (json.dumps(original, indent=2) + "\n").encode()
            temporary.write_bytes(content)
            if separate:
                progress.update("ansible")
            if pair:
                temporary.replace(output)
                run_pair_playbook(
                    checkout, root, playbook, pair, inventory_addresses,
                    ssh_key_file=ssh_key_file, vault_password_file=vault_password_file,
                )
            else:
                render_inventory_vars(temporary, require_eks=state["enable_eks"])
                temporary.replace(output)
                run_playbook(
                    output, checkout, execute=True, require_eks=state["enable_eks"],
                    ssh_key_file=ssh_key_file, vault_password_file=vault_password_file, playbook=playbook,
                    token_output_file=token_file if generated else None,
                    **({"separate_eks_arn": applied.arn} if applied else {}),
                    **({"inventory_host_addresses": inventory_addresses} if inventory_addresses else {}),
                    **({"preview_job": preview_job} if preview_job else {}),
                    **({"check_managed_hosts": True} if state.get("check_managed_hosts") else {}),
                )
            if generated and not managed:
                state["jenkins_token_file"] = str(token_file)
            if not generated or managed:
                save_progress(directory, state, "ansible_configured")

        if managed and state["stage"] == "ansible_configured":
            progress.update("managed_jenkins")
            if ssh_key_file is not None:
                ssh_key_file = ssh_key_file.resolve(strict=True)
            output = directory / "terraform-output.json"
            addresses = json.loads(output.read_text(encoding="utf-8"))["managed_jenkins_hosts"]
            run_playbook(
                output, managed_checkout, execute=True, ssh_key_file=ssh_key_file,
                vault_password_file=managed_password, preview_job=preview_job, token_output_file=token_file,
                check_managed_hosts=True, managed_jenkins_addresses=addresses,
            )
            save_progress(directory, state, "jenkins_configured", jenkins_token_file=str(token_file))

        progress.update("readiness")
        if generated:
            if not token_file.is_file():
                raise ValueError("The generated Jenkins API token file is missing from this bootstrap run.")
            settings = (jenkins_settings(preview_job.name, token_file=token_file) if preview_job
                        else jenkins_settings(token_file=token_file))
        ownership = {"expected_owner": preview_job.ansible_variables["infrapilot_job_owner"]} if generated and preview_job else {}
        check_jenkins_ready(settings, **ownership)
        save_progress(directory, state, "ready")
        progress.update("readiness", "complete")
        return state
