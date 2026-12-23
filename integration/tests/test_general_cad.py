"""Tests for the feature-tree, STEP-import, and assembly CAD templates."""
from __future__ import annotations

import base64
import json
from pathlib import Path
import tempfile
import unittest

from aeroforge_integration.cad_adapter import build_cad
from aeroforge_integration.cad_contract import validate_cad_request
from aeroforge_integration.cad_templates import _require_cadquery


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

    def test_step_import_preserves_multi_solid_compound(self):
        cq = _require_cadquery()
        compound = cq.Compound.makeCompound(
            [
                cq.Workplane("XY").box(0.04, 0.04, 0.02).val(),
                cq.Workplane("XY").box(0.04, 0.04, 0.02).translate((0.1, 0.0, 0.0)).val(),
            ]
        )
        source = self.tmp / "multi.step"
        cq.exporters.export(compound, str(source), exportType="STEP")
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
        cq.exporters.export(
            cq.Workplane("XY").box(0.07, 0.05, 0.03).val(),
            str(source),
            exportType="STEP",
        )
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
        cq.exporters.export(
            cq.Workplane("XY").box(0.02, 0.02, 0.02).val(),
            str(source),
            exportType="STEP",
        )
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
