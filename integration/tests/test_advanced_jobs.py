"""End-to-end tests for general CAD templates, drawings, and advanced CAM."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
import uuid

from aeroforge_integration.artifact_contract import load_publication_artifacts
from aeroforge_integration.cad_adapter import _export_step
from aeroforge_integration.cad_runner import ENGINE_ID, ENGINE_VERSION, run_cad_engine
from aeroforge_integration.worker import ExecutionOutcome, JobContext

MACHINE_3AXIS = {
    "name": "test-3axis-surface",
    "axes": 3,
    "max_travel_mm": {"x": 500.0, "y": 500.0, "z": 200.0},
    "max_feed_mm_min": 2000.0,
    "max_spindle_rpm": 12000.0,
    "supports_tool_change": False,
}


def surface_parameters(x_bounds: tuple[float, float], y_bounds: tuple[float, float]) -> dict:
    return {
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
    }


def make_context(workdir: Path, request: dict) -> JobContext:
    return JobContext(
        job_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        attempt=1,
        request=request,
        workdir=workdir,
        cancel_event=threading.Event(),
        deadline=time.monotonic() + 120,
        engine=ENGINE_ID,
    )


class AdvancedJobTests(unittest.TestCase):
    def _assert_common(self, workdir: Path, outcome: ExecutionOutcome, *, stem: str, template: str) -> None:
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
                f"{stem}.step",
                f"{stem}.stl",
                f"{stem}.msh",
                f"{stem}.gcode",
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
        self.assertEqual(manifest["template"], template)
        self.assertTrue(manifest["mesh"]["passed"])
        self.assertEqual(manifest["mesh"]["dimension"], 3)
        self.assertTrue(manifest["cam"]["passed"])
        self.assertEqual(manifest["cam"]["gcode"], f"{stem}.gcode")
        self.assertTrue(manifest["drawing"]["passed"])
        self.assertEqual(manifest["drawing"]["sheet"], "drawing.pdf")
        self.assertEqual(manifest["drawing"]["formats"], ["pdf", "dxf", "svg", "json"])
        self.assertFalse(manifest["drawing"]["dwg_supported"])

        qa = json.loads((workdir / "geometry-qa.json").read_text(encoding="utf-8"))
        self.assertTrue(qa["passed"])
        drawing = json.loads((workdir / "drawing.json").read_text(encoding="utf-8"))
        self.assertEqual(drawing["schema"], "aeroforge.drawing.v1")
        self.assertTrue(drawing["passed"])
        self.assertTrue((workdir / "drawing.pdf").read_bytes().startswith(b"%PDF"))
        self.assertTrue(drawing["capabilities"]["native_dxf_dimensions"])
        self.assertFalse(drawing["capabilities"]["dwg"]["supported"])

        cam_plan = json.loads((workdir / "cam-plan.json").read_text(encoding="utf-8"))
        self.assertTrue(cam_plan["passed"])
        self.assertEqual(cam_plan["process_id"], "surface_3d")
        self.assertTrue(cam_plan["checks"]["geometry_matches_request"])
        self.assertTrue(cam_plan["checks"]["machine_validation"])
        self.assertTrue(cam_plan["machine_validation"]["passed"])
        gcode_bytes = (workdir / f"{stem}.gcode").read_bytes()
        self.assertEqual(
            cam_plan["gcode"]["sha256"],
            hashlib.sha256(gcode_bytes).hexdigest(),
        )
        self.assertTrue(gcode_bytes.startswith(b"%\n(AEROFORGE CAM"))
        self.assertTrue(gcode_bytes.rstrip().endswith(b"M30\n%"))

    def _surface_request(self, template: str, parameters: dict, x_bounds, y_bounds) -> dict:
        return {
            "schema": "aeroforge.cad-request.v1",
            "template": template,
            "units": "m",
            "parameters": parameters,
            "cam": {
                "process": "surface_3d",
                "process_parameters": surface_parameters(x_bounds, y_bounds),
                "machine": MACHINE_3AXIS,
            },
        }

    def test_general_3d_feature_tree_runs_end_to_end(self):
        request = self._surface_request(
            "general-3d",
            {
                "features": [
                    {
                        "type": "box",
                        "length_m": 0.08,
                        "width_m": 0.04,
                        "height_m": 0.02,
                    }
                ]
            },
            (-40.0, 40.0),
            (-20.0, 20.0),
        )
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            outcome = run_cad_engine(make_context(workdir, request))
            self._assert_common(workdir, outcome, stem="model", template="general-3d")
            faces = json.loads((workdir / "faces.json").read_text(encoding="utf-8"))
            self.assertEqual(faces["provenance"], "CADQUERY_GENERATED")
            self.assertEqual(faces["solid_count"], 1)
            self.assertGreater(faces["expected_volume_m3"], 0.0)

    def test_step_import_runs_end_to_end(self):
        import cadquery as cq

        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            source_path = workdir / "source-box.step"
            _export_step(cq, cq.Workplane("XY").box(0.08, 0.04, 0.02).val(), source_path)
            encoded = base64.b64encode(source_path.read_bytes()).decode("ascii")
            request = self._surface_request(
                "step-import-3d",
                {"step_base64": encoded, "name": "imported-box"},
                (-40.0, 40.0),
                (-20.0, 20.0),
            )
            outcome = run_cad_engine(make_context(workdir, request))
            self._assert_common(workdir, outcome, stem="imported", template="step-import-3d")
            faces = json.loads((workdir / "faces.json").read_text(encoding="utf-8"))
            self.assertEqual(faces["provenance"], "STEP_IMPORTED")
            self.assertEqual(faces["step_import"]["name"], "imported-box")
            self.assertEqual(
                faces["step_import"]["bytes"], len(base64.b64decode(encoded))
            )
            payload = json.dumps(faces)
            self.assertNotIn(encoded, payload)
            manifest, _artifacts = load_publication_artifacts(
                workdir,
                expect_engine=ENGINE_ID,
                expect_engine_version=ENGINE_VERSION,
            )
            manifest_payload = json.dumps(manifest)
            self.assertNotIn(encoded, manifest_payload)
            self.assertTrue(
                manifest["parameters"]["step_base64"].startswith("<redacted:")
            )

    def test_pattern_a4_drawing_and_indexed_5_axis_cam_run_end_to_end(self):
        drawing = {
            "title": "PATTERN PLATE",
            "drawing_number": "AF-E2E-2026-01",
            "revision": "C",
            "material": "AL 6061-T6",
            "sheet_size": "A4",
        }
        request = {
            "schema": "aeroforge.cad-request.v1",
            "template": "general-3d",
            "units": "m",
            "parameters": {
                "features": [
                    {
                        "type": "box",
                        "length_m": 0.03,
                        "width_m": 0.04,
                        "height_m": 0.008,
                        "translate_m": [-0.02, 0.0, -0.004],
                    },
                    {
                        "type": "linear_pattern",
                        "direction": [1.0, 0.0, 0.0],
                        "spacing_m": 0.02,
                        "count": 2,
                    },
                ]
            },
            "cam": {
                "process": "indexed_5_axis",
                "process_parameters": {
                    "holes": [
                        {
                            "a_deg": 30.0,
                            "c_deg": 0.0,
                            "x_mm": 10.0,
                            "y_mm": 0.0,
                            "depth_mm": 4.0,
                        },
                        {
                            "a_deg": -30.0,
                            "c_deg": 90.0,
                            "x_mm": 0.0,
                            "y_mm": 10.0,
                            "depth_mm": 4.0,
                        },
                    ],
                    "spindle_rpm": 3000.0,
                    "feed_mm_min": 400.0,
                    "plunge_mm_min": 100.0,
                    "safe_z_mm": 15.0,
                },
                "machine": {
                    "name": "e2e-5axis-indexed",
                    "axes": 5,
                    "max_travel_mm": {"x": 200.0, "y": 200.0, "z": 100.0},
                    "max_feed_mm_min": 2000.0,
                    "max_spindle_rpm": 12000.0,
                    "supports_tool_change": False,
                    "max_a_deg": 120.0,
                    "max_c_deg": 360.0,
                },
            },
            "drawing": drawing,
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
            names = {artifact.name for artifact in artifacts}
            self.assertEqual(
                names,
                {
                    "manifest.json",
                    "model.step",
                    "model.stl",
                    "model.msh",
                    "model.gcode",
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

            faces = json.loads((workdir / "faces.json").read_text(encoding="utf-8"))
            self.assertEqual(faces["template"], "general-3d")
            self.assertEqual(faces["provenance"], "CADQUERY_GENERATED")
            self.assertEqual(faces["solid_count"], 1)
            self.assertAlmostEqual(faces["expected_bounds_m"]["x"][0], -0.035, places=6)
            self.assertAlmostEqual(faces["expected_bounds_m"]["x"][1], 0.015, places=6)
            self.assertAlmostEqual(faces["expected_bounds_m"]["z"][1], 0.0, places=6)
            qa = json.loads((workdir / "geometry-qa.json").read_text(encoding="utf-8"))
            self.assertTrue(qa["passed"])

            self.assertTrue(manifest["mesh"]["passed"])
            self.assertEqual(manifest["mesh"]["dimension"], 3)
            self.assertTrue(manifest["drawing"]["passed"])
            self.assertEqual(manifest["drawing"]["sheet"], "drawing.pdf")
            self.assertEqual(manifest["drawing"]["sheet_size"], "A4")
            self.assertEqual(manifest["drawing"]["title_block"]["sheet_size"], "A4")
            for key, value in drawing.items():
                self.assertEqual(manifest["drawing"]["title_block"][key], value)
            self.assertFalse(manifest["drawing"]["dwg_supported"])
            drawing_json = json.loads((workdir / "drawing.json").read_text(encoding="utf-8"))
            self.assertTrue(drawing_json["passed"])
            self.assertEqual(drawing_json["sheet_size"], "A4")
            self.assertEqual(drawing_json["sheet_width_mm"], 297.0)
            self.assertEqual(drawing_json["sheet_height_mm"], 210.0)
            for key, value in drawing.items():
                self.assertEqual(drawing_json["title_block"][key], value)
            self.assertTrue(drawing_json["capabilities"]["native_dxf_dimensions"])
            self.assertFalse(drawing_json["capabilities"]["dwg"]["supported"])
            self.assertTrue((workdir / "drawing.pdf").read_bytes().startswith(b"%PDF"))

            self.assertTrue(manifest["cam"]["passed"])
            self.assertEqual(manifest["cam"]["gcode"], "model.gcode")
            cam_plan = json.loads((workdir / "cam-plan.json").read_text(encoding="utf-8"))
            self.assertTrue(cam_plan["passed"], cam_plan["checks"])
            self.assertEqual(cam_plan["process_id"], "indexed_5_axis")
            self.assertEqual(cam_plan["process"], "cnc_milling_5_axis_indexed")
            self.assertTrue(cam_plan["checks"]["geometry_matches_request"])
            self.assertTrue(cam_plan["checks"]["toolpath_in_bounds"])
            self.assertTrue(cam_plan["checks"]["five_axis_machine_available"])
            self.assertTrue(cam_plan["checks"]["angles_within_rotary_limits"])
            self.assertTrue(cam_plan["checks"]["machine_validation"])
            self.assertTrue(cam_plan["machine_validation"]["passed"])
            gcode_bytes = (workdir / "model.gcode").read_bytes()
            self.assertEqual(
                cam_plan["gcode"]["sha256"],
                hashlib.sha256(gcode_bytes).hexdigest(),
            )
            self.assertIn(b"G0 A30.000 C0.000", gcode_bytes)
            self.assertIn(b"G0 A-30.000 C90.000", gcode_bytes)
            self.assertIn(b"G1 Z-4.000 F100.000", gcode_bytes)
            self.assertTrue(gcode_bytes.startswith(b"%\n(AEROFORGE CAM"))
            self.assertTrue(gcode_bytes.rstrip().endswith(b"M30\n%"))

    def test_mated_assembly_a2_drawing_and_contour_5_axis_run_end_to_end(self):
        import ezdxf

        drawing_config = {
            "title": "MATED TORUS ASSEMBLY",
            "drawing_number": "AF-E2E-2026-05",
            "revision": "D",
            "material": "STEEL 4140",
            "sheet_size": "A2",
        }
        request = {
            "schema": "aeroforge.cad-request.v1",
            "template": "assembly-3d",
            "units": "m",
            "parameters": {
                "name": "mated-torus-assembly",
                "components": [
                    {
                        "name": "plate",
                        "features": [
                            {
                                "type": "box",
                                "length_m": 0.08,
                                "width_m": 0.06,
                                "height_m": 0.01,
                            },
                            {
                                "type": "hole",
                                "diameter_m": 0.008,
                                "position_m": [0.0, 0.0, 0.005],
                                "through": True,
                            },
                        ],
                    },
                    {
                        "name": "boss",
                        "features": [
                            {
                                "type": "torus",
                                "major_radius_m": 0.012,
                                "minor_radius_m": 0.003,
                            }
                        ],
                        "translation_m": [0.05, 0.0, 0.0],
                    },
                ],
                "mates": [
                    {
                        "type": "coincident",
                        "component": "boss",
                        "target": "plate",
                        "component_point_m": [0.0, 0.0, -0.003],
                        "target_point_m": [0.0, 0.0, 0.005],
                    }
                ],
            },
            "cam": {
                "process": "contour_5_axis",
                "process_parameters": {
                    "path": [
                        {
                            "x_mm": -20.0,
                            "y_mm": -10.0,
                            "z_mm": 0.0,
                            "a_deg": -20.0,
                            "c_deg": 0.0,
                        },
                        {
                            "x_mm": 0.0,
                            "y_mm": 0.0,
                            "z_mm": 2.5,
                            "a_deg": 0.0,
                            "c_deg": 45.0,
                        },
                        {
                            "x_mm": 20.0,
                            "y_mm": 10.0,
                            "z_mm": 5.0,
                            "a_deg": 20.0,
                            "c_deg": 90.0,
                        },
                    ],
                    "tool_diameter_mm": 3.0,
                    "spindle_rpm": 8000.0,
                    "feed_mm_min": 600.0,
                },
                "machine": {
                    "name": "e2e-5axis-contour",
                    "axes": 5,
                    "max_travel_mm": {"x": 200.0, "y": 200.0, "z": 200.0},
                    "max_feed_mm_min": 2000.0,
                    "max_spindle_rpm": 12000.0,
                    "supports_tool_change": False,
                    "max_a_deg": 90.0,
                    "max_c_deg": 360.0,
                },
            },
            "drawing": drawing_config,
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
            names = {artifact.name for artifact in artifacts}
            self.assertEqual(
                names,
                {
                    "manifest.json",
                    "assembly.step",
                    "assembly.stl",
                    "assembly.msh",
                    "assembly.gcode",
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
            self.assertEqual(manifest["template"], "assembly-3d")
            self.assertTrue(manifest["mesh"]["passed"])
            self.assertEqual(manifest["mesh"]["dimension"], 3)
            self.assertTrue(manifest["cam"]["passed"])
            self.assertEqual(manifest["cam"]["gcode"], "assembly.gcode")

            faces = json.loads((workdir / "faces.json").read_text(encoding="utf-8"))
            self.assertEqual(faces["template"], "assembly-3d")
            self.assertEqual(faces["provenance"], "CADQUERY_ASSEMBLY_GENERATED")
            self.assertEqual(faces["solid_count"], 2)
            self.assertEqual(faces["component_count"], 2)
            self.assertEqual(
                faces["assembly"]["name"], "mated-torus-assembly"
            )
            components = {
                item["name"]: item for item in faces["assembly"]["components"]
            }
            self.assertEqual(components["plate"]["translation_m"], [0.0, 0.0, 0.0])
            for actual, expected in zip(
                components["boss"]["translation_m"], [0.0, 0.0, 0.008]
            ):
                self.assertAlmostEqual(actual, expected, delta=1e-9)
            for actual, expected in zip(
                components["boss"]["bounds_m"]["z"], [0.005, 0.011]
            ):
                self.assertAlmostEqual(actual, expected, delta=1e-6)
            mate = faces["assembly"]["mates"][0]
            self.assertEqual(mate["type"], "coincident")
            self.assertEqual(mate["component"], "boss")
            self.assertEqual(mate["target"], "plate")
            for actual, expected in zip(
                mate["resolved_translation_m"], [0.0, 0.0, 0.008]
            ):
                self.assertAlmostEqual(actual, expected, delta=1e-9)

            qa = json.loads((workdir / "geometry-qa.json").read_text(encoding="utf-8"))
            self.assertTrue(qa["passed"], qa.get("checks"))
            self.assertTrue(all(qa["checks"].values()))

            self.assertTrue(manifest["drawing"]["passed"])
            self.assertEqual(manifest["drawing"]["sheet"], "drawing.pdf")
            self.assertEqual(manifest["drawing"]["sheet_size"], "A2")
            self.assertFalse(manifest["drawing"]["dwg_supported"])
            for key, value in drawing_config.items():
                self.assertEqual(manifest["drawing"]["title_block"][key], value)

            drawing_json = json.loads(
                (workdir / "drawing.json").read_text(encoding="utf-8")
            )
            self.assertTrue(drawing_json["passed"])
            self.assertEqual(drawing_json["sheet_size"], "A2")
            self.assertEqual(drawing_json["sheet_width_mm"], 594.0)
            self.assertEqual(drawing_json["sheet_height_mm"], 420.0)
            self.assertEqual(drawing_json["paper_space_layout"], "Sheet")
            self.assertTrue(drawing_json["capabilities"]["native_dxf_dimensions"])
            self.assertFalse(drawing_json["capabilities"]["dwg"]["supported"])
            for key, value in drawing_config.items():
                self.assertEqual(drawing_json["title_block"][key], value)
            measurements = {
                (dim["view"], dim["label"]): dim["measurement_mm"]
                for dim in drawing_json["dimensions"]
            }
            self.assertAlmostEqual(
                measurements[("front", "FRONT WIDTH")], 80.0, places=3
            )
            pdf_bytes = (workdir / "drawing.pdf").read_bytes()
            self.assertTrue(pdf_bytes.startswith(b"%PDF"))
            self.assertTrue(pdf_bytes.rstrip().endswith(b"%%EOF"))

            dxf_doc = ezdxf.readfile(workdir / "drawing.dxf")
            self.assertIn("Sheet", dxf_doc.layouts)
            dxf_dimensions = list(dxf_doc.modelspace().query("DIMENSION"))
            linear_dxf = [entity for entity in dxf_dimensions if int(entity.dimtype) in (0, 1)]
            circular_dxf = [entity for entity in dxf_dimensions if int(entity.dimtype) == 3]
            self.assertEqual(len(linear_dxf), 6)
            self.assertEqual(len(circular_dxf), 3)
            self.assertEqual(len(dxf_dimensions), 9)
            self.assertEqual(
                len([dim for dim in drawing_json["dimensions"] if dim.get("kind") == "linear"]),
                6,
            )
            self.assertEqual(
                len([dim for dim in drawing_json["dimensions"] if dim.get("kind") == "diameter"]),
                3,
            )
            paper_layout = dxf_doc.layouts.get("Sheet")
            layout_attrs = paper_layout.dxf_layout.dxf
            self.assertEqual(float(layout_attrs.get("paper_width")), 594.0)
            self.assertEqual(float(layout_attrs.get("paper_height")), 420.0)

            cam_plan = json.loads(
                (workdir / "cam-plan.json").read_text(encoding="utf-8")
            )
            self.assertTrue(cam_plan["passed"], cam_plan["checks"])
            self.assertEqual(cam_plan["process_id"], "contour_5_axis")
            self.assertEqual(cam_plan["process"], "cnc_milling_5_axis_contour")
            self.assertTrue(cam_plan["checks"]["geometry_matches_request"])
            self.assertTrue(cam_plan["checks"]["toolpath_in_bounds"])
            self.assertTrue(cam_plan["checks"]["five_axis_machine_available"])
            self.assertTrue(cam_plan["checks"]["angles_within_rotary_limits"])
            self.assertTrue(cam_plan["checks"]["machine_validation"])
            self.assertTrue(cam_plan["machine_validation"]["passed"])
            gcode_bytes = (workdir / "assembly.gcode").read_bytes()
            self.assertEqual(
                cam_plan["gcode"]["sha256"],
                hashlib.sha256(gcode_bytes).hexdigest(),
            )
            self.assertIn(
                b"G0 X-20.000 Y-10.000 A-20.000 C0.000", gcode_bytes
            )
            self.assertIn(
                b"G1 X20.000 Y10.000 Z5.000 A20.000 C90.000 F600.000",
                gcode_bytes,
            )
            self.assertTrue(gcode_bytes.startswith(b"%\n(AEROFORGE CAM"))
            self.assertTrue(gcode_bytes.rstrip().endswith(b"M30\n%"))

            manifest_parameters = json.dumps(manifest["parameters"])
            self.assertNotIn("step_base64", manifest_parameters)
            self.assertNotIn("base64", manifest_parameters)
            self.assertNotIn(base64.b64encode(b"ISO").decode(), manifest_parameters)

    def test_assembly_runs_end_to_end(self):
        component_params = {
            "type": "box",
            "length_m": 0.04,
            "width_m": 0.04,
            "height_m": 0.02,
        }
        request = self._surface_request(
            "assembly-3d",
            {
                "name": "plate-pair",
                "components": [
                    {
                        "name": "left-plate",
                        "features": [component_params],
                        "translation_m": [-0.025, 0.0, 0.0],
                    },
                    {
                        "name": "right-plate",
                        "features": [component_params],
                        "translation_m": [0.025, 0.0, 0.0],
                    },
                ]
            },
            (-45.0, 45.0),
            (-20.0, 20.0),
        )
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            outcome = run_cad_engine(make_context(workdir, request))
            self._assert_common(workdir, outcome, stem="assembly", template="assembly-3d")
            faces = json.loads((workdir / "faces.json").read_text(encoding="utf-8"))
            self.assertEqual(faces["provenance"], "CADQUERY_ASSEMBLY_GENERATED")
            self.assertEqual(faces["solid_count"], 2)
            self.assertEqual(faces["component_count"], 2)
            self.assertEqual(faces["assembly"]["name"], "plate-pair")
            self.assertEqual(
                [item["name"] for item in faces["assembly"]["components"]],
                ["left-plate", "right-plate"],
            )
            self.assertEqual(
                [item["translation_m"] for item in faces["assembly"]["components"]],
                [[-0.025, 0.0, 0.0], [0.025, 0.0, 0.0]],
            )
            mesh_gate = json.loads((workdir / "mesh-gate.json").read_text(encoding="utf-8"))
            self.assertEqual(mesh_gate["schema"], "aeroforge.mesh-gate.v2")
            self.assertEqual(set(mesh_gate["tags"]), {"body"})


if __name__ == "__main__":
    unittest.main()
