import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from aeroforge_integration.object_store import LocalContentAddressedStore
from aeroforge_integration.postgres_store import PostgresJobStore
from aeroforge_integration.worker import (
    DurableWorker,
    ExecutionOutcome,
    WorkerConfig,
)

DSN = os.getenv("AEROFORGE_TEST_POSTGRES_DSN", "")
if os.getenv("CI") and not DSN:
    raise RuntimeError("AEROFORGE_TEST_POSTGRES_DSN must be set in CI")
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
WEDGE_REQUEST = {"kind": "wedge", "mach": 5.5, "theta_deg": 10.0, "target_mesh_size_m": 0.04}


def write_success_artifacts(workdir: Path, *, bundle: bytes = b"PK\x03\x04bundle") -> str:
    manifest = json.dumps({"schema": "aeroforge.run-bundle.v1", "case": "wedge"}).encode("utf-8")
    digest = hashlib.sha256(bundle).hexdigest()
    (workdir / "manifest.json").write_bytes(manifest)
    (workdir / "aeroforge-run.zip").write_bytes(bundle)
    (workdir / "aeroforge-run.zip.sha256").write_text(f"{digest}  aeroforge-run.zip\n", encoding="ascii")
    (workdir / "api-runner.log").write_bytes(b"runner log\n")
    return digest


class WorkerConfigTests(unittest.TestCase):
    def test_worker_config_fails_closed_on_bad_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ValueError):
                WorkerConfig(worker_id="", work_root=root)
            with self.assertRaises(ValueError):
                WorkerConfig(worker_id="worker-a", work_root=Path("relative"))
            with self.assertRaises(ValueError):
                WorkerConfig(
                    worker_id="worker-a",
                    heartbeat_interval_seconds=30.0,
                    stale_after_seconds=30.0,
                    work_root=root,
                )
            with self.assertRaises(ValueError):
                WorkerConfig(worker_id="worker-a", job_timeout_seconds=0, work_root=root)
            with self.assertRaises(ValueError):
                WorkerConfig(worker_id="worker-a", poll_interval_seconds=-1, work_root=root)
            with self.assertRaises(ValueError):
                WorkerConfig(worker_id="worker-a", artifact_retention_days=0, work_root=root)


@unittest.skipUnless(DSN, "set AEROFORGE_TEST_POSTGRES_DSN to run real PostgreSQL worker tests")
class DurableWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresJobStore(DSN)
        with cls.store.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("DROP SCHEMA public CASCADE")
                    cur.execute("CREATE SCHEMA public")
        for name in ("001_initial.sql", "002_contract_alignment.sql"):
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
        with self.store.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO tenants(id, external_subject, name) VALUES (%s,%s,%s)",
                        (self.tenant_id, "tenant-worker", "tenant-worker"),
                    )
                    cur.execute(
                        "INSERT INTO users(id, tenant_id, subject, roles) VALUES (%s,%s,%s,%s)",
                        (self.engineer_id, self.tenant_id, "eng-sub", ["engineer"]),
                    )
                    cur.execute(
                        "INSERT INTO projects(id, tenant_id, name, created_by) VALUES (%s,%s,%s,%s)",
                        (self.project_id, self.tenant_id, "project-worker", self.engineer_id),
                    )
                    cur.execute(
                        "INSERT INTO project_members(tenant_id, project_id, user_id, role) VALUES (%s,%s,%s,'engineer')",
                        (self.tenant_id, self.project_id, self.engineer_id),
                    )
        artifact_dir = tempfile.TemporaryDirectory()
        self.addCleanup(artifact_dir.cleanup)
        self.artifact_store = LocalContentAddressedStore(Path(artifact_dir.name))
        work_root = tempfile.TemporaryDirectory()
        self.addCleanup(work_root.cleanup)
        self.work_root = Path(work_root.name)

    def submit_job(self, *, key_seed: str | None = None):
        request_sha256 = hashlib.sha256(
            json.dumps(WEDGE_REQUEST, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        key = hashlib.sha256((key_seed or f"worker-{uuid4()}").encode("utf-8")).hexdigest()
        return self.store.submit(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            user_id=self.engineer_id,
            engine="su2-wedge",
            request=WEDGE_REQUEST,
            idempotency_key=key,
            request_sha256=request_sha256,
        )

    def make_worker(self, executor, **overrides):
        config = WorkerConfig(
            worker_id=overrides.pop("worker_id", "worker-a"),
            poll_interval_seconds=overrides.pop("poll_interval_seconds", 0.01),
            heartbeat_interval_seconds=overrides.pop("heartbeat_interval_seconds", 0.01),
            stale_after_seconds=overrides.pop("stale_after_seconds", 1.0),
            job_timeout_seconds=overrides.pop("job_timeout_seconds", 5.0),
            cancel_grace_seconds=overrides.pop("cancel_grace_seconds", 1.0),
            work_root=self.work_root,
            artifact_retention_days=30,
            **overrides,
        )
        return DurableWorker(
            store=self.store,
            artifact_store=self.artifact_store,
            executor=executor,
            config=config,
        )

    def events_for(self, job_id):
        return self.store.events_since(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            job_id=job_id,
            user_id=self.engineer_id,
        )

    def test_worker_claims_executes_publishes_artifacts_and_succeeds(self):
        receipt = self.submit_job()
        seen = []

        def executor(context):
            seen.append(context)
            digest = write_success_artifacts(context.workdir)
            self.assertEqual(digest, hashlib.sha256(b"PK\x03\x04bundle").hexdigest())
            return ExecutionOutcome("succeeded")

        worker = self.make_worker(executor)
        self.assertEqual(worker.run(max_jobs=1), 1)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].job_id, receipt.id)
        self.assertEqual(seen[0].attempt, 1)
        self.assertEqual(seen[0].request, WEDGE_REQUEST)

        state = self.store.get_authorized_job(
            tenant_id=self.tenant_id,
            job_id=receipt.id,
            user_id=self.engineer_id,
        )
        self.assertEqual(state["status"], "succeeded")
        self.assertIsNone(state["error"])
        self.assertEqual(
            [event["event"] for event in self.events_for(receipt.id)],
            ["queued", "running", "artifacts", "succeeded"],
        )
        artifacts_event = [event for event in self.events_for(receipt.id) if event["event"] == "artifacts"][0]
        bundle_sha = hashlib.sha256(b"PK\x03\x04bundle").hexdigest()
        self.assertEqual(
            artifacts_event["data"],
            {
                "manifest": "manifest.json",
                "bundle": "aeroforge-run.zip",
                "bundle_sha256": bundle_sha,
            },
        )
        bundle_meta = self.store.get_artifact(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            job_id=receipt.id,
            name="aeroforge-run.zip",
        )
        self.assertIsNotNone(bundle_meta)
        self.assertEqual(bundle_meta["sha256"], bundle_sha)
        self.assertEqual(bundle_meta["bytes"], len(b"PK\x03\x04bundle"))
        self.assertEqual(bundle_meta["media_type"], "application/zip")
        self.assertEqual(self.artifact_store.get(bundle_sha), b"PK\x03\x04bundle")
        manifest_meta = self.store.get_artifact(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            job_id=receipt.id,
            name="manifest.json",
        )
        self.assertIsNotNone(manifest_meta)
        self.assertEqual(manifest_meta["media_type"], "application/json")
        log_meta = self.store.get_artifact(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            job_id=receipt.id,
            name="api-runner.log",
        )
        self.assertIsNotNone(log_meta)
        self.assertEqual(self.artifact_store.get(log_meta["sha256"]), b"runner log\n")

    def test_worker_heartbeats_and_stops_on_cancellation(self):
        receipt = self.submit_job()
        started = threading.Event()
        saw_cancel = threading.Event()

        def executor(context):
            started.set()
            if context.cancel_event.wait(timeout=5):
                saw_cancel.set()
                return ExecutionOutcome("cancelled")
            return ExecutionOutcome("failed", "not_cancelled", "cancel was not observed")

        worker = self.make_worker(executor, heartbeat_interval_seconds=0.01)
        thread = threading.Thread(target=lambda: worker.run(max_jobs=1), daemon=True)
        thread.start()
        self.assertTrue(started.wait(2))
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT heartbeat_at FROM jobs WHERE id=%s", (receipt.id,))
            initial_heartbeat = cur.fetchone()["heartbeat_at"]
        deadline = time.monotonic() + 2
        advanced = False
        while time.monotonic() < deadline:
            with self.store.connection() as conn, conn.cursor() as cur:
                cur.execute("SELECT heartbeat_at FROM jobs WHERE id=%s", (receipt.id,))
                current = cur.fetchone()["heartbeat_at"]
            if current > initial_heartbeat:
                advanced = True
                break
            time.sleep(0.01)
        self.assertTrue(advanced, "worker heartbeat did not update heartbeat_at")

        cancelled = self.store.request_cancel(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            job_id=receipt.id,
            user_id=self.engineer_id,
        )
        self.assertEqual(cancelled["status"], "cancelling")
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(saw_cancel.is_set())
        state = self.store.get_authorized_job(
            tenant_id=self.tenant_id,
            job_id=receipt.id,
            user_id=self.engineer_id,
        )
        self.assertEqual(state["status"], "cancelled")
        self.assertEqual(
            [event["event"] for event in self.events_for(receipt.id)],
            ["queued", "running", "cancelled"],
        )
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) AS count FROM artifacts WHERE job_id=%s", (receipt.id,))
            self.assertEqual(cur.fetchone()["count"], 0)

    def test_worker_enforces_wall_timeout(self):
        receipt = self.submit_job()

        def executor(context):
            if context.cancel_event.wait(timeout=5):
                return ExecutionOutcome("cancelled")
            return ExecutionOutcome("failed", "not_cancelled", "timeout was not signaled")

        worker = self.make_worker(executor, job_timeout_seconds=0.05, heartbeat_interval_seconds=0.01)
        self.assertEqual(worker.run(max_jobs=1), 1)
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT status, error_code, error_detail FROM jobs WHERE id=%s", (receipt.id,))
            row = dict(cur.fetchone())
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["error_code"], "wall_timeout")
        self.assertIn("wall-clock timeout", row["error_detail"])
        self.assertEqual(
            [event["event"] for event in self.events_for(receipt.id)],
            ["queued", "running", "failed"],
        )

    def test_worker_recovers_stale_jobs_before_claiming(self):
        receipt = self.submit_job()
        claimed = self.store.claim_next("dead-worker")
        self.assertEqual(claimed["id"], receipt.id)
        old = datetime.now(timezone.utc) - timedelta(hours=1)
        with self.store.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("UPDATE jobs SET heartbeat_at=%s WHERE id=%s", (old, receipt.id))

        calls = []

        def executor(context):
            calls.append(context.attempt)
            write_success_artifacts(context.workdir)
            return ExecutionOutcome("succeeded")

        worker = self.make_worker(executor, stale_after_seconds=1.0)
        self.assertEqual(worker.run(max_jobs=1), 1)
        self.assertEqual(calls, [2])
        state = self.store.get_authorized_job(
            tenant_id=self.tenant_id,
            job_id=receipt.id,
            user_id=self.engineer_id,
        )
        self.assertEqual(state["status"], "succeeded")
        self.assertEqual(
            [event["event"] for event in self.events_for(receipt.id)],
            ["queued", "running", "queued", "running", "artifacts", "succeeded"],
        )

    def test_worker_stale_recovery_respects_max_attempts(self):
        receipt = self.submit_job()
        self.assertEqual(self.store.claim_next("dead-worker")["id"], receipt.id)
        old = datetime.now(timezone.utc) - timedelta(hours=1)
        with self.store.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE jobs SET max_attempts=1, heartbeat_at=%s WHERE id=%s",
                        (old, receipt.id),
                    )
        calls = []

        def executor(context):
            calls.append(context)
            return ExecutionOutcome("succeeded")

        worker = self.make_worker(executor, stale_after_seconds=1.0)
        self.assertFalse(worker.run_once())
        self.assertEqual(calls, [])
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT status, error_code FROM jobs WHERE id=%s", (receipt.id,))
            row = dict(cur.fetchone())
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["error_code"], "attempt_limit")
        self.assertEqual(
            [event["event"] for event in self.events_for(receipt.id)],
            ["queued", "running", "failed"],
        )

    def test_worker_fails_closed_when_artifacts_are_missing_or_tampered(self):
        receipt = self.submit_job()

        def executor(context):
            (context.workdir / "manifest.json").write_text('{"case":"wedge"}', encoding="utf-8")
            (context.workdir / "aeroforge-run.zip").write_bytes(b"bundle")
            (context.workdir / "aeroforge-run.zip.sha256").write_text("0" * 64 + "  aeroforge-run.zip\n", encoding="ascii")
            return ExecutionOutcome("succeeded")

        worker = self.make_worker(executor)
        self.assertEqual(worker.run(max_jobs=1), 1)
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT status, error_code, error_detail FROM jobs WHERE id=%s", (receipt.id,))
            row = dict(cur.fetchone())
            cur.execute("SELECT count(*) AS count FROM artifacts WHERE job_id=%s", (receipt.id,))
            artifact_count = cur.fetchone()["count"]
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["error_code"], "artifact_publish")
        self.assertIn("bundle hash does not match", row["error_detail"])
        self.assertEqual(artifact_count, 0)
        self.assertEqual(
            [event["event"] for event in self.events_for(receipt.id)],
            ["queued", "running", "failed"],
        )


if __name__ == "__main__":
    unittest.main()
