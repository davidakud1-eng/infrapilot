"""Advance explicitly opted-in CI previews."""

import os
import re
import subprocess

from psycopg.types.json import Jsonb

from infrapilot.catalog import jenkins_project
from infrapilot.cleanup import cleanup_one
from infrapilot.db import bound_worker, connect
from infrapilot.eks import deploy_eks, recover_eks, validate_local_api
from infrapilot.evidence import IMAGE_REF
from infrapilot.jenkins_flow import advance_jenkins
from infrapilot.preflight import validate_target
from infrapilot.preview import namespace_uid, validate_context
from infrapilot.preview_setups import verify_worker, worker_configuration
from infrapilot.worker import run_once

TERMINAL_STAGES = ("ready", "blocked", "cancelled", "build_failed", "needs_review", "deployment_failed")


def validate_configuration(context, namespace):
    validate_context(context)
    validate_target(context, namespace)


def tick_preview(context, namespace, image_repository, *, github=None, eks=None, jenkins=None, setup=None):
    profile, config = worker_configuration(context, namespace, image_repository, github=github, eks=eks, jenkins=jenkins)
    if jenkins is not None:
        validate_local_api(context)
    if setup is not None:
        verify_worker(setup, profile, config)
    setup_id = setup["id"] if setup else None
    with bound_worker(setup_id):
        advance_queue(profile, config, github=github is not None, kind_ci=eks is None, setup_id=setup_id)


def advance_queue(profile, config, *, github, kind_ci, setup_id):
    context, namespace = config["context"], config["namespace"]
    if config.get("namespace_uid") and namespace_uid(context, namespace) != config["namespace_uid"]:
        raise ValueError("The Kubernetes namespace identity changed. Review the worker target.")

    repository = config.get("jenkins_repository") if setup_id or profile == "jenkins-kind-connected" else None
    project_id = config.get("project_id") if github else None
    generated_kind = profile == "github-actions-kind" and config.get("workflow_mode") == "generated"
    workflow_filter = str(generated_kind).lower() if profile == "github-actions-kind" else None
    target = {key: value for key, value in config.items() if key != "jenkins_token_file"}
    lock_key = {"jenkins-kind": 1, "github-actions-kind": 2, "jenkins-eks": 3,
                "github-actions-eks": 4, "jenkins-kind-connected": 5}[profile]
    with connect() as conn:
        # A distinct lock from the per-run deploy/recovery lock.
        lock = (conn.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 117649)) AS acquired", (str(setup_id),))
                if setup_id else conn.execute("SELECT pg_try_advisory_lock(117649, %s) AS acquired", (lock_key,)))
        if not lock.fetchone()["acquired"]:
            return
        conn.commit()
        options = {key: config[key] for key in ("release_policy", "preview_job_name") if key in config}
        if repository:
            options["repository"] = repository
        if project_id:
            options["project_id"] = project_id
        if generated_kind:
            options["generated_workflow"] = True
        if setup_id:
            options["setup_id"] = setup_id
        run_once(profile=profile, **options)
        cleanup_one(context, namespace)
        run = conn.execute(
            """
            SELECT runs.id, runs.request, runs.plan, runs.automation, deployment.status AS deployment_status
            FROM runs LEFT JOIN preview_deployments AS deployment ON deployment.run_id = runs.id
            WHERE runs.status = 'planned' AND runs.request->>'profile' = %s
              AND runs.setup_id IS NOT DISTINCT FROM %s::uuid
              AND (%s::text IS NULL OR runs.request->>'repository' = %s)
              AND (%s::text IS NULL OR runs.request->>'project_id' = %s)
              AND (%s::text IS NULL OR COALESCE(runs.request->>'generated_workflow', 'false') = %s)
              AND NOT (COALESCE(runs.automation->>'stage', '') = ANY(%s))
            ORDER BY runs.updated_at, runs.id LIMIT 1
            """,
            (profile, setup_id, repository, repository, project_id, project_id, workflow_filter, workflow_filter, list(TERMINAL_STAGES)),
        ).fetchone()
        conn.commit()
        if run is None:
            return
        previous = run["automation"] or {}
        if previous.get("target", target) != target:
            save_stage(conn, run["id"], previous["target"], {
                **previous, "stage": "needs_review", "detail": "The configured worker target changed.",
            })
            return
        previous = previous or {"stage": "planning_complete"}

        def checkpoint(result):
            # Keep the receipt and dispatch timestamp through deployment and recovery.
            durable_fields = (
                "github_run_id", "github_url", "github_started_at", "github_workflow_sha", "jenkins_image_repository",
                "github_report_retries", "github_report_retry_at", "github_attempt",
            )
            for key in durable_fields:
                if key in previous and key not in result:
                    result[key] = previous[key]
            save_stage(conn, run["id"], target, result)

        checkpoint(previous)
        try:
            result = advance_preview(run, config, previous, checkpoint, github=github, kind_ci=kind_ci)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            detail = str(error) if isinstance(error, ValueError) else type(error).__name__
            result = {"stage": "needs_review", "detail": detail}
        checkpoint(result)


def advance_preview(run, config, previous, checkpoint, *, github, kind_ci=True):
    run_id = run["id"]
    context, namespace = config["context"], config["namespace"]
    connected_jenkins = not github and (not kind_ci or "jenkins_repository" in config)
    if connected_jenkins and run["request"]["repository"] != config["jenkins_repository"]:
        raise ValueError("The request repository does not match the approved Jenkins job.")
    if connected_jenkins and (run.get("plan") or {}).get("release_policy") != config.get("release_policy"):
        raise ValueError("The reviewed release policy changed. Queue a new preview for this policy.")
    if connected_jenkins and (run.get("plan") or {}).get("preview_job_name") != config.get("preview_job_name"):
        raise ValueError("The approved Jenkins preview job changed. Queue a new preview for this job.")
    status = run["deployment_status"]
    if status == "ready":
        return {"stage": "ready"}
    if status == "failed":
        return {"stage": "deployment_failed"}
    if status == "deploying":
        recover_eks(run_id, context, namespace, kind_ci=kind_ci)
        return {"stage": "ready"}

    deploy_options = {}
    image_repository = config["image_repository"]
    if github:
        from infrapilot.github_flow import advance, resolve_request

        if config.get("project_id") and run["request"].get("project_id") != config["project_id"]:
            raise ValueError("The request does not match the approved GitHub Actions project.")
        project = resolve_request(run["request"], config["repository"],
                                  **({"generated": True} if config.get("workflow_mode") == "generated" else {}))
        # Resume from the deployment checkpoint with the saved evidence.
        result = previous if previous["stage"] == "deploying" else advance(
            run, config, previous, checkpoint, project,
        )
        deploy_options = {
            "provider": "github-actions", "image_pull_secret": config["image_pull_secret"],
            "port": project["port"], "health_path": project["health_path"],
        }
        image_repository = project["image_repository"]
        if not kind_ci or config.get("namespace_uid"):
            deploy_options["expected_namespace_uid"] = config["namespace_uid"]
    else:
        project = jenkins_project(run["request"])
        if project:
            setting = project["image_repository_env"]
            image_repository = os.environ.get(setting, "")
            if not re.fullmatch(IMAGE_REF, f"{image_repository}@sha256:{'0' * 64}"):
                raise ValueError(f"Configure the approved image repository in {setting}.")
            if previous.get("jenkins_image_repository", image_repository) != image_repository:
                raise ValueError("The approved Jenkins image repository changed after submission.")
            previous["jenkins_image_repository"] = image_repository
            checkpoint(previous)
            deploy_options = {"port": project["port"], "health_path": project["health_path"]}
        elif not image_repository:
            raise ValueError("Provide --image-repository for a legacy Jenkins request.")
        if connected_jenkins:
            deploy_options.update(
                approved_jenkins_job=config["jenkins_job"], expected_namespace_uid=config["namespace_uid"],
            )
        connection = {}
        if connected_jenkins and "jenkins_token_file" in config:
            connection["token_file"] = config["jenkins_token_file"]
        if connected_jenkins and "jenkins_url" in config:
            connection["repository"] = config["jenkins_repository"]
        result = advance_jenkins(run_id, catalog_job=project is not None, **connection)
    if result["stage"] not in {"eligible", "deploying"}:
        return result

    checkpoint({"stage": "deploying"})
    try:
        deploy_eks(run_id, context, namespace, image_repository, kind_ci=kind_ci, **deploy_options)
    except (ValueError, OSError, subprocess.SubprocessError):
        with connect() as conn:
            row = conn.execute(
                "SELECT status FROM preview_deployments WHERE run_id = %s", (run_id,)
            ).fetchone()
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
