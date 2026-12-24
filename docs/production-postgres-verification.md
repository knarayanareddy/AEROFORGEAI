# Production PostgreSQL verification

**Date:** 2026-12-23
**Status:** Gated production tests passed against a disposable PostgreSQL 16.2
instance. This covers the durable API, worker, artifact store, and real
CadQuery/Gmsh CAD execution path. It does not cover Kubernetes, a deployed
OIDC identity provider, object storage, or production certification.

## How to run

The repository includes a reusable script that starts a disposable
PostgreSQL cluster under `/tmp`, applies migrations `001` through `004`, and
runs the PostgreSQL-gated production suites:

```bash
scripts/run-production-pg-tests.sh
```

The script finds PostgreSQL from `PGBIN`, `pg_config`, a local `pgserver`
package under `/tmp`, or `/usr/lib/postgresql/*/bin`. Override the Python
environment with `PYTHON=/path/to/python` when needed. It picks a free
loopback port, uses trust authentication only on the disposable cluster, and
stops and removes the cluster on exit. You can pass specific unittest modules
as arguments.

Local command used on 2026-12-23:

```bash
PGBIN=/tmp/af-ci-venv/lib/python3.12/site-packages/pgserver/pginstall/bin \
PYTHON=/tmp/af-py311-venv/bin/python \
scripts/run-production-pg-tests.sh
```

## Verified results

PostgreSQL 16.2 was initialized under `/tmp` with a disposable database
`aeroforge_test` and migrations `001_initial.sql`,
`002_contract_alignment.sql`, `003_generic_engines_and_artifacts.sql`, and
`004_cad_engine.sql` applied successfully.

| Suite | Tests run | Result | Coverage |
| --- | ---: | --- | --- |
| `tests.test_postgres_store_pg` | 8 | OK | Store contract, exclusive claim, attempts, cancellation, capacity, idempotency, events, cross-tenant and role checks |
| `tests.test_production_api_pg` | 9 | OK | OIDC/project/role/membership authorization, CAD intent, job submit/read/cancel, SSE replay/resume, audit events |
| `tests.test_production_cad_pg` | 6 | OK | Solver-pod CAD job template plus durable API -> worker -> real CAD runner -> artifact store flows |
| `tests.test_worker_pg` | 9 | OK | Worker claim, heartbeat, cancellation, stale recovery, artifact tamper checks, fail-closed engine checks |
| `tests.test_production_app_contract` | 6 | OK | Production app config gates, fail-closed startup, worker entry gate, and PostgreSQL app/worker flow |
| **Total** | **38** | **OK** | 0 failures, 0 errors, 0 skipped; 30 tests are PostgreSQL-gated and 8 are companion unit/config tests |

The `test_production_cad_pg` suite now covers these real durable flows in
addition to the existing wedge and mounting-bracket cases:

- `general-3d` single-box feature tree with `surface_3d` CAM. The worker ran
  the real CAD runner; the API published and served `model.step`, `model.stl`,
  `model.msh`, `model.gcode`, `mesh-gate.json`, `drawing.svg`, `drawing.dxf`,
  `drawing.pdf`, `drawing.json`, `faces.json`, `geometry-qa.json`, and
  `cam-plan.json`. Manifest descriptors matched downloaded bytes, SHA-256
  hashes, and artifact-store content. STEP QA and CAM passed, the drawing PDF
  had a `%PDF` header, and `faces.json` reported one solid with provenance
  `CADQUERY_GENERATED`.
- `assembly-3d` two-plate assembly with `surface_3d` CAM. The API published
  `assembly.step`, `assembly.stl`, `assembly.msh`, `assembly.gcode`,
  drawing files, QA, CAM, faces, and mesh-gate artifacts with matching hashes.
  `faces.json` reported two solids and two components, assembly name
  `plate-pair`, and provenance `CADQUERY_ASSEMBLY_GENERATED`.

The test database is disposable and uses local trust authentication only. No
production credentials or DSNs are stored in the script, tests, or this
document.

## Defects found

No production-path defects were found in this pass. The only code change was
adding the two durable general/assembly CAD end-to-end tests to
`integration/tests/test_production_cad_pg.py`.

## Remaining limits

The local solver executor runs the solver-pod entrypoint as a subprocess, as
the existing tests do. It does not prove Kubernetes Job scheduling, RBAC,
NetworkPolicy enforcement, shared-PVC behavior, OIDC provider sign-in, or
S3-compatible object-store behavior. Those still require the staging and
real-cluster checks in `docs/production-operator-handoff.md` and
`docs/same-origin-job-service.md`.

## Backend runtime hardening and migration runner (2026-12-24)

This pass audited the production API, worker, object store, and migration path
for deployment blockers. No fail-closed production gate was weakened.

### Migration runner

Run the one-shot migration command before enabling the API and worker. It uses
the same `AEROFORGE_STORAGE_URL` variable as `Settings`, not a separate
`DATABASE_URL`:

```sh
AEROFORGE_STORAGE_URL='postgresql://<user>:<password>@<host>/<db>' \
  python3 scripts/run-production-migrations.py
```

Optional arguments: `--migrations-dir PATH`. The runner:

- sorts `integration/migrations/*.sql` by filename and rejects malformed,
  empty, non-UTF-8, or `BEGIN`/`COMMIT`-containing migration files;
- takes a session advisory lock so concurrent migration Jobs serialize;
- applies each pending migration inside its own transaction;
- records the filename and SHA-256 checksum in `schema_migrations`, refuses a
  changed applied migration, and refuses a database ledger entry missing from
  the local migrations directory;
- reruns idempotently and never prints the DSN or password (connection errors
  are redacted).

The runner image now copies `integration/migrations` to
`/opt/aeroforge/integration/migrations` and
`scripts/run-production-migrations.py` to
`/opt/aeroforge/scripts/run-production-migrations.py`. The image also contains
all Python dependencies for the API, worker, and migration command. The
Kubernetes migration Job (added under `deploy/k8s/production/`) should use
`command: ["python", "/opt/aeroforge/scripts/run-production-migrations.py"]`;
ensure `AEROFORGE_STORAGE_URL` is supplied by the `aeroforge-production-secrets` Secret, not the ConfigMap.

### Runtime fixes from this pass

- **Readiness probes artifact storage:** `/health/ready` now performs a
  read-only S3 `HEAD` probe for a fixed non-publishable sentinel key (normal
  404 means reachable and authorized) in addition to `SELECT 1` against
  PostgreSQL. Readiness returns 503 with a generic finding if either store is
  unreachable; probe failures do not expose credentials.
- **Rate limiting behind the proxy:** bearer-token requests are rate limited by
  a truncated SHA-256 digest of the token instead of the reverse proxy's shared
  client IP. The raw token is never retained in limiter state. Health endpoints
  (`/health`, `/health/live`, `/health/ready`) are exempt so Kubernetes probes
  cannot be throttled.
- **SSE no longer blocks the event loop:** the production job-events stream runs
  synchronous PostgreSQL queries through `asyncio.to_thread` between chunks.
- **Solver pod runtime hardening:** solver Jobs set `HOME` to the writable,
  per-attempt work directory (the `/tmp` emptyDir hides the image's
  `/tmp/aeroforge-home`) and receive `AEROFORGE_IMAGE_DIGEST` from the immutable
  image reference for runtime provenance. IPv6 Kubernetes API and S3 endpoint
  hosts are now bracketed correctly.
- **Startup errors are not leaked:** `production_app` logs setup exceptions on
  the server and exposes only the exception type in the unauthenticated
  readiness finding. PostgreSQL connections use a 10-second connect timeout.

### Verification run on 2026-12-24

Environment: focused Python 3.12.3 venv under `/tmp/af-backend-venv` with the
locked packages `fastapi==0.165.2`, `starlette==1.10.0`, `pydantic==2.11.4`,
`PyJWT[crypto]==2.15.1`, `cryptography==51.0.1`, `pytest==9.0.3`,
`httpx2==2.18.1`, `psycopg[binary]==3.2.10`, and `PyYAML==6.0.4`. The
CadQuery/Gmsh wheels were not installed in this focused venv.

Focused unit/contract tests (including the new migration, rate-limit/readiness,
S3 probe/IPv6, and solver env tests):

```sh
cd integration
PYTHONPATH=. /tmp/af-backend-venv/bin/python -m pytest -o addopts='' \
  tests/test_production_manifests.py tests/test_migrations.py \
  tests/test_production_runtime_hardening.py tests/test_s3_object_store.py \
  tests/test_solver_pod.py tests/test_production_app_contract.py \
  tests/test_production_foundation.py tests/test_config_oidc.py
```

Result: **47 passed, 1 skipped** in 6.32 s. The skipped test is the
PostgreSQL-gated `ProductionAppPostgresContractTests` class, which ran below
with a disposable database.

Real PostgreSQL 16.2 suites from
`/tmp/af-verify-venv/lib/python3.12/site-packages/pgserver/pginstall/bin`:

```sh
PGBIN=/tmp/af-verify-venv/lib/python3.12/site-packages/pgserver/pginstall/bin \
PYTHON=/tmp/af-backend-venv/bin/python \
scripts/run-production-pg-tests.sh \
  tests.test_postgres_store_pg tests.test_production_api_pg \
  tests.test_worker_pg tests.test_production_app_contract
```

Result: **32 tests OK** (8 store, 9 production API, 9 worker, 6 production app),
0 failures, 0 errors, 0 skipped. This run did not include
`tests.test_production_cad_pg` because the focused venv lacks CadQuery/Gmsh;
the earlier 2026-12-23 result for that suite remains recorded above but was not
re-executed in this pass.

Real migration-runner check on a disposable PostgreSQL 16.2 cluster:

- First run applied `001_initial.sql` through `004_cad_engine.sql` in order and
  reported `4 applied, 0 already up to date`.
- Second run reported `0 applied, 4 already up to date`; the `schema_migrations`
  ledger contained four checksum rows, and `claim_next_job(text)` existed.
- A temporary edited copy of `004_cad_engine.sql` failed with exit code 1 and
  `applied migration checksum changed: 004_cad_engine.sql`.
- A connection attempt with a test password failed with exit code 1 and did not
  print the password or DSN.

The container image was not built here because this sandbox has no container
runtime; Dockerfile COPY paths were checked against the repository files. Real
MinIO/S3, a real OIDC identity provider, and a real Kubernetes cluster/solver
Job were not available in this sandbox and remain staging checks.
