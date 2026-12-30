"""Provision kind for an approved or repository-local GitHub Actions workflow."""

import io
import json
from typing import Literal
from zipfile import ZIP_DEFLATED, ZipFile

from pydantic import Field

from infrapilot import catalog
from infrapilot.generated_github_workflow import TEMPLATE, WORKFLOW_PATH, generated_project
from infrapilot.github_flow import ReviewedKindConnection, WorkflowConnection, review_workflow, validate_pull_secret_name
from infrapilot.local_kind_setup import LocalKindSetup, provision_local_kind


class GitHubKindSetup(LocalKindSetup, WorkflowConnection):
    workflow_mode: Literal["approved", "generated"] = "approved"


class ReviewedGitHubKind(GitHubKindSetup):
    project_id: str = Field(max_length=80, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    workflow_repository: str = Field(max_length=180, pattern=rf"^{catalog.REPOSITORY}$")
    workflow_sha: str = Field(pattern=r"^[a-f0-9]{40}$")

    def connection(self):
        return ReviewedKindConnection(
            repository=self.repository, context=f"kind-{self.cluster_name}", namespace=self.namespace,
            image_pull_secret=self.image_pull_secret, workflow_mode=self.workflow_mode, project_id=self.project_id,
            workflow_repository=self.workflow_repository, workflow_sha=self.workflow_sha,
        )


def review_kind_setup(settings):
    workflow = review_workflow(settings)
    pins = {key: workflow[key] for key in ("repository", "project_id", "workflow_repository", "workflow_sha")}
    return ReviewedGitHubKind.model_validate({**settings.model_dump(), **pins}), workflow


def setup_bundle(settings):
    generated = settings.workflow_mode == "generated"
    if generated:
        _, project = generated_project(settings.repository)
        validate_pull_secret_name(settings.image_pull_secret)
        reviewed = settings.model_copy(update={"repository": project["repository"]})
        workflow_summary = f"Generated workflow: `{WORKFLOW_PATH}` in `{reviewed.repository}`"
        install = f"""Copy `{WORKFLOW_PATH}` from this bundle to the app repository at the same
path and merge it into main through your usual review. The template expects
a Java 21 Maven app, a root Dockerfile, JaCoCo output, and port 8080 with
`/actuator/health`. Provisioning verifies the exact workflow file before
creating a cluster.

"""
        submit = f"""In Preview runs, select **GitHub Actions to kind**, choose
**Generated workflow**, and enter `{reviewed.repository}` and a full commit
SHA reachable from main. Or run:

    infrapilot submit {reviewed.repository} FULL_APP_COMMIT --profile github-actions-kind --generated-workflow"""
    else:
        reviewed, workflow = review_kind_setup(settings)
        workflow_summary = (
            f"Catalog project: `{reviewed.project_id}`\n"
            f"Workflow: `{reviewed.workflow_repository}/{workflow['workflow_path']}`\n"
            f"Approved revision: `{reviewed.workflow_sha}`"
        )
        install = ""
        submit = (f"In Preview runs, select **GitHub Actions to kind** and choose catalog project\n"
                  f"`{reviewed.project_id}`.")
    instructions = f"""# GitHub Actions and kind preview setup

Application: `{reviewed.repository}`
{workflow_summary}
Cluster: `{reviewed.cluster_name}`
Namespace: `{reviewed.namespace}`

Use kind, Docker, kubectl, Helm and authenticated gh on the Linux or WSL worker host.
The approved workflow builds the app. InfraPilot creates the local cluster and
preview namespace and writes a private kubeconfig and connection file.

{install}    infrapilot provision-github-kind --project-config ./project.json --run-dir ./kind-run

If you configured a registry pull secret, create it in the new namespace before
starting the worker.

    export KUBECONFIG="$(pwd)/kind-run/kubeconfig"
    infrapilot worker-github-actions-kind --connection-config ./kind-run/github-actions-kind.json --check-only
    infrapilot worker-github-actions-kind --connection-config ./kind-run/github-actions-kind.json

{submit}

Preview cleanup removes the preview release. The local cluster remains
available for later previews.
"""
    output = io.BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("project.json", reviewed.model_dump_json(indent=2) + "\n")
        archive.writestr("README.md", instructions)
        if generated:
            archive.writestr(WORKFLOW_PATH, TEMPLATE.read_bytes())
    return output.getvalue()


def provision_kind(project_config, run_dir):
    manifest = json.loads(project_config.read_bytes())
    if not isinstance(manifest, dict):
        raise ValueError("Select the project.json from the GitHub Actions and kind bundle.")
    if manifest.get("workflow_mode") == "generated" and "workflow_sha" not in manifest:
        requested = GitHubKindSetup.model_validate(manifest)
        checkpoint = run_dir / "bootstrap.json"
        if checkpoint.is_file():
            state = json.loads(checkpoint.read_bytes())
            reviewed = ReviewedGitHubKind.model_validate(state.get("github_kind_setup"))
            approved = reviewed.model_dump(exclude={"project_id", "workflow_repository", "workflow_sha"})
            _, project = generated_project(requested.repository)
            if approved != requested.model_copy(update={"repository": project["repository"]}).model_dump():
                raise ValueError("This run directory belongs to a different kind setup.")
            review_workflow(reviewed.connection())
        else:
            reviewed, _ = review_kind_setup(requested)
    else:
        reviewed = ReviewedGitHubKind.model_validate(manifest)
        review_workflow(reviewed.connection())
    connection = reviewed.connection()
    return provision_local_kind(reviewed, connection, run_dir, connection_name="github-actions-kind.json",
                                state_key="github_kind_setup")
