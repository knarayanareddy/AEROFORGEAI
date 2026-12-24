# Production Kubernetes deployment

These manifests deploy the production web gateway, API, durable worker,
migration Job, isolated solver Jobs, and supporting Services and NetworkPolicies
in the `aeroforge` namespace.

They are a resolved deployment skeleton, not evidence of a live deployment.
Image digests, Secret values, hostnames, CIDRs, storage class, ingress class,
and OIDC/database/object-store endpoints remain operator-supplied. Validate
your resolved overlay with:

```sh
python3 scripts/check-production-manifests.py <your-overlay-dir>
```

The command fails on remaining placeholders or any hard security finding
(root user, unpinned image, missing probes or NetworkPolicies, plaintext public
endpoints, or malformed `job-service-config.json`). The repository copy is
validated in skeleton mode with `--allow-placeholders`; that mode still rejects
hard findings but reports `INCOMPLETE`.

**Status in this sandbox:** no container runtime, registry, cluster, or OIDC
provider is available. The manifests were parsed and schema-validated, and the
manifest policy checks pass in skeleton mode, but no image was built, no
Manifest was applied, no ingress/TLS was configured, no migration Job ran, and
no browser sign-in or solver Job ran.

## Components

| File | Object(s) |
| --- | --- |
| `namespace.yaml` | `aeroforge` namespace with Pod Security `restricted` labels |
| `serviceaccount.yaml` | `aeroforge-api` (no token), `aeroforge-worker` (mounted token for solver Jobs) |
| `rbac.yaml` | namespaced Role/RoleBinding for the worker to manage only `batch/jobs` |
| `work-volume.yaml` | `ReadWriteMany` `aeroforge-work` PVC for worker and solver pods |
| `configmap.yaml` | API/worker production settings, fail-closed gates, and solver controls |
| `web-configmap.yaml` | public origin, API/OIDC upstreams, and `/job-service-config.json` |
| `migration-job.yaml` | one-shot `aeroforge-migrate` Job using the immutable API image and `scripts/run-production-migrations.py` |
| `api-deployment.yaml`, `api-service.yaml` | fail-closed production API Deployment and ClusterIP Service on port 80 -> 8000 |
| `worker-deployment.yaml` | durable worker; creates isolated solver Jobs; no ingress |
| `web-deployment.yaml`, `web-service.yaml` | unprivileged nginx gateway on 8080, ClusterIP Service on port 80 |
| `ingress.yaml` | TLS Ingress routing the whole HTTPS origin to `aeroforge-web` |
| `networkpolicy.yaml` | default deny, API, worker, solver sandbox, and web ingress/egress policies |

The web image is built from `deploy/production/web.Dockerfile`. The API,
worker, migration Job, and solver Jobs use the immutable runner image built from
`integration/container/Dockerfile` (or a reviewed API/worker image containing
the same Python package and `scripts/run-production-migrations.py`). Read both
image READMEs before building.

## Request path

1. The ingress terminates TLS for the reviewed host and sends all paths to
   `aeroforge-web:80`.
2. The web pod serves `/` (app with build-specific CSP), `/app/` and
   `/opencadstudio/` (OpenCADStudio with its own CSP meta tag),
   `/job-service-config.json`, and `/healthz`.
3. The web pod proxies `/v1/` and `/health/` to `http://aeroforge-api:8000`
   with buffering off for SSE. It forwards `Authorization`, `X-Project-ID`,
   `Idempotency-Key`, and `Last-Event-ID` unchanged.
4. The web pod proxies `/oidc/` to the HTTPS OIDC provider, keeping the `/oidc/`
   prefix. Configure the provider to serve its issuer under `/oidc` (see
   `deploy/production/README.md` for Dex and Keycloak examples).
5. The API reads PostgreSQL and the S3-compatible object store; the worker
   claims queued jobs, creates one no-egress solver Job per attempt via
   `batch/jobs`, reads the shared `aeroforge-work` PVC, and uploads only
   manifest-declared artifacts to the object store.

The browser never talks directly to the API Service, worker, solver, database,
object store, or identity provider. The browser CSP keeps `connect-src 'self'`
and `frame-src 'self'`.

## Required operator inputs

Replace every `REPLACE_WITH` value in a reviewed overlay copy (do not commit
real Secrets):

1. **Image digests**
   - `api-deployment.yaml`, `migration-job.yaml`: immutable API/runner image
     digest.
   - `worker-deployment.yaml`: immutable worker/runner image digest.
   - `configmap.yaml`: `AEROFORGE_WORKER_IMAGE` as
     `repository@sha256:<64 lowercase hex>` and
     `AEROFORGE_WORKER_IMAGE_DIGEST` as `sha256:<64 lowercase hex>` for the
     solver Jobs.
   - `web-deployment.yaml`: immutable web image digest built from
     `deploy/production/web.Dockerfile`.
2. **Secrets created out of band (never committed)**
   - `aeroforge-production-secrets` (namespace `aeroforge`) with at least:
     - `AEROFORGE_STORAGE_URL` - PostgreSQL DSN;
     - `AEROFORGE_S3_ACCESS_KEY`, `AEROFORGE_S3_SECRET_KEY`;
     - optional `AEROFORGE_S3_SESSION_TOKEN`, `AEROFORGE_S3_ENDPOINT`,
       `AEROFORGE_S3_REGION` as required by the object store.
     The API, worker, and migration Job all reference this Secret through
     `envFrom`. The PostgreSQL DSN is deliberately not in the ConfigMap.
   - `aeroforge-oidc-jwks` (namespace `aeroforge`) with key `jwks.json`: the
     reviewed provider's current JWKS document. The API mounts it read-only at
     `/var/run/aeroforge/oidc/jwks.json`; it does not fetch keys per request.
3. **Reviewed production ConfigMap values**
   - `AEROFORGE_PUBLIC_ORIGIN=https://<reviewed-host>`
   - `AEROFORGE_OIDC_ISSUER=https://<reviewed-host>/oidc` (Dex) or
     `https://<reviewed-host>/oidc/realms/<realm>` (Keycloak), identical to the
     provider's public issuer and the web `job-service-config.json` issuer.
   - `AEROFORGE_OIDC_AUDIENCE=aeroforge-api` (or the reviewed audience that
     matches the token `aud`).
   - `AEROFORGE_ARTIFACT_STORE_URL=s3://<bucket>/aeroforge` (or approved
     durable store URL).
   - `AEROFORGE_SIGNING_KEY_REF=<kms://... or approved KMS/HSM reference>`.
   - Keep `AEROFORGE_SOLVER_NETWORK_DISABLED=true`,
     `AEROFORGE_WORKER_ROOTLESS=true`,
     `AEROFORGE_WORKER_READ_ONLY_ROOT=true`, and
     `AEROFORGE_WORKER_SECCOMP_PROFILE=RuntimeDefault`.
   - Leave `AEROFORGE_ENABLE_PRODUCTION_API` and `AEROFORGE_ENABLE_WORKER` at
     `"false"` until the migration, Secrets, database rows, and identity
     plumbing are complete. Then set both to `"true"` in a reviewed overlay.
4. **Reviewed web ConfigMap values**
   - `AEROFORGE_PUBLIC_ORIGIN=https://<reviewed-host>`
   - `AEROFORGE_API_UPSTREAM=http://aeroforge-api:8000`
   - `AEROFORGE_OIDC_UPSTREAM=https://<reviewed-provider-host>` (scheme, host,
     optional port only; no path, no placeholder).
   - `job-service-config.json`:
     - `schemaVersion`: `aeroforge.job-service.v1`;
     - `projectId`: UUID of an existing project in PostgreSQL;
     - `issuer`: must equal `AEROFORGE_OIDC_ISSUER`;
     - `clientId`: registered public OIDC client (`aeroforge-web`);
     - `audience`: must equal `AEROFORGE_OIDC_AUDIENCE`;
     - `scopes`: include `openid`;
     - `authorizationEndpoint` and `tokenEndpoint`: same-origin `/oidc/...`
       paths from the provider examples;
     - `redirectUri`: `https://<reviewed-host>/` (exactly registered at the
       provider).
5. **Ingress and cluster networking**
   - `ingress.yaml`: host, ingress class, TLS Secret name, and cert-manager
     cluster issuer (or remove/replace the cert-manager annotation for the
     reviewed TLS method).
   - `networkpolicy.yaml`: replace all documentation CIDRs (`192.0.2.0/24`,
     `198.51.100.0/24`, `203.0.113.0/24`) with reviewed PostgreSQL,
     object-store, Kubernetes API server, and OIDC provider CIDRs. If an
     endpoint is an in-cluster Service or an ingress controller uses different
     namespace labels, use a reviewed namespaceSelector/podSelector peer
     instead. Keep all endpoints port-scoped.
   - `work-volume.yaml`: reviewed `ReadWriteMany` storage class.
   - `serviceaccount.yaml`, `rbac.yaml`: keep the worker token and namespaced
     `batch/jobs` Role; do not grant pod, Secret, or cluster-wide permissions.
   - Solver pods remain labelled `solver-sandbox`, have no service-account
     token, no ingress, and no egress. Keep `aeroforge-solver-sandbox` and
     `aeroforge-default-deny`.

## Database and tenant setup

The migration Job runs `scripts/run-production-migrations.py` inside the API
image. It applies `integration/migrations/001..004` in order, records filenames
and SHA-256 checksums in `schema_migrations`, refuses edited historical
migrations, and is idempotent on rerun.

The migrations create the schema; they do not create production users, tenants,
projects, or project memberships. Before exposing the browser panel, provision
reviewed rows so:

- the `projectId` in `job-service-config.json` matches a `projects` row;
- the signed-in user has an `engineer` or `admin` membership in that project;
- the user's access token contains `tenant_id` (or `tid`), `roles` with
  `engineer`/`admin`, `project_ids` containing the project UUID, and `aud`
  matching `AEROFORGE_OIDC_AUDIENCE`.

## Operator procedure

1. Build and push the runner/API/worker image and the web image with approved
   base digests; record image digests, SBOM, scan, and attestation evidence.
2. Create a reviewed overlay outside the repository (or a private environment
   overlay) with all placeholders replaced in ConfigMaps, Deployments, Job,
   Ingress, and NetworkPolicies. Run
   `python3 scripts/check-production-manifests.py <overlay-dir>`; do not
   continue until it reports `PASS`.
3. Create the `aeroforge` namespace, TLS Secret/certificate resources, and the
   `aeroforge-production-secrets` and `aeroforge-oidc-jwks` Secrets out of band.
4. Configure PostgreSQL, the S3-compatible bucket and credentials, the OIDC
   provider/client/claims, DNS, and the ingress controller. Download the JWKS
   into `aeroforge-oidc-jwks`.
5. Apply the reviewed kustomization with both enable gates still `"false"`.
   Confirm the API stays fail-closed and the web pod serves `/healthz`.
6. Wait for the migration Job:

   ```sh
   kubectl -n aeroforge wait --for=condition=complete job/aeroforge-migrate --timeout=10m
   kubectl -n aeroforge logs job/aeroforge-migrate
   ```

   The Job is included in `kustomization.yaml` for the first apply and has
   `ttlSecondsAfterFinished: 600`. For a later migration run, delete the
   finished Job and re-apply it (or run the script in a reviewed one-shot pod).
   Never put credentials in command arguments.
7. Provision the project/tenant/user membership rows described above.
8. In a reviewed overlay only, set `AEROFORGE_ENABLE_PRODUCTION_API=true` and
   `AEROFORGE_ENABLE_WORKER=true`. Apply and confirm:
   - API `/health/ready` returns 200 and reports `ready: true`;
   - worker logs show the durable loop started (not the disabled-gate exit);
   - `/` returns the app with CSP and HSTS headers;
   - `/app/VERSION.json` returns the pinned OpenCADStudio version and
     `/app/LICENSE` is reachable;
   - `/job-service-config.json` returns the reviewed public config;
   - an unauthenticated `/v1/cad/intent` returns 401 with
     `WWW-Authenticate: Bearer`;
   - browser sign-in completes through `/oidc/` and returns to `/`, with no CORS
     preflight and all API calls same-origin `/v1/...`.
9. Run the staging checklist in `docs/same-origin-job-service.md` and the
   real-cluster smoke test:

   ```sh
   python3 scripts/smoke-solver-pod.py --namespace aeroforge
   ```

10. Retain evidence for: OIDC login and claims, a real `cad-parametric` job
    reaching `succeeded` through the browser with manifest-verified artifact
    hashes, solver-pod isolation, NetworkPolicy enforcement, backup/restore, and
    alerting. Until then, keep production traffic and protected data off the
    deployment.

## Network policy details

- `aeroforge-default-deny` denies all ingress and egress in the namespace.
- `aeroforge-api-ingress` accepts TCP 8000 only from the reviewed ingress
  controller namespace and the same-namespace `web` pods.
- `aeroforge-api-egress` allows DNS, PostgreSQL on TCP 5432, and the object store
  on TCP 443 only.
- `aeroforge-worker-egress` has no ingress and allows only DNS, the Kubernetes
  API server on TCP 443, PostgreSQL on TCP 5432, and the object store on TCP 443.
- `aeroforge-migration-egress` selects the migration Job and allows only DNS
  and PostgreSQL on TCP 5432. It has no ingress rules; the default deny covers
  ingress.
- `aeroforge-solver-sandbox` selects `solver-sandbox` and denies all ingress and
  egress.
- `aeroforge-web-ingress` accepts TCP 8080 only from the reviewed ingress
  controller namespace.
- `aeroforge-web-egress` allows only DNS, same-namespace API pods on TCP 8000,
  and the reviewed OIDC provider CIDR on TCP 443. Add a reviewed
  namespaceSelector/podSelector peer if the OIDC provider is an in-cluster
  Service in another namespace; do not widen egress to all HTTPS.

NetworkPolicy enforcement depends on the cluster CNI. The web/API/worker split
above is not a claim that policy is enforced until the staging smoke test
verifies it.

## Disposable CI smoke test

`.github/workflows/production-k8s-smoke.yml` runs `scripts/ci-k8s-smoke.sh` on
pull requests and pushes to `main`. The job creates a disposable kind cluster
with pinned node and Calico images, renders a temporary test-only overlay from
this directory, and runs strict `scripts/check-production-manifests.py` on it.
It then checks:

- Pod Security `restricted` admits the production workloads and rejects a root
  test pod;
- Calico enforces the production NetworkPolicies: default-deny blocks a
  default-namespace pod, solver-sandbox pods cannot reach any peer, and web pods
  can reach API pods only on the allowed port;
- worker RBAC manages only `batch/jobs` in `aeroforge`;
- the production `migration-job.yaml` applies `001..004` against in-cluster
  PostgreSQL, records 4 checksummed rows, and is idempotent on rerun.

The job builds a minimal CI-only migration test image from
`deploy/k8s/ci/migrate.Dockerfile`. It is not the production runner image and
does not publish it. The test overlay uses test-only hostnames, a test UUID,
and test-only CI image digests; it is never committed or deployed. The smoke
test fails closed if the production NetworkPolicies do not permit the migration
Job's egress to DNS (TCP/UDP 53) and PostgreSQL (TCP 5432); it does not add a
CI-only allow rule to hide a production policy gap.

This job does not replace staging verification: it does not run real OIDC
sign-in, ingress/TLS, object storage, the real runner image, or a solver Job.

## Validation limits

- No `kubectl`, container runtime, registry, cluster, or OIDC provider exists
  in this sandbox: image build/push, `kubectl apply`, ingress/TLS, NetworkPolicy
  enforcement, migration Job execution, real IdP sign-in, and real CAD job
  execution were not run here.
- The manifest policy script and YAML schema validation run locally (see
  `docs/production-operator-handoff.md`). They do not prove cluster admission,
  CNI policy, or runtime behavior.
- The disposable CI smoke job in `.github/workflows/production-k8s-smoke.yml`
  is defined for GitHub Actions runners with Docker; it must run in CI or on a
  Docker/kind host before its checks count as evidence.
- `docs/same-origin-job-service.md`, `docs/production-operator-handoff.md`, and
  `docs/release-checklist.md` list the staging checks and evidence required
  before claiming end-to-end production readiness.
