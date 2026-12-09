"""Read the homepage of a ready preview through its recorded kind Service."""

import subprocess
from datetime import datetime, timezone

from fastapi import HTTPException

from infrapilot.db import connect
from infrapilot.preflight import validate_target
from infrapilot.preview import NAMESPACE, cluster_uid, command, namespace_uid, validate_context

NO_CACHE = {"Cache-Control": "no-store"}


def read_preview(run_id):
    with connect() as conn:
        deployment = conn.execute(
            """
            SELECT target, expires_at, cleanup_status FROM preview_deployments
            WHERE run_id = %s AND status = 'ready'
            """,
            (run_id,),
        ).fetchone()
    if deployment is None or deployment["target"].get("profile", "local") not in {"local", "kind-ci"}:
        raise HTTPException(404, "No local preview is available for this run.", headers=NO_CACHE)
    expiry = deployment["expires_at"]
    if deployment["cleanup_status"] != "pending" or expiry is None or expiry <= datetime.now(timezone.utc):
        raise HTTPException(410, "This preview has expired.", headers=NO_CACHE)

    target = deployment["target"]
    release = f"preview-{run_id.hex}"
    context, namespace = target.get("context", ""), target.get("namespace", "")
    try:
        validate_context(context)
        validate_target(context, namespace)
        if target.get("release") != release:
            raise ValueError("Unexpected release name.")
        if target.get("profile") == "kind-ci":
            matches = target.get("namespace_uid") == namespace_uid(context, namespace)
        else:
            matches = namespace == NAMESPACE and target.get("cluster_uid") == cluster_uid(context)
        if not matches:
            raise ValueError("Preview target identity changed.")
        path = f"/api/v1/namespaces/{namespace}/services/{release}:http/proxy/"
        body = command(
            "kubectl", "--context", context, "--request-timeout=8s", "get", "--raw", path,
            timeout=10,
        )
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        raise HTTPException(503, "The local preview cannot be reached.", headers=NO_CACHE) from error
    if expiry <= datetime.now(timezone.utc):
        raise HTTPException(410, "This preview has expired.", headers=NO_CACHE)
    return body
