"""Contract tests for the typed deterministic CAD request."""
from __future__ import annotations

import unittest

from aeroforge_integration.cad_contract import (
    CAD_REQUEST_SCHEMA,
    CAD_REQUEST_SCHEMA_ID,
    CAD_TEMPLATES,
    CAM_MATERIALS,
    validate_cad_request,
)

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
        "name": "contract-3axis-surface",
        "axes": 3,
        "max_travel_mm": {"x": 500.0, "y": 500.0, "z": 200.0},
        "max_feed_mm_min": 2000.0,
        "max_spindle_rpm": 12000.0,
        "supports_tool_change": False,
    },
}


class CadContractTests(unittest.TestCase):
    def test_schema_and_template_registry_are_fail_closed(self):
        self.assertEqual(
            CAD_TEMPLATES,
            (
                "wedge-2d",
                "mounting-bracket-3d",
                "flange-3d",
                "general-3d",
                "step-import-3d",
                "assembly-3d",
            ),
        )
        self.assertEqual(CAD_REQUEST_SCHEMA["type"], "object")
        self.assertFalse(CAD_REQUEST_SCHEMA["additionalProperties"])
        self.assertEqual(set(CAD_REQUEST_SCHEMA["required"]), {"template", "parameters"})
        self.assertEqual(CAD_REQUEST_SCHEMA["properties"]["schema"]["const"], CAD_REQUEST_SCHEMA_ID)
        self.assertIn("cam", CAD_REQUEST_SCHEMA["properties"])
        self.assertIn("drawing", CAD_REQUEST_SCHEMA["properties"])
        self.assertEqual(
            CAD_REQUEST_SCHEMA["properties"]["drawing"]["properties"]["sheet_size"]["enum"],
            ["A0", "A1", "A2", "A3", "A4"],
        )
        drawing_properties = CAD_REQUEST_SCHEMA["properties"]["drawing"]["properties"]
        for field in ("project", "approved_by", "notes"):
            self.assertIn(field, drawing_properties)
        cam_properties = CAD_REQUEST_SCHEMA["properties"]["cam"]["properties"]
        self.assertEqual(cam_properties["material"]["enum"], list(CAM_MATERIALS))
        self.assertIn("tabs", cam_properties)
        self.assertEqual(
            cam_properties["tabs"]["properties"]["count"]["minimum"], 2
        )
        self.assertEqual(
            cam_properties["tabs"]["properties"]["count"]["maximum"], 8
        )

    def test_wedge_request_normalises_numbers(self):
        self.assertEqual(
            validate_cad_request({"template": "wedge-2d", "parameters": {"theta_deg": 12}}),
            {
                "schema": CAD_REQUEST_SCHEMA_ID,
                "template": "wedge-2d",
                "units": "m",
                "parameters": {"theta_deg": 12.0},
            },
        )
        self.assertEqual(
            validate_cad_request(
                {
                    "schema": CAD_REQUEST_SCHEMA_ID,
                    "units": "m",
                    "template": "wedge-2d",
                    "parameters": {"theta_deg": 10.5},
                }
            )["parameters"]["theta_deg"],
            10.5,
        )

    def test_mounting_bracket_request_normalises_numbers(self):
        result = validate_cad_request(
            {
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
        )
        self.assertEqual(result["schema"], CAD_REQUEST_SCHEMA_ID)
        self.assertEqual(result["template"], "mounting-bracket-3d")
        self.assertEqual(result["units"], "m")
        self.assertTrue(all(isinstance(value, float) for value in result["parameters"].values()))
        self.assertEqual(
            result["parameters"],
            {
                "length_m": 0.12,
                "width_m": 0.08,
                "thickness_m": 0.006,
                "hole_diameter_m": 0.008,
                "hole_inset_m": 0.012,
                "corner_radius_m": 0.004,
            },
        )

    def test_mounting_bracket_accepts_zero_fillet_and_minimum_values(self):
        result = validate_cad_request(
            {
                "template": "mounting-bracket-3d",
                "parameters": {
                    "length_m": 0.02,
                    "width_m": 0.02,
                    "thickness_m": 0.002,
                    "hole_diameter_m": 0.001,
                    "hole_inset_m": 0.002,
                    "corner_radius_m": 0.0,
                },
            }
        )
        self.assertEqual(result["parameters"]["corner_radius_m"], 0.0)

    def test_flange_request_normalises_numbers_and_cross_rules(self):
        result = validate_cad_request(
            {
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
        )
        self.assertEqual(result["template"], "flange-3d")
        self.assertEqual(result["units"], "m")
        self.assertEqual(
            result["parameters"],
            {
                "outer_diameter_m": 0.12,
                "thickness_m": 0.008,
                "bore_diameter_m": 0.04,
                "bolt_circle_diameter_m": 0.09,
                "bolt_hole_diameter_m": 0.008,
                "bolt_hole_count": 6,
            },
        )
        self.assertIsInstance(result["parameters"]["bolt_hole_count"], int)
        matching_cam = validate_cad_request(
            {
                "template": "flange-3d",
                "parameters": result["parameters"],
                "cam": {"stock_thickness_mm": 8.0},
            }
        )
        self.assertEqual(matching_cam["cam"], {"stock_thickness_mm": 8.0})

    def test_general_template_requests_normalise_models(self):
        features = [
            {"type": "box", "length_m": 0.1, "width_m": 0.08, "height_m": 0.04},
            {"type": "fillet", "radius_m": 0.002},
        ]
        general = validate_cad_request(
            {
                "template": "general-3d",
                "parameters": {"features": features},
                "cam": GENERAL_CAM,
            }
        )
        self.assertEqual(general["template"], "general-3d")
        self.assertEqual(general["units"], "m")
        self.assertEqual(general["parameters"], {"features": features})
        self.assertIsInstance(general["parameters"]["features"][0]["length_m"], float)

        advanced = validate_cad_request(
            {
                "template": "general-3d",
                "parameters": {
                    "features": [
                        {
                            "type": "revolve",
                            "points_m": [[0.02, 0.0], [0.04, 0.0], [0.04, 0.05], [0.02, 0.05]],
                            "angle_deg": 360,
                        },
                        {
                            "type": "sweep",
                            "path_m": [[0.0, 0.0, 0.0], [0.04, 0.0, 0.0]],
                            "profile": {"shape": "circle", "radius_m": 0.005},
                        },
                        {
                            "type": "loft",
                            "sections": [
                                {"shape": "circle", "radius_m": 0.02, "z_m": 0.0},
                                {"shape": "rectangle", "width_m": 0.02, "height_m": 0.02, "z_m": 0.04},
                            ],
                            "ruled": True,
                        },
                        {"type": "shell", "thickness_m": 0.002, "open_face": "bottom"},
                    ]
                },
                "cam": GENERAL_CAM,
            }
        )
        self.assertEqual(
            [item["type"] for item in advanced["parameters"]["features"]],
            ["revolve", "sweep", "loft", "shell"],
        )
        self.assertEqual(advanced["parameters"]["features"][0]["angle_deg"], 360.0)
        self.assertEqual(advanced["parameters"]["features"][1]["transition"], "right")
        self.assertEqual(advanced["parameters"]["features"][2]["ruled"], True)
        self.assertEqual(advanced["parameters"]["features"][3]["open_face"], "bottom")

        assembly = validate_cad_request(
            {
                "template": "assembly-3d",
                "parameters": {
                    "name": "left-right",
                    "components": [
                        {
                            "name": "base",
                            "features": [
                                {"type": "box", "length_m": 0.1, "width_m": 0.08, "height_m": 0.04}
                            ],
                        },
                        {
                            "name": "boss",
                            "features": [{"type": "cylinder", "radius_m": 0.02, "height_m": 0.03}],
                            "translation_m": [0, 0, 0.03],
                        },
                    ]
                },
                "cam": GENERAL_CAM,
            }
        )
        self.assertEqual(assembly["template"], "assembly-3d")
        self.assertEqual(assembly["parameters"]["name"], "left-right")
        self.assertEqual(len(assembly["parameters"]["components"]), 2)
        self.assertEqual(
            assembly["parameters"]["components"][1]["translation_m"],
            [0.0, 0.0, 0.03],
        )

    def test_optional_cam_settings_normalise_and_keep_scope(self):
        wedge = validate_cad_request(
            {
                "template": "wedge-2d",
                "parameters": {"theta_deg": 10.0},
                "cam": {
                    "stock_thickness_mm": 10,
                    "tool_diameter_mm": 5,
                    "feed_mm_min": 400,
                    "plunge_mm_min": 120,
                    "spindle_rpm": 9000,
                },
            }
        )
        self.assertEqual(
            wedge["cam"],
            {
                "stock_thickness_mm": 10.0,
                "tool_diameter_mm": 5.0,
                "feed_mm_min": 400.0,
                "plunge_mm_min": 120.0,
                "spindle_rpm": 9000,
            },
        )
        self.assertIsInstance(wedge["cam"]["spindle_rpm"], int)
        without_cam = validate_cad_request(
            {"template": "wedge-2d", "parameters": {"theta_deg": 10.0}}
        )
        self.assertNotIn("cam", without_cam)
        empty_cam = validate_cad_request(
            {"template": "wedge-2d", "parameters": {"theta_deg": 10.0}, "cam": {}}
        )
        self.assertEqual(empty_cam["cam"], {})
        bracket = validate_cad_request(
            {
                "template": "mounting-bracket-3d",
                "parameters": {
                    "length_m": 0.12,
                    "width_m": 0.08,
                    "thickness_m": 0.006,
                    "hole_diameter_m": 0.008,
                    "hole_inset_m": 0.012,
                    "corner_radius_m": 0.004,
                },
                "cam": {"stock_thickness_mm": 6.0},
            }
        )
        self.assertEqual(bracket["cam"], {"stock_thickness_mm": 6.0})

    def test_optional_cam_material_and_tabs_validate_and_keep_scope(self):
        wedge = validate_cad_request(
            {
                "template": "wedge-2d",
                "parameters": {"theta_deg": 10.0},
                "cam": {
                    "material": "mild_steel_1018",
                    "tabs": {"count": 6, "width_mm": 4, "height_mm": 0.8},
                },
            }
        )
        self.assertEqual(
            wedge["cam"],
            {
                "material": "mild_steel_1018",
                "tabs": {"count": 6, "width_mm": 4.0, "height_mm": 0.8},
            },
        )
        for bad_cam, pattern in (
            ({"material": "unobtainium"}, "cam.material"),
            ({"material": ""}, "cam.material"),
            ({"tabs": {"count": 1}}, "count"),
            ({"tabs": {"count": 9}}, "count"),
            ({"tabs": {"count": 4.5}}, "whole number"),
            ({"tabs": {"width_mm": 0.5}}, "width_mm"),
            ({"tabs": {"height_mm": 0}}, "height_mm"),
            ({"tabs": {"extra": 1}}, "unexpected cam.tabs"),
            ({"tabs": []}, "cam.tabs"),
        ):
            with self.subTest(bad_cam=bad_cam):
                with self.assertRaisesRegex(ValueError, pattern):
                    validate_cad_request(
                        {
                            "template": "wedge-2d",
                            "parameters": {"theta_deg": 10.0},
                            "cam": bad_cam,
                        }
                    )
        for field, value in (("material", "brass_360"), ("tabs", {"count": 4})):
            with self.subTest(advanced_field=field):
                with self.assertRaisesRegex(ValueError, "milling override fields"):
                    validate_cad_request(
                        {
                            "template": "general-3d",
                            "parameters": {
                                "features": [
                                    {
                                        "type": "box",
                                        "length_m": 0.1,
                                        "width_m": 0.08,
                                        "height_m": 0.04,
                                    }
                                ]
                            },
                            "cam": {**GENERAL_CAM, field: value},
                        }
                    )

    def test_optional_drawing_config_normalises_and_keeps_defaults(self):
        base = {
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
        without = validate_cad_request(base)
        self.assertNotIn("drawing", without)
        drawing = {
            "title": "MOUNTING BRACKET",
            "drawing_number": "AF-BRACKET-2026-01",
            "revision": "C",
            "material": "AL 6061-T6",
            "sheet_size": "A4",
        }
        result = validate_cad_request({**base, "drawing": drawing})
        self.assertEqual(result["drawing"], drawing)
        partial = validate_cad_request({**base, "drawing": {"title": "BRACKET"}})
        self.assertEqual(partial["drawing"], {"title": "BRACKET"})
        empty = validate_cad_request({**base, "drawing": {}})
        self.assertEqual(empty["drawing"], {})
        for sheet_size in ("A0", "A1", "A2", "A3", "A4"):
            with self.subTest(sheet_size=sheet_size):
                sized = validate_cad_request(
                    {**base, "drawing": {"sheet_size": sheet_size}}
                )
                self.assertEqual(sized["drawing"], {"sheet_size": sheet_size})
        wedge = validate_cad_request(
            {
                "template": "wedge-2d",
                "parameters": {"theta_deg": 10.0},
                "drawing": {
                    "title": "WEDGE",
                    "drawing_number": "AF-WEDGE-1",
                    "project": "AEROFORGE",
                    "approved_by": "J DOE",
                    "notes": "REMOVE BURRS",
                },
            }
        )
        self.assertEqual(wedge["drawing"]["title"], "WEDGE")
        self.assertEqual(wedge["drawing"]["project"], "AEROFORGE")
        self.assertEqual(wedge["drawing"]["approved_by"], "J DOE")
        self.assertEqual(wedge["drawing"]["notes"], "REMOVE BURRS")
        extended = validate_cad_request(
            {
                **base,
                "drawing": {
                    "project": "AEROFORGE PROPULSION",
                    "approved_by": "J DOE",
                    "notes": "DEBURR ALL EDGES",
                },
            }
        )
        self.assertEqual(
            extended["drawing"],
            {
                "project": "AEROFORGE PROPULSION",
                "approved_by": "J DOE",
                "notes": "DEBURR ALL EDGES",
            },
        )

    def test_advanced_cam_accepts_indexed_5_axis_process(self):
        result = validate_cad_request(
            {
                "template": "general-3d",
                "parameters": {
                    "features": [
                        {"type": "box", "length_m": 0.1, "width_m": 0.08, "height_m": 0.04}
                    ]
                },
                "cam": {
                    "process": "indexed_5_axis",
                    "process_parameters": {
                        "holes": [
                            {
                                "a_deg": 30,
                                "c_deg": 45,
                                "x_mm": 0,
                                "y_mm": 0,
                                "depth_mm": 10,
                            }
                        ],
                        "spindle_rpm": 8000,
                        "feed_mm_min": 400,
                        "plunge_mm_min": 100,
                    },
                    "machine": {
                        "name": "bench-5axis-indexed",
                        "axes": 5,
                        "max_travel_mm": {"x": 500, "y": 500, "z": 200},
                        "max_feed_mm_min": 2000,
                        "max_spindle_rpm": 12000,
                        "supports_tool_change": False,
                        "max_a_deg": 120,
                        "max_c_deg": 360,
                    },
                },
            }
        )
        self.assertEqual(result["cam"]["process"], "indexed_5_axis")

    def test_assembly_mates_validate_and_normalize(self):
        components = [
            {
                "name": "base",
                "features": [
                    {"type": "box", "length_m": 0.1, "width_m": 0.08, "height_m": 0.04}
                ],
            },
            {
                "name": "boss",
                "features": [{"type": "cylinder", "radius_m": 0.02, "height_m": 0.03}],
            },
        ]
        coincident = validate_cad_request(
            {
                "template": "assembly-3d",
                "parameters": {
                    "components": components,
                    "mates": [
                        {
                            "type": "coincident",
                            "component": "boss",
                            "target": "base",
                            "target_point_m": [0.0, 0.0, 0.04],
                        }
                    ],
                },
                "cam": GENERAL_CAM,
            }
        )
        mate = coincident["parameters"]["mates"][0]
        self.assertEqual(mate["type"], "coincident")
        self.assertEqual(mate["component"], "boss")
        self.assertEqual(mate["target"], "base")
        self.assertEqual(mate["component_point_m"], [0.0, 0.0, 0.0])
        self.assertEqual(mate["target_point_m"], [0.0, 0.0, 0.04])
        distance = validate_cad_request(
            {
                "template": "assembly-3d",
                "parameters": {
                    "components": components,
                    "mates": [
                        {
                            "type": "distance",
                            "component": "boss",
                            "target": "base",
                            "axis": [0.0, 0.0, 2.0],
                            "offset_m": 0.02,
                        }
                    ],
                },
                "cam": GENERAL_CAM,
            }
        )
        distance_mate = distance["parameters"]["mates"][0]
        self.assertEqual(distance_mate["axis"], [0.0, 0.0, 1.0])
        self.assertEqual(distance_mate["offset_m"], 0.02)

        invalid_mates = [
            ("not-a-list", "1 to 24|list"),
            ([], "1 to 24|range"),
            ([{"type": "coincident", "component": "missing", "target": "base"}], "existing component"),
            ([{"type": "coincident", "component": "boss", "target": "boss"}], "must differ"),
            (
                [{"type": "coincident", "component": "boss", "target": "base", "offset_m": 0.01}],
                "must not set axis",
            ),
            ([{"type": "distance", "component": "boss", "target": "base"}], "require axis and offset_m"),
            (
                [{"type": "distance", "component": "boss", "target": "base", "axis": [0, 0, 0], "offset_m": 0.01}],
                "non-zero",
            ),
            (
                [
                    {"type": "coincident", "component": "base", "target": "boss"},
                    {"type": "coincident", "component": "boss", "target": "base"},
                ],
                "dependency cycle",
            ),
        ]
        for mates, expected in invalid_mates:
            with self.subTest(mates=mates):
                with self.assertRaisesRegex(ValueError, expected):
                    validate_cad_request(
                        {
                            "template": "assembly-3d",
                            "parameters": {"components": components, "mates": mates},
                            "cam": GENERAL_CAM,
                        }
                    )

    def test_rejects_invalid_drawing_config(self):
        base = {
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
        invalid = [
            (None, "drawing must be a JSON object"),
            ("bad", "drawing must be a JSON object"),
            ([], "drawing must be a JSON object"),
            ({"extra": "x"}, "unexpected drawing"),
            ({"title": ""}, "must not be empty"),
            ({"title": "   "}, "leading or trailing"),
            ({"title": " PADDED "}, "leading or trailing"),
            ({"title": "x" * 81}, "at most 80"),
            ({"title": "BAD\nTITLE"}, "printable ASCII"),
            ({"title": "TITLE \u00b0"}, "printable ASCII"),
            ({"title": 5}, "must be a string"),
            ({"drawing_number": ""}, "must not be empty"),
            ({"drawing_number": "../escape"}, "unsupported characters"),
            ({"drawing_number": "AF..001"}, "unsupported characters"),
            ({"drawing_number": "AF\u201301"}, "printable ASCII"),
            ({"revision": "A.B"}, "unsupported characters"),
            ({"drawing_number": "A" * 33}, "at most 32"),
            ({"drawing_number": 5}, "must be a string"),
            ({"revision": "A B"}, "unsupported characters"),
            ({"revision": "TOOLONGREV"}, "at most 8"),
            ({"material": ""}, "must not be empty"),
            ({"material": "AL\n6061"}, "printable ASCII"),
            ({"material": "M" * 41}, "at most 40"),
            ({"project": ""}, "must not be empty"),
            ({"project": "P" * 41}, "at most 40"),
            ({"project": "BAD\nPROJECT"}, "printable ASCII"),
            ({"approved_by": ""}, "must not be empty"),
            ({"approved_by": " PADDED "}, "leading or trailing"),
            ({"approved_by": "A" * 41}, "at most 40"),
            ({"notes": ""}, "must not be empty"),
            ({"notes": "N" * 81}, "at most 80"),
            ({"notes": "TWO\nLINES"}, "printable ASCII"),
            ({"project": 5}, "must be a string"),
            ({"sheet_size": "A5"}, "must be A0, A1, A2, A3, or A4"),
            ({"sheet_size": "a3"}, "must be A0, A1, A2, A3, or A4"),
            ({"sheet_size": " A3"}, "must be A0, A1, A2, A3, or A4"),
            ({"sheet_size": 3}, "must be a string"),
        ]
        for drawing, expected in invalid:
            with self.subTest(drawing=drawing):
                with self.assertRaisesRegex(ValueError, expected):
                    validate_cad_request({**base, "drawing": drawing})

    def test_rejects_malformed_or_unsafe_requests(self):
        bracket = {
            "length_m": 0.12,
            "width_m": 0.08,
            "thickness_m": 0.006,
            "hole_diameter_m": 0.008,
            "hole_inset_m": 0.012,
            "corner_radius_m": 0.004,
        }
        flange = {
            "outer_diameter_m": 0.12,
            "thickness_m": 0.008,
            "bore_diameter_m": 0.04,
            "bolt_circle_diameter_m": 0.09,
            "bolt_hole_diameter_m": 0.008,
            "bolt_hole_count": 6,
        }
        invalid = [
            ("not-an-object", "object"),
            ({"template": "wedge-2d"}, "missing"),
            ({"parameters": {"theta_deg": 10}}, "missing"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "extra": 1}, "unexpected"),
            ({"template": "unknown", "parameters": {}}, "unknown"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "schema": "bad"}, "schema"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "units": "mm"}, "units"),
            ({"template": "wedge-2d", "parameters": "bad"}, "object"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 0}}, "range"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 25}}, "range"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": -1}}, "range"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10, "extra": 1}}, "fields"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": True}}, "finite"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": float("nan")}}, "finite"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": float("inf")}}, "finite"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "length_m": 0.01}}, "range"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "width_m": 2.01}}, "range"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "thickness_m": 0.001}}, "range"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "thickness_m": 0.201}}, "range"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "corner_radius_m": 0.03}}, "range"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "hole_diameter_m": 0.0005}}, "range"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "hole_diameter_m": 0.03}}, "range"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "hole_inset_m": 0.005}}, "derived"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "hole_inset_m": 0.039}}, "derived"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "hole_inset_m": True}}, "finite"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "extra": 1}}, "fields"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "length_m": float("nan")}}, "finite"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "cam": None}, "cam"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "cam": "bad"}, "cam"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "cam": {"unknown": 1}}, "unexpected CAM"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "cam": {"stock_thickness_mm": 0.5}}, "stock_thickness_mm"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "cam": {"stock_thickness_mm": 251}}, "stock_thickness_mm"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "cam": {"tool_diameter_mm": 0.4}}, "tool_diameter_mm"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "cam": {"tool_diameter_mm": 21}}, "tool_diameter_mm"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "cam": {"feed_mm_min": 9}}, "feed_mm_min"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "cam": {"plunge_mm_min": 4}}, "plunge_mm_min"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "cam": {"spindle_rpm": 999}}, "spindle_rpm"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "cam": {"spindle_rpm": 12000.5}}, "whole"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "cam": {"spindle_rpm": True}}, "finite"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "cam": {"spindle_rpm": float("nan")}}, "finite"),
            ({"template": "mounting-bracket-3d", "parameters": bracket, "cam": {"stock_thickness_mm": 10.0}}, "must match"),
            ({"template": "flange-3d", "parameters": {**flange, "outer_diameter_m": 0.01}}, "range"),
            ({"template": "flange-3d", "parameters": {**flange, "thickness_m": 0.001}}, "range"),
            ({"template": "flange-3d", "parameters": {**flange, "bolt_hole_count": 2}}, "range"),
            ({"template": "flange-3d", "parameters": {**flange, "bolt_hole_count": 13}}, "range"),
            ({"template": "flange-3d", "parameters": {**flange, "bolt_hole_count": 6.5}}, "whole"),
            ({"template": "flange-3d", "parameters": {**flange, "bolt_hole_count": True}}, "whole|finite"),
            ({"template": "flange-3d", "parameters": {**flange, "bore_diameter_m": 0.09}}, "bore < bolt circle"),
            ({"template": "flange-3d", "parameters": {**flange, "bolt_circle_diameter_m": 0.12}}, "bore < bolt circle"),
            ({"template": "flange-3d", "parameters": {**flange, "bore_diameter_m": 0.087}}, "between bore and bolt holes"),
            ({"template": "flange-3d", "parameters": {**flange, "bolt_hole_diameter_m": 0.045}}, "edge margin"),
            ({"template": "flange-3d", "parameters": {**flange, "bolt_hole_count": 12, "bolt_hole_diameter_m": 0.025}}, "between adjacent holes"),
            ({"template": "flange-3d", "parameters": flange, "cam": {"stock_thickness_mm": 10.0}}, "must match"),
            ({"template": "general-3d", "parameters": {"features": []}}, "range|1 to"),
            ({"template": "general-3d", "parameters": {"features": [{"type": "fillet", "radius_m": 0.001}]}}, "base primitive"),
            ({"template": "general-3d", "parameters": {"features": [{"type": "box", "length_m": 0.1, "width_m": 0.1, "height_m": 0.1, "extra": 1}]}}, "unexpected"),
            ({"template": "general-3d", "parameters": {"features": [{"type": "box", "length_m": float("nan"), "width_m": 0.1, "height_m": 0.1}]}}, "finite"),
            ({"template": "general-3d", "parameters": {"features": [{"type": "unknown", "radius_m": 0.1}]}}, "unknown feature"),
            ({"template": "step-import-3d", "parameters": {"step_base64": "not base64"}}, "base64"),
            ({"template": "step-import-3d", "parameters": {"step_base64": "QQ=="}}, "ISO-10303-21"),
            ({"template": "step-import-3d", "parameters": {"step_base64": "QQ==", "name": "../bad"}}, "name"),
            ({"template": "step-import-3d", "parameters": {"step_base64": "QQ==", "extra": 1}}, "fields"),
            ({"template": "assembly-3d", "parameters": {"components": [{"name": "only", "features": [{"type": "box", "length_m": 0.1, "width_m": 0.1, "height_m": 0.1}]}]}}, "range|2 to"),
            ({"template": "assembly-3d", "parameters": {"components": [{"name": "A", "features": [{"type": "box", "length_m": 0.1, "width_m": 0.1, "height_m": 0.1}]}, {"name": "a", "features": [{"type": "box", "length_m": 0.1, "width_m": 0.1, "height_m": 0.1}]}]}}, "unique"),
            ({"template": "assembly-3d", "parameters": {"components": [{"name": "../bad", "features": [{"type": "box", "length_m": 0.1, "width_m": 0.1, "height_m": 0.1}]}, {"name": "b", "features": [{"type": "box", "length_m": 0.1, "width_m": 0.1, "height_m": 0.1}]}]}}, "name"),
            ({"template": "assembly-3d", "parameters": {"name": "../bad", "components": [{"name": "a", "features": [{"type": "box", "length_m": 0.1, "width_m": 0.1, "height_m": 0.1}]}, {"name": "b", "features": [{"type": "box", "length_m": 0.1, "width_m": 0.1, "height_m": 0.1}]}]}}, "name"),
            ({"template": "general-3d", "parameters": {"features": [{"type": "box", "length_m": 0.1, "width_m": 0.1, "height_m": 0.1}]}}, "requires explicit cam"),
            ({"template": "step-import-3d", "parameters": {"step_base64": "QQ=="}}, "requires explicit cam"),
            ({"template": "assembly-3d", "parameters": {"components": [{"name": "a", "features": [{"type": "box", "length_m": 0.1, "width_m": 0.1, "height_m": 0.1}]}, {"name": "b", "features": [{"type": "box", "length_m": 0.1, "width_m": 0.1, "height_m": 0.1}]}]}}, "requires explicit cam"),
        ]
        for request, expected in invalid:
            candidate = request
            if (
                isinstance(request, dict)
                and request.get("template") in {"general-3d", "step-import-3d", "assembly-3d"}
                and "cam" not in request
                and expected != "requires explicit cam"
            ):
                candidate = {**request, "cam": GENERAL_CAM}
            with self.subTest(request=request):
                with self.assertRaisesRegex(ValueError, expected):
                    validate_cad_request(candidate)

    def test_advanced_cam_process_parameters_and_machine_cross_checks_match_client(self):
        machine = {
            "name": "parity-5axis",
            "axes": 5,
            "max_travel_mm": {"x": 500.0, "y": 500.0, "z": 200.0},
            "max_feed_mm_min": 2000.0,
            "max_spindle_rpm": 12000.0,
            "supports_tool_change": False,
            "max_a_deg": 30.0,
            "max_c_deg": 90.0,
        }
        surface = {
            "surface": {
                "x_mm": [0.0, 10.0],
                "y_mm": [0.0, 10.0],
                "z_mm": [[0.0, 1.0], [0.0, 1.0]],
            },
            "tool_diameter_mm": 2.0,
            "stepover_mm": 1.0,
            "spindle_rpm": 8000.0,
            "feed_mm_min": 500.0,
            "safe_z_mm": 10.0,
        }
        turning = {
            "profile": [
                {"z_mm": 0.0, "diameter_mm": 20.0},
                {"z_mm": -10.0, "diameter_mm": 20.0},
            ],
            "stock_diameter_mm": 30.0,
            "feed_mm_per_rev": 0.2,
            "spindle_rpm": 2000.0,
            "depth_of_cut_mm": 5.0,
        }
        indexed4 = {
            "holes": [
                {"angle_deg": 0.0, "x_mm": 0.0, "y_mm": 0.0, "depth_mm": 5.0}
            ],
            "spindle_rpm": 3000.0,
            "feed_mm_min": 400.0,
            "plunge_mm_min": 100.0,
        }
        indexed5 = {
            "holes": [
                {
                    "a_deg": 30.0,
                    "c_deg": 90.0,
                    "x_mm": 0.0,
                    "y_mm": 0.0,
                    "depth_mm": 5.0,
                }
            ],
            "spindle_rpm": 3000.0,
            "feed_mm_min": 400.0,
            "plunge_mm_min": 100.0,
        }
        contour5 = {
            "path": [
                {"x_mm": 0.0, "y_mm": 0.0, "z_mm": 0.0, "a_deg": 0.0, "c_deg": 0.0},
                {"x_mm": 10.0, "y_mm": 0.0, "z_mm": 1.0, "a_deg": 15.0, "c_deg": 45.0},
            ],
            "tool_diameter_mm": 6.0,
            "spindle_rpm": 8000.0,
            "feed_mm_min": 500.0,
            "safe_z_mm": 20.0,
        }

        def request(process, parameters, profile):
            return {
                "template": "general-3d",
                "parameters": {
                    "features": [
                        {
                            "type": "box",
                            "length_m": 0.04,
                            "width_m": 0.04,
                            "height_m": 0.01,
                        }
                    ]
                },
                "cam": {
                    "process": process,
                    "process_parameters": parameters,
                    "machine": profile,
                },
            }

        valid = [
            ("turning", turning, {**machine, "axes": 3}, "turning"),
            ("surface_3d", surface, {**machine, "axes": 3}, "surface_3d"),
            (
                "indexed_4_axis",
                indexed4,
                {
                    **machine,
                    "name": "parity-4axis",
                    "axes": 4,
                    "max_c_deg": None,
                },
                "indexed_4_axis",
            ),
            (
                "indexed_5_axis",
                indexed5,
                {**machine, "axes": 5.0},
                "indexed_5_axis",
            ),
            (
                "contour_5_axis",
                contour5,
                {**machine, "axes": 5},
                "contour_5_axis",
            ),
        ]
        for process, parameters, profile, expected in valid:
            with self.subTest(valid=process):
                result = validate_cad_request(request(process, parameters, profile))
                self.assertEqual(result["cam"]["process"], expected)

        invalid = [
            ("turning", {**turning, "extra": 1}, machine, "unexpected"),
            (
                "turning",
                {
                    **turning,
                    "profile": [
                        {"z_mm": 0.0, "diameter_mm": 20.0},
                        {"z_mm": 0.0, "diameter_mm": 20.0},
                    ],
                },
                machine,
                "monotonic",
            ),
            (
                "turning",
                {**turning, "stock_diameter_mm": 19.0},
                machine,
                "cover",
            ),
            (
                "surface_3d",
                {
                    **surface,
                    "surface": {
                        "x_mm": [0.0, 10.0],
                        "y_mm": [0.0, 10.0],
                        "z_mm": [[0.0, 1.0]],
                    },
                },
                machine,
                "one row per y",
            ),
            (
                "surface_3d",
                {**surface, "stepover_mm": 3.0},
                machine,
                "stepover",
            ),
            (
                "surface_3d",
                {**surface, "safe_z_mm": 0.5},
                machine,
                "safe_z",
            ),
            (
                "indexed_4_axis",
                {**indexed4, "holes": []},
                machine,
                "holes",
            ),
            (
                "indexed_4_axis",
                {
                    **indexed4,
                    "holes": [{**indexed4["holes"][0], "extra": 1}],
                },
                machine,
                "unexpected",
            ),
            (
                "indexed_5_axis",
                {
                    **indexed5,
                    "holes": [{**indexed5["holes"][0], "c_deg": 361.0}],
                },
                machine,
                "c_deg",
            ),
            (
                "indexed_5_axis",
                indexed5,
                {**machine, "axes": 4},
                "exactly 5 axes",
            ),
            (
                "indexed_5_axis",
                indexed5,
                {**machine, "max_c_deg": None},
                "max_c_deg",
            ),
            (
                "indexed_4_axis",
                indexed4,
                {**machine, "max_a_deg": None, "max_c_deg": None},
                "max_a_deg",
            ),
            (
                "indexed_4_axis",
                {
                    **indexed4,
                    "holes": [{**indexed4["holes"][0], "angle_deg": 60.0}],
                },
                {**machine, "name": "parity-4axis", "axes": 4},
                "max_a_deg",
            ),
            (
                "indexed_5_axis",
                indexed5,
                {**machine, "max_spindle_rpm": 1000.0},
                "max_spindle_rpm",
            ),
            (
                "surface_3d",
                surface,
                {**machine, "max_feed_mm_min": 100.0},
                "max_feed_mm_min",
            ),
            (
                "contour_5_axis",
                {
                    **contour5,
                    "path": [contour5["path"][0], contour5["path"][0]],
                },
                machine,
                "repeated consecutive poses",
            ),
            (
                "contour_5_axis",
                {**contour5, "safe_z_mm": 0.5},
                machine,
                "safe_z_mm",
            ),
            (
                "contour_5_axis",
                {
                    **contour5,
                    "path": [
                        contour5["path"][0],
                        {**contour5["path"][1], "a_deg": 45.0},
                    ],
                },
                machine,
                "max_a_deg",
            ),
            (
                "contour_5_axis",
                contour5,
                {**machine, "axes": 4},
                "exactly 5 axes",
            ),
            (
                "contour_5_axis",
                contour5,
                {**machine, "max_c_deg": None},
                "max_c_deg",
            ),
        ]
        for process, parameters, profile, expected in invalid:
            with self.subTest(invalid=process, expected=expected):
                with self.assertRaisesRegex(ValueError, expected):
                    validate_cad_request(request(process, parameters, profile))


if __name__ == "__main__":
    unittest.main()
