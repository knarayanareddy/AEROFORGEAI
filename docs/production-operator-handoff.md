# Production operator handoff

This document records what the repository now provides and what an operator must
supply before enabling protected or customer workloads. It is intentionally a
checklist, not a production approval.

## Production web gateway and Kubernetes path

The repository provides the deployment wiring for the browser app, built-in
OIDC sign-in, OpenCADStudio web build, and same-origin API on one HTTPS origin:

- `deploy/production/web.Dockerfile` builds the production web image from
  `dist-production` and the pinned OpenCADStudio `v2026.52` web release. It uses
  an unprivileged nginx runtime (UID/GID 101), requires operator-supplied base
  image digests for both build stages, renders the build-specific CSP hashes
  from `_headers`, and fails closed on missing or unsafe runtime upstreams.
- `deploy/production/nginx-server.conf.template` serves `/` with the app CSP,
  `/app/` and `/opencadstudio/` without the app CSP (OpenCADStudio keeps its
  own CSP meta tag), `/job-service-config.json`, `/healthz`, and proxies `/v1/`,
  `/health/`, and `/oidc/` same-origin. SSE buffering is off; the OIDC proxy
  requires an HTTPS upstream and keeps the `/oidc/` prefix.
- `deploy/k8s/production/` adds the `aeroforge-web` Deployment/Service, a TLS
  Ingress routing the whole origin to the web Service, the
  `aeroforge-web-config` ConfigMap with the public OIDC/PKCE runtime config, the
  `aeroforge-migrate` Job, and web NetworkPolicies. The existing API, worker,
  solver-sandbox, RBAC, and shared-PVC controls are preserved.
- `scripts/run-production-migrations.py` (in the immutable API/runner image)
  applies `integration/migrations/` in order, records SHA-256 checksums in
  `schema_migrations`, and is idempotent. The Kubernetes migration Job runs it
  before the API/worker enable gates are turned on.
- `deploy/k8s/production/networkpolicy.yaml` includes `aeroforge-migration-egress`
  for the migration Job pod. It allows only DNS (TCP/UDP 53) and PostgreSQL
  (TCP 5432); replace the documented PostgreSQL CIDR with the reviewed endpoint.
- `.github/workflows/production-web-image.yml` and
  `scripts/verify-production-web-image.sh` define CI build and runtime checks
  for `deploy/production/web.Dockerfile` (`nginx -t`, routes, CSP and security
  headers, same-origin 401, and fail-closed startup) with verified immutable
  Node/nginx base digests. The workflow is defined but did not run in this
  sandbox.
- `.github/workflows/production-k8s-smoke.yml` and `scripts/ci-k8s-smoke.sh`
  define a disposable kind + Calico CI smoke test for strict manifests, Pod
  Security `restricted` admission, NetworkPolicy enforcement, worker RBAC, and
  the production migration Job with an idempotent rerun against in-cluster
  PostgreSQL. The workflow is defined but did not run in this sandbox.

The browser built-in auth contract is `/job-service-config.json` with schema
`aeroforge.job-service.v1`: `projectId`, HTTPS `issuer`, `clientId`,
`audience`, `scopes`, same-origin `authorizationEndpoint`/`tokenEndpoint`
paths, and an app-origin `redirectUri`. The public client uses Authorization
Code + PKCE (S256), holds the access token in memory only, and keeps the CSP at
`connect-src 'self'` and `frame-src 'self'`. A host-supplied
`window.aeroforgeJobService` still takes precedence. See
[`deploy/production/README.md`](../deploy/production/README.md) for Dex and
Keycloak path examples and [`docs/same-origin-job-service.md`](same-origin-job-service.md)
for the full browser/API contract. The `redirectUri` must use the HTTPS app
origin.

Related runbooks: staging evidence and load/SSE checks in
[`docs/production-staging-verification.md`](production-staging-verification.md),
metrics and alerts in
[`docs/production-observability.md`](production-observability.md), JWKS and
secret rotation in [`docs/oidc-key-rotation.md`](oidc-key-rotation.md), and
image evidence in
[`docs/supply-chain-evidence.md`](supply-chain-evidence.md).

Required operator values, secret creation, OIDC claim mapping, the migration
sequence, and the verification steps are in
[`deploy/k8s/production/README.md`](../deploy/k8s/production/README.md). In
short: build and push the immutable API/worker and web images; replace all
manifest placeholders in a reviewed overlay; create
`aeroforge-production-secrets` and `aeroforge-oidc-jwks` out of band; configure
PostgreSQL, S3-compatible storage, the OIDC provider, DNS, TLS, and reviewed
NetworkPolicy CIDRs (including the migration Job's PostgreSQL egress policy);
apply with `AEROFORGE_ENABLE_PRODUCTION_API=false` and
`AEROFORGE_ENABLE_WORKER=false`; wait for `aeroforge-migrate`; provision the
project/tenant/membership rows; then enable both gates and run the staging
checks.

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
browser wiring, built-in OIDC/PKCE config, host adapter, authenticated
`/v1/cad/intent` route, and deployment gates are documented in
[`docs/same-origin-job-service.md`](same-origin-job-service.md). Without a host
adapter or a valid `/job-service-config.json` the production panel shows `Job
service unavailable` and disables job actions. It does not expose retrieval,
optimization, or multi-tenant job panels.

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

## Web gateway, OIDC, and Kubernetes verification limits

The production web image, Ingress, web ConfigMap, migration Job, web
NetworkPolicies, and optional monitoring manifests exist. New CI workflows and
helper scripts define repeatable checks for them, but the following were not
run in this sandbox because it has no container runtime, registry, cluster, or
OIDC provider:

- building or starting `deploy/production/web.Dockerfile`, or running `nginx -t`
  against the rendered server block. The `Production web image` workflow
  (`.github/workflows/production-web-image.yml` and
  `scripts/verify-production-web-image.sh`) defines these checks and must run on
  GitHub Actions or a Docker host before the image checks count as evidence;
- applying the kustomization, admission under Pod Security `restricted`,
  NetworkPolicy enforcement by the CNI, migration Job execution on PostgreSQL,
  and secret mounting. The `Production Kubernetes smoke` workflow
  (`.github/workflows/production-k8s-smoke.yml` and `scripts/ci-k8s-smoke.sh`)
  defines a disposable kind + Calico check for strict manifests, Pod Security,
  NetworkPolicy, worker RBAC, and the migration Job with an idempotent rerun.
  It was not run in this sandbox and does not replace a real staging cluster;
- verifying TLS termination, HTTP-to-HTTPS redirect, SSE non-buffering through
  the real ingress, and same-origin `/v1/`, `/health/`, `/oidc/`, and `/app/`
  routing;
- real OIDC sign-in, PKCE token exchange, issuer/audience/claims mapping, JWKS
  rotation with a real identity provider, and project membership authorization.
  The local mock-IdP browser E2E (`e2e/oidc-signin.spec.ts` with
  `scripts/serve-production-oidc-e2e.mjs`) passed against the loopback HTTPS
  test provider only. JWKS reload and claim-matrix tests passed locally, but
  no real IdP, kubelet Secret projection, or staging sign-in was run;
- capturing and validating real SBOM, vulnerability scan, provenance, and signed
  attestation evidence for production images.
  `scripts/capture-production-image-evidence.sh`,
  `scripts/check-production-image-evidence.py`, and
  [`docs/supply-chain-evidence.md`](supply-chain-evidence.md) are stub-tested
  only; no real image was built, scanned, or signed here, and no CI workflow was
  added for evidence capture;
- scraping `/metrics` or delivering alerts. The token-gated `/metrics` endpoint
  and optional `deploy/k8s/monitoring/production/` manifests have local contract
  tests only; no Prometheus Operator, Alertmanager, kube-state-metrics, or
  cluster apply was available;
- running `scripts/verify-production-staging.sh` or
  `scripts/load-test-production.py` against a real staging origin. Both scripts
  were tested on loopback stubs only; see
  [`docs/production-staging-verification.md`](production-staging-verification.md);
- browser OpenCADStudio handoff and a real `cad-parametric` job end to end via
  the production web gateway.

Local checks that did run include: manifest policy validation in skeleton mode
(`python3 scripts/check-production-manifests.py --allow-placeholders`), strict
validation of a resolved test-overlay fixture copy, YAML schema validation of
the production objects (excluding `kustomization.yaml`), shell/Node/Python
syntax checks for the web entrypoint and header renderer, header-renderer
checks against the CSP fixture, and focused unit/contract tests for
observability, OIDC JWKS reload and claims, staging/load scripts, and
supply-chain script validation. These checks do not substitute for the staging
checks in [`docs/same-origin-job-service.md`](same-origin-job-service.md),
[`deploy/k8s/production/README.md`](../deploy/k8s/production/README.md), and
[`docs/release-checklist.md`](release-checklist.md), nor for the workflow runs
listed above. Keep `AEROFORGE_ENABLE_PRODUCTION_API` and
`AEROFORGE_ENABLE_WORKER` at `false` and keep production traffic and protected
data off the deployment until the staging evidence is recorded.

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
- `scripts/run-production-migrations.py` and the `aeroforge-migrate` Job for
  ordered, checksum-verified, idempotent schema application;
- `deploy/production/` for the web image, same-origin gateway, built-in OIDC
  configuration, and OpenCADStudio serving, plus the completed web/Ingress
  manifests in `deploy/k8s/production/`;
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
  returns 503;
- `integration/aeroforge_integration/observability.py` and the optional
  monitoring manifests in `deploy/k8s/monitoring/production/` for the
  token-gated `/metrics` endpoint and alerts, documented in
  [`docs/production-observability.md`](production-observability.md).

Before enabling it:

1. Provision PostgreSQL with encryption, backups, and a tested restore
   procedure. Run `scripts/run-production-migrations.py` (or wait for the
   `aeroforge-migrate` Job in `deploy/k8s/production/migration-job.yaml`) and
   retain its output. The migrations create the schema only; provision the
   tenant, user, project, and engineer/admin membership rows your pilot uses.
2. Provision encrypted object storage with tenant-scoped access, retention,
   deletion/legal-hold rules, and lifecycle logging.
3. Put the PostgreSQL DSN in the `aeroforge-production-secrets` Secret as
   `AEROFORGE_STORAGE_URL`; put S3-compatible credentials and any provider
   endpoint/region in that Secret. Put the reviewed JWKS document in the
   `aeroforge-oidc-jwks` Secret and mount it at
   `/var/run/aeroforge/oidc/jwks.json`. Validate the JWKS with
   `python3 scripts/check-oidc-jwks.py <jwks.json>`. Provide the OIDC issuer,
   audience, KMS/HSM key reference, and solver image digest in the reviewed
   ConfigMap. Plan JWKS rotation and Secret refresh with
   [`docs/oidc-key-rotation.md`](oidc-key-rotation.md); the API reloads JWKS on
   file change, unknown `kid`, and a 300-second TTL. If Prometheus scraping is
   enabled, put a strong `AEROFORGE_METRICS_TOKEN` in the Secret. Set
   `AEROFORGE_ENABLE_PRODUCTION_API=true` for the API and
   `AEROFORGE_ENABLE_WORKER=true` for the worker only after migration, Secrets,
   and project rows are complete. Do not route production traffic to `server.py`;
   that file is the SQLite local harness.
4. Generate the TypeScript client from the OpenAPI contract or keep the existing
   typed transport contract synchronized by CI.
5. Run restart, idempotency, retry, cancellation, heartbeat, duplicate-worker,
   quota, and cross-tenant tests against staging. Use
   `scripts/verify-production-staging.sh` and `scripts/load-test-production.py`
   to retain gateway and load/SSE evidence; they are loopback-stub-tested only.
6. Wire the browser through the production web image and either
   `/job-service-config.json` (built-in OIDC + PKCE) or a same-origin host OIDC
   adapter as described in [`docs/same-origin-job-service.md`](same-origin-job-service.md).
   The `projectId` must exist in PostgreSQL and the user's access token must
   carry the tenant, project, and engineer/admin role claims. Confirm
   `/v1/cad/intent` and `/v1/jobs` enforce OIDC, project scope, and membership
   before enabling the panels for pilot users.

## Identity and security last mile

Configure:

- OIDC issuer, audience, and a deployment-supplied JWKS file/reference, with
  the issuer matching `/job-service-config.json` and `AEROFORGE_OIDC_ISSUER`;
- a public OIDC client using Authorization Code + PKCE (S256), no client
  secret, and the exact redirect URI `https://<public-origin>/`; serve it under
  `/oidc` (Dex issuer path or Keycloak `KC_HTTP_RELATIVE_PATH=/oidc`) so the web
  `/oidc/` proxy keeps the CSP at `connect-src 'self'`;
- access-token `aud` matching `aeroforge-api` and `tenant_id`/`tid`, `roles`,
  and `project_ids` claims matching `integration/aeroforge_integration/oidc.py`;
- server-side role and tenant/project authorization;
- KMS/HSM signing-key reference and rotation procedure; follow
  [`docs/oidc-key-rotation.md`](oidc-key-rotation.md) for JWKS and Secret
  rotation, and validate the mounted JWKS with `scripts/check-oidc-jwks.py`;
- HTTPS ingress with exact origin/CORS/CSRF policy;
- rate limits, request-size limits, concurrency quotas, and abuse controls;
- rootless, read-only worker execution with reviewed egress, plus a separate
  no-egress solver pod;
- audit event retention and alerting;
- independent threat-model and penetration review.

`integration/aeroforge_integration/oidc.py` validates RS256/ES256 JWTs, drops
unknown roles, and safely reloads the mounted JWKS file. It does not replace an
identity provider, operator key rotation (see
[`docs/oidc-key-rotation.md`](oidc-key-rotation.md)), ingress, or a security
review.

## Operations gate

Before staged rollout, record:

- queue depth, job latency, CPU, memory, disk, and failure-rate dashboards;
- alerts and on-call ownership, including a live scrape and alert delivery
  check for the optional manifests in `deploy/k8s/monitoring/production/` (see
  [`docs/production-observability.md`](production-observability.md));
- cancellation/timeout and failed-run retention tests;
- backup/restore and disaster-recovery objectives;
- staging deployment with the same images and configuration shape, including
  saved output from `scripts/verify-production-staging.sh` and
  `scripts/load-test-production.py`;
- a measured Kubernetes worker and solver-pod run, including the real-cluster
  smoke test output;
- a measured Slurm run only if Slurm is part of the supported product;
- internal pilot, design-partner pilot, and general-availability approvals.

Until these records exist, production configuration must remain fail-closed and
the system must not process protected or customer data. This includes keeping
`AEROFORGE_ENABLE_PRODUCTION_API` and `AEROFORGE_ENABLE_WORKER` at `false`
until the migration, Secrets, database rows, OIDC configuration, and staging
verification are complete.
