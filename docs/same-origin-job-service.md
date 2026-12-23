# Same-origin job service wiring for the production CAD panels

**Status date:** 2026-12-22
**Applies to:** `cad-studio-v2` production browser build; production API and
worker in `integration/aeroforge_integration/`.

This document defines the reviewed path to connect the production CAD Job,
Geometry, and Export panels to a separately deployed CadQuery/Gmsh job service.
The static release still does not bundle an engine service or browser sign-in.
The deployment host supplies an OIDC sign-in adapter and a same-origin `/v1`
route. Without that adapter, the production panels fail closed.

## What is implemented

- **Authenticated production API route:** `POST /v1/cad/intent` now exists in
  `production_api.py`. It requires an OIDC bearer token, `X-Project-ID` matching
  the token's single project, an `engineer` or `admin` token role, and an
  engineer/admin `project_members` row in PostgreSQL. It parses only the three
  deterministic prompt-supported CAD templates (`wedge-2d`,
  `mounting-bracket-3d`, and `flange-3d`) and writes a `cad.intent.parse` audit
  event. The typed job route also accepts explicit `general-3d`,
  `step-import-3d`, and `assembly-3d` requests. It does not accept a prompt
  through `GET` or query parameters.
- **Production job/artifact routes:** `POST /v1/jobs`, `GET /v1/jobs/{id}`,
  `POST /v1/jobs/{id}/cancel`, `GET /v1/jobs/{id}/events`, and
  `GET /v1/jobs/{id}/artifacts/{name}` require the same OIDC bearer token and
  `X-Project-ID` project scope. Job submission also requires an engineer/admin
  project member, the registered `cad-parametric` engine, and a valid typed
  request. Artifact downloads require a succeeded job and manifest integrity.
- **Browser host adapter:** `src/lib/jobService.ts` reads a host-supplied
  `window.aeroforgeJobService` object with:
  ```js
  window.aeroforgeJobService = {
    projectId: '<project-uuid>',
    getAccessToken: async () => '<fresh OIDC access token>',
  };
  ```
  The app calls `getAccessToken()` immediately before each request. It does not
  store the token, log it, or accept an alternate API origin. The API path is
  fixed to same-origin `/v1`.
- **Ready and fail-closed panels:** CAD Job uses the adapter for the intent
  parser, job submission, job status, SSE events, cancellation, and artifact
  verification. Geometry and Export use the same adapter for manifest artifact
  downloads. In the production build, a missing or malformed adapter disables
  CAD Job actions and shows `Job service unavailable: ...`; no unauthenticated
  request is sent. The demo build keeps its local Vite proxy behavior when no
  adapter is present.
- **Tests:** `src/lib/jobService.test.ts` checks the adapter, token refresh and
  failure paths, header injection, and fail-closed transport. Production API
  tests cover missing auth, missing/mismatched project scope, viewer role,
  viewer membership, multiple projects, success, invalid prompts, extra fields,
  and audit events.

## Host adapter contract

The deployment host must set `window.aeroforgeJobService` before the release
app script runs. It must be a real object, not a Promise or a getter that
fetches late. `getAccessToken` may be async and must return a current OIDC
access token with no whitespace.

Recommended host pattern:

1. Sign in with OIDC Authorization Code + PKCE using your identity provider.
   Keep the client secret out of the browser; public clients must use PKCE.
2. Expose a small same-origin host script, for example
   `/job-service-bootstrap.js`, that sets the adapter before the app's inline
   script. The generated production CSP already allows `'self'` scripts, so an
   external same-origin script does not need a new hash. Example deployment
   template ordering:
   ```html
   <script src="/job-service-bootstrap.js"></script>
   <!-- release index.html inline app script follows -->
   ```
   The release artifact is a single HTML file. Add the bootstrap through the
   deployment host/template or edge layer and record the checksum of the served
   HTML. Do not put tokens or client secrets in the HTML or in the bootstrap
   file.
3. The adapter reads the token from the host's OIDC library on demand:
   ```js
   window.aeroforgeJobService = {
     projectId: '<project-uuid-from-the-tenant>',
     getAccessToken: async () => {
       const token = await hostOidc.currentAccessToken(); // in-memory or host-managed session
       if (!token) throw new Error('Sign in required');
       return token;
     },
   };
   ```
4. The token must contain a provisioned `tenant_id`/`tid`, a known `sub`, the
   configured audience and issuer, and exactly one project UUID in
   `project_ids`. For CAD jobs and intent parsing it must carry the `engineer`
   or `admin` role. The database must also contain an engineer/admin
   `project_members` row for that user and project. The `projectId` in the
   adapter must equal the token's single project and the `X-Project-ID` header.
5. If sign-in is not complete, or the token provider throws, the panel shows an
   authentication error and sends no job request. Do not retry with a missing
   token or a different project.

The app never writes the access token to `localStorage` or `sessionStorage`.
The host owns OIDC session handling and should follow its own token lifetime,
refresh, logout, and browser-storage policy.

## Same-origin routing

Deploy the static release at the reviewed HTTPS origin (for example
`https://app.example.com/`) and route `/v1/` to the production API Service in
the same origin. Do not enable cross-origin browser access for the job service.

Example NGINX location rules for the same origin:

```nginx
# Static release: serve the built index.html, _headers equivalent, and the
# host-owned /job-service-bootstrap.js. Apply CSP and security headers.
location / {
    root /srv/aeroforge/release;
    try_files $uri /index.html;
}

# Same-origin job API. Keep the /v1 prefix; do not buffer SSE.
location /v1/ {
    proxy_pass http://aeroforge-api.aeroforge.svc.cluster.local:80;
    proxy_http_version 1.1;
    proxy_buffering off;
    proxy_request_buffering off;
    proxy_read_timeout 3600s;
    proxy_set_header Host $host;
    proxy_set_header Authorization $http_authorization;
    proxy_set_header X-Project-ID $http_project_id;
    proxy_set_header Last-Event-ID $http_last_event_id;
}
```

The API Service is `aeroforge-api:80` in the `aeroforge` namespace; it forwards
to container port 8000. Keep the API's `AEROFORGE_PUBLIC_ORIGIN` equal to the
browser HTTPS origin. The production NetworkPolicy allows API ingress only from
the reviewed ingress namespace; adjust the selector or namespace label in a
reviewed overlay if the proxy runs elsewhere. Do not expose the API Service
directly to the internet without the same-origin authentication and TLS design.

The static release's CSP, `_headers`, and `vercel.json` must stay in place.
The browser calls only relative `/v1/...` paths, so no CORS relaxation is
needed.

## Required deployment gates

Complete these before sending protected or customer CAD jobs:

1. **Images and provenance:** build the API and worker from reviewed immutable
   runner images. Record `repository@sha256:...` digests, SBOM/package
   inventory, vulnerability scan, and provenance/attestation. Keep
   `AEROFORGE_WORKER_IMAGE` and `AEROFORGE_WORKER_IMAGE_DIGEST` immutable.
2. **Durable services:** provision PostgreSQL with migrations `001` through
   `004`, backups, and a tested restore; provision encrypted object storage with
   tenant-scoped access, retention, and deletion rules; provision the KMS/HSM
   signing-key reference. Keep secrets in Kubernetes Secrets or an approved
   secret manager, never in ConfigMaps or source files.
3. **OIDC:** configure `AEROFORGE_OIDC_ISSUER`, `AEROFORGE_OIDC_AUDIENCE`, and
   the mounted `AEROFORGE_OIDC_JWKS_FILE`. Provision tenant, user, project, and
   engineer/admin membership rows. Do not trust a token role without the
   matching project membership gate. Use the same issuer/audience as the
   browser sign-in.
4. **API enable gate:** set `AEROFORGE_ENABLE_PRODUCTION_API=true` only after
   every readiness check passes. `production_app.py` stays fail-closed and
   returns 503 for `/v1/...` when disabled or when configuration is incomplete.
   Do not route production traffic to `server.py` (the SQLite local harness).
5. **Worker and solver isolation:** set `AEROFORGE_ENABLE_WORKER=true` only with
   the reviewed worker deployment. The worker must run rootless with a read-only
   root filesystem and a seccomp/AppArmor profile; it creates isolated solver
   Jobs instead of running CadQuery/Gmsh/SU2 in the worker pod. Solver pods have
   no service-account token, no ingress or egress, a read-only root filesystem,
   non-root UID/GID, dropped capabilities, and mount only the shared work PVC
   and bounded `/tmp`. The worker Role may manage only `batch/jobs` in its
   namespace. The `aeroforge-solver-sandbox` NetworkPolicy must deny all
   ingress and egress, and the default-deny policy must cover the namespace.
6. **Authorization and audit:** keep OIDC/RBAC enabled on every `/v1` route;
   audit allows and denies. Do not weaken the project-header, role, or
   membership checks to make a panel work.
7. **Operations:** rate limits, request-size limits, concurrency quotas,
   retention, alerting, backup/restore, incident ownership, and an independent
   security review are still required. See
   [`docs/production-operator-handoff.md`](production-operator-handoff.md) and
   [`deploy/k8s/production/README.md`](../deploy/k8s/production/README.md).

The calibrated unstructured SU2 wedge evidence in
[`docs/unstructured-wedge-run-2026-12-22.md`](unstructured-wedge-run-2026-12-22.md)
covers the physics/extraction gate only. It does not replace deployment,
isolation, backup, identity, or cluster-smoke evidence.

## Staging verification checklist

After deploying the same-origin route, run these checks and keep the outputs:

1. Request `/v1/cad/intent` with no token: expect 401 and `WWW-Authenticate:
   Bearer`.
2. Request it with a viewer token or a token whose `X-Project-ID` does not match
   its single project: expect 403.
3. Request it with an engineer/admin token and matching project: expect 200 and
   `schema=aeroforge.cad-intent.v1` for a valid wedge prompt; a malformed prompt
   returns 422.
4. Submit `{"engine":"cad-parametric","request":{...}}` with the same headers
   and a lowercase SHA-256 `Idempotency-Key`; expect 202, queued then succeeded
   SSE events, and a manifest whose artifact hashes match downloads.
5. In the browser Network panel, confirm every API request is same-origin
   `/v1/...`, carries `Authorization: Bearer ...` and `X-Project-ID`, and
   returns without CORS preflight. Confirm the CAD Job panel shows
   `Job service: signed-in same-origin service`.
6. Run `python3 scripts/smoke-solver-pod.py --namespace aeroforge` on the
   staging/review cluster and retain its output. Confirm solver Jobs have the
   sandbox label, no service-account token, and no network access.
7. Record the deployed origin, commit, image digests, API/worker enable flags,
   OIDC issuer/audience, cluster/CNI version, and smoke-test output.

## Not verified here

This sandbox has no OIDC identity provider, production cluster, container
runtime, or registry. The backend route, adapter, header forwarding, fail-closed
behavior, and unit/API tests are verified locally; real IdP sign-in, ingress
routing, cluster NetworkPolicy enforcement, and a deployed CadQuery/Gmsh job have
not been run. Do not describe the service as production-ready until the staging
checklist and the operator handoff gates are complete.
