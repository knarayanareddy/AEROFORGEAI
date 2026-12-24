"""Fail-closed production observability helpers.

The production API exposes a small Prometheus text endpoint only when a
dedicated ``AEROFORGE_METRICS_TOKEN`` is configured. The token is compared in
constant time and is never rendered in metrics or error responses. Metrics use
only the HTTP method and status labels; request paths are deliberately not
recorded because job, project, and artifact identifiers would create unbounded
cardinality and could expose tenant data.
"""
from __future__ import annotations

import hmac
import os
import threading
import time
from typing import Final

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

METRICS_TOKEN_ENV: Final = "AEROFORGE_METRICS_TOKEN"
MIN_METRICS_TOKEN_LENGTH: Final = 32

_KNOWN_METHODS: Final = frozenset(
    {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "CONNECT", "TRACE"}
)
_DURATION_BUCKETS: Final = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)


def _normalize_method(raw: object) -> str:
    method = str(raw or "GET").upper()
    return method if method in _KNOWN_METHODS else "OTHER"


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class ServiceMetrics:
    """In-process Prometheus counters and non-streaming request histogram.

    Counters reset when the API process restarts, so use ``rate()`` and
    ``increase()`` rather than raw counter values across restarts.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._requests: dict[tuple[str, str], int] = {}
        self._durations: dict[str, dict[str, object]] = {}

    def inc_request(self, method: str, status: str) -> None:
        key = (_normalize_method(method), str(status))
        with self._lock:
            self._requests[key] = self._requests.get(key, 0) + 1

    def observe_duration(self, method: str, seconds: float) -> None:
        normalized = _normalize_method(method)
        try:
            value = float(seconds)
        except (TypeError, ValueError):
            value = 0.0
        if value < 0 or value != value:  # negative or NaN
            value = 0.0
        with self._lock:
            entry = self._durations.get(normalized)
            if entry is None:
                entry = {"buckets": [0] * len(_DURATION_BUCKETS), "sum": 0.0, "count": 0}
                self._durations[normalized] = entry
            buckets = entry["buckets"]
            assert isinstance(buckets, list)
            for index, bound in enumerate(_DURATION_BUCKETS):
                if value <= bound:
                    buckets[index] += 1
            entry["sum"] = float(entry["sum"]) + value
            entry["count"] = int(entry["count"]) + 1

    def render(self) -> str:
        with self._lock:
            requests = dict(self._requests)
            durations = {
                method: {
                    "buckets": list(entry["buckets"]),
                    "sum": float(entry["sum"]),
                    "count": int(entry["count"]),
                }
                for method, entry in self._durations.items()
            }

        lines = [
            "# HELP aeroforge_http_requests_total HTTP requests handled by the production API.",
            "# TYPE aeroforge_http_requests_total counter",
        ]
        for (method, status), count in sorted(requests.items()):
            lines.append(
                'aeroforge_http_requests_total{method="%s",status="%s"} %d'
                % (_escape_label(method), _escape_label(status), count)
            )

        lines.extend(
            [
                "# HELP aeroforge_http_request_duration_seconds Non-streaming HTTP request duration in seconds.",
                "# TYPE aeroforge_http_request_duration_seconds histogram",
            ]
        )
        for method, entry in sorted(durations.items()):
            escaped = _escape_label(method)
            buckets = entry["buckets"]
            assert isinstance(buckets, list)
            for bound, count in zip(_DURATION_BUCKETS, buckets):
                lines.append(
                    'aeroforge_http_request_duration_seconds_bucket{method="%s",le="%g"} %d'
                    % (escaped, bound, count)
                )
            lines.append(
                'aeroforge_http_request_duration_seconds_bucket{method="%s",le="+Inf"} %d'
                % (escaped, int(entry["count"]))
            )
            lines.append(
                'aeroforge_http_request_duration_seconds_sum{method="%s"} %.9f'
                % (escaped, float(entry["sum"]))
            )
            lines.append(
                'aeroforge_http_request_duration_seconds_count{method="%s"} %d'
                % (escaped, int(entry["count"]))
            )
        return "\n".join(lines) + "\n"


class RequestMetricsMiddleware:
    """Count requests and time non-streaming responses with bounded labels."""

    def __init__(self, app: ASGIApp, metrics: ServiceMetrics):
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") == "/metrics":
            await self.app(scope, receive, send)
            return

        method = _normalize_method(scope.get("method"))
        started = time.monotonic()
        status = 500
        response_started = False
        is_stream = False

        async def send_with_metrics(message: Message) -> None:
            nonlocal status, response_started, is_stream
            if message["type"] == "http.response.start":
                response_started = True
                status = int(message.get("status", 500))
                for key, value in message.get("headers", []):
                    if key.lower() == b"content-type":
                        is_stream = value.decode("latin-1").lower().startswith("text/event-stream")
                        break
            await send(message)

        try:
            await self.app(scope, receive, send_with_metrics)
        except BaseException:
            if not response_started:
                status = 500
            raise
        finally:
            self.metrics.inc_request(method, str(status))
            # SSE responses stay open for the job lifetime and would dominate
            # the latency histogram. Count the request, but do not time the stream.
            if not is_stream:
                self.metrics.observe_duration(method, time.monotonic() - started)


def _configured_token() -> str | None:
    token = os.environ.get(METRICS_TOKEN_ENV, "")
    if len(token) < MIN_METRICS_TOKEN_LENGTH:
        return None
    if any(character.isspace() for character in token):
        return None
    return token


def _metrics_access_error(request: Request) -> Response | None:
    token = _configured_token()
    if token is None:
        return JSONResponse(status_code=404, content={"detail": "Not Found"})

    header = request.headers.get("authorization", "")
    scheme, separator, provided = header.partition(" ")
    if (
        not separator
        or scheme.lower() != "bearer"
        or not provided
        or provided != provided.strip()
        or any(character.isspace() for character in provided)
    ):
        return JSONResponse(
            status_code=401,
            content={"detail": "metrics bearer token required"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not hmac.compare_digest(provided.encode("utf-8"), token.encode("utf-8")):
        return JSONResponse(
            status_code=401,
            content={"detail": "invalid metrics bearer token"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    return None


def install_observability(app: FastAPI) -> ServiceMetrics:
    """Install the gated /metrics route and HTTP metrics middleware once."""
    existing = getattr(app.state, "service_metrics", None)
    if isinstance(existing, ServiceMetrics):
        return existing

    metrics = ServiceMetrics()
    app.state.service_metrics = metrics
    app.add_middleware(RequestMetricsMiddleware, metrics=metrics)

    @app.get("/metrics", include_in_schema=False)
    def metrics_endpoint(request: Request) -> Response:
        error = _metrics_access_error(request)
        if error is not None:
            return error
        return PlainTextResponse(
            metrics.render(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    return metrics
