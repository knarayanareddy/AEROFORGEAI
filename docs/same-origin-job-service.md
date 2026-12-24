# Same-origin job service wiring for the production CAD panels

**Status date:** 2026-12-24
**Applies to:** `cad-studio-v2` production browser build; production API and
worker in `integration/aeroforge_integration/`.

This document defines the reviewed path to connect the production CAD Job,
Geometry, and Export panels to a separately deployed CadQuery/Gmsh job service.
The static release does not bundle an engine service. For sign-in, the
production browser has a built-in same-origin OIDC Authorization Code + PKCE
adapter driven by `/job-service-config.json`; a deployment host can still
provide `window.aeroforgeJobService`, which takes precedence. Without runtime
config or a host adapter, the production panels fail closed.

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
- **Built-in OIDC sign-in:** `src/lib/oidcJobService.ts` reads
  `/job-service-config.json` at startup in the production build and runs an
  Authorization Code + PKCE (S256) public-client flow against same-origin
  authorization and token endpoints. On success it installs a
  `window.aeroforgeJobService` adapter so the rest of the app keeps the same
  host contract. See [Built-in OIDC runtime config](#built-in-oidc-runtime-config).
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
  failure paths, header injection, and fail-closed transport.
  `src/lib/oidcJobService.test.ts` checks config validation, the RFC 7636 S256
  PKCE vector, authorization URL parameters, callback exchange, state mismatch,
  token exchange failure, host precedence, missing config, and that tokens are
  not persisted. Production API tests cover missing auth, missing/mismatched
  project scope, viewer role, viewer membership, multiple projects, success,
  invalid prompts, extra fields, and audit events. `e2e/oidc-signin.spec.ts`
  runs the built production app in Chromium against a loopback HTTPS test
  identity provider. It checks the PKCE token exchange, in-memory token use,
  callback query cleanup, bad callback state, and failed token exchange; it is
  not a real identity provider sign-in test.

## Built-in OIDC runtime config

The production build calls `initializeJobService()` in `src/main.tsx` before
React renders. If `window.aeroforgeJobService` is already present (valid or
malformed), initialization does nothing and the host contract applies.
Otherwise, in the production profile only, the app fetches same-origin
`/job-service-config.json` with `cache: 'no-store'`.

Required JSON schema:

```json
{
  "schemaVersion": "aeroforge.job-service.v1",
  "projectId": "11111111-1111-4111-8111-111111111111",
  "issuer": "https://id.example.com/realms/aeroforge",
  "clientId": "aeroforge-web",
  "audience": "aeroforge-api",
  "scopes": ["openid", "profile", "email"],
  "authorizationEndpoint": "/oidc/auth",
  "tokenEndpoint": "/oidc/token",
  "redirectUri": "https://app.example.com/"
}
```

Validation rules:

- `schemaVersion` must be `aeroforge.job-service.v1`.
- `projectId` must be a UUID. It must match the token's single project and the
  provisioned project membership.
- `issuer` must be an `https://` URL without credentials. The browser does not
  fetch issuer discovery; the API uses `AEROFORGE_OIDC_ISSUER` and the mounted
  JWKS file, and both must use the same issuer.
- `clientId` and `audience` are required non-whitespace strings. `scopes` is a
  non-empty array of valid scope tokens and must include `openid`.
- `authorizationEndpoint` and `tokenEndpoint` must be same-origin absolute
  paths that start with `/` (not `//`), contain no `#` or backslash, and resolve
  to the app origin. Cross-origin endpoints are rejected so the production CSP
  keeps `connect-src 'self'`.
- `redirectUri` is required. It must use the HTTPS app origin, start with `/`,
  and may not contain credentials, a query, or a hash. Do not omit it or rely on
  an implicit default. Register this exact URI for the public client. A callback
  on a different path is rejected and cleaned without a token exchange.
- The config file is public runtime configuration. Never put a client secret,
  access token, or other secret in it. Public browser clients use PKCE without a
  client secret.

Flow and storage behavior:

1. On a normal page load with no `code`, `error`, or pending `state` callback,
   the app generates a 43-character URL-safe PKCE verifier, random `state` and
   `nonce`, and the S256 `code_challenge`. It stores only `verifier`, `state`,
   and `redirectUri` in `sessionStorage` under
   `aeroforge.job-service.oidc.v1`, then redirects the top-level browser to the
   authorization endpoint with `response_type=code`, `client_id`,
   `redirect_uri`, `scope`, `state`, `nonce`, `code_challenge`, and
   `code_challenge_method=S256`.
2. On the callback path, the app checks that saved pending state exists, that
   the callback `state` matches, and that the saved redirect URI matches the
   current config. It consumes the one-time pending record, removes OIDC callback
   query parameters with `history.replaceState` (keeping unrelated query
   parameters), and posts `grant_type=authorization_code`, `code`,
   `redirect_uri`, `client_id`, and `code_verifier` as
   `application/x-www-form-urlencoded` to the token endpoint.
3. On a valid token response (`access_token` with Bearer type and a positive
   `expires_in`), the app installs `window.aeroforgeJobService` with the
   configured `projectId` and an in-memory `getAccessToken` closure. The access
   token is held only in memory and is never written to `localStorage` or
   `sessionStorage`. When `expires_in` has elapsed, token access fails closed and
   asks for a page reload.
4. If config fetch returns 404, the app keeps the default `Job service unavailable:
   Job service is not configured...` state and does not redirect. For HTTP
   failures, invalid JSON, schema failures, provider errors, state/config
   mismatches, or token exchange failures, the app shows a clear unavailable
   reason, cleans callback query parameters, and stays on the page. A failed
   callback consumes pending state and does **not** redirect again in a loop.
   After a failure, reload the page to start a new authorization attempt.
5. Reload after sign-in starts a new authorization request because the token is
   in memory only. With an active identity-provider session this normally
   completes without user interaction. There is no silent refresh token flow,
   and the browser does not validate the ID token; the API validates the access
   token issuer, audience, signature, roles, tenant, and project scope.

## Host adapter contract

The deployment host may instead set `window.aeroforgeJobService` before the
release app script runs. A host adapter always takes precedence over the
built-in runtime config; a malformed host adapter stays fail-closed and is not
replaced by `/job-service-config.json`. It must be a real object, not a Promise
or a getter that fetches late. `getAccessToken` may be async and must return a
current OIDC access token with no whitespace.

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
refresh, logout, and browser-storage policy. Host adapter setup is optional
when the built-in runtime config is deployed.

## Same-origin routing

Deploy the static release at the reviewed HTTPS origin (for example
`https://app.example.com/`) and route `/v1/` to the production API Service in
the same origin. Do not enable cross-origin browser access for the job service.

Example NGINX location rules for the same origin:

```nginx
# Static release: serve index.html, _headers equivalent, the public
# /job-service-config.json, and optional host /job-service-bootstrap.js.
# Apply CSP and security headers to AeroForge HTML only.
location / {
    root /srv/aeroforge/release;
    try_files $uri /index.html;
}

# Built-in OIDC public-client endpoints, reverse-proxied to the identity
# provider. The trailing slash rewrites /oidc/auth to <provider>/auth (Dex);
# adjust the proxy_pass path for Keycloak or another provider. Keep the public
# issuer equal to AEROFORGE_OIDC_ISSUER.
location /oidc/ {
    proxy_pass https://id.example.com/;
    proxy_http_version 1.1;
    proxy_set_header Host id.example.com;
    proxy_set_header X-Forwarded-Proto https;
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

When using the built-in flow, the static host must serve
`/job-service-config.json` as `application/json` with `Cache-Control: no-store`
and must not let the SPA fallback return `index.html` for that path. The
config's `authorizationEndpoint` and `tokenEndpoint` paths must match the
reverse-proxy locations on the app origin. The callback is a normal same-origin
navigation to `redirectUri`; no CORS relaxation or `connect-src` expansion is
needed.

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
   browser sign-in. For the built-in flow, serve the reviewed public
   `/job-service-config.json`, register the exact `redirectUri` on a public
   PKCE client (no client secret), and proxy the configured same-origin
   authorization and token paths to the provider. Set the client's audience
   mapper/claim so issued access tokens carry `aud` equal to
   `AEROFORGE_OIDC_AUDIENCE`, plus `tenant_id`, `roles`, and one `project_ids`
   UUID.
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
6. For built-in sign-in, confirm `/job-service-config.json` returns 200 JSON
   with `Cache-Control: no-store`, the browser redirects to the same-origin
   `/oidc/...` authorization endpoint, the provider returns to the registered
   `redirectUri`, and the CAD Job panel becomes enabled. Confirm `code` and
   `state` are gone from the address bar and that `localStorage` and
   `sessionStorage` hold no access token. Confirm a bad callback state or
   failed token exchange leaves the panel unavailable without a redirect loop.
7. Run `python3 scripts/smoke-solver-pod.py --namespace aeroforge` on the
   staging/review cluster and retain its output. Confirm solver Jobs have the
   sandbox label, no service-account token, and no network access.
8. Record the deployed origin, commit, image digests, API/worker enable flags,
   OIDC issuer/audience/client ID, redirect URI, cluster/CNI version, and
   smoke-test output.

## Not verified here

This sandbox has no OIDC identity provider, production cluster, container
runtime, or registry. The backend route, adapter, header forwarding, fail-closed
behavior, unit/API tests, and the built-in OIDC/PKCE flow with mocked config and
token responses are verified locally; real IdP sign-in, ingress routing,
cluster NetworkPolicy enforcement, and a deployed CadQuery/Gmsh job have not
been run. Do not describe the service as production-ready until the staging
checklist and the operator handoff gates are complete.
