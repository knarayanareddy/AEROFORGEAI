import hashlib
import json
import os
from pathlib import Path
import threading
import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from aeroforge_integration.postgres_store import (
    CONTRACT_EVENTS,
    JobCapacityExceeded,
    PostgresJobStore,
)

DSN = os.getenv("AEROFORGE_TEST_POSTGRES_DSN", "")
if os.getenv("CI") and not DSN:
    raise RuntimeError("AEROFORGE_TEST_POSTGRES_DSN must be set in CI")
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
WEDGE_REQUEST = {"kind": "wedge", "mach": 5.5, "theta_deg": 10.0, "target_mesh_size_m": 0.04}


@unittest.skipUnless(DSN, "set AEROFORGE_TEST_POSTGRES_DSN to run real PostgreSQL store tests")
class PostgresJobStoreTests(unittest.TestCase):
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
                    for tenant_id, name in ((self.tenant_id, "tenant-a"), (self.other_tenant_id, "tenant-b")):
                        cur.execute(
                            "INSERT INTO tenants(id, external_subject, name) VALUES (%s,%s,%s)",
                            (tenant_id, f"ext-{name}", name),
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

    def submit_job(self, *, tenant_id=None, project_id=None, user_id=None, request=None, idempotency_key=None, engine="su2-wedge"):
        payload = WEDGE_REQUEST if request is None else request
        request_sha256 = hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode("utf-8")).hexdigest()
        key = idempotency_key or hashlib.sha256(f"idem-{uuid4()}".encode("utf-8")).hexdigest()
        return self.store.submit(
            tenant_id=tenant_id or self.tenant_id,
            project_id=project_id or self.project_id,
            user_id=user_id or self.engineer_id,
            engine=engine,
            request=payload,
            idempotency_key=key,
            request_sha256=request_sha256,
        )

    def events_for(self, job_id):
        return self.store.events_since(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            job_id=job_id,
            user_id=self.engineer_id,
        )

    def test_submit_replay_and_contract_shape(self):
        key = hashlib.sha256(b"idem-replay").hexdigest()
        receipt = self.submit_job(idempotency_key=key)
        replay = self.submit_job(idempotency_key=key)
        self.assertEqual(replay.id, receipt.id)
        self.assertFalse(receipt.replayed)
        self.assertTrue(replay.replayed)
        self.assertEqual(receipt.status, "queued")
        self.assertEqual(receipt.events_url, f"/v1/jobs/{receipt.id}/events")
        with self.assertRaises(ValueError):
            self.submit_job(idempotency_key=key, request={**WEDGE_REQUEST, "mach": 6.0})

        state = self.store.get_authorized_job(
            tenant_id=self.tenant_id, job_id=receipt.id, user_id=self.engineer_id,
        )
        self.assertEqual(set(state), {"id", "status", "engine", "request", "created", "updated", "error"})
        self.assertEqual(state["id"], str(receipt.id))
        self.assertEqual(state["status"], "queued")
        self.assertEqual(state["engine"], "su2-wedge")
        self.assertEqual(state["request"], WEDGE_REQUEST)
        self.assertIsInstance(state["created"], float)
        self.assertIsInstance(state["updated"], float)
        self.assertGreaterEqual(state["updated"], state["created"])
        self.assertIsNone(state["error"])

        project_state = self.store.get_authorized(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            job_id=receipt.id,
            user_id=self.viewer_id,
        )
        self.assertEqual(project_state, state)

        events = self.events_for(receipt.id)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["id"], 1)
        self.assertEqual(events[0]["event"], "queued")
        self.assertEqual(events[0]["data"], {})
        self.assertIsInstance(events[0]["created"], float)
        self.assertEqual(self.store.count_active_jobs(self.tenant_id), 1)

    def test_registry_engine_ids_are_stored_and_malformed_ids_are_rejected(self):
        receipt = self.submit_job(engine="cad-step-v1", request={"part_id": "wing-01"})
        state = self.store.get_authorized_job(
            tenant_id=self.tenant_id, job_id=receipt.id, user_id=self.engineer_id,
        )
        self.assertEqual(state["engine"], "cad-step-v1")
        self.assertEqual(state["request"], {"part_id": "wing-01"})
        with self.assertRaisesRegex(ValueError, "engine id is invalid"):
            self.submit_job(engine="Bad Engine")
        self.assertEqual(self.store.claim_next("worker-a")["engine"], "cad-step-v1")

    def test_submit_capacity_limit_is_enforced_and_released(self):
        first = self.submit_job()
        with self.assertRaises(JobCapacityExceeded):
            self.store.submit(
                tenant_id=self.tenant_id,
                project_id=self.project_id,
                user_id=self.engineer_id,
                engine="su2-wedge",
                request=WEDGE_REQUEST,
                idempotency_key=hashlib.sha256(b"capacity-second").hexdigest(),
                request_sha256=hashlib.sha256(b"capacity-second-request").hexdigest(),
                max_active_jobs=1,
            )
        self.assertEqual(self.store.count_active_jobs(self.tenant_id), 1)
        self.assertEqual(
            self.store.request_cancel(
                tenant_id=self.tenant_id, project_id=self.project_id, job_id=first.id, user_id=self.engineer_id,
            ),
            {"id": str(first.id), "status": "cancelled"},
        )
        second = self.store.submit(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            user_id=self.engineer_id,
            engine="su2-wedge",
            request=WEDGE_REQUEST,
            idempotency_key=hashlib.sha256(b"capacity-third").hexdigest(),
            request_sha256=hashlib.sha256(b"capacity-third-request").hexdigest(),
            max_active_jobs=1,
        )
        self.assertNotEqual(second.id, first.id)

    def test_cross_tenant_and_role_checks(self):
        receipt = self.submit_job()
        self.assertIsNone(self.store.get_authorized_job(
            tenant_id=self.other_tenant_id, job_id=receipt.id, user_id=self.outsider_id,
        ))
        self.assertIsNone(self.store.get_authorized_job(
            tenant_id=self.tenant_id, job_id=receipt.id, user_id=self.outsider_id,
        ))
        self.assertIsNone(self.store.get_authorized(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            job_id=receipt.id,
            user_id=self.outsider_id,
        ))
        self.assertEqual(self.store.events_since(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            job_id=receipt.id,
            user_id=self.outsider_id,
        ), [])
        self.assertEqual(self.store.count_active_jobs(self.other_tenant_id), 0)
        self.assertIsNone(self.store.request_cancel(
            tenant_id=self.tenant_id, project_id=self.project_id, job_id=receipt.id, user_id=self.viewer_id,
        ))
        self.assertIsNone(self.store.request_cancel(
            tenant_id=self.other_tenant_id,
            project_id=self.other_project_id,
            job_id=receipt.id,
            user_id=self.outsider_id,
        ))
        cancelled = self.store.request_cancel(
            tenant_id=self.tenant_id, project_id=self.project_id, job_id=receipt.id, user_id=self.engineer_id,
        )
        self.assertEqual(cancelled, {"id": str(receipt.id), "status": "cancelled"})
        state = self.store.get_authorized_job(
            tenant_id=self.tenant_id, job_id=receipt.id, user_id=self.engineer_id,
        )
        self.assertEqual(state["status"], "cancelled")
        self.assertIsNone(state["error"])
        self.assertEqual([e["event"] for e in self.events_for(receipt.id)], ["queued", "cancelled"])
        self.assertEqual(self.store.count_active_jobs(self.tenant_id), 0)
        self.assertEqual(
            self.store.request_cancel(
                tenant_id=self.tenant_id, project_id=self.project_id, job_id=receipt.id, user_id=self.engineer_id,
            ),
            {"id": str(receipt.id), "status": "cancelled"},
        )

    def test_running_cancel_flag_and_transition_guard(self):
        receipt = self.submit_job()
        claimed = self.store.claim_next("worker-a")
        self.assertEqual(claimed["id"], receipt.id)
        self.assertEqual(claimed["status"], "running")
        self.assertEqual(claimed["attempt"], 1)
        self.assertTrue(self.store.heartbeat(receipt.id, "worker-a"))
        self.assertFalse(self.store.heartbeat(receipt.id, "worker-b"))
        self.assertFalse(self.store.is_cancel_requested(receipt.id, "worker-a"))

        cancel = self.store.request_cancel(
            tenant_id=self.tenant_id, project_id=self.project_id, job_id=receipt.id, user_id=self.engineer_id,
        )
        self.assertEqual(cancel, {"id": str(receipt.id), "status": "cancelling"})
        self.assertTrue(self.store.is_cancel_requested(receipt.id, "worker-a"))
        self.assertFalse(self.store.heartbeat(receipt.id, "worker-a"))
        self.assertFalse(self.store.transition(receipt.id, "worker-a", "succeeded"))
        self.assertTrue(self.store.transition(receipt.id, "worker-a", "cancelled"))

        state = self.store.get_authorized_job(
            tenant_id=self.tenant_id, job_id=receipt.id, user_id=self.engineer_id,
        )
        self.assertEqual(state["status"], "cancelled")
        events = self.events_for(receipt.id)
        self.assertEqual([e["event"] for e in events], ["queued", "running", "cancelled"])
        self.assertTrue(all(e["event"] in CONTRACT_EVENTS for e in events))
        with self.assertRaises(ValueError):
            self.store.append_event(receipt.id, "cancel_requested", {})
        with self.assertRaises(ValueError):
            self.store.append_event(receipt.id, "running", [])
        self.assertEqual([e["event"] for e in self.events_for(receipt.id)], ["queued", "running", "cancelled"])

    def test_worker_transition_emits_contract_events(self):
        receipt = self.submit_job()
        self.store.claim_next("worker-a")
        self.assertTrue(self.store.transition(receipt.id, "worker-a", "succeeded"))
        self.assertFalse(self.store.transition(receipt.id, "worker-a", "failed"))
        self.assertEqual([e["event"] for e in self.events_for(receipt.id)], ["queued", "running", "succeeded"])
        state = self.store.get_authorized_job(
            tenant_id=self.tenant_id, job_id=receipt.id, user_id=self.engineer_id,
        )
        self.assertEqual(state["status"], "succeeded")
        self.assertEqual(self.store.count_active_jobs(self.tenant_id), 0)

    def test_claim_is_exclusive_and_attempt_limit_fails_job(self):
        receipt = self.submit_job()
        results = []
        lock = threading.Lock()
        barrier = threading.Barrier(2)

        def claim(worker):
            barrier.wait()
            row = self.store.claim_next(worker)
            with lock:
                results.append(row)

        threads = [threading.Thread(target=claim, args=(f"worker-{index}",)) for index in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        claimed = [row for row in results if row is not None]
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]["id"], receipt.id)
        self.assertEqual(claimed[0]["attempt"], 1)
        self.assertIsNone(self.store.claim_next("worker-3"))

        future = datetime.now(timezone.utc) + timedelta(minutes=5)
        for attempt in (1, 2):
            recovered = self.store.recover_stale(future)
            self.assertEqual(len(recovered), 1)
            self.assertEqual(recovered[0]["status"], "queued")
            claimed = self.store.claim_next("worker-retry")
            self.assertEqual(claimed["attempt"], attempt + 1)

        recovered = self.store.recover_stale(future)
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0]["status"], "failed")
        self.assertIn("maximum attempt count", recovered[0]["error"])
        self.assertIsNone(self.store.claim_next("worker-late"))
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT error_code FROM jobs WHERE id=%s", (receipt.id,))
            row = cur.fetchone()
            self.assertEqual(row["error_code"], "attempt_limit")

        events = self.events_for(receipt.id)
        self.assertTrue(all(e["event"] in CONTRACT_EVENTS for e in events))
        self.assertEqual(
            [e["event"] for e in events],
            ["queued", "running", "queued", "running", "queued", "running", "failed"],
        )

    def test_artifacts_and_audit_events(self):
        receipt = self.submit_job()
        self.store.claim_next("worker-a")
        sha = hashlib.sha256(b"bundle-bytes").hexdigest()
        object_key = f"sha256/{sha[:2]}/{sha}"
        artifact = self.store.register_artifact(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            job_id=receipt.id,
            name="aeroforge-run.zip",
            object_key=object_key,
            sha256=sha,
            bytes=12,
            media_type="application/zip",
            manifest_json={"bundle": "aeroforge-run.zip"},
        )
        self.assertEqual(artifact["name"], "aeroforge-run.zip")
        self.assertEqual(artifact["sha256"], sha)

        found = self.store.get_artifact(
            tenant_id=self.tenant_id, project_id=self.project_id, job_id=receipt.id, name="aeroforge-run.zip",
        )
        self.assertEqual(found["object_key"], object_key)
        self.assertEqual(found["bytes"], 12)
        self.assertEqual(found["media_type"], "application/zip")
        self.assertEqual(found["manifest_json"], {"bundle": "aeroforge-run.zip"})
        self.assertIsNone(self.store.get_artifact(
            tenant_id=self.other_tenant_id,
            project_id=self.other_project_id,
            job_id=receipt.id,
            name="aeroforge-run.zip",
        ))
        self.assertIsNone(self.store.get_artifact(
            tenant_id=self.tenant_id, project_id=self.project_id, job_id=receipt.id, name="never-registered.bin",
        ))
        self.assertIsNone(self.store.get_artifact(
            tenant_id=self.tenant_id, project_id=self.project_id, job_id=receipt.id, name="../escape",
        ))

        import psycopg

        with self.assertRaises(psycopg.errors.UniqueViolation):
            self.store.register_artifact(
                tenant_id=self.tenant_id,
                project_id=self.project_id,
                job_id=receipt.id,
                name="aeroforge-run.zip",
                object_key=object_key,
                sha256=sha,
                bytes=12,
                media_type="application/zip",
            )

        second = self.submit_job()
        shared = self.store.register_artifact(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            job_id=second.id,
            name="aeroforge-run.zip",
            object_key=object_key,
            sha256=sha,
            bytes=12,
            media_type="application/zip",
        )
        self.assertEqual(shared["sha256"], sha)
        custom = self.store.register_artifact(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            job_id=second.id,
            name="model.step",
            object_key=object_key,
            sha256=sha,
            bytes=12,
            media_type="model/step",
        )
        self.assertEqual(custom["name"], "model.step")
        self.assertEqual(custom["media_type"], "model/step")

        with self.assertRaisesRegex(ValueError, "artifact name is invalid"):
            self.store.register_artifact(
                tenant_id=self.tenant_id,
                project_id=self.project_id,
                job_id=receipt.id,
                name="../secret",
                object_key=object_key,
                sha256=sha,
                bytes=12,
                media_type="application/zip",
            )
        with self.assertRaisesRegex(ValueError, "media type is invalid"):
            self.store.register_artifact(
                tenant_id=self.tenant_id,
                project_id=self.project_id,
                job_id=receipt.id,
                name="model.step",
                object_key=object_key,
                sha256=sha,
                bytes=12,
                media_type="not a media type",
            )
        with self.assertRaises(ValueError):
            self.store.register_artifact(
                tenant_id=self.tenant_id,
                project_id=self.project_id,
                job_id=receipt.id,
                name="manifest.json",
                object_key=object_key,
                sha256="ABC",
                bytes=12,
                media_type="application/json",
            )

        first_audit = self.store.write_audit_event(
            tenant_id=self.tenant_id,
            actor_subject="eng-sub",
            action="job.submit",
            outcome="allow",
            subject=str(receipt.id),
            detail={"project_id": str(self.project_id)},
        )
        second_audit = self.store.write_audit_event(
            tenant_id=self.tenant_id,
            actor_subject="eng-sub",
            action="job.cancel",
            outcome="deny",
            subject=str(receipt.id),
        )
        self.assertGreater(second_audit, first_audit)
        with self.assertRaises(ValueError):
            self.store.write_audit_event(
                tenant_id=self.tenant_id,
                actor_subject="eng-sub",
                action="job.submit",
                outcome="maybe",
                subject=str(receipt.id),
            )
        with self.assertRaises(ValueError):
            self.store.write_audit_event(
                tenant_id=self.tenant_id,
                actor_subject="eng-sub",
                action="job.submit",
                outcome="allow",
                subject=str(receipt.id),
                detail=[],  # type: ignore[arg-type]
            )
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT actor_subject, action, outcome, subject, detail FROM audit_events ORDER BY sequence")
            rows = [dict(row) for row in cur.fetchall()]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["actor_subject"], "eng-sub")
        self.assertEqual(rows[0]["action"], "job.submit")
        self.assertEqual(rows[0]["outcome"], "allow")
        self.assertEqual(rows[0]["detail"], {"project_id": str(self.project_id)})
        self.assertEqual(rows[1]["outcome"], "deny")


if __name__ == "__main__":
    unittest.main()
