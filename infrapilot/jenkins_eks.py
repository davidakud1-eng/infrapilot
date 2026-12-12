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


def configuration(run_dir, context, namespace, image_repository):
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
    settings = jenkins_settings()
    if settings[1] != state.get("jenkins_job"):
        raise ValueError("The worker must use the Jenkins job recorded by bootstrap.")
    check_jenkins_ready(settings)
    if check_target(context, namespace)["authorization"] != "allowed":
        raise ValueError("EKS preview permissions could not be verified. Run preflight-eks for details.")
    return {"jenkins_job": settings[1], "jenkins_repository": repository,
            "namespace_uid": namespace_uid(context, namespace)}
