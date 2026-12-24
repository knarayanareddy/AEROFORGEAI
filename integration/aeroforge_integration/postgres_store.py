"""PostgreSQL repository for the durable job boundary.

The local FastAPI harness intentionally keeps its SQLite store. This adapter is
the production-facing foundation and is only instantiated with an explicit
PostgreSQL DSN. It scopes every read/write by tenant and project membership and
uses the migration's SKIP LOCKED claim function for workers.

`job_state` and `event_record` map PostgreSQL rows to the v1 job contract used
by `openapi/aeroforge-v1.yaml` and `src/lib/jobContract.ts`.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Callable
from uuid import UUID, uuid4

from .artifact_contract import is_valid_artifact_name, is_valid_media_type
from .engines import is_valid_engine_id

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover - local installs may omit the durable extra
    psycopg = None
    dict_row = None

CONTRACT_EVENTS = frozenset({"queued", "running", "succeeded", "failed", "cancelled", "artifacts"})
JOB_STATUSES = frozenset({"queued", "running", "succeeded", "failed", "cancelled"})
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class DurableJobReceipt:
    id: UUID
    status: str
    events_url: str
    replayed: bool = False


class JobCapacityExceeded(RuntimeError):
    """Raised when a tenant already has the allowed number of active jobs."""


class IdempotencyConflict(ValueError):
    """Raised when an idempotency key is reused for different request bytes."""


def _epoch(value: Any) -> float:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("contract timestamp must be a datetime or a number")
    return float(value)


def job_state(row: dict[str, Any]) -> dict[str, Any]:
    """Map a `jobs` row to the v1 Job schema."""
    if not isinstance(row, dict):
        raise ValueError("job row must be a mapping")
    status = row.get("status")
    if status not in JOB_STATUSES:
        raise ValueError("job row has an unsupported status")
    job_id = row.get("id")
    if job_id is None or str(job_id) == "":
        raise ValueError("job row has no id")
    engine = row.get("engine")
    if not is_valid_engine_id(engine):
        raise ValueError("job row has no valid engine id")
    request = row.get("request_json", row.get("request"))
    if isinstance(request, str):
        request = json.loads(request)
    if not isinstance(request, dict):
        raise ValueError("job request must be a JSON object")
    created_at = row.get("created_at") if row.get("created_at") is not None else row.get("created")
    updated_at = row.get("updated_at")
    if updated_at is None:
        updated_at = next(
            (row[key] for key in ("finished_at", "heartbeat_at", "started_at") if row.get(key) is not None),
            created_at,
        )
    error = row.get("error_detail") or row.get("error_code") or row.get("error") or None
    return {
        "id": str(job_id),
        "status": status,
        "engine": engine,
        "request": request,
        "created": _epoch(created_at),
        "updated": _epoch(updated_at),
        "error": error,
    }


def event_record(row: dict[str, Any]) -> dict[str, Any]:
    """Map a `job_events` row to the SSE event shape used by the browser client."""
    if not isinstance(row, dict):
        raise ValueError("event row must be a mapping")
    event = row.get("event")
    if event not in CONTRACT_EVENTS:
        raise ValueError(f"event {event!r} is not part of the v1 job contract")
    payload = row.get("payload", row.get("data", {}))
    if isinstance(payload, str):
        payload = json.loads(payload)
    if not isinstance(payload, dict):
        raise ValueError("event payload must be a JSON object")
    sequence = row.get("sequence", row.get("id"))
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
        raise ValueError("event sequence must be a non-negative integer")
    created_at = row.get("created_at") if row.get("created_at") is not None else row.get("created")
    return {"id": sequence, "event": event, "data": payload, "created": _epoch(created_at)}


def _next_sequence(cur: Any, job_id: UUID) -> int:
    cur.execute("SELECT COALESCE(MAX(sequence),0)+1 AS next FROM job_events WHERE job_id=%s", (job_id,))
    row = cur.fetchone()
    value = row["next"] if isinstance(row, dict) else row[0]
    return int(value)


class PostgresJobStore:
    def __init__(self, dsn: str, *, connect: Callable[..., Any] | None = None):
        if not dsn.startswith(("postgres://", "postgresql://")):
            raise ValueError("PostgresJobStore requires a PostgreSQL DSN")
        if psycopg is None and connect is None:
            raise RuntimeError("install the integration durable extra: psycopg[binary]")
        self.dsn = dsn
        self._connect = connect or psycopg.connect  # type: ignore[union-attr]

    def connection(self):
        kwargs: dict[str, Any] = {"connect_timeout": 10}
        if dict_row is not None:
            kwargs["row_factory"] = dict_row
        return self._connect(self.dsn, **kwargs)

    def migrate(self, migration_file: Path) -> None:
        sql = migration_file.read_text(encoding="utf-8")
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql)

    def submit(
        self,
        *,
        tenant_id: UUID,
        project_id: UUID,
        user_id: UUID,
        engine: str,
        request: dict[str, Any],
        idempotency_key: str,
        request_sha256: str,
        max_active_jobs: int | None = None,
    ) -> DurableJobReceipt:
        if not _SHA256_HEX.fullmatch(idempotency_key) or not _SHA256_HEX.fullmatch(request_sha256):
            raise ValueError("idempotency and request hashes must be lowercase SHA-256 hex")
        if not is_valid_engine_id(engine):
            raise ValueError("durable engine id is invalid")
        if not isinstance(request, dict):
            raise ValueError("job request must be a JSON object")
        if max_active_jobs is not None and (
            isinstance(max_active_jobs, bool) or not isinstance(max_active_jobs, int) or max_active_jobs < 1
        ):
            raise ValueError("max_active_jobs must be a positive integer")
        encoded_request = json.dumps(request, allow_nan=False, separators=(",", ":"))
        if len(encoded_request.encode("utf-8")) > 1_048_576:
            raise ValueError("job request exceeds 1 MiB")
        job_id = uuid4()
        with self.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    # Serialize only requests sharing the same tenant/key so a
                    # concurrent retry replays the first receipt instead of
                    # creating a second job or surfacing a unique-key error.
                    cur.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                        (f"{tenant_id}:{idempotency_key}",),
                    )
                    cur.execute(
                        "SELECT request_sha256, response_json FROM idempotency_keys WHERE tenant_id=%s AND key_sha256=%s FOR UPDATE",
                        (tenant_id, idempotency_key),
                    )
                    existing = cur.fetchone()
                    if existing is not None:
                        stored_hash = existing["request_sha256"] if isinstance(existing, dict) else existing[0]
                        if stored_hash != request_sha256:
                            raise IdempotencyConflict("idempotency key was reused for different request bytes")
                        response = existing["response_json"] if isinstance(existing, dict) else existing[1]
                        if isinstance(response, str):
                            response = json.loads(response)
                        return DurableJobReceipt(
                            UUID(str(response["id"])), response["status"], response["events_url"], replayed=True
                        )
                    cur.execute(
                        """
                        SELECT 1
                        FROM project_members pm
                        JOIN projects p ON p.id=pm.project_id AND p.tenant_id=pm.tenant_id
                        JOIN users u ON u.id=pm.user_id AND u.tenant_id=pm.tenant_id
                        WHERE pm.tenant_id=%s AND pm.project_id=%s AND pm.user_id=%s AND pm.role IN ('engineer', 'admin')
                        """,
                        (tenant_id, project_id, user_id),
                    )
                    if cur.fetchone() is None:
                        raise PermissionError("user is not an engineer/admin member of the project")
                    if max_active_jobs is not None:
                        # Lock the tenant row so concurrent submissions for the
                        # same tenant cannot both pass the quota check.
                        cur.execute("SELECT id FROM tenants WHERE id=%s FOR UPDATE", (tenant_id,))
                        if cur.fetchone() is None:
                            raise PermissionError("tenant does not exist")
                        cur.execute(
                            "SELECT count(*) AS active FROM jobs WHERE tenant_id=%s AND status IN ('queued','running')",
                            (tenant_id,),
                        )
                        row = cur.fetchone()
                        active = int(row["active"] if isinstance(row, dict) else row[0])
                        if active >= max_active_jobs:
                            raise JobCapacityExceeded("tenant active job limit reached")
                    cur.execute(
                        "INSERT INTO jobs(id, tenant_id, project_id, submitted_by, engine, request_json, status) VALUES (%s,%s,%s,%s,%s,%s::jsonb,'queued')",
                        (job_id, tenant_id, project_id, user_id, engine, encoded_request),
                    )
                    cur.execute(
                        "INSERT INTO job_events(job_id, sequence, event, payload) VALUES (%s,1,'queued','{}'::jsonb)",
                        (job_id,),
                    )
                    receipt = {"id": str(job_id), "status": "queued", "events_url": f"/v1/jobs/{job_id}/events"}
                    cur.execute(
                        "INSERT INTO idempotency_keys(tenant_id,key_sha256,request_sha256,job_id,response_json) VALUES (%s,%s,%s,%s,%s::jsonb)",
                        (tenant_id, idempotency_key, request_sha256, job_id, json.dumps(receipt)),
                    )
        return DurableJobReceipt(job_id, "queued", receipt["events_url"])

    def _authorized_state(self, cur: Any, query: str, params: tuple[Any, ...]) -> dict[str, Any] | None:
        cur.execute(query, params)
        row = cur.fetchone()
        if row is None:
            return None
        return job_state(dict(row))

    def get_authorized(
        self,
        *,
        tenant_id: UUID,
        project_id: UUID,
        job_id: UUID,
        user_id: UUID,
    ) -> dict[str, Any] | None:
        with self.connection() as conn, conn.cursor() as cur:
            return self._authorized_state(
                cur,
                """
                SELECT j.id, j.status, j.engine, j.request_json, j.created_at, j.updated_at,
                       j.error_code, j.error_detail
                FROM jobs j
                JOIN project_members pm ON pm.tenant_id=j.tenant_id AND pm.project_id=j.project_id AND pm.user_id=%s
                WHERE j.id=%s AND j.tenant_id=%s AND j.project_id=%s
                """,
                (user_id, job_id, tenant_id, project_id),
            )

    def is_project_engineer(self, *, tenant_id: UUID, project_id: UUID, user_id: UUID) -> bool:
        """Return true only for an engineer/admin member of the tenant project."""
        if not all(isinstance(value, UUID) for value in (tenant_id, project_id, user_id)):
            return False
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT 1
                FROM project_members pm
                JOIN projects p ON p.id=pm.project_id AND p.tenant_id=pm.tenant_id
                JOIN users u ON u.id=pm.user_id AND u.tenant_id=pm.tenant_id
                WHERE pm.tenant_id=%s AND pm.project_id=%s AND pm.user_id=%s AND pm.role IN ('engineer', 'admin')
                """,
                (tenant_id, project_id, user_id),
            )
            return cur.fetchone() is not None

    def get_authorized_job(
        self,
        *,
        tenant_id: UUID,
        job_id: UUID,
        user_id: UUID,
    ) -> dict[str, Any] | None:
        """Authorize a job by tenant membership on the job's own project."""
        with self.connection() as conn, conn.cursor() as cur:
            return self._authorized_state(
                cur,
                """
                SELECT j.id, j.status, j.engine, j.request_json, j.created_at, j.updated_at,
                       j.error_code, j.error_detail
                FROM jobs j
                JOIN project_members pm ON pm.tenant_id=j.tenant_id AND pm.project_id=j.project_id AND pm.user_id=%s
                WHERE j.id=%s AND j.tenant_id=%s
                """,
                (user_id, job_id, tenant_id),
            )

    def resolve_principal(
        self,
        *,
        tenant_external_subject: str,
        subject: str,
    ) -> dict[str, UUID] | None:
        """Map an OIDC tenant/subject pair to durable tenant and user UUIDs."""
        if not isinstance(tenant_external_subject, str) or not tenant_external_subject:
            raise ValueError("tenant external subject is required")
        if not isinstance(subject, str) or not subject:
            raise ValueError("user subject is required")
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT t.id AS tenant_id, u.id AS user_id
                FROM tenants t
                JOIN users u ON u.tenant_id=t.id
                WHERE t.external_subject=%s AND u.subject=%s
                """,
                (tenant_external_subject, subject),
            )
            row = cur.fetchone()
            if row is None:
                return None
            data = dict(row)
            return {
                "tenant_id": data["tenant_id"] if isinstance(data["tenant_id"], UUID) else UUID(str(data["tenant_id"])),
                "user_id": data["user_id"] if isinstance(data["user_id"], UUID) else UUID(str(data["user_id"])),
            }

    def job_project_id(
        self,
        *,
        tenant_id: UUID,
        job_id: UUID,
        user_id: UUID,
    ) -> UUID | None:
        """Return the job's project when the tenant member may read the job."""
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT j.project_id
                FROM jobs j
                JOIN project_members pm ON pm.tenant_id=j.tenant_id AND pm.project_id=j.project_id AND pm.user_id=%s
                WHERE j.id=%s AND j.tenant_id=%s
                """,
                (user_id, job_id, tenant_id),
            )
            row = cur.fetchone()
            if row is None:
                return None
            value = row["project_id"] if isinstance(row, dict) else row[0]
            return value if isinstance(value, UUID) else UUID(str(value))

    def events_since(
        self,
        *,
        tenant_id: UUID,
        project_id: UUID,
        job_id: UUID,
        user_id: UUID,
        after_sequence: int = 0,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        if after_sequence < 0 or not 1 <= limit <= 10_000:
            raise ValueError("after_sequence must be non-negative and limit must be 1..10000")
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT e.sequence, e.event, e.payload, e.created_at
                FROM job_events e
                JOIN jobs j ON j.id=e.job_id AND j.tenant_id=%s AND j.project_id=%s
                JOIN project_members pm ON pm.tenant_id=j.tenant_id AND pm.project_id=j.project_id AND pm.user_id=%s
                WHERE e.job_id=%s AND e.sequence>%s
                ORDER BY e.sequence
                LIMIT %s
                """,
                (tenant_id, project_id, user_id, job_id, after_sequence, limit),
            )
            return [event_record(dict(row)) for row in cur.fetchall()]

    def request_cancel(
        self,
        *,
        tenant_id: UUID,
        project_id: UUID,
        job_id: UUID,
        user_id: UUID,
    ) -> dict[str, Any] | None:
        """Request cancellation without allowing a caller to cancel another tenant's job."""
        with self.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT j.status, j.cancel_requested
                        FROM jobs j
                        JOIN project_members pm ON pm.tenant_id=j.tenant_id AND pm.project_id=j.project_id AND pm.user_id=%s
                        WHERE j.id=%s AND j.tenant_id=%s AND j.project_id=%s
                          AND pm.role IN ('engineer', 'admin')
                        FOR UPDATE
                        """,
                        (user_id, job_id, tenant_id, project_id),
                    )
                    row = cur.fetchone()
                    if row is None:
                        return None
                    current = row["status"] if isinstance(row, dict) else row[0]
                    cancel_requested = row["cancel_requested"] if isinstance(row, dict) else row[1]
                    if current in TERMINAL_STATUSES:
                        return {"id": str(job_id), "status": current}
                    if cancel_requested:
                        return {"id": str(job_id), "status": "cancelling"}
                    next_status = "cancelled" if current == "queued" else current
                    cur.execute(
                        """
                        UPDATE jobs
                        SET cancel_requested=true,
                            status=%s,
                            updated_at=now(),
                            finished_at=CASE WHEN %s='cancelled' THEN now() ELSE finished_at END
                        WHERE id=%s AND tenant_id=%s AND project_id=%s
                        RETURNING status
                        """,
                        (next_status, next_status, job_id, tenant_id, project_id),
                    )
                    if next_status == "cancelled":
                        sequence = _next_sequence(cur, job_id)
                        cur.execute(
                            "INSERT INTO job_events(job_id,sequence,event,payload) VALUES (%s,%s,'cancelled',%s::jsonb)",
                            (job_id, sequence, json.dumps({"status": "cancelled"})),
                        )
                        return {"id": str(job_id), "status": "cancelled"}
                    return {"id": str(job_id), "status": "cancelling"}

    def claim_next(self, worker_id: str) -> dict[str, Any] | None:
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM claim_next_job(%s)", (worker_id,))
            row = cur.fetchone()
            return dict(row) if row is not None else None

    def heartbeat(self, job_id: UUID, worker_id: str) -> bool:
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE jobs SET heartbeat_at=now(), updated_at=now() WHERE id=%s AND worker_id=%s AND status='running' AND cancel_requested=false",
                (job_id, worker_id),
            )
            return cur.rowcount == 1

    def is_cancel_requested(self, job_id: UUID, worker_id: str) -> bool:
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT cancel_requested FROM jobs WHERE id=%s AND worker_id=%s AND status='running'",
                (job_id, worker_id),
            )
            row = cur.fetchone()
            if row is None:
                return False
            return bool(row["cancel_requested"] if isinstance(row, dict) else row[0])

    def append_event(self, job_id: UUID, event: str, payload: dict[str, Any]) -> int:
        if event not in CONTRACT_EVENTS:
            raise ValueError(f"event {event!r} is not part of the v1 job contract")
        if not isinstance(payload, dict):
            raise ValueError("event payload must be a JSON object")
        encoded_payload = json.dumps(payload, separators=(",", ":"), allow_nan=False)
        if len(encoded_payload.encode("utf-8")) > 1_048_576:
            raise ValueError("event payload exceeds 1 MiB")
        with self.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("SELECT id FROM jobs WHERE id=%s FOR UPDATE", (job_id,))
                    if cur.fetchone() is None:
                        raise KeyError(str(job_id))
                    sequence = _next_sequence(cur, job_id)
                    cur.execute(
                        "INSERT INTO job_events(job_id,sequence,event,payload) VALUES (%s,%s,%s,%s::jsonb)",
                        (job_id, sequence, event, encoded_payload),
                    )
                    cur.execute("UPDATE jobs SET updated_at=now() WHERE id=%s", (job_id,))
                    return sequence

    def transition(self, job_id: UUID, worker_id: str, status: str, *, error_code: str | None = None, error_detail: str | None = None) -> bool:
        if status not in {"running", "succeeded", "failed", "cancelled"}:
            raise ValueError(f"unsupported job transition {status}")
        if error_code is not None and (not error_code or len(error_code) > 128):
            raise ValueError("error_code must be 1..128 characters")
        if error_detail is not None and len(error_detail) > 4096:
            raise ValueError("error_detail must not exceed 4096 characters")
        with self.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE jobs SET status=%s, error_code=%s, error_detail=%s,
                          finished_at=CASE WHEN %s IN ('succeeded','failed','cancelled') THEN now() ELSE finished_at END,
                          heartbeat_at=now(), updated_at=now()
                        WHERE id=%s AND worker_id=%s AND status IN ('queued','running')
                          AND (NOT cancel_requested OR %s <> 'succeeded')
                        RETURNING id
                        """,
                        (status, error_code, error_detail, status, job_id, worker_id, status),
                    )
                    updated = cur.fetchone()
                    if updated is None:
                        return False
                    sequence = _next_sequence(cur, job_id)
                    cur.execute(
                        "INSERT INTO job_events(job_id,sequence,event,payload) VALUES (%s,%s,%s,%s::jsonb)",
                        (job_id, sequence, status, json.dumps({"status": status, "error_code": error_code})),
                    )
                    return True

    def count_active_jobs(self, tenant_id: UUID) -> int:
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) AS active FROM jobs WHERE tenant_id=%s AND status IN ('queued','running')",
                (tenant_id,),
            )
            row = cur.fetchone()
            value = row["active"] if isinstance(row, dict) else row[0]
            return int(value)

    def recover_stale(self, heartbeat_before: datetime) -> list[dict[str, Any]]:
        with self.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("SELECT * FROM fail_stale_running_jobs(%s)", (heartbeat_before,))
                    return [job_state(dict(row)) for row in cur.fetchall()]

    def register_artifact(
        self,
        *,
        tenant_id: UUID,
        project_id: UUID,
        job_id: UUID,
        name: str,
        object_key: str,
        sha256: str,
        bytes: int,
        media_type: str,
        manifest_json: dict[str, Any] | None = None,
        expires_at: datetime | None = None,
    ) -> dict[str, Any]:
        if not is_valid_artifact_name(name):
            raise ValueError("artifact name is invalid")
        if not isinstance(sha256, str) or not _SHA256_HEX.fullmatch(sha256):
            raise ValueError("artifact digest must be lowercase SHA-256 hex")
        if isinstance(bytes, bool) or not isinstance(bytes, int) or bytes < 0:
            raise ValueError("artifact size must be a non-negative integer")
        if not isinstance(object_key, str) or not object_key:
            raise ValueError("artifact object key is required")
        if not is_valid_media_type(media_type):
            raise ValueError("artifact media type is invalid")
        manifest = {} if manifest_json is None else manifest_json
        if not isinstance(manifest, dict):
            raise ValueError("artifact manifest must be a JSON object")
        encoded_manifest = json.dumps(manifest, separators=(",", ":"), allow_nan=False)
        artifact_id = uuid4()
        with self.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO artifacts(id, tenant_id, project_id, job_id, name, object_key, sha256, bytes, media_type, manifest_json, expires_at)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)
                        RETURNING id, name, object_key, sha256, bytes, media_type
                        """,
                        (artifact_id, tenant_id, project_id, job_id, name, object_key, sha256, bytes, media_type, encoded_manifest, expires_at),
                    )
                    row = cur.fetchone()
                    result = dict(row)
                    result["id"] = str(result["id"])
                    return result

    def get_artifact(
        self,
        *,
        tenant_id: UUID,
        project_id: UUID,
        job_id: UUID,
        name: str,
    ) -> dict[str, Any] | None:
        if not is_valid_artifact_name(name):
            return None
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT a.id, a.name, a.object_key, a.sha256, a.bytes, a.media_type,
                       a.manifest_json, a.created_at, a.expires_at
                FROM artifacts a
                JOIN jobs j ON j.id=a.job_id AND j.tenant_id=a.tenant_id AND j.project_id=a.project_id
                WHERE a.tenant_id=%s AND a.project_id=%s AND a.job_id=%s AND a.name=%s
                """,
                (tenant_id, project_id, job_id, name),
            )
            row = cur.fetchone()
            if row is None:
                return None
            result = dict(row)
            result["id"] = str(result["id"])
            return result

    def write_audit_event(
        self,
        *,
        tenant_id: UUID,
        actor_subject: str,
        action: str,
        outcome: str,
        subject: str,
        detail: dict[str, Any] | None = None,
    ) -> int:
        if outcome not in {"allow", "deny"}:
            raise ValueError("audit outcome must be allow or deny")
        if not isinstance(actor_subject, str) or not actor_subject:
            raise ValueError("audit actor is required")
        if not isinstance(action, str) or not action:
            raise ValueError("audit action is required")
        if not isinstance(subject, str) or not subject:
            raise ValueError("audit subject is required")
        if detail is not None and not isinstance(detail, dict):
            raise ValueError("audit detail must be a JSON object")
        encoded_detail = json.dumps({} if detail is None else detail, separators=(",", ":"), allow_nan=False)
        with self.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO audit_events(tenant_id, actor_subject, action, outcome, subject, detail) VALUES (%s,%s,%s,%s,%s,%s::jsonb) RETURNING sequence",
                        (tenant_id, actor_subject, action, outcome, subject, encoded_detail),
                    )
                    row = cur.fetchone()
                    value = row["sequence"] if isinstance(row, dict) else row[0]
                    return int(value)
