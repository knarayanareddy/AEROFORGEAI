"""Contract tests for the deterministic cad-parametric engine and runner."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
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
FLANGE_REQUEST = {
    "schema": "aeroforge.cad-request.v1",
    "template": "flange-3d",
    "units": "m",
    "parameters": {
        "outer_diameter_m": 0.12,
        "thickness_m": 0.008,
        "bore_diameter_m": 0.04,
        "bolt_circle_diameter_m": 0.09,
        "bolt_hole_diameter_m": 0.008,
        "bolt_hole_count": 6,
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
                    "wedge.gcode",
                    "drawing.svg",
                    "drawing.dxf",
                    "drawing.pdf",
                    "drawing.json",
                    "faces.json",
                    "geometry-qa.json",
                    "mesh-gate.json",
                    "cam-plan.json",
                },
            )
            self.assertEqual(manifest["engine"], ENGINE_ID)
            self.assertEqual(manifest["template"], "wedge-2d")
            self.assertEqual(manifest["mesh"]["gate"], "mesh-gate.json")
            self.assertTrue(manifest["mesh"]["passed"])
            self.assertEqual(manifest["mesh"]["dimension"], 2)
            self.assertTrue(manifest["cam"]["passed"])
            self.assertEqual(manifest["cam"]["plan"], "cam-plan.json")
            self.assertEqual(manifest["cam"]["gcode"], "wedge.gcode")
            self.assertEqual(manifest["cam"]["operations"], 1)
            published = {item["name"]: item for item in manifest["published_artifacts"]}
            self.assertEqual(
                set(published),
                {
                    "wedge.step",
                    "wedge.dxf",
                    "wedge.msh",
                    "wedge.su2",
                    "wedge.gcode",
                    "drawing.svg",
                    "drawing.dxf",
                    "drawing.pdf",
                    "drawing.json",
                    "faces.json",
                    "geometry-qa.json",
                    "mesh-gate.json",
                    "cam-plan.json",
                },
            )
            self.assertTrue(manifest["drawing"]["passed"])
            self.assertEqual(manifest["drawing"]["sheet"], "drawing.pdf")
            self.assertEqual(manifest["drawing"]["formats"], ["pdf", "dxf", "svg", "json"])
            self.assertFalse(manifest["drawing"]["dwg_supported"])
            self.assertEqual(manifest["drawing"]["title_block"]["project"], "AEROFORGE")
            self.assertTrue((workdir / "wedge.dxf").is_file())
            self.assertTrue((workdir / "drawing.pdf").read_bytes().startswith(b"%PDF"))
            for item in published.values():
                self.assertTrue(item["required"])
                self.assertGreater(item["bytes"], 0)
            gate = json.loads((workdir / "mesh-gate.json").read_text(encoding="utf-8"))
            self.assertEqual(gate["schema"], "aeroforge.mesh-gate.v1")
            self.assertTrue(gate["passed"])
            self.assertEqual(gate["dimension"], 2)
            self.assertEqual(set(gate["tags"]), {"inlet", "outlet", "farfield", "wall"})
            cam_plan = json.loads((workdir / "cam-plan.json").read_text(encoding="utf-8"))
            self.assertEqual(cam_plan["schema"], "aeroforge.cam-plan.v1")
            self.assertTrue(cam_plan["passed"])
            gcode = (workdir / "wedge.gcode").read_text(encoding="utf-8")
            self.assertIn("(TOOL: T1)", gcode)
            self.assertNotIn("M6", gcode)
            self.assertTrue(gcode.rstrip().endswith("M30\n%"))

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
                    "part.gcode",
                    "drawing.svg",
                    "drawing.dxf",
                    "drawing.pdf",
                    "drawing.json",
                    "faces.json",
                    "geometry-qa.json",
                    "mesh-gate.json",
                    "cam-plan.json",
                },
            )
            qa = json.loads((workdir / "geometry-qa.json").read_text(encoding="utf-8"))
            self.assertTrue(qa["passed"])
            self.assertEqual(manifest["template"], "mounting-bracket-3d")
            self.assertEqual(manifest["mesh"]["gate"], "mesh-gate.json")
            self.assertTrue(manifest["mesh"]["passed"])
            self.assertEqual(manifest["mesh"]["dimension"], 3)
            self.assertTrue(manifest["cam"]["passed"])
            self.assertEqual(manifest["cam"]["gcode"], "part.gcode")
            self.assertEqual(manifest["cam"]["operations"], 2)
            self.assertEqual(manifest["drawing"]["passed"], True)
            self.assertEqual(manifest["drawing"]["sheet"], "drawing.pdf")
            self.assertEqual(manifest["drawing"]["formats"], ["pdf", "dxf", "svg", "json"])
            self.assertFalse(manifest["drawing"]["dwg_supported"])
            self.assertTrue((workdir / "drawing.pdf").read_bytes().startswith(b"%PDF"))
            self.assertTrue((workdir / "drawing.dxf").is_file())
            self.assertTrue((workdir / "drawing.svg").is_file())
            drawing_json = json.loads((workdir / "drawing.json").read_text(encoding="utf-8"))
            self.assertEqual(drawing_json["schema"], "aeroforge.drawing.v1")
            self.assertTrue(drawing_json["passed"])
            cam_plan = json.loads((workdir / "cam-plan.json").read_text(encoding="utf-8"))
            self.assertTrue(cam_plan["passed"])
            self.assertEqual(len(cam_plan["operations"][0]["holes"]), 4)
            gate = json.loads((workdir / "mesh-gate.json").read_text(encoding="utf-8"))
            self.assertEqual(gate["schema"], "aeroforge.mesh-gate.v2")
            self.assertTrue(gate["passed"])
            self.assertEqual(gate["dimension"], 3)
            self.assertEqual(
                set(gate["tags"]),
                {"base_bottom", "base_top", "outer_wall", "mounting_holes"},
            )

    def test_runner_propagates_drawing_title_block_and_sheet_size(self):
        drawing = {
            "title": "CUSTOM BRACKET",
            "drawing_number": "AF-CUSTOM-01",
            "revision": "C",
            "material": "STEEL 304",
            "project": "AEROFORGE CUSTOM",
            "approved_by": "J DOE",
            "notes": "DEBURR ALL EDGES",
            "sheet_size": "A4",
        }
        request = {**BRACKET_REQUEST, "drawing": drawing}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            os.environ, {"AEROFORGE_DRAWING_DATE": "2026-12-24"}
        ):
            workdir = Path(tmp)
            outcome = run_cad_engine(make_context(workdir, request))
            self.assertEqual(outcome.status, "succeeded", outcome.error_detail)
            manifest, _artifacts = load_publication_artifacts(
                workdir,
                expect_engine=ENGINE_ID,
                expect_engine_version=ENGINE_VERSION,
            )
            self.assertEqual(manifest["drawing"]["sheet_size"], "A4")
            title_block = manifest["drawing"]["title_block"]
            for key, value in drawing.items():
                self.assertEqual(title_block[key], value)
            self.assertTrue((workdir / "drawing.pdf").read_bytes().startswith(b"%PDF"))
            drawing_json = json.loads((workdir / "drawing.json").read_text(encoding="utf-8"))
            self.assertEqual(drawing_json["sheet_size"], "A4")
            for key, value in drawing.items():
                self.assertEqual(drawing_json["title_block"][key], value)
            self.assertEqual(title_block["date"], "2026-12-24")
            svg = (workdir / "drawing.svg").read_text(encoding="utf-8")
            self.assertIn("AEROFORGE CUSTOM", svg)
            self.assertIn("J DOE", svg)
            self.assertIn("DEBURR ALL EDGES", svg)

    def test_runner_generates_wedge_drawing_with_custom_title_block(self):
        request = {
            **WEDGE_REQUEST,
            "drawing": {
                "title": "WEDGE 10 DEG",
                "drawing_number": "AF-WEDGE-10",
                "project": "AEROFORGE WEDGE",
                "approved_by": "A SMITH",
                "notes": "REFERENCE ONLY",
                "sheet_size": "A4",
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            outcome = run_cad_engine(make_context(workdir, request))
            self.assertEqual(outcome.status, "succeeded", outcome.error_detail)
            manifest, artifacts = load_publication_artifacts(
                workdir,
                expect_engine=ENGINE_ID,
                expect_engine_version=ENGINE_VERSION,
            )
            self.assertIn("wedge.dxf", {artifact.name for artifact in artifacts})
            self.assertEqual(manifest["drawing"]["sheet_size"], "A4")
            title_block = manifest["drawing"]["title_block"]
            for key, value in request["drawing"].items():
                self.assertEqual(title_block[key], value)
            self.assertTrue((workdir / "drawing.pdf").read_bytes().startswith(b"%PDF"))
            self.assertIn("WEDGE 10 DEG", (workdir / "drawing.svg").read_text(encoding="utf-8"))

    def test_runner_clears_stale_artifacts_before_validation_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            stale_names = (
                "manifest.json",
                "faces.json",
                "geometry-qa.json",
                "drawing.json",
                "drawing.dwg",
                "wedge.step",
                "model.gcode",
                "cam-plan.json",
            )
            for name in stale_names:
                (workdir / name).write_text("stale", encoding="utf-8")
            request = {**WEDGE_REQUEST, "parameters": {"theta_deg": 30.0}}
            outcome = run_cad_engine(make_context(workdir, request))
            self.assertEqual(outcome.status, "failed")
            for name in stale_names:
                self.assertFalse((workdir / name).exists(), name)

    def test_runner_rejects_invalid_drawing_config_fail_closed(self):
        request = {**BRACKET_REQUEST, "drawing": {"sheet_size": "A5"}}
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            outcome = run_cad_engine(make_context(workdir, request))
            self.assertEqual(outcome.status, "failed")
            self.assertEqual(outcome.error_code, "cad_build_failed")
            self.assertIn("sheet_size", outcome.error_detail or "")
            self.assertFalse((workdir / "manifest.json").exists())
            self.assertFalse((workdir / "drawing.json").exists())

    def test_runner_publishes_dwg_when_oda_converter_is_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bindir = root / "bin"
            bindir.mkdir()
            converter = bindir / "ODAFileConverter"
            converter.write_text(
                f"#!{sys.executable}\n"
                "import os\n"
                "import sys\n"
                "from pathlib import Path\n"
                "args = sys.argv[1:]\n"
                "if len(args) >= 7 and args[2].upper().startswith('ACAD') and args[3] in {'DWG', 'DXF'}:\n"
                "    out = Path(args[1]) / f'drawing.{args[3].lower()}'\n"
                "    out.parent.mkdir(parents=True, exist_ok=True)\n"
                "    if args[3] == 'DWG':\n"
                "        out.write_bytes(b'AC1032' + b'0' * 120)\n"
                "    else:\n"
                "        source = Path(os.environ['AEROFORGE_FAKE_DWG_SOURCE_DXF'])\n"
                "        out.write_text(source.read_text(encoding='utf-8'), encoding='utf-8')\n"
                "else:\n"
                "    sys.exit(2)\n",
                encoding="utf-8",
            )
            converter.chmod(0o755)
            workdir = root / "work"
            workdir.mkdir()
            env = dict(os.environ)
            env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
            env["DISPLAY"] = ":99"
            env["AEROFORGE_DWG_CONVERTER"] = "oda"
            env["AEROFORGE_FAKE_DWG_SOURCE_DXF"] = str(workdir / "drawing.dxf")
            with mock.patch.dict(os.environ, env, clear=True):
                outcome = run_cad_engine(make_context(workdir, BRACKET_REQUEST))
            self.assertEqual(outcome.status, "succeeded", outcome.error_detail)
            manifest, artifacts = load_publication_artifacts(
                workdir,
                expect_engine=ENGINE_ID,
                expect_engine_version=ENGINE_VERSION,
            )
            names = {artifact.name for artifact in artifacts}
            self.assertIn("drawing.dwg", names)
            self.assertTrue(manifest["drawing"]["dwg_supported"])
            self.assertIn("dwg", manifest["drawing"]["formats"])
            self.assertEqual(manifest["drawing"]["dwg"], "drawing.dwg")
            self.assertEqual((workdir / "drawing.dwg").read_bytes()[:6], b"AC1032")

    def test_runner_generates_flange_artifacts_and_publishable_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            outcome = run_cad_engine(make_context(workdir, FLANGE_REQUEST))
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
                    "flange.step",
                    "flange.stl",
                    "flange.msh",
                    "flange.gcode",
                    "drawing.svg",
                    "drawing.dxf",
                    "drawing.pdf",
                    "drawing.json",
                    "faces.json",
                    "geometry-qa.json",
                    "mesh-gate.json",
                    "cam-plan.json",
                },
            )
            qa = json.loads((workdir / "geometry-qa.json").read_text(encoding="utf-8"))
            self.assertTrue(qa["passed"])
            self.assertEqual(manifest["template"], "flange-3d")
            self.assertEqual(manifest["mesh"]["gate"], "mesh-gate.json")
            self.assertTrue(manifest["mesh"]["passed"])
            self.assertEqual(manifest["mesh"]["dimension"], 3)
            self.assertTrue(manifest["cam"]["passed"])
            self.assertEqual(manifest["cam"]["gcode"], "flange.gcode")
            self.assertEqual(manifest["cam"]["operations"], 3)
            self.assertTrue(manifest["drawing"]["passed"])
            self.assertEqual(manifest["drawing"]["sheet"], "drawing.pdf")
            self.assertFalse(manifest["drawing"]["dwg_supported"])
            drawing_json = json.loads((workdir / "drawing.json").read_text(encoding="utf-8"))
            self.assertEqual(
                {view["name"] for view in drawing_json["views"]},
                {"front", "top", "right", "isometric"},
            )
            self.assertEqual(drawing_json["capabilities"]["native_dxf_dimensions"], True)
            cam_plan = json.loads((workdir / "cam-plan.json").read_text(encoding="utf-8"))
            self.assertTrue(cam_plan["passed"])
            self.assertEqual(
                [operation["id"] for operation in cam_plan["operations"]],
                ["drill_bolt_holes", "pocket_center_bore", "profile_outer"],
            )
            self.assertEqual(len(cam_plan["operations"][0]["holes"]), 6)
            gate = json.loads((workdir / "mesh-gate.json").read_text(encoding="utf-8"))
            self.assertEqual(gate["schema"], "aeroforge.mesh-gate.v2")
            self.assertTrue(gate["passed"])
            self.assertEqual(gate["dimension"], 3)
            self.assertEqual(
                set(gate["tags"]),
                {"base_bottom", "base_top", "outer_wall", "center_bore", "mounting_holes"},
            )
            gcode = (workdir / "flange.gcode").read_text(encoding="utf-8")
            self.assertEqual(gcode.count("T2 M6"), 1)
            self.assertEqual(gcode.count("T1 M6"), 1)

    def test_runner_applies_optional_cam_overrides(self):
        request = {
            **WEDGE_REQUEST,
            "cam": {
                "stock_thickness_mm": 8.0,
                "tool_diameter_mm": 4.0,
                "feed_mm_min": 420.0,
                "plunge_mm_min": 140.0,
                "spindle_rpm": 11000,
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            outcome = run_cad_engine(make_context(workdir, request))
            self.assertEqual(outcome.status, "succeeded", outcome.error_detail)
            manifest, _artifacts = load_publication_artifacts(
                workdir,
                expect_engine=ENGINE_ID,
                expect_engine_version=ENGINE_VERSION,
            )
            self.assertTrue(manifest["cam"]["passed"])
            cam_plan = json.loads((workdir / "cam-plan.json").read_text(encoding="utf-8"))
            self.assertTrue(cam_plan["passed"])
            self.assertEqual(cam_plan["stock"]["thickness_mm"], 8.0)
            self.assertEqual(cam_plan["settings"]["tool_diameter_mm"], 4.0)
            self.assertEqual(cam_plan["settings"]["spindle_rpm"], 11000)
            gcode = (workdir / "wedge.gcode").read_text(encoding="utf-8")
            self.assertIn("S11000 M3", gcode)
            self.assertIn("F420.000", gcode)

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
