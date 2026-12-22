-- Allow registry-backed engine IDs and manifest-driven artifact names.
-- Apply after 002_contract_alignment.sql with the reviewed migration runner.

ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_engine_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_engine_check
  CHECK (engine ~ '^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$');

-- Artifact names are no longer a fixed allowlist. The worker validates each
-- name against the run manifest before registration; the database enforces a
-- safe single-filename shape.
ALTER TABLE artifacts DROP CONSTRAINT IF EXISTS artifacts_name_format;
ALTER TABLE artifacts ADD CONSTRAINT artifacts_name_format
  CHECK (name ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$');
