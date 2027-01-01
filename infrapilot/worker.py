import time

from psycopg.types.json import Jsonb

from infrapilot.db import connect


def run_once(demo_gate="unavailable", profile=None, *, release_policy=None, preview_job_name=None, repository=None, project_id=None,
             generated_workflow=False, setup_id=None):
    if demo_gate not in {"pass", "fail", "unavailable"}:
        raise ValueError("Invalid demo gate outcome.")

    # Planning is local and has no external side effects. A crash before commit
    # rolls back the transaction and makes the queued run available again.
    with connect() as conn:
        run = conn.execute(
            """
            SELECT id, request FROM runs WHERE status = 'queued' AND setup_id IS NOT DISTINCT FROM %s::uuid
              AND (%s::text IS NULL OR request->>'profile' = %s)
              AND (%s::text IS NOT NULL OR request->>'profile' IS DISTINCT FROM 'jenkins-kind-connected')
              AND (%s::text IS NULL OR request->>'repository' = %s)
              AND (%s::text IS NULL OR request->>'project_id' = %s)
              AND (request->>'profile' IS DISTINCT FROM 'github-actions-kind'
                   OR COALESCE(request->>'generated_workflow', 'false') = %s)
            ORDER BY created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED
            """,
            (setup_id, profile, profile, profile, repository, repository, project_id, project_id, str(generated_workflow).lower()),
        ).fetchone()
        if run is None:
            return False
        plan = {
            "schema_version": 2,
            "release_gate": {"source": "local-simulation", "outcome": demo_gate},
            "preview": run["request"],
            "steps": ["release_gate", "helm_deploy", "verify", "schedule_cleanup"],
        }
        run_profile = run["request"].get("profile")
        provider = {
            "jenkins-kind": "jenkins", "jenkins-eks": "jenkins", "jenkins-kind-connected": "jenkins",
            "github-actions-kind": "github_actions", "github-actions-eks": "github_actions",
        }.get(run_profile)
        if run_profile in {"jenkins-eks", "jenkins-kind-connected"}:
            if release_policy is not None:
                plan["release_policy"] = release_policy
            if preview_job_name is not None:
                plan["preview_job_name"] = preview_job_name
        if provider:
            plan.pop("release_gate")
            plan["steps"][0] = f"{provider}_release_evidence"
        conn.execute(
            """
            UPDATE runs SET status = 'planned', plan = %s, updated_at = now()
            WHERE id = %s
            """,
            (Jsonb(plan), run["id"]),
        )
    return True


def tick(cleanup_context=None, demo_gate="unavailable", eks_namespace=None):
    planned = run_once(demo_gate)
    if cleanup_context is not None:
        from infrapilot.cleanup import cleanup_one

        cleaned = cleanup_one(cleanup_context, eks_namespace)
        return planned or cleaned
    return planned


def run_forever(cleanup_context=None, demo_gate="unavailable", eks_namespace=None):
    while True:
        if not tick(cleanup_context, demo_gate, eks_namespace):
            time.sleep(1)
