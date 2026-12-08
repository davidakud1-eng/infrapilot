"""Verify the AWS-free Jenkins-to-kind handoff."""

import json
import os
import subprocess
import sys
import time

from check_preview import CONTEXT, api_ready, cli, deployment, plan, require, wait_for
from infrapilot.db import connect, initialize
from urllib.error import URLError
from infrapilot.preview import check_endpoint
from uuid import UUID

import psycopg

NAMESPACE = "infrapilot-preview"


def main():
    wait_for(initialize, (psycopg.OperationalError,))
    wait_for(api_ready, (URLError, TimeoutError))
    neighbor = plan("jenkins-neighbor", "pass")
    cli("deploy-local", neighbor, "--context", CONTEXT)
    commit = os.environ["INFRAPILOT_ACCEPTANCE_COMMIT"]
    repo = os.environ["INFRAPILOT_JENKINS_REPOSITORY"]
    run = json.loads(cli(
        "submit", repo, commit, "--profile", "jenkins-kind", "--key", "jenkins-java"
    ).stdout)["id"]
    worker = (
        "worker-jenkins-kind", "--context", CONTEXT, "--namespace", NAMESPACE,
        "--image-repository", os.environ["INFRAPILOT_ACCEPTANCE_IMAGE"],
    )

    # The first process exits after submission. The next one resumes the saved run.
    cli(*worker, "--once")
    queued = json.loads(cli("status", run).stdout)
    require(queued["automation"]["stage"] == "queued", f"Build was not queued: {queued}")
    receipt = queued["jenkins_submission"]["queue_url"]
    process = subprocess.Popen([sys.executable, "-m", "infrapilot.cli", *worker])
    try:
        status = wait_for_stage(run, process)
        require(status["jenkins_submission"]["queue_url"] == receipt, "Queue receipt changed after restart")
        require(status["deployment"]["target"]["image"] == status["build_evidence"]["report"]["image"],
                "The deployed image and Jenkins evidence differ")
        with connect() as conn:
            conn.execute("UPDATE preview_deployments SET expires_at = now() WHERE run_id = %s", (UUID(run),))
        deadline = time.monotonic() + 30
        while deployment(run)["cleanup_status"] != "cleaned":
            require(process.poll() is None and time.monotonic() < deadline,
                    "Worker did not verify expiry cleanup")
            time.sleep(2)
    finally:
        process.terminate()
        process.wait(timeout=10)
    check_endpoint(CONTEXT, deployment(neighbor)["target"]["release"])
    print("PASS: real Jenkins build, digest deployment, Java health and scoped cleanup", flush=True)


def wait_for_stage(run, process):
    deadline = time.monotonic() + 600
    while True:
        status = json.loads(cli("status", run).stdout)
        stage = status["automation"]["stage"]
        print(f"Preview stage: {stage}", flush=True)
        if stage == "ready":
            require(status["deployment"]["status"] == "ready", "Java preview did not become ready")
            return status
        require(stage not in {"blocked", "cancelled", "build_failed", "needs_review", "deployment_failed"},
                f"Preview stopped: {status}")
        require(process.poll() is None and time.monotonic() < deadline, "Worker exited or timed out")
        time.sleep(4)


if __name__ == "__main__":
    main()
