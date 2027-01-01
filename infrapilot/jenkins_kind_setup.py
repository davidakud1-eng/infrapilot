"""Create a local kind target for an already configured Jenkins job."""

import io
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from pydantic import Field

from infrapilot.catalog import REPOSITORY
from infrapilot.evidence import IMAGE_REPOSITORY
from infrapilot.jenkins import JOB_PATH
from infrapilot.jenkins_eks import ExistingJenkinsConnection, ready_existing_job
from infrapilot.local_kind_setup import LocalKindSetup, provision_local_kind


class JenkinsKindSetup(LocalKindSetup):
    repository: str = Field(max_length=180, pattern=rf"^{REPOSITORY}$")
    jenkins_job: str = Field(max_length=240, pattern=JOB_PATH)
    image_repository: str = Field(max_length=400, pattern=IMAGE_REPOSITORY)

    def connection(self):
        return ExistingJenkinsConnection(
            context=f"kind-{self.cluster_name}", namespace=self.namespace, repository=self.repository,
            jenkins_job=self.jenkins_job, image_repository=self.image_repository,
            jenkins_url=getattr(self, "jenkins_url", None),
        )


class ReviewedJenkinsKind(JenkinsKindSetup):
    jenkins_url: str = Field(min_length=1, max_length=512)


def review_kind_setup(settings):
    base, _, _ = ready_existing_job(settings.connection())
    return ReviewedJenkinsKind.model_validate({**settings.model_dump(), "jenkins_url": base})


def setup_bundle(settings):
    reviewed = review_kind_setup(settings)
    instructions = f"""# Jenkins and kind preview setup

Application: `{reviewed.repository}`
Jenkins job: `{reviewed.jenkins_job}`
Registry: `{reviewed.image_repository}`
Cluster: `{reviewed.cluster_name}`
Namespace: `{reviewed.namespace}`

Run from the Linux or WSL machine that will host kind and the InfraPilot
worker. It needs kind, Docker, kubectl and Helm, plus the reviewed Jenkins
HTTPS endpoint and credentials. Choose an image repository that the new
kind cluster can pull from. This workflow reuses the selected Jenkins job.

    infrapilot provision-jenkins-kind --project-config ./project.json --run-dir ./kind-run

InfraPilot creates a new local cluster and preview namespace and writes a
private kubeconfig and connection file. If the cluster name is already in
use, choose a different name or connect to that platform in Project Setup.

    export KUBECONFIG="$(pwd)/kind-run/kubeconfig"
    infrapilot worker-jenkins-kind-connected --connection-config ./kind-run/jenkins-kind.json --check-only
    infrapilot worker-jenkins-kind-connected --connection-config ./kind-run/jenkins-kind.json --register-setup "{reviewed.cluster_name}"

Open **Projects** and select **Create preview** for the registered setup.
Or use the setup ID printed by the worker:

    infrapilot submit FULL_APP_COMMIT --setup-id SETUP_ID

Preview cleanup removes the preview release. The kind cluster remains available
for later previews.
"""
    output = io.BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("project.json", reviewed.model_dump_json(indent=2) + "\n")
        archive.writestr("README.md", instructions)
    return output.getvalue()


def provision_kind(project_config, run_dir):
    reviewed = ReviewedJenkinsKind.model_validate_json(project_config.read_bytes())
    platform = reviewed.connection()
    ready_existing_job(platform)
    return provision_local_kind(reviewed, platform, run_dir, connection_name="jenkins-kind.json",
                                state_key="jenkins_kind_setup")
