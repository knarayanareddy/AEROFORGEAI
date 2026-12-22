# Production Kubernetes foundation

These manifests are a hardened deployment skeleton, not a claim that the
production service is deployable from this repository as-is. They intentionally
contain unresolved image digests, endpoint CIDRs, storage class, and external
service references. Run `scripts/check-production-manifests.py` after
substituting reviewed values.

Required operator inputs:

- API and worker image digests, built from the immutable runner process. The
  worker uses the same immutable runner image for worker-created solver Jobs.
- Secret references for OIDC/JWKS, PostgreSQL, object storage, and KMS/HSM.
- Explicit enable gates after review: `AEROFORGE_ENABLE_PRODUCTION_API=true`
  for the API and `AEROFORGE_ENABLE_WORKER=true` for the worker. The manifests
  keep the API gate false by default.
- Reviewed PostgreSQL, object-store, and Kubernetes API server endpoint CIDRs
  and ports to replace the documentation ranges in `networkpolicy.yaml`.
- A reviewed ReadWriteMany storage class and backend for `aeroforge-work` in
  `work-volume.yaml`.
- Reviewed ingress/TLS/CSRF/origin configuration. Route the browser app and
  `/v1/` through the same HTTPS origin as described in
  [`docs/same-origin-job-service.md`](../../../docs/same-origin-job-service.md);
  keep `Authorization`, `X-Project-ID`, and SSE buffering behavior correct at
  the proxy.
- Browser OIDC host adapter (`window.aeroforgeJobService`) and same-origin
  bootstrap script; the static panels fail closed without it.
- Backup, restore, retention, alerting, and security-review evidence.

Same-origin browser wiring:

- The API Service (`aeroforge-api:80` to container port 8000) must be reachable
  from the reviewed ingress/reverse proxy at `/v1/`. The browser sends the OIDC
  bearer token and `X-Project-ID`; the proxy must forward both headers and must
  not buffer server-sent events.
- The static release and the host-owned `/job-service-bootstrap.js` are served
  on the same HTTPS origin. The bootstrap sets `window.aeroforgeJobService`
  before the app starts; see `docs/same-origin-job-service.md` for the exact
  contract and staging checks.
- Do not expose PostgreSQL, the object store, or solver pods through this
  route. The API only accepts registered engines and the worker publishes only
  manifest-declared artifacts.

Network rules:

- `aeroforge-default-deny` denies all ingress and egress in the namespace.
- The API and worker have no broad internet egress.
- The API can send egress only to cluster DNS, PostgreSQL on TCP 5432, and the
  object store on TCP 443. It accepts ingress on TCP 8000 only from the
  reviewed ingress namespace.
- The worker can send egress only to cluster DNS, the Kubernetes API server on
  TCP 443, PostgreSQL on TCP 5432, and the object store on TCP 443. It accepts
  no ingress. The worker needs the API server rule to create, poll, and delete
  solver Jobs.
- `aeroforge-solver-sandbox` denies all ingress and egress for pods labelled
  `app.kubernetes.io/component: solver-sandbox`. This selector matches the
  solver Job pods created by the worker.

Solver execution split:

- The worker does not run the solver subprocess in its own pod. It creates one
  Kubernetes Job per claimed attempt through the namespaced Role in
  `rbac.yaml`. The Job pod carries the `solver-sandbox` label, sets
  `automountServiceAccountToken: false`, runs non-root with a read-only root
  filesystem and seccomp `RuntimeDefault`, and has no ingress or egress.
- Worker and solver pods mount only the shared `aeroforge-work` claim at
  `/work`. Job parameters pass as container environment variables. The solver
  writes artifacts under `/work/jobs`; the worker reads them there and uploads
  them to the object store.
- `AEROFORGE_SOLVER_NETWORK_DISABLED=true` records that network isolation
  applies to the solver pod. It is not a worker-pod setting: the worker still
  needs PostgreSQL, object-store, and Kubernetes API access.
- The solver image is `AEROFORGE_WORKER_IMAGE` and must be an immutable
  `repository@sha256:<digest>` reference. The runner image includes
  `integration/run_wedge_pipeline.sh` and `scripts/build-su2-wedge.py` under
  `/opt/aeroforge`. The worker passes `AEROFORGE_REPO_ROOT=/opt/aeroforge` to
  solver Jobs, and the solver entrypoint also finds the pipeline script from
  the package location when the variable is not set.
