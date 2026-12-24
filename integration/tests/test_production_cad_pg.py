"""End-to-end durable API -> worker -> CAD runner -> artifact store tests.

These tests use real PostgreSQL and real CadQuery/Gmsh execution. They prove
that a ``cad-parametric`` job can be submitted through the authenticated
production API, claimed and executed by the durable worker, and downloaded
with matching bytes and hashes. They do not prove Kubernetes/cluster execution
or production readiness.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from uuid import UUID, uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from aeroforge_integration.cad_runner import ENGINE_ID, ENGINE_VERSION, run_cad_engine
from aeroforge_integration.config import Settings
from aeroforge_integration.engines import DEFAULT_ENGINE_REGISTRY
from aeroforge_integration.object_store import LocalContentAddressedStore
from aeroforge_integration.oidc import OidcAuthenticator
from aeroforge_integration.postgres_store import PostgresJobStore
from aeroforge_integration.production_api import PROJECT_HEADER, create_production_api_app
from aeroforge_integration.solver_pod import KubernetesJobApi, KubernetesSolverExecutor
from aeroforge_integration.worker import DurableWorker, ExecutionOutcome, WorkerConfig

DSN = os.getenv("AEROFORGE_TEST_POSTGRES_DSN", "")
if os.getenv("CI") and not DSN:
    raise RuntimeError("AEROFORGE_TEST_POSTGRES_DSN must be set in CI")
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
ISSUER = "https://issuer.example.test"
AUDIENCE = "aeroforge"

WEDGE_REQUEST = {
    "schema": "aeroforge.cad-request.v1",
    "template": "wedge-2d",
    "units": "m",
    "parameters": {"theta_deg": 10.0},
}
BRACKET_REQUEST = {
    "schema": "aeroforge.cad-request.v1",
    "template": "mounting-bracket-3d",
    "units": "m",
    "parameters": {
        "length_m": 0.12,
        "width_m": 0.08,
        "thickness_m": 0.006,
        "hole_diameter_m": 0.008,
        "hole_inset_m": 0.012,
        "corner_radius_m": 0.004,
    },
}
MACHINE_3AXIS = {
    "name": "production-test-3axis-surface",
    "axes": 3,
    "max_travel_mm": {"x": 500.0, "y": 500.0, "z": 200.0},
    "max_feed_mm_min": 2000.0,
    "max_spindle_rpm": 12000.0,
    "supports_tool_change": False,
}


def surface_cam(x_bounds: tuple[float, float], y_bounds: tuple[float, float]) -> dict:
    return {
        "process": "surface_3d",
        "process_parameters": {
            "surface": {
                "x_mm": [x_bounds[0], 0.0, x_bounds[1]],
                "y_mm": [y_bounds[0], 0.0, y_bounds[1]],
                "z_mm": [
                    [-10.0, 0.0, 10.0],
                    [-10.0, 0.0, 10.0],
                    [-10.0, 0.0, 10.0],
                ],
            },
            "tool_diameter_mm": 2.0,
            "stepover_mm": 1.0,
            "spindle_rpm": 8000.0,
            "feed_mm_min": 500.0,
        },
        "machine": MACHINE_3AXIS,
    }


class LocalSolverPodExecutor:
    """Run the solver-pod entrypoint as a subprocess, as Kubernetes does.

    The production worker calls ``KubernetesSolverExecutor`` in a monitor
    thread; the engine itself runs in the pod's main process. Running the same
    entrypoint in a subprocess here avoids running Gmsh's signal setup inside
    the worker monitor thread while still exercising the real runner, manifest
    contract, and artifact publication.
    """

    def __init__(self, root: Path):
        self.root = root

    def __call__(self, context) -> ExecutionOutcome:
        workdir = Path(context.workdir).resolve(strict=True)
        spec = DEFAULT_ENGINE_REGISTRY.require(context.engine)
        request_path = workdir / "request.json"
        request_path.write_text(
            json.dumps(context.request, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n",
            encoding="utf-8",
        )
        env = {
            name: os.environ[name]
            for name in ("PATH", "LANG", "LD_LIBRARY_PATH")
            if os.environ.get(name)
        }
        env.update(
            {
                "HOME": str(workdir),
                "PYTHONPATH": str(self.root / "integration"),
                "PYTHONNOUSERSITE": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
                "AEROFORGE_SOLVER_WORKDIR": str(workdir),
                "AEROFORGE_ENGINE_ID": context.engine,
                "AEROFORGE_ENGINE_VERSION": spec.version,
                "AEROFORGE_ENGINE_REQUEST_PATH": str(request_path),
                "AEROFORGE_ENGINE_TIMEOUT": "120",
            }
        )
        try:
            completed = subprocess.run(
                [sys.executable, "-m", "aeroforge_integration.solver_runner"],
                cwd=self.root,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=120,
            )
        except subprocess.TimeoutExpired:
            return ExecutionOutcome("failed", "wall_timeout", "local solver-runner subprocess timed out")
        if completed.returncode == 0:
            return ExecutionOutcome("succeeded")
        if completed.returncode == 124:
            return ExecutionOutcome("failed", "wall_timeout", "solver runner reported a wall timeout")
        if completed.returncode == 130:
            return ExecutionOutcome("cancelled")
        detail = (completed.stderr or completed.stdout or "").strip()[-4096:]
        return ExecutionOutcome(
            "failed",
            "runner_exit",
            detail or f"solver runner exited with status {completed.returncode}",
        )


class KubernetesCadJobConfigTests(unittest.TestCase):
    """The solver-pod job template must carry the CAD engine contract."""

    def test_cad_job_uses_registered_runner_without_su2_environment(self):
        image = "registry.example.test/aeroforge/runner@sha256:" + "a" * 64
        api = KubernetesJobApi(
            api_url="https://kubernetes.example.test",
            namespace="aeroforge",
            token="test-token",
        )
        executor = KubernetesSolverExecutor(
            api=api,
            solver_image=image,
            work_pvc="aeroforge-work",
            work_root=Path("/work/jobs"),
        )
        job_id = uuid4()
        workdir = Path("/work/jobs") / str(job_id) / "attempt-1"
        context = type("Context", (), {"job_id": job_id, "attempt": 1})()
        spec = DEFAULT_ENGINE_REGISTRY.require(ENGINE_ID)
        job = executor._build_job(context, workdir, spec)

        container = job["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(container["image"], image)
        self.assertEqual(container["command"], list(spec.runner_command))
        env = {item["name"]: item["value"] for item in container["env"]}
        self.assertEqual(env["AEROFORGE_ENGINE_ID"], ENGINE_ID)
        self.assertEqual(env["AEROFORGE_ENGINE_VERSION"], ENGINE_VERSION)
        self.assertEqual(env["AEROFORGE_SOLVER_WORKDIR"], str(workdir))
        self.assertEqual(
            env["AEROFORGE_ENGINE_REQUEST_PATH"],
            str(workdir / "request.json"),
        )
        self.assertNotIn("SU2_BIN", env)
        self.assertEqual(job["metadata"]["labels"]["app.kubernetes.io/component"], "solver-sandbox")


@unittest.skipUnless(DSN, "set AEROFORGE_TEST_POSTGRES_DSN to run real PostgreSQL CAD tests")
class ProductionCadEndToEndTests(unittest.TestCase):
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
        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.private_key.public_key()))
        public_jwk["kid"] = "cad-e2e-key"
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
        self.project_id = uuid4()
        self.engineer_id = uuid4()
        with self.store.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO tenants(id, external_subject, name) VALUES (%s,%s,%s)",
                        (self.tenant_id, "cad-e2e-tenant", "cad-e2e-tenant"),
                    )
                    cur.execute(
                        "INSERT INTO users(id, tenant_id, subject, roles) VALUES (%s,%s,%s,%s)",
                        (self.engineer_id, self.tenant_id, "cad-e2e-engineer", ["engineer"]),
                    )
                    cur.execute(
                        "INSERT INTO projects(id, tenant_id, name, created_by) VALUES (%s,%s,%s,%s)",
                        (self.project_id, self.tenant_id, "cad-e2e-project", self.engineer_id),
                    )
                    cur.execute(
                        "INSERT INTO project_members(tenant_id, project_id, user_id, role) "
                        "VALUES (%s,%s,%s,'engineer')",
                        (self.tenant_id, self.project_id, self.engineer_id),
                    )
        artifact_dir = tempfile.TemporaryDirectory()
        self.addCleanup(artifact_dir.cleanup)
        self.artifact_store = LocalContentAddressedStore(Path(artifact_dir.name))
        work_root = tempfile.TemporaryDirectory()
        self.addCleanup(work_root.cleanup)
        self.work_root = Path(work_root.name)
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
        self.token = self.make_token()

    def make_token(self, *, subject="cad-e2e-engineer", tenant="cad-e2e-tenant", roles=("engineer",), projects=None):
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
        return jwt.encode(
            claims,
            self.private_key,
            algorithm="RS256",
            headers={"kid": "cad-e2e-key"},
        )

    def headers(self, *, idempotency_key=None):
        result = {
            "Authorization": f"Bearer {self.token}",
            PROJECT_HEADER: str(self.project_id),
        }
        if idempotency_key is not None:
            result["Idempotency-Key"] = idempotency_key
        return result

    def submit(self, request: dict):
        payload = {"engine": ENGINE_ID, "request": request}
        response = self.client.post(
            "/v1/jobs",
            json=payload,
            headers=self.headers(idempotency_key=uuid4().hex * 2),
        )
        self.assertEqual(response.status_code, 202, response.text)
        receipt = response.json()
        self.assertEqual(receipt["status"], "queued")
        return receipt

    def make_worker(self, *, executor=None):
        config = WorkerConfig(
            worker_id="cad-e2e-worker",
            poll_interval_seconds=0.01,
            heartbeat_interval_seconds=0.2,
            stale_after_seconds=10.0,
            job_timeout_seconds=120.0,
            cancel_grace_seconds=1.0,
            work_root=self.work_root,
            artifact_retention_days=30,
        )
        selected = executor or LocalSolverPodExecutor(Path(__file__).resolve().parents[2])
        return DurableWorker(
            store=self.store,
            artifact_store=self.artifact_store,
            executor=selected,
            config=config,
        )

    def get_job(self, job_id: str):
        response = self.client.get(f"/v1/jobs/{job_id}", headers=self.headers())
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def download(self, job_id: str, name: str):
        response = self.client.get(
            f"/v1/jobs/{job_id}/artifacts/{name}",
            headers=self.headers(),
        )
        return response

    def artifact_count(self, job_id: str) -> int:
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) AS count FROM artifacts WHERE job_id=%s", (UUID(job_id),))
            return int(cur.fetchone()["count"])

    def assert_published_artifacts_downloadable(self, job_id: str):
        manifest_response = self.download(job_id, "manifest.json")
        self.assertEqual(manifest_response.status_code, 200, manifest_response.text)
        manifest = json.loads(manifest_response.content.decode("utf-8"))
        self.assertEqual(manifest["schema"], "aeroforge.run-bundle.v2")
        self.assertEqual(manifest["engine"], ENGINE_ID)
        self.assertEqual(manifest["engine_version"], ENGINE_VERSION)
        self.assertEqual(
            manifest_response.headers.get("x-artifact-sha256"),
            hashlib.sha256(manifest_response.content).hexdigest(),
        )

        descriptors = {item["name"]: item for item in manifest["published_artifacts"]}
        required = {"faces.json", "geometry-qa.json", "cam-plan.json"}
        self.assertTrue(required.issubset(descriptors), f"missing required descriptors: {descriptors}")
        for name, descriptor in descriptors.items():
            response = self.download(job_id, name)
            self.assertEqual(response.status_code, 200, f"{name}: {response.status_code}")
            self.assertEqual(response.content, (self.work_root / job_id / "attempt-1" / name).read_bytes())
            digest = hashlib.sha256(response.content).hexdigest()
            self.assertEqual(digest, descriptor["sha256"], name)
            self.assertEqual(len(response.content), descriptor["bytes"], name)
            self.assertEqual(response.headers.get("x-artifact-sha256"), digest, name)
            stored = self.store.get_artifact(
                tenant_id=self.tenant_id,
                project_id=self.project_id,
                job_id=UUID(job_id),
                name=name,
            )
            self.assertIsNotNone(stored, name)
            self.assertEqual(stored["sha256"], digest, name)
            self.assertEqual(self.artifact_store.get(digest), response.content, name)

        qa = json.loads(self.download(job_id, "geometry-qa.json").content.decode("utf-8"))
        self.assertIs(qa.get("passed"), True, qa)
        self.assertEqual(qa.get("schema"), "aeroforge.geometry-qa.v1")
        if "mesh-gate.json" in descriptors:
            mesh_gate = json.loads(self.download(job_id, "mesh-gate.json").content.decode("utf-8"))
            self.assertIs(mesh_gate.get("passed"), True, mesh_gate)
        cam_plan = json.loads(self.download(job_id, "cam-plan.json").content.decode("utf-8"))
        self.assertIs(cam_plan.get("passed"), True, cam_plan)
        self.assertEqual(cam_plan.get("schema"), "aeroforge.cam-plan.v1")
        gcode_name = cam_plan.get("gcode", {}).get("path")
        self.assertIn(gcode_name, descriptors)
        return descriptors

    def test_wedge_cad_job_runs_through_api_worker_and_downloads(self):
        receipt = self.submit(WEDGE_REQUEST)
        job_id = receipt["id"]
        UUID(job_id)
        worker = self.make_worker()
        self.assertEqual(worker.run(max_jobs=1), 1)

        state = self.get_job(job_id)
        self.assertEqual(state["status"], "succeeded", state.get("error_detail"))
        self.assertEqual(state["engine"], ENGINE_ID)
        self.assertIsNone(state.get("error"))
        self.assertEqual(
            [item["event"] for item in self.store.events_since(
                tenant_id=self.tenant_id,
                project_id=self.project_id,
                job_id=UUID(job_id),
                user_id=self.engineer_id,
            )],
            ["queued", "running", "artifacts", "succeeded"],
        )

        descriptors = self.assert_published_artifacts_downloadable(job_id)
        self.assertTrue(
            {"wedge.step", "wedge.dxf", "faces.json", "geometry-qa.json", "wedge.gcode"}.issubset(descriptors),
            descriptors,
        )
        if any(name in descriptors for name in ("wedge.msh", "wedge.su2", "mesh-gate.json")):
            self.assertTrue(
                {"wedge.msh", "wedge.su2", "mesh-gate.json"}.issubset(descriptors),
                descriptors,
            )
        self.assertGreaterEqual(self.artifact_count(job_id), 5)

    def test_mounting_bracket_cad_job_runs_through_api_worker_and_downloads(self):
        receipt = self.submit(BRACKET_REQUEST)
        job_id = receipt["id"]
        worker = self.make_worker()
        self.assertEqual(worker.run(max_jobs=1), 1)

        state = self.get_job(job_id)
        self.assertEqual(state["status"], "succeeded", state.get("error_detail"))
        self.assertEqual(state["engine"], ENGINE_ID)
        descriptors = self.assert_published_artifacts_downloadable(job_id)
        self.assertTrue(
            {
                "part.step",
                "part.stl",
                "drawing.svg",
                "drawing.dxf",
                "drawing.pdf",
                "drawing.json",
                "faces.json",
                "geometry-qa.json",
                "part.gcode",
            }.issubset(descriptors),
            descriptors,
        )
        if any(name in descriptors for name in ("part.msh", "mesh-gate.json")):
            self.assertTrue({"part.msh", "mesh-gate.json"}.issubset(descriptors), descriptors)
        self.assertGreaterEqual(self.artifact_count(job_id), 5)

    def test_general_3d_cad_job_runs_through_api_worker_and_downloads(self):
        request = {
            "schema": "aeroforge.cad-request.v1",
            "template": "general-3d",
            "units": "m",
            "parameters": {
                "features": [
                    {
                        "type": "box",
                        "length_m": 0.08,
                        "width_m": 0.04,
                        "height_m": 0.02,
                    }
                ]
            },
            "cam": surface_cam((-40.0, 40.0), (-20.0, 20.0)),
        }
        receipt = self.submit(request)
        job_id = receipt["id"]
        worker = self.make_worker()
        self.assertEqual(worker.run(max_jobs=1), 1)

        state = self.get_job(job_id)
        self.assertEqual(state["status"], "succeeded", state.get("error_detail"))
        descriptors = self.assert_published_artifacts_downloadable(job_id)
        self.assertTrue(
            {
                "model.step",
                "model.stl",
                "model.gcode",
                "model.msh",
                "mesh-gate.json",
                "drawing.svg",
                "drawing.dxf",
                "drawing.pdf",
                "drawing.json",
            }.issubset(descriptors),
            descriptors,
        )
        manifest = json.loads(self.download(job_id, "manifest.json").content.decode("utf-8"))
        self.assertEqual(manifest["template"], "general-3d")
        self.assertEqual(manifest["cam"]["gcode"], "model.gcode")
        self.assertTrue(manifest["drawing"]["passed"])
        self.assertTrue(self.download(job_id, "drawing.pdf").content.startswith(b"%PDF"))
        faces = json.loads(self.download(job_id, "faces.json").content.decode("utf-8"))
        self.assertEqual(faces["template"], "general-3d")
        self.assertEqual(faces["solid_count"], 1)
        self.assertEqual(faces["provenance"], "CADQUERY_GENERATED")

    def test_assembly_cad_job_runs_through_api_worker_and_downloads(self):
        component = {
            "type": "box",
            "length_m": 0.04,
            "width_m": 0.04,
            "height_m": 0.02,
        }
        request = {
            "schema": "aeroforge.cad-request.v1",
            "template": "assembly-3d",
            "units": "m",
            "parameters": {
                "name": "plate-pair",
                "components": [
                    {
                        "name": "left-plate",
                        "features": [component],
                        "translation_m": [-0.025, 0.0, 0.0],
                    },
                    {
                        "name": "right-plate",
                        "features": [component],
                        "translation_m": [0.025, 0.0, 0.0],
                    },
                ],
            },
            "cam": surface_cam((-45.0, 45.0), (-20.0, 20.0)),
        }
        receipt = self.submit(request)
        job_id = receipt["id"]
        worker = self.make_worker()
        self.assertEqual(worker.run(max_jobs=1), 1)

        state = self.get_job(job_id)
        self.assertEqual(state["status"], "succeeded", state.get("error_detail"))
        descriptors = self.assert_published_artifacts_downloadable(job_id)
        self.assertTrue(
            {
                "assembly.step",
                "assembly.stl",
                "assembly.gcode",
                "assembly.msh",
                "mesh-gate.json",
                "drawing.svg",
                "drawing.dxf",
                "drawing.pdf",
                "drawing.json",
            }.issubset(descriptors),
            descriptors,
        )
        manifest = json.loads(self.download(job_id, "manifest.json").content.decode("utf-8"))
        self.assertEqual(manifest["template"], "assembly-3d")
        self.assertEqual(manifest["cam"]["gcode"], "assembly.gcode")
        self.assertTrue(manifest["drawing"]["passed"])
        self.assertTrue(self.download(job_id, "drawing.pdf").content.startswith(b"%PDF"))
        faces = json.loads(self.download(job_id, "faces.json").content.decode("utf-8"))
        self.assertEqual(faces["template"], "assembly-3d")
        self.assertEqual(faces["solid_count"], 2)
        self.assertEqual(faces["component_count"], 2)
        self.assertEqual(faces["assembly"]["name"], "plate-pair")
        self.assertEqual(faces["provenance"], "CADQUERY_ASSEMBLY_GENERATED")

    def test_failed_cad_build_publishes_no_artifacts(self):
        receipt = self.submit(WEDGE_REQUEST)
        job_id = receipt["id"]
        worker = self.make_worker(executor=run_cad_engine)
        with mock.patch(
            "aeroforge_integration.cad_adapter.build_cad",
            side_effect=ValueError("geometry QA failed"),
        ):
            self.assertEqual(worker.run(max_jobs=1), 1)

        state = self.get_job(job_id)
        self.assertEqual(state["status"], "failed")
        self.assertIn("geometry QA failed", state.get("error") or "")
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT error_code, error_detail FROM jobs WHERE id=%s",
                (UUID(job_id),),
            )
            row = dict(cur.fetchone())
        self.assertEqual(row["error_code"], "cad_build_failed")
        self.assertIn("geometry QA failed", row["error_detail"])
        self.assertEqual(self.artifact_count(job_id), 0)
        self.assertEqual(self.download(job_id, "manifest.json").status_code, 404)
        self.assertEqual(self.download(job_id, "wedge.step").status_code, 404)
        self.assertEqual(
            [item["event"] for item in self.store.events_since(
                tenant_id=self.tenant_id,
                project_id=self.project_id,
                job_id=UUID(job_id),
                user_id=self.engineer_id,
            )],
            ["queued", "running", "failed"],
        )


if __name__ == "__main__":
    unittest.main()
