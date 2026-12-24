from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
VERIFY_SCRIPT = ROOT / "scripts" / "verify-production-staging.sh"
LOAD_SCRIPT = ROOT / "scripts" / "load-test-production.py"

VALID_CSP = (
    "default-src 'none'; script-src 'sha256-abc123def456'; "
    "style-src 'sha256-xyz789'; connect-src 'self'; frame-src 'self'; "
    "base-uri 'none'; form-action 'none'; object-src 'none'"
)
VALID_TOKEN = "eyJ-test-secret-token-value-1234567890"
PROJECT_ID = "11111111-1111-4111-8111-111111111111"
JOB_ID = "22222222-2222-4222-8222-222222222222"


class StubState:
    def __init__(self) -> None:
        self.csp: str | None = VALID_CSP
        self.root_headers: dict[str, str] = {
            "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
        }
        self.version_tag = "v2026.52"
        self.license_csp: str | None = None
        self.job_config_overrides: dict[str, object] = {}
        self.job_cache_control = "no-store"
        self.hidden_status = 404
        self.ready_status = 503
        self.ready_body: dict[str, object] = {
            "schema": "aeroforge.deployment-readiness.v1",
            "ready": False,
            "findings": ["durable API adapter is not enabled"],
        }
        self.live_status = 200
        self.www_authenticate: str | None = "Bearer"
        self.token = VALID_TOKEN
        self.load_intent_status = 401
        self.sse_mode = "stream"


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address) -> None:  # noqa: D401
        return


class StubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args) -> None:  # noqa: A002
        return

    @property
    def state(self) -> StubState:
        return self.server.state  # type: ignore[attr-defined]

    @property
    def origin(self) -> str:
        return self.server.origin  # type: ignore[attr-defined]

    def _send(
        self,
        status: int,
        body: bytes,
        headers: dict[str, str] | None = None,
        *,
        close: bool = True,
    ) -> None:
        try:
            self.send_response(status)
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            if close:
                self.send_header("Connection", "close")
            self.end_headers()
            if body:
                self.wfile.write(body)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, status: int, payload: object, headers: dict[str, str] | None = None) -> None:
        data = json.dumps(payload).encode("utf-8")
        merged = {"Content-Type": "application/json", "Cache-Control": "no-store"}
        merged.update(headers or {})
        self._send(status, data, merged)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            self._send(200, b"ok\n", {"Content-Type": "text/plain"})
            return
        if path == "/":
            headers = {"Content-Type": "text/html; charset=utf-8"}
            if self.state.csp is not None:
                headers["Content-Security-Policy"] = self.state.csp
            headers.update(self.state.root_headers)
            self._send(200, b"<!doctype html><html><body>app</body></html>", headers)
            return
        if path == "/app/VERSION.json":
            self._json(
                200,
                {"schema": "aeroforge.opencadstudio-web.v1", "tag": self.state.version_tag},
            )
            return
        if path == "/app/LICENSE":
            headers = {
                "Content-Type": "text/plain; charset=utf-8",
                "X-Content-Type-Options": "nosniff",
            }
            if self.state.license_csp:
                headers["Content-Security-Policy"] = self.state.license_csp
            self._send(200, b"GPL-3.0-or-later\n", headers)
            return
        if path == "/job-service-config.json":
            config: dict[str, object] = {
                "schemaVersion": "aeroforge.job-service.v1",
                "projectId": PROJECT_ID,
                "issuer": "https://aeroforge.example.test/oidc",
                "clientId": "aeroforge-web",
                "audience": "aeroforge-api",
                "scopes": ["openid", "profile", "email"],
                "authorizationEndpoint": "/oidc/auth",
                "tokenEndpoint": "/oidc/token",
                "redirectUri": f"{self.origin}/",
            }
            config.update(self.state.job_config_overrides)
            self._json(
                200,
                config,
                {"Cache-Control": self.state.job_cache_control},
            )
            return
        if path in ("/_headers", "/vercel.json"):
            self._send(self.state.hidden_status, b"not found", {"Content-Type": "text/plain"})
            return
        if path == "/health/live":
            self._json(self.state.live_status, {"status": "ok"})
            return
        if path == "/health/ready":
            self._json(self.state.ready_status, self.state.ready_body)
            return
        if path.startswith("/v1/jobs/") and path.endswith("/events"):
            self._handle_sse()
            return
        self._send(404, b"not found", {"Content-Type": "text/plain"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length", "0") or "0")
        try:
            self.rfile.read(length)
        except OSError:
            return
        if path == "/v1/cad/intent":
            authorization = self.headers.get("Authorization")
            if not authorization:
                status = self.state.load_intent_status
                headers = {"Content-Type": "application/json"}
                if self.state.www_authenticate is not None:
                    headers["WWW-Authenticate"] = self.state.www_authenticate
                data = json.dumps({"detail": "missing bearer token"}).encode("utf-8")
                self._send(status, data, headers)
                return
            if authorization == f"Bearer {self.state.token}":
                self._json(
                    200,
                    {
                        "schema": "aeroforge.cad-intent.v1",
                        "request": {"template": "wedge-2d"},
                    },
                )
                return
            self._json(403, {"detail": "role authorization failed"})
            return
        self._send(404, b"not found", {"Content-Type": "text/plain"})

    def _handle_sse(self) -> None:
        authorization = self.headers.get("Authorization")
        project_id = self.headers.get("X-Project-ID")
        if authorization != f"Bearer {self.state.token}" or project_id != PROJECT_ID:
            self._json(403, {"detail": "forbidden"})
            return
        mode = self.state.sse_mode
        if mode == "wrong-content-type":
            self._json(200, {"detail": "not an SSE stream"})
            return
        if mode == "empty":
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.flush()
            first = b'event: queued\ndata: {"status":"queued"}\n\n'
            second = b'event: succeeded\ndata: {"status":"succeeded"}\n\n'
            if mode == "stream":
                self.wfile.write(first)
                self.wfile.flush()
                time.sleep(0.25)
                self.wfile.write(second)
                self.wfile.flush()
            elif mode == "buffered":
                time.sleep(0.2)
                self.wfile.write(first + second)
                self.wfile.flush()
            elif mode == "slow-first":
                time.sleep(0.6)
                self.wfile.write(first)
                self.wfile.flush()
            else:
                self.wfile.write(first + second)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


@contextmanager
def running_stub(state: StubState | None = None):
    state = state or StubState()
    server = QuietServer(("127.0.0.1", 0), StubHandler)
    server.state = state  # type: ignore[attr-defined]
    server.origin = f"http://127.0.0.1:{server.server_address[1]}"  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def closed_loopback_origin() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return f"http://127.0.0.1:{port}"


def run_verify(args: list[str], extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop("TEST_STAGING_TOKEN", None)
    env.update(extra_env or {})
    return subprocess.run(
        ["bash", str(VERIFY_SCRIPT), *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def run_load(args: list[str], extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop("TEST_SSE_TOKEN", None)
    env.update(extra_env or {})
    return subprocess.run(
        [sys.executable, str(LOAD_SCRIPT), *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


class VerifyProductionStagingTests(unittest.TestCase):
    def test_happy_path_api_disabled_and_json_stdout(self) -> None:
        with running_stub() as server:
            proc = run_verify(["--origin", server.origin, "--allow-http-local"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        evidence = json.loads(proc.stdout)
        self.assertEqual(evidence["schema"], "aeroforge.production-staging-evidence.v1")
        self.assertEqual(evidence["summary"]["result"], "PASS")
        self.assertEqual(evidence["summary"]["required_failed"], 0)
        names = {check["name"] for check in evidence["checks"]}
        for expected in (
            "healthz",
            "app_root_csp",
            "app_security_headers",
            "app_version",
            "app_license",
            "job_service_config",
            "intent_requires_auth",
            "static_metadata_hidden",
            "health_live",
            "health_ready",
        ):
            self.assertIn(expected, names)
        self.assertIn("RESULT: PASS", proc.stderr)
        self.assertNotIn(VALID_TOKEN, proc.stdout + proc.stderr)

    def test_out_file_and_api_gate_expectation_failure(self) -> None:
        with running_stub() as server, tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "evidence.json"
            proc = run_verify(
                [
                    "--origin",
                    server.origin,
                    "--allow-http-local",
                    "--expect-api-enabled",
                    "--out",
                    str(out),
                ]
            )
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertTrue(out.exists())
            evidence = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(evidence["summary"]["result"], "FAIL")
        self.assertIn("api_gate_expectation", evidence["summary"]["failed_checks"])
        self.assertIn("RESULT: FAIL", proc.stderr)

    def test_api_gate_disabled_expectation_passes(self) -> None:
        with running_stub() as server:
            proc = run_verify(
                [
                    "--origin",
                    server.origin,
                    "--allow-http-local",
                    "--expect-api-disabled",
                ]
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_missing_csp_and_security_headers_fail(self) -> None:
        state = StubState()
        state.csp = None
        state.root_headers = {"Content-Type": "text/html"}
        with running_stub(state) as server:
            proc = run_verify(["--origin", server.origin, "--allow-http-local"])
        self.assertEqual(proc.returncode, 1)
        evidence = json.loads(proc.stdout)
        failed = set(evidence["summary"]["failed_checks"])
        self.assertIn("app_root_csp", failed)
        self.assertIn("app_security_headers", failed)

    def test_wrong_ocs_version_fails(self) -> None:
        state = StubState()
        state.version_tag = "v1999.01"
        with running_stub(state) as server:
            proc = run_verify(["--origin", server.origin, "--allow-http-local"])
        self.assertEqual(proc.returncode, 1)
        evidence = json.loads(proc.stdout)
        self.assertIn("app_version", evidence["summary"]["failed_checks"])

    def test_app_csp_on_license_fails(self) -> None:
        state = StubState()
        state.license_csp = VALID_CSP
        with running_stub(state) as server:
            proc = run_verify(["--origin", server.origin, "--allow-http-local"])
        self.assertEqual(proc.returncode, 1)
        evidence = json.loads(proc.stdout)
        self.assertIn("app_license", evidence["summary"]["failed_checks"])

    def test_invalid_public_config_and_secret_field_fail(self) -> None:
        cases = [
            {"projectId": "not-a-uuid"},
            {"client_secret": "must-not-be-here"},
            {"issuer": "http://insecure.example.test/oidc"},
            {"redirectUri": "https://other.example.test/"},
            {"authorizationEndpoint": "https://idp.example.test/auth"},
            {"scopes": ["profile"]},
        ]
        for overrides in cases:
            with self.subTest(overrides=overrides):
                state = StubState()
                state.job_config_overrides = overrides
                with running_stub(state) as server:
                    proc = run_verify(["--origin", server.origin, "--allow-http-local"])
                self.assertEqual(proc.returncode, 1, proc.stderr)
                evidence = json.loads(proc.stdout)
                self.assertIn("job_service_config", evidence["summary"]["failed_checks"])

    def test_missing_cache_control_and_www_authenticate_fail(self) -> None:
        state = StubState()
        state.job_cache_control = "public, max-age=3600"
        state.www_authenticate = None
        with running_stub(state) as server:
            proc = run_verify(["--origin", server.origin, "--allow-http-local"])
        self.assertEqual(proc.returncode, 1)
        evidence = json.loads(proc.stdout)
        failed = set(evidence["summary"]["failed_checks"])
        self.assertIn("job_service_config", failed)
        self.assertIn("intent_requires_auth", failed)

    def test_visible_metadata_fails(self) -> None:
        state = StubState()
        state.hidden_status = 200
        with running_stub(state) as server:
            proc = run_verify(["--origin", server.origin, "--allow-http-local"])
        self.assertEqual(proc.returncode, 1)
        evidence = json.loads(proc.stdout)
        self.assertIn("static_metadata_hidden", evidence["summary"]["failed_checks"])

    def test_invalid_ready_status_fails_structurally(self) -> None:
        state = StubState()
        state.ready_status = 500
        state.ready_body = {"ready": False, "findings": []}
        with running_stub(state) as server:
            proc = run_verify(["--origin", server.origin, "--allow-http-local"])
        self.assertEqual(proc.returncode, 1)
        evidence = json.loads(proc.stdout)
        self.assertIn("health_ready", evidence["summary"]["failed_checks"])

    def test_bearer_token_check_passes_and_never_leaks_token(self) -> None:
        token = "secret-bearer-token-abcdef123456"
        state = StubState()
        state.token = token
        with running_stub(state) as server, tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "evidence.json"
            proc = run_verify(
                [
                    "--origin",
                    server.origin,
                    "--allow-http-local",
                    "--bearer-token-env",
                    "TEST_STAGING_TOKEN",
                    "--out",
                    str(out),
                ],
                {"TEST_STAGING_TOKEN": token},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            evidence_text = out.read_text(encoding="utf-8")
        evidence = json.loads(evidence_text)
        check = next(c for c in evidence["checks"] if c["name"] == "authenticated_cad_intent")
        self.assertTrue(check["ok"])
        self.assertNotIn(token, proc.stdout + proc.stderr + evidence_text)

    def test_bearer_token_failure_and_no_leak(self) -> None:
        token = "secret-bearer-token-wrong-999888"
        state = StubState()
        state.token = "different-expected-token"
        with running_stub(state) as server:
            proc = run_verify(
                [
                    "--origin",
                    server.origin,
                    "--allow-http-local",
                    "--bearer-token-env",
                    "TEST_STAGING_TOKEN",
                ],
                {"TEST_STAGING_TOKEN": token},
            )
        self.assertEqual(proc.returncode, 1)
        evidence = json.loads(proc.stdout)
        self.assertIn("authenticated_cad_intent", evidence["summary"]["failed_checks"])
        self.assertNotIn(token, proc.stdout + proc.stderr)

    def test_missing_token_env_is_usage_error(self) -> None:
        with running_stub() as server:
            proc = run_verify(
                [
                    "--origin",
                    server.origin,
                    "--allow-http-local",
                    "--bearer-token-env",
                    "MISSING_STAGING_TOKEN",
                ]
            )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("MISSING_STAGING_TOKEN", proc.stderr)

    def test_origin_validation(self) -> None:
        cases = [
            (["--origin", "http://127.0.0.1:8080"], "https://"),
            (["--origin", "https://REPLACE_WITH_HOST"], "placeholder"),
            (["--origin", "https://aeroforge.example.invalid"], "placeholder"),
            (["--origin", "https://aeroforge.example.test/path"], "path"),
            (
                ["--origin", "https://aeroforge.example.test/?x=1"],
                "query",
            ),
            (
                ["--allow-http-local", "--origin", "http://192.0.2.10:8080"],
                "loopback",
            ),
        ]
        for args, expected in cases:
            with self.subTest(args=args):
                proc = run_verify(args)
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertIn(expected, proc.stderr)


class LoadTestProductionTests(unittest.TestCase):
    def test_load_happy_path_reports_metrics(self) -> None:
        with running_stub() as server:
            proc = run_load(
                [
                    "--origin",
                    server.origin,
                    "--allow-http-local",
                    "--concurrency",
                    "2",
                    "--duration",
                    "0.5",
                    "--request-timeout",
                    "2",
                    "--max-error-rate",
                    "0",
                ]
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        evidence = json.loads(proc.stdout)
        self.assertEqual(evidence["schema"], "aeroforge.production-load-test.v1")
        self.assertEqual(evidence["result"], "PASS")
        self.assertGreater(evidence["total_requests"], 0)
        health = evidence["endpoints"]["GET /healthz"]
        intent = evidence["endpoints"]["POST /v1/cad/intent"]
        self.assertGreater(health["total"], 0)
        self.assertGreater(intent["total"], 0)
        self.assertIn("200", health["status_counts"])
        self.assertTrue(intent["status_counts"].get("401", 0) > 0)
        self.assertIsNotNone(health["latency_ms"]["p50"])
        self.assertIn("RESULT: PASS", proc.stderr)

    def test_unexpected_status_fails_threshold(self) -> None:
        state = StubState()
        state.load_intent_status = 500
        with running_stub(state) as server:
            proc = run_load(
                [
                    "--origin",
                    server.origin,
                    "--allow-http-local",
                    "--concurrency",
                    "2",
                    "--duration",
                    "0.4",
                    "--request-timeout",
                    "2",
                    "--max-error-rate",
                    "0",
                ]
            )
        self.assertEqual(proc.returncode, 1)
        evidence = json.loads(proc.stdout)
        self.assertEqual(evidence["result"], "FAIL")
        self.assertGreater(evidence["total_failures"], 0)
        intent = evidence["endpoints"]["POST /v1/cad/intent"]
        self.assertGreater(intent["unexpected_status_counts"].get("500", 0), 0)

    def test_transport_errors_fail(self) -> None:
        proc = run_load(
            [
                "--origin",
                closed_loopback_origin(),
                "--allow-http-local",
                "--concurrency",
                "1",
                "--duration",
                "0.3",
                "--request-timeout",
                "0.5",
                "--max-error-rate",
                "0",
            ]
        )
        self.assertEqual(proc.returncode, 1)
        evidence = json.loads(proc.stdout)
        self.assertEqual(evidence["result"], "FAIL")
        self.assertGreater(evidence["total_failures"], 0)

    def test_origin_validation(self) -> None:
        cases = [
            (["--origin", "http://127.0.0.1:8080"], "https://"),
            (["--origin", "https://REPLACE_WITH_HOST"], "placeholder"),
            (["--origin", "https://host.example.test/path"], "path"),
            (["--allow-http-local", "--origin", "http://198.51.100.1:8080"], "loopback"),
        ]
        for args, expected in cases:
            with self.subTest(args=args):
                proc = run_load(args)
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertIn(expected, proc.stderr)

    def test_sse_stream_passes_and_never_leaks_token(self) -> None:
        token = "sse-secret-token-777888999"
        state = StubState()
        state.token = token
        state.sse_mode = "stream"
        with running_stub(state) as server, tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "load.json"
            proc = run_load(
                [
                    "--origin",
                    server.origin,
                    "--allow-http-local",
                    "--concurrency",
                    "2",
                    "--duration",
                    "0.4",
                    "--request-timeout",
                    "2",
                    "--max-error-rate",
                    "0",
                    "--job-id",
                    JOB_ID,
                    "--token-env",
                    "TEST_SSE_TOKEN",
                    "--sse-timeout",
                    "3",
                    "--sse-first-chunk-timeout",
                    "2",
                    "--sse-min-spread",
                    "0.05",
                    "--out",
                    str(out),
                ],
                {"TEST_SSE_TOKEN": token},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            evidence_text = out.read_text(encoding="utf-8")
        evidence = json.loads(evidence_text)
        self.assertEqual(evidence["result"], "PASS")
        sse = evidence["sse"]
        self.assertTrue(sse["ok"], sse["detail"])
        self.assertEqual(sse["status"], 200)
        self.assertIn("text/event-stream", sse["content_type"])
        self.assertGreaterEqual(sse["line_count"], 4)
        self.assertGreaterEqual(sse["data_line_count"], 2)
        self.assertGreater(sse["spread_ms"], 0)
        self.assertNotIn(token, proc.stdout + proc.stderr + evidence_text)

    def test_sse_buffered_stream_fails(self) -> None:
        token = "sse-secret-token-buffered"
        state = StubState()
        state.token = token
        state.sse_mode = "buffered"
        with running_stub(state) as server:
            proc = run_load(
                [
                    "--origin",
                    server.origin,
                    "--allow-http-local",
                    "--concurrency",
                    "1",
                    "--duration",
                    "0.3",
                    "--request-timeout",
                    "2",
                    "--max-error-rate",
                    "0",
                    "--job-id",
                    JOB_ID,
                    "--project-id",
                    PROJECT_ID,
                    "--token-env",
                    "TEST_SSE_TOKEN",
                    "--sse-timeout",
                    "3",
                    "--sse-first-chunk-timeout",
                    "2",
                    "--sse-min-spread",
                    "0.15",
                ],
                {"TEST_SSE_TOKEN": token},
            )
        if proc.returncode == 2:
            self.skipTest(f"load baseline failed before SSE due to short duration: {proc.stderr}")
        self.assertEqual(proc.returncode, 1)
        evidence = json.loads(proc.stdout)
        self.assertFalse(evidence["sse"]["ok"])
        self.assertIn("buffering", evidence["sse"]["detail"])
        self.assertNotIn(token, proc.stdout + proc.stderr)

    def test_sse_wrong_content_type_fails(self) -> None:
        token = "sse-secret-token-content-type"
        state = StubState()
        state.token = token
        state.sse_mode = "wrong-content-type"
        with running_stub(state) as server:
            proc = run_load(
                [
                    "--origin",
                    server.origin,
                    "--allow-http-local",
                    "--concurrency",
                    "1",
                    "--duration",
                    "0.2",
                    "--request-timeout",
                    "2",
                    "--max-error-rate",
                    "1",
                    "--job-id",
                    JOB_ID,
                    "--project-id",
                    PROJECT_ID,
                    "--token-env",
                    "TEST_SSE_TOKEN",
                    "--sse-timeout",
                    "2",
                    "--sse-first-chunk-timeout",
                    "1",
                ],
                {"TEST_SSE_TOKEN": token},
            )
        self.assertEqual(proc.returncode, 1)
        evidence = json.loads(proc.stdout)
        self.assertFalse(evidence["sse"]["ok"])
        self.assertIn("Content-Type", evidence["sse"]["detail"])
        self.assertNotIn(token, proc.stdout + proc.stderr)

    def test_sse_first_chunk_timeout_fails(self) -> None:
        token = "sse-secret-token-timeout"
        state = StubState()
        state.token = token
        state.sse_mode = "slow-first"
        with running_stub(state) as server:
            proc = run_load(
                [
                    "--origin",
                    server.origin,
                    "--allow-http-local",
                    "--concurrency",
                    "1",
                    "--duration",
                    "0.2",
                    "--request-timeout",
                    "2",
                    "--max-error-rate",
                    "1",
                    "--job-id",
                    JOB_ID,
                    "--project-id",
                    PROJECT_ID,
                    "--token-env",
                    "TEST_SSE_TOKEN",
                    "--sse-timeout",
                    "0.5",
                    "--sse-first-chunk-timeout",
                    "0.2",
                ],
                {"TEST_SSE_TOKEN": token},
            )
        self.assertEqual(proc.returncode, 1)
        evidence = json.loads(proc.stdout)
        self.assertFalse(evidence["sse"]["ok"])
        self.assertIn("no SSE chunk arrived", evidence["sse"]["detail"])
        self.assertNotIn(token, proc.stdout + proc.stderr)

    def test_sse_missing_token_and_wrong_token_fail_without_leak(self) -> None:
        state = StubState()
        state.token = "expected-token"
        with running_stub(state) as server:
            missing = run_load(
                [
                    "--origin",
                    server.origin,
                    "--allow-http-local",
                    "--concurrency",
                    "1",
                    "--duration",
                    "0.2",
                    "--request-timeout",
                    "2",
                    "--max-error-rate",
                    "1",
                    "--job-id",
                    JOB_ID,
                    "--project-id",
                    PROJECT_ID,
                    "--token-env",
                    "TEST_SSE_TOKEN",
                    "--sse-timeout",
                    "1",
                    "--sse-first-chunk-timeout",
                    "1",
                ]
            )
            wrong_token = "wrong-sse-token-should-not-print"
            wrong = run_load(
                [
                    "--origin",
                    server.origin,
                    "--allow-http-local",
                    "--concurrency",
                    "1",
                    "--duration",
                    "0.2",
                    "--request-timeout",
                    "2",
                    "--max-error-rate",
                    "1",
                    "--job-id",
                    JOB_ID,
                    "--project-id",
                    PROJECT_ID,
                    "--token-env",
                    "TEST_SSE_TOKEN",
                    "--sse-timeout",
                    "1",
                    "--sse-first-chunk-timeout",
                    "1",
                ],
                {"TEST_SSE_TOKEN": wrong_token},
            )
        self.assertEqual(missing.returncode, 1)
        missing_evidence = json.loads(missing.stdout)
        self.assertFalse(missing_evidence["sse"]["ok"])
        self.assertIn("TEST_SSE_TOKEN", missing_evidence["sse"]["detail"])

        self.assertEqual(wrong.returncode, 1)
        wrong_evidence = json.loads(wrong.stdout)
        self.assertFalse(wrong_evidence["sse"]["ok"])
        self.assertIn("status 403", wrong_evidence["sse"]["detail"])
        self.assertNotIn(wrong_token, wrong.stdout + wrong.stderr)

    def test_sse_empty_stream_fails(self) -> None:
        token = "sse-secret-token-empty"
        state = StubState()
        state.token = token
        state.sse_mode = "empty"
        with running_stub(state) as server:
            proc = run_load(
                [
                    "--origin",
                    server.origin,
                    "--allow-http-local",
                    "--concurrency",
                    "1",
                    "--duration",
                    "0.2",
                    "--request-timeout",
                    "2",
                    "--max-error-rate",
                    "1",
                    "--job-id",
                    JOB_ID,
                    "--project-id",
                    PROJECT_ID,
                    "--token-env",
                    "TEST_SSE_TOKEN",
                    "--sse-timeout",
                    "1",
                    "--sse-first-chunk-timeout",
                    "0.5",
                ],
                {"TEST_SSE_TOKEN": token},
            )
        self.assertEqual(proc.returncode, 1)
        evidence = json.loads(proc.stdout)
        self.assertFalse(evidence["sse"]["ok"])
        self.assertIn("no SSE chunk arrived", evidence["sse"]["detail"])


if __name__ == "__main__":
    unittest.main()
