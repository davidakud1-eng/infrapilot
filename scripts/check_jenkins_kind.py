"""Verify the AWS-free Jenkins-to-kind handoff."""

import json
import os
import time

from check_preview import CONTEXT, api_ready, cli, deployment, plan, require, wait_for
from infrapilot.cleanup import cleanup_one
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
    run = json.loads(cli("submit", repo, commit, "--key", "jenkins-java").stdout)["id"]
    cli("worker", "--once")

    deadline = time.monotonic() + 600
    while True:
        result = json.loads(cli("advance-jenkins", run).stdout)
        print(f"Jenkins stage: {result['stage']}", flush=True)
        if result["stage"] == "eligible":
            break
        require(time.monotonic() < deadline, "Jenkins build exceeded its time limit")
        time.sleep(4)

    image_repo = os.environ["INFRAPILOT_ACCEPTANCE_IMAGE"]
    cli("deploy-kind-ci", run, "--context", CONTEXT, "--namespace", NAMESPACE,
        "--image-repository", image_repo)
    status = json.loads(cli("status", run).stdout)
    require(status["deployment"]["status"] == "ready", "Java preview did not become ready")
    require(status["deployment"]["target"]["image"] == status["build_evidence"]["report"]["image"],
            "The deployed image and Jenkins evidence differ")

    with connect() as conn:
        conn.execute("UPDATE preview_deployments SET expires_at = now() WHERE run_id = %s", (UUID(run),))
    require(cleanup_one(CONTEXT, NAMESPACE), "Worker did not pick up expired release")
    require(deployment(run)["cleanup_status"] == "cleaned", "Java preview cleanup did not verify")
    check_endpoint(CONTEXT, deployment(neighbor)["target"]["release"])
    print("PASS: real Jenkins build, digest deployment, Java health and scoped cleanup", flush=True)


if __name__ == "__main__":
    main()
