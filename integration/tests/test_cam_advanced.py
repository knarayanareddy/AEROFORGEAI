"""Contract tests for original advanced CAM planning and machine checks."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from aeroforge_integration.cam_advanced import (
    _bounds_match,
    generate_advanced_cam,
    validate_gcode_against_machine,
    validate_machine_profile,
    validate_process_machine,
    validate_process_parameters,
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
CONTOUR5_PARAMETERS = {
    "path": [
        {"x_mm": 10.0, "y_mm": 10.0, "z_mm": -1.0, "a_deg": 0.0, "c_deg": 0.0},
        {"x_mm": 20.0, "y_mm": 15.0, "z_mm": -2.0, "a_deg": 30.0, "c_deg": 45.0},
        {"x_mm": 30.0, "y_mm": 10.0, "z_mm": -1.0, "a_deg": -30.0, "c_deg": 90.0},
    ],
    "tool_diameter_mm": 6.0,
    "spindle_rpm": 9000.0,
    "feed_mm_min": 600.0,
    "safe_z_mm": 15.0,
}
CONTOUR5_METADATA = {
    "schema": "aeroforge.geometry.v2",
    "template": "flange-3d",
    "dimension": 3,
    "qa": {"passed": True},
    "expected_bounds_m": {
        "x": [0.005, 0.040],
        "y": [0.005, 0.020],
        "z": [-0.005, 0.0],
    },
}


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


    def test_machine_profile_normalizes_optional_safety_limits(self):
        default = validate_machine_profile(machine())
        self.assertEqual(default["min_clearance_mm"], 1.0)
        self.assertIsNone(default["max_tool_length_mm"])
        self.assertIsNone(default["max_rotary_speed_deg_min"])

        configured = validate_machine_profile(
            machine(
                min_clearance_mm=3.5,
                max_tool_length_mm=25.0,
                max_rotary_speed_deg_min=5000.0,
            )
        )
        self.assertEqual(configured["min_clearance_mm"], 3.5)
        self.assertEqual(configured["max_tool_length_mm"], 25.0)
        self.assertEqual(configured["max_rotary_speed_deg_min"], 5000.0)

        explicit_none = validate_machine_profile(
            machine(max_tool_length_mm=None, max_rotary_speed_deg_min=None)
        )
        self.assertIsNone(explicit_none["max_tool_length_mm"])
        self.assertIsNone(explicit_none["max_rotary_speed_deg_min"])

    def test_machine_profile_rejects_bad_safety_limits(self):
        cases = [
            machine(min_clearance_mm=0.0),
            machine(min_clearance_mm=-1.0),
            machine(min_clearance_mm=float("nan")),
            machine(min_clearance_mm=float("inf")),
            machine(min_clearance_mm="1"),
            machine(max_tool_length_mm=0.0),
            machine(max_tool_length_mm=-2.0),
            machine(max_tool_length_mm=float("nan")),
            machine(max_tool_length_mm=float("inf")),
            machine(max_rotary_speed_deg_min=0.0),
            machine(max_rotary_speed_deg_min=-30.0),
            machine(max_rotary_speed_deg_min=float("nan")),
            machine(max_rotary_speed_deg_min=float("inf")),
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

    def test_valid_gcode_with_g2_g3_arcs_passes(self):
        cases = [
            "G2 X30.000 Y20.000 Z-2.000 I10.000 J0.000 F300.000",
            "G3 X30.000 Y20.000 Z-2.000 R10.000 F300.000",
            "G18 G2 X30.000 Z-2.000 I10.000 K0.000 F300.000",
        ]
        for arc_line in cases:
            with self.subTest(arc_line=arc_line):
                gcode = GOOD_GCODE.replace(
                    "G1 X30.000 Y40.000 Z-2.000 F300.000", arc_line
                )
                result = validate_gcode_against_machine(gcode, machine())
                self.assertTrue(result["passed"], result["violations"])
                self.assertEqual(result["violations"], [])

    def test_g2_g3_arc_offset_cannot_hide_overtravel(self):
        gcode = """%
G21
G90
G94
G17
S10000 M3
G0 Z0.000
G0 X0.000 Y0.000
G2 X1.000 Y0.000 I100.000 J0.000 F300.000
G0 Z5.000
M5
M30
%
"""
        result = validate_gcode_against_machine(
            gcode,
            machine(max_travel_mm={"x": 50.0, "y": 50.0, "z": 50.0}),
        )
        self.assertFalse(result["passed"])
        self.assertRegex(
            "\n".join(result["violations"]),
            "G2/G3 arc extents on X axis exceed travel limit",
        )

        no_prior = """%
G21
G90
G94
G17
S10000 M3
G2 X10.000 Y0.000 I5.000 J0.000 F300.000
M30
%
"""
        missing = validate_gcode_against_machine(no_prior, machine())
        self.assertFalse(missing["passed"])
        self.assertRegex(
            "\n".join(missing["violations"]),
            "cannot be checked without prior X/Y position",
        )

    def test_g95_feed_is_checked_against_mm_per_min_limit(self):
        g95_good = """%
G21
G90
G95
S2000.000 M3
G0 X50.000 Z10.000
G1 X20.000 Z-10.000 F0.200
M5
M30
%
"""
        lathe = machine(
            name="test-lathe",
            axes=3,
            max_feed_mm_min=1000.0,
            max_spindle_rpm=4000.0,
        )
        good = validate_gcode_against_machine(g95_good, lathe)
        self.assertTrue(good["passed"], good["violations"])

        too_fast = validate_gcode_against_machine(
            g95_good.replace("F0.200", "F5.000"), lathe
        )
        self.assertFalse(too_fast["passed"])
        self.assertRegex(
            "\n".join(too_fast["violations"]),
            "G95 feed F5.000 at S2000.000.*exceeds max_feed_mm_min",
        )

        no_spindle = """%
G21
G90
G95
G1 X20.000 Z-10.000 F0.200
M30
%
"""
        missing = validate_gcode_against_machine(no_spindle, lathe)
        self.assertFalse(missing["passed"])
        self.assertRegex(
            "\n".join(missing["violations"]),
            "G95 feed.*requires a positive spindle speed",
        )

    def test_cutting_move_requires_active_feed(self):
        missing_first_feed = GOOD_GCODE.replace(
            "G1 Z-2.000 F300.000", "G1 Z-2.000"
        )
        result = validate_gcode_against_machine(missing_first_feed, machine())
        self.assertFalse(result["passed"])
        self.assertRegex(
            "\n".join(result["violations"]),
            r"line 9: cutting move requires an active feed rate F",
        )

        inherited_feed = GOOD_GCODE.replace(
            "G1 X30.000 Y40.000 Z-2.000 F300.000",
            "G1 X30.000 Y40.000 Z-2.000",
        )
        inherited = validate_gcode_against_machine(inherited_feed, machine())
        self.assertTrue(inherited["passed"], inherited["violations"])

    def test_g95_inherited_feed_rechecks_spindle_and_feed_limit(self):
        inherited_no_spindle = """%
G21
G90
G95
S2000.000 M3
G0 X50.000 Z10.000
G1 X20.000 Z-10.000 F0.200
M5
G1 X10.000 Z-10.000
M30
%
"""
        lathe = machine(
            name="test-lathe",
            axes=3,
            max_feed_mm_min=1000.0,
            max_spindle_rpm=4000.0,
        )
        no_spindle = validate_gcode_against_machine(inherited_no_spindle, lathe)
        self.assertFalse(no_spindle["passed"])
        self.assertRegex(
            "\n".join(no_spindle["violations"]),
            r"G95 cutting move requires a positive spindle speed S",
        )

        inherited_too_fast = """%
G21
G90
G95
S3000.000 M3
G1 X20.000 Z-10.000 F0.500
G1 X10.000 Z-10.000
M30
%
"""
        too_fast = validate_gcode_against_machine(inherited_too_fast, lathe)
        self.assertFalse(too_fast["passed"])
        self.assertRegex(
            "\n".join(too_fast["violations"]),
            r"G95 feed F0.500 at S3000.000.*exceeds max_feed_mm_min",
        )

    def test_malformed_g2_g3_arcs_fail_closed(self):
        cases = [
            (
                "G2 X30.000 Y40.000 Z-2.000 F300.000",
                "requires I, J, K, or R",
            ),
            (
                "G2 X30.000 Y40.000 Z-2.000 I5.000 R5.000 F300.000",
                "cannot use both R and I/J/K",
            ),
            (
                "G3 X30.000 Y40.000 Z-2.000 R0.000 F300.000",
                "must not be zero",
            ),
            (
                "G1 X30.000 Y40.000 Z-2.000 I5.000 F300.000",
                "require G2 or G3",
            ),
            (
                "G2 X30.000 Y40.000 Z-2.000 I5.000 I6.000 F300.000",
                "duplicate I arc word",
            ),
        ]
        for arc_line, expected in cases:
            with self.subTest(expected=expected):
                gcode = GOOD_GCODE.replace(
                    "G1 X30.000 Y40.000 Z-2.000 F300.000", arc_line
                )
                result = validate_gcode_against_machine(gcode, machine())
                self.assertFalse(result["passed"])
                self.assertRegex("\n".join(result["violations"]), expected)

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
            (GOOD_GCODE.replace("G1 Z-2.000", "G2 Z-2.000"), machine(), "requires I, J, K, or R"),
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

    def test_contour_5_axis_plan_writes_interpolated_gcode_and_checks(self):
        outdir = self.tmp / "contour-5axis"
        profile = machine(
            name="test-5axis",
            axes=5,
            max_a_deg=90.0,
            max_c_deg=180.0,
            max_spindle_rpm=12000.0,
            max_feed_mm_min=1000.0,
        )
        plan = generate_advanced_cam(
            VALIDATED,
            CONTOUR5_METADATA,
            outdir,
            stem="blade",
            process="contour_5_axis",
            parameters=CONTOUR5_PARAMETERS,
            machine=profile,
        )
        self.assertTrue(plan["passed"], plan["checks"])
        self.assertEqual(plan["process"], "cnc_milling_5_axis_contour")
        self.assertEqual(plan["process_id"], "contour_5_axis")
        operation = plan["operations"][0]
        self.assertEqual(operation["id"], "contour_5_axis")
        self.assertEqual(operation["type"], "contour_5_axis")
        self.assertEqual(len(operation["points"]), 3)
        self.assertEqual(
            operation["points"][0],
            {"x_mm": 10.0, "y_mm": 10.0, "z_mm": -1.0, "a_deg": 0.0, "c_deg": 0.0},
        )
        self.assertEqual(operation["points"][1]["a_deg"], 30.0)
        self.assertEqual(operation["points"][2]["c_deg"], 90.0)
        self.assertGreater(operation["cut_length_mm"], 0.0)
        self.assertEqual(plan["tools"][0]["type"], "ball_end_mill")
        self.assertEqual(plan["tools"][0]["diameter_mm"], 6.0)
        self.assertEqual(plan["settings"]["safe_z_mm"], 15.0)
        self.assertTrue(plan["checks"]["five_axis_machine_available"])
        self.assertTrue(plan["checks"]["angles_within_rotary_limits"])
        self.assertTrue(plan["checks"]["geometry_matches_request"])
        self.assertTrue(plan["checks"]["toolpath_in_bounds"])
        self.assertTrue(plan["checks"]["machine_validation"])
        gcode_path = outdir / "blade.gcode"
        gcode = gcode_path.read_text(encoding="utf-8")
        self.assertIn("(PROCESS: cnc_milling_5_axis_contour)", gcode)
        self.assertIn("G0 X10.000 Y10.000 A0.000 C0.000", gcode)
        self.assertIn("G1 Z-1.000 F600.000", gcode)
        self.assertIn(
            "G1 X20.000 Y15.000 Z-2.000 A30.000 C45.000 F600.000", gcode
        )
        self.assertIn(
            "G1 X30.000 Y10.000 Z-1.000 A-30.000 C90.000 F600.000", gcode
        )
        self.assertTrue(gcode.rstrip().endswith("M30\n%"))
        self.assertEqual(
            plan["gcode"]["sha256"], hashlib.sha256(gcode_path.read_bytes()).hexdigest()
        )

    def test_contour_5_axis_requires_five_axis_machine_and_rotary_limits(self):
        parameters = validate_process_parameters("contour_5_axis", CONTOUR5_PARAMETERS)
        self.assertEqual(len(parameters["path"]), 3)
        for name, profile, expected in [
            (
                "four-axis",
                validate_machine_profile(
                    machine(axes=4, max_a_deg=180.0, max_c_deg=180.0)
                ),
                "exactly 5 axes",
            ),
            (
                "missing-c-limit",
                validate_machine_profile(machine(axes=5, max_a_deg=180.0)),
                "max_a_deg and max_c_deg",
            ),
            (
                "missing-a-limit",
                validate_machine_profile(machine(axes=5, max_c_deg=180.0)),
                "max_a_deg and max_c_deg",
            ),
        ]:
            with self.subTest(case=name):
                with self.assertRaisesRegex(ValueError, expected):
                    validate_process_machine("contour_5_axis", parameters, profile)
                outdir = self.tmp / f"contour-{name}"
                with self.assertRaisesRegex(ValueError, expected):
                    generate_advanced_cam(
                        VALIDATED,
                        CONTOUR5_METADATA,
                        outdir,
                        stem="blade",
                        process="contour_5_axis",
                        parameters=CONTOUR5_PARAMETERS,
                        machine=profile,
                    )
                self.assertFalse((outdir / "blade.gcode").exists())
                self.assertFalse((outdir / "cam-plan.json").exists())

        a_limited = validate_machine_profile(
            machine(axes=5, max_a_deg=20.0, max_c_deg=180.0)
        )
        with self.assertRaisesRegex(ValueError, "A angle exceeds"):
            validate_process_machine("contour_5_axis", parameters, a_limited)
        c_limited = validate_machine_profile(
            machine(axes=5, max_a_deg=180.0, max_c_deg=45.0)
        )
        with self.assertRaisesRegex(ValueError, "C angle exceeds"):
            validate_process_machine("contour_5_axis", parameters, c_limited)

        outdir = self.tmp / "contour-rotary-limit"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_advanced_cam(
                VALIDATED,
                CONTOUR5_METADATA,
                outdir,
                stem="blade",
                process="contour_5_axis",
                parameters=CONTOUR5_PARAMETERS,
                machine=machine(
                    axes=5,
                    max_a_deg=180.0,
                    max_c_deg=45.0,
                    max_spindle_rpm=12000.0,
                    max_feed_mm_min=1000.0,
                ),
            )
        plan = json.loads((outdir / "cam-plan.json").read_text(encoding="utf-8"))
        self.assertFalse(plan["passed"])
        self.assertFalse(plan["checks"]["angles_within_rotary_limits"])
        self.assertFalse(plan["checks"]["machine_validation"])
        self.assertIn(
            "C90.000 exceeds rotary limit",
            " ".join(plan["machine_validation"]["violations"]),
        )

    def test_contour_5_axis_uses_bounds_containment(self):
        larger = {
            **CONTOUR5_METADATA,
            "expected_bounds_m": {
                "x": [0.0, 0.050],
                "y": [0.0, 0.030],
                "z": [-0.010, 0.0],
            },
        }
        plan = generate_advanced_cam(
            VALIDATED,
            larger,
            self.tmp / "contour-containment",
            stem="blade",
            process="contour_5_axis",
            parameters=CONTOUR5_PARAMETERS,
            machine=machine(
                axes=5,
                max_a_deg=90.0,
                max_c_deg=180.0,
                max_spindle_rpm=12000.0,
                max_feed_mm_min=1000.0,
            ),
        )
        self.assertTrue(plan["passed"], plan["checks"])
        self.assertTrue(plan["checks"]["geometry_matches_request"])
        self.assertTrue(plan["checks"]["toolpath_in_bounds"])

        too_small = {
            **CONTOUR5_METADATA,
            "expected_bounds_m": {
                "x": [0.010, 0.020],
                "y": [0.005, 0.020],
                "z": [-0.005, 0.0],
            },
        }
        outdir = self.tmp / "contour-outside"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_advanced_cam(
                VALIDATED,
                too_small,
                outdir,
                stem="blade",
                process="contour_5_axis",
                parameters=CONTOUR5_PARAMETERS,
                machine=machine(
                    axes=5,
                    max_a_deg=90.0,
                    max_c_deg=180.0,
                    max_spindle_rpm=12000.0,
                    max_feed_mm_min=1000.0,
                ),
            )
        plan = json.loads((outdir / "cam-plan.json").read_text(encoding="utf-8"))
        self.assertFalse(plan["passed"])
        self.assertFalse(plan["checks"]["geometry_matches_request"])
        self.assertFalse(plan["checks"]["toolpath_in_bounds"])

    def test_contour_5_axis_negative_z_defaults_to_positive_safe_z(self):
        parameters = {
            **CONTOUR5_PARAMETERS,
            "path": [
                {**CONTOUR5_PARAMETERS["path"][0], "z_mm": -50.0},
                {**CONTOUR5_PARAMETERS["path"][1], "z_mm": -60.0},
            ],
        }
        parameters.pop("safe_z_mm", None)
        validated = validate_process_parameters("contour_5_axis", parameters)
        self.assertGreaterEqual(validated["safe_z_mm"], 5.0)
        self.assertGreater(validated["safe_z_mm"], -50.0)
        self.assertRegex(str(validated["safe_z_mm"]), r"^-?\d")
        self.assertGreaterEqual(float(validated["safe_z_mm"]), 5.0)

    def test_contour_5_axis_invalid_parameters_fail_closed(self):
        repeated_pose = {
            **CONTOUR5_PARAMETERS,
            "path": [
                CONTOUR5_PARAMETERS["path"][0],
                CONTOUR5_PARAMETERS["path"][0],
            ],
        }
        too_high_a = {
            **CONTOUR5_PARAMETERS,
            "path": [
                CONTOUR5_PARAMETERS["path"][0],
                {**CONTOUR5_PARAMETERS["path"][1], "a_deg": 181.0},
            ],
        }
        cases = [
            ("one-point", {**CONTOUR5_PARAMETERS, "path": CONTOUR5_PARAMETERS["path"][:1]}, "2 to 500"),
            ("repeated-pose", repeated_pose, "repeated consecutive poses"),
            ("a-range", too_high_a, "a_deg"),
            (
                "safe-z-below-path",
                {
                    **CONTOUR5_PARAMETERS,
                    "safe_z_mm": 3.0,
                    "path": [
                        CONTOUR5_PARAMETERS["path"][0],
                        {**CONTOUR5_PARAMETERS["path"][1], "z_mm": 5.0},
                    ],
                },
                "above the highest path z",
            ),
            (
                "safe-z-nonpositive",
                {**CONTOUR5_PARAMETERS, "safe_z_mm": -1.0},
                "must be > 0",
            ),
            (
                "missing-path-field",
                {
                    **CONTOUR5_PARAMETERS,
                    "path": [
                        CONTOUR5_PARAMETERS["path"][0],
                        {"x_mm": 20.0, "y_mm": 15.0, "z_mm": -2.0, "a_deg": 30.0},
                    ],
                },
                "missing required fields",
            ),
            ("extra-field", {**CONTOUR5_PARAMETERS, "extra": True}, "unexpected fields"),
            ("tool", {**CONTOUR5_PARAMETERS, "tool_diameter_mm": 0.0}, "tool_diameter_mm"),
            ("nan", {**CONTOUR5_PARAMETERS, "feed_mm_min": float("nan")}, "finite"),
        ]
        for name, parameters, expected in cases:
            with self.subTest(case=name):
                outdir = self.tmp / f"contour-bad-{name}"
                with self.assertRaisesRegex(ValueError, expected):
                    generate_advanced_cam(
                        VALIDATED,
                        CONTOUR5_METADATA,
                        outdir,
                        stem="blade",
                        process="contour_5_axis",
                        parameters=parameters,
                        machine=machine(
                            axes=5,
                            max_a_deg=180.0,
                            max_c_deg=180.0,
                            max_spindle_rpm=12000.0,
                            max_feed_mm_min=1000.0,
                        ),
                    )
                self.assertFalse((outdir / "blade.gcode").exists())
                self.assertFalse((outdir / "cam-plan.json").exists())

    def test_contour_5_axis_generation_is_deterministic(self):
        first = self.tmp / "contour-first"
        second = self.tmp / "contour-second"
        profile = machine(
            axes=5,
            max_a_deg=90.0,
            max_c_deg=180.0,
            max_spindle_rpm=12000.0,
            max_feed_mm_min=1000.0,
        )
        for outdir in (first, second):
            generate_advanced_cam(
                VALIDATED,
                CONTOUR5_METADATA,
                outdir,
                stem="blade",
                process="contour_5_axis",
                parameters=CONTOUR5_PARAMETERS,
                machine=profile,
            )
        self.assertEqual(
            (first / "blade.gcode").read_bytes(),
            (second / "blade.gcode").read_bytes(),
        )
        self.assertEqual(
            (first / "cam-plan.json").read_bytes(),
            (second / "cam-plan.json").read_bytes(),
        )

    def test_turning_finish_allowance_controls_roughing_target(self):
        parameters = {**TURNING_PARAMETERS, "finish_allowance_mm": 2.0}
        outdir = self.tmp / "turning-allowance"
        plan = generate_advanced_cam(
            VALIDATED,
            TURNING_METADATA,
            outdir,
            stem="shaft",
            process="turning",
            parameters=parameters,
            machine=machine(
                name="test-lathe",
                axes=3,
                max_feed_mm_min=1000.0,
                max_spindle_rpm=4000.0,
            ),
        )
        self.assertTrue(plan["passed"], plan["checks"])
        self.assertEqual(plan["settings"]["finish_allowance_mm"], 2.0)
        self.assertEqual(plan["settings"]["rough_target_diameter_mm"], 32.0)
        rough = [
            path_pass["x_mm"]
            for path_pass in plan["operations"][0]["passes"]
            if path_pass["kind"] == "rough"
        ]
        self.assertEqual(rough, [35.0, 32.0])
        finish = [
            path_pass
            for path_pass in plan["operations"][0]["passes"]
            if path_pass["kind"] == "finish"
        ]
        self.assertEqual(finish[0]["points_mm"][0][0], 20.0)
        self.assertTrue(plan["checks"]["finish_allowance_valid"])
        self.assertTrue(plan["checks"]["machine_validation"])

        for name, bad_value, expected in [
            ("negative", -1.0, "must be >= 0"),
            ("too-large", 25.0, "must be <= 20"),
            ("leaves-no-stock", 10.0, "leaves no stock"),
        ]:
            with self.subTest(case=name):
                with self.assertRaisesRegex(ValueError, expected):
                    generate_advanced_cam(
                        VALIDATED,
                        TURNING_METADATA,
                        self.tmp / f"turning-bad-{name}",
                        stem="shaft",
                        process="turning",
                        parameters={**TURNING_PARAMETERS, "finish_allowance_mm": bad_value},
                    )

    def test_surface_direction_and_tool_type_are_honored(self):
        parameters = {
            **SURFACE_PARAMETERS,
            "direction": "y",
            "tool_type": "ball_end_mill",
        }
        outdir = self.tmp / "surface-y"
        plan = generate_advanced_cam(
            VALIDATED,
            SURFACE_METADATA,
            outdir,
            stem="panel",
            process="surface_3d",
            parameters=parameters,
            machine=machine(max_spindle_rpm=10000.0),
        )
        self.assertTrue(plan["passed"], plan["checks"])
        self.assertEqual(plan["settings"]["direction"], "y")
        self.assertEqual(plan["settings"]["tool_type"], "ball_end_mill")
        self.assertEqual(plan["tools"][0]["type"], "ball_end_mill")
        self.assertEqual(plan["operations"][0]["direction"], "y")
        self.assertEqual(plan["operations"][0]["tool_type"], "ball_end_mill")
        passes = plan["operations"][0]["passes"]
        self.assertEqual(len(passes), 11)
        self.assertEqual(len(passes[0]["points_mm"]), 6)
        self.assertEqual(passes[0]["points_mm"][0], [0.0, 0.0, 0.0])
        self.assertEqual(passes[1]["points_mm"][0], [2.0, 10.0, 0.2])
        self.assertTrue(plan["checks"]["scan_direction_valid"])
        self.assertTrue(plan["checks"]["tool_type_valid"])

        for name, overrides, expected in [
            ("direction", {"direction": "z"}, "direction"),
            ("tool-type", {"tool_type": "laser"}, "tool_type"),
        ]:
            with self.subTest(case=name):
                with self.assertRaisesRegex(ValueError, expected):
                    generate_advanced_cam(
                        VALIDATED,
                        SURFACE_METADATA,
                        self.tmp / f"surface-bad-{name}",
                        stem="panel",
                        process="surface_3d",
                        parameters={**SURFACE_PARAMETERS, **overrides},
                        machine=machine(max_spindle_rpm=10000.0),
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

    def test_turning_feed_rate_uses_mm_per_min_limit(self):
        parameters = validate_process_parameters("turning", TURNING_PARAMETERS)
        valid_profile = validate_machine_profile(
            machine(
                name="test-lathe",
                axes=3,
                max_feed_mm_min=1000.0,
                max_spindle_rpm=4000.0,
            )
        )
        validate_process_machine("turning", parameters, valid_profile)

        too_fast_parameters = validate_process_parameters(
            "turning", {**TURNING_PARAMETERS, "feed_mm_per_rev": 1000.0}
        )
        tight_profile = validate_machine_profile(
            machine(
                name="test-lathe",
                axes=3,
                max_feed_mm_min=2000.0,
                max_spindle_rpm=4000.0,
            )
        )
        with self.assertRaisesRegex(
            ValueError, "feed_mm_per_rev \\* spindle_rpm must not exceed machine max_feed_mm_min"
        ):
            validate_process_machine("turning", too_fast_parameters, tight_profile)

        outdir = self.tmp / "turning-feed-limit"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_advanced_cam(
                VALIDATED,
                TURNING_METADATA,
                outdir,
                stem="shaft",
                process="turning",
                parameters={**TURNING_PARAMETERS, "feed_mm_per_rev": 1000.0},
                machine=machine(
                    name="test-lathe",
                    axes=3,
                    max_feed_mm_min=2000.0,
                    max_spindle_rpm=4000.0,
                ),
            )
        plan = json.loads((outdir / "cam-plan.json").read_text(encoding="utf-8"))
        self.assertFalse(plan["passed"])
        self.assertFalse(plan["checks"]["machine_validation"])
        self.assertRegex(
            " ".join(plan["machine_validation"]["violations"]),
            "G95 feed.*exceeds max_feed_mm_min",
        )

    def test_validation_failure_removes_stale_artifacts(self):
        outdir = self.tmp / "stale-validation"
        outdir.mkdir()
        (outdir / "panel.gcode").write_text("stale", encoding="utf-8")
        (outdir / "cam-plan.json").write_text('{"passed": true}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "3-D geometry metadata"):
            generate_advanced_cam(
                VALIDATED,
                {**SURFACE_METADATA, "dimension": 2},
                outdir,
                stem="panel",
                process="surface_3d",
                parameters=SURFACE_PARAMETERS,
            )
        self.assertFalse((outdir / "panel.gcode").exists())
        self.assertFalse((outdir / "cam-plan.json").exists())

        (outdir / "panel.gcode").write_text("stale", encoding="utf-8")
        (outdir / "cam-plan.json").write_text('{"passed": true}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "process must be one of"):
            generate_advanced_cam(
                VALIDATED,
                SURFACE_METADATA,
                outdir,
                stem="panel",
                process="bogus_process",
                parameters=SURFACE_PARAMETERS,
            )
        self.assertFalse((outdir / "panel.gcode").exists())
        self.assertFalse((outdir / "cam-plan.json").exists())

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

    def test_surface_rapid_clearance_and_tool_reach_fail_closed(self):
        passed = generate_advanced_cam(
            VALIDATED,
            SURFACE_METADATA,
            self.tmp / "surface-safety-pass",
            stem="panel",
            process="surface_3d",
            parameters=SURFACE_PARAMETERS,
            machine=machine(
                max_spindle_rpm=10000.0,
                min_clearance_mm=1.0,
                max_tool_length_mm=2.5,
            ),
        )
        self.assertTrue(passed["passed"], passed["checks"])
        self.assertTrue(passed["toolpath_checks"]["rapid_clearance"]["passed"])
        self.assertEqual(passed["toolpath_checks"]["rapid_clearance"]["required_z_mm"], 3.0)
        self.assertTrue(passed["toolpath_checks"]["tool_reach"]["passed"])
        self.assertEqual(passed["toolpath_checks"]["tool_reach"]["required_reach_mm"], 2.0)

        rapid_out = self.tmp / "surface-rapid-fail"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_advanced_cam(
                VALIDATED,
                SURFACE_METADATA,
                rapid_out,
                stem="panel",
                process="surface_3d",
                parameters=SURFACE_PARAMETERS,
                machine=machine(
                    max_spindle_rpm=10000.0,
                    min_clearance_mm=10.0,
                ),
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

        reach_out = self.tmp / "surface-reach-fail"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_advanced_cam(
                VALIDATED,
                SURFACE_METADATA,
                reach_out,
                stem="panel",
                process="surface_3d",
                parameters=SURFACE_PARAMETERS,
                machine=machine(
                    max_spindle_rpm=10000.0,
                    max_tool_length_mm=1.0,
                ),
            )
        reach_plan = json.loads(
            (reach_out / "cam-plan.json").read_text(encoding="utf-8")
        )
        self.assertFalse(reach_plan["checks"]["tool_reach"])
        self.assertRegex(
            " ".join(reach_plan["toolpath_checks"]["tool_reach"]["violations"]),
            "required tool reach 2.000 mm exceeds max_tool_length_mm 1.000 mm",
        )

    def test_indexed_tool_reach_fails_when_overhang_too_short(self):
        outdir = self.tmp / "indexed-reach-fail"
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
                    max_c_deg=180.0,
                    max_spindle_rpm=5000.0,
                    max_tool_length_mm=5.0,
                ),
            )
        plan = json.loads((outdir / "cam-plan.json").read_text(encoding="utf-8"))
        self.assertFalse(plan["checks"]["tool_reach"])
        self.assertEqual(plan["toolpath_checks"]["tool_reach"]["required_reach_mm"], 8.0)
        self.assertRegex(
            " ".join(plan["toolpath_checks"]["tool_reach"]["violations"]),
            "exceeds max_tool_length_mm",
        )

    def test_bounds_match_allows_cad_kernel_bbox_padding(self):
        metadata = {
            "expected_bounds_m": {
                "x": [-0.0145001, 0.0145001],
                "y": [-0.0145001, 0.0145001],
                "z": [-0.0030001, 0.0030001],
            }
        }
        nominal = {
            "x": [-14.5, 14.5],
            "y": [-14.5, 14.5],
            "z": [-3.0, 3.0],
        }
        self.assertTrue(_bounds_match(nominal, metadata))
        self.assertFalse(
            _bounds_match({**nominal, "z": [-2.0, 2.0]}, metadata)
        )

    def test_indexed_rotary_indexing_happens_after_z_retract(self):
        cases = [
            (
                "indexed_4_axis",
                INDEXED_PARAMETERS,
                INDEXED_METADATA,
                machine(
                    name="test-4axis",
                    axes=4,
                    max_a_deg=120.0,
                    max_spindle_rpm=5000.0,
                ),
                "housing",
            ),
            (
                "indexed_5_axis",
                INDEXED5_PARAMETERS,
                INDEXED5_METADATA,
                machine(
                    name="test-5axis",
                    axes=5,
                    max_a_deg=90.0,
                    max_c_deg=180.0,
                    max_spindle_rpm=5000.0,
                ),
                "bracket",
            ),
        ]
        for process, parameters, metadata, profile, stem in cases:
            with self.subTest(process=process):
                outdir = self.tmp / f"retract-order-{process}"
                plan = generate_advanced_cam(
                    VALIDATED,
                    metadata,
                    outdir,
                    stem=stem,
                    process=process,
                    parameters=parameters,
                    machine=profile,
                )
                self.assertTrue(plan["passed"], plan["checks"])
                lines = (outdir / f"{stem}.gcode").read_text(encoding="utf-8").splitlines()
                saw_cut = False
                checked_rotary_lines = 0
                post_cut_rotary_lines = 0
                for index, line in enumerate(lines):
                    if line.startswith("G1 Z"):
                        saw_cut = True
                    if not line.startswith("G0 A"):
                        continue
                    self.assertGreater(index, 0)
                    self.assertEqual(
                        lines[index - 1],
                        "G0 Z15.000",
                        f"rotary line {line!r} must follow a Z retract",
                    )
                    checked_rotary_lines += 1
                    if saw_cut:
                        post_cut_rotary_lines += 1
                self.assertGreater(checked_rotary_lines, 0)
                self.assertGreater(post_cut_rotary_lines, 0)

    def test_contour_rotary_rate_check_passes_and_fails_closed(self):
        machine_5axis = machine(
            name="test-5axis",
            axes=5,
            max_a_deg=90.0,
            max_c_deg=180.0,
            max_spindle_rpm=12000.0,
            max_feed_mm_min=1000.0,
        )
        passed = generate_advanced_cam(
            VALIDATED,
            CONTOUR5_METADATA,
            self.tmp / "contour-rate-pass",
            stem="blade",
            process="contour_5_axis",
            parameters=CONTOUR5_PARAMETERS,
            machine={**machine_5axis, "max_rotary_speed_deg_min": 4000.0},
        )
        self.assertTrue(passed["passed"], passed["checks"])
        rate_report = passed["toolpath_checks"]["simultaneous_rotary_rate"]
        self.assertTrue(rate_report["checked"])
        self.assertTrue(rate_report["passed"])
        self.assertGreater(rate_report["max_rate_deg_min"], 0.0)
        self.assertTrue(passed["checks"]["simultaneous_rotary_rate"])

        failed_out = self.tmp / "contour-rate-fail"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_advanced_cam(
                VALIDATED,
                CONTOUR5_METADATA,
                failed_out,
                stem="blade",
                process="contour_5_axis",
                parameters=CONTOUR5_PARAMETERS,
                machine={**machine_5axis, "max_rotary_speed_deg_min": 1000.0},
            )
        failed_plan = json.loads(
            (failed_out / "cam-plan.json").read_text(encoding="utf-8")
        )
        self.assertFalse(failed_plan["checks"]["simultaneous_rotary_rate"])
        self.assertRegex(
            " ".join(
                failed_plan["toolpath_checks"]["simultaneous_rotary_rate"]["violations"]
            ),
            "simultaneous rotary rate .* exceeds max_rotary_speed_deg_min",
        )

    def test_rotary_rate_rejects_zero_length_segment_with_rotation(self):
        parameters = {
            **CONTOUR5_PARAMETERS,
            "path": [
                {"x_mm": 10.0, "y_mm": 10.0, "z_mm": -1.0, "a_deg": 0.0, "c_deg": 0.0},
                {"x_mm": 10.0, "y_mm": 10.0, "z_mm": -1.0, "a_deg": 30.0, "c_deg": 0.0},
            ],
        }
        outdir = self.tmp / "contour-zero-length"
        with self.assertRaisesRegex(ValueError, "CAM checks failed"):
            generate_advanced_cam(
                VALIDATED,
                CONTOUR5_METADATA,
                outdir,
                stem="blade",
                process="contour_5_axis",
                parameters=parameters,
                machine=machine(
                    axes=5,
                    max_a_deg=90.0,
                    max_c_deg=180.0,
                    max_spindle_rpm=12000.0,
                    max_feed_mm_min=1000.0,
                    max_rotary_speed_deg_min=5000.0,
                ),
            )
        plan = json.loads((outdir / "cam-plan.json").read_text(encoding="utf-8"))
        self.assertFalse(plan["checks"]["simultaneous_rotary_rate"])
        self.assertRegex(
            " ".join(
                plan["toolpath_checks"]["simultaneous_rotary_rate"]["violations"]
            ),
            "zero-length linear path has 30.000 deg rotary motion",
        )


if __name__ == "__main__":
    unittest.main()
