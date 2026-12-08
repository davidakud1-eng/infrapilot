"""Exercise the local milestone against a freshly created kind cluster."""

import json
import os
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen
from uuid import UUID

import psycopg

from infrapilot import preview
from infrapilot.db import connect, initialize

CONTEXT = os.environ["INFRAPILOT_ACCEPTANCE_CONTEXT"]


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def wait_for(probe, errors):
    deadline = time.monotonic() + 30
    while True:
        try:
            return probe()
        except errors:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.5)


def cli(*args, expected_code=0):
    result = subprocess.run(
        [sys.executable, "-m", "infrapilot.cli", *args],
        capture_output=True, text=True, timeout=180,
    )
    require(
        result.returncode == expected_code,
        f"{args} exited {result.returncode} (expected {expected_code})\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}",
    )
    return result


def plan(name, outcome):
    args = ("submit", "example/payments", "a" * 40, "--key", name)
    run_id = json.loads(cli(*args).stdout)["id"]
    require(json.loads(cli(*args).stdout)["id"] == run_id, "Duplicate request created a run")
    cli("worker", "--once", "--demo-gate", outcome)
    return run_id


def deployment(run_id):
    return json.loads(cli("status", run_id).stdout)["deployment"]


def interrupt_after_install(run_id):
    actual_command = preview.command

    def run_then_interrupt(*args, **kwargs):
        output = actual_command(*args, **kwargs)
        if args[:2] == ("helm", "install"):
            raise KeyboardInterrupt
        return output

    preview.command = run_then_interrupt
    try:
        preview.deploy_preview(UUID(run_id), CONTEXT)
    except KeyboardInterrupt:
        pass
    finally:
        preview.command = actual_command


def api_ready():
    with urlopen(os.environ["INFRAPILOT_API_URL"] + "/openapi.json", timeout=2):
        pass


def main():
    wait_for(initialize, (psycopg.OperationalError,))
    wait_for(api_ready, (URLError, TimeoutError))

    blocked = plan("blocked", "fail")
    result = cli("deploy-local", blocked, "--context", CONTEXT, expected_code=1)
    require("Deployment blocked" in result.stderr, result.stderr)
    require(deployment(blocked) is None, "Blocked request started deployment")
    print("PASS: required release gate blocked deployment", flush=True)

    neighbor = plan("neighbor", "pass")
    cli("deploy-local", neighbor, "--context", CONTEXT)
    require(deployment(neighbor)["status"] == "ready", "Neighbor failed verification")
    cli("deploy-local", neighbor, "--context", CONTEXT, expected_code=1)
    print("PASS: verified live preview and rejected duplicate deployment", flush=True)

    recovered = plan("recovered", "pass")
    interrupt_after_install(recovered)
    require(deployment(recovered)["status"] == "deploying", "Interrupted run lost its attempt")
    cli("recover-local", recovered, "--context", CONTEXT)
    state = deployment(recovered)
    require(state["status"] == "ready", "Recovery did not verify the live release")
    require(state["result"]["recovery"] == "verified", "Recovery evidence is missing")
    print("PASS: recovered an existing release after interruption", flush=True)

    # Advance only this run's expiry in the disposable database.
    with connect() as conn:
        conn.execute("UPDATE preview_deployments SET expires_at = now() WHERE run_id = %s", (recovered,))
    cli("worker", "--once", "--cleanup-context", CONTEXT)
    state = deployment(recovered)
    require(state["cleanup_status"] == "cleaned", f"Cleanup did not verify removal: {state}")
    target = deployment(neighbor)["target"]
    preview.wait_for_rollout(CONTEXT, target["release"])
    preview.check_endpoint(CONTEXT, target["release"])
    print("PASS: cleaned the expired release and verified its neighbor still responds", flush=True)


if __name__ == "__main__":
    main()
