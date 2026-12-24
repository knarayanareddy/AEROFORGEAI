# Optional production monitoring

These files add Prometheus Operator scrape and alert configuration for the
production API. They are **not** part of `deploy/k8s/production/kustomization.yaml`
and are not applied by the production overlay. Like the rest of the production
stack, they have not been applied to a real cluster in this sandbox.

## Prerequisites

- Prometheus Operator CRDs (`ServiceMonitor` and `PrometheusRule`) are installed.
- A Prometheus instance selects ServiceMonitors in the `aeroforge` namespace and
  scrapes the `aeroforge` namespace.
- kube-state-metrics is scraped by the same Prometheus for the Deployment, Pod,
  and Job alerts (`kube_*` metrics).
- The API runs with `AEROFORGE_METRICS_TOKEN` set in
  `aeroforge-production-secrets` (namespace `aeroforge`). Use a random value of
  at least 32 characters. Put the value in your secret manager or Kubernetes
  Secret; never put it in a ConfigMap, shell argument, source file, or chat.

The API returns `404` on `/metrics` when the token is missing, shorter than 32
characters, or contains whitespace, and `401` with `WWW-Authenticate: Bearer`
when the token is absent or wrong. Restart the API Deployment after changing
the Secret because the token is read from the environment.

## Apply

1. Add `AEROFORGE_METRICS_TOKEN` to `aeroforge-production-secrets` via your
   approved secret workflow, then rollout-restart the API Deployment.
2. Create a mirrored read-only Secret named `aeroforge-metrics-token` with key
   `token` in the Prometheus namespace. Prometheus Operator reads
   `bearerTokenSecret` in the Prometheus namespace, not the Service namespace.
   Use your secret manager to keep both copies in sync. Do not commit the value.
3. Apply the manifests, editing the namespace label if Prometheus is not in the
   `monitoring` namespace:

   ```sh
   kubectl apply -f deploy/k8s/monitoring/production/networkpolicy-metrics.yaml
   kubectl apply -f deploy/k8s/monitoring/production/servicemonitor.yaml
   kubectl apply -f deploy/k8s/monitoring/production/prometheusrule.yaml
   ```

   `networkpolicy-metrics.yaml` allows TCP `8000` from the `monitoring`
   namespace to the API pods. NetworkPolicy cannot filter by URL path, so this
   grants the monitoring namespace access to the whole API port. Narrow it to
   Prometheus pod labels if your cluster uses them. Enforcement depends on the
   cluster CNI.
4. Confirm the scrape target is up in Prometheus and the rules loaded:

   ```sh
   kubectl -n aeroforge get servicemonitor aeroforge-api
   kubectl -n aeroforge get prometheusrule aeroforge-production-alerts
   ```

   In Prometheus, query `up{namespace="aeroforge", service="aeroforge-api"}` and
   `aeroforge_http_requests_total{namespace="aeroforge", service="aeroforge-api"}`.
   The alert expressions assume Prometheus Operator service-discovery labels
   `namespace` and `service` and `kube-state-metrics` `kube_*` metrics. Adjust
   labels if the reviewed monitoring stack differs.
5. Point Alertmanager routes at the reviewed on-call receiver and confirm a test
   alert reaches it. On-call ownership and thresholds are in
   [`docs/production-observability.md`](../../../../docs/production-observability.md).

## Remove

```sh
kubectl delete -f deploy/k8s/monitoring/production/servicemonitor.yaml
kubectl delete -f deploy/k8s/monitoring/production/prometheusrule.yaml
kubectl delete -f deploy/k8s/monitoring/production/networkpolicy-metrics.yaml
```

Deleting the ServiceMonitor stops scraping `/metrics`. You can then remove
`AEROFORGE_METRICS_TOKEN` from the production Secret and rollout-restart the API.

## Limits

- ServiceMonitor and PrometheusRule YAML syntax is checked by unit tests.
- No Prometheus Operator, kube-state-metrics, Alertmanager, or CNI policy
  enforcement was run in this sandbox.
- The API metrics are per process and reset on restart; the 2 API replicas are
  scraped separately. Use PromQL aggregation across replicas.
