"""Record one Jenkins submission intent before making the external request."""

import os

from infrapilot.catalog import jenkins_project
from infrapilot.db import connect, require_setup
from infrapilot.jenkins import enqueue_build, jenkins_settings


def resolved_job(run, project):
    if run["request"].get("profile") in {"jenkins-eks", "jenkins-kind-connected"}:
        name = (run.get("plan") or {}).get("preview_job_name")
        if name:
            return name
    return project["job"] if project else None


def run_settings(run_id, *, token_file=None):
    with connect() as conn:
        run = conn.execute("SELECT request, plan FROM runs WHERE id = %s", (run_id,)).fetchone()
    if run is None:
        raise ValueError("Unknown InfraPilot run.")
    project = jenkins_project(run["request"])
    return jenkins_settings(resolved_job(run, project), **({"token_file": token_file} if token_file else {}))


def start_jenkins(run_id, *, token_file=None, repository=None):
    with connect() as conn:
        run = conn.execute(
            "SELECT request, plan, setup_id FROM runs WHERE id = %s AND status = 'planned' FOR UPDATE",
            (run_id,),
        ).fetchone()
        if run is None:
            raise ValueError("A planned run is required to start a Jenkins build.")
        require_setup(run)
        project = jenkins_project(run["request"])
        base, job_url, auth = jenkins_settings(resolved_job(run, project), **({"token_file": token_file} if token_file else {}))
        approved_repository = project["repository"] if project else (
            repository or os.environ.get("INFRAPILOT_JENKINS_REPOSITORY", "")
        )
        if run["request"]["repository"] != approved_repository:
            raise ValueError("The run repository does not match the configured Jenkins job.")
        existing = conn.execute(
            "SELECT status, queue_url, job_url FROM jenkins_submissions WHERE run_id = %s", (run_id,)
        ).fetchone()
        if existing:
            if existing["status"] == "queued" and existing["job_url"] == job_url:
                return {"status": existing["status"], "queue_url": existing["queue_url"]}
            raise ValueError("A submission already exists. Inspect the Jenkins queue before proceeding.")
        if conn.execute("SELECT 1 FROM ci_evidence WHERE run_id = %s", (run_id,)).fetchone():
            raise ValueError("Build evidence is already recorded for this run.")
        conn.execute(
            """
            INSERT INTO jenkins_submissions (run_id, status, job_url)
            VALUES (%s, 'submitting', %s)
            """,
            (run_id, job_url),
        )

    # The committed intent survives a crash or timeout during the POST.
    try:
        queue_url = enqueue_build(base, job_url, auth, run_id, run["request"]["commit"])
    except ValueError as error:
        update_submission(run_id, "needs_review", detail=str(error))
        raise
    update_submission(run_id, "queued", queue_url=queue_url)
    return {"status": "queued", "queue_url": queue_url}


def update_submission(run_id, status, queue_url=None, detail=None):
    with connect() as conn:
        conn.execute(
            """
            UPDATE jenkins_submissions SET status = %s, queue_url = %s,
                detail = %s, updated_at = now() WHERE run_id = %s
            """,
            (status, queue_url, detail, run_id),
        )


def sync_jenkins(run_id, *, token_file=None):
    from infrapilot.jenkins import read_queue_item

    base, job_url, auth = run_settings(run_id, **({"token_file": token_file} if token_file else {}))
    with connect() as conn:
        submission = conn.execute(
            """
            SELECT status, job_url, queue_url, queue_state, build_number
            FROM jenkins_submissions WHERE run_id = %s
            """,
            (run_id,),
        ).fetchone()
    if not submission or submission["status"] != "queued":
        raise ValueError("A saved Jenkins queue receipt is required.")
    if submission["job_url"] != job_url:
        raise ValueError("The configured Jenkins job differs from the submitted job.")
    if submission["queue_state"] in {"assigned", "cancelled"}:
        return submission["queue_state"], submission["build_number"]

    queue_state, number = read_queue_item(base, job_url, auth, submission["queue_url"])
    with connect() as conn:
        row = conn.execute(
            """
            UPDATE jenkins_submissions
            SET queue_state = %s, build_number = %s, updated_at = now()
            WHERE run_id = %s AND (queue_state IS NULL OR queue_state = 'waiting')
            RETURNING queue_state, build_number
            """,
            (queue_state, number, run_id),
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT queue_state, build_number FROM jenkins_submissions WHERE run_id = %s",
                (run_id,),
            ).fetchone()
    return row["queue_state"], row["build_number"]


def select_build(run_id, requested_number, *, settings=None):
    _, job_url, _ = settings or run_settings(run_id)
    with connect() as conn:
        submission = conn.execute(
            "SELECT job_url, build_number FROM jenkins_submissions WHERE run_id = %s", (run_id,)
        ).fetchone()
    if submission is None:
        if requested_number is None:
            raise ValueError("Specify a build number for a run without a Jenkins submission.")
        return requested_number
    number = submission["build_number"]
    if submission["job_url"] != job_url:
        raise ValueError("The configured Jenkins job differs from the submitted job.")
    if number is None:
        raise ValueError("Run sync-jenkins-build to verify the assigned build first.")
    if requested_number is not None and requested_number != number:
        raise ValueError("The requested build number differs from the assigned Jenkins build.")
    return number
