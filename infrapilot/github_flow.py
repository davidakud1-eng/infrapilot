"""Dispatch and track the GitHub Actions build for a local preview."""

import json
import re
import subprocess
import time

from infrapilot import catalog
from infrapilot.evidence import record_evidence
from infrapilot.github_actions import (
    WORKFLOW, ReportDownloadUnavailable, approved_workflow, fetch_report, package_repository, validate_run,
)

BUILD_TIMEOUT = 40 * 60
REPORT_RETRY_DELAYS = (10, 20, 40)


def configuration(image_repository, image_pull_secret):
    repository, revision = approved_workflow()
    if image_repository is not None and image_repository != package_repository(repository):
        raise ValueError("Select the GHCR image repository for the approved workflow repository.")
    if image_pull_secret is not None and not re.fullmatch(
        r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", image_pull_secret,
    ):
        raise ValueError("Provide a registry pull secret name of at most 63 characters.")
    return {
        "repository": repository, "workflow_sha": revision, "image_pull_secret": image_pull_secret,
        "image_repository": package_repository(repository),
    }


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


def resolve_request(request, repository):
    project_id = request.get("project_id", catalog.DEFAULT_PROJECT)
    project = catalog.resolve(project_id, repository)
    if request.get("project_id") and project != request.get("project"):
        raise ValueError("The catalog entry changed after submission. Review it and queue a new preview.")
    return project


def advance(run, config, previous, checkpoint, project):
    repository, revision = config["repository"], config["workflow_sha"]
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
        branch = api(f"repos/{repository}/branches/main")
        if (branch.get("commit") or {}).get("sha") != revision:
            raise ValueError("The approved workflow SHA differs from main. Review main and update the worker configuration.")
        comparison = api(f"repos/{source}/compare/{request['commit']}...main?per_page=1")
        if comparison.get("status") not in {"ahead", "identical"}:
            return {"stage": "blocked", "detail": "The application commit must be reachable from the app's main branch."}

        started = time.time()
        checkpoint({"stage": "dispatching", "github_started_at": started})
        inputs = {"app_commit": request["commit"]}
        if request.get("project_id"):
            inputs["project"] = request["project_id"]
        try:
            dispatch = api(f"repos/{repository}/actions/workflows/{WORKFLOW.rsplit('/', 1)[-1]}/dispatches", {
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
            "github_url": f"https://github.com/{repository}/actions/runs/{build_id}",
        }

    now = time.time()
    if now - previous["github_started_at"] > BUILD_TIMEOUT:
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
    validate_run(build, build_id, repository, revision)
    if build.get("status") != "completed":
        return {"stage": "building" if build.get("status") == "in_progress" else "queued"}
    if build.get("conclusion") != "success":
        if build.get("conclusion") == "cancelled":
            return {"stage": "cancelled"}
        return {"stage": "build_failed", "detail": "The GitHub Actions build did not pass."}

    try:
        report, provenance = fetch_report(build_id, metadata=api, project=project)
    except ReportDownloadUnavailable as error:
        retries = previous.get("github_report_retries", 0)
        if retries == len(REPORT_RETRY_DELAYS):
            return {"stage": "needs_review", "detail": f"{error} The worker exhausted the report download retries."}
        return {
            "stage": "retrying_report",
            "detail": f"{error} Retrying the report for GitHub run {build_id}.",
            "github_report_retries": retries + 1,
            "github_report_retry_at": time.time() + REPORT_RETRY_DELAYS[retries],
        }
    evidence = record_evidence(run["id"], report, provenance)
    return {"stage": "eligible" if evidence["decision"]["eligible"] else "blocked"}
