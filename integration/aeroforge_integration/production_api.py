"""Durable production API routes for PostgresJobStore and OIDC principals.

This is the route layer for the PostgreSQL-backed service. `production_app.py`
mounts it only when `AEROFORGE_ENABLE_PRODUCTION_API=true` and all production
readiness checks pass; otherwise that entrypoint stays fail-closed and returns
503. Job submission validates the engine ID and request against the server-side
engine registry; artifacts are published only from the worker-validated
manifest.

Identity mapping is explicit and fail-closed:

- the OIDC `tenant_id`/`tid` claim is `tenants.external_subject`;
- the OIDC `sub` claim is `users.subject` inside that tenant;
- the OIDC `project_ids` claim lists PostgreSQL project UUID strings, and every
  request must pass both the token project scope, the token role, and the
  `project_members` row checked by `PostgresJobStore`.

`POST /v1/jobs` has no project field in the v1 contract, so its token must name
exactly one project. A token with zero or several projects is refused instead of
guessing a project.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
from typing import Any
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from .artifact_contract import is_valid_artifact_name
from .cad_editor_bridge import (
    CadEditorBridge,
    CadEditorNotFoundError,
    CadEditorUpstreamError,
    CadEditorValidationError,
)
from .cad_intent import parse_cad_prompt
from .config import Settings, readiness_report
from .engines import DEFAULT_ENGINE_REGISTRY, EngineRegistry, UnknownEngineError
from .http_security import (
    FixedWindowRateLimiter,
    RateLimitMiddleware,
    RequestSizeLimitMiddleware,
    SecurityHeadersMiddleware,
)
from .object_store import ArtifactStore
from .oidc import OidcAuthenticator, Principal, authorize_project
from .postgres_store import (
    TERMINAL_STATUSES,
    IdempotencyConflict,
    JobCapacityExceeded,
    PostgresJobStore,
)

_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
PROJECT_HEADER = "X-Project-ID"


class EngineJobSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine: str = Field(min_length=3, max_length=64)
    request: dict[str, Any]


class CadIntentSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1, max_length=1000)


class CadEditorSessionSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    jobId: str = Field(min_length=1, max_length=128)
    artifactName: str = Field(min_length=1, max_length=128)


class CadEditorEditSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: str = Field(min_length=1, max_length=32)
    handles: list[str] | None = None
    action: str | None = None
    vector: list[float] | None = None
    entities: list[dict[str, Any]] | None = None


class CadEditorExportSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: str = Field(min_length=1, max_length=8)


def _project_ids(principal: Principal) -> frozenset[UUID]:
    projects: set[UUID] = set()
    for raw in principal.project_ids:
        try:
            projects.add(UUID(raw))
        except (ValueError, AttributeError, TypeError):
            continue
    return frozenset(projects)


def _require_project_scope(principal: Principal, project_id: UUID, required_role: str | None = None) -> None:
    normalized = Principal(
        principal.subject,
        principal.tenant_id,
        principal.roles,
        principal.issuer,
        frozenset(str(value) for value in _project_ids(principal)),
    )
    authorize_project(
        normalized,
        tenant_id=principal.tenant_id,
        project_id=str(project_id),
        required_role=required_role,
    )


def _parse_job_id(raw: str) -> UUID:
    try:
        return UUID(raw)
    except (ValueError, AttributeError, TypeError) as exc:
        raise HTTPException(status_code=404, detail="job not found") from exc


def _parse_project_header(request: Request) -> UUID | None:
    raw = request.headers.get(PROJECT_HEADER)
    if raw is None:
        return None
    try:
        return UUID(raw)
    except (ValueError, AttributeError, TypeError):
        return None


def _resolve_identity(store: PostgresJobStore, principal: Principal) -> tuple[UUID, UUID]:
    resolved = store.resolve_principal(tenant_external_subject=principal.tenant_id, subject=principal.subject)
    if resolved is None:
        raise HTTPException(status_code=403, detail="OIDC principal is not provisioned for this tenant")
    return resolved["tenant_id"], resolved["user_id"]


def _authorized_job_project(
    store: PostgresJobStore,
    principal: Principal,
    *,
    tenant_id: UUID,
    user_id: UUID,
    job_id: UUID,
    expected_project_id: UUID,
) -> UUID | None:
    project_id = store.job_project_id(tenant_id=tenant_id, job_id=job_id, user_id=user_id)
    if project_id is None:
        return None
    if project_id not in _project_ids(principal):
        return None
    if project_id != expected_project_id:
        return None
    return project_id


def _audit(
    store: PostgresJobStore,
    *,
    tenant_id: UUID,
    principal: Principal,
    action: str,
    outcome: str,
    subject: str,
    detail: dict[str, Any] | None = None,
) -> None:
    store.write_audit_event(
        tenant_id=tenant_id,
        actor_subject=principal.subject,
        action=action,
        outcome=outcome,
        subject=subject,
        detail=detail,
    )


def _load_artifact_bytes(
    *,
    store: PostgresJobStore,
    artifact_store: ArtifactStore,
    tenant_id: UUID,
    project_id: UUID,
    job_id: UUID,
    name: str,
) -> tuple[dict[str, Any], bytes]:
    metadata = store.get_artifact(
        tenant_id=tenant_id,
        project_id=project_id,
        job_id=job_id,
        name=name,
    )
    if metadata is None:
        raise LookupError("artifact metadata not found")
    expires_at = metadata.get("expires_at")
    if isinstance(expires_at, datetime):
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= datetime.now(timezone.utc):
            raise LookupError("artifact metadata has expired")
    try:
        data = artifact_store.get(str(metadata["sha256"]))
    except (FileNotFoundError, KeyError) as exc:
        raise LookupError("artifact bytes are missing") from exc
    except (OSError, ValueError) as exc:
        raise ValueError("artifact bytes failed integrity verification") from exc
    digest = hashlib.sha256(data).hexdigest()
    if not hmac.compare_digest(digest, str(metadata["sha256"])) or len(data) != int(metadata["bytes"]):
        raise ValueError("artifact bytes failed integrity verification")
    return metadata, data


def create_production_api_app(
    *,
    settings: Settings,
    store: PostgresJobStore,
    authenticator: OidcAuthenticator,
    artifact_store: ArtifactStore,
    registry: EngineRegistry | None = None,
    cad_editor: CadEditorBridge | None = None,
) -> FastAPI:
    if not isinstance(settings, Settings):
        raise TypeError("settings must be a Settings instance")
    if settings.max_concurrent_jobs < 1:
        raise ValueError("max_concurrent_jobs must be positive")
    if not isinstance(store, PostgresJobStore):
        raise TypeError("store must be a PostgresJobStore")
    if not isinstance(authenticator, OidcAuthenticator):
        raise TypeError("authenticator must be an OidcAuthenticator")
    if artifact_store is None or not callable(getattr(artifact_store, "get", None)):
        raise TypeError("artifact_store must implement ArtifactStore")
    if registry is not None and not isinstance(registry, EngineRegistry):
        raise TypeError("registry must be an EngineRegistry")
    if cad_editor is not None and not isinstance(cad_editor, CadEditorBridge):
        raise TypeError("cad_editor must be a CadEditorBridge")
    engines = registry if registry is not None else DEFAULT_ENGINE_REGISTRY
    editor_bridge = cad_editor

    app = FastAPI(
        title="AeroForge durable production API",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.store = store
    app.state.authenticator = authenticator
    app.state.artifact_store = artifact_store
    app.state.engines = engines
    if editor_bridge is not None:
        app.state.cad_editor = editor_bridge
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
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "Last-Event-ID", PROJECT_HEADER],
    )

    def authenticate(request: Request) -> Principal:
        header = request.headers.get("authorization")
        if not header:
            raise HTTPException(
                status_code=401,
                detail="missing bearer token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token or token != token.strip():
            raise HTTPException(
                status_code=401,
                detail="invalid bearer token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        try:
            return authenticator.authenticate(token)
        except ValueError as exc:
            raise HTTPException(
                status_code=401,
                detail="invalid bearer token",
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc

    @app.get("/health/live")
    def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready() -> JSONResponse:
        report = readiness_report(settings)
        if not report["ready"]:
            return JSONResponse(status_code=503, content=report)
        findings: list[str] = []
        try:
            with store.connection() as conn, conn.cursor() as cur:
                cur.execute("SELECT 1")
        except Exception:
            findings.append("PostgreSQL metadata store is not reachable")
        probe = getattr(artifact_store, "probe", None)
        if callable(probe):
            try:
                probe()
            except Exception:
                findings.append("S3-compatible artifact store is not reachable")
        if findings:
            return JSONResponse(
                status_code=503,
                content={**report, "ready": False, "findings": findings},
            )
        return JSONResponse(status_code=200, content=report)

    @app.post("/v1/cad/intent")
    def parse_cad_intent(
        payload: CadIntentSubmission,
        request: Request,
        principal: Principal = Depends(authenticate),
    ) -> dict[str, Any]:
        tenant_id, user_id = _resolve_identity(store, principal)
        project_header = _parse_project_header(request)
        if project_header is None:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="cad.intent.parse",
                outcome="deny",
                subject=str(tenant_id),
                detail={"reason": "project_header"},
            )
            raise HTTPException(status_code=400, detail=f"{PROJECT_HEADER} must be a project UUID")
        projects = _project_ids(principal)
        if len(projects) != 1:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="cad.intent.parse",
                outcome="deny",
                subject=str(tenant_id),
                detail={"reason": "project_scope"},
            )
            raise HTTPException(
                status_code=403,
                detail="token must name exactly one project for CAD intent parsing",
            )
        project_id = next(iter(projects))
        if project_header != project_id:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="cad.intent.parse",
                outcome="deny",
                subject=str(project_id),
                detail={"reason": "project_header_mismatch"},
            )
            raise HTTPException(
                status_code=403,
                detail=f"{PROJECT_HEADER} does not match the token project scope",
            )
        try:
            _require_project_scope(principal, project_id, required_role="engineer")
        except PermissionError as exc:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="cad.intent.parse",
                outcome="deny",
                subject=str(project_id),
                detail={"reason": "role"},
            )
            raise HTTPException(status_code=403, detail="role authorization failed") from exc
        if not store.is_project_engineer(tenant_id=tenant_id, project_id=project_id, user_id=user_id):
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="cad.intent.parse",
                outcome="deny",
                subject=str(project_id),
                detail={"reason": "membership"},
            )
            raise HTTPException(
                status_code=403,
                detail="user is not an engineer/admin member of the project",
            )
        try:
            result = parse_cad_prompt(payload.prompt)
        except ValueError as exc:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="cad.intent.parse",
                outcome="deny",
                subject=str(project_id),
                detail={"reason": "invalid_prompt"},
            )
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _audit(
            store,
            tenant_id=tenant_id,
            principal=principal,
            action="cad.intent.parse",
            outcome="allow",
            subject=str(project_id),
            detail={"template": result["request"]["template"]},
        )
        return result

    @app.post("/v1/jobs", status_code=202, response_model=None)
    def submit_job(
        payload: EngineJobSubmission,
        request: Request,
        principal: Principal = Depends(authenticate),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> JSONResponse:
        tenant_id, user_id = _resolve_identity(store, principal)
        project_header = _parse_project_header(request)
        if project_header is None:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.submit",
                outcome="deny",
                subject=str(tenant_id),
                detail={"reason": "project_header"},
            )
            raise HTTPException(
                status_code=400,
                detail=f"{PROJECT_HEADER} must be a project UUID",
            )
        if not idempotency_key or not _SHA256_HEX.fullmatch(idempotency_key):
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.submit",
                outcome="deny",
                subject=str(tenant_id),
                detail={"reason": "invalid_idempotency_key"},
            )
            raise HTTPException(
                status_code=400,
                detail="Idempotency-Key must be a lowercase SHA-256 hex digest",
            )
        projects = _project_ids(principal)
        if len(projects) != 1:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.submit",
                outcome="deny",
                subject=str(tenant_id),
                detail={"reason": "project_scope"},
            )
            raise HTTPException(
                status_code=403,
                detail="token must name exactly one project for job submission",
            )
        project_id = next(iter(projects))
        if project_header != project_id:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.submit",
                outcome="deny",
                subject=str(project_id),
                detail={"reason": "project_header_mismatch"},
            )
            raise HTTPException(
                status_code=403,
                detail=f"{PROJECT_HEADER} does not match the token project scope",
            )
        try:
            _require_project_scope(principal, project_id, required_role="engineer")
        except PermissionError as exc:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.submit",
                outcome="deny",
                subject=str(project_id),
                detail={"reason": "role"},
            )
            raise HTTPException(status_code=403, detail="role authorization failed") from exc
        try:
            spec = engines.require(payload.engine)
        except UnknownEngineError as exc:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.submit",
                outcome="deny",
                subject=str(project_id),
                detail={"reason": "engine"},
            )
            raise HTTPException(status_code=422, detail="engine is not registered") from exc
        try:
            request_payload = spec.validate_request(payload.request)
        except ValueError as exc:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.submit",
                outcome="deny",
                subject=str(project_id),
                detail={"reason": "invalid_request"},
            )
            raise HTTPException(status_code=422, detail=f"invalid job request: {exc}") from exc
        canonical = json.dumps(
            {"engine": spec.engine_id, "request": request_payload},
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        request_sha256 = hashlib.sha256(canonical).hexdigest()
        try:
            receipt = store.submit(
                tenant_id=tenant_id,
                project_id=project_id,
                user_id=user_id,
                engine=spec.engine_id,
                request=request_payload,
                idempotency_key=idempotency_key,
                request_sha256=request_sha256,
                max_active_jobs=settings.max_concurrent_jobs,
            )
        except IdempotencyConflict as exc:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.submit",
                outcome="deny",
                subject=str(project_id),
                detail={"reason": "idempotency_conflict"},
            )
            raise HTTPException(
                status_code=409,
                detail="Idempotency-Key was reused for a different request",
            ) from exc
        except ValueError as exc:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.submit",
                outcome="deny",
                subject=str(project_id),
                detail={"reason": "invalid_request"},
            )
            raise HTTPException(status_code=400, detail="invalid job submission") from exc
        except PermissionError as exc:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.submit",
                outcome="deny",
                subject=str(project_id),
                detail={"reason": "membership"},
            )
            raise HTTPException(
                status_code=403,
                detail="user is not an engineer/admin member of the project",
            ) from exc
        except JobCapacityExceeded as exc:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.submit",
                outcome="deny",
                subject=str(project_id),
                detail={"reason": "capacity"},
            )
            raise HTTPException(status_code=429, detail="tenant concurrency quota exceeded") from exc
        _audit(
            store,
            tenant_id=tenant_id,
            principal=principal,
            action="job.submit",
            outcome="allow",
            subject=str(receipt.id),
            detail={"project_id": str(project_id), "replayed": receipt.replayed},
        )
        content = {"id": str(receipt.id), "status": receipt.status, "events_url": receipt.events_url}
        if receipt.replayed:
            return JSONResponse(status_code=200, content=content, headers={"Idempotency-Replayed": "true"})
        return JSONResponse(status_code=202, content=content)

    @app.get("/v1/jobs/{job_id}")
    def get_job(
        job_id: str,
        request: Request,
        principal: Principal = Depends(authenticate),
    ) -> dict[str, Any]:
        tenant_id, user_id = _resolve_identity(store, principal)
        parsed_job_id = _parse_job_id(job_id)
        expected_project = _parse_project_header(request)
        if expected_project is None:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.read",
                outcome="deny",
                subject=str(parsed_job_id),
                detail={"reason": "project_header"},
            )
            raise HTTPException(status_code=400, detail=f"{PROJECT_HEADER} must be a project UUID")
        project_id = _authorized_job_project(
            store,
            principal,
            tenant_id=tenant_id,
            user_id=user_id,
            job_id=parsed_job_id,
            expected_project_id=expected_project,
        )
        if project_id is None:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.read",
                outcome="deny",
                subject=str(parsed_job_id),
            )
            raise HTTPException(status_code=404, detail="job not found")
        state = store.get_authorized(
            tenant_id=tenant_id,
            project_id=project_id,
            job_id=parsed_job_id,
            user_id=user_id,
        )
        if state is None:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.read",
                outcome="deny",
                subject=str(parsed_job_id),
            )
            raise HTTPException(status_code=404, detail="job not found")
        _audit(
            store,
            tenant_id=tenant_id,
            principal=principal,
            action="job.read",
            outcome="allow",
            subject=str(parsed_job_id),
            detail={"project_id": str(project_id)},
        )
        return state

    @app.post("/v1/jobs/{job_id}/cancel")
    def cancel_job(
        job_id: str,
        request: Request,
        principal: Principal = Depends(authenticate),
    ) -> dict[str, str]:
        tenant_id, user_id = _resolve_identity(store, principal)
        parsed_job_id = _parse_job_id(job_id)
        expected_project = _parse_project_header(request)
        if expected_project is None:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.cancel",
                outcome="deny",
                subject=str(parsed_job_id),
                detail={"reason": "project_header"},
            )
            raise HTTPException(status_code=400, detail=f"{PROJECT_HEADER} must be a project UUID")
        project_id = _authorized_job_project(
            store,
            principal,
            tenant_id=tenant_id,
            user_id=user_id,
            job_id=parsed_job_id,
            expected_project_id=expected_project,
        )
        if project_id is None:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.cancel",
                outcome="deny",
                subject=str(parsed_job_id),
            )
            raise HTTPException(status_code=404, detail="job not found")
        try:
            _require_project_scope(principal, project_id, required_role="engineer")
        except PermissionError as exc:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.cancel",
                outcome="deny",
                subject=str(parsed_job_id),
                detail={"reason": "role"},
            )
            raise HTTPException(status_code=403, detail="role authorization failed") from exc
        receipt = store.request_cancel(
            tenant_id=tenant_id,
            project_id=project_id,
            job_id=parsed_job_id,
            user_id=user_id,
        )
        if receipt is None:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.cancel",
                outcome="deny",
                subject=str(parsed_job_id),
                detail={"reason": "membership"},
            )
            raise HTTPException(status_code=403, detail="job cancellation is not authorized")
        _audit(
            store,
            tenant_id=tenant_id,
            principal=principal,
            action="job.cancel",
            outcome="allow",
            subject=str(parsed_job_id),
            detail={"project_id": str(project_id), "status": receipt["status"]},
        )
        return {"id": str(receipt["id"]), "status": str(receipt["status"])}

    @app.get("/v1/jobs/{job_id}/events")
    async def job_events(
        job_id: str,
        request: Request,
        principal: Principal = Depends(authenticate),
        last_event_id: int = 0,
        last_event_id_header: str | None = Header(default=None, alias="Last-Event-ID"),
    ) -> StreamingResponse:
        tenant_id, user_id = _resolve_identity(store, principal)
        parsed_job_id = _parse_job_id(job_id)
        expected_project = _parse_project_header(request)
        if expected_project is None:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.events",
                outcome="deny",
                subject=str(parsed_job_id),
                detail={"reason": "project_header"},
            )
            raise HTTPException(status_code=400, detail=f"{PROJECT_HEADER} must be a project UUID")
        project_id = _authorized_job_project(
            store,
            principal,
            tenant_id=tenant_id,
            user_id=user_id,
            job_id=parsed_job_id,
            expected_project_id=expected_project,
        )
        if project_id is None:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.events",
                outcome="deny",
                subject=str(parsed_job_id),
            )
            raise HTTPException(status_code=404, detail="job not found")
        if last_event_id < 0:
            raise HTTPException(status_code=400, detail="last_event_id must be non-negative")
        cursor = last_event_id
        if last_event_id_header is not None:
            if not last_event_id_header.isdigit():
                raise HTTPException(status_code=400, detail="Last-Event-ID must be a non-negative integer")
            cursor = max(cursor, int(last_event_id_header))
        state = store.get_authorized(
            tenant_id=tenant_id,
            project_id=project_id,
            job_id=parsed_job_id,
            user_id=user_id,
        )
        if state is None:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="job.events",
                outcome="deny",
                subject=str(parsed_job_id),
            )
            raise HTTPException(status_code=404, detail="job not found")
        _audit(
            store,
            tenant_id=tenant_id,
            principal=principal,
            action="job.events",
            outcome="allow",
            subject=str(parsed_job_id),
            detail={"project_id": str(project_id)},
        )

        async def stream():
            nonlocal cursor
            while True:
                if await request.is_disconnected():
                    break
                records = await asyncio.to_thread(
                    store.events_since,
                    tenant_id=tenant_id,
                    project_id=project_id,
                    job_id=parsed_job_id,
                    user_id=user_id,
                    after_sequence=cursor,
                    limit=1000,
                )
                for record in records:
                    cursor = int(record["id"])
                    encoded = json.dumps(record["data"], separators=(",", ":"), allow_nan=False)
                    yield f"id: {cursor}\nevent: {record['event']}\ndata: {encoded}\n\n"
                current = await asyncio.to_thread(
                    store.get_authorized,
                    tenant_id=tenant_id,
                    project_id=project_id,
                    job_id=parsed_job_id,
                    user_id=user_id,
                )
                if current is None:
                    break
                if current["status"] in TERMINAL_STATUSES and not records:
                    break
                if not records:
                    yield ": keep-alive\n\n"
                    await asyncio.sleep(0.5)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/v1/jobs/{job_id}/artifacts/{name}")
    def download_artifact(
        job_id: str,
        name: str,
        request: Request,
        principal: Principal = Depends(authenticate),
    ) -> Response:
        if not is_valid_artifact_name(name):
            raise HTTPException(status_code=404, detail="artifact not found")
        tenant_id, user_id = _resolve_identity(store, principal)
        parsed_job_id = _parse_job_id(job_id)
        expected_project = _parse_project_header(request)
        if expected_project is None:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="artifact.download",
                outcome="deny",
                subject=str(parsed_job_id),
                detail={"name": name, "reason": "project_header"},
            )
            raise HTTPException(status_code=400, detail=f"{PROJECT_HEADER} must be a project UUID")
        project_id = _authorized_job_project(
            store,
            principal,
            tenant_id=tenant_id,
            user_id=user_id,
            job_id=parsed_job_id,
            expected_project_id=expected_project,
        )
        if project_id is None:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="artifact.download",
                outcome="deny",
                subject=str(parsed_job_id),
                detail={"name": name, "reason": "job_access"},
            )
            raise HTTPException(status_code=404, detail="job not found")
        state = store.get_authorized(
            tenant_id=tenant_id,
            project_id=project_id,
            job_id=parsed_job_id,
            user_id=user_id,
        )
        if state is None or state["status"] != "succeeded":
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="artifact.download",
                outcome="deny",
                subject=str(parsed_job_id),
                detail={"name": name, "reason": "job_not_succeeded"},
            )
            raise HTTPException(status_code=404, detail="job artifact not available")
        try:
            metadata, data = _load_artifact_bytes(
                store=store,
                artifact_store=artifact_store,
                tenant_id=tenant_id,
                project_id=project_id,
                job_id=parsed_job_id,
                name=name,
            )
        except LookupError as exc:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="artifact.download",
                outcome="deny",
                subject=str(parsed_job_id),
                detail={"name": name, "reason": "not_found_or_expired"},
            )
            raise HTTPException(status_code=404, detail="artifact not found") from exc
        except ValueError as exc:
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="artifact.download",
                outcome="deny",
                subject=str(parsed_job_id),
                detail={"name": name, "reason": "integrity"},
            )
            raise HTTPException(status_code=409, detail="artifact bytes failed integrity verification") from exc
        sha256 = str(metadata["sha256"])
        _audit(
            store,
            tenant_id=tenant_id,
            principal=principal,
            action="artifact.download",
            outcome="allow",
            subject=str(parsed_job_id),
            detail={"name": name, "sha256": sha256},
        )
        return Response(
            content=data,
            media_type=str(metadata["media_type"]),
            headers={
                "ETag": f'"{sha256}"',
                "X-Artifact-SHA256": sha256,
                "Content-Disposition": f'attachment; filename="{name}"',
            },
        )

    if editor_bridge is not None:
        def _authorize_editor(
            request: Request,
            principal: Principal,
            *,
            action: str,
        ) -> tuple[UUID, UUID, UUID]:
            """Apply the same OIDC, project, role, and membership gates to editor routes."""
            tenant_id, user_id = _resolve_identity(store, principal)
            project_header = _parse_project_header(request)
            if project_header is None:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=str(tenant_id),
                    detail={"reason": "project_header"},
                )
                raise HTTPException(status_code=400, detail=f"{PROJECT_HEADER} must be a project UUID")
            projects = _project_ids(principal)
            if len(projects) != 1:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=str(tenant_id),
                    detail={"reason": "project_scope"},
                )
                raise HTTPException(
                    status_code=403,
                    detail="token must name exactly one project for CAD editor access",
                )
            project_id = next(iter(projects))
            if project_header != project_id:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=str(project_id),
                    detail={"reason": "project_header_mismatch"},
                )
                raise HTTPException(
                    status_code=403,
                    detail=f"{PROJECT_HEADER} does not match the token project scope",
                )
            try:
                _require_project_scope(principal, project_id, required_role="engineer")
            except PermissionError as exc:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=str(project_id),
                    detail={"reason": "role"},
                )
                raise HTTPException(status_code=403, detail="role authorization failed") from exc
            if not store.is_project_engineer(
                tenant_id=tenant_id,
                project_id=project_id,
                user_id=user_id,
            ):
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=str(project_id),
                    detail={"reason": "membership"},
                )
                raise HTTPException(
                    status_code=403,
                    detail="user is not an engineer/admin member of the project",
                )
            return tenant_id, user_id, project_id

        @app.get("/v1/cad/editor/ready")
        def cad_editor_ready(
            request: Request,
            principal: Principal = Depends(authenticate),
        ) -> dict[str, Any]:
            tenant_id, _user_id, project_id = _authorize_editor(request, principal, action="cad.editor.ready")
            result = editor_bridge.ready()
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action="cad.editor.ready",
                outcome="allow",
                subject=str(project_id),
                detail={
                    "enabled": bool(result.get("enabled")),
                    "available": bool(result.get("available")),
                },
            )
            return result

        @app.post("/v1/cad/editor/sessions", status_code=201, response_model=None)
        def cad_editor_open_session(
            payload: CadEditorSessionSubmission,
            request: Request,
            principal: Principal = Depends(authenticate),
        ) -> JSONResponse:
            action = "cad.editor.open"
            tenant_id, user_id, project_id = _authorize_editor(request, principal, action=action)
            if not editor_bridge.enabled:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=str(project_id),
                    detail={"reason": "editor_unavailable"},
                )
                raise HTTPException(status_code=503, detail=editor_bridge.unavailable_reason)
            parsed_job_id = _parse_job_id(payload.jobId)
            if not is_valid_artifact_name(payload.artifactName):
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=str(parsed_job_id),
                    detail={"reason": "invalid_artifact_name"},
                )
                raise HTTPException(status_code=400, detail="artifactName is invalid")
            state = store.get_authorized(
                tenant_id=tenant_id,
                project_id=project_id,
                job_id=parsed_job_id,
                user_id=user_id,
            )
            if state is None:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=str(parsed_job_id),
                    detail={"reason": "job_access"},
                )
                raise HTTPException(status_code=404, detail="job not found")
            if state["status"] != "succeeded":
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=str(parsed_job_id),
                    detail={"reason": "job_not_succeeded"},
                )
                raise HTTPException(status_code=404, detail="job artifact not available")
            try:
                metadata, data = _load_artifact_bytes(
                    store=store,
                    artifact_store=artifact_store,
                    tenant_id=tenant_id,
                    project_id=project_id,
                    job_id=parsed_job_id,
                    name=payload.artifactName,
                )
            except LookupError as exc:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=str(parsed_job_id),
                    detail={"reason": "not_found_or_expired"},
                )
                raise HTTPException(status_code=404, detail="artifact not found") from exc
            except ValueError as exc:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=str(parsed_job_id),
                    detail={"reason": "integrity"},
                )
                raise HTTPException(status_code=409, detail="artifact bytes failed integrity verification") from exc
            try:
                result = editor_bridge.open_session(
                    tenant_id=tenant_id,
                    project_id=project_id,
                    user_id=user_id,
                    job_id=parsed_job_id,
                    artifact_name=payload.artifactName,
                    data=data,
                    artifact_sha256=str(metadata["sha256"]),
                )
            except CadEditorValidationError as exc:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=str(parsed_job_id),
                    detail={"reason": "invalid_artifact"},
                )
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            except CadEditorUpstreamError as exc:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=str(parsed_job_id),
                    detail={"reason": "upstream"},
                )
                raise HTTPException(status_code=502, detail="CAD editor sidecar request failed") from exc
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action=action,
                outcome="allow",
                subject=str(result["sessionId"]),
                detail={"job_id": str(parsed_job_id), "artifact": payload.artifactName},
            )
            return JSONResponse(status_code=201, content=result)

        @app.get("/v1/cad/editor/sessions/{session_id}")
        def cad_editor_session_state(
            session_id: str,
            request: Request,
            principal: Principal = Depends(authenticate),
        ) -> dict[str, Any]:
            action = "cad.editor.read"
            tenant_id, user_id, project_id = _authorize_editor(request, principal, action=action)
            if not editor_bridge.enabled:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=str(project_id),
                    detail={"reason": "editor_unavailable"},
                )
                raise HTTPException(status_code=503, detail=editor_bridge.unavailable_reason)
            try:
                result = editor_bridge.get_session_state(
                    tenant_id=tenant_id,
                    project_id=project_id,
                    user_id=user_id,
                    session_id=session_id,
                )
            except CadEditorNotFoundError as exc:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=session_id[:64],
                    detail={"reason": "session_not_found"},
                )
                raise HTTPException(status_code=404, detail="editor session not found") from exc
            except CadEditorUpstreamError as exc:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=session_id[:64],
                    detail={"reason": "upstream"},
                )
                raise HTTPException(status_code=502, detail="CAD editor sidecar request failed") from exc
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action=action,
                outcome="allow",
                subject=session_id,
                detail={"job_id": result["jobId"]},
            )
            return result

        @app.post("/v1/cad/editor/sessions/{session_id}/edits")
        def cad_editor_apply_edit(
            session_id: str,
            payload: CadEditorEditSubmission,
            request: Request,
            principal: Principal = Depends(authenticate),
        ) -> dict[str, Any]:
            action = "cad.editor.edit"
            tenant_id, user_id, project_id = _authorize_editor(request, principal, action=action)
            if not editor_bridge.enabled:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=str(project_id),
                    detail={"reason": "editor_unavailable"},
                )
                raise HTTPException(status_code=503, detail=editor_bridge.unavailable_reason)
            edit = payload.model_dump(exclude_unset=True)
            try:
                result = editor_bridge.apply_edit(
                    tenant_id=tenant_id,
                    project_id=project_id,
                    user_id=user_id,
                    session_id=session_id,
                    edit=edit,
                )
            except CadEditorValidationError as exc:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=session_id[:64],
                    detail={"reason": "invalid_edit"},
                )
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            except CadEditorNotFoundError as exc:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=session_id[:64],
                    detail={"reason": "session_not_found"},
                )
                raise HTTPException(status_code=404, detail="editor session not found") from exc
            except CadEditorUpstreamError as exc:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=session_id[:64],
                    detail={"reason": "upstream"},
                )
                raise HTTPException(status_code=502, detail="CAD editor sidecar request failed") from exc
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action=action,
                outcome="allow",
                subject=session_id,
                detail={"op": payload.op},
            )
            return result

        @app.post("/v1/cad/editor/sessions/{session_id}/export", status_code=201, response_model=None)
        def cad_editor_export(
            session_id: str,
            payload: CadEditorExportSubmission,
            request: Request,
            principal: Principal = Depends(authenticate),
        ) -> JSONResponse:
            action = "cad.editor.export"
            tenant_id, user_id, project_id = _authorize_editor(request, principal, action=action)
            if not editor_bridge.enabled:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=str(project_id),
                    detail={"reason": "editor_unavailable"},
                )
                raise HTTPException(status_code=503, detail=editor_bridge.unavailable_reason)
            try:
                result = editor_bridge.export_session(
                    tenant_id=tenant_id,
                    project_id=project_id,
                    user_id=user_id,
                    session_id=session_id,
                    format=payload.format,
                )
            except CadEditorValidationError as exc:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=session_id[:64],
                    detail={"reason": "invalid_format"},
                )
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            except CadEditorNotFoundError as exc:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=session_id[:64],
                    detail={"reason": "session_not_found"},
                )
                raise HTTPException(status_code=404, detail="editor session not found") from exc
            except CadEditorUpstreamError as exc:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=session_id[:64],
                    detail={"reason": "upstream"},
                )
                raise HTTPException(status_code=502, detail="CAD editor sidecar request failed") from exc
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action=action,
                outcome="allow",
                subject=session_id,
                detail={
                    "format": result["format"],
                    "sha256": result["sha256"],
                    "changed": result["changed"],
                },
            )
            return JSONResponse(status_code=201, content=result)

        @app.delete("/v1/cad/editor/sessions/{session_id}")
        def cad_editor_close_session(
            session_id: str,
            request: Request,
            principal: Principal = Depends(authenticate),
        ) -> dict[str, Any]:
            action = "cad.editor.close"
            tenant_id, user_id, project_id = _authorize_editor(request, principal, action=action)
            if not editor_bridge.enabled:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=str(project_id),
                    detail={"reason": "editor_unavailable"},
                )
                raise HTTPException(status_code=503, detail=editor_bridge.unavailable_reason)
            try:
                result = editor_bridge.close_session(
                    tenant_id=tenant_id,
                    project_id=project_id,
                    user_id=user_id,
                    session_id=session_id,
                )
            except CadEditorNotFoundError as exc:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=session_id[:64],
                    detail={"reason": "session_not_found"},
                )
                raise HTTPException(status_code=404, detail="editor session not found") from exc
            except CadEditorUpstreamError as exc:
                _audit(
                    store,
                    tenant_id=tenant_id,
                    principal=principal,
                    action=action,
                    outcome="deny",
                    subject=session_id[:64],
                    detail={"reason": "upstream"},
                )
                raise HTTPException(status_code=502, detail="CAD editor sidecar request failed") from exc
            _audit(
                store,
                tenant_id=tenant_id,
                principal=principal,
                action=action,
                outcome="allow",
                subject=session_id,
            )
            return result

    return app
