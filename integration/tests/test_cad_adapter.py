"""Real CadQuery contract tests for the deterministic CAD adapter."""
from __future__ import annotations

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
from aeroforge_integration.cad_qa import verify_step_artifact
from aeroforge_integration.cad_templates import build_cad_shape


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
        cq.exporters.export(cq.Workplane("XY").box(1, 1, 1).val(), str(wrong_path), exportType="STEP")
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
