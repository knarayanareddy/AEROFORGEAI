# Production web image and same-origin gateway

This directory supplies the production web container for the `cad-studio-v2`
release. It serves the single-file AeroForge app, the pinned OpenCADStudio
web build, the built-in OIDC/PKCE runtime configuration, and the same-origin API
and OIDC proxies through one HTTPS origin.

**Verification status:** the Dockerfile, nginx configuration, header renderer,
and manifest checks are in this repository. The GitHub Actions workflow
`.github/workflows/production-web-image.yml` builds the image with verified
immutable base digests and runs `scripts/verify-production-web-image.sh` on
pull requests and pushes to `main`. That workflow checks `nginx -t`, routes,
headers, runtime config, proxying, and fail-closed startup in a real container.
This local sandbox has no container runtime, registry, cluster, or OIDC
provider, so the image was not built or started locally and the CI workflow has
not been run here. See the operator checklist at the end.

## What the image contains

- `/usr/share/nginx/html/` - `dist-production/` built by
  `npm run build:production` (single-file `index.html` plus
  `vendor/cadam/`).
- `/usr/share/nginx/opencadstudio/` - the pinned OpenCADStudio `v2026.52`
  web build fetched by `npm run fetch:opencadstudio-web`, including `LICENSE`
  and `VERSION.json`.
- `/etc/nginx/snippets/aeroforge-security-headers.conf` - nginx `add_header`
  lines rendered from `dist-production/_headers`. The CSP hashes therefore
  match the exact built `index.html`; no header values are hard-coded here.
- `/etc/nginx/aeroforge/server.conf.template` - rendered at container start
  with only `AEROFORGE_API_UPSTREAM` and `AEROFORGE_OIDC_UPSTREAM` substituted.
- `/etc/aeroforge/` - empty mount point for the operator-supplied
  `job-service-config.json`.

The final image runs as UID/GID `101` (the unprivileged nginx user), listens on
TCP `8080`, and expects a read-only root filesystem with `/tmp` mounted
writable (an `emptyDir` in Kubernetes).

## Build

Both base images require an approved digest from the target registry mirror.
The build fails closed if either digest is missing or wrong; do not replace the
digests with mutable tags or guesses.

```sh
docker build \
  --build-arg NODE_BASE_DIGEST=sha256:<approved-node-22.12.0-alpine-digest> \
  --build-arg NGINX_BASE_DIGEST=sha256:<approved-nginx-unprivileged-1.27-alpine-digest> \
  -f deploy/production/web.Dockerfile \
  -t registry.example/aeroforge/web:cad-studio-v2 .
```

The build stage:

1. runs `npm ci` from the lockfile;
2. runs `npm run build:production`;
3. runs `npm run fetch:opencadstudio-web` (pinned GitHub release; SHA-256
   verified by the script) and `npm run verify:production-assets` (CADAM,
   Solidcraft catalog notices, OpenCADStudio files/license/notices);
4. renders the nginx security headers from `dist-production/_headers` and fails
   if the CSP has no build hash or is missing `default-src 'none'`,
   `connect-src 'self'`, or `frame-src 'self'`; and
5. verifies the app, CADAM WASM, OpenCADStudio `VERSION.json`, its `LICENSE`,
   `SOURCE-OFFER.txt`, and `THIRD-PARTY-NOTICES.md` are present.

Push the image to the reviewed registry, capture its immutable
`repository@sha256:...` digest, and retain SBOM, vulnerability-scan, and
attestation evidence using the same release process as the runner image
(`integration/container/README.md`). For the evidence capture script, validator,
and signing procedure, see [`docs/supply-chain-evidence.md`](../../docs/supply-chain-evidence.md).
The web-image CI workflow builds and tests the image, but does not capture or
sign release evidence. `deploy/k8s/production/web-deployment.yaml`
expects that digest.

The build context filter is `web.Dockerfile.dockerignore` (BuildKit reads the
`.dockerignore` next to the Dockerfile). Keep the repository root as the build
context. The Dockerfile copies only the build inputs, including
`docs/adr-002-cad-studio-v2.md` (read by the production profile check) and
`THIRD-PARTY-NOTICES.md` (copied into the OpenCADStudio directory by the fetch
script).

## Runtime configuration

The entrypoint fails closed before nginx starts if:

- `AEROFORGE_PUBLIC_ORIGIN` is not an `https://` origin;
- `AEROFORGE_API_UPSTREAM` is not `http(s)://<host>[:port]` with no path;
- `AEROFORGE_OIDC_UPSTREAM` is not `https://<host>[:port]` with no path; or
- any of those values still contains `REPLACE_WITH`, `example.invalid`, or
  `PLACEHOLDER`.

| Variable | Default | Notes |
| --- | --- | --- |
| `AEROFORGE_PUBLIC_ORIGIN` | none | Required HTTPS origin, for example `https://aeroforge.example.com`. Must match the ingress host, OIDC redirect URI, and API public origin. Not used in nginx config; checked at startup. |
| `AEROFORGE_API_UPSTREAM` | `http://aeroforge-api:8000` | API Service host/port only. In-cluster HTTP is allowed. |
| `AEROFORGE_OIDC_UPSTREAM` | none | HTTPS OIDC provider host/port only. In-cluster HTTP is rejected; terminate TLS on the provider/service or use its HTTPS endpoint. A private CA can be mounted at `/etc/ssl/certs/ca-certificates.crt`. |

Mount the public client configuration read-only:

```sh
docker run --rm -p 8080:8080 \
  -e AEROFORGE_PUBLIC_ORIGIN=https://aeroforge.example.com \
  -e AEROFORGE_API_UPSTREAM=http://host.docker.internal:8000 \
  -e AEROFORGE_OIDC_UPSTREAM=https://idp.example.com \
  -v "$PWD/job-service-config.json:/etc/aeroforge/job-service-config.json:ro" \
  registry.example/aeroforge/web@sha256:<resolved-digest>
```

### `/job-service-config.json`

The file is public browser configuration and must contain no client secret.
The built-in client uses Authorization Code + PKCE (S256). It keeps the access
token only in memory and stores only the one-time PKCE verifier and state in
`sessionStorage`.

```json
{
  "schemaVersion": "aeroforge.job-service.v1",
  "projectId": "<uuid of the signed-in user's project>",
  "issuer": "https://aeroforge.example.com/oidc",
  "clientId": "aeroforge-web",
  "audience": "aeroforge-api",
  "scopes": ["openid", "profile", "email"],
  "authorizationEndpoint": "/oidc/auth",
  "tokenEndpoint": "/oidc/token",
  "redirectUri": "https://aeroforge.example.com/"
}
```

- `issuer` must be HTTPS and must exactly match the API
  `AEROFORGE_OIDC_ISSUER` and the token `iss` claim.
- `authorizationEndpoint` and `tokenEndpoint` must be same-origin absolute
  paths. `/oidc/...` is proxied to `AEROFORGE_OIDC_UPSTREAM` with the `/oidc/`
  prefix kept intact. This keeps the browser CSP at `connect-src 'self'`.
- `redirectUri` must be on the app origin, with no query or hash; the provider
  must register exactly this URI.
- `projectId` must be a UUID from the AeroForge database. The signed-in user
  must have an `engineer` or `admin` membership in that project for job
  submission; the token must contain the matching tenant, project, and role
  claims required by `integration/aeroforge_integration/oidc.py`.
- Register the client as a public client (no secret) with PKCE S256 enabled.
- `audience` must match the access-token `aud` and API
  `AEROFORGE_OIDC_AUDIENCE` (`aeroforge-api` by default). Many providers need an
  explicit audience/client-scope mapper to put this value in the access token.

A host that prefers its own sign-in can still pre-set
`window.aeroforgeJobService` before the app loads; the host adapter takes
precedence over this file. See `docs/same-origin-job-service.md`.

## Same-origin routes

| Path | Served by | Notes |
| --- | --- | --- |
| `/` and app assets | built single-file release | Receives the `_headers` CSP and security headers, including build-specific `sha256-` hashes. `X-Frame-Options: DENY` and `frame-ancestors 'none'` apply to the app shell. |
| `/app/`, `/opencadstudio/` | OpenCADStudio web build | Its own CSP `meta` tag is used; the app CSP is not applied. `/app` redirects to `/app/`. `LICENSE` and `VERSION.json` are reachable. |
| `/job-service-config.json` | mounted file at `/etc/aeroforge/job-service-config.json` | `Cache-Control: no-store`; 404 if not mounted (frontend then reports job service unavailable, fail closed). |
| `/v1/` | API upstream | Preserves path and forwards `Authorization`, `X-Project-ID`, `Idempotency-Key`, `Last-Event-ID`, `Content-Type`, and other client headers. Proxy buffering is off for SSE; read/send timeout is 3600 s. Request body limit is 16 MiB. |
| `/health`, `/health/` | API upstream | Diagnostics only; the web probe uses `/healthz`. |
| `/oidc/` | OIDC upstream | HTTPS upstream with SNI and certificate verification. Preserves the `/oidc/` prefix. Uses `X-Forwarded-Proto` from the TLS ingress when present. |
| `/healthz` | nginx | Returns `200 ok`; used by Kubernetes readiness and liveness probes. |
| `/_headers`, `/vercel.json` | nginx | Return 404; static-host metadata is not exposed. |

The ingress must route all paths to the `aeroforge-web` Service. It must not
buffer SSE, redirect HTTP to HTTPS, and present the same host as
`AEROFORGE_PUBLIC_ORIGIN` and `redirectUri`.

## OIDC provider examples under `/oidc`

The proxy keeps the prefix, so the provider and the public issuer must also use
`/oidc`. Verify `/.well-known/openid-configuration` and the token `iss` from the
public origin before rollout.

### Dex

Set the issuer path so Dex listens under `/oidc`; register a public client:

```yaml
issuer: https://aeroforge.example.com/oidc
web:
  http: 0.0.0.0:5556
oauth2:
  pkce:
    enforce: true
staticClients:
  - id: aeroforge-web
    name: AeroForge web
    public: true
    redirectURIs:
      - https://aeroforge.example.com/
```

Then use:

- `AEROFORGE_OIDC_ISSUER=https://aeroforge.example.com/oidc`
- `AEROFORGE_OIDC_UPSTREAM=https://<dex-https-host>` (no path)
- `authorizationEndpoint: "/oidc/auth"`
- `tokenEndpoint: "/oidc/token"`
- `issuer: "https://aeroforge.example.com/oidc"`

Dex's built-in `groups` claim is not the same as the API's `roles`,
`tenant_id`, and `project_ids` claims. Configure the connector or an upstream
identity provider so the access token carries those exact claims, or use a
provider that can map them directly.

### Keycloak

Configure Keycloak to serve under the same relative path:

- `KC_HTTP_RELATIVE_PATH=/oidc`
- `KC_PROXY_HEADERS=xforwarded`
- `KC_HOSTNAME` set so the public issuer is
  `https://aeroforge.example.com/oidc/realms/<realm>` (confirm the discovery
  document shows that issuer and `/oidc/realms/<realm>/protocol/openid-connect/...`
  endpoints).
- Client `aeroforge-web`: public client, Standard Flow enabled, PKCE S256
  required, valid redirect URI `https://aeroforge.example.com/`.
- Token mappers: add an audience mapper for `aeroforge-api` and map `tenant_id`,
  `roles` (including `engineer` or `admin`), and `project_ids` into the access
  token, matching `integration/aeroforge_integration/oidc.py`.

Then use:

- `AEROFORGE_OIDC_ISSUER=https://aeroforge.example.com/oidc/realms/<realm>`
- `AEROFORGE_OIDC_UPSTREAM=https://<keycloak-https-host>` (no path)
- `authorizationEndpoint: "/oidc/realms/<realm>/protocol/openid-connect/auth"`
- `tokenEndpoint: "/oidc/realms/<realm>/protocol/openid-connect/token"`
- `issuer: "https://aeroforge.example.com/oidc/realms/<realm>"`

Download the realm JWKS and mount it as the API's
`aeroforge-oidc-jwks` Secret (`jwks.json`); the API verifies tokens from the
local JWKS file and does not discover keys at request time.

## Kubernetes deployment

`deploy/k8s/production/` wires this image into the complete production overlay:
`web-deployment.yaml`, `web-service.yaml`, `web-configmap.yaml`, `ingress.yaml`,
`migration-job.yaml`, and web NetworkPolicies. See
`deploy/k8s/production/README.md` for the operator procedure and required
Secrets. `docs/production-operator-handoff.md` and
`docs/release-checklist.md` track the staging evidence still required.

## Continuous Docker verification

`.github/workflows/production-web-image.yml` runs on pull requests and pushes to
`main`. It builds `deploy/production/web.Dockerfile` with the verified multi-arch
index digests recorded in the workflow (Docker Hub, resolved 2026-12-24) and
runs `scripts/verify-production-web-image.sh` against the built image. The
script:

- runs `nginx -t` through the real entrypoint with a read-only root filesystem,
  tmpfs `/tmp`, dropped capabilities, no-new-privileges, and UID/GID `101`;
- starts the web container with a mounted test `job-service-config.json` and a
  stub API container from the same pinned Node base image digest;
- checks `/healthz`, `/`, `/_headers`, `/vercel.json`, `/app`, `/app/`,
  `/app/VERSION.json`, `/app/LICENSE`, `/job-service-config.json`, and the
  same-origin `/v1/` and `/health/` proxies (including `401` with
  `WWW-Authenticate: Bearer`);
- checks CSP hashes and same-origin directives, HSTS, nosniff,
  `X-Frame-Options: DENY`, `Referrer-Policy`, and no-store on runtime config;
- checks that placeholder or plaintext public origins, plaintext OIDC upstreams,
  and path-bearing upstreams fail closed at startup; and
- removes all temporary containers and networks in a trap.

Operators can run the same check locally after building an image:

```sh
IMAGE=registry.example/aeroforge/web@sha256:<resolved-digest> \
STUB_IMAGE=node:22.12.0-alpine@sha256:51eff88af6dff26f59316b6e356188ffa2c422bd3c3b76f2556a2e7e89d080bd \
scripts/verify-production-web-image.sh
```

## What was checked here

- `sh -n deploy/production/entrypoint.sh`
- `bash -n scripts/verify-production-web-image.sh`
- `node --check deploy/production/render-nginx-security-headers.mjs`
- Header renderer against a fixture with the current CSP directives (and a
  negative check when `frame-src 'self'` was absent)
- Entrypoint validation via stubbed `envsubst`/`nginx` for accepted and
  rejected upstream values
- `python3 scripts/check-production-manifests.py --allow-placeholders` and the
  resolved strict-manifest check
- `oracle/validate_k8s.py` schema validation of the production YAML files
  (excluding the kustomization control file)

Not run here: Docker build, image startup, real `nginx -t`, TLS ingress,
OpenCADStudio in the nginx-served image, real OIDC sign-in/token exchange,
Kubernetes apply, NetworkPolicy enforcement, migration Job, and a real CAD job.
The production web image workflow is configured to run the Docker build and
container checks in CI; record its result before treating the image as verified.
Do not mark those as verified until they are run on the staging cluster and the
results are recorded.
