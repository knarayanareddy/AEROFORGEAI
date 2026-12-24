"""Tests for the feature-tree, STEP-import, and assembly CAD templates."""
from __future__ import annotations

import base64
import json
import math
from pathlib import Path
import tempfile
import unittest

from aeroforge_integration.cad_adapter import _export_step, build_cad
from aeroforge_integration.cad_contract import validate_cad_request
from aeroforge_integration.drawing_adapter import generate_drawings
from aeroforge_integration.cad_templates import _require_cadquery
from aeroforge_integration.general_cad import normalize_general_parameters

_DEFAULT_CAM = {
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
        "name": "general-cad-test-3axis",
        "axes": 3,
        "max_travel_mm": {"x": 500.0, "y": 500.0, "z": 200.0},
        "max_feed_mm_min": 2000.0,
        "max_spindle_rpm": 12000.0,
        "supports_tool_change": False,
    },
}

_validate_cad_request = validate_cad_request
_build_cad = build_cad


def _with_default_cam(request: dict) -> dict:
    if (
        isinstance(request, dict)
        and request.get("template") in {"general-3d", "step-import-3d", "assembly-3d"}
        and "cam" not in request
    ):
        return {**request, "cam": _DEFAULT_CAM}
    return request


def validate_cad_request(request):
    return _validate_cad_request(_with_default_cam(request))


def build_cad(request, outdir):
    return _build_cad(_with_default_cam(request), outdir)


def general_request(features: list[dict]) -> dict:
    return {"template": "general-3d", "parameters": {"features": features}}


def box_feature() -> dict:
    return {"type": "box", "length_m": 0.10, "width_m": 0.08, "height_m": 0.04}



class GeneralCadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_feature_tree_builds_solid_with_booleans_modifiers_and_transform(self):
        features = [
            box_feature(),
            {
                "type": "boolean",
                "operation": "union",
                "tool": {
                    "type": "cylinder",
                    "radius_m": 0.02,
                    "height_m": 0.06,
                    "translate_m": [0.05, 0.0, 0.0],
                },
            },
            {
                "type": "boolean",
                "operation": "cut",
                "tool": {"type": "cylinder", "radius_m": 0.01, "height_m": 0.08},
            },
            {"type": "fillet", "radius_m": 0.002},
            {"type": "translate", "vector_m": [0.10, 0.0, 0.0]},
        ]
        outdir = self.tmp / "general"
        metadata = build_cad(general_request(features), outdir)

        self.assertEqual(metadata["schema"], "aeroforge.geometry.v2")
        self.assertEqual(metadata["template"], "general-3d")
        self.assertEqual(metadata["provenance"], "CADQUERY_GENERATED")
        self.assertEqual(metadata["dimension"], 3)
        self.assertEqual(metadata["solid_count"], 1)
        self.assertGreater(metadata["expected_volume_m3"], 0.0)
        self.assertEqual(set(metadata["tags"]), {"body"})
        self.assertGreater(len(metadata["tags"]["body"]), 0)
        self.assertGreater(metadata["expected_bounds_m"]["x"][0], 0.0)
        self.assertEqual(set(metadata["exports"]), {"step", "stl"})
        for name in ("model.step", "model.stl", "geometry-qa.json", "faces.json"):
            path = outdir / name
            self.assertTrue(path.is_file(), name)
            self.assertGreater(path.stat().st_size, 0, name)
        qa = json.loads((outdir / "geometry-qa.json").read_text(encoding="utf-8"))
        self.assertTrue(qa["passed"])
        self.assertTrue(all(qa["checks"].values()))
        self.assertEqual(qa["actual"]["solid_count"], 1)
        self.assertEqual(qa["tag_match"]["missing"], [])
        self.assertEqual(qa["tag_match"]["unexpected"], [])

    def test_all_primitive_extrude_and_transform_feature_forms_validate_and_build(self):
        cases = (
            [{"type": "cone", "bottom_radius_m": 0.03, "top_radius_m": 0.0, "height_m": 0.04}],
            [{"type": "sphere", "radius_m": 0.03}, {"type": "rotate", "angles_deg": [0, 0, 45]}],
            [
                {"type": "extrude", "shape": "rectangle", "width_m": 0.08, "depth_m": 0.05, "height_m": 0.02},
                {"type": "chamfer", "distance_m": 0.002},
            ],
            [{"type": "extrude", "shape": "circle", "radius_m": 0.025, "height_m": 0.03}],
            [
                {
                    "type": "extrude",
                    "shape": "polygon",
                    "points_m": [[0, 0], [0.06, 0], [0.03, 0.05]],
                    "height_m": 0.02,
                }
            ],
            [
                {"type": "cylinder", "radius_m": 0.03, "height_m": 0.02},
                {"type": "box", "length_m": 0.02, "width_m": 0.02, "height_m": 0.04},
            ],
            [
                {"type": "box", "length_m": 0.1, "width_m": 0.1, "height_m": 0.02},
                {
                    "type": "boolean",
                    "operation": "intersect",
                    "tool": {"type": "cylinder", "radius_m": 0.03, "height_m": 0.04},
                },
            ],
        )
        for index, features in enumerate(cases):
            with self.subTest(index=index):
                outdir = self.tmp / f"case-{index}"
                metadata = build_cad(general_request(features), outdir)
                self.assertTrue(metadata["qa"]["passed"])
                self.assertGreater(metadata["expected_volume_m3"], 0.0)
                self.assertGreaterEqual(metadata["solid_count"], 1)

    def test_revolve_sweep_loft_and_shell_build_with_step_qa(self):
        cases = (
            (
                "revolve-ring",
                [
                    {
                        "type": "revolve",
                        "points_m": [[0.02, 0.0], [0.04, 0.0], [0.04, 0.05], [0.02, 0.05]],
                        "angle_deg": 360,
                    }
                ],
                0.000188495559,
            ),
            (
                "revolve-half",
                [
                    {
                        "type": "revolve",
                        "points_m": [[0.02, 0.0], [0.04, 0.0], [0.04, 0.05], [0.02, 0.05]],
                        "angle_deg": 180,
                        "translate_m": [0.01, 0.0, 0.0],
                    }
                ],
                0.000094247780,
            ),
            (
                "sweep-3d-circle",
                [
                    {
                        "type": "sweep",
                        "path_m": [[0.01, 0.02, 0.0], [0.01, 0.10, 0.0], [0.05, 0.10, 0.03]],
                        "profile": {"shape": "circle", "radius_m": 0.008},
                        "transition": "right",
                    }
                ],
                None,
            ),
            (
                "sweep-rectangle",
                [
                    {
                        "type": "sweep",
                        "path_m": [[0.0, 0.0, 0.0], [0.04, 0.0, 0.0], [0.04, 0.04, 0.0]],
                        "profile": {"shape": "rectangle", "width_m": 0.016, "height_m": 0.01},
                        "transition": "right",
                    }
                ],
                None,
            ),
            (
                "sweep-polygon",
                [
                    {
                        "type": "sweep",
                        "path_m": [[0.0, 0.03, 0.0], [0.0, 0.07, 0.0]],
                        "profile": {
                            "shape": "polygon",
                            "points_m": [[-0.005, -0.005], [0.005, -0.005], [0.005, 0.005], [-0.005, 0.005]],
                        },
                        "transition": "transformed",
                    }
                ],
                None,
            ),
            (
                "loft-circle-ruled",
                [
                    {
                        "type": "loft",
                        "sections": [
                            {"shape": "circle", "radius_m": 0.02, "z_m": 0.0},
                            {"shape": "circle", "radius_m": 0.01, "z_m": 0.05},
                        ],
                        "ruled": True,
                    }
                ],
                None,
            ),
            (
                "loft-mixed-polygon",
                [
                    {
                        "type": "loft",
                        "sections": [
                            {
                                "shape": "polygon",
                                "points_m": [[-0.02, -0.01], [0.02, -0.01], [0.02, 0.01], [-0.02, 0.01]],
                                "z_m": 0.04,
                            },
                            {"shape": "rectangle", "width_m": 0.03, "height_m": 0.02, "z_m": 0.0},
                        ],
                    }
                ],
                None,
            ),
            (
                "shell-open-top",
                [
                    box_feature(),
                    {"type": "shell", "thickness_m": 0.003},
                ],
                0.00032 - 0.094 * 0.074 * 0.037,
            ),
            (
                "shell-closed",
                [
                    box_feature(),
                    {"type": "shell", "thickness_m": 0.003, "open_face": "none"},
                ],
                0.00032 - 0.094 * 0.074 * 0.034,
            ),
        )
        for name, features, expected_volume in cases:
            with self.subTest(name=name):
                outdir = self.tmp / name
                metadata = build_cad(general_request(features), outdir)
                self.assertTrue(metadata["qa"]["passed"])
                self.assertEqual(metadata["solid_count"], 1)
                self.assertGreater(metadata["expected_volume_m3"], 0.0)
                if expected_volume is not None:
                    self.assertAlmostEqual(
                        metadata["expected_volume_m3"], expected_volume, delta=expected_volume * 1e-4
                    )
                self.assertTrue((outdir / "model.step").is_file())

    def test_mirror_linear_and_circular_pattern_features_build_with_qa(self):
        cases = (
            (
                "mirror-replace-xy",
                [
                    {
                        "type": "box",
                        "length_m": 0.10,
                        "width_m": 0.08,
                        "height_m": 0.02,
                        "translate_m": [0.0, 0.0, 0.05],
                    },
                    {"type": "mirror", "plane": "xy", "keep_original": False},
                ],
                0.00016,
                {"x": [-0.05, 0.05], "y": [-0.04, 0.04], "z": [-0.06, -0.04]},
            ),
            (
                "mirror-keep-xy",
                [
                    {
                        "type": "box",
                        "length_m": 0.10,
                        "width_m": 0.08,
                        "height_m": 0.02,
                        "translate_m": [0.0, 0.0, 0.05],
                    },
                    {"type": "mirror", "plane": "xy"},
                ],
                0.00032,
                {"x": [-0.05, 0.05], "y": [-0.04, 0.04], "z": [-0.06, 0.06]},
            ),
            (
                "linear-pattern",
                [
                    box_feature(),
                    {
                        "type": "linear_pattern",
                        "direction": [2.0, 0.0, 0.0],
                        "spacing_m": 0.05,
                        "count": 3,
                    },
                ],
                0.00064,
                {"x": [-0.05, 0.15], "y": [-0.04, 0.04], "z": [-0.02, 0.02]},
            ),
            (
                "circular-pattern-full",
                [
                    {
                        "type": "box",
                        "length_m": 0.02,
                        "width_m": 0.02,
                        "height_m": 0.02,
                        "translate_m": [0.05, 0.0, 0.0],
                    },
                    {"type": "circular_pattern", "axis": "z", "count": 4},
                ],
                0.000032,
                {"x": [-0.06, 0.06], "y": [-0.06, 0.06], "z": [-0.01, 0.01]},
            ),
            (
                "circular-pattern-partial",
                [
                    {
                        "type": "box",
                        "length_m": 0.02,
                        "width_m": 0.02,
                        "height_m": 0.02,
                        "translate_m": [0.05, 0.0, 0.0],
                    },
                    {
                        "type": "circular_pattern",
                        "axis": "z",
                        "count": 3,
                        "angle_deg": 90,
                    },
                ],
                0.000024,
                {"x": [-0.01, 0.06], "y": [-0.01, 0.06], "z": [-0.01, 0.01]},
            ),
        )
        for name, features, expected_volume, expected_bounds in cases:
            with self.subTest(name=name):
                outdir = self.tmp / name
                metadata = build_cad(general_request(features), outdir)
                self.assertTrue(metadata["qa"]["passed"])
                self.assertAlmostEqual(
                    metadata["expected_volume_m3"], expected_volume, delta=expected_volume * 1e-4
                )
                self.assertEqual(metadata["expected_bounds_m"], expected_bounds)
                self.assertGreaterEqual(metadata["solid_count"], 1)
                self.assertTrue((outdir / "model.step").is_file())

    def test_through_hole_cuts_entire_solid_from_center_position(self):
        box_volume = 0.10 * 0.08 * 0.04
        request = general_request(
            [
                box_feature(),
                {
                    "type": "hole",
                    "diameter_m": 0.02,
                    "position_m": [0.0, 0.0, 0.0],
                    "through": True,
                },
            ]
        )
        outdir = self.tmp / "through-hole-centered"
        metadata = build_cad(request, outdir)
        expected_volume = box_volume - math.pi * 0.01 * 0.01 * 0.04
        self.assertAlmostEqual(
            metadata["expected_volume_m3"], expected_volume, delta=expected_volume * 1e-4
        )
        self.assertTrue(metadata["qa"]["passed"])
        self.assertTrue((outdir / "model.step").is_file())

    def test_new_feature_validation_and_non_intersecting_cut_fail_closed(self):
        box = box_feature()
        invalid = (
            general_request([{"type": "mirror", "plane": "xy"}]),
            general_request([box, {"type": "mirror", "plane": "xy2"}]),
            general_request([box, {"type": "mirror", "plane": "xy", "keep_original": "yes"}]),
            general_request([box, {"type": "mirror", "plane": "xy", "extra": 1}]),
            general_request(
                [
                    box,
                    {
                        "type": "linear_pattern",
                        "direction": [0.0, 0.0, 0.0],
                        "spacing_m": 0.05,
                        "count": 2,
                    },
                ]
            ),
            general_request(
                [
                    box,
                    {
                        "type": "linear_pattern",
                        "direction": [1.0, 0.0, 0.0],
                        "spacing_m": 0.0,
                        "count": 2,
                    },
                ]
            ),
            general_request(
                [
                    box,
                    {
                        "type": "linear_pattern",
                        "direction": [1.0, 0.0, 0.0],
                        "spacing_m": 0.05,
                        "count": 1,
                    },
                ]
            ),
            general_request(
                [
                    box,
                    {
                        "type": "linear_pattern",
                        "direction": [1.0, 0.0, 0.0],
                        "spacing_m": 0.05,
                        "count": 25,
                    },
                ]
            ),
            general_request(
                [
                    box,
                    {
                        "type": "linear_pattern",
                        "direction": [1.0, 0.0, 0.0],
                        "spacing_m": 0.05,
                        "count": 2.5,
                    },
                ]
            ),
            general_request(
                [
                    box,
                    {
                        "type": "linear_pattern",
                        "direction": [1.0, 0.0, 0.0],
                        "spacing_m": 0.05,
                        "count": True,
                    },
                ]
            ),
            general_request([box, {"type": "circular_pattern", "axis": "w", "count": 4}]),
            general_request([box, {"type": "circular_pattern", "axis": "z", "count": 1}]),
            general_request([box, {"type": "circular_pattern", "axis": "z", "count": 25}]),
            general_request([box, {"type": "circular_pattern", "axis": "z", "count": 2.5}]),
            general_request(
                [box, {"type": "circular_pattern", "axis": "z", "count": 4, "angle_deg": 0}]
            ),
            general_request(
                [box, {"type": "circular_pattern", "axis": "z", "count": 4, "angle_deg": 361}]
            ),
            general_request(
                [
                    {
                        "type": "extrude",
                        "shape": "polygon",
                        "points_m": [[0, 0], [0.04, 0], [0.04, 0], [0, 0.04]],
                        "height_m": 0.02,
                    }
                ]
            ),
            general_request(
                [
                    {
                        "type": "extrude",
                        "shape": "polygon",
                        "points_m": [[0, 0], [0.04, 0], [0.04, 0.04], [0.02, 0], [0, 0.04]],
                        "height_m": 0.02,
                    }
                ]
            ),
        )
        for index, request in enumerate(invalid):
            with self.subTest(index=index):
                with self.assertRaises(ValueError):
                    validate_cad_request(request)
                outdir = self.tmp / f"new-invalid-{index}"
                with self.assertRaises(ValueError):
                    build_cad(request, outdir)
                self.assertFalse(list(outdir.glob("*.step")) if outdir.exists() else [])

        non_intersecting_cut = general_request(
            [
                box,
                {
                    "type": "boolean",
                    "operation": "cut",
                    "tool": {
                        "type": "box",
                        "length_m": 0.02,
                        "width_m": 0.02,
                        "height_m": 0.02,
                        "translate_m": [0.2, 0.0, 0.0],
                    },
                },
            ]
        )
        validate_cad_request(non_intersecting_cut)
        with self.assertRaisesRegex(ValueError, "does not intersect"):
            build_cad(non_intersecting_cut, self.tmp / "no-op-cut")

    def test_torus_and_hole_features_build_with_step_qa(self):
        box_volume = 0.10 * 0.08 * 0.04
        torus_volume = 2.0 * math.pi * math.pi * 0.03 * 0.01 * 0.01
        cases = (
            (
                "torus",
                [{"type": "torus", "major_radius_m": 0.03, "minor_radius_m": 0.01}],
                torus_volume,
                {"x": [-0.04, 0.04], "y": [-0.04, 0.04], "z": [-0.01, 0.01]},
            ),
            (
                "torus-translated",
                [
                    {
                        "type": "torus",
                        "major_radius_m": 0.03,
                        "minor_radius_m": 0.01,
                        "translate_m": [0.10, 0.0, 0.0],
                    }
                ],
                torus_volume,
                {"x": [0.06, 0.14], "y": [-0.04, 0.04], "z": [-0.01, 0.01]},
            ),
            (
                "blind-hole-z",
                [
                    box_feature(),
                    {
                        "type": "hole",
                        "diameter_m": 0.02,
                        "position_m": [0.0, 0.0, 0.02],
                        "depth_m": 0.01,
                    },
                ],
                box_volume - math.pi * 0.01 * 0.01 * 0.01,
                None,
            ),
            (
                "through-hole-z",
                [
                    box_feature(),
                    {
                        "type": "hole",
                        "diameter_m": 0.02,
                        "position_m": [0.0, 0.0, 0.02],
                        "through": True,
                    },
                ],
                box_volume - math.pi * 0.01 * 0.01 * 0.04,
                None,
            ),
            (
                "through-hole-x",
                [
                    box_feature(),
                    {
                        "type": "hole",
                        "diameter_m": 0.02,
                        "position_m": [-0.05, 0.0, 0.0],
                        "axis": "x",
                        "direction": "positive",
                        "through": True,
                    },
                ],
                box_volume - math.pi * 0.01 * 0.01 * 0.10,
                None,
            ),
        )
        for name, features, expected_volume, expected_bounds in cases:
            with self.subTest(name=name):
                outdir = self.tmp / name
                metadata = build_cad(general_request(features), outdir)
                self.assertTrue(metadata["qa"]["passed"])
                self.assertAlmostEqual(
                    metadata["expected_volume_m3"],
                    expected_volume,
                    delta=max(expected_volume * 1e-4, 1e-10),
                )
                if expected_bounds is not None:
                    for axis in ("x", "y", "z"):
                        for actual, expected in zip(
                            metadata["expected_bounds_m"][axis], expected_bounds[axis]
                        ):
                            self.assertAlmostEqual(actual, expected, delta=2e-7)
                self.assertEqual(metadata["solid_count"], 1)
                qa = json.loads((outdir / "geometry-qa.json").read_text(encoding="utf-8"))
                self.assertTrue(qa["passed"])
                self.assertTrue((outdir / "model.step").is_file())

    def test_torus_and_hole_invalid_payloads_fail_closed(self):
        box = box_feature()
        invalid = (
            general_request([{"type": "torus", "major_radius_m": 0.02, "minor_radius_m": 0.02}]),
            general_request([{"type": "torus", "major_radius_m": 0.01, "minor_radius_m": 0.02}]),
            general_request([{"type": "torus", "major_radius_m": 0.02, "minor_radius_m": 0.0}]),
            general_request([{"type": "torus", "major_radius_m": 11.0, "minor_radius_m": 0.01}]),
            general_request(
                [{"type": "torus", "major_radius_m": 0.02, "minor_radius_m": 0.01, "extra": 1}]
            ),
            general_request(
                [
                    box,
                    {
                        "type": "hole",
                        "diameter_m": 0.02,
                        "position_m": [0.0, 0.0, 0.02],
                        "through": True,
                        "depth_m": 0.01,
                    },
                ]
            ),
            general_request(
                [box, {"type": "hole", "diameter_m": 0.02, "position_m": [0.0, 0.0, 0.02]}]
            ),
            general_request(
                [
                    box,
                    {
                        "type": "hole",
                        "diameter_m": 0.0,
                        "position_m": [0.0, 0.0, 0.02],
                        "depth_m": 0.01,
                    },
                ]
            ),
            general_request(
                [
                    box,
                    {
                        "type": "hole",
                        "diameter_m": 0.02,
                        "position_m": [0.0, 0.0, 0.02, 0.0],
                        "depth_m": 0.01,
                    },
                ]
            ),
            general_request(
                [
                    box,
                    {
                        "type": "hole",
                        "diameter_m": 0.02,
                        "position_m": [0.0, 0.0, 0.02],
                        "axis": "w",
                        "depth_m": 0.01,
                    },
                ]
            ),
            general_request(
                [
                    box,
                    {
                        "type": "hole",
                        "diameter_m": 0.02,
                        "position_m": [0.0, 0.0, 0.02],
                        "direction": "up",
                        "depth_m": 0.01,
                    },
                ]
            ),
            general_request(
                [
                    box,
                    {
                        "type": "hole",
                        "diameter_m": 0.02,
                        "position_m": [0.0, 0.0, 0.02],
                        "through": "yes",
                        "depth_m": 0.01,
                    },
                ]
            ),
            general_request(
                [
                    box,
                    {
                        "type": "hole",
                        "diameter_m": 0.02,
                        "position_m": [0.0, 0.0, 0.02],
                        "depth_m": 0.01,
                        "extra": 1,
                    },
                ]
            ),
        )
        for index, request in enumerate(invalid):
            with self.subTest(index=index):
                with self.assertRaises(ValueError):
                    validate_cad_request(request)
                outdir = self.tmp / f"hole-torus-invalid-{index}"
                with self.assertRaises(ValueError):
                    build_cad(request, outdir)
                self.assertFalse(list(outdir.glob("*.step")) if outdir.exists() else [])

        non_intersecting_hole = general_request(
            [
                box,
                {
                    "type": "hole",
                    "diameter_m": 0.01,
                    "position_m": [0.20, 0.0, 0.0],
                    "depth_m": 0.01,
                },
            ]
        )
        validate_cad_request(non_intersecting_hole)
        with self.assertRaisesRegex(ValueError, "hole does not intersect"):
            build_cad(non_intersecting_hole, self.tmp / "non-intersecting-hole")
        self.assertFalse((self.tmp / "non-intersecting-hole" / "model.step").exists())

    def test_step_import_normalises_millimetre_and_metre_declarations(self):
        cq = _require_cadquery()
        from OCP.IFSelect import IFSelect_RetDone
        from OCP.Interface import Interface_Static
        from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

        def write_step(path: Path, dimensions: tuple[float, float, float], unit: str) -> Path:
            shape = cq.Workplane("XY").box(*dimensions).val()
            writer = STEPControl_Writer()
            previous = Interface_Static.CVal_s("write.step.unit") or "MM"
            self.assertTrue(Interface_Static.SetCVal_s("write.step.unit", unit))
            try:
                self.assertEqual(writer.Transfer(shape.wrapped, STEPControl_AsIs), IFSelect_RetDone)
                self.assertEqual(writer.Write(str(path)), IFSelect_RetDone)
            finally:
                if previous.upper() != unit:
                    Interface_Static.SetCVal_s("write.step.unit", previous)
            return path

        cases = (
            ("millimetre", write_step(self.tmp / "mm-part.step", (40.0, 24.0, 8.0), "MM"), ".MILLI."),
            ("metre", write_step(self.tmp / "m-part.step", (0.04, 0.024, 0.008), "M"), ".METRE."),
        )
        for label, source, declared_unit in cases:
            with self.subTest(label=label):
                self.assertIn(declared_unit, source.read_text(encoding="latin-1"))
                encoded = base64.b64encode(source.read_bytes()).decode("ascii")
                outdir = self.tmp / f"import-{label}"
                metadata = build_cad(
                    {
                        "template": "step-import-3d",
                        "parameters": {"step_base64": encoded, "name": f"{label}-block"},
                    },
                    outdir,
                )
                bounds = metadata["expected_bounds_m"]
                self.assertAlmostEqual(bounds["x"][0], -0.02, places=9)
                self.assertAlmostEqual(bounds["x"][1], 0.02, places=9)
                self.assertAlmostEqual(bounds["y"][0], -0.012, places=9)
                self.assertAlmostEqual(bounds["y"][1], 0.012, places=9)
                self.assertAlmostEqual(bounds["z"][0], -0.004, places=9)
                self.assertAlmostEqual(bounds["z"][1], 0.004, places=9)
                self.assertAlmostEqual(metadata["expected_volume_m3"], 7.68e-6, places=12)
                drawing = generate_drawings(outdir / "imported.step", self.tmp / f"drawing-{label}", sheet_size="A4")
                measurements = {
                    (dim["view"], dim["label"]): dim["measurement_mm"]
                    for dim in drawing["dimensions"]
                }
                self.assertAlmostEqual(measurements[("front", "FRONT WIDTH")], 40.0, places=3)
                self.assertAlmostEqual(measurements[("front", "FRONT HEIGHT")], 8.0, places=3)

    def test_step_import_rejects_surface_only_step(self):
        cq = _require_cadquery()
        source = self.tmp / "surface-only.step"
        _export_step(cq, cq.Face.makePlane(10.0, 10.0), source)
        encoded = base64.b64encode(source.read_bytes()).decode("ascii")
        outdir = self.tmp / "surface-only-import"
        request = {
            "template": "step-import-3d",
            "parameters": {"step_base64": encoded, "name": "surface"},
        }
        validate_cad_request(request)
        with self.assertRaisesRegex(ValueError, "no solids"):
            build_cad(request, outdir)
        self.assertFalse((outdir / "imported.step").exists())
        self.assertFalse((outdir / "faces.json").exists())

    def test_step_import_preserves_multi_solid_compound(self):
        cq = _require_cadquery()
        compound = cq.Compound.makeCompound(
            [
                cq.Workplane("XY").box(0.04, 0.04, 0.02).val(),
                cq.Workplane("XY").box(0.04, 0.04, 0.02).translate((0.1, 0.0, 0.0)).val(),
            ]
        )
        source = self.tmp / "multi.step"
        _export_step(cq, compound, source)
        encoded = base64.b64encode(source.read_bytes()).decode("ascii")
        outdir = self.tmp / "multi-import"
        metadata = build_cad(
            {
                "template": "step-import-3d",
                "parameters": {"step_base64": encoded, "name": "pair"},
            },
            outdir,
        )
        self.assertEqual(metadata["solid_count"], 2)
        self.assertAlmostEqual(metadata["expected_volume_m3"], 0.000064, delta=1e-9)
        self.assertEqual(metadata["expected_bounds_m"]["x"], [-0.02, 0.12])
        self.assertEqual(len(metadata["tags"]["body"]), 12)
        qa = json.loads((outdir / "geometry-qa.json").read_text(encoding="utf-8"))
        self.assertTrue(qa["passed"])
        self.assertTrue(qa["checks"]["solid_count_match"])
        self.assertEqual(qa["actual"]["solid_count"], 2)

    def test_step_import_roundtrip_and_redacted_metadata(self):
        cq = _require_cadquery()
        source = self.tmp / "source.step"
        _export_step(cq, cq.Workplane("XY").box(0.07, 0.05, 0.03).val(), source)
        encoded = base64.b64encode(source.read_bytes()).decode("ascii")
        outdir = self.tmp / "imported"
        metadata = build_cad(
            {
                "template": "step-import-3d",
                "parameters": {"step_base64": encoded, "name": "imported_box"},
            },
            outdir,
        )
        self.assertEqual(metadata["template"], "step-import-3d")
        self.assertEqual(metadata["provenance"], "STEP_IMPORTED")
        self.assertEqual(metadata["solid_count"], 1)
        self.assertEqual(metadata["parameters"]["name"], "imported_box")
        self.assertIn("redacted", metadata["parameters"]["step_base64"])
        self.assertNotIn(encoded, (outdir / "faces.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["step_import"]["name"], "imported_box")
        self.assertEqual(metadata["step_import"]["bytes"], source.stat().st_size)
        self.assertGreater(metadata["expected_volume_m3"], 0.0)
        for name in ("imported.step", "imported.stl", "geometry-qa.json", "faces.json"):
            path = outdir / name
            self.assertTrue(path.is_file(), name)
            self.assertGreater(path.stat().st_size, 0, name)
        qa = json.loads((outdir / "geometry-qa.json").read_text(encoding="utf-8"))
        self.assertTrue(qa["passed"])
        self.assertTrue(all(qa["checks"].values()))
        self.assertEqual(set(metadata["tags"]), {"body"})

    def test_step_import_rejects_bad_payloads_names_and_sizes(self):
        cq = _require_cadquery()
        source = self.tmp / "source.step"
        _export_step(cq, cq.Workplane("XY").box(0.02, 0.02, 0.02).val(), source)
        encoded = base64.b64encode(source.read_bytes()).decode("ascii")
        invalid = (
            {"template": "step-import-3d", "parameters": {"step_base64": "not***base64"}},
            {"template": "step-import-3d", "parameters": {"step_base64": base64.b64encode(b"hello").decode()}},
            {
                "template": "step-import-3d",
                "parameters": {"step_base64": base64.b64encode(b"ISO-10303-21;\nHEADER;\nENDSEC;").decode()},
            },
            {
                "template": "step-import-3d",
                "parameters": {"step_base64": encoded, "name": "../evil"},
            },
            {
                "template": "step-import-3d",
                "parameters": {"step_base64": encoded, "name": "a/b"},
            },
            {
                "template": "step-import-3d",
                "parameters": {"step_base64": encoded, "extra": "x"},
            },
            {
                "template": "step-import-3d",
                "parameters": {"step_base64": base64.b64encode(b"A" * 2_000_001).decode()},
            },
        )
        for request in invalid:
            with self.subTest(request=str(request)[:120]):
                with self.assertRaises(ValueError):
                    validate_cad_request(request)
                outdir = self.tmp / f"bad-{len(list(self.tmp.iterdir()))}"
                with self.assertRaises(ValueError):
                    build_cad(request, outdir)
                self.assertFalse((outdir / "imported.step").exists())

    def test_assembly_builds_two_solid_compound_with_qa(self):
        request = {
            "template": "assembly-3d",
            "parameters": {
                "components": [
                    {
                        "name": "base",
                        "features": [box_feature()],
                    },
                    {
                        "name": "boss",
                        "features": [{"type": "cylinder", "radius_m": 0.02, "height_m": 0.04}],
                        "translation_m": [0.0, 0.0, 0.03],
                        "rotation_deg": [0.0, 0.0, 25.0],
                    },
                ]
            },
        }
        outdir = self.tmp / "assembly"
        metadata = build_cad(request, outdir)
        self.assertEqual(metadata["template"], "assembly-3d")
        self.assertEqual(metadata["provenance"], "CADQUERY_ASSEMBLY_GENERATED")
        self.assertEqual(metadata["solid_count"], 2)
        self.assertEqual(metadata["component_count"], 2)
        self.assertEqual(metadata["assembly"]["name"], "assembly")
        self.assertEqual(metadata["assembly"]["component_count"], 2)
        self.assertEqual(metadata["assembly"]["solid_count"], 2)
        self.assertEqual(metadata["assembly"]["bounds_m"], metadata["expected_bounds_m"])
        faces = json.loads((outdir / "faces.json").read_text(encoding="utf-8"))
        self.assertEqual(faces["assembly"], metadata["assembly"])
        components = {item["name"]: item for item in metadata["assembly"]["components"]}
        self.assertEqual(set(components), {"base", "boss"})
        self.assertEqual(components["base"]["translation_m"], [0.0, 0.0, 0.0])
        self.assertEqual(components["base"]["rotation_deg"], [0.0, 0.0, 0.0])
        self.assertEqual(components["boss"]["translation_m"], [0.0, 0.0, 0.03])
        self.assertEqual(components["boss"]["rotation_deg"], [0.0, 0.0, 25.0])
        self.assertEqual(components["base"]["solid_count"], 1)
        self.assertEqual(components["boss"]["solid_count"], 1)
        self.assertGreater(components["boss"]["bounds_m"]["z"][1], components["base"]["bounds_m"]["z"][1])
        self.assertEqual(set(metadata["tags"]), {"body"})
        self.assertGreater(metadata["expected_volume_m3"], 0.0)
        expected_zbounds = metadata["expected_bounds_m"]["z"]
        self.assertLess(expected_zbounds[0], 0.0)
        self.assertGreaterEqual(expected_zbounds[1], 0.05 - 1e-9)
        for name in ("assembly.step", "assembly.stl", "geometry-qa.json", "faces.json"):
            path = outdir / name
            self.assertTrue(path.is_file(), name)
            self.assertGreater(path.stat().st_size, 0, name)
        qa = json.loads((outdir / "geometry-qa.json").read_text(encoding="utf-8"))
        self.assertTrue(qa["passed"])
        self.assertTrue(all(qa["checks"].values()))
        self.assertTrue(qa["checks"]["solid_count_match"])
        self.assertEqual(qa["actual"]["solid_count"], 2)
        self.assertEqual(qa["tag_match"]["missing"], [])
        self.assertEqual(qa["tag_match"]["unexpected"], [])

    def test_assembly_name_and_placement_metadata_are_recorded(self):
        request = {
            "template": "assembly-3d",
            "parameters": {
                "name": "gear-unit",
                "components": [
                    {
                        "name": "left-plate",
                        "features": [box_feature()],
                        "translation_m": [-0.08, 0.0, 0.0],
                        "rotation_deg": [0.0, 0.0, 10.0],
                    },
                    {
                        "name": "right-plate",
                        "features": [box_feature()],
                        "translation_m": [0.08, 0.0, 0.0],
                    },
                ],
            },
        }
        outdir = self.tmp / "named-assembly"
        metadata = build_cad(request, outdir)
        self.assertEqual(metadata["assembly"]["name"], "gear-unit")
        self.assertEqual(
            [item["name"] for item in metadata["assembly"]["components"]],
            ["left-plate", "right-plate"],
        )
        left, right = metadata["assembly"]["components"]
        self.assertEqual(left["translation_m"], [-0.08, 0.0, 0.0])
        self.assertEqual(left["rotation_deg"], [0.0, 0.0, 10.0])
        self.assertEqual(right["translation_m"], [0.08, 0.0, 0.0])
        self.assertEqual(right["rotation_deg"], [0.0, 0.0, 0.0])
        self.assertLess(left["bounds_m"]["x"][1], right["bounds_m"]["x"][0])
        self.assertEqual(metadata["assembly"]["solid_count"], 2)
        self.assertEqual(metadata["assembly"]["bounds_m"], metadata["expected_bounds_m"])
        self.assertEqual(metadata["assembly"]["bounds_m"]["x"][1], 0.13)
        self.assertLess(metadata["assembly"]["bounds_m"]["x"][0], -0.13)
        faces = json.loads((outdir / "faces.json").read_text(encoding="utf-8"))
        self.assertEqual(faces["assembly"], metadata["assembly"])

    def test_assembly_mates_resolve_coincident_and_distance_placements(self):
        box = box_feature()
        cylinder = {"type": "cylinder", "radius_m": 0.01, "height_m": 0.02}
        coincident_dir = self.tmp / "mated-coincident"
        coincident = build_cad(
            {
                "template": "assembly-3d",
                "parameters": {
                    "name": "mated-coincident",
                    "components": [
                        {
                            "name": "plate",
                            "features": [box],
                            "translation_m": [0.10, 0.0, 0.0],
                            "rotation_deg": [0.0, 0.0, 30.0],
                        },
                        {
                            "name": "boss",
                            "features": [cylinder],
                            "rotation_deg": [0.0, 0.0, 45.0],
                        },
                    ],
                    "mates": [
                        {
                            "type": "coincident",
                            "component": "boss",
                            "target": "plate",
                            "component_point_m": [0.0, 0.0, 0.0],
                            "target_point_m": [0.02, 0.01, 0.02],
                        }
                    ],
                },
            },
            coincident_dir,
        )
        self.assertTrue(coincident["qa"]["passed"])
        self.assertTrue((coincident_dir / "assembly.step").is_file())
        angle = math.radians(30.0)
        expected_boss = [
            0.10 + 0.02 * math.cos(angle) - 0.01 * math.sin(angle),
            0.02 * math.sin(angle) + 0.01 * math.cos(angle),
            0.02,
        ]
        components = {item["name"]: item for item in coincident["assembly"]["components"]}
        for actual, expected in zip(components["boss"]["translation_m"], expected_boss):
            self.assertAlmostEqual(actual, expected, delta=1e-9)
        self.assertEqual(components["boss"]["rotation_deg"], [0.0, 0.0, 45.0])
        self.assertEqual(components["plate"]["translation_m"], [0.10, 0.0, 0.0])
        self.assertEqual(
            components["boss"]["bounds_m"]["z"], [0.01, 0.03]
        )
        self.assertEqual(coincident["assembly"]["mates"][0]["type"], "coincident")
        self.assertEqual(coincident["assembly"]["mates"][0]["component"], "boss")
        self.assertEqual(coincident["assembly"]["mates"][0]["target"], "plate")
        for actual, expected in zip(
            coincident["assembly"]["mates"][0]["resolved_translation_m"], expected_boss
        ):
            self.assertAlmostEqual(actual, expected, delta=1e-9)

        distance_dir = self.tmp / "mated-distance"
        distance = build_cad(
            {
                "template": "assembly-3d",
                "parameters": {
                    "components": [
                        {
                            "name": "plate",
                            "features": [box],
                            "translation_m": [0.05, 0.0, 0.0],
                            "rotation_deg": [0.0, 0.0, 90.0],
                        },
                        {"name": "pin", "features": [cylinder]},
                    ],
                    "mates": [
                        {
                            "type": "distance",
                            "component": "pin",
                            "target": "plate",
                            "target_point_m": [0.01, 0.0, 0.0],
                            "axis": [1.0, 0.0, 0.0],
                            "offset_m": 0.03,
                        }
                    ],
                },
            },
            distance_dir,
        )
        self.assertTrue(distance["qa"]["passed"])
        self.assertTrue((distance_dir / "assembly.step").is_file())
        distance_components = {
            item["name"]: item for item in distance["assembly"]["components"]
        }
        for actual, expected in zip(
            distance_components["pin"]["translation_m"], [0.05, 0.04, 0.0]
        ):
            self.assertAlmostEqual(actual, expected, delta=1e-9)
        self.assertEqual(distance_components["pin"]["rotation_deg"], [0.0, 0.0, 0.0])
        mate_record = distance["assembly"]["mates"][0]
        self.assertEqual(mate_record["type"], "distance")
        self.assertEqual(mate_record["axis"], [1.0, 0.0, 0.0])
        self.assertEqual(mate_record["offset_m"], 0.03)

    def test_assembly_angle_mate_rotates_real_geometry_and_metadata(self):
        box = box_feature()
        target = {
            "name": "plate",
            "features": [box],
            "translation_m": [-0.12, 0.0, 0.0],
        }
        arm_feature = {
            "type": "box",
            "length_m": 0.10,
            "width_m": 0.04,
            "height_m": 0.02,
        }
        axis_cases = {
            "x": {
                "expected_rotation": [90.0, 0.0, 0.0],
                "expected_bounds": {
                    "x": [0.03, 0.13],
                    "y": [-0.01, 0.01],
                    "z": [-0.02, 0.02],
                },
            },
            "y": {
                "expected_rotation": [0.0, 90.0, 0.0],
                "expected_bounds": {
                    "x": [0.07, 0.09],
                    "y": [-0.02, 0.02],
                    "z": [-0.05, 0.05],
                },
            },
            "z": {
                "expected_rotation": [0.0, 0.0, 90.0],
                "expected_bounds": {
                    "x": [0.06, 0.10],
                    "y": [-0.05, 0.05],
                    "z": [-0.01, 0.01],
                },
            },
        }
        for axis, expected in axis_cases.items():
            with self.subTest(axis=axis):
                outdir = self.tmp / f"angle-mate-{axis}"
                metadata = build_cad(
                    {
                        "template": "assembly-3d",
                        "parameters": {
                            "components": [
                                target,
                                {
                                    "name": "arm",
                                    "features": [arm_feature],
                                    "translation_m": [0.08, 0.0, 0.0],
                                    "rotation_deg": [0.0, 0.0, 15.0],
                                },
                            ],
                            "mates": [
                                {
                                    "type": "angle",
                                    "component": "arm",
                                    "target": "plate",
                                    "axis": axis,
                                    "angle_deg": 90.0,
                                }
                            ],
                        },
                    },
                    outdir,
                )
                self.assertTrue(metadata["qa"]["passed"])
                self.assertTrue((outdir / "assembly.step").is_file())
                components = {
                    item["name"]: item for item in metadata["assembly"]["components"]
                }
                self.assertEqual(
                    components["arm"]["rotation_deg"], expected["expected_rotation"]
                )
                self.assertEqual(
                    components["arm"]["translation_m"], [0.08, 0.0, 0.0]
                )
                for bound_axis, pair in expected["expected_bounds"].items():
                    for actual, wanted in zip(
                        components["arm"]["bounds_m"][bound_axis], pair
                    ):
                        self.assertAlmostEqual(actual, wanted, delta=1e-9)
                mate = metadata["assembly"]["mates"][0]
                self.assertEqual(mate["type"], "angle")
                self.assertEqual(mate["axis"], axis)
                self.assertEqual(mate["angle_deg"], 90.0)
                self.assertEqual(
                    mate["resolved_rotation_deg"], expected["expected_rotation"]
                )
                self.assertEqual(
                    mate["resolved_translation_m"], [0.08, 0.0, 0.0]
                )

        composition_dir = self.tmp / "angle-mate-composed"
        composition = build_cad(
            {
                "template": "assembly-3d",
                "parameters": {
                    "components": [
                        {
                            "name": "plate",
                            "features": [box],
                            "translation_m": [-0.12, 0.0, 0.0],
                            "rotation_deg": [0.0, 0.0, 30.0],
                        },
                        {
                            "name": "arm",
                            "features": [arm_feature],
                            "translation_m": [0.08, 0.0, 0.0],
                        },
                    ],
                    "mates": [
                        {
                            "type": "angle",
                            "component": "arm",
                            "target": "plate",
                            "axis": "z",
                            "angle_deg": 90.0,
                        }
                    ],
                },
            },
            composition_dir,
        )
        self.assertTrue(composition["qa"]["passed"])
        arm = {
            item["name"]: item for item in composition["assembly"]["components"]
        }["arm"]
        self.assertEqual(arm["rotation_deg"], [0.0, 0.0, 120.0])
        angle = math.radians(120.0)
        half_x = abs(math.cos(angle)) * 0.05 + abs(math.sin(angle)) * 0.02
        half_y = abs(math.sin(angle)) * 0.05 + abs(math.cos(angle)) * 0.02
        for actual, wanted in zip(arm["bounds_m"]["x"], [0.08 - half_x, 0.08 + half_x]):
            self.assertAlmostEqual(actual, wanted, delta=1e-9)
        for actual, wanted in zip(arm["bounds_m"]["y"], [-half_y, half_y]):
            self.assertAlmostEqual(actual, wanted, delta=1e-9)
        faces = json.loads((composition_dir / "faces.json").read_text(encoding="utf-8"))
        self.assertEqual(faces["assembly"]["mates"][0]["resolved_rotation_deg"], [0.0, 0.0, 120.0])

    def test_feature_history_is_ordered_and_redacted(self):
        general_dir = self.tmp / "general-history"
        metadata = build_cad(
            general_request(
                [
                    box_feature(),
                    {
                        "type": "hole",
                        "diameter_m": 0.02,
                        "position_m": [0.0, 0.0, 0.0],
                        "through": True,
                    },
                    {"type": "translate", "vector_m": [0.01, 0.0, 0.0]},
                ]
            ),
            general_dir,
        )
        history = metadata["feature_history"]
        self.assertEqual([item["index"] for item in history], [0, 1, 2])
        self.assertEqual([item["type"] for item in history], ["box", "hole", "translate"])
        self.assertEqual(history[0]["solid_count"], 1)
        self.assertGreater(history[0]["volume_m3"], history[1]["volume_m3"])
        self.assertEqual(history[1]["summary"]["through"], True)
        self.assertEqual(history[2]["summary"]["vector_m"], [0.01, 0.0, 0.0])
        self.assertGreater(history[2]["bounds_m"]["x"][0], history[0]["bounds_m"]["x"][0])
        faces = json.loads((general_dir / "faces.json").read_text(encoding="utf-8"))
        self.assertEqual(faces["feature_history"], history)

        assembly_dir = self.tmp / "assembly-history"
        assembly = build_cad(
            {
                "template": "assembly-3d",
                "parameters": {
                    "components": [
                        {
                            "name": "base",
                            "features": [box_feature(), {"type": "translate", "vector_m": [0.0, 0.0, 0.02]}],
                        },
                        {
                            "name": "pin",
                            "features": [{"type": "cylinder", "radius_m": 0.01, "height_m": 0.02}],
                            "translation_m": [0.12, 0.0, 0.0],
                        },
                    ],
                },
            },
            assembly_dir,
        )
        assembly_history = assembly["feature_history"]
        self.assertEqual(
            [item["component"] for item in assembly_history], ["base", "pin"]
        )
        self.assertEqual([item["type"] for item in assembly_history], ["component", "component"])
        self.assertEqual(
            [item["type"] for item in assembly_history[0]["features"]],
            ["box", "translate"],
        )
        self.assertEqual(assembly_history[1]["bounds_m"]["x"], [0.11, 0.13])
        assembly_faces = json.loads((assembly_dir / "faces.json").read_text(encoding="utf-8"))
        self.assertEqual(assembly_faces["feature_history"], assembly_history)

        cq = _require_cadquery()
        source = self.tmp / "history-source.step"
        _export_step(cq, cq.Workplane("XY").box(0.04, 0.03, 0.02).val(), source)
        encoded = base64.b64encode(source.read_bytes()).decode("ascii")
        imported_dir = self.tmp / "import-history"
        imported = build_cad(
            {
                "template": "step-import-3d",
                "parameters": {"step_base64": encoded, "name": "secret-free"},
            },
            imported_dir,
        )
        self.assertNotIn("feature_history", imported)
        self.assertNotIn(encoded, (imported_dir / "faces.json").read_text(encoding="utf-8"))
        self.assertNotIn(encoded, json.dumps(metadata))

    def test_assembly_mates_validation_rejects_bad_graphs_and_payloads(self):
        box = box_feature()
        components = [
            {"name": "a", "features": [box]},
            {"name": "b", "features": [box]},
        ]
        invalid = (
            {"components": components, "mates": []},
            {
                "components": components,
                "mates": [
                    {"type": "coincident", "component": "missing", "target": "a"}
                ],
            },
            {
                "components": components,
                "mates": [
                    {"type": "coincident", "component": "a", "target": "missing"}
                ],
            },
            {
                "components": components,
                "mates": [{"type": "coincident", "component": "a", "target": "a"}],
            },
            {
                "components": components,
                "mates": [{"type": "angle", "component": "a", "target": "b"}],
            },
            {
                "components": components,
                "mates": [
                    {"type": "angle", "component": "a", "target": "b", "axis": "w", "angle_deg": 90}
                ],
            },
            {
                "components": components,
                "mates": [
                    {"type": "angle", "component": "a", "target": "b", "axis": [1, 0, 0], "angle_deg": 90}
                ],
            },
            {
                "components": components,
                "mates": [{"type": "angle", "component": "a", "target": "b", "axis": "z"}],
            },
            {
                "components": components,
                "mates": [
                    {"type": "angle", "component": "a", "target": "b", "axis": "z", "angle_deg": True}
                ],
            },
            {
                "components": components,
                "mates": [
                    {"type": "angle", "component": "a", "target": "b", "axis": "z", "angle_deg": 361}
                ],
            },
            {
                "components": components,
                "mates": [
                    {"type": "angle", "component": "a", "target": "b", "axis": "z", "angle_deg": 90, "offset_m": 0.01}
                ],
            },
            {
                "components": components,
                "mates": [
                    {"type": "angle", "component": "a", "target": "b", "axis": "z", "angle_deg": 90, "component_point_m": [0, 0, 0]}
                ],
            },
            {
                "components": components,
                "mates": [
                    {"type": "coincident", "component": "a", "target": "b", "angle_deg": 90}
                ],
            },
            {
                "components": components,
                "mates": [
                    {
                        "type": "coincident",
                        "component": "a",
                        "target": "b",
                        "axis": [1.0, 0.0, 0.0],
                    }
                ],
            },
            {
                "components": components,
                "mates": [
                    {
                        "type": "coincident",
                        "component": "a",
                        "target": "b",
                        "offset_m": 0.01,
                    }
                ],
            },
            {
                "components": components,
                "mates": [{"type": "distance", "component": "a", "target": "b"}],
            },
            {
                "components": components,
                "mates": [
                    {
                        "type": "distance",
                        "component": "a",
                        "target": "b",
                        "axis": [0.0, 0.0, 0.0],
                        "offset_m": 0.01,
                    }
                ],
            },
            {
                "components": components,
                "mates": [
                    {
                        "type": "distance",
                        "component": "a",
                        "target": "b",
                        "axis": [1.0, 0.0, 0.0],
                        "offset_m": 21.0,
                    }
                ],
            },
            {
                "components": components,
                "mates": [
                    {
                        "type": "coincident",
                        "component": "a",
                        "target": "b",
                        "component_point_m": [0.0, 0.0],
                    }
                ],
            },
            {
                "components": components,
                "mates": [
                    {
                        "type": "coincident",
                        "component": "a",
                        "target": "b",
                        "extra": 1,
                    }
                ],
            },
            {
                "components": components,
                "mates": [
                    {"type": "coincident", "component": "a", "target": "b"},
                    {"type": "coincident", "component": "b", "target": "a"},
                ],
            },
        )
        for index, parameters in enumerate(invalid):
            with self.subTest(index=index):
                with self.assertRaises(ValueError):
                    normalize_general_parameters("assembly-3d", parameters)
                with self.assertRaises(ValueError):
                    build_cad(
                        {"template": "assembly-3d", "parameters": parameters},
                        self.tmp / f"bad-mates-{index}",
                    )
                self.assertFalse(
                    list((self.tmp / f"bad-mates-{index}").glob("*.step"))
                    if (self.tmp / f"bad-mates-{index}").exists()
                    else []
                )
        with self.assertRaisesRegex(ValueError, "cycle"):
            normalize_general_parameters("assembly-3d", invalid[-1])

    def test_invalid_feature_trees_and_assemblies_fail_closed(self):
        box = box_feature()
        invalid = (
            general_request([]),
            general_request([{"type": "fillet", "radius_m": 0.002}]),
            general_request([{"type": "unknown", "radius_m": 0.1}]),
            general_request([{**box, "extra": 1}]),
            general_request([{**box, "length_m": float("nan")}]),
            general_request([{**box, "length_m": float("inf")}]),
            general_request([{**box, "length_m": 0.0}]),
            general_request([{**box, "length_m": 0.00001}]),
            general_request([{**box, "length_m": 11.0}]),
            general_request([{"type": "box", "length_m": 0.1, "width_m": True, "height_m": 0.1}]),
            general_request(
                [
                    {"type": "cone", "bottom_radius_m": 0.02, "top_radius_m": 0.02, "height_m": 0.03}
                ]
            ),
            general_request(
                [
                    {"type": "extrude", "shape": "polygon", "points_m": [[0, 0], [0.01, 0], [0.02, 0]], "height_m": 0.01}
                ]
            ),
            general_request([box, {"type": "boolean", "operation": "subtract", "tool": {"type": "box", "length_m": 0.01, "width_m": 0.01, "height_m": 0.01}}]),
            general_request([box, {"type": "boolean", "operation": "cut", "tool": {"type": "boolean", "operation": "cut", "tool": box}}]),
            general_request([box, {"type": "translate", "vector_m": [0.0, 0.0]}]),
            general_request([box, {"type": "rotate", "angles_deg": [0.0, 0.0, 361.0]}]),
            general_request(
                [
                    {
                        "type": "revolve",
                        "points_m": [[-0.02, 0.0], [0.04, 0.0], [0.04, 0.05]],
                        "angle_deg": 360,
                    }
                ]
            ),
            general_request(
                [
                    {
                        "type": "revolve",
                        "points_m": [[0.0, 0.0], [0.0, 0.01], [0.0, 0.02]],
                        "angle_deg": 360,
                    }
                ]
            ),
            general_request(
                [
                    {
                        "type": "revolve",
                        "points_m": [[0.02, 0.0], [0.04, 0.0], [0.04, 0.05]],
                        "angle_deg": 0,
                    }
                ]
            ),
            general_request(
                [
                    {
                        "type": "sweep",
                        "path_m": [[0, 0, 0], [0, 0, 0]],
                        "profile": {"shape": "circle", "radius_m": 0.01},
                    }
                ]
            ),
            general_request(
                [
                    {
                        "type": "sweep",
                        "path_m": [[0, 0, 0], [0.05, 0, 0]],
                        "profile": {"shape": "circle", "radius_m": 0.01},
                        "transition": "round",
                    }
                ]
            ),
            general_request(
                [
                    {
                        "type": "sweep",
                        "path_m": [[0, 0, 0], [0.05, 0, 0]],
                        "profile": {"shape": "polygon", "points_m": [[0, 0], [1, 0], [2, 0]]},
                    }
                ]
            ),
            general_request(
                [
                    {
                        "type": "loft",
                        "sections": [
                            {"shape": "circle", "radius_m": 0.02, "z_m": 0.0},
                            {"shape": "circle", "radius_m": 0.01, "z_m": 0.0},
                        ],
                    }
                ]
            ),
            general_request(
                [
                    {
                        "type": "loft",
                        "sections": [
                            {"shape": "circle", "radius_m": 0.02, "z_m": 0.0},
                            {"shape": "circle", "radius_m": 0.01, "z_m": 0.05},
                        ],
                        "ruled": "yes",
                    }
                ]
            ),
            general_request([box, {"type": "shell", "thickness_m": 0.0}]),
            general_request([box, {"type": "shell", "thickness_m": 0.002, "open_face": "sideways"}]),
            {
                "template": "assembly-3d",
                "parameters": {"components": [{"name": "only", "features": [box]}]},
            },
            {
                "template": "assembly-3d",
                "parameters": {
                    "components": [
                        {"name": "A", "features": [box]},
                        {"name": "a", "features": [box]},
                    ]
                },
            },
            {
                "template": "assembly-3d",
                "parameters": {
                    "components": [
                        {"name": "../bad", "features": [box]},
                        {"name": "good", "features": [box]},
                    ]
                },
            },
            {
                "template": "assembly-3d",
                "parameters": {
                    "components": [
                        {"name": "a", "features": [box]},
                        {"name": "b", "features": [box], "extra": 1},
                    ]
                },
            },
            {
                "template": "assembly-3d",
                "parameters": {
                    "components": [
                        {"name": f"part{index}", "features": [box]} for index in range(13)
                    ]
                },
            },
        )
        for index, request in enumerate(invalid):
            with self.subTest(index=index, template=request["template"]):
                with self.assertRaises(ValueError):
                    validate_cad_request(request)
                outdir = self.tmp / f"invalid-{index}"
                with self.assertRaises(ValueError):
                    build_cad(request, outdir)
                self.assertFalse(list(outdir.glob("*.step")) if outdir.exists() else [])

        # A syntactically valid STEP envelope with no transferable geometry must
        # fail closed during import/QA, not pass validation.
        plain_header = base64.b64encode(
            b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"
        ).decode("ascii")
        outdir = self.tmp / "invalid-import"
        with self.assertRaises(ValueError):
            build_cad(
                {
                    "template": "step-import-3d",
                    "parameters": {"step_base64": plain_header},
                },
                outdir,
            )
        self.assertFalse((outdir / "imported.step").exists())

        # Kernel-level modifier failures must also fail closed.
        for index, features in enumerate(
            (
                [box, {"type": "fillet", "radius_m": 0.02}],
                [box, {"type": "chamfer", "distance_m": 0.5}],
                [box, {"type": "shell", "thickness_m": 0.05}],
            )
        ):
            with self.subTest(kernel_failure=index):
                validate_cad_request(general_request(features))
                with self.assertRaises(ValueError):
                    build_cad(general_request(features), self.tmp / f"kernel-invalid-{index}")

    def test_cut_to_empty_shape_fails_closed(self):
        features = [
            box_feature(),
            {
                "type": "boolean",
                "operation": "cut",
                "tool": {
                    "type": "box",
                    "length_m": 0.2,
                    "width_m": 0.2,
                    "height_m": 0.2,
                },
            },
        ]
        outdir = self.tmp / "empty"
        with self.assertRaisesRegex(ValueError, "empty|failed"):
            build_cad(general_request(features), outdir)
        self.assertFalse((outdir / "model.step").exists())


if __name__ == "__main__":
    unittest.main()
