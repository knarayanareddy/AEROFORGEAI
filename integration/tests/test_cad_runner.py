"""Contract tests for the deterministic cad-parametric engine and runner."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock
import uuid

from aeroforge_integration.artifact_contract import load_publication_artifacts
from aeroforge_integration.cad_runner import ENGINE_ID, ENGINE_VERSION, run_cad_engine
from aeroforge_integration.engines import CAD_ENGINE_SPEC, DEFAULT_ENGINE_REGISTRY
from aeroforge_integration.worker import ExecutionOutcome, JobContext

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


def make_context(workdir: Path, request: dict, *, cancel: bool = False) -> JobContext:
    cancel_event = threading.Event()
    if cancel:
        cancel_event.set()
    return JobContext(
        job_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        attempt=1,
        request=request,
        workdir=workdir,
        cancel_event=cancel_event,
        deadline=time.monotonic() + 60,
        engine=ENGINE_ID,
    )


class CadRunnerTests(unittest.TestCase):
    def test_default_registry_registers_cad_engine_and_validates_request(self):
        self.assertEqual(DEFAULT_ENGINE_REGISTRY.list_ids(), ("su2-wedge", "cad-parametric"))
        self.assertIs(DEFAULT_ENGINE_REGISTRY.require(ENGINE_ID), CAD_ENGINE_SPEC)
        self.assertEqual(CAD_ENGINE_SPEC.version, ENGINE_VERSION)
        self.assertEqual(
            CAD_ENGINE_SPEC.runner_entrypoint,
            "aeroforge_integration.cad_runner:run_cad_engine",
        )
        self.assertIsNone(CAD_ENGINE_SPEC.image_ref)
        self.assertEqual(CAD_ENGINE_SPEC.validate_request(WEDGE_REQUEST), WEDGE_REQUEST)
        with self.assertRaises(ValueError):
            CAD_ENGINE_SPEC.validate_request({"template": "not-a-template", "parameters": {}})

    def test_runner_generates_wedge_artifacts_and_publishable_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            outcome = run_cad_engine(make_context(workdir, WEDGE_REQUEST))
            self.assertIsInstance(outcome, ExecutionOutcome)
            self.assertEqual(outcome.status, "succeeded", outcome.error_detail)
            manifest, artifacts = load_publication_artifacts(
                workdir,
                expect_engine=ENGINE_ID,
                expect_engine_version=ENGINE_VERSION,
            )
            names = {artifact.name for artifact in artifacts}
            self.assertEqual(
                names,
                {
                    "manifest.json",
                    "wedge.step",
                    "wedge.dxf",
                    "wedge.msh",
                    "wedge.su2",
                    "faces.json",
                    "geometry-qa.json",
                    "mesh-gate.json",
                },
            )
            self.assertEqual(manifest["engine"], ENGINE_ID)
            self.assertEqual(manifest["template"], "wedge-2d")
            self.assertEqual(manifest["mesh"]["gate"], "mesh-gate.json")
            self.assertTrue(manifest["mesh"]["passed"])
            self.assertEqual(manifest["mesh"]["dimension"], 2)
            published = {item["name"]: item for item in manifest["published_artifacts"]}
            self.assertEqual(
                set(published),
                {
                    "wedge.step",
                    "wedge.dxf",
                    "wedge.msh",
                    "wedge.su2",
                    "faces.json",
                    "geometry-qa.json",
                    "mesh-gate.json",
                },
            )
            for item in published.values():
                self.assertTrue(item["required"])
                self.assertGreater(item["bytes"], 0)
            gate = json.loads((workdir / "mesh-gate.json").read_text(encoding="utf-8"))
            self.assertEqual(gate["schema"], "aeroforge.mesh-gate.v1")
            self.assertTrue(gate["passed"])
            self.assertEqual(gate["dimension"], 2)
            self.assertEqual(set(gate["tags"]), {"inlet", "outlet", "farfield", "wall"})

    def test_runner_generates_bracket_artifacts_and_publishable_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            outcome = run_cad_engine(make_context(workdir, BRACKET_REQUEST))
            self.assertEqual(outcome.status, "succeeded", outcome.error_detail)
            manifest, artifacts = load_publication_artifacts(
                workdir,
                expect_engine=ENGINE_ID,
                expect_engine_version=ENGINE_VERSION,
            )
            names = {artifact.name for artifact in artifacts}
            self.assertEqual(
                names,
                {
                    "manifest.json",
                    "part.step",
                    "part.stl",
                    "part.msh",
                    "faces.json",
                    "geometry-qa.json",
                    "mesh-gate.json",
                },
            )
            qa = json.loads((workdir / "geometry-qa.json").read_text(encoding="utf-8"))
            self.assertTrue(qa["passed"])
            self.assertEqual(manifest["template"], "mounting-bracket-3d")
            self.assertEqual(manifest["mesh"]["gate"], "mesh-gate.json")
            self.assertTrue(manifest["mesh"]["passed"])
            self.assertEqual(manifest["mesh"]["dimension"], 3)
            gate = json.loads((workdir / "mesh-gate.json").read_text(encoding="utf-8"))
            self.assertEqual(gate["schema"], "aeroforge.mesh-gate.v2")
            self.assertTrue(gate["passed"])
            self.assertEqual(gate["dimension"], 3)
            self.assertEqual(
                set(gate["tags"]),
                {"base_bottom", "base_top", "outer_wall", "mounting_holes"},
            )

    def test_runner_returns_failed_outcome_when_build_or_qa_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            with mock.patch(
                "aeroforge_integration.cad_adapter.build_cad",
                side_effect=ValueError("geometry QA failed"),
            ):
                outcome = run_cad_engine(make_context(workdir, WEDGE_REQUEST))
            self.assertEqual(outcome.status, "failed")
            self.assertEqual(outcome.error_code, "cad_build_failed")
            self.assertIn("geometry QA failed", outcome.error_detail or "")
            self.assertFalse((workdir / "manifest.json").exists())

        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            with mock.patch(
                "aeroforge_integration.cad_adapter.build_cad",
                return_value={"qa": {"passed": False}},
            ):
                outcome = run_cad_engine(make_context(workdir, WEDGE_REQUEST))
            self.assertEqual(outcome.status, "failed")
            self.assertEqual(outcome.error_code, "cad_build_failed")
            self.assertIn("QA did not pass", outcome.error_detail or "")

        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            (workdir / "manifest.json").write_text("stale", encoding="utf-8")
            with mock.patch(
                "aeroforge_integration.gmsh_adapter.mesh_step",
                side_effect=ValueError("mesh gate failed"),
            ):
                outcome = run_cad_engine(make_context(workdir, WEDGE_REQUEST))
            self.assertEqual(outcome.status, "failed")
            self.assertEqual(outcome.error_code, "cad_build_failed")
            self.assertIn("mesh gate failed", outcome.error_detail or "")
            self.assertFalse((workdir / "manifest.json").exists())

        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            with mock.patch(
                "aeroforge_integration.gmsh_adapter.mesh_step",
                return_value={"passed": False},
            ):
                outcome = run_cad_engine(make_context(workdir, WEDGE_REQUEST))
            self.assertEqual(outcome.status, "failed")
            self.assertEqual(outcome.error_code, "cad_build_failed")
            self.assertIn("mesh gate did not pass", outcome.error_detail or "")
            self.assertFalse((workdir / "manifest.json").exists())

    def test_runner_honours_pre_cancelled_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            outcome = run_cad_engine(make_context(workdir, WEDGE_REQUEST, cancel=True))
            self.assertEqual(outcome.status, "cancelled")
            self.assertFalse((workdir / "manifest.json").exists())

    def test_solver_runner_dispatches_cad_engine_without_su2_environment(self):
        from aeroforge_integration import solver_runner

        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            request_path = workdir / "request.json"
            request_path.write_text(json.dumps(WEDGE_REQUEST), encoding="utf-8")
            env = {
                "AEROFORGE_SOLVER_WORKDIR": str(workdir),
                "AEROFORGE_ENGINE_ID": ENGINE_ID,
                "AEROFORGE_ENGINE_VERSION": ENGINE_VERSION,
                "AEROFORGE_ENGINE_REQUEST_PATH": str(request_path),
            }
            with mock.patch.dict(os.environ, env, clear=False):
                os.environ.pop("SU2_BIN", None)
                os.environ.pop("AEROFORGE_ENGINE_TIMEOUT", None)
                solver_runner.main()
            manifest, artifacts = load_publication_artifacts(
                workdir,
                expect_engine=ENGINE_ID,
                expect_engine_version=ENGINE_VERSION,
            )
            self.assertEqual(manifest["engine"], ENGINE_ID)
            artifact_names = {artifact.name for artifact in artifacts}
            self.assertIn("wedge.step", artifact_names)
            self.assertIn("wedge.msh", artifact_names)
            self.assertIn("mesh-gate.json", artifact_names)


if __name__ == "__main__":
    unittest.main()
