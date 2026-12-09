"""Verify a previously built GitHub Actions image in a disposable kind cluster."""

import base64
import json
import os
import subprocess
import tempfile
from pathlib import Path
from urllib.error import URLError

import psycopg

from check_preview import CONTEXT, api_ready, cli, deployment, plan, require, wait_for
from infrapilot import preview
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


def browser(action, run_id, image):
    subprocess.run(
        ["node", "scripts/check_dashboard.cjs", action, run_id, image],
        check=True, timeout=90,
    )


def main():
    wait_for(initialize, (psycopg.OperationalError,))
    wait_for(api_ready, (URLError, TimeoutError))

    neighbor = plan("neighbor", "pass")
    cli("deploy-local", neighbor, "--context", CONTEXT)
    create_pull_secret()

    result = cli(
        "submit", "davidakud1-eng/dp-mywebapp", os.environ["INFRAPILOT_ACCEPTANCE_COMMIT"],
        "--key", "github-actions-preview",
    )
    run_id = json.loads(result.stdout)["id"]
    cli("worker", "--once")
    cli("fetch-github-actions-build", run_id, os.environ["INFRAPILOT_ACCEPTANCE_GITHUB_RUN"])
    state = json.loads(cli("status", run_id).stdout)
    evidence = state["build_evidence"]
    require(evidence["decision"]["eligible"], "GitHub Actions evidence is ineligible")
    require(evidence["provenance"]["source"] == "github-actions-api", "Unexpected evidence provenance")
    image = evidence["report"]["image"]
    image_repository = f"ghcr.io/{os.environ['INFRAPILOT_GITHUB_REPOSITORY'].lower()}-java-preview"
    target = ("--context", CONTEXT, "--namespace", preview.NAMESPACE)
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
    browser("ready", run_id, image)
    print(f"PASS: deployed {image} and opened the Java preview in Chromium", flush=True)

    browser("end", run_id, image)
    cli("worker", "--once", "--cleanup-context", CONTEXT, "--kind-ci-cleanup-namespace", preview.NAMESPACE)
    browser("cleaned", run_id, image)
    preview.check_endpoint(CONTEXT, deployment(neighbor)["target"]["release"])
    # The pull secret belongs to the operator and can serve other releases.
    preview.command("kubectl", *target, "get", "secret", PULL_SECRET, "-o", "name")
    print("PASS: removed only the ended preview and verified its URL returned HTTP 410", flush=True)


if __name__ == "__main__":
    main()
