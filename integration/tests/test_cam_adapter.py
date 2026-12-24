"""Tests for deterministic CAM toolpaths and G-code export."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import tempfile
import unittest

from aeroforge_integration.cam_adapter import generate_cam

WEDGE_REQUEST = {
    "template": "wedge-2d",
    "parameters": {"theta_deg": 10.0},
}
BRACKET_REQUEST = {
    "template": "mounting-bracket-3d",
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


def wedge_metadata() -> dict[str, object]:
    return {
        "schema": "aeroforge.geometry.v2",
        "template": "wedge-2d",
        "dimension": 2,
        "expected_bounds_m": {"x": [-1.0, 3.0], "y": [0.0, 1.0], "z": [0.0, 0.0]},
        "qa": {"passed": True},
    }


def bracket_metadata() -> dict[str, object]:
    return {
        "schema": "aeroforge.geometry.v2",
        "template": "mounting-bracket-3d",
        "dimension": 3,
        "expected_bounds_m": {
            "x": [-0.06, 0.06],
            "y": [-0.04, 0.04],
            "z": [0.0, 0.006],
        },
        "qa": {"passed": True},
    }


def flange_metadata() -> dict[str, object]:
    return {
        "schema": "aeroforge.geometry.v2",
        "template": "flange-3d",
        "dimension": 3,
        "expected_bounds_m": {
            "x": [-0.06, 0.06],
            "y": [-0.06, 0.06],
            "z": [0.0, 0.008],
        },
        "qa": {"passed": True},
    }


class CamAdapterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_wedge_writes_profile_plan_and_gcode(self):
        outdir = self.tmp / "wedge-cam"
        plan = generate_cam(WEDGE_REQUEST, wedge_metadata(), outdir)

        self.assertEqual(plan["schema"], "aeroforge.cam-plan.v1")
        self.assertEqual(plan["provenance"], "DETERMINISTIC_CAM_GENERATED")
        self.assertEqual(plan["template"], "wedge-2d")
        self.assertTrue(plan["passed"])
        self.assertTrue(all(plan["checks"].values()))
        self.assertEqual(plan["gcode"]["path"], "wedge.gcode")
        self.assertEqual(plan["units"], {"input": "m", "gcode": "mm"})

        self.assertEqual(len(plan["operations"]), 1)
        operation = plan["operations"][0]
        self.assertEqual(operation["id"], "profile_outer")
        self.assertEqual(operation["type"], "profile")
        self.assertEqual(operation["tool"], "T1")
        self.assertEqual(operation["offset_mm"], 1.5)
        self.assertEqual([item["z_mm"] for item in operation["passes"]], [-3.0, -6.0, -6.5])
        points = operation["passes"][0]["points_mm"]
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        self.assertAlmostEqual(min(xs), -1001.5, places=3)
        self.assertAlmostEqual(max(xs), 3001.5, places=3)
        self.assertAlmostEqual(min(ys), -1.5, places=3)
        self.assertAlmostEqual(max(ys), 1001.5, places=3)
        self.assertEqual(plan["stock"]["thickness_mm"], 6.0)
        self.assertEqual(plan["stock"]["thickness_source"], "assumed_default_6_mm_plate")

        gcode_path = outdir / "wedge.gcode"
        plan_path = outdir / "cam-plan.json"
        gcode = gcode_path.read_text(encoding="utf-8")
        self.assertTrue(gcode.startswith("%\n(AEROFORGE CAM 1)"))
        self.assertIn("(TEMPLATE: wedge-2d)", gcode)
        self.assertIn("G21", gcode)
        self.assertIn("G90", gcode)
        self.assertIn("(TOOL: T1)", gcode)
        self.assertNotIn("M6", gcode)
        self.assertIn("S12000 M3", gcode)
        self.assertIn("G1 Z-6.500 F100.000", gcode)
        self.assertTrue(gcode.rstrip().endswith("M30\n%"))
        self.assertNotRegex(gcode, r"(?i)\b(?:nan|inf)\b")
        self.assertNotIn("None", gcode)

        self.assertEqual(plan["gcode"]["sha256"], hashlib.sha256(gcode_path.read_bytes()).hexdigest())
        self.assertEqual(plan["gcode"]["bytes"], gcode_path.stat().st_size)
        written_plan = json.loads(plan_path.read_text(encoding="utf-8"))
        self.assertEqual(written_plan, plan)

    def test_bracket_drills_four_holes_then_profiles_outer_contour(self):
        outdir = self.tmp / "bracket-cam"
        plan = generate_cam(BRACKET_REQUEST, bracket_metadata(), outdir)

        self.assertTrue(plan["passed"])
        self.assertEqual(plan["gcode"]["path"], "part.gcode")
        self.assertEqual([op["id"] for op in plan["operations"]], ["drill_mounting_holes", "profile_outer"])
        self.assertEqual([tool["id"] for tool in plan["tools"]], ["T2", "T1"])
        drill_tool = plan["tools"][0]
        self.assertEqual(drill_tool["type"], "drill")
        self.assertAlmostEqual(drill_tool["diameter_mm"], 8.0)

        drill = plan["operations"][0]
        self.assertEqual(drill["type"], "drill")
        self.assertEqual(drill["tool"], "T2")
        hole_xy = {(round(hole["x_mm"], 6), round(hole["y_mm"], 6)) for hole in drill["holes"]}
        self.assertEqual(
            hole_xy,
            {
                (-48.0, -28.0),
                (-48.0, 28.0),
                (48.0, -28.0),
                (48.0, 28.0),
            },
        )
        self.assertTrue(all(hole["depth_mm"] == -6.5 for hole in drill["holes"]))

        profile = plan["operations"][1]
        self.assertEqual(profile["tool"], "T1")
        self.assertEqual([item["z_mm"] for item in profile["passes"]], [-3.0, -6.0, -6.5])
        points = profile["passes"][0]["points_mm"]
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        self.assertAlmostEqual(min(xs), -61.5, places=3)
        self.assertAlmostEqual(max(xs), 61.5, places=3)
        self.assertAlmostEqual(min(ys), -41.5, places=3)
        self.assertAlmostEqual(max(ys), 41.5, places=3)
        self.assertEqual(plan["stock"]["bounds_mm"], {
            "x": [-65.0, 65.0],
            "y": [-45.0, 45.0],
            "z": [-6.0, 0.0],
        })
        self.assertTrue(plan["checks"]["toolpath_within_stock"])

        gcode = (outdir / "part.gcode").read_text(encoding="utf-8")
        self.assertIn("T2 M6", gcode)
        self.assertIn("S3000 M3", gcode)
        self.assertEqual(gcode.count("G1 Z-6.500 F80.000"), 4)
        self.assertIn("T1 M6", gcode)
        self.assertIn("S12000 M3", gcode)
        self.assertEqual(gcode.count("T2 M6"), 1)
        self.assertEqual(gcode.count("T1 M6"), 1)
        self.assertLess(gcode.index("T2 M6"), gcode.index("T1 M6"))
        self.assertTrue(gcode.rstrip().endswith("M30\n%"))

    def test_cam_overrides_change_wedge_stock_tool_feeds_and_spindle(self):
        request = {
            **WEDGE_REQUEST,
            "cam": {
                "stock_thickness_mm": 10.0,
                "tool_diameter_mm": 5.0,
                "feed_mm_min": 450.0,
                "plunge_mm_min": 150.0,
                "spindle_rpm": 9000,
            },
        }
        outdir = self.tmp / "wedge-cam-overrides"
        plan = generate_cam(request, wedge_metadata(), outdir)

        self.assertTrue(plan["passed"])
        self.assertEqual(plan["stock"]["thickness_mm"], 10.0)
        self.assertEqual(plan["stock"]["thickness_source"], "request_cam_stock_thickness")
        self.assertEqual(plan["stock"]["margin_mm"], 7.0)
        self.assertEqual(
            plan["stock"]["bounds_mm"],
            {"x": [-1007.0, 3007.0], "y": [-7.0, 1007.0], "z": [-10.0, 0.0]},
        )
        operation = plan["operations"][0]
        self.assertEqual(operation["offset_mm"], 2.5)
        self.assertEqual([item["z_mm"] for item in operation["passes"]], [-3.0, -6.0, -9.0, -10.5])
        points = operation["passes"][0]["points_mm"]
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        self.assertAlmostEqual(min(xs), -1002.5, places=3)
        self.assertAlmostEqual(max(xs), 3002.5, places=3)
        self.assertAlmostEqual(min(ys), -2.5, places=3)
        self.assertAlmostEqual(max(ys), 1002.5, places=3)
        tool = plan["tools"][0]
        self.assertEqual(tool["diameter_mm"], 5.0)
        self.assertEqual(tool["feed_mm_min"], 450.0)
        self.assertEqual(tool["plunge_mm_min"], 150.0)
        self.assertEqual(tool["spindle_rpm"], 9000)
        self.assertEqual(plan["settings"]["overrides"], request["cam"])

        gcode = (outdir / "wedge.gcode").read_text(encoding="utf-8")
        self.assertIn("S9000 M3", gcode)
        self.assertIn("G1 Z-10.500 F150.000", gcode)
        self.assertIn("F450.000", gcode)

    def test_cam_overrides_apply_to_bracket_profile_and_resize_stock_margin(self):
        request = {
            **BRACKET_REQUEST,
            "cam": {
                "stock_thickness_mm": 6.0,
                "tool_diameter_mm": 4.0,
                "feed_mm_min": 500.0,
                "plunge_mm_min": 250.0,
                "spindle_rpm": 15000,
            },
        }
        outdir = self.tmp / "bracket-cam-overrides"
        plan = generate_cam(request, bracket_metadata(), outdir)

        self.assertTrue(plan["passed"])
        self.assertEqual(plan["stock"]["thickness_mm"], 6.0)
        self.assertEqual(plan["stock"]["thickness_source"], "request_cam_stock_thickness")
        self.assertEqual(plan["stock"]["margin_mm"], 6.0)
        self.assertEqual(
            plan["stock"]["bounds_mm"],
            {"x": [-66.0, 66.0], "y": [-46.0, 46.0], "z": [-6.0, 0.0]},
        )
        drill = plan["operations"][0]
        self.assertEqual(drill["holes"][0]["depth_mm"], -6.5)
        profile = plan["operations"][1]
        self.assertEqual(profile["offset_mm"], 2.0)
        points = profile["passes"][0]["points_mm"]
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        self.assertAlmostEqual(min(xs), -62.0, places=3)
        self.assertAlmostEqual(max(xs), 62.0, places=3)
        self.assertAlmostEqual(min(ys), -42.0, places=3)
        self.assertAlmostEqual(max(ys), 42.0, places=3)
        end_mill = plan["tools"][1]
        self.assertEqual(end_mill["diameter_mm"], 4.0)
        self.assertEqual(end_mill["feed_mm_min"], 500.0)
        self.assertEqual(end_mill["plunge_mm_min"], 250.0)
        self.assertEqual(end_mill["spindle_rpm"], 15000)
        drill_tool = plan["tools"][0]
        self.assertEqual(drill_tool["diameter_mm"], 8.0)
        self.assertEqual(drill_tool["spindle_rpm"], 3000)

        gcode = (outdir / "part.gcode").read_text(encoding="utf-8")
        self.assertIn("S15000 M3", gcode)
        self.assertIn("G1 Z-6.500 F250.000", gcode)
        self.assertIn("F500.000", gcode)

    def test_flange_drills_bolt_circle_pockets_bore_then_profiles_outer_contour(self):
        outdir = self.tmp / "flange-cam"
        plan = generate_cam(FLANGE_REQUEST, flange_metadata(), outdir)

        self.assertTrue(plan["passed"])
        self.assertEqual(plan["template"], "flange-3d")
        self.assertEqual(plan["gcode"]["path"], "flange.gcode")
        self.assertEqual(
            [op["id"] for op in plan["operations"]],
            ["drill_bolt_holes", "pocket_center_bore", "profile_outer"],
        )
        self.assertEqual([tool["id"] for tool in plan["tools"]], ["T2", "T1"])
        self.assertEqual(plan["tools"][0]["diameter_mm"], 8.0)
        self.assertEqual(plan["stock"]["thickness_mm"], 8.0)
        self.assertEqual(plan["stock"]["thickness_source"], "cad_thickness_parameter")
        self.assertEqual(plan["coordinate_system"]["z_offset_mm"], -8.0)

        drill = plan["operations"][0]
        self.assertEqual(drill["type"], "drill")
        self.assertEqual(drill["tool"], "T2")
        self.assertEqual(len(drill["holes"]), 6)
        for index, hole in enumerate(drill["holes"]):
            angle = 2.0 * 3.141592653589793 * index / 6.0
            self.assertAlmostEqual(hole["x_mm"], 45.0 * math.cos(angle), places=3)
            self.assertAlmostEqual(hole["y_mm"], 45.0 * math.sin(angle), places=3)
            self.assertLess(hole["depth_mm"], -8.0)

        pocket = plan["operations"][1]
        self.assertEqual(pocket["type"], "pocket")
        self.assertEqual(pocket["tool"], "T1")
        self.assertTrue(pocket["closed"])
        self.assertGreater(len(pocket["passes"]), 1)
        self.assertGreater(len({item["z_mm"] for item in pocket["passes"]}), 1)
        for item in pocket["passes"]:
            radius = max((point[0] ** 2 + point[1] ** 2) ** 0.5 for point in item["points_mm"])
            self.assertLessEqual(radius, 20.0 - 1.5 + 1e-3)

        profile = plan["operations"][2]
        self.assertEqual(profile["type"], "profile")
        self.assertEqual(profile["tool"], "T1")
        self.assertEqual(len(profile["passes"][0]["points_mm"]), 64)
        for point in profile["passes"][0]["points_mm"]:
            self.assertAlmostEqual((point[0] ** 2 + point[1] ** 2) ** 0.5, 61.5, places=3)

        gcode = (outdir / "flange.gcode").read_text(encoding="utf-8")
        self.assertEqual(gcode.count("T2 M6"), 1)
        self.assertEqual(gcode.count("T1 M6"), 1)
        self.assertIn("(OP: drill_bolt_holes)", gcode)
        self.assertIn("(OP: pocket_center_bore)", gcode)
        self.assertIn("(OP: profile_outer)", gcode)
        self.assertNotRegex(gcode, r"(?i)\\b(?:nan|inf)\\b")

    def test_flange_rejects_bore_smaller_than_tool(self):
        request = {
            "template": "flange-3d",
            "parameters": {**FLANGE_REQUEST["parameters"], "bore_diameter_m": 0.002},
        }
        outdir = self.tmp / "flange-small-bore"
        with self.assertRaisesRegex(ValueError, "smaller than the flange bore"):
            generate_cam(request, flange_metadata(), outdir)
        self.assertFalse((outdir / "flange.gcode").exists())

    def test_generation_is_deterministic(self):
        first = self.tmp / "first"
        second = self.tmp / "second"
        generate_cam(BRACKET_REQUEST, bracket_metadata(), first)
        generate_cam(BRACKET_REQUEST, bracket_metadata(), second)
        self.assertEqual((first / "part.gcode").read_bytes(), (second / "part.gcode").read_bytes())
        self.assertEqual((first / "cam-plan.json").read_bytes(), (second / "cam-plan.json").read_bytes())

    def test_metadata_mismatch_and_failed_qa_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "template does not match"):
            generate_cam(WEDGE_REQUEST, {**bracket_metadata(), "template": "mounting-bracket-3d"}, self.tmp / "bad-template")

        bad_metadata = wedge_metadata()
        bad_metadata["expected_bounds_m"] = {"x": [-1.0, 4.0], "y": [0.0, 1.0], "z": [0.0, 0.0]}
        outdir = self.tmp / "bad-bounds"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_cam(WEDGE_REQUEST, bad_metadata, outdir)
        plan = json.loads((outdir / "cam-plan.json").read_text(encoding="utf-8"))
        self.assertFalse(plan["passed"])
        self.assertFalse(plan["checks"]["geometry_matches_request"])

        failed_qa = wedge_metadata()
        failed_qa["qa"] = {"passed": False}
        with self.assertRaisesRegex(ValueError, "passed CAD geometry QA"):
            generate_cam(WEDGE_REQUEST, failed_qa, self.tmp / "bad-qa")

    def test_invalid_request_is_rejected_before_output(self):
        outdir = self.tmp / "invalid"
        with self.assertRaisesRegex(ValueError, "theta_deg"):
            generate_cam({"template": "wedge-2d", "parameters": {"theta_deg": 0}}, wedge_metadata(), outdir)
        self.assertFalse((outdir / "wedge.gcode").exists())

    def test_single_tool_wedge_passes_machine_without_tool_change(self):
        machine = {
            "name": "bench-router-no-atc",
            "axes": 3,
            "max_travel_mm": {"x": 4000.0, "y": 4000.0, "z": 100.0},
            "max_feed_mm_min": 5000.0,
            "max_spindle_rpm": 20000.0,
            "supports_tool_change": False,
        }
        request = {**WEDGE_REQUEST, "cam": {"machine": machine}}
        outdir = self.tmp / "wedge-no-atc"
        plan = generate_cam(request, wedge_metadata(), outdir)

        self.assertTrue(plan["passed"])
        self.assertTrue(plan["checks"]["machine_validation"])
        self.assertTrue(plan["machine_validation"]["passed"])
        gcode = (outdir / "wedge.gcode").read_text(encoding="utf-8")
        self.assertIn("(TOOL: T1)", gcode)
        self.assertNotIn("M6", gcode)
        self.assertNotRegex(gcode, r"(?m)^T\d+\b")

    def test_multi_tool_plan_requires_atc_machine(self):
        no_atc_machine = {
            "name": "bench-router-no-atc",
            "axes": 3,
            "max_travel_mm": {"x": 200.0, "y": 200.0, "z": 100.0},
            "max_feed_mm_min": 5000.0,
            "max_spindle_rpm": 20000.0,
            "supports_tool_change": False,
        }
        atc_machine = {**no_atc_machine, "name": "bench-mill-atc", "supports_tool_change": True}
        for request, metadata, stem in (
            (BRACKET_REQUEST, bracket_metadata(), "part"),
            (FLANGE_REQUEST, flange_metadata(), "flange"),
        ):
            with self.subTest(template=request["template"]):
                no_atc_out = self.tmp / f"{stem}-no-atc"
                with self.assertRaisesRegex(ValueError, "CAM checks failed: machine_validation"):
                    generate_cam(
                        {**request, "cam": {"machine": no_atc_machine}},
                        metadata,
                        no_atc_out,
                    )
                plan_path = no_atc_out / "cam-plan.json"
                self.assertTrue(plan_path.is_file())
                failed_plan = json.loads(plan_path.read_text(encoding="utf-8"))
                self.assertFalse(failed_plan["passed"])
                self.assertFalse(failed_plan["checks"]["machine_validation"])
                self.assertFalse(failed_plan["machine_validation"]["passed"])
                self.assertEqual(failed_plan["gcode"]["path"], f"{stem}.gcode")

                atc_out = self.tmp / f"{stem}-atc"
                passed = generate_cam(
                    {**request, "cam": {"machine": atc_machine}},
                    metadata,
                    atc_out,
                )
                self.assertTrue(passed["passed"])
                self.assertTrue(passed["checks"]["machine_validation"])
                gcode = (atc_out / f"{stem}.gcode").read_text(encoding="utf-8")
                self.assertIn("T2 M6", gcode)
                self.assertIn("T1 M6", gcode)

    def test_failed_rebuild_removes_stale_outputs(self):
        outdir = self.tmp / "reused-bracket"
        generate_cam(BRACKET_REQUEST, bracket_metadata(), outdir)
        self.assertTrue((outdir / "part.gcode").is_file())
        self.assertTrue((outdir / "cam-plan.json").is_file())

        # Metadata mismatch fails validation before any new output is written.
        with self.assertRaisesRegex(ValueError, "template does not match"):
            generate_cam(
                BRACKET_REQUEST,
                {**bracket_metadata(), "template": "wedge-2d"},
                outdir,
            )
        self.assertFalse((outdir / "part.gcode").exists())
        self.assertFalse((outdir / "cam-plan.json").exists())

        wedge_out = self.tmp / "reused-wedge"
        generate_cam(WEDGE_REQUEST, wedge_metadata(), wedge_out)
        self.assertTrue((wedge_out / "wedge.gcode").is_file())
        self.assertTrue((wedge_out / "cam-plan.json").is_file())
        with self.assertRaisesRegex(ValueError, "theta_deg"):
            generate_cam(
                {"template": "wedge-2d", "parameters": {"theta_deg": 0}},
                wedge_metadata(),
                wedge_out,
            )
        self.assertFalse((wedge_out / "wedge.gcode").exists())
        self.assertFalse((wedge_out / "cam-plan.json").exists())

    def test_fixed_template_cam_includes_rapid_clearance_and_tool_reach_checks(self):
        outdir = self.tmp / "wedge-safety-checks"
        plan = generate_cam(WEDGE_REQUEST, wedge_metadata(), outdir)
        self.assertTrue(plan["passed"], plan["checks"])
        self.assertTrue(plan["toolpath_checks"]["rapid_clearance"]["passed"])
        self.assertEqual(
            plan["toolpath_checks"]["rapid_clearance"]["required_z_mm"], 1.0
        )
        self.assertTrue(plan["toolpath_checks"]["tool_reach"]["passed"])
        self.assertEqual(plan["toolpath_checks"]["tool_reach"]["required_reach_mm"], 6.5)
        self.assertFalse(plan["toolpath_checks"]["simultaneous_rotary_rate"]["checked"])

    def test_fixed_template_machine_clearance_and_tool_reach_fail_closed(self):
        base_machine = {
            "name": "bench-mill",
            "axes": 3,
            "max_travel_mm": {"x": 200.0, "y": 200.0, "z": 100.0},
            "max_feed_mm_min": 5000.0,
            "max_spindle_rpm": 20000.0,
            "supports_tool_change": True,
        }
        rapid_out = self.tmp / "bracket-clearance-fail"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_cam(
                {
                    **BRACKET_REQUEST,
                    "cam": {"machine": {**base_machine, "min_clearance_mm": 12.0}},
                },
                bracket_metadata(),
                rapid_out,
            )
        rapid_plan = json.loads(
            (rapid_out / "cam-plan.json").read_text(encoding="utf-8")
        )
        self.assertFalse(rapid_plan["passed"])
        self.assertFalse(rapid_plan["checks"]["rapid_clearance"])
        self.assertRegex(
            " ".join(rapid_plan["toolpath_checks"]["rapid_clearance"]["violations"]),
            "below required clearance Z",
        )

        reach_out = self.tmp / "bracket-reach-fail"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_cam(
                {
                    **BRACKET_REQUEST,
                    "cam": {"machine": {**base_machine, "max_tool_length_mm": 5.0}},
                },
                bracket_metadata(),
                reach_out,
            )
        reach_plan = json.loads(
            (reach_out / "cam-plan.json").read_text(encoding="utf-8")
        )
        self.assertFalse(reach_plan["checks"]["tool_reach"])
        self.assertGreater(
            reach_plan["toolpath_checks"]["tool_reach"]["required_reach_mm"], 5.0
        )
        self.assertRegex(
            " ".join(reach_plan["toolpath_checks"]["tool_reach"]["violations"]),
            "exceeds max_tool_length_mm",
        )

        passing_out = self.tmp / "bracket-safety-pass"
        passing = generate_cam(
            {
                **BRACKET_REQUEST,
                "cam": {
                    "machine": {
                        **base_machine,
                        "min_clearance_mm": 2.0,
                        "max_tool_length_mm": 7.0,
                    }
                },
            },
            bracket_metadata(),
            passing_out,
        )
        self.assertTrue(passing["passed"], passing["checks"])
        self.assertTrue(passing["toolpath_checks"]["tool_reach"]["checked"])


if __name__ == "__main__":
    unittest.main()
