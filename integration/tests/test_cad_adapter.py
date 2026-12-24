"""Real CadQuery contract tests for the deterministic CAD adapter."""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from aeroforge_integration import cad_adapter
from aeroforge_integration.cad_adapter import build_cad, build_step
from aeroforge_integration.cad_contract import validate_cad_request
from aeroforge_integration.cad_qa import verify_step_artifact
from aeroforge_integration.cad_templates import build_cad_shape, describe_shape_entities


GENERAL_CAM = {
    "process": "surface_3d",
    "process_parameters": {
        "surface": {
            "x_mm": [0.0, 10.0],
            "y_mm": [0.0, 10.0],
            "z_mm": [[0.0, 1.0], [0.0, 1.0]],
        },
        "tool_diameter_mm": 2.0,
        "stepover_mm": 1.0,
        "spindle_rpm": 8000.0,
        "feed_mm_min": 500.0,
    },
    "machine": {
        "name": "test-3axis-surface",
        "axes": 3,
        "max_travel_mm": {"x": 500.0, "y": 500.0, "z": 200.0},
        "max_feed_mm_min": 2000.0,
        "max_spindle_rpm": 12000.0,
        "supports_tool_change": False,
    },
}


def bracket_request(**overrides):
    parameters = {
        "length_m": 0.12,
        "width_m": 0.08,
        "thickness_m": 0.006,
        "hole_diameter_m": 0.008,
        "hole_inset_m": 0.012,
        "corner_radius_m": 0.004,
    }
    parameters.update(overrides)
    return {"template": "mounting-bracket-3d", "parameters": parameters}


def flange_request(**overrides):
    parameters = {
        "outer_diameter_m": 0.12,
        "thickness_m": 0.008,
        "bore_diameter_m": 0.04,
        "bolt_circle_diameter_m": 0.09,
        "bolt_hole_diameter_m": 0.008,
        "bolt_hole_count": 6,
    }
    parameters.update(overrides)
    return {"template": "flange-3d", "parameters": parameters}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class CadAdapterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_legacy_wedge_build_step_writes_qa_tags_and_dxf(self):
        outdir = self.tmp / "wedge"
        metadata = build_step(outdir, theta_deg=10.0)

        self.assertEqual(metadata["schema"], "aeroforge.geometry.v2")
        self.assertEqual(metadata["template"], "wedge-2d")
        self.assertEqual(metadata["provenance"], "CADQUERY_GENERATED")
        self.assertEqual(metadata["tool"]["name"], "CadQuery")
        self.assertEqual(metadata["tool"]["version"], "2.5.2")
        self.assertEqual(metadata["tool"]["kernel"], "OpenCascade")
        self.assertEqual(metadata["units"], "m")
        self.assertEqual(metadata["dimension"], 2)
        self.assertEqual(metadata["parameters"], {"theta_deg": 10.0})
        self.assertEqual(metadata["expected_bounds_m"]["x"], [-1.0, 3.0])
        self.assertEqual(metadata["expected_bounds_m"]["y"], [0.0, 1.0])
        self.assertEqual(metadata["expected_bounds_m"]["z"], [0.0, 0.0])
        self.assertIsNone(metadata["expected_volume_m3"])
        self.assertIn("boundary_tags", metadata)
        self.assertEqual(
            set(metadata["tags"]),
            {"inlet", "outlet", "farfield", "wall"},
        )
        self.assertEqual(
            {name: len(items) for name, items in metadata["tags"].items()},
            {"inlet": 1, "outlet": 1, "farfield": 1, "wall": 3},
        )

        step_path = outdir / "wedge.step"
        dxf_path = outdir / "wedge.dxf"
        qa_path = outdir / "geometry-qa.json"
        faces_path = outdir / "faces.json"
        for path in (step_path, dxf_path, qa_path, faces_path):
            self.assertTrue(path.is_file(), path.name)
            self.assertGreater(path.stat().st_size, 0, path.name)
        self.assertEqual(metadata["step"]["path"], "wedge.step")
        self.assertEqual(metadata["step"]["sha256"], sha256(step_path))
        self.assertEqual(metadata["step"]["bytes"], step_path.stat().st_size)
        self.assertEqual(set(metadata["exports"]), {"step", "dxf"})
        self.assertEqual(metadata["exports"]["dxf"]["sha256"], sha256(dxf_path))
        self.assertEqual(metadata["qa"], {
            "path": "geometry-qa.json",
            "sha256": sha256(qa_path),
            "passed": True,
        })
        self.assertEqual(json.loads(faces_path.read_text(encoding="utf-8")), metadata)

        qa = json.loads(qa_path.read_text(encoding="utf-8"))
        self.assertEqual(qa["schema"], "aeroforge.geometry-qa.v1")
        self.assertTrue(qa["passed"])
        self.assertTrue(all(qa["checks"].values()))
        self.assertEqual(qa["tag_match"]["matched"], {"inlet": 1, "outlet": 1, "farfield": 1, "wall": 3})
        self.assertEqual(qa["tag_match"]["missing"], [])
        self.assertEqual(qa["tag_match"]["unexpected"], [])

    def test_step_export_declares_metre_units_with_metre_coordinates(self):
        outdir = self.tmp / "step-units"
        build_cad(flange_request(), outdir)
        step_text = (outdir / "flange.step").read_text(encoding="utf-8")
        self.assertIn("SI_UNIT($,.METRE.)", step_text)
        self.assertNotIn("SI_UNIT(.MILLI.,.METRE.)", step_text)
        # 120 mm outer diameter is stored as 0.06 m numeric coordinates.
        self.assertIn("6.E-02", step_text)
        self.assertTrue((outdir / "geometry-qa.json").is_file())

    def test_failed_rebuild_removes_stale_outputs(self):
        outdir = self.tmp / "reused"
        build_cad(bracket_request(), outdir)
        self.assertTrue((outdir / "part.step").is_file())
        self.assertTrue((outdir / "part.stl").is_file())
        self.assertTrue((outdir / "faces.json").is_file())
        # Invalid request for the same template must still clear old outputs.
        bad = bracket_request()
        bad["parameters"].pop("length_m")
        with self.assertRaises(ValueError):
            build_cad(bad, outdir)
        for name in ("part.step", "part.stl", "faces.json", "geometry-qa.json"):
            self.assertFalse((outdir / name).exists(), name)

    def test_mounting_bracket_builds_real_solid_with_stl_and_qa(self):
        outdir = self.tmp / "bracket"
        metadata = build_cad(bracket_request(), outdir)

        self.assertEqual(metadata["schema"], "aeroforge.geometry.v2")
        self.assertEqual(metadata["template"], "mounting-bracket-3d")
        self.assertEqual(metadata["dimension"], 3)
        self.assertIsNotNone(metadata["expected_volume_m3"])
        self.assertGreater(metadata["expected_volume_m3"], 0.0)
        self.assertEqual(
            metadata["expected_bounds_m"],
            {"x": [-0.06, 0.06], "y": [-0.04, 0.04], "z": [0.0, 0.006]},
        )
        self.assertEqual(
            set(metadata["tags"]),
            {"base_bottom", "base_top", "outer_wall", "mounting_holes"},
        )
        self.assertEqual(len(metadata["tags"]["base_bottom"]), 1)
        self.assertEqual(len(metadata["tags"]["base_top"]), 1)
        self.assertEqual(len(metadata["tags"]["mounting_holes"]), 4)
        self.assertEqual(len(metadata["tags"]["outer_wall"]), 8)
        self.assertEqual(
            sum(len(items) for items in metadata["tags"].values()),
            14,
        )

        for name in ("part.step", "part.stl", "geometry-qa.json", "faces.json"):
            path = outdir / name
            self.assertTrue(path.is_file(), name)
            self.assertGreater(path.stat().st_size, 0, name)
        self.assertEqual(set(metadata["exports"]), {"step", "stl"})
        self.assertEqual(metadata["exports"]["stl"]["sha256"], sha256(outdir / "part.stl"))
        qa = json.loads((outdir / "geometry-qa.json").read_text(encoding="utf-8"))
        self.assertTrue(qa["passed"])
        self.assertTrue(all(qa["checks"].values()))
        self.assertEqual(qa["tag_match"]["missing"], [])
        self.assertEqual(qa["tag_match"]["unexpected"], [])
        self.assertGreater(qa["actual"]["volume_m3"], 0.0)
        self.assertEqual(qa["actual"]["solid_count"], 1)

    def test_mounting_bracket_zero_fillet_tags_all_faces_without_extras(self):
        outdir = self.tmp / "bracket-nofillet"
        metadata = build_cad(bracket_request(corner_radius_m=0.0), outdir)
        self.assertEqual(len(metadata["tags"]["outer_wall"]), 4)
        self.assertEqual(
            sum(len(items) for items in metadata["tags"].values()),
            10,
        )
        qa = json.loads((outdir / "geometry-qa.json").read_text(encoding="utf-8"))
        self.assertTrue(qa["passed"])
        self.assertEqual(qa["actual"]["face_count"], 10)

    def test_flange_builds_real_solid_with_bore_bolt_holes_stl_and_qa(self):
        outdir = self.tmp / "flange"
        metadata = build_cad(flange_request(), outdir)

        self.assertEqual(metadata["schema"], "aeroforge.geometry.v2")
        self.assertEqual(metadata["template"], "flange-3d")
        self.assertEqual(metadata["dimension"], 3)
        self.assertEqual(
            metadata["expected_bounds_m"],
            {"x": [-0.06, 0.06], "y": [-0.06, 0.06], "z": [0.0, 0.008]},
        )
        self.assertEqual(
            set(metadata["tags"]),
            {"base_bottom", "base_top", "outer_wall", "center_bore", "mounting_holes"},
        )
        self.assertEqual(
            {name: len(items) for name, items in metadata["tags"].items()},
            {
                "base_bottom": 1,
                "base_top": 1,
                "outer_wall": 1,
                "center_bore": 1,
                "mounting_holes": 6,
            },
        )
        self.assertEqual(
            sum(len(items) for items in metadata["tags"].values()),
            10,
        )
        self.assertGreater(metadata["expected_volume_m3"], 0.0)

        for name in ("flange.step", "flange.stl", "geometry-qa.json", "faces.json"):
            path = outdir / name
            self.assertTrue(path.is_file(), name)
            self.assertGreater(path.stat().st_size, 0, name)
        self.assertEqual(set(metadata["exports"]), {"step", "stl"})
        self.assertEqual(metadata["exports"]["stl"]["sha256"], sha256(outdir / "flange.stl"))
        qa = json.loads((outdir / "geometry-qa.json").read_text(encoding="utf-8"))
        self.assertTrue(qa["passed"])
        self.assertTrue(all(qa["checks"].values()))
        self.assertEqual(qa["tag_match"]["missing"], [])
        self.assertEqual(qa["tag_match"]["unexpected"], [])
        self.assertEqual(qa["actual"]["solid_count"], 1)

    def test_assembly_sidecar_reports_overall_bounds_and_solid_count(self):
        request = {
            "template": "assembly-3d",
            "parameters": {
                "name": "adapter-pair",
                "components": [
                    {
                        "name": "left",
                        "features": [
                            {"type": "box", "length_m": 0.04, "width_m": 0.03, "height_m": 0.01}
                        ],
                        "translation_m": [-0.04, 0.0, 0.0],
                    },
                    {
                        "name": "right",
                        "features": [
                            {"type": "box", "length_m": 0.04, "width_m": 0.03, "height_m": 0.01}
                        ],
                        "translation_m": [0.04, 0.0, 0.0],
                    },
                ],
            },
            "cam": GENERAL_CAM,
        }
        outdir = self.tmp / "assembly-sidecar"
        metadata = build_cad(request, outdir)
        faces = json.loads((outdir / "faces.json").read_text(encoding="utf-8"))
        assembly = faces["assembly"]
        self.assertEqual(assembly["name"], "adapter-pair")
        self.assertEqual(assembly["component_count"], 2)
        self.assertEqual(assembly["solid_count"], 2)
        self.assertEqual(assembly["bounds_m"], metadata["expected_bounds_m"])
        self.assertEqual(assembly["bounds_m"]["x"], [-0.06, 0.06])
        self.assertEqual([item["name"] for item in assembly["components"]], ["left", "right"])
        self.assertEqual(faces["solid_count"], 2)
        qa = json.loads((outdir / "geometry-qa.json").read_text(encoding="utf-8"))
        self.assertTrue(qa["passed"])
        self.assertEqual(qa["actual"]["solid_count"], 2)

    def test_qa_detects_wrong_step_geometry_and_unexpected_tags(self):
        shape, expected = build_cad_shape(
            {"template": "wedge-2d", "parameters": {"theta_deg": 10.0}}
        )
        # Export a different shape under the wedge filename: re-import must fail QA.
        from aeroforge_integration.cad_templates import _require_cadquery

        cq = _require_cadquery()
        wrong_path = self.tmp / "wrong.step"
        cad_adapter._export_step(cq, cq.Workplane("XY").box(1, 1, 1).val(), wrong_path)
        qa, _matched = verify_step_artifact(wrong_path, shape, expected, template="wedge-2d")
        self.assertFalse(qa["passed"])
        self.assertFalse(qa["checks"]["bounds_match"])
        self.assertFalse(qa["checks"]["tags_match"])
        self.assertTrue(qa["tag_match"]["missing"])

    def test_build_cad_writes_failed_qa_and_no_faces_on_export_tamper(self):
        outdir = self.tmp / "tampered"

        def export_wrong_shape(cq, _shape, path):
            cq.exporters.export(
                cq.Workplane("XY").box(0.05, 0.05, 0.05).val(),
                str(path),
                exportType="STEP",
            )

        with mock.patch.object(cad_adapter, "_export_step", side_effect=export_wrong_shape):
            with self.assertRaisesRegex(ValueError, "STEP QA failed"):
                build_cad(bracket_request(), outdir)
        qa_path = outdir / "geometry-qa.json"
        self.assertTrue(qa_path.is_file())
        qa = json.loads(qa_path.read_text(encoding="utf-8"))
        self.assertFalse(qa["passed"])
        self.assertFalse(qa["checks"]["bounds_match"])
        self.assertFalse((outdir / "faces.json").exists())

    def test_verify_step_artifact_rejects_malformed_expected_metadata(self):
        from aeroforge_integration.cad_templates import _require_cadquery

        cq = _require_cadquery()
        shape, expected = build_cad_shape(bracket_request())
        step_path = self.tmp / "bracket.step"
        cad_adapter._export_step(cq, shape, step_path)

        valid_qa, valid_tags = verify_step_artifact(step_path, shape, expected)
        self.assertTrue(valid_qa["passed"])
        self.assertTrue(valid_qa["checks"]["expected_metadata_valid"])
        self.assertTrue(valid_qa["checks"]["actual_bounds_valid"])
        self.assertIn("base_top", valid_tags)

        mutations = [
            ("missing_area", lambda item: item.pop("expected_area_m2"), "expected_area_m2"),
            ("zero_area", lambda item: item.__setitem__("expected_area_m2", 0.0), "expected_area_m2"),
            ("nan_area", lambda item: item.__setitem__("expected_area_m2", float("nan")), "expected_area_m2"),
            ("missing_volume", lambda item: item.pop("expected_volume_m3"), "expected_volume_m3"),
            ("zero_volume", lambda item: item.__setitem__("expected_volume_m3", 0.0), "expected_volume_m3"),
            ("negative_volume", lambda item: item.__setitem__("expected_volume_m3", -1.0), "expected_volume_m3"),
            ("nan_volume", lambda item: item.__setitem__("expected_volume_m3", float("nan")), "expected_volume_m3"),
            ("missing_bounds", lambda item: item.pop("expected_bounds_m"), "expected_bounds_m"),
            ("incomplete_bounds", lambda item: item["expected_bounds_m"].pop("z"), "expected_bounds_m"),
            (
                "unordered_bounds",
                lambda item: item["expected_bounds_m"].__setitem__("x", [0.1, -0.1]),
                "expected_bounds_m",
            ),
            (
                "nan_bounds",
                lambda item: item["expected_bounds_m"].__setitem__(
                    "y", [0.0, float("nan")]
                ),
                "expected_bounds_m",
            ),
            ("bad_dimension", lambda item: item.__setitem__("dimension", 4), "dimension"),
            ("empty_tags", lambda item: item.__setitem__("tags", {}), "tags"),
            (
                "empty_face_tag",
                lambda item: item["tags"].__setitem__("base_top", []),
                "at least one descriptor",
            ),
            (
                "invalid_descriptor",
                lambda item: item["tags"]["base_top"][0].__setitem__("area_m2", 0.0),
                "invalid descriptor",
            ),
            (
                "edge_only_tags",
                lambda item: item.__setitem__(
                    "tags", {"edges": describe_shape_entities(shape, "edge")}
                ),
                "at least one face descriptor",
            ),
            (
                "bool_solid_count",
                lambda item: item.__setitem__("solid_count", True),
                "solid_count",
            ),
            (
                "zero_solid_count",
                lambda item: item.__setitem__("solid_count", 0),
                "solid_count",
            ),
        ]
        for label, mutate, expected_problem in mutations:
            with self.subTest(label=label):
                candidate = copy.deepcopy(expected)
                mutate(candidate)
                qa, tags = verify_step_artifact(step_path, shape, candidate)
                self.assertFalse(qa["passed"])
                self.assertFalse(qa["checks"]["expected_metadata_valid"])
                self.assertIn(expected_problem, qa["expected"]["error"])
                self.assertEqual(tags, {})

    def test_verify_step_artifact_checks_solid_count_consistency(self):
        from aeroforge_integration.cad_templates import _require_cadquery

        cq = _require_cadquery()
        shape, expected = build_cad_shape(bracket_request())
        step_path = self.tmp / "bracket-count.step"
        cad_adapter._export_step(cq, shape, step_path)
        candidate = copy.deepcopy(expected)
        candidate["solid_count"] = 2
        qa, _tags = verify_step_artifact(step_path, shape, candidate)
        self.assertTrue(qa["checks"]["expected_metadata_valid"])
        self.assertFalse(qa["checks"]["solid_count_match"])
        self.assertFalse(qa["passed"])

    def test_build_cad_rejects_inconsistent_assembly_metadata(self):
        request = {
            "template": "assembly-3d",
            "parameters": {
                "name": "checked-pair",
                "components": [
                    {
                        "name": "left",
                        "features": [
                            {"type": "box", "length_m": 0.04, "width_m": 0.03, "height_m": 0.01}
                        ],
                    },
                    {
                        "name": "right",
                        "features": [
                            {"type": "box", "length_m": 0.04, "width_m": 0.03, "height_m": 0.01}
                        ],
                        "translation_m": [0.08, 0.0, 0.0],
                    },
                ],
            },
            "cam": GENERAL_CAM,
        }
        validated = validate_cad_request(request)
        shape, expected = build_cad_shape(validated)
        mutations = [
            (
                "component_count",
                lambda item: item["assembly"].__setitem__("component_count", 3),
                "component_count",
            ),
            (
                "solid_count",
                lambda item: item["assembly"].__setitem__("solid_count", 1),
                "solid_count",
            ),
            (
                "bounds",
                lambda item: item["assembly"]["bounds_m"].__setitem__("x", [0.0, 1.0]),
                "bounds",
            ),
            (
                "names",
                lambda item: item["assembly"]["components"].reverse(),
                "names",
            ),
        ]
        for label, mutate, expected_error in mutations:
            with self.subTest(label=label):
                candidate = copy.deepcopy(expected)
                mutate(candidate)
                outdir = self.tmp / f"assembly-bad-{label}"
                with mock.patch.object(
                    cad_adapter, "build_cad_shape", return_value=(shape, candidate)
                ):
                    with self.assertRaisesRegex(ValueError, expected_error):
                        build_cad(request, outdir)
                self.assertFalse((outdir / "faces.json").exists())
                self.assertFalse((outdir / "assembly.step").exists())

    def test_build_cad_rejects_invalid_mate_metadata(self):
        request = {
            "template": "assembly-3d",
            "parameters": {
                "components": [
                    {
                        "name": "left",
                        "features": [
                            {"type": "box", "length_m": 0.04, "width_m": 0.03, "height_m": 0.01}
                        ],
                    },
                    {
                        "name": "right",
                        "features": [
                            {"type": "box", "length_m": 0.04, "width_m": 0.03, "height_m": 0.01}
                        ],
                        "translation_m": [0.08, 0.0, 0.0],
                    },
                ],
                "mates": [
                    {
                        "type": "angle",
                        "component": "right",
                        "target": "left",
                        "axis": "z",
                        "angle_deg": 90.0,
                    }
                ],
            },
            "cam": GENERAL_CAM,
        }
        validated = validate_cad_request(request)
        shape, expected = build_cad_shape(validated)
        self.assertEqual(
            expected["assembly"]["mates"][0]["resolved_rotation_deg"],
            [0.0, 0.0, 90.0],
        )
        candidate = copy.deepcopy(expected)
        candidate["assembly"]["mates"][0]["resolved_rotation_deg"] = [
            0.0,
            0.0,
            float("nan"),
        ]
        outdir = self.tmp / "assembly-bad-mate"
        with mock.patch.object(
            cad_adapter, "build_cad_shape", return_value=(shape, candidate)
        ):
            with self.assertRaisesRegex(ValueError, "mate metadata"):
                build_cad(request, outdir)
        self.assertFalse((outdir / "faces.json").exists())
        self.assertFalse((outdir / "assembly.step").exists())

    def test_invalid_request_is_rejected_before_export(self):
        outdir = self.tmp / "invalid"
        with self.assertRaisesRegex(ValueError, "theta_deg"):
            build_cad({"template": "wedge-2d", "parameters": {"theta_deg": 0}}, outdir)
        self.assertFalse((outdir / "wedge.step").exists())

    def test_cli_stdout_is_pure_json_for_legacy_and_request_modes(self):
        legacy_dir = self.tmp / "cli-wedge"
        env = dict(os.environ)
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
        legacy = subprocess.run(
            [
                sys.executable,
                "-m",
                "aeroforge_integration.cad_adapter",
                "--outdir",
                str(legacy_dir),
                "--theta-deg",
                "8",
            ],
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )
        legacy_payload = json.loads(legacy.stdout)
        self.assertEqual(legacy_payload["template"], "wedge-2d")
        self.assertEqual(legacy_payload["parameters"], {"theta_deg": 8.0})

        request_path = self.tmp / "request.json"
        request_path.write_text(json.dumps(bracket_request()), encoding="utf-8")
        request_dir = self.tmp / "cli-bracket"
        custom = subprocess.run(
            [
                sys.executable,
                "-m",
                "aeroforge_integration.cad_adapter",
                "--outdir",
                str(request_dir),
                "--request",
                str(request_path),
            ],
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )
        custom_payload = json.loads(custom.stdout)
        self.assertEqual(custom_payload["template"], "mounting-bracket-3d")
        self.assertTrue((request_dir / "part.step").is_file())
        self.assertTrue((request_dir / "part.stl").is_file())


if __name__ == "__main__":
    unittest.main()
