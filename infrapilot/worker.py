import time

from psycopg.types.json import Jsonb

from infrapilot.db import connect


def run_once(demo_gate="unavailable", profile=None, *, release_policy=None, preview_job_name=None):
    if demo_gate not in {"pass", "fail", "unavailable"}:
        raise ValueError("Invalid demo gate outcome.")

    # Planning is local and has no external side effects. A crash before commit
    # rolls back the transaction and makes the queued run available again.
    with connect() as conn:
        run = conn.execute(
            """
            SELECT id, request FROM runs WHERE status = 'queued'
              AND (%s::text IS NULL OR request->>'profile' = %s)
            ORDER BY created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED
            """,
            (profile, profile),
        ).fetchone()
        if run is None:
            return False
        plan = {
            "schema_version": 2,
            "release_gate": {"source": "local-simulation", "outcome": demo_gate},
            "preview": run["request"],
            "steps": ["release_gate", "helm_deploy", "verify", "schedule_cleanup"],
        }
        provider = {"jenkins-kind": "jenkins", "jenkins-eks": "jenkins", "github-actions-kind": "github_actions"}.get(
            run["request"].get("profile")
        )
        if run["request"].get("profile") == "jenkins-eks":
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
