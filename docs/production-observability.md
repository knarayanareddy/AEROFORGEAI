# Production observability, alerting, and audit runbook

**Status date:** 2026-12-24
**Applies to:** the fail-closed production API (`integration/aeroforge_integration/production_app.py`),
the durable worker, the production Kubernetes overlay, and optional Prometheus
Operator configuration in `deploy/k8s/monitoring/production/`.

This document defines the metrics, alerts, logs, audit expectations, and on-call
triage steps for the production service. It is an operator runbook, not evidence
that a live monitoring stack has been deployed. See
[What was checked here](#what-was-checked-here).

## What is implemented

- A gated Prometheus text endpoint at `GET /metrics` on both the fail-closed
  production API app and the enabled durable API app.
- Request counts and non-streaming latency measured in process with bounded
  labels. Request paths are never used as labels.
- Optional Prometheus Operator manifests under
  `deploy/k8s/monitoring/production/`: a `ServiceMonitor`, a `PrometheusRule`
  with API, migration, worker, and solver alerts, an additive metrics ingress
  `NetworkPolicy`, and an apply README.
- This runbook with dashboards, thresholds, audit expectations, and triage
  steps.

The monitoring manifests are intentionally not in
`deploy/k8s/production/kustomization.yaml`. Apply them only after the production
overlay is running and the monitoring prerequisites exist.

## Metrics endpoint and token

`AEROFORGE_METRICS_TOKEN` is a dedicated bearer token for `/metrics`.

- Put it in the `aeroforge-production-secrets` Secret (namespace `aeroforge`),
  not in a ConfigMap, source file, command argument, or chat.
- Use at least 32 characters with no whitespace. A random secret of 32 bytes or
  more is recommended.
- If the variable is missing, shorter than 32 characters, or contains
  whitespace, `/metrics` returns `404` (the endpoint appears not to exist).
  Setting a weak value does not partially enable the endpoint.
- If configured, `/metrics` requires `Authorization: Bearer <token>` and
  compares the token in constant time. A missing, malformed, or wrong bearer
  token returns `401` with `WWW-Authenticate: Bearer`.
- The token is never included in metrics output or error responses.
- Restart the API Deployment after changing the Secret; the token is read from
  the process environment at request time.
- The endpoint is rate-limited by the existing API limiter using a digest of
  the bearer token. A standard 30-second Prometheus scrape is well below the
  default limit of 120 requests per minute.

The `/metrics` endpoint is not proxied by the web gateway. The web server only
proxies `/v1/`, `/health`, `/health/`, and `/oidc/`. Prometheus must scrape the
API Service from the reviewed monitoring namespace, and the optional
`networkpolicy-metrics.yaml` allows TCP `8000` for that purpose. NetworkPolicy
cannot filter by URL path, so that policy grants port access to the API, not
just `/metrics`.

## Metrics

All metrics are per API process. Counters and histograms reset when the API pod
restarts, and the two API replicas are scraped as separate targets. Use
`rate()`, `increase()`, and aggregation in PromQL.

| Metric | Type | Labels | Meaning |
| --- | --- | --- | --- |
| `aeroforge_http_requests_total` | counter | `method`, `status` | HTTP responses handled by the API, including `/health*`, `/v1/*`, failed auth, rate-limit responses, and `/metrics` access failures. The successful `/metrics` scrape itself is excluded. |
| `aeroforge_http_request_duration_seconds` | histogram | `method` (and `le` on buckets) | Duration of non-streaming HTTP responses. Buckets are 5 ms, 10 ms, 25 ms, 50 ms, 0.1 s, 0.25 s, 0.5 s, 1 s, 2.5 s, 5 s, 10 s, and `+Inf`. |
| `aeroforge_http_request_duration_seconds_count` | counter | `method` | Number of timed non-streaming responses. |
| `aeroforge_http_request_duration_seconds_sum` | counter | `method` | Total seconds spent in timed non-streaming responses. |

Behaviour and limits:

- Methods outside the standard set are grouped as `method="OTHER"` so a client
  cannot create unbounded label values.
- Response status is recorded as a status class string such as `200`, `401`,
  `429`, `503`, or `500`.
- `text/event-stream` responses (the job events SSE route) are counted in
  `aeroforge_http_requests_total` but are **not** timed in the latency
  histogram. Long-lived streams would otherwise dominate p99 latency. The
  request is counted when the stream ends or disconnects.
- No job, tenant, project, artifact, user, or path labels are collected. Do not
  add them without a cardinality and tenant-isolation review.
- Queue depth, job latency, and worker heartbeat metrics are **not** exposed by
  the API process. There is no cheap cross-tenant aggregate in
  `PostgresJobStore` that is safe to expose on this endpoint, and the worker is
  a separate process with no HTTP endpoint. Do not invent or scrape fake values.
  Use kube-state-metrics for Deployment/Job state and the reviewed PostgreSQL
  exporter for database queue queries, or add a reviewed worker metrics
  endpoint in a later change.

## Scraping and alert rules

The optional files are in `deploy/k8s/monitoring/production/`:

- `servicemonitor.yaml` scrapes `aeroforge-api` port `http` at `/metrics` every
  30 seconds with `bearerTokenSecret` `aeroforge-metrics-token` key `token`.
  Prometheus Operator reads that Secret in the Prometheus namespace, not the
  Service namespace. Mirror the token there with your secret manager.
- `prometheusrule.yaml` defines the alerts below. The `kube_*` alerts require
  kube-state-metrics to be scraped by the same Prometheus.
- `networkpolicy-metrics.yaml` allows the `monitoring` namespace to reach API
  pods on TCP `8000`. Replace the namespace selector with Prometheus pod labels
  if your cluster uses a different namespace or a narrower selector.
- `README.md` gives the apply and removal commands.

Alert expressions assume Prometheus Operator service-discovery labels
`namespace="aeroforge"` and `service="aeroforge-api"`. If the reviewed
monitoring stack uses different labels, update the rules before applying them.

### Alert thresholds and first response

| Alert | Condition | Severity | Required metrics | First response |
| --- | --- | --- | --- | --- |
| `AeroForgeApiUnavailable` | API scrape target `up == 0` for 2 minutes | critical | Prometheus `up` | Check API pod status and events, Service endpoints, container logs, and the metrics NetworkPolicy. If the API is up but scrape fails, check the metrics token Secret in the Prometheus namespace and ServiceMonitor labels. |
| `AeroForgeApiHigh5xxRate` | 5xx responses divided by all API responses > 5% over 5 minutes, for 5 minutes | critical | `aeroforge_http_requests_total` | Check recent deploy or config changes, API error logs, PostgreSQL and S3 reachability (`/health/ready` from inside the API pod or Service), ingress status, and rate-limit errors. Return 503 means fail-closed configuration or dependency failure. |
| `AeroForgeApiHighP99Latency` | p99 non-streaming request duration > 1 second over 5 minutes, for 10 minutes | warning | latency histogram | Check PostgreSQL slow queries and connection saturation, object-store latency, API CPU throttling and memory pressure, and replica availability. High latency from a single tenant can still be real; do not add path/token labels casually. |
| `AeroForgeApiRestarting` | Any API container restart in the last 15 minutes | warning | kube-state-metrics | Check pod events, liveness/readiness probe failures, OOM kills, and crash logs. A restart also resets in-process metrics. |
| `AeroForgeApiReplicasUnavailable` | Available API replicas < desired replicas for 5 minutes | critical | kube-state-metrics | Check pod scheduling, image pull failures, readiness failures, Secret or ConfigMap mount errors, and Pod Security admission events. |
| `AeroForgeMigrationJobFailed` | `aeroforge-migrate` Job records a failed pod for 1 minute | critical | kube-state-metrics | Read `kubectl -n aeroforge logs job/aeroforge-migrate`. Check database reachability, credentials, checksum mismatch, and `schema_migrations`. Keep API and worker gates `false` until the migration succeeds. |
| `AeroForgeWorkerUnavailable` | Worker Deployment has no available replica for 5 minutes | critical | kube-state-metrics | Check worker logs for the disabled gate, production readiness findings, database/object-store errors, or Kubernetes RBAC errors. Queued jobs will not progress while the worker is down. |
| `AeroForgeSolverJobFailed` | Any solver Job records a failed pod for 5 minutes | warning | kube-state-metrics | Check API job error details and worker logs, solver pod events, shared PVC access, and image digest. Solver Jobs are deleted after completion, so this alert waits for a scrape and can miss very short failures. |

Thresholds are starting points for staging review. Tune them with measured
staging traffic and record the reviewed values before production rollout.

## Dashboards

Build these panels per API replica and as aggregates across replicas:

1. **Request rate and status mix:** `sum by (status) (rate(aeroforge_http_requests_total{namespace="aeroforge", service="aeroforge-api"}[5m]))`.
2. **5xx ratio:** the `AeroForgeApiHigh5xxRate` expression, plus 4xx ratio to
   show auth, rate-limit, and validation failures separately.
3. **p99 and p95 latency:** `histogram_quantile(0.99, sum by (le) (rate(aeroforge_http_request_duration_seconds_bucket{namespace="aeroforge", service="aeroforge-api"}[5m])))`
   and the same with `0.95`.
4. **Availability and restarts:** `up{namespace="aeroforge", service="aeroforge-api"}`,
   `kube_deployment_status_replicas_available{namespace="aeroforge"}`,
   and `increase(kube_pod_container_status_restarts_total{namespace="aeroforge"}[1h])`.
5. **Worker and jobs:** worker available replicas, migration Job status, solver
   Job failed/succeeded counts from kube-state-metrics, and the reviewed
   PostgreSQL exporter queue age/running job count if available.
6. **Resource pressure:** API/worker CPU throttling, memory working set, and
   node pressure for the `aeroforge` namespace.
7. **Audit signal:** audit `deny` counts by action and outcome from the reviewed
   PostgreSQL audit view or exporter. No audit dashboard or alert exists in the
   repository yet; add it only with a reviewed query and retention policy.

## Logs and audit expectations

Current logging:

- The production API writes Python application logs (including setup failures)
  to stderr and does not enable per-request uvicorn access logs. The web
  gateway writes nginx access and error logs to container stdout/stderr.
- The worker logs loop and job failures through Python logging to stderr.
- Application logs must not contain `Authorization` headers, bearer tokens,
  the metrics token, database DSNs, S3 credentials, request bodies, or artifact
  contents. Existing tests check that initialization errors are logged without
  exposing paths or secret values.
- Structured JSON logging and central log shipping are **not** implemented in
  the repository. Configure log collection and retention in the platform, and
  redact before storage.

Audit events:

- The API writes audit records to the PostgreSQL `audit_events` table for
  authorization and job actions. Columns are `tenant_id`, `sequence`,
  `actor_subject`, `action`, `outcome` (`allow` or `deny`), `subject`, `detail`
  (JSON object), and `created_at`.
- Actions currently written are `cad.intent.parse`, `job.submit`, `job.read`,
  `job.cancel`, `job.events`, `artifact.download`, and the CAD editor actions
  (`cad.editor.ready`, `cad.editor.open`, `cad.editor.read`,
  `cad.editor.edit`, `cad.editor.export`).
- Audit details include project, job, artifact name, SHA-256, template, and
  reason codes. They must not contain bearer tokens, prompts in full, or
  object-store credentials. The API `_audit` helper never writes the request
  body or Authorization header.
- `audit_events` has no automatic retention or deletion in the repository, and
  the worker does not write audit records for job state transitions. Decide and
  document audit retention, legal hold, export, and deletion with the security
  owner before processing protected data. Restrict direct database read access
  to the reviewed operator group.
- Useful staging queries (run with a read-only operator role):

  ```sql
  -- Recent denied authorization attempts.
  SELECT created_at, tenant_id, actor_subject, action, subject, detail
  FROM audit_events
  WHERE outcome = 'deny'
  ORDER BY created_at DESC
  LIMIT 100;

  -- Denials grouped by action and reason.
  SELECT action, detail->>'reason' AS reason, count(*)
  FROM audit_events
  WHERE outcome = 'deny' AND created_at > now() - interval '1 hour'
  GROUP BY 1, 2
  ORDER BY count(*) DESC;
  ```

- Do not copy raw audit rows into tickets or chat if they contain tenant or user
  identifiers. Share aggregates or redacted excerpts.

## On-call procedure

1. Confirm the scope from the alert: API scrape, 5xx, latency, restart,
   replicas, migration, worker, or solver.
2. Check whether the production API is fail-closed. `GET /health/live` is a
   liveness check only; `GET /health/ready` returns `503` when configuration or
   dependencies fail. Do not enable gates or weaken auth to clear an alert.
3. Check recent changes: image digests, ConfigMap values, Secret updates,
   migrations, and ingress/TLS changes. Record the commit and image digests.
4. For API failures, inspect logs and dependency health (PostgreSQL, S3, OIDC
   provider, JWKS file), then restart or roll back only through the reviewed
   release procedure.
5. For worker or solver failures, check queued/running job state in PostgreSQL,
   worker logs, solver Job events, shared PVC status, and object-store health.
   Do not run solver work in the worker pod as a workaround.
6. For repeated restart or readiness failures, preserve pod events and logs
   before rollout/restart, then escalate.
7. For suspected credential or token exposure, follow the incident process,
   rotate the Secret, and restart affected pods. Never paste secret values in
   chat, tickets, or logs.
8. Record the alert, timeline, root cause, and follow-up in the operations log.

## What was checked here

Local checks in this sandbox:

- Unit tests in `integration/tests/test_production_observability.py` cover:
  `/metrics` is `404` when the token is missing, short, or has whitespace;
  `401` without or with a wrong token; `200` with the correct token; no token
  or environment secret appears in metrics or error responses; request counters
  increment; unknown methods collapse to `OTHER`; request paths are absent from
  metrics; SSE responses are counted but not added to the latency histogram;
  fail-closed health and `/v1/...` behavior is unchanged; and the monitoring
  YAML parses with the expected ServiceMonitor, alert names, and NetworkPolicy.
- `bash`/`python` syntax checks and `scripts/check-production-manifests.py` for
  the production overlay.

Not verified in this sandbox:

- No Prometheus Operator, Prometheus, Alertmanager, kube-state-metrics, or
  PrometheusRule admission was available. The ServiceMonitor and PrometheusRule
  were not applied and no scrape or alert delivery ran.
- The NetworkPolicy addition was not enforced or tested on a cluster CNI.
- No live API process with the durable PostgreSQL and S3 dependencies was
  scraped; request metrics were tested with FastAPI's test client.
- No real PostgreSQL `audit_events` query was run here for this change, and no
  log shipping, retention, dashboard, or Alertmanager receiver was configured.
- Alert thresholds, p99 latency, dashboard queries, and on-call routing still
  need staging evidence and operator approval before production use.
