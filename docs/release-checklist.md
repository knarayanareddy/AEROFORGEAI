# Static release checklist (`cad-studio-v2`)

This checklist covers the static browser release. The separate section
[Production web and Kubernetes deployment](#production-web-and-kubernetes-deployment-optional)
covers the durable job service, external engines, and operator-managed data.
The scope boundary is in [`docs/adr-002-cad-studio-v2.md`](adr-002-cad-studio-v2.md);
the original wedge-only scope in ADR-001 is kept for history.

## Before you start

- [ ] The repository owner has chosen and added the project `LICENSE` file.
      This is still open; do not publish a public release without it.
- [ ] CI is green on the commit to release, including the `production-profile`
      job (stages the release and verifies checksums) and the `browser-e2e` job
      (runs the production Playwright test for CSP headers, CAD Studio, the
      geometry/export panels, and the inline wedge worker). When production
      deployment files are in scope, also confirm the `Production web image` and
      `Production Kubernetes smoke` workflows pass. They are defined in the
      repository but must run on GitHub Actions or an operator host; passing
      them does not replace the staging checks below.

## Stage and verify the artifact

```sh
npm ci
npm run release:stage
(cd release/cad-studio-v2 && sha256sum -c SHA256SUMS)
```

`release/cad-studio-v2/` contains `index.html`, `_headers`, `vercel.json`, and
`SHA256SUMS`. The CSP hashes in `_headers` and `vercel.json` belong to this
exact `index.html`; rebuild and restage after any change.

Local header check (serves the built `dist/` with `_headers` applied):

```sh
node scripts/serve-static.mjs --dir=dist --port=4174
curl -sI http://127.0.0.1:4174/ | grep -i content-security-policy
```

## Deploy

1. Deploy `release/cad-studio-v2/` to a static host over HTTPS that applies
   `_headers` (Netlify, Cloudflare Pages) or `vercel.json` (Vercel). Do not use
   a host that drops these files silently.
2. Confirm the response headers on the live URL:
   - `Content-Security-Policy` is present and contains `sha256-` hashes.
   - `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`,
     `X-Frame-Options: DENY`, and `Referrer-Policy: no-referrer` are present.
3. Open the live site in a browser and confirm:
   - the banner shows `PRODUCTION SCOPE` and `cad-studio-v2`;
   - the navigation has Mission Control, Wedge Verification, CAD Studio,
     Geometry, and Export;
   - CAD Studio draws a rectangle from the prompt box, saves the sketch, and
     Geometry/Export show the real sketch;
   - CAD Studio DXF, SVG, and JSON downloads work in the browser;
   - without host job-service wiring or `/job-service-config.json`, CAD Job
     shows `Job service unavailable` and its job actions are disabled (expected
     fail-closed behavior);
   - Wedge Verification runs and reaches the exit-criterion message, with no
     worker fallback warning;
   - the browser console has no CSP errors.

   To enable external CadQuery/Gmsh jobs in a deployed environment, use the
   production web gateway and Kubernetes overlay below, and follow
   [`docs/same-origin-job-service.md`](same-origin-job-service.md) for the
   built-in OIDC config or host adapter, same-origin `/v1` route, and required
   authorization/isolation gates before claiming job execution works.
4. State the scope boundary from `docs/adr-002-cad-studio-v2.md` on the download
   page or in the release notes: browser-local CAD sketch workspace and wedge
   benchmark; no external engine execution in the static release, no certified
   CAD kernel, no accounts or stored server data, no certification.

## Production web and Kubernetes deployment (optional)

Use this section only when enabling the durable job service. It was not
executed in the source sandbox: there is no container runtime, registry,
Kubernetes cluster, or OIDC provider there. Read
[`deploy/production/README.md`](../deploy/production/README.md),
[`deploy/k8s/production/README.md`](../deploy/k8s/production/README.md), and
[`docs/same-origin-job-service.md`](same-origin-job-service.md) first. The
related runbooks are
[staging verification](production-staging-verification.md),
[observability](production-observability.md),
[OIDC key rotation](oidc-key-rotation.md), and
[supply-chain evidence](supply-chain-evidence.md). The new CI workflows and
helper scripts are defined in the repository but were not run in this sandbox;
do not mark the boxes below complete until the real outputs are retained.

- [ ] Confirm PostgreSQL (with backup/restore), encrypted S3-compatible object
      storage, a KMS/HSM signing-key reference, an OIDC provider, DNS, and a TLS
      ingress controller are available for the target environment.
- [ ] Confirm the `Production web image` workflow built and runtime-tested the
      web image (`nginx -t`, routes, CSP/security headers, same-origin 401, and
      fail-closed startup), and the `Production Kubernetes smoke` workflow
      passed its kind + Calico checks (strict manifests, Pod Security
      `restricted`, NetworkPolicy, worker RBAC, migration Job, and idempotent
      rerun). Record the workflow run URLs and commit. These checks are CI
      evidence, not staging evidence.
- [ ] Resolve and record approved base digests; build and push the immutable
      API/worker/solver image from `integration/container/Dockerfile` and the
      web image from `deploy/production/web.Dockerfile`. Capture image digests,
      SBOM, vulnerability scan, provenance, and signed attestation evidence
      with `scripts/capture-production-image-evidence.sh`, then validate with
      `scripts/check-production-image-evidence.py --require-signature`; follow
      [`docs/supply-chain-evidence.md`](supply-chain-evidence.md). The scripts
      were stub-tested only in this sandbox; no real image was built, scanned,
      or signed here.
- [ ] Register the public OIDC client `aeroforge-web` with PKCE S256, no client
      secret, redirect URI `https://<origin>/`, audience `aeroforge-api`, and
      access-token claims `tenant_id`/`tid`, `roles`, and `project_ids`. Configure
      the provider under `/oidc`: Dex issuer `https://<origin>/oidc`, or
      Keycloak `KC_HTTP_RELATIVE_PATH=/oidc` with issuer
      `https://<origin>/oidc/realms/<realm>`. Download the JWKS for the API,
      validate it with `python3 scripts/check-oidc-jwks.py <jwks.json>`, and
      follow [`docs/oidc-key-rotation.md`](oidc-key-rotation.md) for JWKS and
      secret rotation. The redirect URI must use HTTPS. The local mock-IdP
      browser E2E (`e2e/oidc-signin.spec.ts`) is not a real IdP sign-in; verify
      real sign-in on staging.
- [ ] Create a reviewed overlay copy of `deploy/k8s/production/` with every
      placeholder replaced: image digests, hostnames, ingress class/TLS issuer,
      storage class, reviewed CIDRs, web upstreams, and
      `aeroforge-web-config`'s `job-service-config.json` (`schemaVersion`
      `aeroforge.job-service.v1`, project UUID, HTTPS issuer, same-origin
      `/oidc/...` endpoints, and app-origin HTTPS `redirectUri`). Keep both
      enable gates `"false"` for the first apply. Keep
      `aeroforge-migration-egress` scoped to DNS (TCP/UDP 53) and PostgreSQL
      (TCP 5432) for the migration component, and replace the documented
      PostgreSQL CIDR with the reviewed endpoint. Strict validation fails if
      that policy is missing or has unexpected ports.
- [ ] Run strict manifest validation; it must report `PASS`:

      ```sh
      python3 scripts/check-production-manifests.py <reviewed-overlay-dir>
      ```

- [ ] Create the `aeroforge-production-secrets` Secret with
      `AEROFORGE_STORAGE_URL`, `AEROFORGE_S3_ACCESS_KEY`,
      `AEROFORGE_S3_SECRET_KEY`, and any required `AEROFORGE_S3_ENDPOINT`,
      `AEROFORGE_S3_REGION`, or `AEROFORGE_S3_SESSION_TOKEN`, and the
      `aeroforge-oidc-jwks` Secret with key `jwks.json`. Never put the database
      DSN or credentials in a ConfigMap or command argument. If Prometheus
      scraping is enabled, add `AEROFORGE_METRICS_TOKEN` (at least 32
      non-whitespace characters) to `aeroforge-production-secrets`; without a
      strong token `/metrics` returns 404. See
      [`docs/production-observability.md`](production-observability.md).
- [ ] Apply the reviewed overlay with the API and worker gates `"false"`; wait
      for the migration Job to complete and retain its logs:

      ```sh
      kubectl -n aeroforge wait --for=condition=complete job/aeroforge-migrate --timeout=10m
      kubectl -n aeroforge logs job/aeroforge-migrate
      ```

- [ ] Provision the reviewed tenant, user, project, and engineer/admin project
      membership rows. The `projectId` in `job-service-config.json` must match
      an existing project.
- [ ] Set `AEROFORGE_ENABLE_PRODUCTION_API=true` and
      `AEROFORGE_ENABLE_WORKER=true` in the reviewed overlay, apply, and confirm
      that API `/health/ready` is 200 with `ready: true` and the worker durable
      loop is running.
- [ ] Confirm the live same-origin gateway and headers. Run the repeatable
      staging evidence script and retain its JSON output:

      ```sh
      scripts/verify-production-staging.sh --origin https://<origin> --out <evidence.json>
      ```

      It checks `/healthz`, CSP and security headers, `/app/VERSION.json` and
      `/app/LICENSE`, `/job-service-config.json`, unauthenticated 401 on
      `/v1/cad/intent`, hidden static metadata, and API probe status. It was
      tested on loopback stubs only. The manual checks below remain useful:

      ```sh
      curl -fsSI https://<origin>/ | grep -iE 'content-security-policy|strict-transport-security|x-content-type-options|x-frame-options|referrer-policy'
      curl -fsS https://<origin>/app/VERSION.json
      curl -fsS https://<origin>/job-service-config.json
      curl -sS -o /dev/null -w '%{http_code}\n' -X POST https://<origin>/v1/cad/intent
      ```

      Expect CSP with `sha256-` hashes (on `/` only), OpenCADStudio tag
      `v2026.52`, the public config with no secrets, and 401 for the
      unauthenticated intent request. Confirm `/app/` is served without the app
      CSP and its own `LICENSE` is reachable.
- [ ] In a browser, sign in at the live HTTPS origin through `/oidc/`, verify
      the CAD Job panel shows the signed-in same-origin service, submit a real
      `cad-parametric` job, confirm queued/succeeded SSE events, verify artifact
      SHA-256 downloads, and load/hand off a sketch in OpenCADStudio. Confirm no
      CORS preflight, no remote scripts, and no CSP errors. Record the real IdP
      issuer, client ID, redirect URI, and claim mapping; the local test provider
      is not sufficient evidence.
- [ ] Run the real-cluster smoke test and retain the output:

      ```sh
      python3 scripts/smoke-solver-pod.py --namespace aeroforge
      ```

- [ ] Run the load and SSE check and retain its output (loopback-stub-tested
      only; use reviewed thresholds for staging):

      ```sh
      python3 scripts/load-test-production.py --origin https://<origin> --concurrency 5 --duration 30
      ```

      Follow [`docs/production-staging-verification.md`](production-staging-verification.md).
- [ ] Confirm NetworkPolicy enforcement (including the migration Job's DNS and
      PostgreSQL egress), solver-pod isolation, migration Job behavior and
      idempotent rerun, JWKS rotation using `scripts/check-oidc-jwks.py`, and
      backup/restore on the staging cluster. If metrics and alerts are used,
      apply the optional manifests in `deploy/k8s/monitoring/production/` only
      after the monitoring prerequisites exist, verify a live scrape and alert
      delivery, and record the results; see
      [`docs/production-observability.md`](production-observability.md). Do not
      claim end-to-end production readiness until this evidence is recorded.
- [ ] Record that the new CI workflows and helper scripts are definitions, not
      staging evidence: this sandbox has no Docker, Kubernetes, or real OIDC
      provider, so image build/start, cluster apply, real IdP sign-in, ingress
      TLS, and signed image evidence remain unrun here.

## Publish

1. Tag the released commit `cad-studio-v2` and push the tag.
2. Create the release notes with the scope statement, the live URL, and the
   exact contents of `SHA256SUMS`.
3. Attach `index.html` and `SHA256SUMS` if the host does not provide a stable
   download. Users verify with `sha256sum -c SHA256SUMS`.

## After publishing

- [ ] Record the deployed URL and commit in the release notes.
- [ ] Check the live headers again after the first deploy.
- [ ] Do not expand to external engine execution without the promotion gates in
      ADR-002 and the operator handoff.
