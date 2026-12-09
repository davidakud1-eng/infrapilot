CREATE TABLE IF NOT EXISTS runs (
    id uuid PRIMARY KEY,
    request_key varchar(128) UNIQUE NOT NULL,
    request jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('queued', 'planned')),
    plan jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((status = 'planned') = (plan IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS runs_queue ON runs (created_at, id)
    WHERE status = 'queued';

CREATE TABLE IF NOT EXISTS preview_deployments (
    run_id uuid PRIMARY KEY REFERENCES runs(id),
    status text NOT NULL CHECK (status IN ('deploying', 'ready', 'failed')),
    target jsonb NOT NULL,
    result jsonb,
    updated_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE preview_deployments
    ADD COLUMN IF NOT EXISTS expires_at timestamptz,
    ADD COLUMN IF NOT EXISTS cleanup_status text NOT NULL DEFAULT 'pending'
        CHECK (cleanup_status IN ('pending', 'cleaning', 'cleaned', 'failed')),
    ADD COLUMN IF NOT EXISTS cleanup_error text,
    ADD COLUMN IF NOT EXISTS cleanup_retry_after timestamptz;

CREATE INDEX IF NOT EXISTS preview_cleanup_queue ON preview_deployments (expires_at)
    WHERE status = 'ready' AND cleanup_status <> 'cleaned';

CREATE TABLE IF NOT EXISTS ci_evidence (
    run_id uuid PRIMARY KEY REFERENCES runs(id),
    evidence jsonb NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS jenkins_submissions (
    run_id uuid PRIMARY KEY REFERENCES runs(id),
    status text NOT NULL CHECK (status IN ('submitting', 'queued', 'needs_review')),
    job_url text NOT NULL,
    queue_url text,
    detail text,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((status = 'queued') = (queue_url IS NOT NULL))
);

ALTER TABLE jenkins_submissions
    ADD COLUMN IF NOT EXISTS build_number integer CHECK (build_number > 0),
    ADD COLUMN IF NOT EXISTS queue_state text
        CHECK (queue_state IN ('waiting', 'cancelled', 'assigned'));

ALTER TABLE jenkins_submissions ADD COLUMN IF NOT EXISTS build_result text;

CREATE INDEX IF NOT EXISTS runs_by_creation ON runs (created_at DESC, id DESC);

ALTER TABLE runs ADD COLUMN IF NOT EXISTS automation jsonb;

ALTER TABLE preview_deployments ADD COLUMN IF NOT EXISTS end_requested_at timestamptz;
