#!/usr/bin/env python3
"""Load and SSE streaming check for a deployed AeroForge production gateway.

The script uses only the Python standard library. It sends unauthenticated
requests to /healthz and /v1/cad/intent for a bounded duration, reports status
counts, latency percentiles, and requests per second, and fails when the error
rate exceeds the configured threshold.

With --job-id, it also opens the authenticated SSE endpoint
/v1/jobs/<job-id>/events with a bearer token read from an environment variable.
It checks the content type, first-chunk timeout, and whether multiple SSE lines
arrive in one burst (a sign of proxy buffering). The bearer token is never
printed or written to the evidence output.

Exit status: 0 = PASS, 1 = FAIL, 2 = usage/configuration error.
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import socket
import ssl
import sys
import time
from urllib.parse import quote, urlsplit

PLACEHOLDER = re.compile(r"REPLACE_WITH|example\.invalid|PLACEHOLDER", re.I)
INTENT_BODY = b'{"prompt":"make a 2D wedge with a 11 degree ramp"}'
ENDPOINTS = (
    ("GET /healthz", "GET", "/healthz", None, frozenset({200})),
    ("POST /v1/cad/intent", "POST", "/v1/cad/intent", INTENT_BODY, frozenset({401, 429})),
)


def validate_origin(raw: str, allow_http_local: bool) -> str:
    if not raw:
        raise ValueError("origin must not be empty")
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in raw):
        raise ValueError("origin contains whitespace or control characters")
    if PLACEHOLDER.search(raw):
        raise ValueError("origin still contains a placeholder value")
    if "\\" in raw or any(ch in raw for ch in "\"'`"):
        raise ValueError("origin contains unsafe characters")
    parts = urlsplit(raw)
    if parts.scheme not in ("https", "http"):
        raise ValueError("origin must use https://")
    if parts.scheme == "http":
        if not allow_http_local:
            raise ValueError("origin must use https:// (use --allow-http-local only for loopback tests)")
        host = parts.hostname or ""
        try:
            is_loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError:
            is_loopback = False
        if not is_loopback:
            raise ValueError("--allow-http-local permits only loopback http origins")
    if not parts.hostname:
        raise ValueError("origin must include a host")
    if parts.username is not None or parts.password is not None:
        raise ValueError("origin must not contain credentials")
    if parts.query or parts.fragment:
        raise ValueError("origin must not contain a query or fragment")
    if parts.path not in ("",):
        raise ValueError("origin must not contain a path (remove any trailing /)")
    if parts.port is not None and not (1 <= parts.port <= 65535):
        raise ValueError("origin port is out of range")
    return f"{parts.scheme}://{parts.netloc}"


def connection_for(origin: str, timeout: float) -> http.client.HTTPConnection:
    parts = urlsplit(origin)
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if parts.scheme == "https":
        return http.client.HTTPSConnection(
            host, port, timeout=timeout, context=ssl.create_default_context()
        )
    return http.client.HTTPConnection(host, port, timeout=timeout)


def request_once(origin: str, method: str, path: str, body: bytes | None, timeout: float) -> int:
    conn = connection_for(origin, timeout)
    try:
        headers = {"Connection": "close", "User-Agent": "aeroforge-production-load-test/1"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        response.read(1024 * 1024)
        return int(response.status)
    finally:
        conn.close()


def percentile_ms(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(percentile / 100.0 * len(ordered)) - 1))
    return round(ordered[index] * 1000.0, 3)


def summarize_endpoint(
    stats: dict[str, object], elapsed: float, expected_statuses: frozenset[int]
) -> dict[str, object]:
    latencies = list(stats["latencies"])  # type: ignore[arg-type]
    statuses: Counter[str] = stats["statuses"]  # type: ignore[assignment]
    errors: Counter[str] = stats["errors"]  # type: ignore[assignment]
    total = len(latencies)
    unexpected = {
        status: count
        for status, count in statuses.items()
        if int(status) not in expected_statuses
    }
    return {
        "total": total,
        "status_counts": dict(sorted(statuses.items())),
        "transport_errors": dict(sorted(errors.items())),
        "unexpected_status_counts": dict(sorted(unexpected.items())),
        "unexpected_status_total": sum(unexpected.values()),
        "rps": round(total / elapsed, 3) if elapsed > 0 else 0.0,
        "latency_ms": {
            "p50": percentile_ms(latencies, 50),
            "p95": percentile_ms(latencies, 95),
            "p99": percentile_ms(latencies, 99),
            "max": round(max(latencies) * 1000.0, 3) if latencies else None,
        },
    }


def run_load(
    origin: str,
    concurrency: int,
    duration: float,
    request_timeout: float,
) -> tuple[dict[str, dict[str, object]], float]:
    stop_at = time.monotonic() + duration
    per_worker: list[dict[str, object]] = []

    def worker(worker_index: int) -> dict[str, object]:
        local: dict[str, dict[str, object]] = {
            name: {"latencies": [], "statuses": Counter(), "errors": Counter()}
            for name, *_rest in ENDPOINTS
        }
        iteration = worker_index
        while time.monotonic() < stop_at:
            endpoint = ENDPOINTS[iteration % len(ENDPOINTS)]
            iteration += 1
            name, method, path, body, _expected = endpoint
            started = time.monotonic()
            try:
                status = request_once(origin, method, path, body, request_timeout)
                elapsed = time.monotonic() - started
                local[name]["latencies"].append(elapsed)  # type: ignore[union-attr]
                local[name]["statuses"][str(status)] += 1  # type: ignore[index]
            except Exception as exc:  # noqa: BLE001 - counted as a transport failure
                elapsed = time.monotonic() - started
                local[name]["latencies"].append(elapsed)  # type: ignore[union-attr]
                local[name]["errors"][type(exc).__name__] += 1  # type: ignore[index]
        return local

    clock_start = time.monotonic()
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures = [executor.submit(worker, index) for index in range(concurrency)]
        per_worker = [future.result() for future in futures]
    elapsed = max(0.001, time.monotonic() - clock_start)

    merged: dict[str, dict[str, object]] = {
        name: {"latencies": [], "statuses": Counter(), "errors": Counter()}
        for name, *_rest in ENDPOINTS
    }
    for local in per_worker:
        for name, *_rest in ENDPOINTS:
            merged[name]["latencies"].extend(local[name]["latencies"])  # type: ignore[union-attr]
            merged[name]["statuses"].update(local[name]["statuses"])  # type: ignore[union-attr]
            merged[name]["errors"].update(local[name]["errors"])  # type: ignore[union-attr]
    return merged, elapsed


def fetch_project_id(origin: str, timeout: float) -> str:
    conn = connection_for(origin, timeout)
    try:
        conn.request(
            "GET",
            "/job-service-config.json",
            headers={"Connection": "close", "User-Agent": "aeroforge-production-load-test/1"},
        )
        response = conn.getresponse()
        body = response.read(1024 * 1024)
        if response.status != 200:
            raise RuntimeError(f"job-service-config.json returned status {response.status}")
    finally:
        conn.close()
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("job-service-config.json is not valid JSON") from exc
    project_id = data.get("projectId") if isinstance(data, dict) else None
    if not isinstance(project_id, str) or not project_id.strip():
        raise RuntimeError("job-service-config.json has no projectId")
    return project_id


def redact(text: str, token: str) -> str:
    return text.replace(token, "[REDACTED]") if token else text


def check_sse(
    *,
    origin: str,
    job_id: str,
    token_env: str,
    project_id: str | None,
    timeout: float,
    first_chunk_timeout: float,
    min_spread: float,
) -> dict[str, object]:
    result: dict[str, object] = {
        "ok": False,
        "job_id": job_id,
        "token_env": token_env,
        "status": 0,
        "content_type": None,
        "first_chunk_ms": None,
        "spread_ms": None,
        "line_count": 0,
        "data_line_count": 0,
        "detail": "",
    }
    token = os.environ.get(token_env, "")
    if not token:
        result["detail"] = f"environment variable {token_env} is empty or not set"
        return result
    if any(ord(ch) < 0x21 or ord(ch) == 0x7F for ch in token):
        result["detail"] = f"token in {token_env} contains whitespace or control characters"
        return result
    if not job_id or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in job_id):
        result["detail"] = "job id is empty or contains control characters"
        return result
    try:
        resolved_project = project_id or fetch_project_id(origin, timeout)
    except Exception as exc:  # noqa: BLE001 - report a safe, redacted summary
        result["detail"] = redact(f"cannot resolve projectId: {type(exc).__name__}: {exc}", token)
        return result

    path = f"/v1/jobs/{quote(job_id, safe='')}/events"
    started = time.monotonic()
    conn = connection_for(origin, timeout)
    try:
        try:
            conn.request(
                "GET",
                path,
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Project-ID": resolved_project,
                    "Accept": "text/event-stream",
                    "Cache-Control": "no-cache",
                    "Connection": "close",
                    "User-Agent": "aeroforge-production-load-test/1",
                },
            )
            response = conn.getresponse()
        except Exception as exc:  # noqa: BLE001
            result["detail"] = redact(f"SSE request failed: {type(exc).__name__}: {exc}", token)
            return result

        result["status"] = int(response.status)
        content_type = response.getheader("Content-Type") or ""
        result["content_type"] = content_type
        if response.status != 200:
            try:
                response.read(4096)
            except Exception:
                pass
            result["detail"] = f"SSE endpoint returned status {response.status}, expected 200"
            return result
        if content_type.split(";", 1)[0].strip().lower() != "text/event-stream":
            result["detail"] = f"Content-Type is {content_type!r}, expected text/event-stream"
            return result

        overall_deadline = started + timeout
        first_deadline = started + first_chunk_timeout
        lines: list[tuple[float, str]] = []
        sock = getattr(response, "fp", None)
        raw_socket = getattr(getattr(sock, "raw", None), "_sock", None)
        if raw_socket is not None:
            raw_socket.settimeout(min(timeout, first_chunk_timeout))
        timed_out_before_first = False
        while len(lines) < 500:
            now = time.monotonic()
            deadline = first_deadline if not lines else overall_deadline
            remaining = deadline - now
            if remaining <= 0:
                if not lines:
                    timed_out_before_first = True
                break
            if raw_socket is not None:
                raw_socket.settimeout(max(0.01, min(remaining, timeout)))
            try:
                raw = response.readline()
            except (socket.timeout, TimeoutError):
                if not lines:
                    timed_out_before_first = True
                break
            except Exception as exc:  # noqa: BLE001
                if not lines:
                    result["detail"] = redact(
                        f"SSE read failed: {type(exc).__name__}: {exc}", token
                    )
                    return result
                break
            if not raw:
                break
            text = raw.decode("utf-8", "replace").rstrip("\r\n")
            if text.strip():
                lines.append((time.monotonic() - started, text))
        if timed_out_before_first or not lines:
            result["detail"] = (
                f"no SSE chunk arrived within {first_chunk_timeout:.3g}s "
                f"(overall timeout {timeout:.3g}s)"
            )
            return result

        result["line_count"] = len(lines)
        result["first_chunk_ms"] = round(lines[0][0] * 1000.0, 3)
        result["spread_ms"] = round((lines[-1][0] - lines[0][0]) * 1000.0, 3)
        data_lines = [line for _, line in lines if line.lstrip().startswith("data:")]
        result["data_line_count"] = len(data_lines)
        if not data_lines:
            result["detail"] = "SSE stream had no data: lines"
            return result
        if lines[0][0] > first_chunk_timeout:
            result["detail"] = (
                f"first SSE chunk arrived after {lines[0][0]:.3g}s, "
                f"limit {first_chunk_timeout:.3g}s"
            )
            return result
        spread = lines[-1][0] - lines[0][0]
        if len(lines) >= 2 and min_spread > 0 and spread < min_spread:
            result["detail"] = (
                f"SSE lines arrived in one burst (spread {spread:.3g}s < "
                f"{min_spread:.3g}s); possible proxy buffering"
            )
            return result
        result["ok"] = True
        result["detail"] = (
            f"status=200 content-type=text/event-stream lines={len(lines)} "
            f"data_lines={len(data_lines)} first_chunk_ms={result['first_chunk_ms']} "
            f"spread_ms={result['spread_ms']}"
        )
        return result
    finally:
        conn.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Bounded load and SSE verification for the AeroForge production gateway."
    )
    parser.add_argument("--origin", required=True, help="Public HTTPS origin (scheme and host only)")
    parser.add_argument("--concurrency", type=int, default=10, help="Concurrent workers (default 10)")
    parser.add_argument("--duration", type=float, default=10.0, help="Load duration in seconds (default 10)")
    parser.add_argument("--request-timeout", type=float, default=5.0, help="Per-request timeout in seconds")
    parser.add_argument(
        "--max-error-rate",
        type=float,
        default=0.01,
        help="Maximum allowed transport + unexpected-status rate (default 0.01)",
    )
    parser.add_argument("--out", help="Write JSON evidence to FILE instead of stdout")
    parser.add_argument(
        "--allow-http-local",
        action="store_true",
        help="Allow http:// only for loopback hostnames (tests/local use)",
    )
    parser.add_argument("--job-id", help="Optional job id for an authenticated SSE check")
    parser.add_argument(
        "--token-env",
        default="AEROFORGE_BEARER_TOKEN",
        help="Env var holding the bearer token for SSE (default AEROFORGE_BEARER_TOKEN)",
    )
    parser.add_argument("--project-id", help="Project UUID for SSE; fetched from /job-service-config.json if omitted")
    parser.add_argument("--sse-timeout", type=float, default=10.0, help="Overall SSE timeout in seconds")
    parser.add_argument(
        "--sse-first-chunk-timeout",
        type=float,
        default=5.0,
        help="Maximum seconds to wait for the first SSE chunk",
    )
    parser.add_argument(
        "--sse-min-spread",
        type=float,
        default=0.05,
        help="Minimum seconds between first and last SSE line; 0 disables the burst/buffering check",
    )
    args = parser.parse_args(argv)
    try:
        args.origin = validate_origin(args.origin, args.allow_http_local)
    except ValueError as exc:
        parser.error(str(exc))
    if args.concurrency < 1:
        parser.error("--concurrency must be at least 1")
    if args.duration <= 0:
        parser.error("--duration must be greater than 0")
    if args.request_timeout <= 0:
        parser.error("--request-timeout must be greater than 0")
    if not (0.0 <= args.max_error_rate <= 1.0):
        parser.error("--max-error-rate must be between 0 and 1")
    if args.sse_timeout <= 0 or args.sse_first_chunk_timeout <= 0:
        parser.error("SSE timeouts must be greater than 0")
    if args.sse_min_spread < 0:
        parser.error("--sse-min-spread must be 0 or greater")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", args.token_env):
        parser.error("--token-env must be a valid environment variable name")
    if args.job_id is not None and not args.job_id.strip():
        parser.error("--job-id must not be empty")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    merged, elapsed = run_load(
        args.origin, args.concurrency, args.duration, args.request_timeout
    )
    endpoint_results: dict[str, dict[str, object]] = {}
    total_requests = 0
    total_failures = 0
    failures: list[str] = []
    for name, _method, _path, _body, expected_statuses in ENDPOINTS:
        summary = summarize_endpoint(merged[name], elapsed, expected_statuses)
        endpoint_results[name] = summary
        total_requests += int(summary["total"])
        total_failures += sum(summary["transport_errors"].values()) + int(  # type: ignore[union-attr]
            summary["unexpected_status_total"]
        )
        if int(summary["total"]) == 0:
            failures.append(f"{name}: no requests completed")
    error_rate = (total_failures / total_requests) if total_requests else 1.0
    if total_requests and error_rate > args.max_error_rate:
        failures.append(
            f"error rate {error_rate:.4f} exceeds threshold {args.max_error_rate:.4f} "
            f"({total_failures}/{total_requests})"
        )

    sse_result: dict[str, object] | None = None
    if args.job_id is not None:
        sse_result = check_sse(
            origin=args.origin,
            job_id=args.job_id,
            token_env=args.token_env,
            project_id=args.project_id,
            timeout=args.sse_timeout,
            first_chunk_timeout=args.sse_first_chunk_timeout,
            min_spread=args.sse_min_spread,
        )
        if not sse_result.get("ok"):
            failures.append(f"SSE check failed: {sse_result.get('detail')}")

    result = "PASS" if not failures else "FAIL"
    evidence = {
        "schema": "aeroforge.production-load-test.v1",
        "captured_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "origin": args.origin,
        "concurrency": args.concurrency,
        "duration_seconds": round(elapsed, 3),
        "thresholds": {"max_error_rate": args.max_error_rate},
        "total_requests": total_requests,
        "total_failures": total_failures,
        "error_rate": round(error_rate, 6),
        "endpoints": endpoint_results,
        "sse": sse_result,
        "result": result,
        "failures": failures,
    }

    summary_lines = [
        f"Origin: {args.origin}",
        f"Load: concurrency={args.concurrency} duration={elapsed:.2f}s "
        f"requests={total_requests} error_rate={error_rate:.4f}",
    ]
    for name, summary in endpoint_results.items():
        latency = summary["latency_ms"]
        summary_lines.append(
            f"{name}: total={summary['total']} rps={summary['rps']} "
            f"statuses={summary['status_counts']} errors={summary['transport_errors']} "
            f"p50_ms={latency['p50']} p95_ms={latency['p95']} p99_ms={latency['p99']}"  # type: ignore[index]
        )
    if sse_result is not None:
        summary_lines.append(f"SSE: ok={sse_result['ok']} detail={sse_result['detail']}")
    for failure in failures:
        summary_lines.append(f"FAIL: {failure}")
    summary_lines.append(f"RESULT: {result}")

    for line in summary_lines:
        print(line, file=sys.stderr)
    encoded = json.dumps(evidence, indent=2, sort_keys=True) + "\n"
    if args.out:
        out_path = Path(args.out)
        if out_path.is_dir():
            print("load-test-production: --out must be a file path, not a directory", file=sys.stderr)
            return 2
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(encoded, encoding="utf-8")
        print(f"Evidence written to {out_path}", file=sys.stderr)
    else:
        sys.stdout.write(encoded)
    return 0 if result == "PASS" else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("load-test-production: interrupted", file=sys.stderr)
        raise SystemExit(130)
