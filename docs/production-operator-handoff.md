# Production operator handoff

This document records what the repository now provides and what an operator must
supply before enabling protected or customer workloads. It is intentionally a
checklist, not a production approval.

## Current release profile

The current browser release is `cad-studio-v2` (CAD Studio, geometry, export, and wedge verification). Build it with:

```sh
npm run build:production
```

It exposes Mission Control, Wedge Verification, CAD Studio, Geometry, and Export.
CAD Studio sketching, deterministic prompt/JSON agent control, and DXF/SVG/JSON
exports run locally in the browser. The static release does not execute external
CAD/CFD/FEA engines; the CAD job panel downloads artifacts only when a
same-origin job service is connected and the SHA-256 matches the manifest. The
browser wiring, OIDC host adapter, authenticated `/v1/cad/intent` route, and
deployment gates are documented in
[`docs/same-origin-job-service.md`](same-origin-job-service.md). Without a host
adapter the production panel shows `Job service unavailable` and disables job
actions. It does not expose retrieval, optimization, or multi-tenant job
panels.

## Engine runner last mile

1. Resolve the approved Python base image digest.
2. Build `integration/container/Dockerfile` with
   `PYTHON_BASE_DIGEST=sha256:<approved digest>`.
3. Push the image to the approved registry.
4. Capture its immutable `repository@sha256:...` identity using
   `integration/container/capture-provenance.sh`.
5. Retain the image inspection, OS package inventory, pip inventory, SBOM,
   vulnerability scan, and preflight output.
6. Obtain and independently verify a signed image provenance/attestation. The
   capture script's `provenance.json` is a hash inventory, not a signature.
7. Fill a reviewed copy of `integration/container/image-lock.example.json`,
   including the retained attestation path.
8. Run the worker rootless with a read-only root, dropped capabilities,
   seccomp/AppArmor, explicit scratch, and resource quotas. The worker needs
   network access to PostgreSQL, the object store, and the Kubernetes API
   server. It must not run solver subprocesses in its own pod.

The current sandbox has no container runtime or registry, so the image build,
push, and attestation steps cannot be completed here. The Dockerfile and
capture script fail closed without the missing identity inputs.

## Solver pod architecture

Production worker `main` selects `KubernetesSolverExecutor` through
`_solver_executor_from_env`. For each claimed attempt, the worker validates the
job engine ID and request against the server-side registry in
`integration/aeroforge_integration/engines.py`, then creates one namespaced
Kubernetes Job, polls it, and deletes it after completion. Only registered
engines are accepted; the built-in registry currently contains only
`su2-wedge` and `cad-parametric`. The Job uses the engine's pinned immutable `image_ref` when its
`EngineSpec` declares one; otherwise it uses the immutable
`AEROFORGE_WORKER_IMAGE` digest shared with the worker. `EngineSpec` also
controls the runner command, static environment, and CPU/memory requests and
limits. Image, command, environment, and resource values are server-side only.

The solver Job pod:

- carries `app.kubernetes.io/component: solver-sandbox`;
- sets `automountServiceAccountToken: false` and `enableServiceLinks: false`;
- runs as UID/GID `10001`, with a read-only root filesystem, seccomp
  `RuntimeDefault`, no privilege escalation, and all capabilities dropped;
- mounts only the shared `aeroforge-work` PersistentVolumeClaim at `/work` and
  an `emptyDir` at `/tmp`;
- receives the validated engine request as `request.json` in the shared work
  directory (`AEROFORGE_ENGINE_ID`, `AEROFORGE_ENGINE_VERSION`, and
  `AEROFORGE_ENGINE_REQUEST_PATH`) and writes under
  `/work/jobs/<job-id>/attempt-<attempt>`.

The worker uses the namespaced Role `aeroforge-worker-solver-jobs` for only
`create`, `delete`, `get`, `list`, and `watch` on `batch/jobs`. It has no pod,
secret, service-account, or role-binding permissions. The worker ServiceAccount
mounts a token so it can call the Kubernetes API. The solver pod does not mount
a token.

`aeroforge-solver-sandbox` denies all ingress and egress for pods with the
`solver-sandbox` label. `AEROFORGE_SOLVER_NETWORK_DISABLED=true` records this
solver isolation. It is not a worker-pod network setting: the worker still needs
DNS, Kubernetes API, PostgreSQL, and object-store access.

The default solver Job runs `python -m aeroforge_integration.solver_runner`
from the runner image. The image contains
`/opt/aeroforge/integration/run_wedge_pipeline.sh` and
`/opt/aeroforge/scripts/build-su2-wedge.py`. The worker passes
`AEROFORGE_REPO_ROOT=/opt/aeroforge` to the `su2-wedge` solver Job. Engine specs
name their runner entrypoint (`module:function`); adding an engine requires a
reviewed registry entry, request validator/schema, pinned image, and artifact
manifest implementation in the runner image.

The solver must write `manifest.json` with schema `aeroforge.run-bundle.v2`,
matching `engine` and `engine_version`, and a non-empty `published_artifacts`
list. Each descriptor declares a top-level artifact name, media type, and
either `bytes` and `sha256` or a `checksum_sidecar`. The worker reads that
contract from the shared claim, validates paths, symlinks, declared hashes and
sizes, and sidecar digests, then uploads only `manifest.json`, the declared
artifacts, and any named checksum sidecar companion to the S3-compatible object
store and registers metadata in PostgreSQL. Unlisted files are never published;
`api-runner.log` remains a local operator log.

## Real-cluster smoke test

Run the smoke test on a staging or review cluster after applying the production
kustomization with reviewed values and a real ReadWriteMany storage class:

```sh
python3 scripts/smoke-solver-pod.py --namespace aeroforge
```

The script needs a kubeconfig that can read the namespace's Deployment,
ConfigMap, PVC, NetworkPolicies, Role, RoleBinding, and Service objects, manage
Jobs and Pods, run `kubectl auth can-i --as` for the worker ServiceAccount, and
run `kubectl exec` in a running API pod for the fail-closed HTTP checks. The
script uses the deployed worker Deployment image and ConfigMap; it does not take
an image or PVC override.

The smoke test checks:

- the worker Deployment and ConfigMap agree on the shared PVC, `/work` mount,
  work root, immutable runner image, and solver network flag;
- the PVC is Bound and supports `ReadWriteMany`;
- the solver NetworkPolicy selects `solver-sandbox` and denies all ingress and
  egress, and the default-deny policy exists;
- the production API stays fail-closed: `/health/live` is live, `/health/ready`
  and `/health` return 503 with the adapter-disabled finding, and `/v1/...`
  returns 503 with `production_adapter_not_enabled`;
- a temporary worker Job with `AEROFORGE_ENABLE_WORKER=false` exits non-zero
  with the disabled-gate message and creates no solver Jobs;
- negative solver Jobs with a mismatched engine version or a missing request
  file exit non-zero with the expected error and leave no bundle or solver
  files on the shared PVC;
- a real solver Job has the expected pod spec and completes with SU2 exit 0,
  while setup and verifier Jobs read and write the same shared PVC and verify
  the bundle digest, v2 manifest publication descriptors, manifest entries, and
  `NOT_RUN` physics status;
- a listener Job and client Job with the `solver-sandbox` label cannot connect
  to each other or to the Kubernetes API Service;
- the worker ServiceAccount can manage Jobs but cannot manage pods, pod logs,
  secrets, service accounts, role bindings, pod exec, or Jobs across all
  namespaces;
- cleanup deletes all smoke Jobs and pods and removes the smoke directory from
  the shared PVC.

All test Jobs carry a unique `aeroforge.dev/smoke-run` label. The script always
runs cleanup in a `finally` block, deletes the smoke directory through a
cleanup Job, and fails if any smoke Job, pod, or directory remains. If cleanup
cannot run, the script prints manual delete and directory-removal commands.

## Validation limits

These limits apply until a real-cluster run is recorded:

- The `runner-image` CI job builds the runner image and smoke-tests
  `solver_runner` with Docker. It does not run Kubernetes Jobs.
- Unit tests and the local fake Kubernetes API server check Job creation,
  status mapping, and cleanup calls. They do not prove API server authorization
  or CNI policy enforcement.
- The local real SU2 run on 2026-12-22 used a local Job API stub, not a kubelet
  or container runtime. It verified the worker, `KubernetesSolverExecutor`,
  real PostgreSQL, real MinIO, and the solver bundle. It did not verify Job
  scheduling, NetworkPolicy, RBAC, or shared-PVC behavior on a cluster.
- The real-cluster smoke test does not test worker egress to PostgreSQL or the
  object store, API ingress, artifact upload, backups, OIDC, or physics
  validation. NetworkPolicy enforcement depends on the cluster CNI. The probe
  fails if the CNI does not enforce policy.
- `verification.json` now reports the calibrated wedge physics gates for the
M=5.5, theta=10 deg case used by the smoke test. A successful solver exit alone
is still not physics validation; the bundle must also pass topology, residual,
and physics checks.

Do not treat local tests or CI as evidence that the solver pod boundary is
enforced on a cluster. Record the smoke-test output and the cluster/CNI version
with the staging deployment evidence.

## CFD evidence last mile

Run:

```sh
AEROFORGE_IMAGE_DIGEST=sha256:<runner-image-digest> \
AEROFORGE_RUNNER_IDENTITY=/path/to/runner-identity.json \
SU2_BIN=/absolute/path/to/SU2_CFD \
./integration/run_wedge_matrix.sh \
  --workdir-root build/integration-wedge-matrix \
  --sizes 0.04,0.02
```

The matrix runner retains every work directory and writes a matrix summary. It
fails unless every grid has:

- a complete hash manifest;
- immutable runtime identity;
- coordinate-verified restart topology;
- a passed residual gate; and
- a calibrated physics verification record with `status=PASSED`.

The calibrated unstructured extractor now reports `PASSED` for the M=5.5,
theta=10 deg wedge on the 0.04 m and 0.02 m grids, with topology, residual, and
physics gates checked (see `docs/unstructured-wedge-run-2026-12-22.md`). The
matrix still requires a reviewed immutable runner identity and image digest to
reach overall `PASSED`; do not invent those values or change a status only to
make the matrix green.

## Durable service last mile

The repository provides:

- `integration/migrations/001_initial.sql`, `002_contract_alignment.sql`,
  `003_generic_engines_and_artifacts.sql`, and `004_cad_engine.sql` for tenants,
  users, projects, memberships, jobs, events, idempotency, artifacts, audit
  records, queue claim, stale-worker recovery, registry-backed engine IDs,
  `cad-parametric` acceptance, and safe artifact names;
- `integration/aeroforge_integration/postgres_store.py` for tenant/project-scoped
  PostgreSQL operations;
- `integration/aeroforge_integration/engines.py` for the server-side engine
  registry, request validation/schemas, and optional pinned images/resources;
- `integration/aeroforge_integration/artifact_contract.py` for the manifest v2
  publication contract used by the worker and local harness;
- `integration/aeroforge_integration/object_store.py` for the content-addressed
  artifact contract, local test implementation, and S3-compatible store;
- `integration/aeroforge_integration/production_api.py`, the durable OIDC route
  layer, and `worker.py`, the PostgreSQL worker loop and isolated solver-pod
  executor. `su2-wedge` and the deterministic `cad-parametric` engine are
  registered today;
- `openapi/aeroforge-v1.yaml` for the versioned API contract;
- `integration/aeroforge_integration/production_app.py`, which mounts the
  durable OIDC job API only when `AEROFORGE_ENABLE_PRODUCTION_API=true` and
  every production readiness check passes; otherwise it stays fail-closed and
  returns 503.

Before enabling it:

1. Provision PostgreSQL with encryption, migrations, backups, and a tested
   restore procedure.
2. Provision encrypted object storage with tenant-scoped access, retention,
   deletion/legal-hold rules, and lifecycle logging.
3. Provide the PostgreSQL DSN, S3-compatible store credentials, OIDC issuer,
   audience, and JWKS file to the API and worker. Set
   `AEROFORGE_ENABLE_PRODUCTION_API=true` for the API and
   `AEROFORGE_ENABLE_WORKER=true` for the worker only after the other steps are
   complete. Do not route production traffic to `server.py`; that file is the
   SQLite local harness.
4. Generate the TypeScript client from the OpenAPI contract or keep the existing
   typed transport contract synchronized by CI.
5. Run restart, idempotency, retry, cancellation, heartbeat, duplicate-worker,
   quota, and cross-tenant tests against staging.
6. Wire the browser panels through the same-origin route and host OIDC adapter
   in [`docs/same-origin-job-service.md`](same-origin-job-service.md); confirm
   `/v1/cad/intent` and `/v1/jobs` enforce OIDC, project scope, and membership
   before enabling the panels for pilot users.

## Identity and security last mile

Configure:

- OIDC issuer, audience, and a deployment-supplied JWKS file/reference;
- server-side role and tenant/project authorization;
- KMS/HSM signing-key reference and rotation procedure;
- HTTPS ingress with exact origin/CORS/CSRF policy;
- rate limits, request-size limits, concurrency quotas, and abuse controls;
- rootless, read-only worker execution with reviewed egress, plus a separate
  no-egress solver pod;
- audit event retention and alerting;
- independent threat-model and penetration review.

`integration/aeroforge_integration/oidc.py` validates RS256/ES256 JWTs and drops
unknown roles. It does not replace an identity provider, key rotation, ingress,
or a security review.

## Operations gate

Before staged rollout, record:

- queue depth, job latency, CPU, memory, disk, and failure-rate dashboards;
- alerts and on-call ownership;
- cancellation/timeout and failed-run retention tests;
- backup/restore and disaster-recovery objectives;
- staging deployment with the same images and configuration shape;
- a measured Kubernetes worker and solver-pod run, including the real-cluster
  smoke test output;
- a measured Slurm run only if Slurm is part of the supported product;
- internal pilot, design-partner pilot, and general-availability approvals.

Until these records exist, production configuration must remain fail-closed and
the system must not process protected or customer data.
