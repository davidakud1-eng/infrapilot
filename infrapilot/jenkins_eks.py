"""Configure a Jenkins worker for an existing or bootstrapped EKS environment."""

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from infrapilot.bootstrap_configure import check_jenkins_ready
from infrapilot.bootstrap_inventory import render_inventory_vars
from infrapilot.catalog import REPOSITORY
from infrapilot.eks import validate_local_api
from infrapilot.evidence import IMAGE_REPOSITORY
from infrapilot.jenkins import JOB_PATH, jenkins_settings
from infrapilot.preflight import KUBECONFIG_CONTEXT, NAMESPACE, check_target, validate_target
from infrapilot.preview import command, namespace_uid, validate_context
from infrapilot.release_policy import ReleasePolicy
from infrapilot.preview_job import PreviewJob, read_preview_job
from infrapilot.separate_eks import EKS_ARN, AttachedEKS




class ExistingJenkinsConnection(BaseModel):
    """The operator-reviewed connection settings, with credentials supplied by the host."""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    schema_version: Literal[1] = 1
    repository: str = Field(max_length=180, pattern=rf"^{REPOSITORY}$")
    context: str = Field(max_length=256, pattern=rf"^{KUBECONFIG_CONTEXT}$")
    namespace: str = Field(max_length=63, pattern=rf"^{NAMESPACE}$")
    jenkins_job: str = Field(max_length=240, pattern=JOB_PATH)
    image_repository: str = Field(max_length=400, pattern=IMAGE_REPOSITORY)
    jenkins_url: str | None = Field(default=None, max_length=512)
    namespace_uid: str | None = Field(default=None, max_length=128)


class ExistingPlatform(ExistingJenkinsConnection):
    cluster_arn: str = Field(max_length=220, pattern=rf"^{EKS_ARN.pattern}$")


def validate_kind_target(context):
    validate_context(context)
    validate_local_api(context)


def list_eks_contexts():
    """Read local context names and EKS ARN hints from kubeconfig."""
    try:
        config = json.loads(command("kubectl", "config", "view", "-o", "json", timeout=15))
        contexts = config["contexts"] or []
        if not isinstance(contexts, list):
            raise ValueError("Expected kubeconfig contexts.")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as error:
        raise ValueError("Could not read kubeconfig on the machine running InfraPilot. Check kubectl and KUBECONFIG.") from error
    options = {}
    for entry in contexts:
        if not isinstance(entry, dict):
            continue
        name, context = entry.get("name"), entry.get("context")
        if (not isinstance(name, str) or name != name.strip() or len(name) > 256
                or name.startswith("kind-") or not re.fullmatch(KUBECONFIG_CONTEXT, name)
                or not isinstance(context, dict)):
            continue
        cluster = context.get("cluster")
        arn = next((value for value in (cluster, name) if isinstance(value, str) and EKS_ARN.fullmatch(value)), None)
        options[name] = {"context": name, "cluster_arn": arn}
    entries = sorted(options.values(), key=lambda option: (option["cluster_arn"] is None, option["context"]))
    return {"contexts": entries[:250], "truncated": len(entries) > 250}


def verify_existing_cluster(cluster_arn, context, *, kubeconfig=None):
    match = EKS_ARN.fullmatch(cluster_arn)
    if not match or context.startswith("kind-"):
        raise ValueError("Provide the full ARN of an existing EKS cluster and its kubeconfig context.")
    region, name = match.groups()
    try:
        response = json.loads(command(
            "aws", "eks", "describe-cluster", "--name", name, "--region", region,
            "--output", "json", "--no-cli-pager", timeout=30,
        ))
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise ValueError("Could not describe the EKS cluster. Check the AWS connection and eks:DescribeCluster access.") from error
    cluster = response.get("cluster") if isinstance(response, dict) else None
    if not isinstance(cluster, dict) or cluster.get("arn") != cluster_arn or cluster.get("status") != "ACTIVE":
        raise ValueError("AWS did not return the requested active EKS cluster. Check the account, region and ARN.")
    try:
        config = json.loads(command(
            "kubectl", *(("--kubeconfig", kubeconfig) if kubeconfig else ()), "--context", context,
            "config", "view", "--minify", "-o", "json", timeout=15,
        ))
        [entry] = config["clusters"]
        selected = entry["cluster"]
        endpoint = selected["server"]
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError) as error:
        raise ValueError("Could not resolve the selected kubeconfig context to one cluster.") from error
    if (not isinstance(endpoint, str) or not endpoint.startswith("https://")
            or endpoint != cluster.get("endpoint") or selected.get("insecure-skip-tls-verify")):
        raise ValueError("The kubeconfig context must use the verified EKS endpoint with TLS verification enabled.")


def bootstrap_state(run_dir, context):
    state = json.loads((run_dir / "bootstrap.json").read_text(encoding="utf-8"))
    if state.get("stage") != "ready" or state.get("enable_eks") is not True:
        raise ValueError("Use a completed InfraPilot bootstrap run with EKS enabled.")
    output = run_dir / "terraform-output.json"
    if "existing_pair" in state:
        data = json.loads(output.read_text(encoding="utf-8"))
        region, cluster = data["aws_region"], data["eks"]["cluster_name"]
    else:
        inventory = json.loads(render_inventory_vars(output, require_eks=True))
        region, cluster = inventory["aws_lbc_region"], inventory["aws_lbc_cluster_name"]
    attached = state.get("attached_eks")
    if attached:
        target = AttachedEKS.model_validate(attached)
        if context != target.context:
            raise ValueError("Use the kubeconfig context reviewed for the attached EKS cluster.")
        verify_existing_cluster(target.cluster_arn, context)
    else:
        if not re.fullmatch(rf"arn:aws(?:-[a-z]+)*:eks:{re.escape(region)}:[0-9]{{12}}:cluster/{re.escape(cluster)}", context):
            raise ValueError("Use the full EKS ARN as the kubeconfig context for the bootstrapped cluster.")
        if "existing_pair" in state and not state.get("separate_eks_arn"):
            verify_existing_cluster(context, context)
        if state.get("separate_eks_arn"):
            if context != state["separate_eks_arn"]:
                raise ValueError("Use the exact EKS ARN recorded for the separate preview cluster.")
            verify_existing_cluster(state["separate_eks_arn"], context)
    return state


def configuration(run_dir, context, namespace, image_repository, *, project_config=None, existing_cluster_arn=None,
                  platform=None):
    validate_target(context, namespace)
    if (run_dir is None) == (existing_cluster_arn is None):
        raise ValueError("Choose an InfraPilot bootstrap run or the ARN of an existing EKS cluster.")
    state = bootstrap_state(run_dir, context) if run_dir is not None else {}
    if not re.fullmatch(IMAGE_REPOSITORY, image_repository):
        raise ValueError("Provide the approved registry image repository without a tag or digest.")
    repository = platform.repository if platform else os.environ.get("INFRAPILOT_JENKINS_REPOSITORY", "")
    if not re.fullmatch(REPOSITORY, repository):
        raise ValueError("Set INFRAPILOT_JENKINS_REPOSITORY to the application repository for this job.")
    preview = PreviewJob.model_validate(state["preview_job"]) if "preview_job" in state else None
    if preview and preview.repository != repository:
        raise ValueError("The worker repository differs from the approved preview job.")
    token_path = state.get("jenkins_token_file")
    token_file = Path(os.environ.get("INFRAPILOT_JENKINS_TOKEN_FILE") or token_path) if token_path else None
    job_name = platform.jenkins_job if platform else preview.name if preview else (
        state["existing_pair"]["jenkins_job"] if "existing_pair" in state else
        os.environ.get("INFRAPILOT_JENKINS_JOB") if existing_cluster_arn is not None else None
    )
    settings = existing_job_connection(platform) if platform else (
        jenkins_settings(job_name, token_file=token_file) if token_file
        else jenkins_settings(job_name) if job_name else jenkins_settings()
    )
    if run_dir is not None and settings[1] != state.get("jenkins_job"):
        raise ValueError("The worker must use the Jenkins job recorded by bootstrap.")
    result = {"jenkins_job": settings[1], "jenkins_repository": repository}
    if token_file is not None:
        result["jenkins_token_file"] = token_file
    if job_name:
        result["preview_job_name"] = job_name
    if project_config is not None:
        if preview and read_preview_job(project_config) != preview:
            raise ValueError("Use the project.json approved for this preview job.")
        manifest = json.loads(project_config.read_text(encoding="utf-8"))
        job = job_name or os.environ.get("INFRAPILOT_JENKINS_JOB")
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
    ownership = {"expected_owner": preview.ansible_variables["infrapilot_job_owner"]} if token_file and preview else {}
    if existing_cluster_arn is not None:
        verify_existing_cluster(existing_cluster_arn, context)
        result["eks_cluster_arn"] = existing_cluster_arn
    check_jenkins_ready(settings, **ownership)
    attached = state.get("attached_eks")
    if attached and namespace != attached["namespace"]:
        raise ValueError("Use the preview namespace reviewed for the attached EKS cluster.")
    expected_uid = state.get("attached_namespace_uid") if attached else platform.namespace_uid if platform else None
    result["namespace_uid"] = verified_namespace(context, namespace, expected_uid)
    if platform:
        result["jenkins_url"] = settings[0]
    return result


def configure_existing_platform(platform, *, project_config=None):
    return configuration(
        None, platform.context, platform.namespace, platform.image_repository,
        project_config=project_config, existing_cluster_arn=platform.cluster_arn, platform=platform,
    )


def existing_job_connection(platform):
    settings = jenkins_settings(platform.jenkins_job)
    if platform.jenkins_url and settings[0] != platform.jenkins_url:
        raise ValueError("The configured Jenkins endpoint differs from the reviewed connection.")
    return settings


def verified_namespace(context, namespace, expected_uid):
    report = check_target(context, namespace)
    if report["authorization"] != "allowed":
        check = next((item for item in report.get("checks", []) if item["status"] == "denied"), None)
        if check:
            raise ValueError(f"Kubernetes denied {check['verb']} on {check['resource']} in the selected preview namespace.")
        raise ValueError("EKS preview permissions could not be verified. Run preflight-eks for details.")
    uid = namespace_uid(context, namespace)
    if expected_uid and expected_uid != uid:
        raise ValueError("The Kubernetes namespace identity changed. Review the connection again.")
    return uid



def review_check(checks, key, operation, fallback):
    try:
        result = operation()
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        message = str(error) if isinstance(error, ValueError) and not isinstance(error, json.JSONDecodeError) else fallback
        checks[key] = {"status": "failed", "detail": message}
        return None
    checks[key] = {"status": "passed"}
    return result


def review_kubernetes_target(checks, context, namespace, expected_uid=None, *, cluster_arn=None):
    cluster = (lambda: verify_existing_cluster(cluster_arn, context)) if cluster_arn else (lambda: validate_kind_target(context))
    review_check(checks, "cluster", cluster, "Could not verify the Kubernetes target from the machine running InfraPilot.")
    if checks["cluster"]["status"] == "passed":
        return review_check(checks, "namespace", lambda: verified_namespace(context, namespace, expected_uid),
                            "Could not verify the preview namespace using kubectl.")
    checks["namespace"] = {"status": "skipped", "detail": "Verify the Kubernetes target before checking namespace access."}
    return None


def ready_existing_job(platform):
    settings = existing_job_connection(platform)
    check_jenkins_ready(settings)
    return settings


def review_existing_platform(platform):
    checks = {}
    uid = review_kubernetes_target(checks, platform.context, platform.namespace, platform.namespace_uid,
                                   cluster_arn=getattr(platform, "cluster_arn", None))
    settings = review_check(checks, "jenkins", lambda: ready_existing_job(platform), "Could not verify the configured Jenkins job.")
    connection = platform.model_copy(update={"jenkins_url": settings[0], "namespace_uid": uid}) if settings and uid else None
    return {"checks": checks, "connection": connection}


def configure_jenkins_kind(platform):
    validate_kind_target(platform.context)
    uid = verified_namespace(platform.context, platform.namespace, platform.namespace_uid)
    settings = ready_existing_job(platform)
    return {"jenkins_url": settings[0], "jenkins_job": settings[1], "jenkins_repository": platform.repository,
            "preview_job_name": platform.jenkins_job, "namespace_uid": uid}
