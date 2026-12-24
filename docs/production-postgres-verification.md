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
