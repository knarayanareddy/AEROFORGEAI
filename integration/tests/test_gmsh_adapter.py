import hashlib
import json
import math
from pathlib import Path
import tempfile
import unittest

from aeroforge_integration.cad_adapter import _export_step, build_cad
from aeroforge_integration.gmsh_adapter import GEOMETRY_SCHEMA, mesh_step
from aeroforge_integration.mesh import convert_msh22_to_su2

try:
    import cadquery as cq
    import gmsh as _gmsh  # noqa: F401
except (ImportError, OSError) as exc:
    cq = None
    _IMPORT_ERROR = exc
else:
    _IMPORT_ERROR = None

CUSTOM_MARKER_MSH = """$MeshFormat
2.2 0 8
$EndMeshFormat
$PhysicalNames
5
1 1 "inlet"
1 2 "outlet"
1 3 "outer_boundary"
1 4 "wall"
2 5 "fluid"
$EndPhysicalNames
$Nodes
4
1 0 0 0
2 1 0 0
3 1 1 0
4 0 1 0
$EndNodes
$Elements
6
1 1 2 1 1 4 1
2 1 2 2 2 2 3
3 1 2 3 3 3 4
4 1 2 4 4 1 2
5 2 2 5 1 1 2 3
6 2 2 5 1 1 3 4
$EndElements
"""


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _edge_descriptor(edge) -> dict[str, object]:
    box = edge.BoundingBox()
    center = edge.Center()
    return {
        "entity_type": "edge",
        "bbox_m": [box.xmin, box.ymin, box.zmin, box.xmax, box.ymax, box.zmax],
        "center_m": [center.x, center.y, center.z],
        "length_m": edge.Length(),
    }


def _face_descriptor(face) -> dict[str, object]:
    box = face.BoundingBox()
    center = face.Center()
    return {
        "entity_type": "face",
        "bbox_m": [box.xmin, box.ymin, box.zmin, box.xmax, box.ymax, box.zmax],
        "center_m": [center.x, center.y, center.z],
        "area_m2": face.Area(),
    }


def _write_metadata(step_path: Path, template: str, dimension: int, tags: dict[str, list[dict[str, object]]]) -> Path:
    metadata = {
        "schema": GEOMETRY_SCHEMA,
        "template": template,
        "dimension": dimension,
        "units": "m",
        "step": {
            "path": step_path.name,
            "sha256": _sha256(step_path),
            "bytes": step_path.stat().st_size,
        },
        "qa": {"path": "geometry-qa.json", "passed": True},
        "tags": tags,
    }
    path = step_path.parent / "faces.json"
    path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    return path


def _make_wedge(root: Path) -> Path:
    assert cq is not None
    theta_deg = 10.0
    x0, nose_x, ramp_end_x, x1, height = -1.0, 0.0, 1.0, 3.0, 1.0
    ramp_y = math.tan(math.radians(theta_deg)) * (ramp_end_x - nose_x)
    outline = [
        (x0, 0.0),
        (nose_x, 0.0),
        (ramp_end_x, ramp_y),
        (x1, ramp_y),
        (x1, height),
        (x0, height),
    ]
    face = cq.Face.makeFromWires(cq.Workplane("XY").polyline(outline).close().val())
    step_path = root / "wedge.step"
    _export_step(cq, face, step_path)
    groups: dict[str, list] = {"inlet": [], "outlet": [], "farfield": [], "wall": []}
    for edge in face.Edges():
        box = edge.BoundingBox()
        if abs(box.xmin - x0) <= 1e-9 and abs(box.xmax - x0) <= 1e-9:
            groups["inlet"].append(edge)
        elif abs(box.xmin - x1) <= 1e-9 and abs(box.xmax - x1) <= 1e-9:
            groups["outlet"].append(edge)
        elif abs(box.ymin - height) <= 1e-9 and abs(box.ymax - height) <= 1e-9:
            groups["farfield"].append(edge)
        else:
            groups["wall"].append(edge)
    if [len(items) for items in groups.values()] != [1, 1, 1, 3]:
        raise AssertionError(f"unexpected wedge edge groups: {[len(items) for items in groups.values()]}")
    tags = {
        name: [_edge_descriptor(edge) for edge in items]
        for name, items in groups.items()
    }
    _write_metadata(step_path, "wedge-2d", 2, tags)
    return step_path


def _make_bracket(root: Path) -> Path:
    assert cq is not None
    length, width, thickness = 0.12, 0.08, 0.006
    corner_radius, hole_radius, hole_inset = 0.004, 0.004, 0.012
    plate = (
        cq.Workplane("XY")
        .rect(length, width)
        .extrude(thickness)
        .edges("|Z")
        .fillet(corner_radius)
    )
    centers = [
        (length / 2 - hole_inset, width / 2 - hole_inset),
        (length / 2 - hole_inset, -(width / 2 - hole_inset)),
        (-(length / 2 - hole_inset), width / 2 - hole_inset),
        (-(length / 2 - hole_inset), -(width / 2 - hole_inset)),
    ]
    holes = cq.Workplane("XY").pushPoints(centers).circle(hole_radius).extrude(thickness)
    solid = plate.cut(holes).val()
    step_path = root / "part.step"
    _export_step(cq, solid, step_path)
    groups: dict[str, list] = {"base_bottom": [], "base_top": [], "outer_wall": [], "mounting_holes": []}
    for face in solid.Faces():
        box = face.BoundingBox()
        center = face.Center()
        if abs(box.zmin) <= 1e-7 and abs(box.zmax) <= 1e-7:
            groups["base_bottom"].append(face)
        elif abs(box.zmin - thickness) <= 1e-7 and abs(box.zmax - thickness) <= 1e-7:
            groups["base_top"].append(face)
        elif face.geomType() == "CYLINDER" and any(
            abs(center.x - cx) <= 1e-7 and abs(center.y - cy) <= 1e-7 for cx, cy in centers
        ):
            groups["mounting_holes"].append(face)
        else:
            groups["outer_wall"].append(face)
    if [len(items) for items in groups.values()] != [1, 1, 8, 4]:
        raise AssertionError(f"unexpected bracket face groups: {[len(items) for items in groups.values()]}")
    tags = {
        name: [_face_descriptor(face) for face in items]
        for name, items in groups.items()
    }
    _write_metadata(step_path, "mounting-bracket-3d", 3, tags)
    return step_path


class CustomMarkerConversionTests(unittest.TestCase):
    def test_mesh_conversion_accepts_custom_required_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "tiny.msh"
            target = Path(tmp) / "tiny.su2"
            source.write_text(CUSTOM_MARKER_MSH, encoding="utf-8")
            report = convert_msh22_to_su2(
                source,
                target,
                required_markers={"inlet", "outlet", "outer_boundary", "wall"},
            )
            self.assertEqual(
                report.markers,
                {"inlet": 1, "outlet": 1, "outer_boundary": 1, "wall": 1},
            )
            self.assertIn("MARKER_TAG= outer_boundary", target.read_text(encoding="utf-8"))

    def test_mesh_conversion_rejects_empty_required_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "tiny.msh"
            target = Path(tmp) / "tiny.su2"
            source.write_text(CUSTOM_MARKER_MSH, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "non-empty names"):
                convert_msh22_to_su2(source, target, required_markers=set())


@unittest.skipIf(cq is None, f"CadQuery/Gmsh unavailable: {_IMPORT_ERROR}")
class GmshAdapterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_wedge_2d_mesh_uses_metadata_tags_not_bounding_box_extrema(self):
        step_path = _make_wedge(self.tmp)
        outdir = self.tmp / "mesh"
        result = mesh_step(step_path, outdir, target_size_m=0.1, min_angle_deg=5.0)

        self.assertEqual(result["schema"], "aeroforge.mesh-gate.v1")
        self.assertEqual(result["dimension"], 2)
        self.assertTrue(result["passed"])
        self.assertEqual(
            result["tags"],
            {"inlet": 1, "outlet": 1, "farfield": 1, "wall": 3},
        )
        self.assertEqual(set(result["quality"]["markers"]), {"inlet", "outlet", "farfield", "wall"})
        self.assertTrue(all(count > 0 for count in result["quality"]["markers"].values()))
        msh_path = outdir / "wedge.msh"
        su2_path = outdir / "wedge.su2"
        self.assertTrue(msh_path.is_file())
        self.assertTrue(su2_path.is_file())
        self.assertEqual(result["outputs"]["msh"]["sha256"], _sha256(msh_path))
        self.assertEqual(result["outputs"]["su2"]["sha256"], _sha256(su2_path))
        msh_text = msh_path.read_text(encoding="utf-8")
        su2_text = su2_path.read_text(encoding="utf-8")
        for tag in ("inlet", "outlet", "farfield", "wall"):
            self.assertIn(f'"{tag}"', msh_text)
            self.assertIn(f"MARKER_TAG= {tag}", su2_text)
        gate_path = outdir / "mesh-gate.json"
        self.assertTrue(gate_path.is_file())
        self.assertEqual(json.loads(gate_path.read_text(encoding="utf-8")), result)

    def test_rejects_missing_or_tampered_metadata_and_step_hash(self):
        step_path = _make_wedge(self.tmp)
        outdir = self.tmp / "mesh"
        metadata_path = step_path.parent / "faces.json"
        original = metadata_path.read_text(encoding="utf-8")
        metadata = json.loads(original)

        metadata["step"]["sha256"] = "0" * 64
        metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "sha256"):
            mesh_step(step_path, outdir)

        metadata = json.loads(original)
        metadata["step"]["bytes"] = int(metadata["step"]["bytes"]) + 1
        metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "byte count"):
            mesh_step(step_path, outdir)

        metadata_path.unlink()
        with self.assertRaisesRegex(ValueError, "sidecar is missing"):
            mesh_step(step_path, outdir)

    def test_rejects_missing_or_failed_qa_gate(self):
        step_path = _make_wedge(self.tmp)
        outdir = self.tmp / "mesh"
        metadata_path = step_path.parent / "faces.json"
        original = json.loads(metadata_path.read_text(encoding="utf-8"))

        failed = json.loads(json.dumps(original))
        failed["qa"] = {"path": "geometry-qa.json", "passed": False}
        metadata_path.write_text(json.dumps(failed), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "passed CAD QA gate"):
            mesh_step(step_path, outdir)

        missing = json.loads(json.dumps(original))
        missing.pop("qa")
        metadata_path.write_text(json.dumps(missing), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "passed CAD QA gate"):
            mesh_step(step_path, outdir)

        bad_template = json.loads(json.dumps(original))
        bad_template.pop("template")
        metadata_path.write_text(json.dumps(bad_template), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "template is missing or invalid"):
            mesh_step(step_path, outdir)

    def test_rejects_unmatched_or_incomplete_tags(self):
        step_path = _make_wedge(self.tmp)
        outdir = self.tmp / "mesh"
        metadata_path = step_path.parent / "faces.json"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))

        missing = json.loads(json.dumps(metadata))
        missing["tags"].pop("wall")
        metadata_path.write_text(json.dumps(missing), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "not covered"):
            mesh_step(step_path, outdir)

        unmatched = json.loads(json.dumps(metadata))
        unmatched["tags"]["inlet"][0]["center_m"][0] += 0.25
        metadata_path.write_text(json.dumps(unmatched), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "no Gmsh edge matches"):
            mesh_step(step_path, outdir)

    def test_bracket_3d_tetra_mesh_uses_face_tags(self):
        step_path = _make_bracket(self.tmp)
        outdir = self.tmp / "mesh3"
        result = mesh_step(step_path, outdir, target_size_m=0.015, min_angle_deg=5.0)

        self.assertEqual(result["schema"], "aeroforge.mesh-gate.v2")
        self.assertEqual(result["dimension"], 3)
        self.assertEqual(result["method"], "3d-tetra")
        self.assertTrue(result["passed"])
        self.assertEqual(
            result["tags"],
            {"base_bottom": 1, "base_top": 1, "outer_wall": 8, "mounting_holes": 4},
        )
        quality = result["quality"]
        self.assertEqual(quality["metric"], "minSICN")
        self.assertGreater(quality["elements"], 0)
        self.assertGreater(quality["min_quality"], 0.01)
        self.assertGreaterEqual(quality["mean_quality"], quality["min_quality"])
        msh_path = outdir / "part.msh"
        self.assertTrue(msh_path.is_file())
        self.assertEqual(result["outputs"]["msh"]["sha256"], _sha256(msh_path))
        self.assertNotIn("su2", result["outputs"])
        msh_text = msh_path.read_text(encoding="utf-8")
        for tag in ("base_bottom", "base_top", "outer_wall", "mounting_holes", "solid"):
            self.assertIn(f'"{tag}"', msh_text)
        self.assertTrue((outdir / "mesh-gate.json").is_file())

    def test_bracket_3d_rejects_uncovered_surface(self):
        step_path = _make_bracket(self.tmp)
        metadata_path = step_path.parent / "faces.json"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        metadata["tags"].pop("mounting_holes")
        metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "not covered"):
            mesh_step(step_path, self.tmp / "mesh3")

    def test_touching_assembly_coincident_faces_match_one_to_one(self):
        outdir = self.tmp / "touching-assembly"
        metadata = build_cad(
            {
                "template": "assembly-3d",
                "parameters": {
                    "name": "touching-pair",
                    "components": [
                        {
                            "name": "left",
                            "features": [
                                {"type": "box", "length_m": 0.0145, "width_m": 0.029, "height_m": 0.006}
                            ],
                            "translation_m": [-0.00725, 0.0, 0.0],
                        },
                        {
                            "name": "right",
                            "features": [
                                {"type": "box", "length_m": 0.0145, "width_m": 0.029, "height_m": 0.006}
                            ],
                            "translation_m": [0.00725, 0.0, 0.0],
                        },
                    ],
                },
                "cam": {
                    "process": "surface_3d",
                    "process_parameters": {
                        "surface": {
                            "x_mm": [-14.5, 0.0, 14.5],
                            "y_mm": [-14.5, 0.0, 14.5],
                            "z_mm": [[-3.0, 0.0, 3.0], [-3.0, 0.0, 3.0], [-3.0, 0.0, 3.0]],
                        },
                        "tool_diameter_mm": 2.0,
                        "stepover_mm": 1.0,
                        "spindle_rpm": 8000.0,
                        "feed_mm_min": 500.0,
                    },
                    "machine": {
                        "name": "touching-assembly-test",
                        "axes": 3,
                        "max_travel_mm": {"x": 200.0, "y": 200.0, "z": 100.0},
                        "max_feed_mm_min": 2000.0,
                        "max_spindle_rpm": 12000.0,
                        "supports_tool_change": False,
                    },
                },
            },
            outdir,
        )
        # Two boxes share a coincident internal face, so the tag has two equal
        # descriptors and Gmsh has two equal face entities. They must pair off
        # instead of failing as an ambiguous match.
        self.assertEqual(len(metadata["tags"]["body"]), 12)
        result = mesh_step(outdir / "assembly.step", outdir, target_size_m=0.005)
        self.assertTrue(result["passed"])
        self.assertEqual(result["tags"], {"body": 12})
        self.assertGreater(result["quality"]["elements"], 0)


if __name__ == "__main__":
    unittest.main()
