"""Provision a preview EKS cluster for an approved GitHub Actions workflow."""

import io
import json
import shutil
from contextlib import ExitStack
from pathlib import Path
from typing import Literal
from zipfile import ZIP_DEFLATED, ZipFile

from pydantic import Field, field_validator

from infrapilot import catalog
from infrapilot.bootstrap_flow import bootstrap_lock, plan_digest, save_progress, terraform
from infrapilot.generated_github_workflow import TEMPLATE, WORKFLOW_PATH as GENERATED_WORKFLOW, generated_project
from infrapilot.github_flow import EksConnection, WorkflowConnection, review_workflow
from infrapilot.jenkins_eks import verify_existing_cluster
from infrapilot.preflight import NAMESPACE
from infrapilot.preview import command
from infrapilot.provisioning_progress import track_provisioning
from infrapilot.separate_eks import AppliedEKS, SeparateEKS, configure_managed_addons, stage_cluster_root


class ActionsEKSSetup(WorkflowConnection):
    workflow_mode: Literal["approved", "generated"] = "approved"
    cluster: SeparateEKS
    namespace: str = Field(default="infrapilot-preview", max_length=63, pattern=rf"^{NAMESPACE}$")

    @field_validator("namespace")
    @classmethod
    def preview_namespace(cls, namespace):
        if namespace == "default" or namespace.startswith("kube-"):
            raise ValueError("Choose a dedicated namespace for previews.")
        return namespace


class ReviewedActionsEKS(ActionsEKSSetup):
    project_id: str = Field(max_length=80, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    workflow_repository: str = Field(max_length=180, pattern=rf"^{catalog.REPOSITORY}$")
    workflow_sha: str = Field(pattern=r"^[a-f0-9]{40}$")


def review_setup(setup):
    workflow = review_workflow(setup)
    pins = {key: workflow[key] for key in ("repository", "project_id", "workflow_repository", "workflow_sha")}
    return ReviewedActionsEKS.model_validate({**setup.model_dump(), **pins}), workflow


def verify_workflow(setup):
    reviewed, _ = review_setup(setup)
    if reviewed != setup:
        raise ValueError("The approved GitHub Actions workflow or catalog project changed. Review the setup again.")


def setup_bundle(setup):
    generated = setup.workflow_mode == "generated"
    if generated:
        _, project = generated_project(setup.repository)
        reviewed = setup.model_copy(update={"repository": project["repository"]})
        workflow = {"workflow_path": GENERATED_WORKFLOW}
        workflow_summary = f"Generated workflow: `{GENERATED_WORKFLOW}` in `{reviewed.repository}`"
        install = f"""Copy `{GENERATED_WORKFLOW}` from this bundle to the same path in the app
repository and merge it to main through your usual review. InfraPilot
verifies the exact workflow contents against the generated template and
records the reviewed commit before planning. This template expects a Maven
Java 21 application, a Dockerfile at the repository root, JaCoCo output,
and port 8080 with `/actuator/health`.

"""
    else:
        reviewed, workflow = review_setup(setup)
        workflow_summary = (
            f"Workflow: `{reviewed.workflow_repository}/{workflow['workflow_path']}`\n"
            f"Approved revision: `{reviewed.workflow_sha}`"
        )
        install = ""
    instructions = f"""# GitHub Actions and EKS preview setup

Application: `{reviewed.repository}`
{workflow_summary}
Cluster: `{reviewed.cluster.cluster_name}` in `{reviewed.cluster.region}`
Namespace: `{reviewed.namespace}`

This path uses the approved workflow to build and publish the app image.
The runner needs Terraform, AWS CLI, kubectl, Helm and authenticated gh.
Use AWS credentials for account `{reviewed.cluster.aws_account}` and run from
a network allowed by the reviewed API CIDRs.

## Plan and apply

{install}    infrapilot provision-github-eks-plan --project-config ./project.json --run-dir ./eks-run

Inspect the saved plan on the same runner, including the account, VPC and IAM changes:

    TF_DATA_DIR="$(pwd)/eks-run/eks-terraform-data" terraform -chdir=./eks-run/separate-eks show ../eks.tfplan

Only apply after approving its SHA-256.

    infrapilot provision-github-eks-apply --run-dir ./eks-run --approve-sha256 APPROVED_PLAN_SHA256

The apply command installs the managed AWS Load Balancer Controller and
creates the preview namespace. It writes a scoped kubeconfig and the
worker's connection settings to the private run directory. If you selected
a registry pull secret, create it in the new namespace using your registry
credentials before starting the worker.

## Start the preview worker

    export KUBECONFIG="$(pwd)/eks-run/kubeconfig"
    infrapilot worker-github-actions-eks --connection-config ./eks-run/github-actions-eks.json --check-only
    infrapilot worker-github-actions-eks --connection-config ./eks-run/github-actions-eks.json --register-setup "{reviewed.cluster.cluster_name}"

Open **Projects** and select **Create preview** for the registered setup.
Or use the setup ID printed by the worker:

    infrapilot submit FULL_APP_COMMIT --setup-id SETUP_ID

Keep the run directory. Its Terraform root and state manage the EKS
cluster lifecycle and persist after a preview expires.
"""
    output = io.BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("project.json", reviewed.model_dump_json(indent=2) + "\n")
        archive.writestr("README.md", instructions)
        if generated:
            archive.writestr(GENERATED_WORKFLOW, TEMPLATE.read_bytes())
    return output.getvalue()


def plan_cluster(project_config, run_dir):
    manifest = json.loads(project_config.read_bytes())
    if not isinstance(manifest, dict):
        raise ValueError("Select the project.json from the GitHub Actions and EKS bundle.")
    if manifest.get("workflow_mode") == "generated" and "workflow_sha" not in manifest:
        setup, _ = review_setup(ActionsEKSSetup.model_validate(manifest))
    else:
        setup = ReviewedActionsEKS.model_validate(manifest)
        verify_workflow(setup)
    directory = run_dir.resolve()
    directory.mkdir(mode=0o700, exist_ok=False)
    state = {"github_eks_setup": setup.model_dump()}
    with bootstrap_lock(directory), track_provisioning(directory, "actions_eks") as progress:
        progress.update("plan")
        stage_cluster_root(directory, setup.cluster)
        save_progress(directory, state, "planning")
        terraform(directory, state, "init", "-input=false", "-lockfile=readonly", separate_eks=True)
        plan = directory / "eks.tfplan"
        terraform(directory, state, "plan", "-input=false", "-lock-timeout=30s",
                  "-var-file=preview.tfvars.json", f"-out={plan}", separate_eks=True)
        save_progress(directory, state, "planned", plan_sha256=plan_digest(plan), plan_file=str(plan))
        progress.update("approval", "waiting")
    return state


def write_connection(directory, setup, cluster):
    config = directory / "kubeconfig"
    config.touch(mode=0o600, exist_ok=True)
    config.chmod(0o600)
    command("aws", "eks", "update-kubeconfig", "--region", cluster.aws_region, "--name", cluster.cluster_name,
            "--alias", cluster.arn, "--kubeconfig", str(config), "--no-cli-pager", timeout=35)
    config.chmod(0o600)
    verify_existing_cluster(cluster.arn, cluster.arn, kubeconfig=str(config))
    kube = ("kubectl", "--kubeconfig", str(config), "--context", cluster.arn, "--request-timeout=15s")
    namespace_file = directory / "preview-namespace.json"
    namespace_file.write_text(json.dumps({
        "apiVersion": "v1", "kind": "Namespace", "metadata": {"name": setup.namespace},
    }), encoding="utf-8")
    command(*kube, "apply", "-f", str(namespace_file), timeout=25)
    uid = command(*kube, "get", "namespace", setup.namespace, "-o", "jsonpath={.metadata.uid}", timeout=25).strip()
    connection = EksConnection(
        repository=setup.repository, cluster_arn=cluster.arn, context=cluster.arn, namespace=setup.namespace,
        image_pull_secret=setup.image_pull_secret, project_id=setup.project_id,
        workflow_repository=setup.workflow_repository, workflow_sha=setup.workflow_sha, namespace_uid=uid,
        workflow_mode=setup.workflow_mode,
    )
    destination = directory / "github-actions-eks.json"
    staged = destination.with_suffix(".tmp")
    staged.write_text(connection.model_dump_json(indent=2, exclude_none=True) + "\n", encoding="utf-8")
    staged.replace(destination)
    return config, destination


def apply_cluster(run_dir, approved_sha256):
    directory = run_dir.resolve(strict=True)
    with bootstrap_lock(directory), ExitStack() as cleanup:
        state = json.loads((directory / "bootstrap.json").read_text(encoding="utf-8"))
        if "github_eks_setup" not in state:
            raise ValueError("Select a run directory created by provision-github-eks-plan.")
        setup = ReviewedActionsEKS.model_validate(state["github_eks_setup"])
        progress = cleanup.enter_context(track_provisioning(directory, "actions_eks"))
        plan = directory / "eks.tfplan"
        if state["stage"] == "applying":
            progress.update("terraform")
            raise ValueError("Terraform apply started without a completion record. Review Terraform state before proceeding.")
        if state["stage"] not in {"planned", "terraform_applied", "addons_ready", "ready"}:
            raise ValueError("This run does not have an approved cluster plan.")
        progress.update("approval")
        if approved_sha256 != state["plan_sha256"] or approved_sha256 != plan_digest(plan):
            raise ValueError("The approved SHA-256 does not match the saved EKS Terraform plan.")
        if state["stage"] == "ready":
            progress.update("readiness", "complete")
            return state

        progress.update("preflight")
        verify_workflow(setup)
        if not all(shutil.which(tool) for tool in ("aws", "helm", "kubectl")):
            raise ValueError("Install AWS CLI, Helm and kubectl before applying the cluster plan.")
        if state["stage"] == "planned":
            progress.update("terraform")
            save_progress(directory, state, "applying")
            terraform(directory, state, "apply", "-input=false", "-lock-timeout=30s", str(plan), separate_eks=True)
            save_progress(directory, state, "terraform_applied")

        progress.update("addons" if state["stage"] == "terraform_applied" else "readiness")
        cluster = AppliedEKS.model_validate_json(terraform(
            directory, state, "output", "-json", "infrapilot_eks", separate_eks=True, capture=True,
        ))
        cluster.verify_selection(setup.cluster)
        if state["stage"] == "terraform_applied":
            configure_managed_addons(cluster)
            save_progress(directory, state, "addons_ready")

        progress.update("readiness")
        config, connection = write_connection(directory, setup, cluster)
        save_progress(directory, state, "ready", cluster_arn=cluster.arn,
                      kubeconfig=str(config), connection_config=str(connection))
        progress.update("readiness", "complete")
        return state
