# Production staging verification scripts

**Status date:** 2026-12-24
**Applies to:** the `cad-studio-v2` production web gateway in
`deploy/production/` and `deploy/k8s/production/`.

These scripts make the staging HTTP checks in
[`docs/same-origin-job-service.md`](same-origin-job-service.md) repeatable and
record the results as JSON evidence. They are client-side checks against a
deployed HTTPS origin. They do not prove ingress/TLS configuration, OIDC
browser sign-in, Kubernetes NetworkPolicy enforcement, migration Job execution,
or a real CAD job. Use them with
[`docs/release-checklist.md`](release-checklist.md),
[`docs/production-operator-handoff.md`](production-operator-handoff.md), and
`scripts/smoke-solver-pod.py`.

## What is implemented

- `scripts/verify-production-staging.sh` checks the public origin, the app CSP
  and security headers, the OpenCADStudio version and LICENSE, the public
  `/job-service-config.json`, the unauthenticated `401` on `/v1/cad/intent`, the
  hidden static-host metadata files, and the API `/health/live` and
  `/health/ready` probes. It optionally runs an authenticated
  `POST /v1/cad/intent` check.
- `scripts/load-test-production.py` runs a bounded concurrent load test against
  `/healthz` and unauthenticated `/v1/cad/intent`, reports status counts,
  latency percentiles, and requests per second, and optionally checks an
  authenticated SSE stream for content type, first-chunk timeout, and buffering.
- `integration/tests/test_production_staging_scripts.py` runs both scripts
  against loopback stub servers. It covers pass and fail paths, origin
  validation, JSON evidence output, SSE buffering detection, and checks that a
  bearer token is never printed or written to evidence.

## Requirements

- `bash`, `curl`, and `python3` on the operator host for the verification script.
- `python3` (standard library only) for the load script.
- A deployed staging origin with a valid TLS certificate (or `--allow-http-local`
  only for loopback tests; never for staging).
- For the optional authenticated checks, a short-lived engineer/admin bearer
  token in an environment variable. Do not pass tokens on the command line and
  do not paste them into evidence files.

## Gateway evidence check

Run from the repository root:

```sh
scripts/verify-production-staging.sh \
  --origin https://aeroforge.example.com \
  --expected-ocs-version v2026.52 \
  --out evidence/gateway-staging.json
```

The human summary goes to stderr. JSON evidence goes to `--out`, or stdout when
`--out` is omitted. Exit status is `0` for PASS, `1` for FAIL, and `2` for a
usage or input error.

API enable gate expectations:

- Before enabling the API, use `--expect-api-disabled`. It requires
  `/health/ready` to return `503` with `ready=false`.
- After enabling the API and provisioning the database rows, use
  `--expect-api-enabled`. It requires `/health/ready` to return `200` with
  `ready=true`.
- Without either flag, the script checks that `/health/ready` is structurally
  valid (`200`/`ready=true` or `503`/`ready=false`) and reports the observed
  state, but does not fail on either gate state.

Optional authenticated intent check:

```sh
export AEROFORGE_STAGING_TOKEN='<short-lived engineer/admin token>'
scripts/verify-production-staging.sh \
  --origin https://aeroforge.example.com \
  --expect-api-enabled \
  --bearer-token-env AEROFORGE_STAGING_TOKEN \
  --out evidence/gateway-staging.json
unset AEROFORGE_STAGING_TOKEN
```

When `--bearer-token-env NAME` is set, the script posts a valid wedge prompt to
`/v1/cad/intent` with `X-Project-ID` from the public config and expects `200`
with `schema=aeroforge.cad-intent.v1`. The token is piped to `curl` through its
config stdin, is never passed as an argument, and is not included in the
summary or JSON evidence. It must belong to an engineer or admin member of the
configured project.

Checks recorded in the JSON evidence:

| Check | Requirement |
| --- | --- |
| `healthz` | `200`, body `ok` |
| `app_root_csp` | `200`; CSP has a build `sha256-` hash, `default-src 'none'`, `connect-src 'self'`, `frame-src 'self'`, and no remote source |
| `app_security_headers` | `Strict-Transport-Security` with `max-age`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` |
| `app_version` | `/app/VERSION.json` is `200`, tag matches `--expected-ocs-version`, no app CSP header |
| `app_license` | `/app/LICENSE` is `200`, non-empty, no app CSP header, nosniff |
| `job_service_config` | `/job-service-config.json` is `200`, JSON, `Cache-Control: no-store`, valid `aeroforge.job-service.v1` fields, app-origin `redirectUri`, same-origin `/oidc/...` endpoints, and no secret/token fields |
| `intent_requires_auth` | unauthenticated `POST /v1/cad/intent` returns `401` with `WWW-Authenticate: Bearer` |
| `static_metadata_hidden` | `/_headers` and `/vercel.json` return `404` |
| `health_live` | `/health/live` returns `200` with `{"status":"ok"}` |
| `health_ready` | `/health/ready` returns a structurally consistent `200`/`ready=true` or `503`/`ready=false` JSON body; findings count is reported |
| `api_gate_expectation` | present only with `--expect-api-enabled` or `--expect-api-disabled`; enforces the selected state |
| `authenticated_cad_intent` | present only with `--bearer-token-env`; `200` and `schema=aeroforge.cad-intent.v1` |

The JSON evidence contains the timestamp, origin, expected OpenCADStudio
version, each check with `ok`/`required`/`detail`, and a summary with
`result`, `required_total`, `required_passed`, `required_failed`, and
`failed_checks`.

## Load and SSE check

Run after the gateway checks pass:

```sh
python3 scripts/load-test-production.py \
  --origin https://aeroforge.example.com \
  --concurrency 10 \
  --duration 30 \
  --max-error-rate 0.01 \
  --out evidence/load-staging.json
```

The load script sends unauthenticated `GET /healthz` (expects `200`) and
`POST /v1/cad/intent` (expects `401`; `429` is also accepted so an intentional
rate-limit response is not counted as a failure). It reports per-endpoint
request counts, status counts, transport-error counts, p50/p95/p99/max latency
in milliseconds, and requests per second. It exits `1` when no requests
complete or when `(transport errors + unexpected statuses) / total requests`
exceeds `--max-error-rate`.

Optional SSE check against an existing succeeded or running job:

```sh
export AEROFORGE_BEARER_TOKEN='<short-lived engineer/admin token>'
python3 scripts/load-test-production.py \
  --origin https://aeroforge.example.com \
  --concurrency 10 \
  --duration 30 \
  --job-id <job-uuid> \
  --token-env AEROFORGE_BEARER_TOKEN \
  --project-id <project-uuid> \
  --out evidence/load-staging.json
unset AEROFORGE_BEARER_TOKEN
```

Omit `--project-id` to read it from `/job-service-config.json`. The token is
read from the environment variable named by `--token-env` (default
`AEROFORGE_BEARER_TOKEN`), is never accepted as a CLI argument, and is never
printed or written to evidence. The SSE check verifies:

- HTTP `200` and `Content-Type: text/event-stream`;
- at least one `data:` line;
- the first non-empty SSE line arrives within `--sse-first-chunk-timeout`
  (default 5 s) and before `--sse-timeout` (default 10 s);
- when at least two lines arrive, their first-to-last spread is at least
  `--sse-min-spread` (default 0.05 s). If all lines arrive in one burst, the
  check reports possible proxy buffering. Set `--sse-min-spread 0` to disable
  this timing heuristic for very short streams.

A buffered stream or failed SSE check makes the overall result `FAIL` and exits
`1`. Run the SSE check against a job that emits at least queued and succeeded
events (or multiple progress events) so the timing check has enough lines.

## Tests and local verification

```sh
bash -n scripts/verify-production-staging.sh
python3 -m py_compile scripts/load-test-production.py
python3 -m unittest discover -s integration/tests \
  -p 'test_production_staging_scripts.py' -v
```

The loopback tests use `--allow-http-local` with `http://127.0.0.1` and do not
contact a real staging deployment.

## Local verification limits

These checks were run locally in the source sandbox on 2026-12-24:

- shell and Python syntax checks;
- 24 loopback stubs tests covering the verification and load/SSE scripts,
  including token non-leak checks.

They were not run against a live staging origin. No Docker or Kubernetes
cluster, TLS ingress, OIDC provider, or real staging job existed in that
sandbox. A passing local test run does not replace recording the real origin,
commit, image digests, API/worker enable flags, OIDC issuer/audience/client ID,
redirect URI, cluster/CNI version, smoke-test output, and this script's evidence
from the actual staging deployment.
