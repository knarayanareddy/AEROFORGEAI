"""Integration tests for general-template CAM dispatch and machine validation."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from aeroforge_integration.cam_adapter import generate_cam


def machine(**overrides):
    profile = {
        "name": "test-mill",
        "axes": 3,
        "max_travel_mm": {"x": 100.0, "y": 100.0, "z": 100.0},
        "max_feed_mm_min": 1000.0,
        "max_spindle_rpm": 15000.0,
        "supports_tool_change": True,
    }
    profile.update(overrides)
    return profile


def surface_parameters():
    return {
        "surface": {
            "x_mm": [-20.0, 0.0, 20.0],
            "y_mm": [-10.0, 0.0, 10.0],
            "z_mm": [
                [-2.0, 0.0, 2.0],
                [-2.0, 0.0, 2.0],
                [-2.0, 0.0, 2.0],
            ],
        },
        "tool_diameter_mm": 2.0,
        "stepover_mm": 1.0,
        "spindle_rpm": 8000.0,
        "feed_mm_min": 500.0,
    }


def turning_parameters():
    return {
        "profile": [
            {"z_mm": 15.0, "diameter_mm": 30.0},
            {"z_mm": 0.0, "diameter_mm": 30.0},
            {"z_mm": -15.0, "diameter_mm": 20.0},
        ],
        "stock_diameter_mm": 34.0,
        "feed_mm_per_rev": 0.2,
        "spindle_rpm": 2000.0,
        "depth_of_cut_mm": 4.0,
    }


def indexed_parameters():
    return {
        "holes": [
            {"angle_deg": 0.0, "x_mm": 10.0, "y_mm": 20.0, "depth_mm": 5.0},
            {"angle_deg": 90.0, "x_mm": 30.0, "y_mm": 20.0, "depth_mm": 5.0},
            {"angle_deg": 90.0, "x_mm": 30.0, "y_mm": 40.0, "depth_mm": 8.0},
        ],
        "spindle_rpm": 3000.0,
        "feed_mm_min": 400.0,
        "plunge_mm_min": 100.0,
        "safe_z_mm": 15.0,
    }


def indexed5_parameters():
    return {
        "holes": [
            {"a_deg": 30.0, "c_deg": 0.0, "x_mm": 10.0, "y_mm": 20.0, "depth_mm": 5.0},
            {"a_deg": 30.0, "c_deg": 90.0, "x_mm": 30.0, "y_mm": 20.0, "depth_mm": 5.0},
            {"a_deg": -45.0, "c_deg": 90.0, "x_mm": 30.0, "y_mm": 40.0, "depth_mm": 8.0},
        ],
        "spindle_rpm": 3000.0,
        "feed_mm_min": 400.0,
        "plunge_mm_min": 100.0,
        "safe_z_mm": 15.0,
    }


def general_request(parameters, cam):
    return {
        "schema": "aeroforge.cad-request.v1",
        "template": "general-3d",
        "units": "m",
        "parameters": parameters,
        "cam": cam,
    }


def surface_metadata():
    return {
        "schema": "aeroforge.geometry.v2",
        "template": "general-3d",
        "dimension": 3,
        "qa": {"passed": True},
        "expected_bounds_m": {
            "x": [-0.02, 0.02],
            "y": [-0.01, 0.01],
            "z": [-0.002, 0.002],
        },
    }


def turning_metadata():
    return {
        "schema": "aeroforge.geometry.v2",
        "template": "general-3d",
        "dimension": 3,
        "qa": {"passed": True},
        "expected_bounds_m": {
            "x": [-0.015, 0.015],
            "y": [-0.015, 0.015],
            "z": [-0.015, 0.015],
        },
    }


def indexed_metadata():
    return {
        "schema": "aeroforge.geometry.v2",
        "template": "general-3d",
        "dimension": 3,
        "qa": {"passed": True},
        "expected_bounds_m": {
            "x": [0.01, 0.03],
            "y": [0.02, 0.04],
            "z": [-0.008, 0.0],
        },
    }


FLANGE_REQUEST = {
    "template": "flange-3d",
    "parameters": {
        "outer_diameter_m": 0.12,
        "thickness_m": 0.008,
        "bore_diameter_m": 0.04,
        "bolt_circle_diameter_m": 0.09,
        "bolt_hole_diameter_m": 0.008,
        "bolt_hole_count": 6,
    },
}


def flange_metadata():
    return {
        "schema": "aeroforge.geometry.v2",
        "template": "flange-3d",
        "dimension": 3,
        "qa": {"passed": True},
        "expected_bounds_m": {
            "x": [-0.06, 0.06],
            "y": [-0.06, 0.06],
            "z": [0.0, 0.008],
        },
    }


class GeneralCamDispatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_general_surface_dispatches_to_advanced_plan_and_writes_files(self):
        request = general_request(
            {"features": [{"type": "box", "length_m": 0.04, "width_m": 0.02, "height_m": 0.004}]},
            {
                "process": "surface_3d",
                "process_parameters": surface_parameters(),
                "machine": machine(),
            },
        )
        outdir = self.tmp / "surface"
        plan = generate_cam(request, surface_metadata(), outdir)

        self.assertTrue(plan["passed"], plan["checks"])
        self.assertEqual(plan["template"], "general-3d")
        self.assertEqual(plan["artifact_stem"], "model")
        self.assertEqual(plan["process"], "cnc_milling_3d_surface")
        self.assertEqual(plan["gcode"]["path"], "model.gcode")
        self.assertTrue(plan["checks"]["machine_validation"])
        self.assertTrue(plan["checks"]["geometry_matches_request"])
        self.assertTrue((outdir / "model.gcode").is_file())
        self.assertEqual(
            plan["gcode"]["sha256"],
            hashlib.sha256((outdir / "model.gcode").read_bytes()).hexdigest(),
        )
        written_plan = json.loads((outdir / "cam-plan.json").read_text(encoding="utf-8"))
        self.assertEqual(written_plan, plan)

    def test_general_turning_dispatches_to_advanced_plan(self):
        request = general_request(
            {
                "features": [
                    {"type": "cylinder", "radius_m": 0.015, "height_m": 0.03}
                ]
            },
            {
                "process": "turning",
                "process_parameters": turning_parameters(),
                "machine": machine(max_spindle_rpm=4000.0),
            },
        )
        outdir = self.tmp / "turning"
        plan = generate_cam(request, turning_metadata(), outdir)

        self.assertTrue(plan["passed"], plan["checks"])
        self.assertEqual(plan["process"], "cnc_turning_2_axis")
        self.assertEqual(plan["gcode"]["path"], "model.gcode")
        self.assertTrue(plan["checks"]["machine_validation"])
        gcode = (outdir / "model.gcode").read_text(encoding="utf-8")
        self.assertIn("(PROCESS: cnc_turning_2_axis)", gcode)
        self.assertTrue(gcode.rstrip().endswith("M30\n%"))

    def test_general_indexed_4_axis_requires_and_uses_rotary_machine(self):
        request = general_request(
            {
                "features": [
                    {
                        "type": "box",
                        "length_m": 0.02,
                        "width_m": 0.02,
                        "height_m": 0.008,
                        "translate_m": [0.02, 0.03, -0.004],
                    }
                ]
            },
            {
                "process": "indexed_4_axis",
                "process_parameters": indexed_parameters(),
                "machine": machine(
                    name="test-4axis",
                    axes=4,
                    max_a_deg=180.0,
                    max_spindle_rpm=5000.0,
                ),
            },
        )
        outdir = self.tmp / "indexed"
        plan = generate_cam(request, indexed_metadata(), outdir)

        self.assertTrue(plan["passed"], plan["checks"])
        self.assertEqual(plan["process"], "cnc_milling_4_axis_indexed")
        self.assertTrue(plan["checks"]["rotary_axis_available"])
        self.assertTrue(plan["checks"]["angles_within_rotary_limits"])
        self.assertTrue(plan["checks"]["machine_validation"])
        gcode = (outdir / "model.gcode").read_text(encoding="utf-8")
        self.assertIn("G0 A0.000", gcode)
        self.assertIn("G0 A90.000", gcode)

    def test_general_indexed_5_axis_requires_and_uses_ac_rotary_machine(self):
        request = general_request(
            {
                "features": [
                    {
                        "type": "box",
                        "length_m": 0.02,
                        "width_m": 0.02,
                        "height_m": 0.008,
                        "translate_m": [0.02, 0.03, -0.004],
                    }
                ]
            },
            {
                "process": "indexed_5_axis",
                "process_parameters": indexed5_parameters(),
                "machine": machine(
                    name="test-5axis",
                    axes=5,
                    max_a_deg=90.0,
                    max_c_deg=180.0,
                    max_spindle_rpm=5000.0,
                ),
            },
        )
        outdir = self.tmp / "indexed-5axis"
        plan = generate_cam(request, indexed_metadata(), outdir)

        self.assertTrue(plan["passed"], plan["checks"])
        self.assertEqual(plan["process"], "cnc_milling_5_axis_indexed")
        self.assertTrue(plan["checks"]["five_axis_machine_available"])
        self.assertTrue(plan["checks"]["angles_within_rotary_limits"])
        self.assertTrue(plan["checks"]["machine_validation"])
        gcode = (outdir / "model.gcode").read_text(encoding="utf-8")
        self.assertIn("G0 A30.000 C0.000", gcode)
        self.assertIn("G0 A30.000 C90.000", gcode)
        self.assertIn("G0 A-45.000 C90.000", gcode)

    def test_general_template_requires_cam_and_advanced_process(self):
        parameters = {
            "features": [
                {"type": "box", "length_m": 0.04, "width_m": 0.02, "height_m": 0.004}
            ]
        }
        outdir = self.tmp / "missing-cam"
        with self.assertRaisesRegex(ValueError, "requires explicit cam.process"):
            generate_cam(
                {
                    "template": "general-3d",
                    "parameters": parameters,
                },
                surface_metadata(),
                outdir,
            )
        self.assertFalse((outdir / "model.gcode").exists())

        with self.assertRaisesRegex(ValueError, "general CAD templates require cam.process"):
            generate_cam(
                general_request(
                    parameters,
                    {
                        "process": "milling_2_5d",
                        "process_parameters": surface_parameters(),
                        "machine": machine(),
                    },
                ),
                surface_metadata(),
                outdir,
            )
        self.assertFalse((outdir / "model.gcode").exists())

    def test_general_metadata_mismatch_and_bad_machine_fail_closed(self):
        request = general_request(
            {"features": [{"type": "box", "length_m": 0.04, "width_m": 0.02, "height_m": 0.004}]},
            {
                "process": "surface_3d",
                "process_parameters": surface_parameters(),
                "machine": machine(max_travel_mm={"x": 10.0, "y": 100.0, "z": 100.0}),
            },
        )
        outdir = self.tmp / "bad-machine"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_cam(request, surface_metadata(), outdir)
        plan = json.loads((outdir / "cam-plan.json").read_text(encoding="utf-8"))
        self.assertFalse(plan["passed"])
        self.assertFalse(plan["checks"]["machine_validation"])

        good_request = general_request(
            {"features": [{"type": "box", "length_m": 0.04, "width_m": 0.02, "height_m": 0.004}]},
            {
                "process": "surface_3d",
                "process_parameters": surface_parameters(),
                "machine": machine(),
            },
        )
        bad_metadata = surface_metadata()
        bad_metadata["expected_bounds_m"]["x"] = [-0.03, 0.03]
        bounds_dir = self.tmp / "bad-bounds"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_cam(good_request, bad_metadata, bounds_dir)
        bounds_plan = json.loads((bounds_dir / "cam-plan.json").read_text(encoding="utf-8"))
        self.assertFalse(bounds_plan["checks"]["geometry_matches_request"])

    def test_flange_machine_validation_passes_and_fails_closed(self):
        good = {
            **FLANGE_REQUEST,
            "cam": {
                "process": "milling_2_5d",
                "machine": machine(max_spindle_rpm=15000.0),
            },
        }
        outdir = self.tmp / "flange-machine-pass"
        plan = generate_cam(good, flange_metadata(), outdir)
        self.assertTrue(plan["passed"], plan["checks"])
        self.assertTrue(plan["checks"]["machine_validation"])
        self.assertTrue(plan["machine_validation"]["passed"])
        self.assertEqual(plan["machine"]["name"], "test-mill")
        self.assertGreater(plan["machine_validation"]["checked_lines"], 0)
        self.assertTrue((outdir / "flange.gcode").is_file())

        bad = {
            **FLANGE_REQUEST,
            "cam": {
                "machine": machine(
                    max_spindle_rpm=5000.0,
                    supports_tool_change=False,
                    max_travel_mm={"x": 10.0, "y": 10.0, "z": 10.0},
                )
            },
        }
        failed_dir = self.tmp / "flange-machine-fail"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_cam(bad, flange_metadata(), failed_dir)
        failed_plan = json.loads((failed_dir / "cam-plan.json").read_text(encoding="utf-8"))
        self.assertFalse(failed_plan["passed"])
        self.assertFalse(failed_plan["checks"]["machine_validation"])
        self.assertFalse(failed_plan["machine_validation"]["passed"])
        violations = "\n".join(failed_plan["machine_validation"]["violations"])
        self.assertIn("spindle", violations.lower())
        self.assertFalse((failed_dir / "flange.gcode").exists())
        self.assertIs(failed_plan["gcode"].get("written"), False)
        self.assertIsNone(failed_plan["gcode"].get("sha256"))


if __name__ == "__main__":
    unittest.main()
