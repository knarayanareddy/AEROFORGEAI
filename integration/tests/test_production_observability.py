"""Contract tests for the fail-closed production metrics endpoint and alerts."""
from __future__ import annotations

import os
from pathlib import Path
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.testclient import TestClient
import yaml

from aeroforge_integration.config import Settings
from aeroforge_integration.observability import (
    METRICS_TOKEN_ENV,
    MIN_METRICS_TOKEN_LENGTH,
    ServiceMetrics,
    install_observability,
)
from aeroforge_integration.production_app import FAIL_CLOSED_FINDING, create_production_app

ROOT = Path(__file__).resolve().parents[2]
MONITORING = ROOT / "deploy" / "k8s" / "monitoring" / "production"
PRODUCTION = ROOT / "deploy" / "k8s" / "production"
METRICS_TOKEN = "m" * 48
DB_SENTINEL = "postgresql://sentinel-user:sentinel-password@db.internal/aeroforge"


def _fail_closed_app() -> FastAPI:
    return create_production_app(settings=Settings(), enabled=False)


class ProductionMetricsEndpointTests(unittest.TestCase):
    def test_metrics_is_404_when_token_is_not_configured(self):
        with mock.patch.dict(os.environ, {METRICS_TOKEN_ENV: ""}, clear=False):
            client = TestClient(_fail_closed_app())
            response = client.get("/metrics", headers={"Authorization": f"Bearer {METRICS_TOKEN}"})
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(METRICS_TOKEN, response.text)

    def test_metrics_is_404_for_short_or_whitespace_token(self):
        weak_values = [
            "a" * (MIN_METRICS_TOKEN_LENGTH - 1),
            "a" * 40 + "\n",
            "a" * 16 + " " + "b" * 16,
        ]
        for weak in weak_values:
            with self.subTest(length=len(weak)):
                with mock.patch.dict(os.environ, {METRICS_TOKEN_ENV: weak}, clear=False):
                    client = TestClient(_fail_closed_app())
                    response = client.get("/metrics", headers={"Authorization": f"Bearer {weak}"})
                self.assertEqual(response.status_code, 404)
                self.assertNotIn(weak.strip(), response.text)

    def test_metrics_requires_the_configured_bearer_token(self):
        with mock.patch.dict(os.environ, {METRICS_TOKEN_ENV: METRICS_TOKEN}, clear=False):
            client = TestClient(_fail_closed_app())
            cases = [
                {},
                {"Authorization": ""},
                {"Authorization": "Basic dXNlcjpwYXNz"},
                {"Authorization": "Bearer "},
                {"Authorization": "Bearer " + "w" * 48},
                {"Authorization": "Bearer " + METRICS_TOKEN + " extra"},
            ]
            for headers in cases:
                with self.subTest(headers=headers.keys()):
                    response = client.get("/metrics", headers=headers)
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.headers.get("www-authenticate"), "Bearer")
                    self.assertNotIn(METRICS_TOKEN, response.text)
                    self.assertNotIn("sentinel-password", response.text)

    def test_correct_token_returns_prometheus_text_without_secret_leaks(self):
        env = {
            METRICS_TOKEN_ENV: METRICS_TOKEN,
            "AEROFORGE_STORAGE_URL": DB_SENTINEL,
            "AEROFORGE_S3_SECRET_KEY": "s3-secret-sentinel",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            client = TestClient(_fail_closed_app())
            live = client.get("/health/live")
            response = client.get("/metrics", headers={"Authorization": f"Bearer {METRICS_TOKEN}"})
        self.assertEqual(live.status_code, 200)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/plain"))
        self.assertIn("# TYPE aeroforge_http_requests_total counter", response.text)
        self.assertIn("# TYPE aeroforge_http_request_duration_seconds histogram", response.text)
        self.assertIn(
            'aeroforge_http_requests_total{method="GET",status="200"} 1',
            response.text,
        )
        self.assertIn('aeroforge_http_request_duration_seconds_count{method="GET"} 1', response.text)
        self.assertNotIn(METRICS_TOKEN, response.text)
        self.assertNotIn(DB_SENTINEL, response.text)
        self.assertNotIn("s3-secret-sentinel", response.text)
        self.assertNotIn("sentinel-password", response.text)
        self.assertNotIn("/health/live", response.text)

    def test_fail_closed_routes_are_unchanged_by_observability(self):
        with mock.patch.dict(os.environ, {METRICS_TOKEN_ENV: METRICS_TOKEN}, clear=False):
            client = TestClient(_fail_closed_app())
            live = client.get("/health/live")
            ready = client.get("/health/ready")
            health = client.get("/health")
            unavailable = client.post("/v1/cad/intent", json={"prompt": "hello"})
            metrics = client.get("/metrics", headers={"Authorization": f"Bearer {METRICS_TOKEN}"})
        self.assertEqual(live.status_code, 200)
        self.assertEqual(ready.status_code, 503)
        self.assertEqual(health.status_code, 503)
        self.assertIn(FAIL_CLOSED_FINDING, ready.json()["findings"])
        self.assertEqual(unavailable.status_code, 503)
        self.assertEqual(unavailable.json()["detail"]["code"], "production_adapter_not_enabled")
        self.assertIn('aeroforge_http_requests_total{method="GET",status="503"} 2', metrics.text)
        self.assertIn('aeroforge_http_requests_total{method="POST",status="503"} 1', metrics.text)

    def test_unknown_method_is_bucketed_as_other_without_path_labels(self):
        with mock.patch.dict(os.environ, {METRICS_TOKEN_ENV: METRICS_TOKEN}, clear=False):
            client = TestClient(_fail_closed_app())
            client.request("PURGE", "/health/live")
            response = client.get("/metrics", headers={"Authorization": f"Bearer {METRICS_TOKEN}"})
        self.assertEqual(response.status_code, 200)
        self.assertIn('method="OTHER"', response.text)
        self.assertNotIn('method="PURGE"', response.text)
        self.assertNotIn("/health/live", response.text)


class MetricsMiddlewareTests(unittest.TestCase):
    def test_streaming_responses_count_requests_but_skip_latency_histogram(self):
        app = FastAPI()

        @app.get("/ok")
        def ok() -> JSONResponse:
            return JSONResponse({"status": "ok"})

        @app.get("/stream")
        def stream() -> StreamingResponse:
            def events():
                yield "data: one\n\n"
                yield "data: two\n\n"

            return StreamingResponse(events(), media_type="text/event-stream")

        metrics = install_observability(app)
        self.assertIsInstance(metrics, ServiceMetrics)
        # Installing twice must not add duplicate middleware or routes.
        self.assertIs(install_observability(app), metrics)

        with mock.patch.dict(os.environ, {METRICS_TOKEN_ENV: METRICS_TOKEN}, clear=False):
            client = TestClient(app)
            self.assertEqual(client.get("/ok").status_code, 200)
            self.assertEqual(client.get("/stream").text, "data: one\n\ndata: two\n\n")
            response = client.get("/metrics", headers={"Authorization": f"Bearer {METRICS_TOKEN}"})
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            'aeroforge_http_requests_total{method="GET",status="200"} 2',
            response.text,
        )
        self.assertIn('aeroforge_http_request_duration_seconds_count{method="GET"} 1', response.text)

    def test_render_escapes_labels_and_keeps_bucket_order(self):
        metrics = ServiceMetrics()
        metrics.inc_request("GET", '"500')
        metrics.observe_duration("GET", 0.01)
        rendered = metrics.render()
        self.assertIn('status="\\"500"', rendered)
        self.assertIn('le="0.01"} 1', rendered)
        self.assertIn('le="+Inf"} 1', rendered)
        lines = [line for line in rendered.splitlines() if line.startswith("aeroforge_http_request_duration_seconds_bucket")]
        self.assertLess(lines.index(next(line for line in lines if 'le="0.01"' in line)), lines.index(next(line for line in lines if 'le="+Inf"' in line)))


class ProductionMonitoringManifestTests(unittest.TestCase):
    def _docs(self, name: str) -> list[dict]:
        return [doc for doc in yaml.safe_load_all((MONITORING / name).read_text(encoding="utf-8")) if doc]

    def test_monitoring_manifests_parse_and_define_expected_objects(self):
        service_monitor = self._docs("servicemonitor.yaml")[0]
        self.assertEqual(service_monitor["apiVersion"], "monitoring.coreos.com/v1")
        self.assertEqual(service_monitor["kind"], "ServiceMonitor")
        self.assertEqual(service_monitor["metadata"]["namespace"], "aeroforge")
        endpoint = service_monitor["spec"]["endpoints"][0]
        self.assertEqual(endpoint["path"], "/metrics")
        self.assertEqual(endpoint["port"], "http")
        self.assertEqual(endpoint["bearerTokenSecret"], {"name": "aeroforge-metrics-token", "key": "token"})
        self.assertEqual(service_monitor["spec"]["namespaceSelector"], {"matchNames": ["aeroforge"]})

        rule = self._docs("prometheusrule.yaml")[0]
        self.assertEqual(rule["apiVersion"], "monitoring.coreos.com/v1")
        self.assertEqual(rule["kind"], "PrometheusRule")
        alerts = {
            alert["alert"]: alert
            for group in rule["spec"]["groups"]
            for alert in group["rules"]
        }
        required = {
            "AeroForgeApiUnavailable",
            "AeroForgeApiHigh5xxRate",
            "AeroForgeApiHighP99Latency",
            "AeroForgeApiRestarting",
            "AeroForgeApiReplicasUnavailable",
            "AeroForgeMigrationJobFailed",
            "AeroForgeWorkerUnavailable",
            "AeroForgeSolverJobFailed",
        }
        self.assertTrue(required.issubset(alerts))
        for name in required:
            self.assertTrue(alerts[name].get("expr"))
            self.assertTrue(alerts[name].get("labels", {}).get("severity"))
            self.assertIn("runbook", alerts[name].get("annotations", {}))
        self.assertIn("aeroforge_http_request_duration_seconds_bucket", alerts["AeroForgeApiHighP99Latency"]["expr"])
        self.assertIn("aeroforge_http_requests_total", alerts["AeroForgeApiHigh5xxRate"]["expr"])
        self.assertIn("kube_job_status_failed", alerts["AeroForgeMigrationJobFailed"]["expr"])

        policy = self._docs("networkpolicy-metrics.yaml")[0]
        self.assertEqual(policy["kind"], "NetworkPolicy")
        self.assertEqual(policy["metadata"]["name"], "aeroforge-api-metrics-ingress")
        self.assertEqual(policy["spec"]["podSelector"]["matchLabels"], {"app.kubernetes.io/component": "api"})
        rule_peer = policy["spec"]["ingress"][0]["from"][0]
        self.assertEqual(
            rule_peer["namespaceSelector"]["matchLabels"],
            {"kubernetes.io/metadata.name": "monitoring"},
        )
        self.assertEqual(policy["spec"]["ingress"][0]["ports"], [{"protocol": "TCP", "port": 8000}])

    def test_monitoring_is_optional_and_not_in_production_kustomization(self):
        kustomization = (PRODUCTION / "kustomization.yaml").read_text(encoding="utf-8")
        self.assertNotIn("monitoring", kustomization)
        self.assertNotIn("ServiceMonitor", kustomization)
        self.assertNotIn("PrometheusRule", kustomization)


if __name__ == "__main__":
    unittest.main()
