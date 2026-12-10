import json
import subprocess

from infrapilot.db import connect
from infrapilot.preview import NAMESPACE, cluster_uid, command, namespace_uid


def cleanup_one(context, eks_namespace=None):
    profile, namespace = "local", NAMESPACE
    if eks_namespace:
        profile = "kind-ci" if context.startswith("kind-") else "eks-java"
        namespace = eks_namespace
    # Keep a session-level lock while Helm runs. A stopped worker releases
    # the lock through its database connection, so another worker can retry.
    with connect() as conn:
        candidates = conn.execute(
            """
            SELECT run_id, target FROM preview_deployments
            WHERE status = 'ready' AND target->>'context' = %s
              AND COALESCE(target->>'profile', 'local') = %s AND target->>'namespace' = %s
              AND expires_at <= now() AND cleanup_status <> 'cleaned'
              AND (cleanup_retry_after IS NULL OR cleanup_retry_after <= now())
            ORDER BY expires_at, run_id
            LIMIT 20
            """,
            (context, profile, namespace),
        ).fetchall()
        for deployment in candidates:
            run_id = deployment["run_id"]
            locked = conn.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS locked",
                (str(run_id),),
            ).fetchone()["locked"]
            if not locked:
                continue
            # Closing this connection releases the session lock on every exit.
            claimed = conn.execute(
                """
                UPDATE preview_deployments SET cleanup_status = 'cleaning',
                    cleanup_error = NULL, updated_at = now()
                WHERE run_id = %s AND cleanup_status <> 'cleaned'
                  AND (cleanup_retry_after IS NULL OR cleanup_retry_after <= now())
                RETURNING run_id
                """,
                (run_id,),
            ).fetchone()
            conn.commit()
            if claimed is None:
                return False

            try:
                remove_release(run_id, context, deployment["target"])
            except (OSError, subprocess.SubprocessError, ValueError) as error:
                detail = str(error) if isinstance(error, ValueError) else type(error).__name__
                record_cleanup(conn, run_id, "failed", detail)
            else:
                record_cleanup(conn, run_id, "cleaned", None)
            return True
    return False


def remove_release(run_id, context, target):
    release = f"preview-{run_id.hex}"
    namespace = target.get("namespace")
    if target.get("context") != context or target.get("release") != release:
        raise ValueError("Recorded target does not match the preview's release.")
    resources = [f"deployment/{release}", f"service/{release}"]
    if target.get("profile") in {"eks-java", "kind-ci"}:
        if target.get("namespace_uid") != namespace_uid(context, namespace):
            raise ValueError("Namespace identity differs from the recorded deployment target.")
    else:
        if namespace != NAMESPACE or target.get("cluster_uid") != cluster_uid(context):
            raise ValueError("Local cluster identity differs from the recorded deployment target.")
        resources.append(f"configmap/{release}")

    helm_target = ("--kube-context", context, "--namespace", namespace)
    try:
        values = json.loads(command("helm", "get", "values", release, *helm_target, "-o", "json"))
    except subprocess.CalledProcessError as error:
        # An earlier attempt can have removed Helm's release record already.
        # Still verify that Kubernetes resources are gone below.
        lines = (error.stderr or "").strip().splitlines()
        if error.returncode != 1 or not lines or lines[-1] != "Error: release: not found":
            raise
    else:
        if not isinstance(values, dict) or values.get("ownerRun") != str(run_id):
            raise ValueError("Helm release ownership could not be verified.")
        command("helm", "uninstall", release, *helm_target, "--wait", "--timeout", "90s")

    remaining = command(
        "kubectl", "--context", context, "--namespace", namespace,
        "--request-timeout=15s", "get", *resources, "--ignore-not-found", "-o", "name", timeout=20,
    )
    if remaining.strip():
        raise ValueError("Preview resources remain. Inspect the recorded release before retrying.")


def record_cleanup(conn, run_id, status, detail):
    conn.execute(
        """
        UPDATE preview_deployments SET cleanup_status = %s, cleanup_error = %s,
            cleanup_retry_after = CASE WHEN %s = 'failed' THEN now() + interval '1 minute' END,
            updated_at = now()
        WHERE run_id = %s
        """,
        (status, detail, status, run_id),
    )
