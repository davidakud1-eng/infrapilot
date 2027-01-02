"""Verify automated or prebuilt GitHub Actions previews on disposable kind."""

import base64
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from uuid import UUID
from urllib.error import URLError

import psycopg

from check_preview import CONTEXT, api_ready, cli, deployment, plan, require, wait_for
from infrapilot import catalog, preview
from infrapilot.db import initialize

PULL_SECRET = "github-packages"


def create_pull_secret():
    credentials = f"{os.environ['GITHUB_ACTOR']}:{os.environ['GH_TOKEN']}"
    auth = base64.b64encode(credentials.encode()).decode()
    with tempfile.TemporaryDirectory() as directory:
        config = Path(directory) / "config.json"
        config.write_text(json.dumps({"auths": {"ghcr.io": {"auth": auth}}}), encoding="utf-8")
        preview.command(
            "kubectl", "--context", CONTEXT, "--namespace", preview.NAMESPACE,
            "create", "secret", "generic", PULL_SECRET,
            "--type=kubernetes.io/dockerconfigjson", f"--from-file=.dockerconfigjson={config}",
        )


def browser(action, *args, clip=None, commit=None):
    env = os.environ.copy()
    folder = env.get("INFRAPILOT_DEMO_DIR")
    if folder and clip:
        env["INFRAPILOT_DEMO_CLIP"] = str(Path(folder) / (clip + ".webm"))
    if commit:
        env["INFRAPILOT_ACCEPTANCE_COMMIT"] = commit
    return subprocess.run(
        ["node", "scripts/check_dashboard.cjs", action, *args],
        env=env, capture_output=action == "submit-github-actions",
        text=True, check=True, timeout=90,
    )


def read_status(run):
    return json.loads(cli("status", run).stdout)


def automate(target, project_id, commit):
    clip = "01-queue-dp" if project_id == "dp-mywebapp" else "02-queue-status"
    result = browser("submit-github-actions", project_id, clip=clip, commit=commit)
    run = str(UUID(result.stdout.strip()))
    worker = (
        "worker-github-actions-kind", *target,
        "--image-pull-secret", PULL_SECRET, "--once",
    )
    cli(*worker)
    queued = read_status(run)
    require(queued["request"]["project_id"] == project_id, "Incorrect catalog project")
    dispatched = queued["automation"]
    require(dispatched["stage"] == "queued", f"Dispatch did not queue a build: {dispatched}")
    receipt = dispatched["github_run_id"]
    print(f"PASS: {project_id} preview {run} triggered GitHub Actions run {receipt}", flush=True)

    deadline = time.monotonic() + 42 * 60
    while time.monotonic() < deadline:
        # Each tick uses a fresh worker process to exercise durable resumption.
        cli(*worker)
        state = read_status(run)
        stage = state["automation"]["stage"]
        require(state["automation"]["github_run_id"] == receipt, "The GitHub run ID changed after restart")
        require(
            stage not in {"blocked", "cancelled", "build_failed", "needs_review", "deployment_failed"},
            f"Preview did not reach ready: {state['automation']}",
        )
        if stage == "ready":
            evidence = state["build_evidence"]
            require(evidence["provenance"]["source"] == "github-actions-api", "Unexpected evidence provenance")
            require(evidence["decision"]["eligible"], "GitHub Actions evidence is ineligible")
            require(state["deployment"]["status"] == "ready", "Deployment failed verification")
            project = catalog.resolve(project_id)
            image = evidence["report"]["image"]
            require(image.split("@")[0] == project["image_repository"], "Incorrect project image repository")
            require(state["deployment"]["target"]["image"] == image, "Deployed image mismatch")
            require(state["deployment"]["target"]["health_path"] == project["health_path"], "Incorrect health path")
            print(f"PASS: restarted worker deployed the verified image from GitHub Actions run {receipt}", flush=True)
            return run, evidence["report"]["image"]
        time.sleep(8)
    raise RuntimeError(f"Preview timed out while tracking GitHub Actions run {receipt}")


def deploy_prebuilt(target, image_repository, build_id):
    result = cli(
        "submit", "davidakud1-eng/dp-mywebapp", os.environ["INFRAPILOT_ACCEPTANCE_COMMIT"],
        "--key", "github-actions-preview",
    )
    run_id = json.loads(result.stdout)["id"]
    cli("worker", "--once")
    cli("fetch-github-actions-build", run_id, build_id)
    state = read_status(run_id)
    evidence = state["build_evidence"]
    require(evidence["decision"]["eligible"], "GitHub Actions evidence is ineligible")
    require(evidence["provenance"]["source"] == "github-actions-api", "Unexpected evidence provenance")
    image = evidence["report"]["image"]
    deploy = ("deploy-kind-github-actions", run_id, *target)

    result = cli("deploy-kind-ci", run_id, *target, "--image-repository", image_repository, expected_code=1)
    require("verified jenkins evidence" in result.stderr, result.stderr)
    result = cli(*deploy, "--image-repository", "ghcr.io/example/other", expected_code=1)
    require("outside the approved image repository" in result.stderr, result.stderr)
    require(deployment(run_id) is None, "A rejected request created a deployment attempt")
    print("PASS: rejected another provider and an unapproved image repository", flush=True)

    cli(*deploy, "--image-repository", image_repository, "--image-pull-secret", PULL_SECRET)
    deployed = deployment(run_id)
    require(deployed["status"] == "ready", f"Deployment failed verification: {deployed}")
    require(deployed["target"]["image"] == image, "Deployment recorded a different image")
    return run_id, image


def main():
    wait_for(initialize, (psycopg.OperationalError,))
    wait_for(api_ready, (URLError, TimeoutError))

    neighbor = plan("neighbor", "pass")
    cli("deploy-local", neighbor, "--context", CONTEXT)
    create_pull_secret()

    image_repository = f"ghcr.io/{os.environ['INFRAPILOT_GITHUB_REPOSITORY'].lower()}-java-preview"
    target = ("--context", CONTEXT, "--namespace", preview.NAMESPACE)
    build_id = os.environ.get("INFRAPILOT_ACCEPTANCE_GITHUB_RUN")
    if build_id:
        run_id, image = deploy_prebuilt(target, image_repository, build_id)
    else:
        run_id, image = automate(target, "dp-mywebapp", os.environ["INFRAPILOT_ACCEPTANCE_COMMIT"])
        status_run, status_image = automate(target, "catalog-status", os.environ["INFRAPILOT_GITHUB_WORKFLOW_SHA"])
        browser("ready", status_run, status_image, "InfraPilot Status", clip="03-open-status")
    browser("ready", run_id, image, clip="04-open-dp")
    print(f"PASS: deployed {image} and opened the Java preview in Chromium", flush=True)

    browser("end", run_id, image, clip="05-end-dp")
    cli("worker", "--once", "--cleanup-context", CONTEXT, "--kind-ci-cleanup-namespace", preview.NAMESPACE)
    browser("cleaned", run_id, image, clip="06-cleaned-dp")
    if not build_id:
        browser("ready", status_run, status_image, "InfraPilot Status", clip="07-status-still-live")
        print(f"PASS: catalog-status {status_run} stayed healthy on {status_image} after ending DP", flush=True)
        browser("end", status_run, status_image)
        cli("worker", "--once", "--cleanup-context", CONTEXT, "--kind-ci-cleanup-namespace", preview.NAMESPACE)
        browser("cleaned", status_run, status_image)
        print("PASS: cleaned catalog-status and verified HTTP 410", flush=True)
    preview.check_endpoint(CONTEXT, deployment(neighbor)["target"]["release"])
    # The pull secret belongs to the operator and can serve other releases.
    preview.command("kubectl", *target, "get", "secret", PULL_SECRET, "-o", "name")
    print("PASS: verified DP cleanup and HTTP 410, neighbor health and pull secret retention", flush=True)


if __name__ == "__main__":
    main()
