"""Dispatch and track GitHub Actions builds for InfraPilot previews."""

import json
import re
import subprocess
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from infrapilot import catalog
from infrapilot.eks import validate_local_api
from infrapilot.evidence import record_evidence
from infrapilot.generated_github_workflow import (
    WORKFLOW_PATH as GENERATED_WORKFLOW, current_generated_revision, generated_project, verify_workflow_file,
)
from infrapilot.github_actions import (
    WORKFLOW, ReportDownloadUnavailable, approved_workflow, fetch_report, package_repository, validate_run,
)
from infrapilot.jenkins_eks import EKS_ARN, review_check, review_kubernetes_target, verified_namespace
from infrapilot.preflight import KUBECONFIG_CONTEXT, NAMESPACE, check_target, validate_target
from infrapilot.preview import command, namespace_uid, validate_context

BUILD_TIMEOUT = 40 * 60
REPORT_RETRY_DELAYS = (10, 20, 40)


def configuration(image_repository, image_pull_secret):
    repository, revision = approved_workflow()
    if image_repository is not None and image_repository != package_repository(repository):
        raise ValueError("Select the GHCR image repository for the approved workflow repository.")
    validate_pull_secret_name(image_pull_secret)
    return {
        "repository": repository, "workflow_sha": revision, "image_pull_secret": image_pull_secret,
        "image_repository": package_repository(repository),
    }


def validate_pull_secret_name(image_pull_secret):
    if image_pull_secret is not None and not re.fullmatch(
        r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", image_pull_secret,
    ):
        raise ValueError("Provide a registry pull secret name of at most 63 characters.")


def api(path, payload=None):
    command = [
        "gh", "api", "--hostname", "github.com", "-H", "X-GitHub-Api-Version: 2026-03-10", path,
    ]
    if payload is not None:
        command += ["--method", "POST", "--input", "-"]
    try:
        response = subprocess.run(
            command, input=json.dumps(payload) if payload is not None else None,
            capture_output=True, text=True, check=True, timeout=20,
        )
        data = json.loads(response.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise ValueError("GitHub API request failed. Check gh authentication and repository Actions permissions.") from error
    if not isinstance(data, dict):
        raise ValueError("GitHub returned unexpected API metadata.")
    return data


class WorkflowConnection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    repository: str = Field(max_length=180, pattern=rf"^{catalog.REPOSITORY}$")
    image_pull_secret: str | None = Field(default=None, max_length=63)


class KindConnection(WorkflowConnection):
    context: str = Field(min_length=1, max_length=256)
    namespace: str = Field(min_length=1, max_length=63)


class EksConnection(KindConnection):
    workflow_mode: Literal["approved", "generated"] = "approved"
    cluster_arn: str = Field(max_length=220, pattern=rf"^{EKS_ARN.pattern}$")
    context: str = Field(max_length=256, pattern=rf"^{KUBECONFIG_CONTEXT}$")
    namespace: str = Field(max_length=63, pattern=rf"^{NAMESPACE}$")
    project_id: str | None = Field(default=None, max_length=80, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    workflow_repository: str | None = Field(default=None, max_length=180, pattern=rf"^{catalog.REPOSITORY}$")
    workflow_sha: str | None = Field(default=None, pattern=r"^[a-f0-9]{40}$")
    namespace_uid: str | None = Field(default=None, min_length=1, max_length=128)


class ReviewedKindConnection(KindConnection):
    workflow_mode: Literal["approved", "generated"] = "approved"
    project_id: str = Field(max_length=80, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    workflow_repository: str = Field(max_length=180, pattern=rf"^{catalog.REPOSITORY}$")
    workflow_sha: str = Field(pattern=r"^[a-f0-9]{40}$")
    namespace_uid: str | None = Field(default=None, min_length=1, max_length=128)


def check_workflow_revision(repository, revision):
    branch = api(f"repos/{repository}/branches/main")
    if (branch.get("commit") or {}).get("sha") != revision:
        raise ValueError("The approved workflow SHA differs from main. Review main and update the worker configuration.")



def review_generated_workflow(connection):
    project_id, project = generated_project(connection.repository)
    repository = project["repository"]
    revision = current_generated_revision(api, repository)
    approved = getattr(connection, "workflow_sha", None)
    for value, expected in ((getattr(connection, "project_id", None), project_id),
                            (getattr(connection, "workflow_repository", None), repository)):
        if value and value != expected:
            raise ValueError("The generated workflow must belong to the selected application repository.")
    if approved and approved != revision:
        verify_workflow_file(api, repository, approved)
    return {
        "repository": repository, "project_id": project_id, "project_name": project["name"],
        "image_repository": project["image_repository"], "workflow_repository": repository,
        "workflow_path": GENERATED_WORKFLOW, "workflow_sha": approved or revision,
    }


def review_workflow(connection):
    if getattr(connection, "workflow_mode", "approved") == "generated":
        result = review_generated_workflow(connection)
        validate_pull_secret_name(connection.image_pull_secret)
        filename = GENERATED_WORKFLOW.rsplit("/", 1)[-1]
        workflow = api(f"repos/{result['workflow_repository']}/actions/workflows/{filename}")
        if workflow.get("path") != GENERATED_WORKFLOW or workflow.get("state") != "active":
            raise ValueError("Enable the generated InfraPilot workflow on GitHub Actions before provisioning.")
        return result
    config = configuration(None, connection.image_pull_secret)
    repository, revision = config["repository"], config["workflow_sha"]
    candidates = [(key, catalog.resolve(key, repository)) for key in catalog.projects()]
    matches = [(key, project) for key, project in candidates
               if project["repository"].casefold() == connection.repository.casefold()]
    if len(matches) != 1:
        raise ValueError("Choose an application repository that matches exactly one GitHub Actions project in the InfraPilot catalog.")
    project_id, project = matches[0]
    if isinstance(connection, (EksConnection, ReviewedKindConnection)):
        for value, expected in ((connection.project_id, project_id), (connection.workflow_repository, repository),
                                (connection.workflow_sha, revision)):
            if value and value != expected:
                raise ValueError("The approved GitHub workflow or catalog project changed. Review the connection again.")

    check_workflow_revision(repository, revision)
    workflow = api(f"repos/{repository}/actions/workflows/{WORKFLOW.rsplit('/', 1)[-1]}")
    if workflow.get("path") != WORKFLOW or workflow.get("state") != "active":
        raise ValueError("The approved InfraPilot workflow must be active on GitHub Actions.")
    return {
        "repository": project["repository"], "project_id": project_id, "project_name": project["name"],
        "image_repository": project["image_repository"], "workflow_repository": repository,
        "workflow_path": WORKFLOW, "workflow_sha": revision,
    }


def validate_pull_secret(connection):
    try:
        secret_type = command(
            "kubectl", "--context", connection.context, "--namespace", connection.namespace,
            "--request-timeout=10s", "get", "secret", connection.image_pull_secret,
            "-o", "jsonpath={.type}", timeout=15,
        ).strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("Could not find the registry pull secret in the preview namespace.") from error
    if secret_type != "kubernetes.io/dockerconfigjson":
        raise ValueError("Select a kubernetes.io/dockerconfigjson registry pull secret in the preview namespace.")


def check_kind_connection(connection):
    validate_context(connection.context)
    validate_target(connection.context, connection.namespace)
    workflow = review_workflow(connection)
    validate_local_api(connection.context)
    uid = namespace_uid(connection.context, connection.namespace)
    if check_target(connection.context, connection.namespace)["authorization"] != "allowed":
        raise ValueError("The kind namespace does not grant the preview deployment and cleanup permissions.")
    if connection.image_pull_secret:
        validate_pull_secret(connection)
    return {**connection.model_dump(exclude_none=True), **workflow, "namespace_uid": uid}


def configure_reviewed_github_kind(connection):
    if not connection.namespace_uid:
        raise ValueError("Use the verified connection configuration from kind provisioning.")
    validate_context(connection.context)
    validate_local_api(connection.context)
    workflow = review_workflow(connection)
    uid = verified_namespace(connection.context, connection.namespace, connection.namespace_uid)
    if connection.image_pull_secret:
        validate_pull_secret(connection)
    return {
        "repository": workflow["workflow_repository"], "workflow_sha": workflow["workflow_sha"],
        "image_repository": workflow["image_repository"], "image_pull_secret": connection.image_pull_secret,
        "project_id": workflow["project_id"], "namespace_uid": uid,
        **({"workflow_mode": "generated"} if connection.workflow_mode == "generated" else {}),
    }


def review_eks_connection(connection):
    checks = {}
    uid = review_kubernetes_target(checks, connection.context, connection.namespace, connection.namespace_uid,
                                   cluster_arn=connection.cluster_arn)
    workflow = review_check(checks, "workflow", lambda: review_workflow(connection),
                            "Could not verify the approved GitHub Actions workflow.")
    if connection.image_pull_secret:
        if uid and workflow:
            review_check(checks, "registry", lambda: validate_pull_secret(connection),
                         "Could not verify the registry pull secret.")
        else:
            checks["registry"] = {"status": "skipped", "detail": "Verify the workflow and namespace first."}
    verified = None
    if all(check["status"] == "passed" for check in checks.values()):
        pins = {key: workflow[key] for key in ("repository", "project_id", "workflow_repository", "workflow_sha")}
        verified = connection.model_copy(update={**pins, "namespace_uid": uid})
    return {"checks": checks, "connection": verified, "workflow": workflow}


def configure_github_eks(connection):
    result = review_eks_connection(connection)
    if not result["connection"]:
        raise ValueError(" ".join(check["detail"] for check in result["checks"].values() if check["status"] == "failed"))
    workflow = result["workflow"]
    return {
        "repository": workflow["workflow_repository"], "workflow_sha": workflow["workflow_sha"],
        "image_repository": workflow["image_repository"], "image_pull_secret": connection.image_pull_secret,
        "project_id": workflow["project_id"],
        **({"workflow_mode": "generated"} if connection.workflow_mode == "generated" else {}),
    }, {"namespace_uid": result["connection"].namespace_uid, "eks_cluster_arn": connection.cluster_arn}


def resolve_request(request, repository, *, generated=False):
    if generated:
        key, project = generated_project(repository)
        if request.get("project_id") != key or request.get("project") != project:
            raise ValueError("The preview request does not match the approved repository-local workflow.")
        return project
    project_id = request.get("project_id", catalog.DEFAULT_PROJECT)
    project = catalog.resolve(project_id, repository)
    if request.get("project_id") and project != request.get("project"):
        raise ValueError("The catalog entry changed after submission. Review it and queue a new preview.")
    return project


def advance(run, config, previous, checkpoint, project):
    repository, revision = config["repository"], config["workflow_sha"]
    generated = config.get("workflow_mode") == "generated"
    workflow = GENERATED_WORKFLOW if generated else WORKFLOW
    request = run["request"]
    source = project["repository"]
    if request["repository"] != source or not re.fullmatch(r"[a-f0-9]{40}", request["commit"]):
        return {"stage": "blocked", "detail": f"Select a full commit SHA from {source}."}

    build_id = previous.get("github_run_id")
    if build_id is None:
        if previous["stage"] == "dispatching":
            return {
                "stage": "needs_review",
                "detail": "GitHub may have received the dispatch. Check Actions for the build before submitting again.",
            }
        if generated:
            revision = current_generated_revision(api, repository)
        else:
            check_workflow_revision(repository, revision)
        comparison = api(f"repos/{source}/compare/{request['commit']}...main?per_page=1")
        if comparison.get("status") not in {"ahead", "identical"}:
            return {"stage": "blocked", "detail": "The application commit must be reachable from the app's main branch."}

        started = time.time()
        pin = {"github_workflow_sha": revision} if generated else {}
        checkpoint({"stage": "dispatching", "github_started_at": started, **pin})
        inputs = {"app_commit": request["commit"]}
        if request.get("project_id") and not generated:
            inputs["project"] = request["project_id"]
        try:
            dispatch = api(f"repos/{repository}/actions/workflows/{workflow.rsplit('/', 1)[-1]}/dispatches", {
                "ref": "main", "inputs": inputs,
            })
        except ValueError:
            return {
                "stage": "needs_review",
                "detail": "Could not confirm the dispatch. Check Actions for the build and verify the worker's Actions write access.",
            }
        build_id = dispatch.get("workflow_run_id")
        if type(build_id) is not int or build_id < 1:
            return {"stage": "needs_review", "detail": "GitHub did not return a run ID. Check Actions before resubmitting."}
        return {
            "stage": "queued", "github_run_id": build_id, "github_started_at": started,
            "github_url": f"https://github.com/{repository}/actions/runs/{build_id}", **pin,
        }

    now = time.time()
    if "github_attempt" not in previous and now - previous["github_started_at"] > BUILD_TIMEOUT:
        return {"stage": "needs_review", "detail": "Timed out waiting for the recorded GitHub Actions run."}
    if now < previous.get("github_report_retry_at", 0):
        return previous
    try:
        build = api(f"repos/{repository}/actions/runs/{build_id}")
    except ValueError:
        return {
            "stage": previous["stage"],
            "detail": "Could not read the recorded GitHub Actions run. The worker will retry.",
        }
    if generated:
        revision = previous.get("github_workflow_sha", "")
        if not re.fullmatch(r"[a-f0-9]{40}", revision):
            raise ValueError("The recorded build is missing its approved workflow revision.")
    attempt = validate_run(build, build_id, repository, revision, **({"workflow": workflow} if generated else {}))
    if previous.get("github_attempt", attempt) != attempt:
        return {"stage": "needs_review", "detail": "The GitHub build was rerun after InfraPilot recorded its attempt."}
    if build.get("status") != "completed":
        return {"stage": "building" if build.get("status") == "in_progress" else "queued"}
    if "github_attempt" not in previous:
        previous["github_attempt"] = attempt
        checkpoint(previous)
    if build.get("conclusion") != "success":
        if build.get("conclusion") == "cancelled":
            return {"stage": "cancelled"}
        return {"stage": "build_failed", "detail": "The GitHub Actions build did not pass."}

    try:
        report, provenance = fetch_report(
            build_id, metadata=api, project=project, expected_attempt=attempt,
            **({"workflow_pin": (repository, revision, workflow)} if generated else {}),
        )
    except ReportDownloadUnavailable as error:
        retries = previous.get("github_report_retries", 0)
        if retries == len(REPORT_RETRY_DELAYS):
            return {"stage": "needs_review", "report_retry_exhausted": True,
                    "detail": f"{error} The worker exhausted the report download retries."}
        return {
            "stage": "retrying_report",
            "detail": f"{error} Retrying the report for GitHub run {build_id}.",
            "github_report_retries": retries + 1,
            "github_report_retry_at": time.time() + REPORT_RETRY_DELAYS[retries],
        }
    evidence = record_evidence(run["id"], report, provenance)
    return {"stage": "eligible" if evidence["decision"]["eligible"] else "blocked"}
