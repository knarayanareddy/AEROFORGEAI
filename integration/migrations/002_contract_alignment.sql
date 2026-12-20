-- Align the durable store with the v1 job contract (OpenAPI + src/lib/jobContract.ts).
-- Apply after 001_initial.sql with the reviewed migration runner.

ALTER TABLE jobs ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS max_attempts integer NOT NULL DEFAULT 3;
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_max_attempts_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_max_attempts_check CHECK (max_attempts >= 1);

-- Artifacts are looked up by their allowlisted contract name.
ALTER TABLE artifacts ADD COLUMN IF NOT EXISTS name text NOT NULL DEFAULT 'unknown';
ALTER TABLE artifacts ALTER COLUMN name DROP DEFAULT;
ALTER TABLE artifacts DROP CONSTRAINT IF EXISTS artifacts_job_name_key;
ALTER TABLE artifacts ADD CONSTRAINT artifacts_job_name_key UNIQUE (job_id, name);

-- Content addressing lets several jobs reference the same bytes.
ALTER TABLE artifacts DROP CONSTRAINT IF EXISTS artifacts_tenant_id_sha256_key;
CREATE INDEX IF NOT EXISTS artifacts_tenant_sha_idx ON artifacts(tenant_id, sha256);

-- Claim only jobs that still have attempts left. The claimed job gets its
-- contract `running` event in the same transaction as the status update.
CREATE OR REPLACE FUNCTION claim_next_job(p_worker_id text)
RETURNS SETOF jobs
LANGUAGE plpgsql
AS $$
DECLARE
  claimed_id uuid;
  rec jobs;
  next_sequence bigint;
BEGIN
  SELECT id INTO claimed_id
  FROM jobs
  WHERE status = 'queued' AND cancel_requested = false AND attempt < max_attempts
  ORDER BY created_at
  FOR UPDATE SKIP LOCKED
  LIMIT 1;

  IF claimed_id IS NULL THEN
    RETURN;
  END IF;

  UPDATE jobs
  SET status = 'running',
      worker_id = p_worker_id,
      attempt = attempt + 1,
      started_at = COALESCE(started_at, now()),
      heartbeat_at = now(),
      updated_at = now()
  WHERE id = claimed_id
  RETURNING * INTO rec;

  SELECT COALESCE(MAX(sequence), 0) + 1 INTO next_sequence FROM job_events WHERE job_id = rec.id;
  INSERT INTO job_events(job_id, sequence, event, payload)
  VALUES (
    rec.id,
    next_sequence,
    'running',
    jsonb_build_object('status', 'running', 'attempt', rec.attempt)
  );
  RETURN NEXT rec;
END;
$$;

-- Recover running jobs whose heartbeat expired. A cancelled job is cancelled;
-- a job at its attempt limit fails with `attempt_limit`; the rest requeue.
DROP FUNCTION IF EXISTS stale_running_jobs(timestamptz);

CREATE OR REPLACE FUNCTION fail_stale_running_jobs(p_heartbeat_before timestamptz)
RETURNS SETOF jobs
LANGUAGE plpgsql
AS $$
DECLARE
  rec jobs;
  next_status text;
  next_error_code text;
  next_error_detail text;
  next_sequence bigint;
BEGIN
  FOR rec IN
    SELECT *
    FROM jobs
    WHERE status = 'running' AND heartbeat_at < p_heartbeat_before
    FOR UPDATE SKIP LOCKED
  LOOP
    IF rec.cancel_requested THEN
      next_status := 'cancelled';
      next_error_code := NULL;
      next_error_detail := NULL;
    ELSIF rec.attempt >= rec.max_attempts THEN
      next_status := 'failed';
      next_error_code := 'attempt_limit';
      next_error_detail := 'worker heartbeat expired after the maximum attempt count';
    ELSE
      next_status := 'queued';
      next_error_code := NULL;
      next_error_detail := NULL;
    END IF;

    UPDATE jobs
    SET status = next_status,
        worker_id = NULL,
        heartbeat_at = NULL,
        error_code = next_error_code,
        error_detail = next_error_detail,
        finished_at = CASE WHEN next_status IN ('cancelled', 'failed') THEN now() ELSE finished_at END,
        updated_at = now()
    WHERE id = rec.id
    RETURNING * INTO rec;

    SELECT COALESCE(MAX(sequence), 0) + 1 INTO next_sequence FROM job_events WHERE job_id = rec.id;
    INSERT INTO job_events(job_id, sequence, event, payload)
    VALUES (
      rec.id,
      next_sequence,
      next_status,
      jsonb_strip_nulls(jsonb_build_object(
        'status', next_status,
        'error_code', next_error_code,
        'recovered', true
      ))
    );
    RETURN NEXT rec;
  END LOOP;
END;
$$;
