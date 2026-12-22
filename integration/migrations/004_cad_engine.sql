-- Register the deterministic CAD engine while keeping the registry-shaped
-- engine constraint. 003_generic_engines_and_artifacts.sql already relaxed
-- jobs_engine_check to the registry ID pattern; this forward migration makes
-- cad-parametric acceptance explicit and idempotent on older databases that
-- still carry the original 001 allow-list constraint.
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_engine_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_engine_check
  CHECK (
    engine IN ('browser-euler', 'su2-wedge', 'cad-parametric')
    OR engine ~ '^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$'
  );
