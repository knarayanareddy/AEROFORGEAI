"""Fail-closed production API entrypoint.

The durable OIDC route layer is mounted only when the operator sets
``AEROFORGE_ENABLE_PRODUCTION_API=true``, every production readiness check
passes, and the durable dependencies initialize (OIDC JWKS file, PostgreSQL
store, and S3-compatible artifact store). Otherwise this entrypoint serves a
fail-closed app that returns 503 for readiness and every ``/v1`` route.

This entrypoint is intentionally separate from ``server.py``, which remains the
loopback integration harness. It never falls back to SQLite or the shared
bearer token. The worker is still a separate process with its own explicit
``AEROFORGE_ENABLE_WORKER=true`` gate.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .config import Settings, production_findings, readiness_report
from .http_security import (
    FixedWindowRateLimiter,
    RateLimitMiddleware,
    RequestSizeLimitMiddleware,
    SecurityHeadersMiddleware,
)
from .observability import install_observability

logger = logging.getLogger(__name__)
PRODUCTION_API_ENABLE_ENV = "AEROFORGE_ENABLE_PRODUCTION_API"
FAIL_CLOSED_FINDING = (
    "durable API adapter is not enabled; local harness cannot serve production traffic"
)


def _api_enabled() -> bool:
    return os.getenv(PRODUCTION_API_ENABLE_ENV, "").lower() == "true"


def _create_fail_closed_app(
    settings: Settings,
    *,
    extra_findings: list[str] | None = None,
) -> FastAPI:
    app = FastAPI(
        title="AeroForge production API foundation",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
    )
    extra = list(extra_findings or [])
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(RequestSizeLimitMiddleware, max_bytes=settings.request_max_bytes)
    app.add_middleware(
        RateLimitMiddleware,
        limiter=FixedWindowRateLimiter(limit=settings.rate_limit_per_minute, window_seconds=60),
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.public_origin] if settings.public_origin.startswith("https://") else [],
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "Last-Event-ID", "X-Project-ID"],
    )

    @app.get("/health/live")
    def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready() -> JSONResponse:
        report = readiness_report(settings)
        findings = list(report["findings"])
        for finding in extra:
            if finding not in findings:
                findings.append(finding)
        if not findings:
            findings.append(FAIL_CLOSED_FINDING)
        return JSONResponse(
            status_code=503,
            content={**report, "ready": False, "findings": findings},
        )

    @app.get("/health")
    def health() -> JSONResponse:
        return ready()

    @app.api_route("/v1/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def unavailable(path: str) -> None:
        # Do not echo arbitrary body/query data into an error response.
        raise HTTPException(
            status_code=503,
            detail={
                "code": "production_adapter_not_enabled",
                "path": path[:128],
                "message": (
                    "The production service boundary is fail-closed until its durable "
                    "repository, OIDC authorization, artifact store, and worker are "
                    "configured and enabled."
                ),
            },
        )

    install_observability(app)
    return app


def create_production_app(
    *,
    settings: Settings | None = None,
    store: object | None = None,
    authenticator: object | None = None,
    artifact_store: object | None = None,
    registry: object | None = None,
    enabled: bool | None = None,
) -> FastAPI:
    """Build the production app, or a fail-closed app when configuration is incomplete.

    Dependencies may be injected for local contract tests. When omitted, the
    app constructs the PostgreSQL store, OIDC authenticator from the JWKS file,
    and S3-compatible store from the same environment settings used by the
    worker.
    """
    if settings is None:
        settings = Settings.from_env()
    if not isinstance(settings, Settings):
        raise TypeError("settings must be a Settings instance")

    is_enabled = _api_enabled() if enabled is None else enabled
    if not is_enabled:
        return _create_fail_closed_app(settings, extra_findings=[FAIL_CLOSED_FINDING])

    findings = production_findings(settings)
    if findings:
        return _create_fail_closed_app(settings)

    try:
        from .object_store import artifact_store_from_env
        from .oidc import OidcAuthenticator
        from .postgres_store import PostgresJobStore
        from .production_api import create_production_api_app

        durable_store = store if store is not None else PostgresJobStore(settings.storage_url)
        durable_artifacts = (
            artifact_store
            if artifact_store is not None
            else artifact_store_from_env(settings.artifact_store_url)
        )
        durable_authenticator = (
            authenticator
            if authenticator is not None
            else OidcAuthenticator(
                issuer=settings.oidc_issuer,
                audience=settings.oidc_audience,
                jwks_file=Path(settings.oidc_jwks_file),
            )
        )
        durable_app = create_production_api_app(
            settings=settings,
            store=durable_store,
            authenticator=durable_authenticator,
            artifact_store=durable_artifacts,
            registry=registry,
        )
        install_observability(durable_app)
        return durable_app
    except Exception as exc:  # noqa: BLE001 - keep the service fail-closed on any setup failure
        # Keep detailed setup errors in server logs. The unauthenticated
        # readiness response must not expose DSNs, paths, or credential values.
        logger.exception("durable API adapter failed to initialize")
        return _create_fail_closed_app(
            settings,
            extra_findings=[
                f"durable API adapter failed to initialize: {type(exc).__name__}"
            ],
        )


settings = Settings.from_env()
app = create_production_app(settings=settings)


def main() -> None:
    import uvicorn

    uvicorn.run(create_production_app(), host="0.0.0.0", port=8000, access_log=False, server_header=False)


if __name__ == "__main__":
    main()
