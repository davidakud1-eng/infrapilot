"""Configure the Jenkins worker for a bootstrapped EKS environment."""

import json
import os
import re

from infrapilot.bootstrap_configure import check_jenkins_ready
from infrapilot.bootstrap_inventory import render_inventory_vars
from infrapilot.catalog import REPOSITORY
from infrapilot.evidence import IMAGE_REF
from infrapilot.jenkins import jenkins_settings
from infrapilot.preflight import check_target, validate_target
from infrapilot.preview import namespace_uid
from infrapilot.release_policy import ReleasePolicy
from infrapilot.preview_job import PreviewJob, read_preview_job


def configuration(run_dir, context, namespace, image_repository, *, project_config=None):
    validate_target(context, namespace)
    state = json.loads((run_dir / "bootstrap.json").read_text(encoding="utf-8"))
    if state.get("stage") != "ready" or state.get("enable_eks") is not True:
        raise ValueError("Use a completed InfraPilot bootstrap run with EKS enabled.")
    inventory = json.loads(render_inventory_vars(run_dir / "terraform-output.json", require_eks=True))
    region = inventory["aws_lbc_region"]
    cluster = inventory["aws_lbc_cluster_name"]
    if not re.fullmatch(rf"arn:aws(?:-[a-z]+)*:eks:{re.escape(region)}:[0-9]{{12}}:cluster/{re.escape(cluster)}", context):
        raise ValueError("Use the full EKS ARN as the kubeconfig context for the bootstrapped cluster.")
    if not re.fullmatch(IMAGE_REF, f"{image_repository}@sha256:{'0' * 64}"):
        raise ValueError("Provide the approved registry image repository without a tag or digest.")
    repository = os.environ.get("INFRAPILOT_JENKINS_REPOSITORY", "")
    if not re.fullmatch(REPOSITORY, repository):
        raise ValueError("Set INFRAPILOT_JENKINS_REPOSITORY to the application repository for this job.")
    preview = PreviewJob.model_validate(state["preview_job"]) if "preview_job" in state else None
    if preview and preview.repository != repository:
        raise ValueError("The worker repository differs from the approved preview job.")
    settings = jenkins_settings(preview.name) if preview else jenkins_settings()
    if settings[1] != state.get("jenkins_job"):
        raise ValueError("The worker must use the Jenkins job recorded by bootstrap.")
    result = {"jenkins_job": settings[1], "jenkins_repository": repository}
    if preview:
        result["preview_job_name"] = preview.name
    if project_config is not None:
        if preview and read_preview_job(project_config) != preview:
            raise ValueError("Use the project.json approved for this preview job.")
        manifest = json.loads(project_config.read_text(encoding="utf-8"))
        job = preview.name if preview else os.environ.get("INFRAPILOT_JENKINS_JOB")
        if not isinstance(manifest, dict) or not isinstance(manifest.get("jenkins"), dict):
            raise ValueError("Use the reviewed InfraPilot project.json for this Jenkins worker.")
        jenkins = manifest["jenkins"]
        if (manifest.get("repository"), jenkins.get("job"), jenkins.get("image_repository")) != (
            repository, job, image_repository,
        ):
            raise ValueError("The reviewed project config must match the worker repository, job and image repository.")
        policy_data = manifest.get("release_policy")
        if policy_data is not None or jenkins.get("pipeline_mode") != "existing":
            result["release_policy"] = ReleasePolicy.model_validate(policy_data).model_dump()
    if preview and project_config is None:
        raise ValueError("Supply the approved project.json with --project-config for this preview job.")
    check_jenkins_ready(settings)
    if check_target(context, namespace)["authorization"] != "allowed":
        raise ValueError("EKS preview permissions could not be verified. Run preflight-eks for details.")
    result["namespace_uid"] = namespace_uid(context, namespace)
    return result
