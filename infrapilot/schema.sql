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

CREATE TABLE IF NOT EXISTS saved_preview_projects (
    id uuid PRIMARY KEY,
    repository text NOT NULL,
    profile text NOT NULL,
    generated_workflow boolean NOT NULL DEFAULT false,
    project_id text NOT NULL DEFAULT '',
    name text NOT NULL,
    expires_in_hours integer NOT NULL CHECK (expires_in_hours BETWEEN 1 AND 24),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (repository, profile, generated_workflow, project_id)
);

CREATE TABLE IF NOT EXISTS preview_setups (
    id uuid PRIMARY KEY,
    name text NOT NULL,
    repository text NOT NULL,
    profile text NOT NULL,
    target jsonb NOT NULL,
    project_id text,
    generated_workflow boolean NOT NULL,
    expires_in_hours integer NOT NULL CHECK (expires_in_hours BETWEEN 1 AND 24)
);

CREATE UNIQUE INDEX IF NOT EXISTS preview_setups_name
    ON preview_setups (repository, profile, lower(name));

ALTER TABLE runs ADD COLUMN IF NOT EXISTS setup_id uuid REFERENCES preview_setups(id);
CREATE INDEX IF NOT EXISTS runs_by_setup ON runs (setup_id, status, created_at) WHERE setup_id IS NOT NULL;

-- A worker from before setup routing can still see legacy work. It must not
-- save intent or advance a bound run even if it ignores the new column.
CREATE OR REPLACE FUNCTION guard_bound_preview_run() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.setup_id IS DISTINCT FROM OLD.setup_id THEN
        RAISE EXCEPTION 'A preview run cannot change its setup.';
    END IF;
    IF OLD.setup_id IS NOT NULL
       AND current_setting('infrapilot.preview_setup_id', true) IS DISTINCT FROM OLD.setup_id::text THEN
        RAISE EXCEPTION 'Use the worker registered for this preview setup.';
    END IF;
    RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS guard_bound_preview_run ON runs;
CREATE TRIGGER guard_bound_preview_run BEFORE UPDATE OF request, setup_id, status, plan, automation ON runs
    FOR EACH ROW EXECUTE FUNCTION guard_bound_preview_run();

CREATE OR REPLACE FUNCTION guard_bound_preview_insert() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    assigned uuid;
BEGIN
    SELECT setup_id INTO assigned FROM runs WHERE id = NEW.run_id;
    IF assigned IS NOT NULL AND current_setting('infrapilot.preview_setup_id', true) IS DISTINCT FROM assigned::text THEN
        RAISE EXCEPTION 'Use the worker registered for this preview setup.';
    END IF;
    RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS guard_bound_jenkins_submission ON jenkins_submissions;
CREATE TRIGGER guard_bound_jenkins_submission BEFORE INSERT ON jenkins_submissions
    FOR EACH ROW EXECUTE FUNCTION guard_bound_preview_insert();
DROP TRIGGER IF EXISTS guard_bound_build_evidence ON ci_evidence;
CREATE TRIGGER guard_bound_build_evidence BEFORE INSERT ON ci_evidence
    FOR EACH ROW EXECUTE FUNCTION guard_bound_preview_insert();
DROP TRIGGER IF EXISTS guard_bound_deployment ON preview_deployments;
CREATE TRIGGER guard_bound_deployment BEFORE INSERT ON preview_deployments
    FOR EACH ROW EXECUTE FUNCTION guard_bound_preview_insert();
