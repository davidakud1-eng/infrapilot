"""Verify the AWS-free Jenkins-to-kind handoff."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from check_preview import CONTEXT, api_ready, cli, deployment, plan, require, wait_for
from infrapilot.db import initialize
from urllib.error import URLError
from infrapilot.preview import check_endpoint

import psycopg

NAMESPACE = "infrapilot-preview"


def main():
    wait_for(initialize, (psycopg.OperationalError,))
    wait_for(api_ready, (URLError, TimeoutError))
    neighbor = plan("jenkins-neighbor", "pass")
    cli("deploy-local", neighbor, "--context", CONTEXT)
    run = browser("submit").strip()
    print(f"Preview submitted in browser: {run}", flush=True)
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
        image = status["deployment"]["target"]["image"]
        browser("ready", run, image)
        browser("end", run, image)
        require(deployment(run)["end_requested_at"], "Dashboard did not record the end request")
        check_endpoint(CONTEXT, deployment(neighbor)["target"]["release"])
        deadline = time.monotonic() + 30
        while deployment(run)["cleanup_status"] != "cleaned":
            require(process.poll() is None and time.monotonic() < deadline,
                    "Worker did not verify requested cleanup")
            time.sleep(2)
        browser("cleaned", run, image)
    finally:
        process.terminate()
        process.wait(timeout=10)
    check_endpoint(CONTEXT, deployment(neighbor)["target"]["release"])
    print("PASS: browser submit, real Jenkins build, digest deployment, Java health and scoped browser-requested cleanup", flush=True)


def browser(*args):
    script = Path(__file__).with_name("check_dashboard.cjs")
    result = subprocess.run(
        ["node", str(script), *args], capture_output=True, text=True, timeout=60,
    )
    require(result.returncode == 0, f"Dashboard check failed ({args[0]}): {result.stderr}")
    return result.stdout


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
