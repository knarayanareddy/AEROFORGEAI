"""Contract tests for original advanced CAM planning and machine checks."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from aeroforge_integration.cam_advanced import (
    generate_advanced_cam,
    validate_gcode_against_machine,
    validate_machine_profile,
)

VALIDATED = {"template": "flange-3d", "parameters": {"outer_diameter_m": 0.12}}
GOOD_GCODE = """%
G21
G90
G94
G17
S10000 M3
G0 Z5.000
G0 X10.000 Y20.000
G1 Z-2.000 F300.000
G1 X30.000 Y40.000 Z-2.000 F300.000
G0 Z5.000
M5
M30
%
"""

TURNING_PARAMETERS = {
    "profile": [
        {"z_mm": 0.0, "diameter_mm": 20.0},
        {"z_mm": -10.0, "diameter_mm": 30.0},
        {"z_mm": -30.0, "diameter_mm": 30.0},
    ],
    "stock_diameter_mm": 40.0,
    "feed_mm_per_rev": 0.2,
    "spindle_rpm": 2000.0,
    "depth_of_cut_mm": 5.0,
}
TURNING_METADATA = {
    "schema": "aeroforge.geometry.v2",
    "template": "flange-3d",
    "dimension": 3,
    "qa": {"passed": True},
    "expected_bounds_m": {
        "x": [-0.015, 0.015],
        "y": [-0.015, 0.015],
        "z": [-0.030, 0.0],
    },
}
SURFACE_PARAMETERS = {
    "surface": {
        "x_mm": [0.0, 10.0, 20.0],
        "y_mm": [0.0, 10.0],
        "z_mm": [[0.0, 1.0, 2.0], [0.0, 1.0, 2.0]],
    },
    "tool_diameter_mm": 4.0,
    "stepover_mm": 2.0,
    "spindle_rpm": 8000.0,
    "feed_mm_min": 500.0,
}
SURFACE_METADATA = {
    "schema": "aeroforge.geometry.v2",
    "template": "flange-3d",
    "dimension": 3,
    "qa": {"passed": True},
    "expected_bounds_m": {
        "x": [0.0, 0.020],
        "y": [0.0, 0.010],
        "z": [0.0, 0.002],
    },
}
INDEXED_PARAMETERS = {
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
INDEXED_METADATA = {
    "schema": "aeroforge.geometry.v2",
    "template": "flange-3d",
    "dimension": 3,
    "qa": {"passed": True},
    "expected_bounds_m": {
        "x": [0.010, 0.030],
        "y": [0.020, 0.040],
        "z": [-0.008, 0.0],
    },
}
INDEXED5_PARAMETERS = {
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
INDEXED5_METADATA = INDEXED_METADATA


def machine(**overrides):
    profile = {
        "name": "test-mill",
        "axes": 3,
        "max_travel_mm": {"x": 100.0, "y": 100.0, "z": 100.0},
        "max_feed_mm_min": 1000.0,
        "max_spindle_rpm": 12000.0,
        "supports_tool_change": False,
    }
    profile.update(overrides)
    return profile


class MachineProfileTests(unittest.TestCase):
    def test_valid_machine_profiles_normalize(self):
        normalized = validate_machine_profile(machine())
        self.assertEqual(normalized["name"], "test-mill")
        self.assertEqual(normalized["axes"], 3)
        self.assertEqual(
            normalized["max_travel_mm"], {"x": 100.0, "y": 100.0, "z": 100.0}
        )
        self.assertIsNone(normalized["max_a_deg"])
        self.assertIsNone(normalized["max_c_deg"])
        self.assertEqual(normalized["max_feed_mm_min"], 1000.0)
        self.assertEqual(normalized["max_spindle_rpm"], 12000.0)
        self.assertFalse(normalized["supports_tool_change"])

        rotary = validate_machine_profile(
            machine(
                name="test-4axis",
                axes=4.0,
                max_a_deg=120.0,
                supports_tool_change=True,
            )
        )
        self.assertEqual(rotary["axes"], 4)
        self.assertEqual(rotary["max_a_deg"], 120.0)
        self.assertIsNone(rotary["max_c_deg"])
        self.assertTrue(rotary["supports_tool_change"])

        five_axis = validate_machine_profile(
            machine(name="test-5axis", axes=5, max_a_deg=180.0, max_c_deg=270.0)
        )
        self.assertEqual(five_axis["axes"], 5)
        self.assertEqual(five_axis["max_a_deg"], 180.0)
        self.assertEqual(five_axis["max_c_deg"], 270.0)

    def test_machine_profile_rejects_bad_fields(self):
        missing_name = machine()
        missing_name.pop("name")
        missing_travel = machine()
        missing_travel.pop("max_travel_mm")
        cases = [
            [],
            missing_name,
            missing_travel,
            machine(unknown=True),
            machine(name=""),
            machine(name="bad\nname"),
            machine(name="x" * 65),
            machine(axes=2),
            machine(axes=6),
            machine(axes=3.5),
            machine(axes=True),
            machine(name="bad..name"),
            machine(max_travel_mm={"x": 100.0, "y": 100.0}),
            machine(max_travel_mm={"x": 100.0, "y": 100.0, "z": 100.0, "a": 1.0}),
            machine(max_travel_mm={"x": 0.0, "y": 100.0, "z": 100.0}),
            machine(max_travel_mm={"x": -1.0, "y": 100.0, "z": 100.0}),
            machine(max_travel_mm={"x": float("nan"), "y": 100.0, "z": 100.0}),
            machine(max_travel_mm={"x": float("inf"), "y": 100.0, "z": 100.0}),
            machine(max_a_deg=0.0),
            machine(max_a_deg=-30.0),
            machine(max_a_deg=float("nan")),
            machine(max_c_deg=0.0),
            machine(max_c_deg=-30.0),
            machine(max_c_deg=float("inf")),
            machine(max_feed_mm_min=0.0),
            machine(max_feed_mm_min=float("inf")),
            machine(max_spindle_rpm=0.0),
            machine(max_spindle_rpm=float("nan")),
            machine(supports_tool_change="yes"),
            machine(supports_tool_change=1),
        ]
        for profile in cases:
            with self.subTest(profile=profile):
                with self.assertRaises(ValueError):
                    validate_machine_profile(profile)


class GcodeMachineValidationTests(unittest.TestCase):
    def test_valid_gcode_passes(self):
        result = validate_gcode_against_machine(GOOD_GCODE, machine())
        self.assertTrue(result["passed"], result["violations"])
        self.assertEqual(result["violations"], [])
        self.assertEqual(result["checked_lines"], 14)
        self.assertEqual(result["machine"]["name"], "test-mill")

    def test_valid_gcode_with_supported_tool_change_and_rotary_passes(self):
        gcode = GOOD_GCODE.replace(
            "G0 X10.000 Y20.000",
            "T1 M6\nG0 A30.000\nG0 X10.000 Y20.000",
        )
        result = validate_gcode_against_machine(
            gcode,
            machine(axes=4, max_a_deg=90.0, supports_tool_change=True),
        )
        self.assertTrue(result["passed"], result["violations"])
        self.assertEqual(result["violations"], [])

    def test_valid_gcode_with_a_and_c_rotary_passes(self):
        gcode = GOOD_GCODE.replace(
            "G0 X10.000 Y20.000",
            "G0 A30.000 C90.000\nG0 X10.000 Y20.000",
        )
        result = validate_gcode_against_machine(
            gcode,
            machine(axes=5, max_a_deg=60.0, max_c_deg=180.0),
        )
        self.assertTrue(result["passed"], result["violations"])
        self.assertEqual(result["violations"], [])

    def test_gcode_violations_are_reported(self):
        cases = [
            (GOOD_GCODE.replace("X10.000", "X150.000"), machine(), "exceeds travel limit"),
            (GOOD_GCODE.replace("F300.000", "F1500.000"), machine(), "exceeds max_feed_mm_min"),
            (GOOD_GCODE.replace("S10000", "S15000"), machine(), "exceeds max_spindle_rpm"),
            (
                GOOD_GCODE.replace("G0 X10.000 Y20.000", "G0 A45.000\nG0 X10.000 Y20.000"),
                machine(),
                "A axis is not available",
            ),
            (
                GOOD_GCODE.replace("G0 X10.000 Y20.000", "G0 A45.000\nG0 X10.000 Y20.000"),
                machine(axes=4, max_a_deg=30.0),
                "exceeds rotary limit",
            ),
            (
                GOOD_GCODE.replace("G0 X10.000 Y20.000", "G0 A45.000\nG0 X10.000 Y20.000"),
                machine(axes=4),
                "max_a_deg",
            ),
            (
                GOOD_GCODE.replace("G0 X10.000 Y20.000", "G0 C45.000\nG0 X10.000 Y20.000"),
                machine(axes=4, max_a_deg=120.0),
                "C axis is not available",
            ),
            (
                GOOD_GCODE.replace("G0 X10.000 Y20.000", "G0 C45.000\nG0 X10.000 Y20.000"),
                machine(axes=5, max_a_deg=120.0),
                "max_c_deg",
            ),
            (
                GOOD_GCODE.replace("G0 X10.000 Y20.000", "G0 C90.000\nG0 X10.000 Y20.000"),
                machine(axes=5, max_a_deg=120.0, max_c_deg=45.0),
                "C90.000 exceeds rotary limit",
            ),
            (
                GOOD_GCODE.replace("G0 X10.000 Y20.000", "G0 C10.000 C20.000\nG0 X10.000 Y20.000"),
                machine(axes=5, max_a_deg=120.0, max_c_deg=180.0),
                "duplicate C",
            ),
            (
                GOOD_GCODE.replace("G0 X10.000 Y20.000", "T1 M6\nG0 X10.000 Y20.000"),
                machine(),
                "tool change is not supported|requires supports_tool_change",
            ),
            (GOOD_GCODE.replace("F300.000", "F0.000", 1), machine(), "must be positive"),
            (GOOD_GCODE.replace("S10000", "S-1"), machine(), "must not be negative"),
            (GOOD_GCODE.replace("G0 X10.000 Y20.000", "G0 X10.000 X20.000"), machine(), "duplicate X"),
            (GOOD_GCODE.replace("G1 Z-2.000", "G2 Z-2.000"), machine(), "unsupported G2"),
            (GOOD_GCODE.replace("G1 Z-2.000", "G1 Xnan"), machine(), "malformed|non-finite"),
            (GOOD_GCODE.replace("G0 X10.000 Y20.000", "G0 Q10.000"), machine(), "unsupported axis or token"),
            (GOOD_GCODE.replace("%\nG21", "G21", 1), machine(), "missing leading %"),
            (GOOD_GCODE.rstrip().removesuffix("%").rstrip(), machine(), "missing trailing %"),
            (GOOD_GCODE.replace("G21\n", ""), machine(), "missing G21"),
            (GOOD_GCODE.replace("G90\n", ""), machine(), "missing G90"),
            (GOOD_GCODE.replace("M30\n", ""), machine(), "missing M30"),
            (
                GOOD_GCODE.replace("G94\n", "G94\n%\n"),
                machine(),
                "unexpected % program marker",
            ),
        ]
        for gcode, profile, expected in cases:
            with self.subTest(expected=expected):
                result = validate_gcode_against_machine(gcode, profile)
                self.assertFalse(result["passed"])
                self.assertRegex("\n".join(result["violations"]), expected)

    def test_gcode_validation_fails_closed_on_empty_and_wrong_types(self):
        empty = validate_gcode_against_machine("   \n", machine())
        self.assertFalse(empty["passed"])
        self.assertIn("empty", " ".join(empty["violations"]))
        with self.assertRaisesRegex(ValueError, "string"):
            validate_gcode_against_machine(None, machine())  # type: ignore[arg-type]


class AdvancedCamGenerationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_turning_plan_writes_gcode_and_hash_checked_plan(self):
        outdir = self.tmp / "turning"
        plan = generate_advanced_cam(
            VALIDATED,
            TURNING_METADATA,
            outdir,
            stem="shaft",
            process="turning",
            parameters=TURNING_PARAMETERS,
            machine=machine(
                name="test-lathe",
                axes=3,
                max_feed_mm_min=1000.0,
                max_spindle_rpm=4000.0,
            ),
        )
        self.assertTrue(plan["passed"])
        self.assertEqual(plan["process"], "cnc_turning_2_axis")
        self.assertEqual(plan["operations"][0]["type"], "turning")
        self.assertEqual(plan["tools"][0]["type"], "turning")
        self.assertGreaterEqual(len(plan["operations"][0]["passes"]), 2)
        self.assertGreater(plan["estimated_cut_length_mm"], 0.0)
        self.assertTrue(all(plan["checks"].values()))
        gcode_path = outdir / "shaft.gcode"
        plan_path = outdir / "cam-plan.json"
        gcode = gcode_path.read_text(encoding="utf-8")
        self.assertTrue(gcode.startswith("%\n"))
        self.assertIn("(PROCESS: cnc_turning_2_axis)", gcode)
        self.assertIn("G18", gcode)
        self.assertIn("G95", gcode)
        self.assertIn("S2000.000 M3", gcode)
        self.assertNotIn("M6", gcode)
        self.assertTrue(gcode.rstrip().endswith("M30\n%"))
        self.assertEqual(
            plan["gcode"]["sha256"], hashlib.sha256(gcode_path.read_bytes()).hexdigest()
        )
        self.assertEqual(plan["gcode"]["bytes"], gcode_path.stat().st_size)
        written = json.loads(plan_path.read_text(encoding="utf-8"))
        self.assertEqual(written, plan)
        self.assertTrue(
            validate_gcode_against_machine(
                gcode,
                machine(
                    name="test-lathe",
                    axes=3,
                    max_feed_mm_min=1000.0,
                    max_spindle_rpm=4000.0,
                ),
            )["passed"]
        )

    def test_surface_plan_samples_heightfield_and_passes_checks(self):
        outdir = self.tmp / "surface"
        plan = generate_advanced_cam(
            VALIDATED,
            SURFACE_METADATA,
            outdir,
            stem="panel",
            process="surface_3d",
            parameters=SURFACE_PARAMETERS,
            machine=machine(max_spindle_rpm=10000.0),
        )
        self.assertTrue(plan["passed"], plan["checks"])
        self.assertEqual(plan["process"], "cnc_milling_3d_surface")
        operation = plan["operations"][0]
        self.assertEqual(operation["type"], "surface_3d")
        self.assertEqual(len(operation["passes"]), 6)
        self.assertEqual(operation["passes"][0]["points_mm"][0], [0.0, 0.0, 0.0])
        self.assertEqual(operation["passes"][0]["points_mm"][1], [2.0, 0.0, 0.2])
        self.assertEqual(operation["passes"][1]["points_mm"][0][0], 20.0)
        self.assertTrue(plan["checks"]["surface_grid_valid"])
        self.assertTrue(plan["checks"]["stepover_within_tool"])
        self.assertTrue(plan["checks"]["toolpath_in_bounds"])
        self.assertTrue(plan["checks"]["machine_validation"])
        self.assertTrue(plan["checks"]["all_coordinates_finite"])
        gcode_path = outdir / "panel.gcode"
        gcode = gcode_path.read_text(encoding="utf-8")
        self.assertIn("G1 Z0.000 F500.000", gcode)
        self.assertIn("(PROCESS: cnc_milling_3d_surface)", gcode)
        self.assertTrue(gcode.rstrip().endswith("M30\n%"))
        self.assertEqual(
            plan["gcode"]["sha256"], hashlib.sha256(gcode_path.read_bytes()).hexdigest()
        )

    def test_indexed_4_axis_plan_indexes_rotary_axis(self):
        outdir = self.tmp / "indexed"
        plan = generate_advanced_cam(
            VALIDATED,
            INDEXED_METADATA,
            outdir,
            stem="housing",
            process="indexed_4_axis",
            parameters=INDEXED_PARAMETERS,
            machine=machine(
                name="test-4axis",
                axes=4,
                max_a_deg=120.0,
                max_spindle_rpm=5000.0,
            ),
        )
        self.assertTrue(plan["passed"], plan["checks"])
        self.assertEqual(plan["process"], "cnc_milling_4_axis_indexed")
        operation = plan["operations"][0]
        self.assertEqual(operation["type"], "drill_4_axis")
        self.assertEqual(len(operation["holes"]), 3)
        self.assertEqual(operation["holes"][0]["depth_mm"], -5.0)
        self.assertTrue(plan["checks"]["rotary_axis_available"])
        self.assertTrue(plan["checks"]["angles_within_rotary_limits"])
        gcode = (outdir / "housing.gcode").read_text(encoding="utf-8")
        self.assertEqual(gcode.count("G0 A0.000"), 1)
        self.assertEqual(gcode.count("G0 A90.000"), 1)
        self.assertIn("G1 Z-8.000 F100.000", gcode)
        self.assertIn("(PROCESS: cnc_milling_4_axis_indexed)", gcode)
        self.assertTrue(gcode.rstrip().endswith("M30\n%"))

    def test_indexed_5_axis_plan_indexes_a_and_c_axes(self):
        outdir = self.tmp / "indexed-5axis"
        plan = generate_advanced_cam(
            VALIDATED,
            INDEXED5_METADATA,
            outdir,
            stem="bracket",
            process="indexed_5_axis",
            parameters=INDEXED5_PARAMETERS,
            machine=machine(
                name="test-5axis",
                axes=5,
                max_a_deg=90.0,
                max_c_deg=180.0,
                max_spindle_rpm=5000.0,
            ),
        )
        self.assertTrue(plan["passed"], plan["checks"])
        self.assertEqual(plan["process"], "cnc_milling_5_axis_indexed")
        operation = plan["operations"][0]
        self.assertEqual(operation["type"], "drill_5_axis")
        self.assertEqual(len(operation["holes"]), 3)
        self.assertEqual(operation["holes"][0]["a_deg"], 30.0)
        self.assertEqual(operation["holes"][0]["c_deg"], 0.0)
        self.assertEqual(operation["holes"][2]["a_deg"], -45.0)
        self.assertEqual(operation["holes"][2]["depth_mm"], -8.0)
        self.assertTrue(plan["checks"]["five_axis_machine_available"])
        self.assertTrue(plan["checks"]["angles_within_rotary_limits"])
        self.assertTrue(plan["checks"]["machine_validation"])
        self.assertTrue(plan["machine_validation"]["passed"])
        gcode = (outdir / "bracket.gcode").read_text(encoding="utf-8")
        self.assertEqual(gcode.count("G0 A30.000 C0.000"), 1)
        self.assertEqual(gcode.count("G0 A30.000 C90.000"), 1)
        self.assertEqual(gcode.count("G0 A-45.000 C90.000"), 1)
        self.assertIn("G1 Z-8.000 F100.000", gcode)
        self.assertIn("(PROCESS: cnc_milling_5_axis_indexed)", gcode)
        self.assertTrue(gcode.rstrip().endswith("M30\n%"))
        self.assertEqual(
            plan["gcode"]["sha256"], hashlib.sha256((outdir / "bracket.gcode").read_bytes()).hexdigest()
        )

    def test_indexed_5_axis_requires_five_axis_machine_and_c_limits(self):
        for name, profile, expected in [
            (
                "four-axis",
                machine(axes=4, max_a_deg=180.0, max_c_deg=180.0),
                "exactly 5 axes",
            ),
            (
                "missing-c-limit",
                machine(axes=5, max_a_deg=180.0),
                "max_a_deg and max_c_deg",
            ),
            (
                "missing-a-limit",
                machine(axes=5, max_c_deg=180.0),
                "max_a_deg and max_c_deg",
            ),
        ]:
            with self.subTest(case=name):
                outdir = self.tmp / f"indexed-5axis-{name}"
                with self.assertRaisesRegex(ValueError, expected):
                    generate_advanced_cam(
                        VALIDATED,
                        INDEXED5_METADATA,
                        outdir,
                        stem="bracket",
                        process="indexed_5_axis",
                        parameters=INDEXED5_PARAMETERS,
                        machine=profile,
                    )
                self.assertFalse((outdir / "bracket.gcode").exists())
                self.assertFalse((outdir / "cam-plan.json").exists())

        outdir = self.tmp / "indexed-5axis-c-limit"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_advanced_cam(
                VALIDATED,
                INDEXED5_METADATA,
                outdir,
                stem="bracket",
                process="indexed_5_axis",
                parameters=INDEXED5_PARAMETERS,
                machine=machine(
                    axes=5,
                    max_a_deg=90.0,
                    max_c_deg=45.0,
                    max_spindle_rpm=5000.0,
                ),
            )
        plan = json.loads((outdir / "cam-plan.json").read_text(encoding="utf-8"))
        self.assertFalse(plan["passed"])
        self.assertFalse(plan["checks"]["angles_within_rotary_limits"])
        self.assertFalse(plan["checks"]["machine_validation"])
        violations = " ".join(plan["machine_validation"]["violations"])
        self.assertIn("C90.000 exceeds rotary limit", violations)

        a_limit_dir = self.tmp / "indexed-5axis-a-limit"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_advanced_cam(
                VALIDATED,
                INDEXED5_METADATA,
                a_limit_dir,
                stem="bracket",
                process="indexed_5_axis",
                parameters=INDEXED5_PARAMETERS,
                machine=machine(
                    axes=5,
                    max_a_deg=20.0,
                    max_c_deg=180.0,
                    max_spindle_rpm=5000.0,
                ),
            )
        a_plan = json.loads((a_limit_dir / "cam-plan.json").read_text(encoding="utf-8"))
        self.assertFalse(a_plan["passed"])
        self.assertFalse(a_plan["checks"]["angles_within_rotary_limits"])
        self.assertIn(
            "A30.000 exceeds rotary limit",
            " ".join(a_plan["machine_validation"]["violations"]),
        )

    def test_generation_is_deterministic(self):
        first = self.tmp / "first"
        second = self.tmp / "second"
        for outdir in (first, second):
            generate_advanced_cam(
                VALIDATED,
                SURFACE_METADATA,
                outdir,
                stem="panel",
                process="surface_3d",
                parameters=SURFACE_PARAMETERS,
                machine=machine(max_spindle_rpm=10000.0),
            )
        self.assertEqual((first / "panel.gcode").read_bytes(), (second / "panel.gcode").read_bytes())
        self.assertEqual((first / "cam-plan.json").read_bytes(), (second / "cam-plan.json").read_bytes())

    def test_invalid_parameters_fail_before_writing_passed_artifacts(self):
        outdir = self.tmp / "bad-surface"
        outdir.mkdir()
        (outdir / "panel.gcode").write_text("stale", encoding="utf-8")
        (outdir / "cam-plan.json").write_text('{"passed": true}', encoding="utf-8")
        bad_surface = {
            **SURFACE_PARAMETERS,
            "surface": {
                "x_mm": [0.0, 10.0],
                "y_mm": [0.0, 10.0],
                "z_mm": [[0.0, float("nan")], [0.0, 1.0]],
            },
        }
        with self.assertRaisesRegex(ValueError, "finite"):
            generate_advanced_cam(
                VALIDATED,
                SURFACE_METADATA,
                outdir,
                stem="panel",
                process="surface_3d",
                parameters=bad_surface,
            )
        self.assertFalse((outdir / "panel.gcode").exists())
        self.assertFalse((outdir / "cam-plan.json").exists())

        with self.assertRaisesRegex(ValueError, "stepover"):
            generate_advanced_cam(
                VALIDATED,
                SURFACE_METADATA,
                self.tmp / "wide-stepover",
                stem="panel",
                process="surface_3d",
                parameters={**SURFACE_PARAMETERS, "stepover_mm": 5.0},
            )
        ragged = {
            **SURFACE_PARAMETERS,
            "surface": {"x_mm": [0.0, 10.0], "y_mm": [0.0, 10.0], "z_mm": [[0.0, 1.0]]},
        }
        with self.assertRaisesRegex(ValueError, "one row per y"):
            generate_advanced_cam(
                VALIDATED,
                SURFACE_METADATA,
                self.tmp / "ragged",
                stem="panel",
                process="surface_3d",
                parameters=ragged,
            )

    def test_invalid_turning_parameters_fail_closed(self):
        bad_profiles = [
            {
                **TURNING_PARAMETERS,
                "profile": [
                    {"z_mm": 0.0, "diameter_mm": 20.0},
                    {"z_mm": -10.0, "diameter_mm": 30.0},
                    {"z_mm": -5.0, "diameter_mm": 25.0},
                ],
            },
            {**TURNING_PARAMETERS, "stock_diameter_mm": 25.0},
            {
                **TURNING_PARAMETERS,
                "profile": [{"z_mm": 0.0, "diameter_mm": 20.0}],
            },
            {**TURNING_PARAMETERS, "extra": 1.0},
        ]
        for index, parameters in enumerate(bad_profiles):
            with self.subTest(index=index):
                with self.assertRaises(ValueError):
                    generate_advanced_cam(
                        VALIDATED,
                        TURNING_METADATA,
                        self.tmp / f"bad-turning-{index}",
                        stem="shaft",
                        process="turning",
                        parameters=parameters,
                    )

    def test_insufficient_axes_and_rotary_limit_fail_closed(self):
        outdir = self.tmp / "three-axis"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_advanced_cam(
                VALIDATED,
                INDEXED_METADATA,
                outdir,
                stem="housing",
                process="indexed_4_axis",
                parameters=INDEXED_PARAMETERS,
                machine=machine(axes=3),
            )
        plan = json.loads((outdir / "cam-plan.json").read_text(encoding="utf-8"))
        self.assertFalse(plan["passed"])
        self.assertFalse(plan["checks"]["rotary_axis_available"])
        self.assertFalse(plan["checks"]["machine_validation"])

        limited = self.tmp / "limited-rotary"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_advanced_cam(
                VALIDATED,
                INDEXED_METADATA,
                limited,
                stem="housing",
                process="indexed_4_axis",
                parameters=INDEXED_PARAMETERS,
                machine=machine(axes=4, max_a_deg=30.0),
            )
        plan = json.loads((limited / "cam-plan.json").read_text(encoding="utf-8"))
        self.assertFalse(plan["passed"])
        self.assertFalse(plan["checks"]["angles_within_rotary_limits"])
        self.assertFalse(plan["checks"]["machine_validation"])
        self.assertRegex(" ".join(plan["machine_validation"]["violations"]), "exceeds rotary limit")

    def test_machine_limits_reject_over_travel_feed_and_spindle(self):
        cases = [
            (
                "travel",
                machine(max_travel_mm={"x": 100.0, "y": 100.0, "z": 1.0}),
                SURFACE_PARAMETERS,
                "exceeds travel limit",
            ),
            (
                "spindle",
                machine(max_spindle_rpm=1000.0),
                SURFACE_PARAMETERS,
                "exceeds max_spindle_rpm",
            ),
            (
                "feed",
                machine(max_feed_mm_min=100.0),
                SURFACE_PARAMETERS,
                "exceeds max_feed_mm_min",
            ),
        ]
        for name, profile, parameters, expected in cases:
            with self.subTest(case=name):
                outdir = self.tmp / f"limit-{name}"
                with self.assertRaisesRegex(ValueError, "CAM checks failed"):
                    generate_advanced_cam(
                        VALIDATED,
                        SURFACE_METADATA,
                        outdir,
                        stem="panel",
                        process="surface_3d",
                        parameters=parameters,
                        machine=profile,
                    )
                plan = json.loads((outdir / "cam-plan.json").read_text(encoding="utf-8"))
                self.assertFalse(plan["passed"])
                self.assertFalse(plan["checks"]["machine_validation"])
                self.assertRegex(
                    " ".join(plan["machine_validation"]["violations"]),
                    expected,
                )

    def test_geometry_bounds_mismatch_fails_closed(self):
        outdir = self.tmp / "bounds-mismatch"
        metadata = {
            **SURFACE_METADATA,
            "expected_bounds_m": {
                "x": [0.0, 1.0],
                "y": [0.0, 0.010],
                "z": [0.0, 0.002],
            },
        }
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_advanced_cam(
                VALIDATED,
                metadata,
                outdir,
                stem="panel",
                process="surface_3d",
                parameters=SURFACE_PARAMETERS,
            )
        plan = json.loads((outdir / "cam-plan.json").read_text(encoding="utf-8"))
        self.assertFalse(plan["passed"])
        self.assertFalse(plan["checks"]["geometry_matches_request"])

    def test_missing_expected_bounds_fails_closed(self):
        metadata = {
            "schema": "aeroforge.geometry.v2",
            "template": "flange-3d",
            "dimension": 3,
            "qa": {"passed": True},
        }
        outdir = self.tmp / "no-bounds"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_advanced_cam(
                VALIDATED,
                metadata,
                outdir,
                stem="panel",
                process="surface_3d",
                parameters=SURFACE_PARAMETERS,
            )
        plan = json.loads((outdir / "cam-plan.json").read_text(encoding="utf-8"))
        self.assertFalse(plan["checks"]["geometry_matches_request"])
        self.assertFalse(plan["checks"]["toolpath_in_bounds"])

    def test_metadata_gate_requires_schema_template_dimension_and_qa(self):
        bad_metadata = [
            {**SURFACE_METADATA, "schema": "wrong"},
            {**SURFACE_METADATA, "template": "general-3d"},
            {**SURFACE_METADATA, "dimension": 2},
            {**SURFACE_METADATA, "qa": {"passed": False}},
        ]
        for index, metadata in enumerate(bad_metadata):
            with self.subTest(index=index):
                with self.assertRaisesRegex(ValueError, "geometry metadata"):
                    generate_advanced_cam(
                        VALIDATED,
                        metadata,
                        self.tmp / f"bad-metadata-{index}",
                        stem="panel",
                        process="surface_3d",
                        parameters=SURFACE_PARAMETERS,
                    )

    def test_indexed_bounds_use_containment_not_exact_envelope(self):
        larger = {
            **INDEXED5_METADATA,
            "expected_bounds_m": {
                "x": [-0.040, 0.040],
                "y": [0.0, 0.050],
                "z": [-0.010, 0.0],
            },
        }
        plan = generate_advanced_cam(
            VALIDATED,
            larger,
            self.tmp / "indexed-containment",
            stem="bracket",
            process="indexed_5_axis",
            parameters=INDEXED5_PARAMETERS,
            machine=machine(
                name="test-5axis",
                axes=5,
                max_a_deg=90.0,
                max_c_deg=180.0,
                max_spindle_rpm=5000.0,
            ),
        )
        self.assertTrue(plan["passed"], plan["checks"])
        self.assertTrue(plan["checks"]["geometry_matches_request"])
        self.assertTrue(plan["checks"]["toolpath_in_bounds"])

    def test_indexed_hole_outside_part_or_too_deep_fails_closed(self):
        cases = {
            "outside": {
                **INDEXED5_METADATA,
                "expected_bounds_m": {
                    "x": [0.0, 0.020],
                    "y": [0.0, 0.020],
                    "z": [-0.010, 0.0],
                },
            },
            "too-deep": {
                **INDEXED5_METADATA,
                "expected_bounds_m": {
                    "x": [-0.040, 0.040],
                    "y": [0.0, 0.050],
                    "z": [-0.005, 0.0],
                },
            },
        }
        for name, metadata in cases.items():
            with self.subTest(case=name):
                outdir = self.tmp / f"indexed-{name}"
                with self.assertRaisesRegex(ValueError, "CAM checks failed"):
                    generate_advanced_cam(
                        VALIDATED,
                        metadata,
                        outdir,
                        stem="bracket",
                        process="indexed_5_axis",
                        parameters=INDEXED5_PARAMETERS,
                        machine=machine(
                            name="test-5axis",
                            axes=5,
                            max_a_deg=90.0,
                            max_c_deg=180.0,
                            max_spindle_rpm=5000.0,
                        ),
                    )
                plan = json.loads((outdir / "cam-plan.json").read_text(encoding="utf-8"))
                self.assertFalse(plan["passed"])
                self.assertFalse(plan["checks"]["geometry_matches_request"])
                self.assertFalse(plan["checks"]["toolpath_in_bounds"])


if __name__ == "__main__":
    unittest.main()
