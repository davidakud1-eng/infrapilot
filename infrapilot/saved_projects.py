"""Store launch defaults from previously verified preview deployments."""

from uuid import uuid4

from infrapilot.catalog import DEFAULT_PROJECT
from infrapilot.db import connect

GITHUB_PROFILES = {"github-actions-kind", "github-actions-eks"}
PROFILES = GITHUB_PROFILES | {"jenkins-kind", "jenkins-kind-connected", "jenkins-eks"}


def defaults_from_run(run):
    if run.get("setup_id"):
        raise ValueError("This preview already belongs to a registered setup in Projects.")
    request = run["request"]
    profile = request.get("profile")
    if profile not in PROFILES or (run.get("deployment") or {}).get("status") != "ready":
        raise ValueError("Save a project from a preview that reached Ready.")
    if (run.get("build_evidence") or {}).get("decision", {}).get("eligible") is not True:
        raise ValueError("This preview does not have eligible CI evidence.")
    target = (run.get("automation") or {}).get("target") or {}
    project = request.get("project") or {}
    generated = profile in GITHUB_PROFILES and (
        request.get("generated_workflow") is True or target.get("workflow_mode") == "generated"
    )
    project_id = request.get("project_id") or (DEFAULT_PROJECT if profile in GITHUB_PROFILES else "")
    if profile == "jenkins-kind" and not project_id:
        raise ValueError("Use the catalog project or the connected Jenkins path for repeat previews.")
    if generated:
        project_id = ""
    return (request["repository"], profile, generated, project_id,
            project.get("name") or request["repository"], request["expires_in_hours"])


def save(run):
    values = defaults_from_run(run)
    with connect() as conn:
        return conn.execute(
            """
            INSERT INTO saved_preview_projects
                (id, repository, profile, generated_workflow, project_id, name, expires_in_hours)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (repository, profile, generated_workflow, project_id)
            DO UPDATE SET name = EXCLUDED.name, expires_in_hours = EXCLUDED.expires_in_hours, updated_at = now()
            RETURNING id, repository, profile, generated_workflow, project_id, name, expires_in_hours
            """,
            (uuid4(), *values),
        ).fetchone()


def listing():
    with connect() as conn:
        return conn.execute(
            """
            SELECT id, repository, profile, generated_workflow, project_id, name, expires_in_hours
            FROM saved_preview_projects
            ORDER BY updated_at DESC, id
            """,
        ).fetchall()


def remove(project_id):
    with connect() as conn:
        return conn.execute(
            "DELETE FROM saved_preview_projects WHERE id = %s RETURNING id", (project_id,),
        ).fetchone()
