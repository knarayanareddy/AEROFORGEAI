import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from aeroforge_integration.config import Settings
from aeroforge_integration.engines import EngineRegistry, EngineSpec
from aeroforge_integration.object_store import LocalContentAddressedStore
from aeroforge_integration.oidc import OidcAuthenticator
from aeroforge_integration.postgres_store import PostgresJobStore
from aeroforge_integration.production_api import PROJECT_HEADER, create_production_api_app

DSN = os.getenv("AEROFORGE_TEST_POSTGRES_DSN", "")
if os.getenv("CI") and not DSN:
    raise RuntimeError("AEROFORGE_TEST_POSTGRES_DSN must be set in CI")
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
ISSUER = "https://issuer.example.test"
AUDIENCE = "aeroforge"
WEDGE_REQUEST = {"kind": "wedge", "mach": 5.5, "theta_deg": 10.0, "target_mesh_size_m": 0.04}
PAYLOAD = {"engine": "su2-wedge", "request": WEDGE_REQUEST}


def validate_cad_request(request):
    if not isinstance(request, dict) or set(request) != {"part_id"}:
        raise ValueError("cad request fields do not match")
    part_id = request["part_id"]
    if not isinstance(part_id, str) or not 1 <= len(part_id) <= 64:
        raise ValueError("part_id must be a short string")
    return {"part_id": part_id}


CAD_SPEC = EngineSpec(
    engine_id="cad-step-v1",
    display_name="CAD STEP export",
    version="2.1.0",
    request_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["part_id"],
        "properties": {"part_id": {"type": "string"}},
    },
    request_validator=validate_cad_request,
    runner_entrypoint="example_cad.runner:run",
    runner_command=("python", "-m", "example_cad.runner"),
)


@unittest.skipUnless(DSN, "set AEROFORGE_TEST_POSTGRES_DSN to run real PostgreSQL API tests")
class ProductionApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresJobStore(DSN)
        with cls.store.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("DROP SCHEMA public CASCADE")
                    cur.execute("CREATE SCHEMA public")
        for name in ("001_initial.sql", "002_contract_alignment.sql", "003_generic_engines_and_artifacts.sql", "004_cad_engine.sql"):
            cls.store.migrate(MIGRATIONS / name)
        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.private_key.public_key()))
        public_jwk["kid"] = "api-test-key"
        public_jwk["alg"] = "RS256"
        cls._jwks_dir = tempfile.TemporaryDirectory()
        jwks = Path(cls._jwks_dir.name) / "jwks.json"
        jwks.write_text(json.dumps({"keys": [public_jwk]}), encoding="utf-8")
        cls.authenticator = OidcAuthenticator(issuer=ISSUER, audience=AUDIENCE, jwks_file=jwks)

    @classmethod
    def tearDownClass(cls):
        cls._jwks_dir.cleanup()

    def setUp(self):
        with self.store.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "TRUNCATE audit_events, artifacts, job_events, idempotency_keys, jobs, "
                        "project_members, projects, users, tenants RESTART IDENTITY CASCADE"
                    )
        self.tenant_id = uuid4()
        self.other_tenant_id = uuid4()
        self.project_id = uuid4()
        self.other_project_id = uuid4()
        self.engineer_id = uuid4()
        self.viewer_id = uuid4()
        self.outsider_id = uuid4()
        with self.store.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    for tenant_id, external_subject, name in (
                        (self.tenant_id, "tenant-a", "tenant-a"),
                        (self.other_tenant_id, "tenant-b", "tenant-b"),
                    ):
                        cur.execute(
                            "INSERT INTO tenants(id, external_subject, name) VALUES (%s,%s,%s)",
                            (tenant_id, external_subject, name),
                        )
                    for user_id, tenant_id, subject, roles in (
                        (self.engineer_id, self.tenant_id, "eng-sub", ["engineer"]),
                        (self.viewer_id, self.tenant_id, "view-sub", ["viewer"]),
                        (self.outsider_id, self.other_tenant_id, "out-sub", ["engineer"]),
                    ):
                        cur.execute(
                            "INSERT INTO users(id, tenant_id, subject, roles) VALUES (%s,%s,%s,%s)",
                            (user_id, tenant_id, subject, roles),
                        )
                    cur.execute(
                        "INSERT INTO projects(id, tenant_id, name, created_by) VALUES (%s,%s,%s,%s)",
                        (self.project_id, self.tenant_id, "project-a", self.engineer_id),
                    )
                    cur.execute(
                        "INSERT INTO projects(id, tenant_id, name, created_by) VALUES (%s,%s,%s,%s)",
                        (self.other_project_id, self.other_tenant_id, "project-b", self.outsider_id),
                    )
                    cur.execute(
                        "INSERT INTO project_members(tenant_id, project_id, user_id, role) VALUES (%s,%s,%s,'engineer')",
                        (self.tenant_id, self.project_id, self.engineer_id),
                    )
                    cur.execute(
                        "INSERT INTO project_members(tenant_id, project_id, user_id, role) VALUES (%s,%s,%s,'viewer')",
                        (self.tenant_id, self.project_id, self.viewer_id),
                    )
                    cur.execute(
                        "INSERT INTO project_members(tenant_id, project_id, user_id, role) VALUES (%s,%s,%s,'engineer')",
                        (self.other_tenant_id, self.other_project_id, self.outsider_id),
                    )
        artifact_dir = tempfile.TemporaryDirectory()
        self.addCleanup(artifact_dir.cleanup)
        self.artifact_store = LocalContentAddressedStore(Path(artifact_dir.name))
        self.settings = Settings(
            profile="production",
            public_origin="https://app.example.test",
            max_concurrent_jobs=10,
            rate_limit_per_minute=10_000,
        )
        self.app = create_production_api_app(
            settings=self.settings,
            store=self.store,
            authenticator=self.authenticator,
            artifact_store=self.artifact_store,
        )
        self.client = TestClient(self.app)
        self._token_projects: dict[str, UUID | None] = {}
        self.engineer_token = self.make_token()
        self.viewer_token = self.make_token(subject="view-sub", roles=("viewer",))
        self.outsider_token = self.make_token(
            subject="out-sub", tenant="tenant-b", projects=[self.other_project_id]
        )

    def make_token(self, *, subject="eng-sub", tenant="tenant-a", roles=("engineer",), projects=None, **overrides):
        issued = int(time.time())
        project_list = [self.project_id] if projects is None else projects
        claims = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": subject,
            "tenant_id": tenant,
            "roles": list(roles),
            "project_ids": [str(item) for item in project_list],
            "iat": issued,
            "exp": issued + 600,
        }
        claims.update(overrides)
        token = jwt.encode(claims, self.private_key, algorithm="RS256", headers={"kid": "api-test-key"})
        self._token_projects[token] = project_list[0] if len(project_list) == 1 else None
        return token

    def headers(self, token=None, idempotency_key=None, project_id=None):
        selected = token or self.engineer_token
        scope = project_id or self._token_projects.get(selected) or self.project_id
        result = {
            "Authorization": f"Bearer {selected}",
            PROJECT_HEADER: str(scope),
        }
        if idempotency_key is not None:
            result["Idempotency-Key"] = idempotency_key
        return result

    @staticmethod
    def new_key():
        return uuid4().hex * 2

    def submit(self, *, token=None, payload=None, key=None, client=None, project_id=None):
        body = PAYLOAD if payload is None else payload
        return (client or self.client).post(
            "/v1/jobs",
            json=body,
            headers=self.headers(token, self.new_key() if key is None else key, project_id),
        )

    def cancel(self, job_id, *, token=None, client=None):
        return (client or self.client).post(
            f"/v1/jobs/{job_id}/cancel",
            headers=self.headers(token),
        )

    def events(self, job_id, *, token=None, headers=None, client=None):
        merged = self.headers(token)
        if headers:
            merged.update(headers)
        return (client or self.client).get(
            f"/v1/jobs/{job_id}/events",
            headers=merged,
        )

    def audit_rows(self):
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT actor_subject, action, outcome, subject, detail FROM audit_events ORDER BY sequence")
            return [dict(row) for row in cur.fetchall()]

    def register_artifact(self, job_id, name, data, media_type, *, expires_at=None):
        stored = self.artifact_store.put(data, media_type=media_type)
        metadata = self.store.register_artifact(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            job_id=job_id,
            name=name,
            object_key=stored.object_key,
            sha256=stored.sha256,
            bytes=stored.bytes,
            media_type=media_type,
            manifest_json={"path": name},
            expires_at=expires_at,
        )
        return stored, metadata

    def test_authentication_and_provisioning_fail_closed(self):
        self.assertEqual(self.client.get("/health/live").status_code, 200)
        self.assertEqual(self.client.get("/health/ready").status_code, 503)
        response = self.client.post(
            "/v1/jobs",
            json=PAYLOAD,
            headers={"Idempotency-Key": self.new_key()},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers.get("www-authenticate"), "Bearer")
        response = self.client.post(
            "/v1/jobs",
            json=PAYLOAD,
            headers={"Authorization": "Bearer not.a.jwt", "Idempotency-Key": self.new_key()},
        )
        self.assertEqual(response.status_code, 401)
        wrong_audience = self.make_token(aud="another-audience")
        self.assertEqual(self.submit(token=wrong_audience).status_code, 401)
        unknown_tenant = self.make_token(tenant="tenant-missing")
        self.assertEqual(self.submit(token=unknown_tenant).status_code, 403)
        unknown_user = self.make_token(subject="nobody")
        self.assertEqual(self.submit(token=unknown_user).status_code, 403)
        self.assertEqual(self.submit(token=self.viewer_token).status_code, 403)
        viewer_as_engineer = self.make_token(subject="view-sub", roles=("engineer",))
        self.assertEqual(self.submit(token=viewer_as_engineer).status_code, 403)
        missing_scope = self.client.post(
            "/v1/jobs",
            json=PAYLOAD,
            headers={"Authorization": f"Bearer {self.engineer_token}", "Idempotency-Key": self.new_key()},
        )
        self.assertEqual(missing_scope.status_code, 400)
        self.assertIn(PROJECT_HEADER, missing_scope.json()["detail"])
        malformed_scope = self.submit(project_id="not-a-uuid")
        self.assertEqual(malformed_scope.status_code, 400)
        mismatched_scope = self.submit(project_id=self.other_project_id)
        self.assertEqual(mismatched_scope.status_code, 403)
        no_project = self.make_token(projects=[])
        self.assertEqual(self.submit(token=no_project).status_code, 403)
        two_projects = self.make_token(projects=[self.project_id, uuid4()])
        self.assertEqual(self.submit(token=two_projects).status_code, 403)
        submit_deny_reasons = [
            row["detail"].get("reason")
            for row in self.audit_rows()
            if row["action"] == "job.submit" and row["outcome"] == "deny"
        ]
        self.assertIn("membership", submit_deny_reasons)
        self.assertIn("project_header", submit_deny_reasons)
        self.assertIn("project_header_mismatch", submit_deny_reasons)
        self.assertIn("project_scope", submit_deny_reasons)
        self.assertEqual(
            self.client.get("/v1/jobs/not-a-uuid", headers=self.headers()).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(f"/v1/jobs/{uuid4()}", headers=self.headers()).status_code,
            404,
        )
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) AS count FROM jobs")
            self.assertEqual(cur.fetchone()["count"], 0)

    def test_cad_intent_requires_oidc_project_role_and_membership(self):
        prompt = "make a 2D wedge with a 11 degree ramp"
        no_auth = self.client.post("/v1/cad/intent", json={"prompt": prompt})
        self.assertEqual(no_auth.status_code, 401)
        self.assertEqual(no_auth.headers.get("www-authenticate"), "Bearer")

        missing_scope = self.client.post(
            "/v1/cad/intent",
            json={"prompt": prompt},
            headers={"Authorization": f"Bearer {self.engineer_token}"},
        )
        self.assertEqual(missing_scope.status_code, 400)
        self.assertIn(PROJECT_HEADER, missing_scope.json()["detail"])

        viewer = self.client.post(
            "/v1/cad/intent",
            json={"prompt": prompt},
            headers=self.headers(self.viewer_token),
        )
        self.assertEqual(viewer.status_code, 403)
        self.assertEqual(viewer.json()["detail"], "role authorization failed")

        viewer_as_engineer = self.make_token(subject="view-sub", roles=("engineer",))
        viewer_membership = self.client.post(
            "/v1/cad/intent",
            json={"prompt": prompt},
            headers=self.headers(viewer_as_engineer),
        )
        self.assertEqual(viewer_membership.status_code, 403)
        self.assertIn("engineer/admin member", viewer_membership.json()["detail"])

        mismatch = self.client.post(
            "/v1/cad/intent",
            json={"prompt": prompt},
            headers=self.headers(project_id=self.other_project_id),
        )
        self.assertEqual(mismatch.status_code, 403)
        self.assertIn(PROJECT_HEADER, mismatch.json()["detail"])

        outsider = self.client.post(
            "/v1/cad/intent",
            json={"prompt": prompt},
            headers=self.headers(self.outsider_token, project_id=self.project_id),
        )
        self.assertEqual(outsider.status_code, 403)

        no_project = self.make_token(projects=[])
        two_projects = self.make_token(projects=[self.project_id, uuid4()])
        for token in (no_project, two_projects):
            response = self.client.post(
                "/v1/cad/intent",
                json={"prompt": prompt},
                headers=self.headers(token),
            )
            self.assertEqual(response.status_code, 403)
            self.assertIn("exactly one project", response.json()["detail"])

        success = self.client.post(
            "/v1/cad/intent",
            json={"prompt": prompt},
            headers=self.headers(),
        )
        self.assertEqual(success.status_code, 200)
        body = success.json()
        self.assertEqual(body["schema"], "aeroforge.cad-intent.v1")
        self.assertEqual(body["request"]["schema"], "aeroforge.cad-request.v1")
        self.assertEqual(body["request"]["template"], "wedge-2d")
        self.assertEqual(body["request"]["parameters"]["theta_deg"], 11.0)

        invalid = self.client.post(
            "/v1/cad/intent",
            json={"prompt": "make a cup of coffee"},
            headers=self.headers(),
        )
        self.assertEqual(invalid.status_code, 422)
        extra_field = self.client.post(
            "/v1/cad/intent",
            json={"prompt": prompt, "extra": True},
            headers=self.headers(),
        )
        self.assertEqual(extra_field.status_code, 422)

        intent_audit = [row for row in self.audit_rows() if row["action"] == "cad.intent.parse"]
        deny_reasons = {
            row["detail"].get("reason") for row in intent_audit if row["outcome"] == "deny"
        }
        self.assertTrue({"project_header", "project_scope", "project_header_mismatch", "role", "membership", "invalid_prompt"} <= deny_reasons)
        allow_rows = [row for row in intent_audit if row["outcome"] == "allow"]
        self.assertEqual(len(allow_rows), 1)
        self.assertEqual(allow_rows[0]["detail"], {"template": "wedge-2d"})
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) AS count FROM jobs")
            self.assertEqual(cur.fetchone()["count"], 0)

    def test_submit_replay_conflict_and_audit(self):
        key = self.new_key()
        first = self.submit(key=key)
        self.assertEqual(first.status_code, 202)
        receipt = first.json()
        self.assertEqual(set(receipt), {"id", "status", "events_url"})
        self.assertEqual(receipt["status"], "queued")
        self.assertEqual(receipt["events_url"], f"/v1/jobs/{receipt['id']}/events")
        job_id = UUID(receipt["id"])
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT engine, status, request_json, submitted_by, project_id FROM jobs WHERE id=%s",
                (job_id,),
            )
            row = dict(cur.fetchone())
        self.assertEqual(row["engine"], "su2-wedge")
        self.assertEqual(row["status"], "queued")
        self.assertEqual(row["request_json"], WEDGE_REQUEST)
        self.assertEqual(row["submitted_by"], self.engineer_id)
        self.assertEqual(row["project_id"], self.project_id)

        replay = self.submit(key=key)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.headers.get("idempotency-replayed"), "true")
        self.assertEqual(replay.json()["id"], receipt["id"])
        self.assertEqual(
            self.submit(key=key, payload={**PAYLOAD, "request": {**WEDGE_REQUEST, "mach": 6.0}}).status_code,
            409,
        )
        self.assertEqual(self.submit(key="not-a-hash").status_code, 400)
        self.assertEqual(self.submit(payload={**PAYLOAD, "extra": 1}).status_code, 422)
        self.assertEqual(
            self.submit(payload={**PAYLOAD, "request": {**WEDGE_REQUEST, "theta_deg": 0}}).status_code,
            422,
        )
        self.assertEqual(
            self.submit(payload={"kind": "wedge", "mach": 5.5, "theta_deg": 10.0}).status_code,
            422,
        )
        self.assertEqual(
            self.submit(payload={"engine": "su2-wedge", "request": WEDGE_REQUEST, "command": "rm"}).status_code,
            422,
        )
        self.assertEqual(
            self.submit(payload={"engine": "unregistered-engine", "request": WEDGE_REQUEST}).status_code,
            422,
        )
        self.assertEqual(
            self.submit(payload={"engine": "Bad Engine", "request": WEDGE_REQUEST}).status_code,
            422,
        )
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) AS count FROM jobs")
            self.assertEqual(cur.fetchone()["count"], 1)

        rows = [row for row in self.audit_rows() if row["action"] == "job.submit"]
        self.assertTrue(all(row["actor_subject"] == "eng-sub" for row in rows))
        allows = [row for row in rows if row["outcome"] == "allow"]
        self.assertEqual([row["subject"] for row in allows], [receipt["id"], receipt["id"]])
        self.assertFalse(allows[0]["detail"]["replayed"])
        self.assertTrue(allows[1]["detail"]["replayed"])
        denies = [row for row in rows if row["outcome"] == "deny"]
        deny_reasons = [row["detail"].get("reason") for row in denies]
        self.assertIn("idempotency_conflict", deny_reasons)
        self.assertIn("invalid_request", deny_reasons)
        self.assertIn("engine", deny_reasons)

    def test_registered_custom_engine_uses_generic_schema_and_registry_validation(self):
        custom_app = create_production_api_app(
            settings=self.settings,
            store=self.store,
            authenticator=self.authenticator,
            artifact_store=self.artifact_store,
            registry=EngineRegistry((CAD_SPEC,)),
        )
        client = TestClient(custom_app)
        payload = {"engine": "cad-step-v1", "request": {"part_id": "wing-01"}}
        response = self.submit(payload=payload, client=client)
        self.assertEqual(response.status_code, 202)
        job_id = UUID(response.json()["id"])
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT engine, request_json FROM jobs WHERE id=%s", (job_id,))
            row = dict(cur.fetchone())
        self.assertEqual(row["engine"], "cad-step-v1")
        self.assertEqual(row["request_json"], {"part_id": "wing-01"})
        state = client.get(f"/v1/jobs/{job_id}", headers=self.headers())
        self.assertEqual(state.status_code, 200)
        self.assertEqual(state.json()["engine"], "cad-step-v1")
        self.assertEqual(state.json()["request"], {"part_id": "wing-01"})
        invalid = self.submit(
            payload={"engine": "cad-step-v1", "request": {"part_id": "wing", "command": "rm"}},
            client=client,
        )
        self.assertEqual(invalid.status_code, 422)
        self.assertIn("invalid job request", invalid.json()["detail"])
        unregistered = self.submit(payload=PAYLOAD, client=client)
        self.assertEqual(unregistered.status_code, 422)
        self.assertEqual(unregistered.json()["detail"], "engine is not registered")
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) AS count FROM jobs")
            self.assertEqual(cur.fetchone()["count"], 1)
        deny_reasons = [
            row["detail"].get("reason")
            for row in self.audit_rows()
            if row["action"] == "job.submit" and row["outcome"] == "deny"
        ]
        self.assertIn("invalid_request", deny_reasons)
        self.assertIn("engine", deny_reasons)

    def test_capacity_and_queued_cancel(self):
        capacity_app = create_production_api_app(
            settings=Settings(
                profile="production",
                public_origin="https://app.example.test",
                max_concurrent_jobs=1,
                rate_limit_per_minute=10_000,
            ),
            store=self.store,
            authenticator=self.authenticator,
            artifact_store=self.artifact_store,
        )
        client = TestClient(capacity_app)
        first = self.submit(client=client)
        self.assertEqual(first.status_code, 202)
        job_id = first.json()["id"]
        second = self.submit(client=client)
        self.assertEqual(second.status_code, 429)
        denies = [row for row in self.audit_rows() if row["action"] == "job.submit" and row["outcome"] == "deny"]
        self.assertIn("capacity", [row["detail"].get("reason") for row in denies])

        cancelled = self.cancel(job_id, client=client)
        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(cancelled.json(), {"id": job_id, "status": "cancelled"})
        state = client.get(f"/v1/jobs/{job_id}", headers=self.headers())
        self.assertEqual(state.status_code, 200)
        self.assertEqual(state.json()["status"], "cancelled")
        self.assertIsNone(state.json()["error"])
        events = self.events(job_id, client=client)
        self.assertEqual(events.status_code, 200)
        self.assertIn("event: queued", events.text)
        self.assertIn("event: cancelled", events.text)
        self.assertEqual(self.submit(client=client).status_code, 202)

    def test_get_job_authorization_and_contract_state(self):
        receipt = self.submit().json()
        job_id = receipt["id"]
        state = self.client.get(f"/v1/jobs/{job_id}", headers=self.headers())
        self.assertEqual(state.status_code, 200)
        body = state.json()
        self.assertEqual(set(body), {"id", "status", "engine", "request", "created", "updated", "error"})
        self.assertEqual(body["id"], job_id)
        self.assertEqual(body["status"], "queued")
        self.assertEqual(body["engine"], "su2-wedge")
        self.assertEqual(body["request"], WEDGE_REQUEST)
        self.assertIsInstance(body["created"], float)
        self.assertIsInstance(body["updated"], float)
        self.assertIsNone(body["error"])

        viewer_state = self.client.get(f"/v1/jobs/{job_id}", headers=self.headers(self.viewer_token))
        self.assertEqual(viewer_state.status_code, 200)
        self.assertEqual(viewer_state.json(), body)

        other_project_token = self.make_token(projects=[uuid4()])
        denied = self.client.get(f"/v1/jobs/{job_id}", headers=self.headers(other_project_token))
        self.assertEqual(denied.status_code, 404)
        cross_tenant = self.client.get(f"/v1/jobs/{job_id}", headers=self.headers(self.outsider_token))
        self.assertEqual(cross_tenant.status_code, 404)
        wrong_scope = self.client.get(
            f"/v1/jobs/{job_id}",
            headers=self.headers(project_id=self.other_project_id),
        )
        self.assertEqual(wrong_scope.status_code, 404)
        missing_scope = self.client.get(
            f"/v1/jobs/{job_id}",
            headers={"Authorization": f"Bearer {self.engineer_token}"},
        )
        self.assertEqual(missing_scope.status_code, 400)
        rows = self.audit_rows()
        self.assertTrue(any(row["action"] == "job.read" and row["outcome"] == "allow" for row in rows))
        self.assertEqual(
            sum(1 for row in rows if row["action"] == "job.read" and row["outcome"] == "deny"),
            4,
        )
        self.assertIn(
            "project_header",
            [row["detail"].get("reason") for row in rows if row["action"] == "job.read" and row["outcome"] == "deny"],
        )

    def test_cancel_running_and_terminal_rules(self):
        receipt = self.submit().json()
        job_id = UUID(receipt["id"])
        claimed = self.store.claim_next("worker-a")
        self.assertEqual(claimed["id"], job_id)
        self.assertEqual(claimed["status"], "running")

        viewer_cancel = self.cancel(receipt["id"], token=self.viewer_token)
        self.assertEqual(viewer_cancel.status_code, 403)
        viewer_as_engineer = self.make_token(subject="view-sub", roles=("engineer",))
        membership_cancel = self.cancel(receipt["id"], token=viewer_as_engineer)
        self.assertEqual(membership_cancel.status_code, 403)
        wrong_scope = self.cancel(receipt["id"], token=self.make_token(projects=[uuid4()]))
        self.assertEqual(wrong_scope.status_code, 404)

        running_cancel = self.cancel(receipt["id"])
        self.assertEqual(running_cancel.status_code, 200)
        self.assertEqual(running_cancel.json(), {"id": receipt["id"], "status": "cancelling"})
        self.assertTrue(self.store.is_cancel_requested(job_id, "worker-a"))
        self.assertTrue(self.store.transition(job_id, "worker-a", "cancelled"))
        terminal_cancel = self.cancel(receipt["id"])
        self.assertEqual(terminal_cancel.status_code, 200)
        self.assertEqual(terminal_cancel.json(), {"id": receipt["id"], "status": "cancelled"})
        self.assertEqual(
            self.client.get(f"/v1/jobs/{receipt['id']}", headers=self.headers()).json()["status"],
            "cancelled",
        )
        self.assertEqual(self.cancel(str(uuid4())).status_code, 404)
        rows = self.audit_rows()
        cancel_rows = [row for row in rows if row["action"] == "job.cancel"]
        self.assertTrue(any(row["outcome"] == "allow" and row["detail"].get("status") == "cancelling" for row in cancel_rows))
        self.assertTrue(any(row["outcome"] == "deny" and row["detail"].get("reason") == "role" for row in cancel_rows))
        self.assertTrue(any(row["outcome"] == "deny" and row["detail"].get("reason") == "membership" for row in cancel_rows))

    def test_sse_replay_and_resume(self):
        receipt = self.submit().json()
        job_id = receipt["id"]
        self.assertEqual(self.cancel(job_id).status_code, 200)
        full = self.events(job_id)
        self.assertEqual(full.status_code, 200)
        self.assertTrue(full.headers["content-type"].startswith("text/event-stream"))
        queued_frame = "id: 1\nevent: queued\ndata: {}\n\n"
        cancelled_frame = 'id: 2\nevent: cancelled\ndata: {"status":"cancelled"}\n\n'
        self.assertIn(queued_frame, full.text)
        self.assertIn(cancelled_frame, full.text)
        self.assertLess(full.text.index(queued_frame), full.text.index(cancelled_frame))

        resumed_header = self.events(job_id, headers={"Last-Event-ID": "1"})
        self.assertEqual(resumed_header.status_code, 200)
        self.assertNotIn("event: queued", resumed_header.text)
        self.assertIn(cancelled_frame, resumed_header.text)
        resumed_query = self.client.get(
            f"/v1/jobs/{job_id}/events?last_event_id=1",
            headers=self.headers(),
        )
        self.assertEqual(resumed_query.status_code, 200)
        self.assertNotIn("event: queued", resumed_query.text)
        self.assertIn(cancelled_frame, resumed_query.text)
        self.assertEqual(self.events(job_id, headers={"Last-Event-ID": "abc"}).status_code, 400)
        self.assertEqual(
            self.client.get(f"/v1/jobs/{job_id}/events?last_event_id=-1", headers=self.headers()).status_code,
            400,
        )
        self.assertEqual(self.events(job_id, token=self.viewer_token).status_code, 200)
        outsider = self.events(job_id, token=self.outsider_token)
        self.assertEqual(outsider.status_code, 404)
        rows = self.audit_rows()
        self.assertTrue(any(row["action"] == "job.events" and row["outcome"] == "deny" for row in rows))

    def test_artifact_download_and_verification(self):
        receipt = self.submit().json()
        job_id = UUID(receipt["id"])
        self.store.claim_next("worker-a")
        manifest = b'{"case":"wedge"}'
        zip_bytes = b"PK\x03\x04bundle"
        zip_sha = hashlib.sha256(zip_bytes).hexdigest()
        sidecar = f"{zip_sha}  aeroforge-run.zip\n".encode("ascii")
        log_bytes = b"log line\n"
        model_bytes = b"ISO-10303-21;...\n"
        manifest_meta, _ = self.register_artifact(job_id, "manifest.json", manifest, "application/json")
        self.register_artifact(job_id, "aeroforge-run.zip", zip_bytes, "application/zip")
        self.register_artifact(job_id, "aeroforge-run.zip.sha256", sidecar, "text/plain")
        self.register_artifact(job_id, "api-runner.log", log_bytes, "text/plain")
        self.register_artifact(job_id, "model.step", model_bytes, "model/step")
        artifact_descriptors = [
            {"name": "manifest.json", "media_type": "application/json", "bytes": len(manifest), "sha256": manifest_meta.sha256},
            {"name": "aeroforge-run.zip", "media_type": "application/zip", "bytes": len(zip_bytes), "sha256": zip_sha},
            {"name": "aeroforge-run.zip.sha256", "media_type": "text/plain", "bytes": len(sidecar), "sha256": hashlib.sha256(sidecar).hexdigest()},
            {"name": "api-runner.log", "media_type": "text/plain", "bytes": len(log_bytes), "sha256": hashlib.sha256(log_bytes).hexdigest()},
            {"name": "model.step", "media_type": "model/step", "bytes": len(model_bytes), "sha256": hashlib.sha256(model_bytes).hexdigest()},
        ]
        self.store.append_event(
            job_id,
            "artifacts",
            {"manifest": "manifest.json", "artifacts": artifact_descriptors},
        )
        self.assertTrue(self.store.transition(job_id, "worker-a", "succeeded"))

        manifest_response = self.client.get(
            f"/v1/jobs/{receipt['id']}/artifacts/manifest.json",
            headers=self.headers(self.viewer_token),
        )
        self.assertEqual(manifest_response.status_code, 200)
        self.assertEqual(manifest_response.content, manifest)
        self.assertEqual(manifest_response.headers.get("x-artifact-sha256"), manifest_meta.sha256)
        self.assertIn(manifest_meta.sha256, manifest_response.headers.get("etag", ""))
        self.assertIn("manifest.json", manifest_response.headers.get("content-disposition", ""))
        self.assertTrue(manifest_response.headers["content-type"].startswith("application/json"))

        zip_response = self.client.get(
            f"/v1/jobs/{receipt['id']}/artifacts/aeroforge-run.zip",
            headers=self.headers(),
        )
        self.assertEqual(zip_response.status_code, 200)
        self.assertEqual(zip_response.content, zip_bytes)
        self.assertEqual(zip_response.headers.get("x-artifact-sha256"), zip_sha)
        log_response = self.client.get(
            f"/v1/jobs/{receipt['id']}/artifacts/api-runner.log",
            headers=self.headers(),
        )
        self.assertEqual(log_response.status_code, 200)
        self.assertEqual(log_response.content, log_bytes)
        step_response = self.client.get(
            f"/v1/jobs/{receipt['id']}/artifacts/model.step",
            headers=self.headers(),
        )
        self.assertEqual(step_response.status_code, 200)
        self.assertEqual(step_response.content, model_bytes)
        self.assertTrue(step_response.headers["content-type"].startswith("model/step"))
        self.assertEqual(
            step_response.headers.get("x-artifact-sha256"),
            hashlib.sha256(model_bytes).hexdigest(),
        )

        self.assertEqual(
            self.client.get(
                f"/v1/jobs/{receipt['id']}/artifacts/secret.txt",
                headers=self.headers(),
            ).status_code,
            404,
        )
        traversal = self.client.get(
            f"/v1/jobs/{receipt['id']}/artifacts/..%2F..%2Fetc%2Fpasswd",
            headers=self.headers(),
        )
        self.assertIn(traversal.status_code, (404, 422))
        self.assertEqual(
            self.client.get(
                f"/v1/jobs/{receipt['id']}/artifacts/manifest.json",
                headers=self.headers(self.outsider_token),
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(
                f"/v1/jobs/{receipt['id']}/artifacts/manifest.json",
                headers=self.headers(self.make_token(projects=[uuid4()])),
            ).status_code,
            404,
        )

        events = self.events(receipt["id"])
        self.assertEqual(events.status_code, 200)
        self.assertIn("event: artifacts", events.text)
        self.assertIn(f'"sha256":"{zip_sha}"', events.text)
        self.assertIn('"name":"model.step"', events.text)
        self.assertIn("event: succeeded", events.text)

        queued_receipt = self.submit().json()
        self.assertEqual(
            self.client.get(
                f"/v1/jobs/{queued_receipt['id']}/artifacts/manifest.json",
                headers=self.headers(),
            ).status_code,
            404,
        )
        self.assertEqual(self.cancel(queued_receipt["id"]).status_code, 200)

        second_receipt = self.submit().json()
        second_id = UUID(second_receipt["id"])
        self.store.claim_next("worker-a")
        second_report = b"second report\n"
        self.register_artifact(second_id, "report.json", second_report, "application/json")
        self.assertTrue(self.store.transition(second_id, "worker-a", "succeeded"))
        second_response = self.client.get(
            f"/v1/jobs/{second_receipt['id']}/artifacts/report.json",
            headers=self.headers(),
        )
        self.assertEqual(second_response.status_code, 200)
        self.assertEqual(second_response.content, second_report)
        missing = self.client.get(
            f"/v1/jobs/{second_receipt['id']}/artifacts/not-present.json",
            headers=self.headers(),
        )
        self.assertEqual(missing.status_code, 404)

        third_receipt = self.submit().json()
        third_id = UUID(third_receipt["id"])
        self.store.claim_next("worker-a")
        self.register_artifact(
            third_id,
            "manifest.json",
            b"expired",
            "application/json",
            expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        )
        self.assertTrue(self.store.transition(third_id, "worker-a", "succeeded"))
        self.assertEqual(
            self.client.get(
                f"/v1/jobs/{third_receipt['id']}/artifacts/manifest.json",
                headers=self.headers(),
            ).status_code,
            404,
        )
        artifact_denies = [
            row for row in self.audit_rows() if row["action"] == "artifact.download" and row["outcome"] == "deny"
        ]
        self.assertTrue(any(row["detail"].get("reason") == "not_found_or_expired" for row in artifact_denies))
        self.assertTrue(any(row["detail"].get("reason") == "job_not_succeeded" for row in artifact_denies))


if __name__ == "__main__":
    unittest.main()
