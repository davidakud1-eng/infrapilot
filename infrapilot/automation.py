"""Advance explicitly opted-in Jenkins-to-kind preview runs."""

import subprocess

from psycopg.types.json import Jsonb

from infrapilot.cleanup import cleanup_one
from infrapilot.db import connect
from infrapilot.eks import deploy_eks, recover_eks
from infrapilot.jenkins_flow import advance_jenkins
from infrapilot.preflight import validate_target
from infrapilot.preview import validate_context
from infrapilot.worker import run_once

TERMINAL_STAGES = ("ready", "blocked", "cancelled", "build_failed", "needs_review", "deployment_failed")


def validate_configuration(context, namespace):
    validate_context(context)
    validate_target(context, namespace)


def tick_preview(context, namespace, image_repository):
    config = {"context": context, "namespace": namespace, "image_repository": image_repository}
    with connect() as conn:
        # A distinct lock from the per-run deploy/recovery lock.
        if not conn.execute("SELECT pg_try_advisory_lock(117649, 1) AS acquired").fetchone()["acquired"]:
            return
        conn.commit()
        run_once(profile="jenkins-kind")
        cleanup_one(context, namespace)
        run = conn.execute(
            """
            SELECT runs.id, runs.automation, deployment.status AS deployment_status
            FROM runs LEFT JOIN preview_deployments AS deployment ON deployment.run_id = runs.id
            WHERE runs.status = 'planned' AND runs.request->>'profile' = 'jenkins-kind'
              AND NOT (COALESCE(runs.automation->>'stage', '') = ANY(%s))
            ORDER BY runs.updated_at, runs.id LIMIT 1
            """,
            (list(TERMINAL_STAGES),),
        ).fetchone()
        conn.commit()
        if run is None:
            return
        previous = run["automation"] or {}
        if previous.get("target", config) != config:
            save_stage(conn, run["id"], previous["target"], {
                "stage": "needs_review", "detail": "The configured worker target changed.",
            })
            return
        save_stage(conn, run["id"], config, previous or {"stage": "planning_complete"})
        try:
            result = advance_preview(conn, run, config)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            detail = str(error) if isinstance(error, ValueError) else type(error).__name__
            result = {"stage": "needs_review", "detail": detail}
        save_stage(conn, run["id"], config, result)


def advance_preview(conn, run, config):
    run_id = run["id"]
    context, namespace = config["context"], config["namespace"]
    status = run["deployment_status"]
    if status == "ready":
        return {"stage": "ready"}
    if status == "failed":
        return {"stage": "deployment_failed"}
    if status == "deploying":
        recover_eks(run_id, context, namespace, kind_ci=True)
        return {"stage": "ready"}

    result = advance_jenkins(run_id)
    if result["stage"] != "eligible":
        return result

    save_stage(conn, run_id, config, {"stage": "deploying"})
    try:
        deploy_eks(run_id, context, namespace, config["image_repository"], kind_ci=True)
    except (ValueError, OSError, subprocess.SubprocessError):
        row = conn.execute(
            "SELECT status FROM preview_deployments WHERE run_id = %s", (run_id,)
        ).fetchone()
        conn.commit()
        if row and row["status"] == "failed":
            return {"stage": "deployment_failed"}
        raise
    return {"stage": "ready"}


def save_stage(conn, run_id, config, result):
    conn.execute(
        "UPDATE runs SET automation = %s, updated_at = now() WHERE id = %s",
        (Jsonb({**result, "target": config}), run_id),
    )
    conn.commit()
