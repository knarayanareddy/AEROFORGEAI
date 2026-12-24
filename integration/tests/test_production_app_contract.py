"""Local contract tests for the authenticated durable API and worker flow.

Most tests run without PostgreSQL, S3, Kubernetes, or a real OIDC provider.
They use an in-memory PostgresJobStore subclass, a temporary JWKS file, a
local content-addressed artifact store, and a fake solver executor. They verify
the production_app enable gate, OIDC authentication, su2-wedge job submission,
worker claim/execution/artifact publication, authorized reads, and fail-closed
behavior. When ``AEROFORGE_TEST_POSTGRES_DSN`` is set, an additional contract
test runs the same production_app flow with a real PostgresJobStore and worker.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock
from uuid import UUID, uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from aeroforge_integration.artifact_contract import MANIFEST_SCHEMA
from aeroforge_integration.config import Settings
from aeroforge_integration.object_store import LocalContentAddressedStore
from aeroforge_integration.oidc import OidcAuthenticator
from aeroforge_integration.postgres_store import (
    DurableJobReceipt,
    IdempotencyConflict,
    JobCapacityExceeded,
    PostgresJobStore,
    job_state,
)
from aeroforge_integration.production_app import (
    FAIL_CLOSED_FINDING,
    create_production_app,
)
from aeroforge_integration.production_api import PROJECT_HEADER
from aeroforge_integration.worker import (
    DurableWorker,
    ExecutionOutcome,
    WorkerConfig,
)

ISSUER = "https://issuer.example.test"
AUDIENCE = "aeroforge"
IMAGE = "registry.test/aeroforge/runner@sha256:" + "a" * 64
WEDGE_REQUEST = {
    "kind": "wedge",
    "mach": 5.5,
    "theta_deg": 10.0,
    "target_mesh_size_m": 0.04,
}
PAYLOAD = {"engine": "su2-wedge", "request": WEDGE_REQUEST}
DSN = os.getenv("AEROFORGE_TEST_POSTGRES_DSN", "")
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


class _ReadyCursor:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, *_args, **_kwargs):
        return None

    def fetchone(self):
        return {"?column?": 1}


class _ReadyConnection:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return _ReadyCursor()


class LocalDurableStore(PostgresJobStore):
    """Small in-memory contract stand-in for PostgresJobStore."""

    def __init__(self):
        super().__init__("postgresql://local-contract/aeroforge", connect=lambda *_args, **_kwargs: None)
        self.tenants: dict[str, UUID] = {}
        self.users: dict[tuple[str, str], UUID] = {}
        self.projects: dict[UUID, dict[str, object]] = {}
        self.members: dict[tuple[UUID, UUID, UUID], str] = {}
        self.jobs: dict[UUID, dict[str, object]] = {}
        self.events: dict[UUID, list[dict[str, object]]] = {}
        self.artifacts: dict[tuple[UUID, UUID, UUID, str], dict[str, object]] = {}
        self.idempotency: dict[tuple[UUID, str], tuple[str, dict[str, str]]] = {}
        self.audits: list[dict[str, object]] = []

    def connection(self):
        return _ReadyConnection()

    def add_tenant(self, external_subject: str) -> UUID:
        tenant_id = uuid4()
        self.tenants[external_subject] = tenant_id
        return tenant_id

    def add_user(self, tenant_external: str, subject: str) -> UUID:
        user_id = uuid4()
        self.users[(tenant_external, subject)] = user_id
        return user_id

    def add_project(self, tenant_id: UUID, name: str = "project") -> UUID:
        project_id = uuid4()
        self.projects[project_id] = {"tenant_id": tenant_id, "name": name}
        return project_id

    def add_member(self, tenant_id: UUID, project_id: UUID, user_id: UUID, role: str) -> None:
        self.members[(tenant_id, project_id, user_id)] = role

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    def _append_event(self, job_id: UUID, event: str, payload: dict[str, object]) -> int:
        records = self.events.setdefault(job_id, [])
        sequence = len(records) + 1
        records.append(
            {
                "id": sequence,
                "event": event,
                "data": dict(payload),
                "created": self._now().timestamp(),
            }
        )
        return sequence

    def resolve_principal(self, *, tenant_external_subject: str, subject: str):
        tenant_id = self.tenants.get(tenant_external_subject)
        user_id = self.users.get((tenant_external_subject, subject))
        if tenant_id is None or user_id is None:
            return None
        return {"tenant_id": tenant_id, "user_id": user_id}

    def submit(
        self,
        *,
        tenant_id: UUID,
        project_id: UUID,
        user_id: UUID,
        engine: str,
        request: dict[str, object],
        idempotency_key: str,
        request_sha256: str,
        max_active_jobs: int | None = None,
    ) -> DurableJobReceipt:
        existing = self.idempotency.get((tenant_id, idempotency_key))
        if existing is not None:
            stored_hash, receipt = existing
            if stored_hash != request_sha256:
                raise IdempotencyConflict("idempotency key was reused for different request bytes")
            return DurableJobReceipt(
                UUID(receipt["id"]),
                receipt["status"],
                receipt["events_url"],
                replayed=True,
            )
        if self.members.get((tenant_id, project_id, user_id)) not in {"engineer", "admin"}:
            raise PermissionError("user is not an engineer/admin member of the project")
        if max_active_jobs is not None:
            active = sum(
                1
                for job in self.jobs.values()
                if job["tenant_id"] == tenant_id and job["status"] in {"queued", "running"}
            )
            if active >= max_active_jobs:
                raise JobCapacityExceeded("tenant active job limit reached")
        job_id = uuid4()
        now = self._now()
        self.jobs[job_id] = {
            "id": job_id,
            "tenant_id": tenant_id,
            "project_id": project_id,
            "submitted_by": user_id,
            "engine": engine,
            "request_json": json.dumps(request, separators=(",", ":")),
            "status": "queued",
            "attempt": 0,
            "worker_id": None,
            "cancel_requested": False,
            "created_at": now,
            "updated_at": now,
            "error_code": None,
            "error_detail": None,
        }
        self._append_event(job_id, "queued", {})
        receipt = {"id": str(job_id), "status": "queued", "events_url": f"/v1/jobs/{job_id}/events"}
        self.idempotency[(tenant_id, idempotency_key)] = (request_sha256, receipt)
        return DurableJobReceipt(job_id, "queued", receipt["events_url"])

    def job_project_id(self, *, tenant_id: UUID, job_id: UUID, user_id: UUID) -> UUID | None:
        job = self.jobs.get(job_id)
        if job is None or job["tenant_id"] != tenant_id:
            return None
        project_id = job["project_id"]
        assert isinstance(project_id, UUID)
        if (tenant_id, project_id, user_id) not in self.members:
            return None
        return project_id

    def get_authorized(self, *, tenant_id: UUID, project_id: UUID, job_id: UUID, user_id: UUID):
        job = self.jobs.get(job_id)
        if job is None or job["tenant_id"] != tenant_id or job["project_id"] != project_id:
            return None
        if (tenant_id, project_id, user_id) not in self.members:
            return None
        return job_state(dict(job))

    def events_since(
        self,
        *,
        tenant_id: UUID,
        project_id: UUID,
        job_id: UUID,
        user_id: UUID,
        after_sequence: int = 0,
        limit: int = 1000,
    ):
        if self.get_authorized(
            tenant_id=tenant_id,
            project_id=project_id,
            job_id=job_id,
            user_id=user_id,
        ) is None:
            return []
        records = self.events.get(job_id, [])
        return [dict(record) for record in records if int(record["id"]) > after_sequence][:limit]

    def request_cancel(self, *, tenant_id: UUID, project_id: UUID, job_id: UUID, user_id: UUID):
        job = self.jobs.get(job_id)
        if job is None or job["tenant_id"] != tenant_id or job["project_id"] != project_id:
            return None
        if self.members.get((tenant_id, project_id, user_id)) not in {"engineer", "admin"}:
            return None
        status = str(job["status"])
        if status in {"succeeded", "failed", "cancelled"}:
            return {"id": str(job_id), "status": status}
        if job["cancel_requested"]:
            return {"id": str(job_id), "status": "cancelling"}
        job["cancel_requested"] = True
        job["updated_at"] = self._now()
        if status == "queued":
            job["status"] = "cancelled"
            self._append_event(job_id, "cancelled", {"status": "cancelled"})
            return {"id": str(job_id), "status": "cancelled"}
        return {"id": str(job_id), "status": "cancelling"}

    def claim_next(self, worker_id: str):
        for job_id, job in self.jobs.items():
            if job["status"] != "queued":
                continue
            now = self._now()
            job["status"] = "running"
            job["worker_id"] = worker_id
            job["attempt"] = int(job["attempt"]) + 1
            job["heartbeat_at"] = now
            job["updated_at"] = now
            self._append_event(job_id, "running", {"status": "running"})
            return dict(job)
        return None

    def heartbeat(self, job_id: UUID, worker_id: str) -> bool:
        job = self.jobs.get(job_id)
        if (
            job is None
            or job["worker_id"] != worker_id
            or job["status"] != "running"
            or job["cancel_requested"]
        ):
            return False
        job["heartbeat_at"] = self._now()
        job["updated_at"] = self._now()
        return True

    def is_cancel_requested(self, job_id: UUID, worker_id: str) -> bool:
        job = self.jobs.get(job_id)
        return bool(
            job is not None
            and job["worker_id"] == worker_id
            and job["status"] == "running"
            and job["cancel_requested"]
        )

    def append_event(self, job_id: UUID, event: str, payload: dict[str, object]) -> int:
        if job_id not in self.jobs:
            raise KeyError(str(job_id))
        sequence = self._append_event(job_id, event, payload)
        self.jobs[job_id]["updated_at"] = self._now()
        return sequence

    def transition(
        self,
        job_id: UUID,
        worker_id: str,
        status: str,
        *,
        error_code: str | None = None,
        error_detail: str | None = None,
    ) -> bool:
        job = self.jobs.get(job_id)
        if job is None or job["worker_id"] != worker_id or job["status"] not in {"queued", "running"}:
            return False
        if job["cancel_requested"] and status == "succeeded":
            return False
        job["status"] = status
        job["error_code"] = error_code
        job["error_detail"] = error_detail
        job["updated_at"] = self._now()
        if status in {"succeeded", "failed", "cancelled"}:
            job["finished_at"] = self._now()
        self._append_event(job_id, status, {"status": status, "error_code": error_code})
        return True

    def recover_stale(self, heartbeat_before: datetime):
        del heartbeat_before
        return []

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
        manifest_json: dict[str, object] | None = None,
        expires_at: datetime | None = None,
    ) -> dict[str, object]:
        artifact = {
            "id": str(uuid4()),
            "name": name,
            "object_key": object_key,
            "sha256": sha256,
            "bytes": bytes,
            "media_type": media_type,
            "manifest_json": dict(manifest_json or {}),
            "created_at": self._now(),
            "expires_at": expires_at,
        }
        self.artifacts[(tenant_id, project_id, job_id, name)] = artifact
        return dict(artifact)

    def get_artifact(
        self,
        *,
        tenant_id: UUID,
        project_id: UUID,
        job_id: UUID,
        name: str,
    ) -> dict[str, object] | None:
        artifact = self.artifacts.get((tenant_id, project_id, job_id, name))
        return None if artifact is None else dict(artifact)

    def write_audit_event(
        self,
        *,
        tenant_id: UUID,
        actor_subject: str,
        action: str,
        outcome: str,
        subject: str,
        detail: dict[str, object] | None = None,
    ) -> int:
        self.audits.append(
            {
                "tenant_id": tenant_id,
                "actor_subject": actor_subject,
                "action": action,
                "outcome": outcome,
                "subject": subject,
                "detail": dict(detail or {}),
            }
        )
        return len(self.audits)

    def count_active_jobs(self, tenant_id: UUID) -> int:
        return sum(
            1
            for job in self.jobs.values()
            if job["tenant_id"] == tenant_id and job["status"] in {"queued", "running"}
        )


def write_success_bundle(workdir: Path) -> tuple[bytes, str]:
    bundle = b"PK\x03\x04bundle"
    digest = hashlib.sha256(bundle).hexdigest()
    manifest = json.dumps(
        {
            "schema": MANIFEST_SCHEMA,
            "engine": "su2-wedge",
            "engine_version": "1",
            "case": "wedge",
            "published_artifacts": [
                {
                    "name": "aeroforge-run.zip",
                    "media_type": "application/zip",
                    "required": True,
                    "checksum_sidecar": "aeroforge-run.zip.sha256",
                }
            ],
        }
    ).encode("utf-8")
    (workdir / "manifest.json").write_bytes(manifest)
    (workdir / "aeroforge-run.zip").write_bytes(bundle)
    (workdir / "aeroforge-run.zip.sha256").write_text(
        f"{digest}  aeroforge-run.zip\n", encoding="ascii"
    )
    (workdir / "api-runner.log").write_bytes(b"runner log\n")
    return bundle, digest


class ProductionAppContractTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.private_key.public_key()))
        public_jwk["kid"] = "contract-key"
        public_jwk["alg"] = "RS256"
        jwks = self.tmp / "jwks.json"
        jwks.write_text(json.dumps({"keys": [public_jwk]}), encoding="utf-8")
        self.authenticator = OidcAuthenticator(issuer=ISSUER, audience=AUDIENCE, jwks_file=jwks)
        self.settings = Settings(
            profile="production",
            public_origin="https://app.example.test",
            storage_url="postgresql://db.example.test/aeroforge",
            artifact_store_url="s3://aeroforge-artifacts/runs",
            oidc_issuer=ISSUER,
            oidc_audience=AUDIENCE,
            oidc_jwks_file=str(jwks),
            worker_image=IMAGE,
            worker_image_digest="sha256:" + "b" * 64,
            signing_key_ref="kms://aeroforge/signing-key",
            solver_network_disabled=True,
            worker_rootless=True,
            worker_read_only_root=True,
            worker_seccomp_profile="RuntimeDefault",
            max_concurrent_jobs=10,
            retention_days=30,
            request_max_bytes=1_048_576,
            rate_limit_per_minute=10_000,
        )
        self.store = LocalDurableStore()
        self.tenant_external = "tenant-a"
        self.tenant_id = self.store.add_tenant(self.tenant_external)
        self.engineer_id = self.store.add_user(self.tenant_external, "eng-sub")
        self.viewer_id = self.store.add_user(self.tenant_external, "view-sub")
        self.project_id = self.store.add_project(self.tenant_id, "project-a")
        self.store.add_member(self.tenant_id, self.project_id, self.engineer_id, "engineer")
        self.store.add_member(self.tenant_id, self.project_id, self.viewer_id, "viewer")

        other_tenant_external = "tenant-b"
        other_tenant_id = self.store.add_tenant(other_tenant_external)
        outsider_id = self.store.add_user(other_tenant_external, "out-sub")
        other_project_id = self.store.add_project(other_tenant_id, "project-b")
        self.store.add_member(other_tenant_id, other_project_id, outsider_id, "engineer")
        self.other_project_id = other_project_id

        artifact_dir = self.tmp / "artifacts"
        self.artifact_store = LocalContentAddressedStore(artifact_dir)
        self.work_root = self.tmp / "jobs"
        self.app = create_production_app(
            settings=self.settings,
            store=self.store,
            authenticator=self.authenticator,
            artifact_store=self.artifact_store,
            enabled=True,
        )
        self.client = TestClient(self.app)

    def make_token(
        self,
        *,
        subject: str = "eng-sub",
        tenant: str = "tenant-a",
        roles: tuple[str, ...] = ("engineer",),
        projects: list[UUID] | None = None,
    ) -> str:
        issued = int(time.time())
        scope = [self.project_id] if projects is None else projects
        claims = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": subject,
            "tenant_id": tenant,
            "roles": list(roles),
            "project_ids": [str(item) for item in scope],
            "iat": issued,
            "exp": issued + 600,
        }
        return jwt.encode(
            claims,
            self.private_key,
            algorithm="RS256",
            headers={"kid": "contract-key"},
        )

    def headers(
        self,
        *,
        token: str | None = None,
        project_id: UUID | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, str]:
        selected = token or self.make_token()
        result = {
            "Authorization": f"Bearer {selected}",
            PROJECT_HEADER: str(self.project_id if project_id is None else project_id),
        }
        if idempotency_key is not None:
            result["Idempotency-Key"] = idempotency_key
        return result

    @staticmethod
    def new_key() -> str:
        return uuid4().hex * 2

    def make_worker(self, calls: list[str]) -> DurableWorker:
        def executor(context):
            calls.append(context.engine)
            write_success_bundle(context.workdir)
            return ExecutionOutcome("succeeded")

        return DurableWorker(
            store=self.store,
            artifact_store=self.artifact_store,
            executor=executor,
            config=WorkerConfig(
                worker_id="worker-a",
                poll_interval_seconds=0.01,
                heartbeat_interval_seconds=0.05,
                stale_after_seconds=1.0,
                job_timeout_seconds=5.0,
                cancel_grace_seconds=1.0,
                work_root=self.work_root,
                artifact_retention_days=30,
            ),
        )

    def test_authenticated_su2_wedge_flow_runs_worker_and_publishes_artifacts(self):
        self.assertEqual(self.client.get("/health/live").status_code, 200)
        ready = self.client.get("/health/ready")
        self.assertEqual(ready.status_code, 200)
        self.assertTrue(ready.json()["ready"])

        unauthenticated = self.client.post("/v1/jobs", json=PAYLOAD, headers={"Idempotency-Key": self.new_key()})
        self.assertEqual(unauthenticated.status_code, 401)
        self.assertEqual(unauthenticated.headers.get("www-authenticate"), "Bearer")
        invalid = self.client.post(
            "/v1/jobs",
            json=PAYLOAD,
            headers={"Authorization": "Bearer not.a.jwt", "Idempotency-Key": self.new_key()},
        )
        self.assertEqual(invalid.status_code, 401)
        viewer = self.client.post(
            "/v1/jobs",
            json=PAYLOAD,
            headers=self.headers(
                token=self.make_token(subject="view-sub", roles=("viewer",)),
                idempotency_key=self.new_key(),
            ),
        )
        self.assertEqual(viewer.status_code, 403)
        self.assertEqual(self.store.jobs, {})

        key = self.new_key()
        submitted = self.client.post(
            "/v1/jobs",
            json=PAYLOAD,
            headers=self.headers(idempotency_key=key),
        )
        self.assertEqual(submitted.status_code, 202)
        receipt = submitted.json()
        self.assertEqual(receipt["status"], "queued")
        job_id = UUID(receipt["id"])
        replay = self.client.post(
            "/v1/jobs",
            json=PAYLOAD,
            headers=self.headers(idempotency_key=key),
        )
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.headers.get("idempotency-replayed"), "true")
        self.assertEqual(replay.json()["id"], receipt["id"])
        self.assertEqual(self.store.jobs[job_id]["engine"], "su2-wedge")
        self.assertEqual(self.store.jobs[job_id]["status"], "queued")

        self.assertEqual(
            self.client.post(
                "/v1/jobs",
                json={"engine": "openfoam", "request": WEDGE_REQUEST},
                headers=self.headers(idempotency_key=self.new_key()),
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.post(
                "/v1/jobs",
                json={"engine": "su2-wedge", "request": {**WEDGE_REQUEST, "theta_deg": 0}},
                headers=self.headers(idempotency_key=self.new_key()),
            ).status_code,
            422,
        )
        self.assertEqual(len(self.store.jobs), 1)

        calls: list[str] = []
        worker = self.make_worker(calls)
        self.assertEqual(worker.run(max_jobs=1), 1)
        self.assertEqual(calls, ["su2-wedge"])
        self.assertEqual(self.store.jobs[job_id]["status"], "succeeded")

        state_response = self.client.get(f"/v1/jobs/{job_id}", headers=self.headers())
        self.assertEqual(state_response.status_code, 200)
        state = state_response.json()
        self.assertEqual(state["id"], str(job_id))
        self.assertEqual(state["status"], "succeeded")
        self.assertEqual(state["engine"], "su2-wedge")
        self.assertEqual(state["request"], WEDGE_REQUEST)
        self.assertIsNone(state["error"])
        self.assertEqual(
            self.client.get(f"/v1/jobs/{job_id}").status_code,
            401,
        )
        viewer_state = self.client.get(
            f"/v1/jobs/{job_id}",
            headers=self.headers(token=self.make_token(subject="view-sub", roles=("viewer",))),
        )
        self.assertEqual(viewer_state.status_code, 200)
        self.assertEqual(viewer_state.json()["status"], "succeeded")
        outsider_token = self.make_token(
            subject="out-sub",
            tenant="tenant-b",
            projects=[self.other_project_id],
        )
        self.assertEqual(
            self.client.get(
                f"/v1/jobs/{job_id}",
                headers=self.headers(token=outsider_token, project_id=self.other_project_id),
            ).status_code,
            404,
        )

        events = self.client.get(f"/v1/jobs/{job_id}/events", headers=self.headers())
        self.assertEqual(events.status_code, 200)
        for event_name in ("queued", "running", "artifacts", "succeeded"):
            self.assertIn(f"event: {event_name}", events.text)

        bundle_bytes = b"PK\x03\x04bundle"
        bundle_sha = hashlib.sha256(bundle_bytes).hexdigest()
        artifact = self.client.get(
            f"/v1/jobs/{job_id}/artifacts/aeroforge-run.zip",
            headers=self.headers(token=self.make_token(subject="view-sub", roles=("viewer",))),
        )
        self.assertEqual(artifact.status_code, 200)
        self.assertEqual(artifact.content, bundle_bytes)
        self.assertEqual(artifact.headers.get("x-artifact-sha256"), bundle_sha)
        self.assertIn(bundle_sha, artifact.headers.get("etag", ""))
        self.assertEqual(
            self.client.get(
                f"/v1/jobs/{job_id}/artifacts/aeroforge-run.zip",
                headers=self.headers(),
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(
                f"/v1/jobs/{job_id}/artifacts/aeroforge-run.zip",
            ).status_code,
            401,
        )
        manifest = self.client.get(
            f"/v1/jobs/{job_id}/artifacts/manifest.json",
            headers=self.headers(),
        )
        self.assertEqual(manifest.status_code, 200)
        self.assertEqual(manifest.headers.get("content-type", "").split(";")[0], "application/json")
        self.assertGreaterEqual(len(self.store.artifacts), 3)

        second_key = self.new_key()
        second = self.client.post(
            "/v1/jobs",
            json=PAYLOAD,
            headers=self.headers(idempotency_key=second_key),
        )
        self.assertEqual(second.status_code, 202)
        second_id = second.json()["id"]
        cancelled = self.client.post(f"/v1/jobs/{second_id}/cancel", headers=self.headers())
        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(cancelled.json(), {"id": second_id, "status": "cancelled"})
        self.assertFalse(worker.run_once())
        self.assertEqual(calls, ["su2-wedge"])
        self.assertEqual(
            self.client.get(f"/v1/jobs/{second_id}", headers=self.headers()).json()["status"],
            "cancelled",
        )

        audits = [row for row in self.store.audits if row["action"] == "job.submit"]
        self.assertTrue(any(row["outcome"] == "deny" for row in audits))
        self.assertTrue(any(row["outcome"] == "allow" for row in audits))

    def test_production_app_stays_fail_closed_until_gate_and_config_are_complete(self):
        disabled_app = create_production_app(
            settings=self.settings,
            store=self.store,
            authenticator=self.authenticator,
            artifact_store=self.artifact_store,
            enabled=False,
        )
        disabled = TestClient(disabled_app)
        ready = disabled.get("/health/ready")
        self.assertEqual(ready.status_code, 503)
        self.assertIn(FAIL_CLOSED_FINDING, ready.json()["findings"])
        response = disabled.post(
            "/v1/jobs",
            json=PAYLOAD,
            headers=self.headers(idempotency_key=self.new_key()),
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"]["code"], "production_adapter_not_enabled")
        self.assertEqual(self.store.jobs, {})

        incomplete_app = create_production_app(
            settings=Settings(profile="production"),
            store=self.store,
            authenticator=self.authenticator,
            artifact_store=self.artifact_store,
            enabled=True,
        )
        incomplete = TestClient(incomplete_app)
        self.assertEqual(incomplete.get("/health/ready").status_code, 503)
        response = incomplete.post(
            "/v1/jobs",
            json=PAYLOAD,
            headers=self.headers(idempotency_key=self.new_key()),
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"]["code"], "production_adapter_not_enabled")
        self.assertEqual(self.store.jobs, {})

    def test_production_app_fails_closed_when_dependencies_cannot_initialize(self):
        bad_jwks = self.tmp / "bad-jwks.json"
        bad_jwks.write_text("not-json", encoding="utf-8")
        settings = replace(self.settings, oidc_jwks_file=str(bad_jwks))
        app = create_production_app(
            settings=settings,
            store=self.store,
            artifact_store=self.artifact_store,
            enabled=True,
        )
        client = TestClient(app)
        ready = client.get("/health/ready")
        self.assertEqual(ready.status_code, 503)
        findings = ready.json()["findings"]
        self.assertTrue(
            any("durable API adapter failed to initialize" in item for item in findings)
        )
        self.assertNotIn(str(bad_jwks), " ".join(findings))
        self.assertNotIn("not-json", " ".join(findings))
        response = client.post(
            "/v1/jobs",
            json=PAYLOAD,
            headers=self.headers(idempotency_key=self.new_key()),
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"]["code"], "production_adapter_not_enabled")
        self.assertEqual(self.store.jobs, {})

    def test_production_app_requires_explicit_env_gate_and_builds_from_env(self):
        with mock.patch.dict(
            os.environ,
            {
                "AEROFORGE_ENABLE_PRODUCTION_API": "",
                "AEROFORGE_S3_ACCESS_KEY": "test-access",
                "AEROFORGE_S3_SECRET_KEY": "test-secret",
            },
            clear=False,
        ):
            disabled = create_production_app(settings=self.settings)
            self.assertEqual(disabled.title, "AeroForge production API foundation")
            self.assertEqual(TestClient(disabled).get("/health/ready").status_code, 503)

        with mock.patch.dict(
            os.environ,
            {
                "AEROFORGE_ENABLE_PRODUCTION_API": "true",
                "AEROFORGE_S3_ACCESS_KEY": "test-access",
                "AEROFORGE_S3_SECRET_KEY": "test-secret",
            },
            clear=False,
        ):
            enabled = create_production_app(settings=self.settings)
            self.assertEqual(enabled.title, "AeroForge durable production API")
            self.assertEqual(TestClient(enabled).get("/health/live").status_code, 200)

    def test_worker_entrypoint_still_requires_explicit_enable_gate(self):
        from aeroforge_integration.worker import main

        with mock.patch.dict(os.environ, {"AEROFORGE_ENABLE_WORKER": "false"}, clear=False):
            with self.assertRaises(SystemExit) as context:
                main()
        self.assertIn("durable worker loop is disabled", str(context.exception))


@unittest.skipUnless(
    DSN,
    "set AEROFORGE_TEST_POSTGRES_DSN to run real PostgreSQL production_app tests",
)
class ProductionAppPostgresContractTests(unittest.TestCase):
    """Run the authenticated su2-wedge flow with real PostgreSQL and the worker."""

    @classmethod
    def setUpClass(cls):
        cls.store = PostgresJobStore(DSN)
        with cls.store.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("DROP SCHEMA public CASCADE")
                    cur.execute("CREATE SCHEMA public")
        for name in (
            "001_initial.sql",
            "002_contract_alignment.sql",
            "003_generic_engines_and_artifacts.sql",
            "004_cad_engine.sql",
        ):
            cls.store.migrate(MIGRATIONS / name)

    def setUp(self):
        with self.store.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "TRUNCATE audit_events, artifacts, job_events, idempotency_keys, jobs, "
                        "project_members, projects, users, tenants RESTART IDENTITY CASCADE"
                    )
        self.tenant_id = uuid4()
        self.project_id = uuid4()
        self.engineer_id = uuid4()
        self.viewer_id = uuid4()
        with self.store.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO tenants(id, external_subject, name) VALUES (%s,%s,%s)",
                        (self.tenant_id, "tenant-a", "tenant-a"),
                    )
                    for user_id, subject, roles in (
                        (self.engineer_id, "eng-sub", ["engineer"]),
                        (self.viewer_id, "view-sub", ["viewer"]),
                    ):
                        cur.execute(
                            "INSERT INTO users(id, tenant_id, subject, roles) VALUES (%s,%s,%s,%s)",
                            (user_id, self.tenant_id, subject, roles),
                        )
                    cur.execute(
                        "INSERT INTO projects(id, tenant_id, name, created_by) VALUES (%s,%s,%s,%s)",
                        (self.project_id, self.tenant_id, "project-a", self.engineer_id),
                    )
                    for user_id, role in (
                        (self.engineer_id, "engineer"),
                        (self.viewer_id, "viewer"),
                    ):
                        cur.execute(
                            "INSERT INTO project_members(tenant_id, project_id, user_id, role) "
                            "VALUES (%s,%s,%s,%s)",
                            (self.tenant_id, self.project_id, user_id, role),
                        )

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.private_key.public_key()))
        public_jwk["kid"] = "pg-contract-key"
        public_jwk["alg"] = "RS256"
        jwks = self.tmp / "jwks.json"
        jwks.write_text(json.dumps({"keys": [public_jwk]}), encoding="utf-8")
        self.settings = Settings(
            profile="production",
            public_origin="https://app.example.test",
            storage_url=DSN,
            artifact_store_url="s3://aeroforge-artifacts/runs",
            oidc_issuer=ISSUER,
            oidc_audience=AUDIENCE,
            oidc_jwks_file=str(jwks),
            worker_image=IMAGE,
            worker_image_digest="sha256:" + "b" * 64,
            signing_key_ref="kms://aeroforge/signing-key",
            solver_network_disabled=True,
            worker_rootless=True,
            worker_read_only_root=True,
            worker_seccomp_profile="RuntimeDefault",
            max_concurrent_jobs=10,
            retention_days=30,
            request_max_bytes=1_048_576,
            rate_limit_per_minute=10_000,
        )
        self.artifact_store = LocalContentAddressedStore(self.tmp / "artifacts")
        self.work_root = self.tmp / "jobs"
        # Do not inject a store: create_production_app must construct the real
        # PostgresJobStore from settings.storage_url and load the JWKS file.
        self.app = create_production_app(
            settings=self.settings,
            artifact_store=self.artifact_store,
            enabled=True,
        )
        self.assertEqual(self.app.title, "AeroForge durable production API")
        self.client = TestClient(self.app)

    def make_token(
        self,
        *,
        subject: str = "eng-sub",
        roles: tuple[str, ...] = ("engineer",),
    ) -> str:
        issued = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": subject,
            "tenant_id": "tenant-a",
            "roles": list(roles),
            "project_ids": [str(self.project_id)],
            "iat": issued,
            "exp": issued + 600,
        }
        return jwt.encode(
            claims,
            self.private_key,
            algorithm="RS256",
            headers={"kid": "pg-contract-key"},
        )

    def headers(
        self,
        *,
        token: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, str]:
        result = {
            "Authorization": f"Bearer {token or self.make_token()}",
            PROJECT_HEADER: str(self.project_id),
        }
        if idempotency_key is not None:
            result["Idempotency-Key"] = idempotency_key
        return result

    @staticmethod
    def new_key() -> str:
        return uuid4().hex * 2

    def test_production_app_su2_wedge_flow_with_postgres_store_and_worker(self):
        ready = self.client.get("/health/ready")
        self.assertEqual(ready.status_code, 200)
        self.assertTrue(ready.json()["ready"])

        unauthenticated = self.client.post(
            "/v1/jobs",
            json=PAYLOAD,
            headers={"Idempotency-Key": self.new_key()},
        )
        self.assertEqual(unauthenticated.status_code, 401)

        key = self.new_key()
        submitted = self.client.post(
            "/v1/jobs",
            json=PAYLOAD,
            headers=self.headers(idempotency_key=key),
        )
        self.assertEqual(submitted.status_code, 202)
        receipt = submitted.json()
        self.assertEqual(receipt["status"], "queued")
        job_id = UUID(receipt["id"])
        replay = self.client.post(
            "/v1/jobs",
            json=PAYLOAD,
            headers=self.headers(idempotency_key=key),
        )
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.headers.get("idempotency-replayed"), "true")
        self.assertEqual(replay.json()["id"], receipt["id"])

        with self.store.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT engine, status FROM jobs WHERE id=%s", (job_id,))
                row = cur.fetchone()
        self.assertEqual((row["engine"], row["status"]), ("su2-wedge", "queued"))

        calls: list[str] = []

        def executor(context):
            calls.append(context.engine)
            write_success_bundle(context.workdir)
            return ExecutionOutcome("succeeded")

        worker = DurableWorker(
            store=PostgresJobStore(DSN),
            artifact_store=self.artifact_store,
            executor=executor,
            config=WorkerConfig(
                worker_id="worker-pg-contract",
                poll_interval_seconds=0.01,
                heartbeat_interval_seconds=0.05,
                stale_after_seconds=1.0,
                job_timeout_seconds=5.0,
                cancel_grace_seconds=1.0,
                work_root=self.work_root,
                artifact_retention_days=30,
            ),
        )
        self.assertEqual(worker.run(max_jobs=1), 1)
        self.assertEqual(calls, ["su2-wedge"])

        state_response = self.client.get(f"/v1/jobs/{job_id}", headers=self.headers())
        self.assertEqual(state_response.status_code, 200)
        state = state_response.json()
        self.assertEqual(state["id"], str(job_id))
        self.assertEqual(state["status"], "succeeded")
        self.assertEqual(state["engine"], "su2-wedge")
        self.assertEqual(state["request"], WEDGE_REQUEST)
        self.assertIsNone(state["error"])

        events = self.client.get(f"/v1/jobs/{job_id}/events", headers=self.headers())
        self.assertEqual(events.status_code, 200)
        for event_name in ("queued", "running", "artifacts", "succeeded"):
            self.assertIn(f"event: {event_name}", events.text)

        bundle_bytes = b"PK\x03\x04bundle"
        bundle_sha = hashlib.sha256(bundle_bytes).hexdigest()
        viewer = self.make_token(subject="view-sub", roles=("viewer",))
        artifact = self.client.get(
            f"/v1/jobs/{job_id}/artifacts/aeroforge-run.zip",
            headers=self.headers(token=viewer),
        )
        self.assertEqual(artifact.status_code, 200)
        self.assertEqual(artifact.content, bundle_bytes)
        self.assertEqual(artifact.headers.get("x-artifact-sha256"), bundle_sha)

        manifest = self.client.get(
            f"/v1/jobs/{job_id}/artifacts/manifest.json",
            headers=self.headers(),
        )
        self.assertEqual(manifest.status_code, 200)
        self.assertEqual(manifest.headers.get("content-type", "").split(";")[0], "application/json")


if __name__ == "__main__":
    unittest.main()
