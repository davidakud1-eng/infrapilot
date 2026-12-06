import json
import re
import subprocess
from pathlib import Path

from psycopg.types.json import Jsonb

from infrapilot.db import connect

CHART = Path(__file__).parent / "chart"
NAMESPACE = "infrapilot-preview"


def command(*args, timeout=130):
    return subprocess.run(
        args, check=True, capture_output=True, text=True, timeout=timeout
    ).stdout


def validate_context(context):
    if not re.fullmatch(r"kind-[a-z0-9][a-z0-9-]*", context):
        raise ValueError("Choose an explicit local kind context, such as kind-infrapilot.")


def cluster_uid(context):
    return namespace_uid(context, "kube-system")


def namespace_uid(context, namespace):
    uid = command(
        "kubectl", "--context", context, "--request-timeout=10s",
        "get", "namespace", namespace, "-o", "jsonpath={.metadata.uid}",
        timeout=15,
    ).strip()
    if not uid:
        raise ValueError("Could not identify the Kubernetes namespace.")
    return uid


def deploy_preview(run_id, context):
    validate_context(context)
    with connect() as conn:
        run = conn.execute(
            "SELECT plan FROM runs WHERE id = %s AND status = 'planned'", (run_id,)
        ).fetchone()
    if run is None:
        raise ValueError("The run must be planned before deployment.")
    gate = run["plan"].get("release_gate") or {}
    if gate.get("source") != "local-simulation" or gate.get("outcome") != "pass":
        raise ValueError("Deployment blocked: the simulated release gate must pass.")

    release = f"preview-{run_id.hex}"
    target = {"context": context, "namespace": NAMESPACE, "release": release}
    target["cluster_uid"] = cluster_uid(context)
    with connect() as conn:
        lock_run(conn, run_id)
        claimed = conn.execute(
            """
            INSERT INTO preview_deployments (run_id, status, target)
            SELECT id, 'deploying', %s FROM runs WHERE id = %s AND status = 'planned'
              AND plan->'release_gate' = '{"source":"local-simulation","outcome":"pass"}'::jsonb
            ON CONFLICT (run_id) DO NOTHING RETURNING run_id
            """,
            (Jsonb(target), run_id),
        ).fetchone()
        conn.commit()
        if claimed is None:
            raise ValueError("A planned run without a deployment attempt is required.")

        step = "helm_install"
        try:
            command(
                "helm", "install", release, str(CHART),
                "--kube-context", context, "--namespace", NAMESPACE,
                "--create-namespace", "--wait", "--timeout", "120s",
                "--set-string", f"ownerRun={run_id}",
            )
            step = "rollout"
            wait_for_rollout(context, release)
            step = "http_check"
            check_endpoint(context, release)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            # Persist the stage and error type. Tool output may include cluster details.
            record_result(run_id, "failed", {"step": step, "error": type(error).__name__})
            raise

        record_result(run_id, "ready", {"rollout": "passed", "http_check": "passed"})
        return target


def lock_run(conn, run_id):
    row = conn.execute(
        "SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS locked", (str(run_id),)
    ).fetchone()
    if not row["locked"]:
        raise ValueError("Another process is already operating on this run.")


def wait_for_rollout(context, release):
    kubectl = ("kubectl", "--context", context, "--namespace", NAMESPACE)
    command(*kubectl, "rollout", "status", f"deployment/{release}", "--timeout=30s")


def check_endpoint(context, release):
    kubectl = ("kubectl", "--context", context, "--namespace", NAMESPACE)
    path = f"/api/v1/namespaces/{NAMESPACE}/services/{release}:http/proxy/"
    body = command(*kubectl, "--request-timeout=15s", "get", "--raw", path, timeout=20)
    if body.strip() != f"InfraPilot preview {release}":
        raise ValueError("The preview endpoint returned unexpected content.")


def recover_preview(run_id, context):
    validate_context(context)
    with connect() as conn:
        lock_run(conn, run_id)
        row = conn.execute(
            """
            SELECT target FROM preview_deployments
            WHERE run_id = %s AND status = 'deploying'
            """,
            (run_id,),
        ).fetchone()
        conn.commit()
        if row is None:
            raise ValueError("Recovery requires an interrupted deployment attempt.")
        target = row["target"]
        release = f"preview-{run_id.hex}"
        if (target.get("context"), target.get("namespace"), target.get("release")) != (
            context, NAMESPACE, release
        ):
            raise ValueError("Recovery context does not match the saved target.")

        try:
            if target.get("cluster_uid") != cluster_uid(context):
                raise ValueError("Cluster identity does not match the saved target.")
            flags = ("--kube-context", context, "--namespace", NAMESPACE)
            status = json.loads(command("helm", "status", release, *flags, "-o", "json"))
            if status.get("info", {}).get("status") != "deployed":
                raise ValueError("Helm has no completed deployment for this run.")
            values = json.loads(command("helm", "get", "values", release, *flags, "-o", "json"))
            if not isinstance(values, dict) or values.get("ownerRun") != str(run_id):
                raise ValueError("Helm release ownership could not be verified.")
            wait_for_rollout(context, release)
            check_endpoint(context, release)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            detail = type(error).__name__
            if isinstance(error, ValueError) and not isinstance(error, json.JSONDecodeError):
                detail = str(error)
            record_result(run_id, "deploying", {"recovery": "needs_review", "reason": detail})
            raise ValueError("Recovery needs review. See deployment.result in run status.") from error

        record_result(run_id, "ready", {"rollout": "passed", "http_check": "passed", "recovery": "verified"})
        return target


def record_result(run_id, status, result):
    with connect() as conn:
        conn.execute(
            """
            UPDATE preview_deployments SET status = %s, result = %s, updated_at = now(),
                expires_at = CASE WHEN %s = 'ready' AND (target->>'profile' IS DISTINCT FROM 'eks-java' OR target ? 'namespace_uid') THEN
                    now() + (runs.request->>'expires_in_hours')::int * interval '1 hour'
                END
            FROM runs WHERE preview_deployments.run_id = runs.id AND runs.id = %s
            """,
            (status, Jsonb(result), status, run_id),
        )
