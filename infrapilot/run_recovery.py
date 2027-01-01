"""Resume only a report fetch that stopped after its retry allowance."""

from infrapilot.db import authorize_setup, connect


def retry_report(run_id):
    with connect() as conn:
        run = conn.execute("SELECT setup_id FROM runs WHERE id = %s FOR UPDATE", (run_id,)).fetchone()
        if run is None:
            return None
        authorize_setup(conn, run["setup_id"])
        return conn.execute(
            """
            UPDATE runs
            SET automation = (
                    automation - 'report_retry_exhausted' - 'github_report_retries' - 'github_report_retry_at' - 'detail'
                ) || '{"stage":"retrying_report"}'::jsonb,
                updated_at = now()
            WHERE id = %s AND status = 'planned'
              AND request->>'profile' IN ('github-actions-kind', 'github-actions-eks')
              AND automation->>'stage' = 'needs_review'
              AND automation->'report_retry_exhausted' = 'true'::jsonb
              AND jsonb_typeof(automation->'github_run_id') = 'number'
              AND jsonb_typeof(automation->'github_attempt') = 'number'
              AND jsonb_typeof(automation->'target') = 'object'
              AND NOT EXISTS (SELECT 1 FROM ci_evidence WHERE run_id = runs.id)
              AND NOT EXISTS (SELECT 1 FROM preview_deployments WHERE run_id = runs.id)
            RETURNING id
            """,
            (run_id,),
        ).fetchone()
