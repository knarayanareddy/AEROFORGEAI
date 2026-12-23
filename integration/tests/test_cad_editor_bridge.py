"""Contract tests for the optional OpenCADStudio sidecar bridge.

These tests run without PostgreSQL, S3, or a real OpenCADStudio binary. They use
an in-memory PostgresJobStore stand-in, a stub OIDC authenticator, a local
content-addressed artifact store, and a fake loopback OpenCADStudio REST
server implemented with the Python standard library.
"""
from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from aeroforge_integration.cad_editor_bridge import (
    CAD_EDITOR_SCHEMA,
    ENV_CAD_EDITOR_TOKEN,
    ENV_CAD_EDITOR_URL,
    ENV_CAD_EDITOR_WORK_DIR,
    ENV_ENABLE_CAD_EDITOR,
    CadEditorBridge,
    CadEditorValidationError,
    sanitize_ocs_state,
    validate_editor_edit,
    validate_loopback_editor_url,
)
from aeroforge_integration.config import Settings
from aeroforge_integration.object_store import LocalContentAddressedStore
from aeroforge_integration.oidc import OidcAuthenticator, Principal
from aeroforge_integration.postgres_store import PostgresJobStore
from aeroforge_integration.production_api import PROJECT_HEADER, create_production_api_app
from aeroforge_integration.production_app import create_production_app

ISSUER = "https://issuer.example.test"
TOKEN = "ocs-sidecar-secret-token-0123456789"
ORIGINAL_STEP = b"ISO-10303-21;ORIGINAL-PART\nEND-ISO-10303-21;\n"


class _NoopCursor:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, *_args, **_kwargs):
        return None

    def fetchone(self):
        return {"?column?": 1}


class _NoopConnection:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return _NoopCursor()


class LocalEditorStore(PostgresJobStore):
    """Minimal in-memory store covering the editor and job-read contracts."""

    def __init__(self):
        super().__init__("postgresql://local-editor/aeroforge", connect=lambda *_args, **_kwargs: None)
        self.tenants: dict[str, UUID] = {}
        self.users: dict[tuple[str, str], UUID] = {}
        self.members: dict[tuple[UUID, UUID, UUID], str] = {}
        self.jobs: dict[UUID, dict[str, object]] = {}
        self.artifacts: dict[tuple[UUID, UUID, UUID, str], dict[str, object]] = {}
        self.audits: list[dict[str, object]] = []

    def connection(self):
        return _NoopConnection()

    def add_tenant(self, external_subject: str) -> UUID:
        tenant_id = uuid4()
        self.tenants[external_subject] = tenant_id
        return tenant_id

    def add_user(self, tenant_external: str, subject: str) -> UUID:
        user_id = uuid4()
        self.users[(tenant_external, subject)] = user_id
        return user_id

    def add_member(self, tenant_id: UUID, project_id: UUID, user_id: UUID, role: str) -> None:
        self.members[(tenant_id, project_id, user_id)] = role

    def add_job(
        self,
        *,
        tenant_id: UUID,
        project_id: UUID,
        user_id: UUID,
        status: str = "succeeded",
    ) -> UUID:
        job_id = uuid4()
        self.jobs[job_id] = {
            "id": job_id,
            "tenant_id": tenant_id,
            "project_id": project_id,
            "submitted_by": user_id,
            "status": status,
        }
        return job_id

    def resolve_principal(self, *, tenant_external_subject: str, subject: str):
        tenant_id = self.tenants.get(tenant_external_subject)
        user_id = self.users.get((tenant_external_subject, subject))
        if tenant_id is None or user_id is None:
            return None
        return {"tenant_id": tenant_id, "user_id": user_id}

    def is_project_engineer(self, *, tenant_id: UUID, project_id: UUID, user_id: UUID) -> bool:
        return self.members.get((tenant_id, project_id, user_id)) in {"engineer", "admin"}

    def get_authorized(self, *, tenant_id: UUID, project_id: UUID, job_id: UUID, user_id: UUID):
        job = self.jobs.get(job_id)
        if job is None or job["tenant_id"] != tenant_id or job["project_id"] != project_id:
            return None
        if job_id is None:
            return None
        return {
            "id": str(job_id),
            "status": str(job["status"]),
            "engine": "cad-parametric",
            "request": {},
            "created": 0.0,
            "updated": 0.0,
            "error": None,
        }

    def register_artifact(
        self,
        *,
        tenant_id: UUID,
        project_id: UUID,
        job_id: UUID,
        name: str,
        object_key: str | None = None,
        sha256: str,
        bytes: int,
        media_type: str,
        manifest_json: dict[str, object] | None = None,
        expires_at=None,
    ) -> dict[str, object]:
        del object_key, manifest_json
        artifact = {
            "name": name,
            "sha256": sha256,
            "bytes": bytes,
            "media_type": media_type,
            "expires_at": expires_at,
        }
        self.artifacts[(tenant_id, project_id, job_id, name)] = artifact
        return dict(artifact)

    def get_artifact(self, *, tenant_id: UUID, project_id: UUID, job_id: UUID, name: str):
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


class StubOidcAuthenticator(OidcAuthenticator):
    def __init__(self, principals: dict[str, Principal]):
        self._principals = principals

    def authenticate(self, token: str) -> Principal:
        principal = self._principals.get(token)
        if principal is None:
            raise ValueError("unknown token")
        return principal


class FakeOcsHandler(BaseHTTPRequestHandler):
    server: "FakeOcsServer"

    def log_message(self, *_args):
        return None

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        return json.loads(raw.decode("utf-8")) if raw else {}

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _record(self, body) -> bool:
        server = self.server
        server.requests.append(
            {
                "method": self.command,
                "path": self.path,
                "authorization": self.headers.get("Authorization"),
                "body": body,
            }
        )
        if self.headers.get("Authorization") != f"Bearer {server.token}":
            self._send(401, {"code": "unauthorized"})
            return False
        return True

    def do_GET(self):
        if not self._record(None):
            return
        if self.path == "/api/v1/ready":
            self._send(200, {"ok": True, "version": "2026.52-fake"})
            return
        if self.path == "/api/v1/state":
            self._send(
                200,
                {
                    "ok": True,
                    "documents": [{"id": 1, "path": "/secret/work/part.step"}],
                    "selection": ["63"],
                    "layers": ["0", "FRAME"],
                    "token": "leaked-token-value",
                    "workdir": str(self.server.work_dir),
                },
            )
            return
        self._send(404, {"code": "unknown_route"})

    def do_POST(self):
        try:
            body = self._read_json()
        except json.JSONDecodeError:
            self._send(400, {"code": "invalid_json"})
            return
        if not self._record(body):
            return
        server = self.server
        if self.path == "/api/v1/open":
            staged = Path(str(body.get("path", "")))
            if not staged.is_file():
                self._send(400, {"ok": False, "code": "missing_file"})
                return
            server.opened.append(str(staged))
            self._send(200, {"ok": True, "document_id": 1})
            return
        if self.path == "/api/v1/entities/transform":
            self._send(
                200,
                {
                    "ok": True,
                    "result": {
                        "handles": body.get("handles", []),
                        "action": body.get("action"),
                    },
                },
            )
            return
        if self.path == "/api/v1/entities":
            count = len(body.get("entities", []))
            self._send(200, {"ok": True, "result": {"handles": [f"H{i}" for i in range(count)]}})
            return
        if self.path in {"/api/v1/undo", "/api/v1/redo"}:
            self._send(200, {"ok": True, "result": {"applied": self.path.rsplit("/", 1)[-1]}})
            return
        if self.path == "/api/v1/save":
            if server.fail_next_save:
                server.fail_next_save = False
                self._send(500, {"ok": False, "code": "save_failed"})
                return
            output = Path(str(body.get("path", "")))
            if not output.parent.is_dir():
                self._send(400, {"ok": False, "code": "missing_directory"})
                return
            payload = b"EDITED:" + output.suffix.encode("ascii") + b":payload\n"
            output.write_bytes(payload)
            server.saved.append(str(output))
            self._send(200, {"ok": True})
            return
        if self.path == "/api/v1/new":
            self._send(200, {"ok": True})
            return
        self._send(404, {"code": "unknown_route"})


class FakeOcsServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.token = TOKEN
        self.requests: list[dict] = []
        self.opened: list[str] = []
        self.saved: list[str] = []
        self.fail_next_save = False
        self.work_dir = ""


def start_fake_ocs(token: str = TOKEN, work_dir: str = ""):
    server = FakeOcsServer(("127.0.0.1", 0), FakeOcsHandler)
    server.token = token
    server.work_dir = work_dir
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def stop_fake_ocs(server: FakeOcsServer, thread: threading.Thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


class CadEditorRouteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.work_dir = self.tmp / "editor-work"
        self.work_dir.mkdir()
        self.ocs, self._ocs_thread = start_fake_ocs(work_dir=str(self.work_dir))
        self.addCleanup(stop_fake_ocs, self.ocs, self._ocs_thread)
        self.base_url = f"http://127.0.0.1:{self.ocs.server_address[1]}/api/v1"
        self.bridge = CadEditorBridge(
            url=self.base_url,
            token=TOKEN,
            work_dir=self.work_dir,
            timeout_seconds=2.0,
        )
        self.assertTrue(self.bridge.enabled)

        self.store = LocalEditorStore()
        self.tenant_external = "tenant-a"
        self.tenant_id = self.store.add_tenant(self.tenant_external)
        self.engineer_id = self.store.add_user(self.tenant_external, "eng-sub")
        self.engineer2_id = self.store.add_user(self.tenant_external, "eng2-sub")
        self.viewer_id = self.store.add_user(self.tenant_external, "view-sub")
        self.project_id = uuid4()
        self.store.members[(self.tenant_id, self.project_id, self.engineer_id)] = "engineer"
        self.store.members[(self.tenant_id, self.project_id, self.engineer2_id)] = "engineer"
        self.store.members[(self.tenant_id, self.project_id, self.viewer_id)] = "viewer"

        self.other_tenant_id = self.store.add_tenant("tenant-b")
        self.outsider_id = self.store.add_user("tenant-b", "out-sub")
        self.other_project_id = uuid4()
        self.store.members[(self.other_tenant_id, self.other_project_id, self.outsider_id)] = "engineer"

        self.principals = {
            "eng-token": Principal(
                "eng-sub", "tenant-a", frozenset({"engineer"}), ISSUER, frozenset({str(self.project_id)})
            ),
            "eng2-token": Principal(
                "eng2-sub", "tenant-a", frozenset({"engineer"}), ISSUER, frozenset({str(self.project_id)})
            ),
            "view-token": Principal(
                "view-sub", "tenant-a", frozenset({"viewer"}), ISSUER, frozenset({str(self.project_id)})
            ),
            "view-eng-token": Principal(
                "view-sub", "tenant-a", frozenset({"engineer"}), ISSUER, frozenset({str(self.project_id)})
            ),
            "out-token": Principal(
                "out-sub", "tenant-b", frozenset({"engineer"}), ISSUER, frozenset({str(self.other_project_id)})
            ),
            "two-token": Principal(
                "eng-sub",
                "tenant-a",
                frozenset({"engineer"}),
                ISSUER,
                frozenset({str(self.project_id), str(self.other_project_id)}),
            ),
            "none-token": Principal(
                "eng-sub", "tenant-a", frozenset({"engineer"}), ISSUER, frozenset()
            ),
            "ghost-token": Principal(
                "nobody", "tenant-a", frozenset({"engineer"}), ISSUER, frozenset({str(self.project_id)})
            ),
        }
        self.authenticator = StubOidcAuthenticator(self.principals)
        self.artifact_store = LocalContentAddressedStore(self.tmp / "artifacts")
        self.settings = Settings(
            profile="production",
            public_origin="https://app.example.test",
            max_concurrent_jobs=10,
            rate_limit_per_minute=10_000,
        )
        self.job_id, self.source_sha256 = self.add_job(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            user_id=self.engineer_id,
        )
        self.app = self.make_app(self.bridge)
        self.client = TestClient(self.app)

    def make_app(self, bridge: CadEditorBridge | None) -> object:
        effective = bridge if bridge is not None else CadEditorBridge.disabled(
            "CAD editor sidecar is not configured"
        )
        return create_production_api_app(
            settings=self.settings,
            store=self.store,
            authenticator=self.authenticator,
            artifact_store=self.artifact_store,
            cad_editor=effective,
        )

    def add_job(self, *, tenant_id, project_id, user_id, status="succeeded", name="part.step", data=ORIGINAL_STEP):
        job_id = self.store.add_job(
            tenant_id=tenant_id,
            project_id=project_id,
            user_id=user_id,
            status=status,
        )
        stored = self.artifact_store.put(data, media_type="model/step")
        self.store.register_artifact(
            tenant_id=tenant_id,
            project_id=project_id,
            job_id=job_id,
            name=name,
            sha256=stored.sha256,
            bytes=stored.bytes,
            media_type="model/step",
        )
        return job_id, stored.sha256

    def headers(self, token: str = "eng-token", *, project_id: str | UUID | None = None) -> dict[str, str]:
        default_project = self.other_project_id if token == "out-token" else self.project_id
        return {
            "Authorization": f"Bearer {token}",
            PROJECT_HEADER: str(project_id if project_id is not None else default_project),
        }

    def open_session(self, *, token="eng-token", job_id=None, artifact="part.step", project_id=None):
        return self.client.post(
            "/v1/cad/editor/sessions",
            json={"jobId": str(job_id if job_id is not None else self.job_id), "artifactName": artifact},
            headers=self.headers(token, project_id=project_id),
        )

    def audit_rows(self, action=None):
        rows = list(self.store.audits)
        if action is not None:
            rows = [row for row in rows if row["action"] == action]
        return rows

    def assert_no_secret_leak(self, text: str) -> None:
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(str(self.work_dir), text)

    def test_disabled_bridge_reports_closed_and_refuses_sessions(self):
        app = self.make_app(None)
        client = TestClient(app)
        self.client = client
        ready = client.get("/v1/cad/editor/ready", headers=self.headers())
        self.assertEqual(ready.status_code, 200)
        self.assertEqual(
            ready.json(),
            {
                "schema": CAD_EDITOR_SCHEMA,
                "enabled": False,
                "available": False,
                "editor_version": None,
                "reason": "CAD editor sidecar is not configured",
            },
        )
        session = self.open_session()
        self.assertEqual(session.status_code, 503)
        self.assertIn("not configured", session.json()["detail"])
        session_id = str(uuid4())
        self.assertEqual(client.get(f"/v1/cad/editor/sessions/{session_id}", headers=self.headers()).status_code, 503)
        self.assertEqual(
            client.post(
                f"/v1/cad/editor/sessions/{session_id}/edits",
                json={"op": "undo"},
                headers=self.headers(),
            ).status_code,
            503,
        )
        self.assertEqual(
            client.post(
                f"/v1/cad/editor/sessions/{session_id}/export",
                json={"format": "step"},
                headers=self.headers(),
            ).status_code,
            503,
        )
        self.assertEqual(
            client.delete(f"/v1/cad/editor/sessions/{session_id}", headers=self.headers()).status_code,
            503,
        )
        self.assertEqual(self.ocs.requests, [])
        open_denies = [row for row in self.audit_rows("cad.editor.open") if row["outcome"] == "deny"]
        self.assertTrue(any(row["detail"].get("reason") == "editor_unavailable" for row in open_denies))

    def test_ready_reports_fake_editor_and_auth_gates(self):
        unauthenticated = self.client.get("/v1/cad/editor/ready")
        self.assertEqual(unauthenticated.status_code, 401)
        self.assertEqual(unauthenticated.headers.get("www-authenticate"), "Bearer")
        bad_token = self.client.get(
            "/v1/cad/editor/ready",
            headers={"Authorization": "Bearer unknown-token", PROJECT_HEADER: str(self.project_id)},
        )
        self.assertEqual(bad_token.status_code, 401)

        ready = self.client.get("/v1/cad/editor/ready", headers=self.headers())
        self.assertEqual(ready.status_code, 200)
        self.assertEqual(ready.json()["schema"], CAD_EDITOR_SCHEMA)
        self.assertTrue(ready.json()["enabled"])
        self.assertTrue(ready.json()["available"])
        self.assertEqual(ready.json()["editor_version"], "2026.52-fake")
        self.assertIsNone(ready.json()["reason"])
        self.assert_no_secret_leak(ready.text)
        self.assertTrue(any(req["path"] == "/api/v1/ready" for req in self.ocs.requests))
        self.assertTrue(all(req["authorization"] == f"Bearer {TOKEN}" for req in self.ocs.requests))

        missing_header = self.client.get(
            "/v1/cad/editor/ready",
            headers={"Authorization": "Bearer eng-token"},
        )
        self.assertEqual(missing_header.status_code, 400)
        self.assertIn(PROJECT_HEADER, missing_header.json()["detail"])
        malformed_header = self.client.get(
            "/v1/cad/editor/ready",
            headers=self.headers(project_id="not-a-uuid"),
        )
        self.assertEqual(malformed_header.status_code, 400)

        cases = [
            ("view-token", self.project_id, 403, "role authorization failed"),
            ("view-eng-token", self.project_id, 403, "engineer/admin member"),
            ("two-token", self.project_id, 403, "exactly one project"),
            ("none-token", self.project_id, 403, "exactly one project"),
            ("out-token", self.project_id, 403, PROJECT_HEADER),
            ("ghost-token", self.project_id, 403, "not provisioned"),
        ]
        for token, project_id, expected_status, expected_text in cases:
            response = self.client.get(
                "/v1/cad/editor/ready",
                headers=self.headers(token, project_id=project_id),
            )
            self.assertEqual(response.status_code, expected_status, token)
            self.assertIn(expected_text, response.json()["detail"], token)

        ready_denies = [row for row in self.audit_rows("cad.editor.ready") if row["outcome"] == "deny"]
        reasons = {row["detail"].get("reason") for row in ready_denies}
        self.assertTrue({"project_header", "project_scope", "project_header_mismatch", "role", "membership"} <= reasons)

    def test_open_session_validates_job_artifact_and_stages_verified_copy(self):
        self.assertEqual(
            self.client.post(
                "/v1/cad/editor/sessions",
                json={"jobId": str(self.job_id), "artifactName": "part.step"},
            ).status_code,
            401,
        )
        self.assertEqual(
            self.client.post(
                "/v1/cad/editor/sessions",
                json={"jobId": str(self.job_id), "artifactName": "part.step"},
                headers=self.headers("view-token"),
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                "/v1/cad/editor/sessions",
                json={"jobId": str(self.job_id), "artifactName": "part.step", "path": "/etc/passwd"},
                headers=self.headers(),
            ).status_code,
            422,
        )
        self.assertEqual(self.open_session(artifact="../escape.step").status_code, 400)
        self.assertEqual(self.open_session(artifact="not-in-manifest.step").status_code, 404)
        self.assertEqual(self.open_session(job_id="not-a-uuid").status_code, 404)
        self.assertEqual(self.open_session(job_id=str(uuid4())).status_code, 404)

        queued_job_id, _ = self.add_job(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            user_id=self.engineer_id,
            status="queued",
        )
        queued = self.open_session(job_id=queued_job_id)
        self.assertEqual(queued.status_code, 404)
        self.assertEqual(queued.json()["detail"], "job artifact not available")

        other_job_id, _ = self.add_job(
            tenant_id=self.other_tenant_id,
            project_id=self.other_project_id,
            user_id=self.outsider_id,
        )
        self.assertEqual(self.open_session(job_id=other_job_id).status_code, 404)
        self.assertEqual(
            self.open_session(token="out-token", job_id=other_job_id, project_id=self.project_id).status_code,
            403,
        )

        success = self.open_session()
        self.assertEqual(success.status_code, 201)
        body = success.json()
        self.assertEqual(body["schema"], CAD_EDITOR_SCHEMA)
        session_id = body["sessionId"]
        self.assertRegex(session_id, r"^[0-9a-f-]{36}$")
        self.assertEqual(body["jobId"], str(self.job_id))
        self.assertEqual(body["artifactName"], "part.step")
        self.assertEqual(body["artifactSha256"], self.source_sha256)
        self.assertEqual(body["editor"], {"version": None})
        self.assert_no_secret_leak(success.text)

        staged = self.work_dir / "inputs" / f"{session_id}.step"
        self.assertTrue(staged.is_file())
        self.assertEqual(staged.read_bytes(), ORIGINAL_STEP)
        self.assertEqual(self.ocs.opened, [str(staged)])
        open_request = next(req for req in self.ocs.requests if req["path"] == "/api/v1/open")
        self.assertEqual(open_request["body"], {"path": str(staged)})

        audit_allows = [row for row in self.audit_rows("cad.editor.open") if row["outcome"] == "allow"]
        self.assertEqual(len(audit_allows), 1)
        self.assertEqual(audit_allows[0]["subject"], session_id)
        self.assertEqual(audit_allows[0]["detail"], {"job_id": str(self.job_id), "artifact": "part.step"})
        self.assertNotIn(TOKEN, json.dumps(self.store.audits, default=str))
        self.assertNotIn(str(self.work_dir), json.dumps(self.store.audits, default=str))

        # Duplicate opens stage separate server-generated files and never replace them.
        second = self.open_session()
        self.assertEqual(second.status_code, 201)
        self.assertNotEqual(second.json()["sessionId"], session_id)
        staged_files = sorted((self.work_dir / "inputs").iterdir())
        self.assertEqual(len(staged_files), 2)

    def test_session_state_is_sanitized_and_owner_scoped(self):
        opened = self.open_session()
        self.assertEqual(opened.status_code, 201)
        session_id = opened.json()["sessionId"]

        state = self.client.get(f"/v1/cad/editor/sessions/{session_id}", headers=self.headers())
        self.assertEqual(state.status_code, 200)
        body = state.json()
        self.assertEqual(body["schema"], CAD_EDITOR_SCHEMA)
        self.assertEqual(body["sessionId"], session_id)
        self.assertEqual(body["jobId"], str(self.job_id))
        self.assertEqual(body["artifactName"], "part.step")
        self.assertEqual(body["state"]["layers"], ["0", "FRAME"])
        self.assertEqual(body["state"]["selection"], ["63"])
        self.assertNotIn("path", body["state"]["documents"][0])
        self.assertNotIn("token", body["state"])
        self.assertNotIn("workdir", body["state"])
        self.assertNotIn("secret", state.text)
        self.assertNotIn("leaked-token-value", state.text)
        self.assert_no_secret_leak(state.text)

        other_user = self.client.get(f"/v1/cad/editor/sessions/{session_id}", headers=self.headers("eng2-token"))
        self.assertEqual(other_user.status_code, 404)
        other_project = self.client.get(
            f"/v1/cad/editor/sessions/{session_id}",
            headers=self.headers("out-token", project_id=self.other_project_id),
        )
        self.assertEqual(other_project.status_code, 404)
        viewer = self.client.get(f"/v1/cad/editor/sessions/{session_id}", headers=self.headers("view-token"))
        self.assertEqual(viewer.status_code, 403)
        unknown = self.client.get(f"/v1/cad/editor/sessions/{uuid4()}", headers=self.headers())
        self.assertEqual(unknown.status_code, 404)
        bad_id = self.client.get("/v1/cad/editor/sessions/not-a-session", headers=self.headers())
        self.assertEqual(bad_id.status_code, 404)

        read_denies = [row for row in self.audit_rows("cad.editor.read") if row["outcome"] == "deny"]
        reasons = {row["detail"].get("reason") for row in read_denies}
        self.assertTrue({"session_not_found", "role"} <= reasons)

    def test_edits_are_allowlisted_and_proxied(self):
        opened = self.open_session()
        self.assertEqual(opened.status_code, 201)
        session_id = opened.json()["sessionId"]
        edit_url = f"/v1/cad/editor/sessions/{session_id}/edits"

        transform = self.client.post(
            edit_url,
            json={"op": "transform", "handles": ["63"], "action": "move", "vector": [10, 0]},
            headers=self.headers(),
        )
        self.assertEqual(transform.status_code, 200)
        self.assertEqual(transform.json()["schema"], CAD_EDITOR_SCHEMA)
        self.assertEqual(transform.json()["sessionId"], session_id)
        self.assertTrue(transform.json()["ok"])
        self.assertEqual(transform.json()["result"], {"handles": ["63"], "action": "move"})
        transform_request = next(
            req for req in self.ocs.requests if req["path"] == "/api/v1/entities/transform"
        )
        self.assertEqual(
            transform_request["body"],
            {"handles": ["63"], "action": "move", "vector": [10.0, 0.0]},
        )

        entities_payload = {
            "op": "create_entities",
            "entities": [
                {"type": "Line", "start": [0, 0], "end": [100, 0], "layer": "FRAME"},
                {"type": "Circle", "center": [80, 30], "radius": 5},
                {"type": "LwPolyline", "vertices": [[0, 0], [100, 0], [100, 60]], "closed": True},
                {"type": "Text", "value": "PAGE-01", "position": [10, 50], "height": 3.0},
            ],
        }
        created = self.client.post(edit_url, json=entities_payload, headers=self.headers())
        self.assertEqual(created.status_code, 200)
        self.assertEqual(created.json()["result"]["handles"], ["H0", "H1", "H2", "H3"])
        create_request = next(req for req in self.ocs.requests if req["path"] == "/api/v1/entities")
        sent_entities = create_request["body"]["entities"]
        self.assertEqual([entity["type"] for entity in sent_entities], ["Line", "Circle", "LwPolyline", "Text"])
        self.assertEqual(sent_entities[0]["layer"], "FRAME")
        self.assertNotIn("command", json.dumps(sent_entities))

        for op in ("undo", "redo"):
            response = self.client.post(edit_url, json={"op": op}, headers=self.headers())
            self.assertEqual(response.status_code, 200, op)
            self.assertEqual(response.json()["result"], {"applied": op})
            self.assertTrue(any(req["path"] == f"/api/v1/{op}" for req in self.ocs.requests))

        invalid_bodies = [
            {"op": "run", "cmd": "LINE 0,0 10,10"},
            {"op": "command", "cmd": "rm -rf /"},
            {"op": "transform", "handles": ["63"], "action": "move", "vector": [1, 2], "path": "/etc/passwd"},
            {"op": "transform", "handles": [], "action": "move", "vector": [1, 2]},
            {"op": "transform", "handles": ["../63"], "action": "move", "vector": [1, 2]},
            {"op": "transform", "handles": ["63"], "action": "scale", "vector": [1, 2]},
            {"op": "transform", "handles": ["63"], "action": "move", "vector": [1, 2, 3]},
            {"op": "transform", "handles": ["63"], "action": "move"},
            {"op": "create_entities", "entities": []},
            {"op": "create_entities", "entities": [{"type": "Arc", "center": [0, 0], "radius": 1}]},
            {"op": "create_entities", "entities": [{"type": "Line", "start": [0, 0], "end": [1, 1], "command": "rm"}]},
            {"op": "create_entities", "entities": [{"type": "Line", "start": [0, 0]}]},
            {"op": "create_entities", "entities": [{"type": "Circle", "center": [0, 0], "radius": -1}]},
            {"op": "create_entities", "entities": [{"type": "LwPolyline", "vertices": [[0, 0]]}]},
            {"op": "create_entities", "entities": [{"type": "Text", "value": "x" * 300, "position": [0, 0], "height": 1}]},
            {"op": "create_entities", "entities": [{"type": "Line", "start": [0, 0], "end": [1, 1], "layer": "../bad"}]},
            {"op": "create_entities", "entities": [{"type": "Circle", "center": [0, 0], "radius": 1}] * 101},
            {"op": "undo", "handles": ["63"]},
            {"op": "undo", "path": "/etc/passwd"},
        ]
        for body in invalid_bodies:
            response = self.client.post(edit_url, json=body, headers=self.headers())
            self.assertEqual(response.status_code, 422, body)
            self.assert_no_secret_leak(response.text)

        unknown = self.client.post(
            f"/v1/cad/editor/sessions/{uuid4()}/edits",
            json={"op": "undo"},
            headers=self.headers(),
        )
        self.assertEqual(unknown.status_code, 404)
        viewer = self.client.post(edit_url, json={"op": "undo"}, headers=self.headers("view-token"))
        self.assertEqual(viewer.status_code, 403)

        edit_allows = [row for row in self.audit_rows("cad.editor.edit") if row["outcome"] == "allow"]
        self.assertEqual([row["detail"].get("op") for row in edit_allows], ["transform", "create_entities", "undo", "redo"])
        edit_denies = [row for row in self.audit_rows("cad.editor.edit") if row["outcome"] == "deny"]
        reasons = {row["detail"].get("reason") for row in edit_denies}
        self.assertTrue({"invalid_edit", "session_not_found", "role"} <= reasons)

    def test_export_writes_new_hashed_artifact_and_close_removes_session(self):
        opened = self.open_session()
        self.assertEqual(opened.status_code, 201)
        session_id = opened.json()["sessionId"]
        export_url = f"/v1/cad/editor/sessions/{session_id}/export"
        self.assertEqual(
            self.client.post(export_url, json={"format": "iges"}, headers=self.headers()).status_code,
            422,
        )
        self.assertEqual(
            self.client.post(
                export_url,
                json={"format": "step", "path": "/tmp/evil.step"},
                headers=self.headers(),
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.post(
                f"/v1/cad/editor/sessions/{uuid4()}/export",
                json={"format": "step"},
                headers=self.headers(),
            ).status_code,
            404,
        )

        exports_dir = self.work_dir / "exports"
        names: set[str] = set()
        for fmt in ("step", "dxf", "dwg"):
            response = self.client.post(export_url, json={"format": fmt}, headers=self.headers())
            self.assertEqual(response.status_code, 201, fmt)
            body = response.json()
            self.assertEqual(body["schema"], CAD_EDITOR_SCHEMA)
            self.assertEqual(body["sessionId"], session_id)
            self.assertEqual(body["format"], fmt)
            self.assertRegex(body["name"], rf"^{session_id}-[0-9a-f]+-[0-9a-f]{{8}}\.{fmt}$")
            self.assertNotIn(str(self.work_dir), body["name"])
            self.assertNotIn("/", body["name"])
            self.assertEqual(body["sourceArtifactSha256"], self.source_sha256)
            self.assertTrue(body["changed"])
            output_path = exports_dir / body["name"]
            self.assertTrue(output_path.is_file())
            data = output_path.read_bytes()
            self.assertEqual(body["bytes"], len(data))
            self.assertEqual(body["sha256"], hashlib.sha256(data).hexdigest())
            self.assertNotEqual(body["sha256"], self.source_sha256)
            self.assert_no_secret_leak(response.text)
            names.add(body["name"])
            save_request = [
                req for req in self.ocs.requests if req["path"] == "/api/v1/save"
            ][-1]
            self.assertEqual(save_request["body"], {"path": str(output_path)})
        self.assertEqual(len(names), 3)
        staged = self.work_dir / "inputs" / f"{session_id}.step"
        self.assertEqual(staged.read_bytes(), ORIGINAL_STEP)

        # Upstream save failure maps to 502 without returning a fake result.
        self.ocs.fail_next_save = True
        failed = self.client.post(export_url, json={"format": "step"}, headers=self.headers())
        self.assertEqual(failed.status_code, 502)
        self.assertEqual(failed.json()["detail"], "CAD editor sidecar request failed")
        self.assertEqual(
            sum(1 for row in self.audit_rows("cad.editor.export") if row["outcome"] == "deny" and row["detail"].get("reason") == "upstream"),
            1,
        )

        closed = self.client.delete(f"/v1/cad/editor/sessions/{session_id}", headers=self.headers())
        self.assertEqual(closed.status_code, 200)
        self.assertEqual(
            closed.json(),
            {"schema": CAD_EDITOR_SCHEMA, "sessionId": session_id, "closed": True},
        )
        self.assertFalse(staged.exists())
        self.assertTrue(any(req["path"] == "/api/v1/new" for req in self.ocs.requests))
        self.assertEqual(
            self.client.get(f"/v1/cad/editor/sessions/{session_id}", headers=self.headers()).status_code,
            404,
        )
        self.assertEqual(
            self.client.delete(f"/v1/cad/editor/sessions/{session_id}", headers=self.headers()).status_code,
            404,
        )
        close_allows = [row for row in self.audit_rows("cad.editor.close") if row["outcome"] == "allow"]
        self.assertEqual(len(close_allows), 1)
        self.assertNotIn(TOKEN, json.dumps(self.store.audits, default=str))
        self.assertNotIn(str(self.work_dir), json.dumps(self.store.audits, default=str))


class CadEditorBridgeConfigTests(unittest.TestCase):
    def test_loopback_url_validation(self):
        for valid in (
            "http://127.0.0.1:8090/api/v1",
            "http://localhost:8090/api/v1/",
            "http://[::1]:8090/api/v1",
            "https://127.0.0.1/api/v1",
        ):
            self.assertIsNone(validate_loopback_editor_url(valid), valid)
        for invalid in (
            None,
            "",
            "http://example.com:8090/api/v1",
            "http://127.0.0.1.evil.test/api/v1",
            "http://user:pass@127.0.0.1:8090/api/v1",
            "ftp://127.0.0.1:8090/api/v1",
            "http://127.0.0.1:8090/api/v2",
            "http://127.0.0.1:8090/other/api/v1",
            "http://127.0.0.1:8090/api/v1?x=1",
            "http://127.0.0.1:8090/api/v1#frag",
            " http://127.0.0.1:8090/api/v1",
            "http://127.0.0.1:99999/api/v1",
        ):
            reason = validate_loopback_editor_url(invalid)
            self.assertIsInstance(reason, str, repr(invalid))
            self.assertTrue(reason)

    def test_from_env_fails_closed_and_repr_hides_token(self):
        disabled = CadEditorBridge.from_env({})
        self.assertFalse(disabled.enabled)
        self.assertEqual(disabled.ready()["reason"], "CAD editor sidecar is not configured")

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            work.mkdir()
            valid_env = {
                ENV_CAD_EDITOR_URL: "http://127.0.0.1:8090/api/v1",
                ENV_CAD_EDITOR_TOKEN: TOKEN,
                ENV_CAD_EDITOR_WORK_DIR: str(work),
            }
            enabled = CadEditorBridge.from_env(valid_env)
            self.assertTrue(enabled.enabled)
            self.assertNotIn(TOKEN, repr(enabled))
            self.assertTrue((work / "inputs").is_dir())
            self.assertTrue((work / "exports").is_dir())

            cases = [
                ({**valid_env, ENV_ENABLE_CAD_EDITOR: "false"}, "disabled"),
                ({key: value for key, value in valid_env.items() if key != ENV_CAD_EDITOR_TOKEN}, "token"),
                ({key: value for key, value in valid_env.items() if key != ENV_CAD_EDITOR_URL}, "URL"),
                ({key: value for key, value in valid_env.items() if key != ENV_CAD_EDITOR_WORK_DIR}, "work directory"),
                ({**valid_env, ENV_CAD_EDITOR_URL: "http://example.com:8090/api/v1"}, "loopback"),
                ({**valid_env, ENV_CAD_EDITOR_URL: "http://127.0.0.1:8090/other"}, "path"),
                ({**valid_env, ENV_CAD_EDITOR_TOKEN: "bad token"}, "token"),
                ({**valid_env, ENV_CAD_EDITOR_WORK_DIR: str(work / "missing")}, "work directory"),
            ]
            for env, expected in cases:
                bridge = CadEditorBridge.from_env(env)
                self.assertFalse(bridge.enabled, env)
                self.assertIn(expected.lower(), bridge.unavailable_reason.lower(), env)
                self.assertNotIn(TOKEN, bridge.unavailable_reason)
                self.assertNotIn("example.com", bridge.unavailable_reason)

            link = Path(tmp) / "link"
            link.symlink_to(work, target_is_directory=True)
            symlink_bridge = CadEditorBridge.from_env({**valid_env, ENV_CAD_EDITOR_WORK_DIR: str(link)})
            self.assertFalse(symlink_bridge.enabled)
            self.assertIn("symlink", symlink_bridge.unavailable_reason)

            bad_inputs = Path(tmp) / "bad-work"
            (bad_inputs / "inputs").mkdir(parents=True)
            (bad_inputs / "inputs").rmdir()
            (bad_inputs / "inputs").symlink_to(work, target_is_directory=True)
            input_bridge = CadEditorBridge.from_env({**valid_env, ENV_CAD_EDITOR_WORK_DIR: str(bad_inputs)})
            self.assertFalse(input_bridge.enabled)
            self.assertIn("symlink", input_bridge.unavailable_reason)

    def test_unreachable_editor_ready_reports_closed_without_leaking_details(self):
        def failing_transport(*_args):
            raise RuntimeError("internal boom with " + TOKEN)

        bridge = CadEditorBridge(
            url="http://127.0.0.1:8090/api/v1",
            token=TOKEN,
            work_dir=tempfile.mkdtemp(),
            transport=failing_transport,
        )
        self.assertTrue(bridge.enabled)
        ready = bridge.ready()
        self.assertEqual(ready["schema"], CAD_EDITOR_SCHEMA)
        self.assertTrue(ready["enabled"])
        self.assertFalse(ready["available"])
        self.assertIsNone(ready["editor_version"])
        self.assertEqual(ready["reason"], "CAD editor sidecar is not reachable")
        self.assertNotIn(TOKEN, json.dumps(ready))
        self.assertNotIn("boom", ready["reason"])

    def test_edit_validation_rejects_non_finite_values(self):
        with self.assertRaises(CadEditorValidationError):
            validate_editor_edit(
                {"op": "transform", "handles": ["63"], "action": "move", "vector": [float("nan"), 0]}
            )
        with self.assertRaises(CadEditorValidationError):
            validate_editor_edit(
                {
                    "op": "create_entities",
                    "entities": [{"type": "Circle", "center": [0, float("inf")], "radius": 1}],
                }
            )

    def test_state_sanitizer_strips_paths_tokens_and_roots(self):
        raw = {
            "documents": [{"id": 1, "path": "/srv/work/part.step", "name": "part.step"}],
            "token": "abc",
            "Authorization": "Bearer abc",
            "note": "saved at /srv/work/part.step",
            "values": [1, 2.5, True, None, float("inf")],
        }
        clean = sanitize_ocs_state(raw, redact_tokens=("/srv/work",))
        self.assertEqual(clean["documents"], [{"id": 1, "name": "part.step"}])
        self.assertNotIn("token", clean)
        self.assertNotIn("Authorization", clean)
        self.assertEqual(clean["note"], "saved at <editor>/part.step")
        self.assertEqual(clean["values"], [1, 2.5, True, None, None])


class ProductionAppEditorWiringTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.work_dir = self.tmp / "editor-work"
        self.work_dir.mkdir()
        self.ocs, thread = start_fake_ocs(work_dir=str(self.work_dir))
        self.addCleanup(stop_fake_ocs, self.ocs, thread)
        self.base_url = f"http://127.0.0.1:{self.ocs.server_address[1]}/api/v1"

        self.store = LocalEditorStore()
        tenant_id = self.store.add_tenant("tenant-a")
        user_id = self.store.add_user("tenant-a", "eng-sub")
        project_id = uuid4()
        self.store.members[(tenant_id, project_id, user_id)] = "engineer"
        self.principal = Principal(
            "eng-sub", "tenant-a", frozenset({"engineer"}), ISSUER, frozenset({str(project_id)})
        )
        self.authenticator = StubOidcAuthenticator({"eng-token": self.principal})
        self.artifact_store = LocalContentAddressedStore(self.tmp / "artifacts")
        jwks_file = self.tmp / "jwks.json"
        jwks_file.write_text('{"keys": []}', encoding="utf-8")
        self.settings = Settings(
            profile="production",
            public_origin="https://app.example.test",
            storage_url="postgresql://db.example.test/aeroforge",
            artifact_store_url="s3://aeroforge-artifacts/runs",
            oidc_issuer=ISSUER,
            oidc_audience="aeroforge",
            oidc_jwks_file=str(jwks_file),
            worker_image="registry.test/aeroforge/runner@sha256:" + "a" * 64,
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

    def headers(self):
        return {
            "Authorization": "Bearer eng-token",
            PROJECT_HEADER: str(next(iter(self.principal.project_ids))),
        }

    def test_production_app_keeps_unverified_bridge_out_until_real_binary_test(self):
        # The bridge routes stay unregistered in the production app until the
        # bridge has been tested against a real OpenCADStudio binary. Setting
        # bridge environment variables must not mount them.
        env = {
            ENV_CAD_EDITOR_URL: self.base_url,
            ENV_CAD_EDITOR_TOKEN: TOKEN,
            ENV_CAD_EDITOR_WORK_DIR: str(self.work_dir),
        }
        with mock.patch.dict(os.environ, env, clear=False):
            app = create_production_app(
                settings=self.settings,
                store=self.store,
                authenticator=self.authenticator,
                artifact_store=self.artifact_store,
                enabled=True,
            )
        client = TestClient(app)
        self.assertEqual(client.get("/health/live").status_code, 200)
        ready = client.get("/v1/cad/editor/ready", headers=self.headers())
        self.assertEqual(ready.status_code, 404)
        session = client.post(
            "/v1/cad/editor/sessions",
            json={"jobId": str(uuid4()), "artifactName": "part.step"},
            headers=self.headers(),
        )
        self.assertEqual(session.status_code, 404)
        self.assertNotIn(TOKEN, ready.text)
        self.assertNotIn(TOKEN, session.text)

    def test_invalid_editor_env_keeps_api_running_without_editor_routes(self):
        env = {
            ENV_CAD_EDITOR_URL: "http://example.com:8090/api/v1",
            ENV_CAD_EDITOR_TOKEN: TOKEN,
            ENV_CAD_EDITOR_WORK_DIR: str(self.work_dir),
        }
        with mock.patch.dict(os.environ, env, clear=False):
            app = create_production_app(
                settings=self.settings,
                store=self.store,
                authenticator=self.authenticator,
                artifact_store=self.artifact_store,
                enabled=True,
            )
        client = TestClient(app)
        self.assertEqual(client.get("/health/live").status_code, 200)
        self.assertEqual(client.get("/v1/cad/editor/ready", headers=self.headers()).status_code, 404)
        self.assertFalse(hasattr(app.state, "cad_editor"))


if __name__ == "__main__":
    unittest.main()
