"""Tests for deterministic 3-D STEP to 2-D engineering drawing generation."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from datetime import date
from unittest import mock

import cadquery as cq
import ezdxf

from aeroforge_integration import drawing_adapter
from aeroforge_integration.drawing_adapter import export_dwg, generate_drawings


_FAKE_CONVERTER = '''
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
is_oda_dwg = len(args) >= 7 and args[3] == "DWG" and args[2].upper().startswith("ACAD")
is_oda_dxf = len(args) >= 7 and args[3] == "DXF" and args[2].upper().startswith("ACAD")
log = os.environ.get("FAKE_DWG_LOG")
if log and not is_oda_dxf:
    Path(log).write_text(json.dumps({"args": args}), encoding="utf-8")
if os.environ.get("FAKE_DWG_WRITE", "1") == "1":
    if is_oda_dwg:
        out_dir = Path(args[1])
        out_dir.mkdir(parents=True, exist_ok=True)
        header = os.environ.get("FAKE_DWG_HEADER", "AC1032").encode("ascii")
        (out_dir / "drawing.dwg").write_bytes(header + b"0" * 120)
    elif is_oda_dxf:
        if os.environ.get("FAKE_DWG_ROUNDTRIP", "1") == "1":
            out_dir = Path(args[1])
            out_dir.mkdir(parents=True, exist_ok=True)
            data = Path(os.environ["FAKE_DWG_SOURCE_DXF"]).read_text(encoding="utf-8")
            if os.environ.get("FAKE_DWG_MUTATE") == "1":
                data = data.replace("AEROFORGE TEST PART", "MUTATED TITLE")
            (out_dir / "drawing.dxf").write_text(data, encoding="utf-8")
    else:
        out = None
        if "-o" in args:
            out = Path(args[args.index("-o") + 1])
        elif len(args) >= 2:
            out = Path(args[1])
        if out is not None:
            out.parent.mkdir(parents=True, exist_ok=True)
            header = os.environ.get("FAKE_DWG_HEADER", "AC1032").encode("ascii")
            out.write_bytes(header + b"0" * 120)
sys.exit(int(os.environ.get("FAKE_DWG_EXIT", "0")))
'''

_FAKE_OPENCADSTUDIO = '''
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
log = os.environ.get("FAKE_OCS_LOG")
if log:
    Path(log).write_text(json.dumps({"args": args}), encoding="utf-8")
if len(args) >= 5 and args[0] == "--export":
    src = Path(args[1])
    out = Path(args[2])
    out.parent.mkdir(parents=True, exist_ok=True)
    if src.suffix.lower() == ".dxf" and out.suffix.lower() == ".dwg":
        header = os.environ.get("FAKE_OCS_HEADER", "AC1032").encode("ascii")
        out.write_bytes(header + b"0" * 120)
    elif src.suffix.lower() == ".dwg" and out.suffix.lower() == ".dxf":
        source = Path(os.environ["FAKE_OCS_SOURCE_DXF"])
        data = source.read_text(encoding="utf-8")
        if os.environ.get("FAKE_OCS_MUTATE") == "1":
            data = data.replace("AEROFORGE TEST PART", "MUTATED TITLE")
        out.write_text(data, encoding="utf-8")
sys.exit(int(os.environ.get("FAKE_OCS_EXIT", "0")))
'''


def _write_cadquery_step(path: Path, shape) -> Path:
    """Write a millimetre CadQuery shape as a millimetre-declared STEP file."""
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    solid = shape.val() if hasattr(shape, "val") else shape
    writer = STEPControl_Writer()
    previous = Interface_Static.CVal_s("write.step.unit") or "MM"
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    try:
        if writer.Transfer(solid.wrapped, STEPControl_AsIs) != IFSelect_RetDone:
            raise RuntimeError("STEP transfer failed")
        if writer.Write(str(path)) != IFSelect_RetDone:
            raise RuntimeError("STEP write failed")
    finally:
        if previous.upper() != "MM":
            Interface_Static.SetCVal_s("write.step.unit", previous)
    return path


def _write_flange_step(
    path: Path,
    *,
    outer_diameter_mm: float = 120.0,
    thickness_mm: float = 8.0,
    bore_diameter_mm: float = 40.0,
    bolt_circle_diameter_mm: float = 90.0,
    bolt_hole_diameter_mm: float = 8.0,
    bolt_hole_count: int = 6,
) -> Path:
    import math

    plate = cq.Workplane("XY").circle(outer_diameter_mm / 2.0).extrude(thickness_mm)
    bore = cq.Workplane("XY").circle(bore_diameter_mm / 2.0).extrude(thickness_mm)
    bolt_circle_radius = bolt_circle_diameter_mm / 2.0
    centres = [
        (
            bolt_circle_radius * math.cos(2.0 * math.pi * index / bolt_hole_count),
            bolt_circle_radius * math.sin(2.0 * math.pi * index / bolt_hole_count),
        )
        for index in range(bolt_hole_count)
    ]
    bolt_holes = cq.Workplane("XY").pushPoints(centres).circle(
        bolt_hole_diameter_mm / 2.0
    ).extrude(thickness_mm)
    shape = plate.cut(bore).cut(bolt_holes)
    return _write_cadquery_step(path, shape)


def _write_general_hole_plate_step(path: Path) -> Path:
    shape = (
        cq.Workplane("XY")
        .box(80.0, 50.0, 10.0)
        .translate((0.0, 0.0, 5.0))
        .faces(">Z")
        .workplane()
        .hole(12.0)
    )
    return _write_cadquery_step(path, shape)


def _write_box_step(
    path: Path,
    *,
    metres: bool = False,
    length_mm: float = 40.0,
    width_mm: float = 24.0,
    height_mm: float = 8.0,
) -> Path:
    if metres:
        shape = cq.Workplane("XY").box(
            length_mm / 1000.0, width_mm / 1000.0, height_mm / 1000.0
        ).translate((0, 0, height_mm / 2000.0))
    else:
        shape = cq.Workplane("XY").box(length_mm, width_mm, height_mm).translate(
            (0, 0, height_mm / 2.0)
        )
    from OCP.Interface import Interface_Static
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    # Use the STEP writer directly so the declared unit and numeric coordinates
    # match: metre files hold metre coordinates, millimetre files hold mm.
    solid = shape.val() if hasattr(shape, "val") else shape
    writer = STEPControl_Writer()
    previous = Interface_Static.CVal_s("write.step.unit") or "MM"
    Interface_Static.SetCVal_s("write.step.unit", "M" if metres else "MM")
    try:
        if writer.Transfer(solid.wrapped, STEPControl_AsIs) != IFSelect_RetDone:
            raise RuntimeError("STEP transfer failed")
        if writer.Write(str(path)) != IFSelect_RetDone:
            raise RuntimeError("STEP write failed")
    finally:
        if previous.upper() != ("M" if metres else "MM"):
            Interface_Static.SetCVal_s("write.step.unit", previous)
    return path


class DrawingAdapterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        env_patch = mock.patch.dict(os.environ, {}, clear=False)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop("AEROFORGE_DWG_CONVERTER", None)
        os.environ["AEROFORGE_DRAWING_DATE"] = "2026-12-24"
        self.step_path = _write_box_step(self.tmp / "part.step")

    def _write_fake_converter(self, bindir: Path, name: str, *, body: str = _FAKE_CONVERTER) -> Path:
        bindir.mkdir(parents=True, exist_ok=True)
        path = bindir / name
        path.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
        path.chmod(0o755)
        return path

    def _fake_env(self, bindir: Path, log: Path, **extra: str) -> dict[str, str]:
        env = dict(os.environ)
        env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
        env["DISPLAY"] = ":99"
        env["FAKE_DWG_LOG"] = str(log)
        env.update(extra)
        return env

    def _generate(self, outdir: Path) -> dict:
        return generate_drawings(
            self.step_path,
            outdir,
            title="AEROFORGE TEST PART",
            drawing_number="AF-2026-001",
            revision="B",
            material="AL 6061",
        )

    def test_generates_real_sheet_and_native_dxf_dimensions(self):
        outdir = self.tmp / "drawing"
        payload = self._generate(outdir)

        self.assertEqual(payload["schema"], "aeroforge.drawing.v1")
        self.assertTrue(payload["passed"])
        title_block = payload["title_block"]
        self.assertEqual(title_block["title"], "AEROFORGE TEST PART")
        self.assertEqual(title_block["drawing_number"], "AF-2026-001")
        self.assertEqual(title_block["revision"], "B")
        self.assertEqual(title_block["material"], "AL 6061")
        self.assertEqual(title_block["units"], "mm")
        self.assertEqual(title_block["sheet"], "1 OF 1")
        self.assertEqual(title_block["projection"], "THIRD ANGLE")
        self.assertEqual(title_block["project"], "AEROFORGE")
        self.assertEqual(title_block["approved_by"], "NOT APPROVED")
        self.assertEqual(title_block["notes"], "NONE")
        self.assertEqual(title_block["date"], "2026-12-24")
        self.assertEqual(
            title_block["general_tolerance"],
            "ISO 2768-m UNLESS OTHERWISE STATED",
        )
        self.assertRegex(title_block["scale"], r"^\d+(\.\d+)?:\d+(\.\d+)?$")

        self.assertEqual(
            [view["name"] for view in payload["views"]],
            ["front", "top", "right", "isometric"],
        )
        views = {view["name"]: view for view in payload["views"]}
        for view in views.values():
            self.assertGreater(view["primitives"]["outline"] + view["primitives"]["hidden"], 0)
        front = views["front"]["model_bounds_mm"]
        top = views["top"]["model_bounds_mm"]
        right = views["right"]["model_bounds_mm"]
        self.assertAlmostEqual(front["x"][1] - front["x"][0], 40.0, places=3)
        self.assertAlmostEqual(front["y"][1] - front["y"][0], 8.0, places=3)
        self.assertAlmostEqual(top["x"][1] - top["x"][0], 40.0, places=3)
        self.assertAlmostEqual(top["y"][1] - top["y"][0], 24.0, places=3)
        self.assertAlmostEqual(right["x"][1] - right["x"][0], 24.0, places=3)
        self.assertAlmostEqual(right["y"][1] - right["y"][0], 8.0, places=3)

        measurements = {
            (dim["view"], dim["label"]): dim["measurement_mm"]
            for dim in payload["dimensions"]
        }
        self.assertAlmostEqual(measurements[("front", "FRONT WIDTH")], 40.0, places=3)
        self.assertAlmostEqual(measurements[("front", "FRONT HEIGHT")], 8.0, places=3)
        self.assertAlmostEqual(measurements[("top", "TOP WIDTH")], 40.0, places=3)
        self.assertAlmostEqual(measurements[("top", "TOP HEIGHT")], 24.0, places=3)
        self.assertAlmostEqual(measurements[("right", "RIGHT WIDTH")], 24.0, places=3)
        self.assertAlmostEqual(measurements[("right", "RIGHT HEIGHT")], 8.0, places=3)
        self.assertEqual(payload["paper_space_layout"], "Sheet")

        self.assertTrue(payload["capabilities"]["orthographic_views"])
        self.assertTrue(payload["capabilities"]["hidden_lines"])
        self.assertTrue(payload["capabilities"]["native_dxf_dimensions"])
        self.assertTrue(payload["capabilities"]["pdf"])
        self.assertFalse(payload["capabilities"]["dwg"]["supported"])
        self.assertIn("DWG", payload["capabilities"]["dwg"]["reason"])
        self.assertFalse((outdir / "drawing.dwg").exists())

        names = ("drawing.svg", "drawing.dxf", "drawing.pdf", "drawing.json")
        for name in names:
            path = outdir / name
            self.assertTrue(path.is_file(), name)
            self.assertGreater(path.stat().st_size, 0, name)
        self.assertEqual(
            payload["exports"],
            {
                "svg": {
                    "path": "drawing.svg",
                    "bytes": (outdir / "drawing.svg").stat().st_size,
                    "sha256": hashlib.sha256((outdir / "drawing.svg").read_bytes()).hexdigest(),
                    "media_type": "image/svg+xml",
                },
                "dxf": {
                    "path": "drawing.dxf",
                    "bytes": (outdir / "drawing.dxf").stat().st_size,
                    "sha256": hashlib.sha256((outdir / "drawing.dxf").read_bytes()).hexdigest(),
                    "media_type": "image/vnd.dxf",
                },
                "pdf": {
                    "path": "drawing.pdf",
                    "bytes": (outdir / "drawing.pdf").stat().st_size,
                    "sha256": hashlib.sha256((outdir / "drawing.pdf").read_bytes()).hexdigest(),
                    "media_type": "application/pdf",
                },
            },
        )
        self.assertEqual(payload, json.loads((outdir / "drawing.json").read_text(encoding="utf-8")))

        svg = (outdir / "drawing.svg").read_text(encoding="utf-8")
        self.assertIn('viewBox="0 0 420 297"', svg)
        self.assertIn("AEROFORGE TEST PART", svg)
        self.assertIn("AF-2026-001", svg)
        self.assertIn("AL 6061", svg)
        self.assertIn("FRONT VIEW", svg)
        self.assertIn("TOP VIEW", svg)
        self.assertIn("RIGHT VIEW", svg)
        self.assertIn("ISOMETRIC VIEW", svg)
        self.assertIn("THIRD ANGLE", svg)
        self.assertIn("40.00", svg)

        pdf = (outdir / "drawing.pdf").read_bytes()
        self.assertTrue(pdf.startswith(b"%PDF-1.4"))
        self.assertTrue(pdf.rstrip().endswith(b"%%EOF"))
        self.assertIn(b"AEROFORGE TEST PART", pdf)
        self.assertIn(b"AF-2026-001", pdf)
        self.assertIn(b"FRONT VIEW", pdf)
        self.assertIn(b"TOP VIEW", pdf)
        self.assertIn(b"ISOMETRIC VIEW", pdf)
        self.assertIn(b"40.00", pdf)
        self.assertIn(b"/Author (AeroForge)", pdf)
        self.assertIn(b"/Creator (AeroForge drawing_adapter)", pdf)
        self.assertIn(b"/Title (AEROFORGE TEST PART - AF-2026-001)", pdf)
        self.assertIn(b"/Subject (Revision B - AL 6061)", pdf)
        self.assertIn(b"/Info 6 0 R", pdf)

        doc = ezdxf.readfile(outdir / "drawing.dxf")
        self.assertEqual(doc.dxfversion, "AC1032")
        self.assertEqual(int(doc.header["$INSUNITS"]), 4)
        self.assertEqual(int(doc.header["$MEASUREMENT"]), 1)
        layer_names = {layer.dxf.name for layer in doc.layers}
        self.assertTrue(
            {"OUTLINE", "HIDDEN", "DIM", "TITLE", "BORDER", "CENTER", "TABLE"}
            <= layer_names
        )
        self.assertIn("ISO 2768-m UNLESS OTHERWISE STATED", (outdir / "drawing.svg").read_text(encoding="utf-8"))
        msp = doc.modelspace()
        dimensions = list(msp.query("DIMENSION"))
        self.assertEqual(len(dimensions), 6)
        self.assertTrue(all(entity.dxf.layer == "DIM" for entity in dimensions))
        # The sheet view is scaled, so the AERO dimension style carries
        # DIMLFAC = 1/scale. Displayed values must match model millimetres.
        dimstyle = doc.dimstyles.get("AERO")
        dimlfac = float(dimstyle.dxf.get("dimlfac", 1.0))
        scaled_measurements = sorted(
            round(float(entity.get_measurement()) * dimlfac, 3)
            for entity in dimensions
        )
        self.assertEqual(scaled_measurements, [8.0, 8.0, 24.0, 24.0, 40.0, 40.0])
        dimension_blocks = [block for block in doc.blocks if block.name.startswith("*D")]
        self.assertGreaterEqual(len(dimension_blocks), 6)
        self.assertIn("Sheet", doc.layouts)
        layout = doc.layouts.get("Sheet")
        self.assertAlmostEqual(float(layout.dxf_layout.dxf.paper_width), 420.0, places=3)
        self.assertAlmostEqual(float(layout.dxf_layout.dxf.paper_height), 297.0, places=3)
        self.assertTrue(all(len(list(block)) > 0 for block in dimension_blocks))
        texts = [entity.dxf.text for entity in msp.query("TEXT")]
        for expected in (
            "AEROFORGE TEST PART",
            "AF-2026-001",
            "B",
            "AL 6061",
            "FRONT VIEW",
            "TOP VIEW",
            "RIGHT VIEW",
            "ISOMETRIC VIEW",
            "THIRD ANGLE",
            "1 OF 1",
        ):
            self.assertIn(expected, texts)
        outline = list(msp.query('LWPOLYLINE[layer=="OUTLINE"]'))
        border = list(msp.query('LWPOLYLINE[layer=="BORDER"]'))
        self.assertGreaterEqual(len(outline), 4)
        self.assertGreaterEqual(len(border), 3)

    def test_flange_drawing_emits_native_diameter_dimensions_and_callouts(self):
        step_path = _write_flange_step(self.tmp / "flange.step")
        outdir = self.tmp / "flange-drawing"
        payload = generate_drawings(
            step_path,
            outdir,
            title="FLANGE",
            drawing_number="AF-FLANGE-1",
            revision="A",
            material="AL 6061",
            project="AEROFORGE PROPULSION",
            approved_by="J DOE",
            notes="DEBURR ALL EDGES",
        )
        circular = [dim for dim in payload["dimensions"] if dim.get("kind") == "diameter"]
        labels = [dim["label"] for dim in circular]
        self.assertIn("DIA 120.00", labels)
        self.assertIn("DIA 40.00", labels)
        self.assertIn("6X DIA 8.00", labels)
        self.assertEqual(len(circular), 3)
        by_label = {dim["label"]: dim for dim in circular}
        self.assertAlmostEqual(by_label["DIA 120.00"]["measurement_mm"], 120.0, places=3)
        self.assertAlmostEqual(by_label["DIA 40.00"]["measurement_mm"], 40.0, places=3)
        self.assertAlmostEqual(by_label["6X DIA 8.00"]["measurement_mm"], 8.0, places=3)
        self.assertEqual(by_label["6X DIA 8.00"]["count"], 6)
        top_view = next(view for view in payload["views"] if view["name"] == "top")
        self.assertEqual(len(top_view["circular_features"]), 3)
        self.assertTrue(payload["capabilities"]["circular_dimensions"])

        svg = (outdir / "drawing.svg").read_text(encoding="utf-8")
        pdf = (outdir / "drawing.pdf").read_bytes()
        for label in labels:
            self.assertIn(label, svg)
            self.assertIn(label.encode("ascii"), pdf)
        for value in ("AEROFORGE PROPULSION", "J DOE", "DEBURR ALL EDGES"):
            self.assertIn(value, svg)
            self.assertIn(value.encode("ascii"), pdf)

        doc = ezdxf.readfile(outdir / "drawing.dxf")
        dimensions = list(doc.modelspace().query("DIMENSION"))
        self.assertEqual(len(dimensions), 9)
        circular_dims = [entity for entity in dimensions if int(entity.dimtype) == 3]
        self.assertEqual(len(circular_dims), 3)
        dimlfac = float(doc.dimstyles.get("AERO").dxf.dimlfac)
        measurements = sorted(
            round(float(entity.get_measurement()) * dimlfac, 3) for entity in circular_dims
        )
        self.assertEqual(measurements, [8.0, 40.0, 120.0])
        self.assertTrue(any(entity.dxf.text == "6X <>" for entity in circular_dims))
        texts = [entity.dxf.text for entity in doc.modelspace().query("TEXT")]
        for value in ("AEROFORGE PROPULSION", "J DOE", "DEBURR ALL EDGES"):
            self.assertIn(value, texts)

    def test_bracket_and_general_hole_drawings_call_out_duplicate_holes_once(self):
        bracket = _write_cadquery_step(
            self.tmp / "bracket.step",
            cq.Workplane("XY")
            .box(120.0, 80.0, 6.0)
            .translate((0.0, 0.0, 3.0))
            .edges("|Z")
            .fillet(4.0)
            .faces(">Z")
            .workplane()
            .pushPoints([(-48.0, -28.0), (-48.0, 28.0), (48.0, -28.0), (48.0, 28.0)])
            .hole(8.0),
        )
        bracket_dir = self.tmp / "bracket-drawing"
        bracket_payload = generate_drawings(
            bracket, bracket_dir, title="BRACKET", drawing_number="AF-BRK-1"
        )
        bracket_calls = [
            dim for dim in bracket_payload["dimensions"] if dim.get("kind") == "diameter"
        ]
        self.assertEqual([dim["label"] for dim in bracket_calls], ["4X DIA 8.00"])
        self.assertEqual(len(bracket_payload["dimensions"]), 7)
        bracket_holes = bracket_payload["holes"]
        self.assertEqual(bracket_holes["datum"], "LOWER-LEFT")
        self.assertEqual(len(bracket_holes["holes"]), 4)
        self.assertEqual({hole["diameter_mm"] for hole in bracket_holes["holes"]}, {8.0})
        self.assertEqual({hole["x_mm"] for hole in bracket_holes["holes"]}, {12.0, 108.0})
        self.assertEqual({hole["y_mm"] for hole in bracket_holes["holes"]}, {12.0, 68.0})
        self.assertEqual(bracket_holes["pcd"], [])
        bracket_svg = (bracket_dir / "drawing.svg").read_text(encoding="utf-8")
        self.assertIn("HOLE TABLE (MM) - DATUM LOWER-LEFT", bracket_svg)
        self.assertIn("H1", bracket_svg)
        self.assertIn("108.00", bracket_svg)
        bracket_doc = ezdxf.readfile(bracket_dir / "drawing.dxf")
        self.assertEqual(
            len([e for e in bracket_doc.modelspace().query("DIMENSION") if int(e.dimtype) == 3]),
            1,
        )

        general = _write_general_hole_plate_step(self.tmp / "general.step")
        general_dir = self.tmp / "general-drawing"
        general_payload = generate_drawings(
            general, general_dir, title="GENERAL PLATE", drawing_number="AF-GEN-1"
        )
        general_calls = [
            dim for dim in general_payload["dimensions"] if dim.get("kind") == "diameter"
        ]
        self.assertEqual([dim["label"] for dim in general_calls], ["DIA 12.00"])
        self.assertIn("DIA 12.00", (general_dir / "drawing.svg").read_text(encoding="utf-8"))
        self.assertIn(b"DIA 12.00", (general_dir / "drawing.pdf").read_bytes())

    def test_flange_150mm_exact_dimensions_hole_table_and_pcd(self):
        step_path = _write_flange_step(
            self.tmp / "flange-150.step",
            outer_diameter_mm=150.0,
            thickness_mm=12.0,
            bore_diameter_mm=50.0,
            bolt_circle_diameter_mm=110.0,
            bolt_hole_diameter_mm=11.0,
            bolt_hole_count=8,
        )
        outdir = self.tmp / "flange-150-drawing"
        payload = generate_drawings(
            step_path,
            outdir,
            title="FLANGE 150",
            drawing_number="AF-FLG-150",
            revision="A",
            material="AL 6061",
            sheet_size="A3",
        )
        measurements = {
            (dim["view"], dim["label"]): dim["measurement_mm"]
            for dim in payload["dimensions"]
            if dim["kind"] == "linear"
        }
        self.assertAlmostEqual(measurements[("front", "FRONT WIDTH")], 150.0, places=3)
        self.assertAlmostEqual(measurements[("front", "FRONT HEIGHT")], 12.0, places=3)
        self.assertAlmostEqual(measurements[("top", "TOP WIDTH")], 150.0, places=3)
        self.assertAlmostEqual(measurements[("top", "TOP HEIGHT")], 150.0, places=3)
        self.assertAlmostEqual(measurements[("right", "RIGHT WIDTH")], 150.0, places=3)
        self.assertAlmostEqual(measurements[("right", "RIGHT HEIGHT")], 12.0, places=3)

        svg = (outdir / "drawing.svg").read_text(encoding="utf-8")
        pdf = (outdir / "drawing.pdf").read_bytes()
        payload_json = (outdir / "drawing.json").read_text(encoding="utf-8")
        self.assertIn(">150.00<", svg)
        self.assertNotIn("149.70", svg)
        self.assertNotIn("149.70", payload_json)
        self.assertIn(b"150.00", pdf)
        self.assertNotIn(b"149.70", pdf)

        holes = payload["holes"]
        self.assertEqual(holes["datum"], "LOWER-LEFT")
        self.assertEqual(holes["origin_mm"], [-75.0, -75.0])
        self.assertEqual(len(holes["holes"]), 9)
        self.assertEqual(len([hole for hole in holes["holes"] if hole["diameter_mm"] == 50.0]), 1)
        self.assertEqual(len([hole for hole in holes["holes"] if hole["diameter_mm"] == 11.0]), 8)
        self.assertEqual({hole["tag"] for hole in holes["holes"]}, {f"H{i}" for i in range(1, 10)})
        self.assertIn({"tag": "H1", "x_mm": 75.0, "y_mm": 75.0, "diameter_mm": 50.0}, holes["holes"])
        self.assertIn({"tag": "H9", "x_mm": 130.0, "y_mm": 75.0, "diameter_mm": 11.0}, holes["holes"])
        for hole in holes["holes"]:
            self.assertGreaterEqual(hole["x_mm"], 0.0)
            self.assertLessEqual(hole["x_mm"], 150.0)
            self.assertGreaterEqual(hole["y_mm"], 0.0)
            self.assertLessEqual(hole["y_mm"], 150.0)
        self.assertEqual(len(holes["pcd"]), 1)
        pcd = holes["pcd"][0]
        self.assertEqual(pcd["label"], "PCD DIA 110.00")
        self.assertEqual(pcd["pcd_mm"], 110.0)
        self.assertEqual(pcd["count"], 8)
        self.assertEqual(pcd["hole_diameter_mm"], 11.0)
        self.assertEqual(pcd["center_datum_mm"], [75.0, 75.0])

        self.assertIn("HOLE TABLE (MM) - DATUM LOWER-LEFT", svg)
        self.assertIn("PCD DIA 110.00", svg)
        self.assertIn(b"PCD DIA 110.00", pdf)
        self.assertIn('stroke-dasharray="4 1.2 0.8 1.2"', svg)

        doc = ezdxf.readfile(outdir / "drawing.dxf")
        self.assertEqual(int(doc.header["$INSUNITS"]), 4)
        self.assertEqual(int(doc.header["$MEASUREMENT"]), 1)
        layer_names = {layer.dxf.name for layer in doc.layers}
        self.assertTrue({"CENTER", "TABLE", "OUTLINE", "DIM"} <= layer_names)
        msp = doc.modelspace()
        dimensions = list(msp.query("DIMENSION"))
        self.assertEqual(len(dimensions), 9)
        dimlfac = float(doc.dimstyles.get("AERO").dxf.dimlfac)
        measurements_dxf = sorted(
            round(float(entity.get_measurement()) * dimlfac, 3) for entity in dimensions
        )
        self.assertEqual(measurements_dxf, [11.0, 12.0, 12.0, 50.0, 150.0, 150.0, 150.0, 150.0, 150.0])
        texts = [entity.dxf.text for entity in msp.query("TEXT")]
        for expected in (
            "HOLE TABLE (MM) - DATUM LOWER-LEFT",
            "PCD DIA 110.00 (8X DIA 11.00)",
            "H1",
            "H9",
            "130.00",
            "ISO 2768-m UNLESS OTHERWISE STATED",
        ):
            self.assertIn(expected, texts)
        center_entities = list(msp.query('LWPOLYLINE[layer=="CENTER"]'))
        self.assertGreaterEqual(len(center_entities), 19)

    def test_drawing_date_defaults_per_run_and_override_is_validated(self):
        env_without_date = {
            key: value for key, value in os.environ.items() if key != "AEROFORGE_DRAWING_DATE"
        }
        with mock.patch.dict(os.environ, env_without_date, clear=True):
            default_payload = generate_drawings(
                self.step_path, self.tmp / "date-default", title="DATE TEST"
            )
        self.assertEqual(default_payload["title_block"]["date"], date.today().isoformat())

        explicit_dir = self.tmp / "date-explicit"
        explicit_payload = generate_drawings(
            self.step_path,
            explicit_dir,
            title="DATE TEST",
            drawing_date="2025-01-02",
        )
        self.assertEqual(explicit_payload["title_block"]["date"], "2025-01-02")
        self.assertIn("2025-01-02", (explicit_dir / "drawing.svg").read_text(encoding="utf-8"))

        with mock.patch.dict(
            os.environ,
            {**env_without_date, "AEROFORGE_DRAWING_DATE": "2024-12-31"},
            clear=True,
        ):
            env_payload = generate_drawings(
                self.step_path, self.tmp / "date-env", title="DATE TEST"
            )
        self.assertEqual(env_payload["title_block"]["date"], "2024-12-31")

        for index, bad in enumerate(("2026-2-3", "2026-02-30", "not-a-date", "2026-02-03\n")):
            with self.subTest(bad_date=bad):
                outdir = self.tmp / f"bad-date-{index}"
                with self.assertRaisesRegex(ValueError, "drawing_date"):
                    generate_drawings(
                        self.step_path, outdir, title="DATE TEST", drawing_date=bad
                    )
                self.assertFalse((outdir / "drawing.json").exists())
        with mock.patch.dict(
            os.environ,
            {**env_without_date, "AEROFORGE_DRAWING_DATE": "2026-02-30"},
            clear=True,
        ):
            with self.assertRaisesRegex(ValueError, "drawing_date"):
                generate_drawings(self.step_path, self.tmp / "bad-date-env", title="DATE TEST")

    def test_per_dimension_tolerances_render_with_general_tolerance_note(self):
        outdir = self.tmp / "tolerances"
        payload = generate_drawings(
            self.step_path,
            outdir,
            title="TOLERANCE TEST",
            drawing_number="AF-TOL-1",
            dimension_tolerances={"TOP WIDTH": "+/-0.05", "FRONT HEIGHT": "0/-0.02"},
        )
        dims = {(dim["view"], dim["label"]): dim for dim in payload["dimensions"]}
        self.assertEqual(dims[("top", "TOP WIDTH")]["tolerance"], "+/-0.05")
        self.assertEqual(dims[("front", "FRONT HEIGHT")]["tolerance"], "0/-0.02")
        self.assertEqual(payload["general_tolerance"], "ISO 2768-m UNLESS OTHERWISE STATED")
        svg = (outdir / "drawing.svg").read_text(encoding="utf-8")
        pdf = (outdir / "drawing.pdf").read_bytes()
        self.assertIn("40.00 +/-0.05", svg)
        self.assertIn("8.00 0/-0.02", svg)
        self.assertIn(b"40.00 +/-0.05", pdf)
        self.assertIn(b"8.00 0/-0.02", pdf)
        self.assertIn("ISO 2768-m UNLESS OTHERWISE STATED", svg)
        self.assertIn(b"ISO 2768-m UNLESS OTHERWISE STATED", pdf)
        doc = ezdxf.readfile(outdir / "drawing.dxf")
        msp = doc.modelspace()
        self.assertIn("ISO 2768-m UNLESS OTHERWISE STATED", [e.dxf.text for e in msp.query("TEXT")])
        dxf_texts = [str(e.dxf.get("text", "")) for e in msp.query("DIMENSION")]
        self.assertTrue(any("+/-0.05" in text for text in dxf_texts))
        self.assertTrue(any("0/-0.02" in text for text in dxf_texts))

        flange = _write_flange_step(self.tmp / "flange-tol.step")
        flange_dir = self.tmp / "flange-tolerance"
        flange_payload = generate_drawings(
            flange,
            flange_dir,
            title="FLANGE TOL",
            dimension_tolerances={"6X DIA 8.00": "+/-0.02"},
        )
        callout = next(
            dim for dim in flange_payload["dimensions"] if dim["label"] == "6X DIA 8.00"
        )
        self.assertEqual(callout["tolerance"], "+/-0.02")
        flange_svg = (flange_dir / "drawing.svg").read_text(encoding="utf-8")
        flange_pdf = (flange_dir / "drawing.pdf").read_bytes()
        self.assertIn("6X DIA 8.00 +/-0.02", flange_svg)
        self.assertIn(b"6X DIA 8.00 +/-0.02", flange_pdf)
        flange_doc = ezdxf.readfile(flange_dir / "drawing.dxf")
        circular_dims = [
            e for e in flange_doc.modelspace().query("DIMENSION") if int(e.dimtype) == 3
        ]
        self.assertTrue(any("6X <> +/-0.02" == str(e.dxf.get("text", "")) for e in circular_dims))

        for index, bad_tolerances in enumerate(
            (
                {"UNKNOWN DIMENSION": "+/-0.1"},
                {"TOP WIDTH": "bad\nvalue"},
                {"TOP WIDTH": ""},
                {"TOP WIDTH": 5},
            )
        ):
            with self.subTest(bad_tolerances=bad_tolerances):
                bad_dir = self.tmp / f"bad-tolerance-{index}"
                with self.assertRaises(ValueError):
                    generate_drawings(
                        self.step_path,
                        bad_dir,
                        title="BAD TOL",
                        dimension_tolerances=bad_tolerances,
                    )
                self.assertFalse((bad_dir / "drawing.json").exists())

    def test_missing_native_circular_dimension_fails_closed(self):
        step_path = _write_flange_step(self.tmp / "flange-fail.step")
        outdir = self.tmp / "flange-fail"
        original_render_dxf = drawing_adapter._render_dxf

        def render_without_diameter(sheet: dict, path: Path) -> None:
            original_render_dxf(sheet, path)
            doc = ezdxf.readfile(path)
            msp = doc.modelspace()
            for entity in list(msp.query("DIMENSION")):
                if int(entity.dimtype) == 3:
                    msp.delete_entity(entity)
                    break
            doc.saveas(str(path))

        with mock.patch.object(drawing_adapter, "_render_dxf", side_effect=render_without_diameter):
            with self.assertRaisesRegex(ValueError, "native (circular )?dimensions"):
                generate_drawings(step_path, outdir)
        for name in ("drawing.svg", "drawing.dxf", "drawing.pdf", "drawing.json"):
            self.assertFalse((outdir / name).exists(), name)

    def test_missing_svg_callout_text_fails_closed(self):
        step_path = _write_flange_step(self.tmp / "flange-callout-fail.step")
        outdir = self.tmp / "flange-callout-fail"
        original_render_svg = drawing_adapter._render_svg

        def render_without_callout_text(sheet: dict) -> str:
            svg = original_render_svg(sheet)
            for callout in sheet.get("callouts", []):
                svg = svg.replace(callout["label"], "")
            return svg

        with mock.patch.object(
            drawing_adapter, "_render_svg", side_effect=render_without_callout_text
        ):
            with self.assertRaisesRegex(ValueError, "SVG is missing circular callout"):
                generate_drawings(step_path, outdir)
        for name in ("drawing.svg", "drawing.dxf", "drawing.pdf", "drawing.json"):
            self.assertFalse((outdir / name).exists(), name)

    def test_a4_sheet_with_custom_title_block_and_native_dimensions(self):
        outdir = self.tmp / "a4-drawing"
        title = "A" * 80
        payload = generate_drawings(
            self.step_path,
            outdir,
            title=title,
            drawing_number="AF-2026-BRACKET-000001",
            revision="C",
            material="STAINLESS STEEL 316L",
            sheet_size="A4",
        )
        self.assertEqual(payload["sheet_size"], "A4")
        self.assertEqual(payload["sheet_width_mm"], 297.0)
        self.assertEqual(payload["sheet_height_mm"], 210.0)
        title_block = payload["title_block"]
        self.assertEqual(title_block["title"], title)
        self.assertEqual(title_block["drawing_number"], "AF-2026-BRACKET-000001")
        self.assertEqual(title_block["revision"], "C")
        self.assertEqual(title_block["material"], "STAINLESS STEEL 316L")
        self.assertEqual(title_block["sheet_size"], "A4")
        self.assertEqual(title_block["units"], "mm")
        self.assertEqual(title_block["sheet"], "1 OF 1")
        self.assertEqual(title_block["projection"], "THIRD ANGLE")
        self.assertEqual(payload, json.loads((outdir / "drawing.json").read_text(encoding="utf-8")))

        measurements = {
            (dim["view"], dim["label"]): dim["measurement_mm"]
            for dim in payload["dimensions"]
        }
        self.assertAlmostEqual(measurements[("front", "FRONT WIDTH")], 40.0, places=3)
        self.assertAlmostEqual(measurements[("front", "FRONT HEIGHT")], 8.0, places=3)
        self.assertAlmostEqual(measurements[("top", "TOP WIDTH")], 40.0, places=3)
        self.assertAlmostEqual(measurements[("top", "TOP HEIGHT")], 24.0, places=3)

        svg = (outdir / "drawing.svg").read_text(encoding="utf-8")
        self.assertIn('width="297mm" height="210mm" viewBox="0 0 297 210"', svg)
        self.assertIn('width="297" height="210" fill="#ffffff"', svg)
        self.assertIn(title, svg)
        self.assertIn("SHEET SIZE", svg)
        self.assertIn(">A4<", svg)

        pdf = (outdir / "drawing.pdf").read_bytes()
        self.assertTrue(pdf.startswith(b"%PDF-1.4"))
        self.assertTrue(pdf.rstrip().endswith(b"%%EOF"))
        self.assertIn(b"/MediaBox [0 0 841.890 595.276]", pdf)
        self.assertIn(title.encode("ascii"), pdf)
        self.assertIn(b"/Author (AeroForge)", pdf)
        self.assertIn(b"/Creator (AeroForge drawing_adapter)", pdf)
        self.assertIn(b"/Title (" + title.encode("ascii") + b" - AF-2026-BRACKET-000001)", pdf)
        self.assertIn(b"/Subject (Revision C - STAINLESS STEEL 316L)", pdf)

        doc = ezdxf.readfile(outdir / "drawing.dxf")
        self.assertEqual(doc.dxfversion, "AC1032")
        self.assertEqual(int(doc.header["$INSUNITS"]), 4)
        msp = doc.modelspace()
        dimensions = list(msp.query("DIMENSION"))
        self.assertEqual(len(dimensions), 6)
        dimstyle = doc.dimstyles.get("AERO")
        dimlfac = float(dimstyle.dxf.get("dimlfac", 1.0))
        self.assertEqual(
            sorted(round(float(entity.get_measurement()) * dimlfac, 3) for entity in dimensions),
            [8.0, 8.0, 24.0, 24.0, 40.0, 40.0],
        )
        texts = [entity.dxf.text for entity in msp.query("TEXT")]
        for expected in (title, "AF-2026-BRACKET-000001", "C", "STAINLESS STEEL 316L", "A4", "SHEET SIZE"):
            self.assertIn(expected, texts)
        from ezdxf import bbox as ezdxf_bbox

        bbox = ezdxf_bbox.extents(msp)
        self.assertGreaterEqual(bbox.extmin.x, 0.0)
        self.assertGreaterEqual(bbox.extmin.y, 0.0)
        self.assertLessEqual(bbox.extmax.x, 297.0)
        self.assertLessEqual(bbox.extmax.y, 210.0)
        border_points = [
            point
            for entity in msp.query('LWPOLYLINE[layer=="BORDER"]')
            for point in entity.get_points("xy")
        ]
        self.assertIn((287.0, 200.0), border_points)
        self.assertIn((142.0, 10.0), border_points)

    def test_a0_a1_a2_sheets_paper_space_and_sheet_fit(self):
        expected_sizes = {
            "A0": (1189.0, 841.0),
            "A1": (841.0, 594.0),
            "A2": (594.0, 420.0),
        }
        for sheet_size, (width, height) in expected_sizes.items():
            with self.subTest(sheet_size=sheet_size):
                outdir = self.tmp / f"sheet-{sheet_size}"
                payload = generate_drawings(
                    self.step_path,
                    outdir,
                    title="AEROFORGE TEST PART",
                    drawing_number="AF-2026-001",
                    revision="B",
                    material="AL 6061",
                    sheet_size=sheet_size,
                )
                self.assertEqual(payload["sheet_size"], sheet_size)
                self.assertEqual(payload["sheet_width_mm"], width)
                self.assertEqual(payload["sheet_height_mm"], height)
                self.assertEqual(payload["title_block"]["sheet_size"], sheet_size)
                self.assertEqual(payload["paper_space_layout"], "Sheet")
                self.assertEqual(
                    [dim["label"] for dim in payload["dimensions"]],
                    [
                        "FRONT WIDTH",
                        "FRONT HEIGHT",
                        "TOP WIDTH",
                        "TOP HEIGHT",
                        "RIGHT WIDTH",
                        "RIGHT HEIGHT",
                    ],
                )
                svg = (outdir / "drawing.svg").read_text(encoding="utf-8")
                self.assertIn(
                    f'viewBox="0 0 {width:g} {height:g}"',
                    svg,
                )
                pdf = (outdir / "drawing.pdf").read_bytes()
                width_pt = width * 72.0 / 25.4
                height_pt = height * 72.0 / 25.4
                self.assertIn(
                    f"/MediaBox [0 0 {width_pt:.3f} {height_pt:.3f}]".encode("ascii"),
                    pdf,
                )
                self.assertIn(b"/Author (AeroForge)", pdf)
                self.assertIn(b"/Creator (AeroForge drawing_adapter)", pdf)
                self.assertIn(b"/Title (AEROFORGE TEST PART - AF-2026-001)", pdf)
                self.assertIn(b"/Subject (Revision B - AL 6061)", pdf)

                doc = ezdxf.readfile(outdir / "drawing.dxf")
                self.assertIn("Sheet", doc.layouts)
                layout = doc.layouts.get("Sheet")
                attrs = layout.dxf_layout.dxf
                self.assertAlmostEqual(float(attrs.paper_width), width, places=3)
                self.assertAlmostEqual(float(attrs.paper_height), height, places=3)
                self.assertEqual(int(attrs.plot_paper_units), 1)
                for attr in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
                    self.assertAlmostEqual(float(attrs.get(attr)), 0.0, places=6)
                matching_viewports = [
                    viewport
                    for viewport in layout.viewports()
                    if int(viewport.dxf.get("status", 0)) > 0
                    and abs(float(viewport.dxf.width) - width) <= 1e-6
                    and abs(float(viewport.dxf.height) - height) <= 1e-6
                    and abs(float(viewport.dxf.center.x) - width / 2.0) <= 1e-6
                    and abs(float(viewport.dxf.center.y) - height / 2.0) <= 1e-6
                    and abs(float(viewport.dxf.view_center_point.x) - width / 2.0) <= 1e-6
                    and abs(float(viewport.dxf.view_center_point.y) - height / 2.0) <= 1e-6
                    and abs(float(viewport.dxf.view_height) - height) <= 1e-6
                ]
                self.assertTrue(matching_viewports)
                msp = doc.modelspace()
                dimensions = list(msp.query("DIMENSION"))
                self.assertEqual(len(dimensions), 6)
                self.assertTrue(all(entity.dxf.layer == "DIM" for entity in dimensions))
                from ezdxf import bbox as ezdxf_bbox

                extents = ezdxf_bbox.extents(msp)
                self.assertGreaterEqual(extents.extmin.x, 0.0)
                self.assertGreaterEqual(extents.extmin.y, 0.0)
                self.assertLessEqual(extents.extmax.x, width)
                self.assertLessEqual(extents.extmax.y, height)

                spec = drawing_adapter._SHEET_SPECS[sheet_size]
                border = float(spec["border"])
                title_rect = (
                    float(spec["title_x0"]),
                    float(spec["title_y0"]),
                    float(spec["title_x1"]),
                    float(spec["title_y1"]),
                )
                for view in payload["views"]:
                    x0, x1 = view["bounds_mm"]["x"]
                    y0, y1 = view["bounds_mm"]["y"]
                    self.assertGreaterEqual(x0, border)
                    self.assertGreaterEqual(y0, border)
                    self.assertLessEqual(x1, width - border)
                    self.assertLessEqual(y1, height - border)
                    overlaps_title = not (
                        x1 <= title_rect[0]
                        or x0 >= title_rect[2]
                        or y1 <= title_rect[1]
                        or y0 >= title_rect[3]
                    )
                    self.assertFalse(overlaps_title, view["name"])

    def test_outputs_are_deterministic(self):
        first = self.tmp / "first"
        second = self.tmp / "second"
        self._generate(first)
        self._generate(second)
        for name in ("drawing.svg", "drawing.dxf", "drawing.pdf", "drawing.json"):
            self.assertEqual((first / name).read_bytes(), (second / name).read_bytes(), name)
        for directory in (first, second):
            pdf = (directory / "drawing.pdf").read_bytes()
            self.assertIn(b"/Author (AeroForge)", pdf)
            self.assertIn(b"/Creator (AeroForge drawing_adapter)", pdf)
            self.assertIn(b"/Info 6 0 R", pdf)

    def test_metre_valued_step_scales_to_millimetres(self):
        metre_step = _write_box_step(self.tmp / "metre-part.step", metres=True)
        self.assertIn("SI_UNIT($,.METRE.)", metre_step.read_text(encoding="latin-1"))
        payload = generate_drawings(metre_step, self.tmp / "metre-drawing")
        views = {view["name"]: view for view in payload["views"]}
        front = views["front"]["model_bounds_mm"]
        self.assertAlmostEqual(front["x"][1] - front["x"][0], 40.0, places=3)
        self.assertAlmostEqual(front["y"][1] - front["y"][0], 8.0, places=3)
        measurements = {
            (dim["view"], dim["label"]): dim["measurement_mm"]
            for dim in payload["dimensions"]
        }
        self.assertAlmostEqual(measurements[("front", "FRONT WIDTH")], 40.0, places=3)

    def test_unit_scale_is_read_from_step_declaration_at_boundaries(self):
        tiny = _write_box_step(
            self.tmp / "tiny.step", length_mm=0.8, width_mm=0.6, height_mm=0.2
        )
        self.assertIn("SI_UNIT(.MILLI.,.METRE.)", tiny.read_text(encoding="latin-1"))
        tiny_payload = generate_drawings(tiny, self.tmp / "tiny-drawing", sheet_size="A4")
        tiny_views = {view["name"]: view for view in tiny_payload["views"]}
        tiny_front = tiny_views["front"]["model_bounds_mm"]
        self.assertAlmostEqual(tiny_front["x"][1] - tiny_front["x"][0], 0.8, places=3)
        self.assertAlmostEqual(tiny_front["y"][1] - tiny_front["y"][0], 0.2, places=3)

        large = _write_box_step(
            self.tmp / "large.step",
            metres=True,
            length_mm=1200.0,
            width_mm=600.0,
            height_mm=100.0,
        )
        self.assertIn("SI_UNIT($,.METRE.)", large.read_text(encoding="latin-1"))
        large_payload = generate_drawings(large, self.tmp / "large-drawing", sheet_size="A3")
        large_views = {view["name"]: view for view in large_payload["views"]}
        large_front = large_views["front"]["model_bounds_mm"]
        self.assertAlmostEqual(large_front["x"][1] - large_front["x"][0], 1200.0, places=3)
        self.assertAlmostEqual(large_front["y"][1] - large_front["y"][0], 100.0, places=3)
        measurements = {
            (dim["view"], dim["label"]): dim["measurement_mm"]
            for dim in large_payload["dimensions"]
        }
        self.assertAlmostEqual(measurements[("front", "FRONT WIDTH")], 1200.0, places=3)

    def test_step_length_unit_parser_fails_closed_on_bad_or_ambiguous_units(self):
        def step_with(declarations: str) -> bytes:
            return (
                "ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n"
                f"{declarations}\n"
                "ENDSEC;\nEND-ISO-10303-21;\n"
            ).encode("ascii")

        valid_context = (
            "#6 = ( NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.) );\n"
            "#7 = ( NAMED_UNIT(*) SI_UNIT($,.STERADIAN.) SOLID_ANGLE_UNIT() );\n"
            "#9 = ( GEOMETRIC_REPRESENTATION_CONTEXT(3) "
            "GLOBAL_UNIT_ASSIGNED_CONTEXT((#5,#6,#7)) REPRESENTATION_CONTEXT('','') );\n"
        )
        cases = (
            ("SI_UNIT($,.METRE.)", 1000.0),
            ("SI_UNIT(.MILLI.,.METRE.)", 1.0),
            ("SI_UNIT(.CENTI.,.METRE.)", 10.0),
            ("CONVERSION_BASED_UNIT('INCH',#10)", 25.4),
        )
        for declaration, expected in cases:
            with self.subTest(declaration=declaration):
                raw = step_with(
                    "#5 = ( LENGTH_UNIT() NAMED_UNIT(*) "
                    f"{declaration} );\n{valid_context}"
                )
                self.assertEqual(
                    drawing_adapter._parse_step_length_unit_factor(raw), expected
                )

        bad_declarations = {
            "missing length unit": "#5 = ( NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.) );\n"
            "#9 = ( GLOBAL_UNIT_ASSIGNED_CONTEXT((#5)) REPRESENTATION_CONTEXT('','') );\n",
            "unsupported prefix": "#5 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.GIGA.,.METRE.) );\n"
            + valid_context,
            "malformed metre token": "#5 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT($,.RADIAN.) );\n"
            + valid_context,
            "ambiguous contexts": "#5 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );\n"
            "#8 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT($,.METRE.) );\n"
            "#9 = ( GLOBAL_UNIT_ASSIGNED_CONTEXT((#5)) REPRESENTATION_CONTEXT('','') );\n"
            "#11 = ( GLOBAL_UNIT_ASSIGNED_CONTEXT((#8)) REPRESENTATION_CONTEXT('','') );\n",
        }
        for label, declarations in bad_declarations.items():
            with self.subTest(label=label):
                with self.assertRaises(drawing_adapter.DrawingError):
                    drawing_adapter._parse_step_length_unit_factor(
                        step_with(declarations)
                    )

        bad_step = _write_box_step(self.tmp / "bad-unit.step")
        bad_step.write_text(
            bad_step.read_text(encoding="latin-1").replace(
                "SI_UNIT(.MILLI.,.METRE.)", "SI_UNIT(.GIGA.,.METRE.)", 1
            ),
            encoding="latin-1",
        )
        outdir = self.tmp / "bad-unit-drawing"
        with self.assertRaisesRegex(drawing_adapter.DrawingError, "unsupported STEP length unit"):
            generate_drawings(bad_step, outdir)
        self.assertFalse((outdir / "drawing.json").exists())

    def test_invalid_inputs_and_title_fields_fail_closed(self):
        outdir = self.tmp / "bad"
        with self.assertRaisesRegex(ValueError, "does not exist"):
            generate_drawings(self.tmp / "missing.step", outdir)
        empty = self.tmp / "empty.step"
        empty.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "empty"):
            generate_drawings(empty, outdir)
        not_step = self.tmp / "not.step"
        not_step.write_text("hello world", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "ISO-10303-21"):
            generate_drawings(not_step, outdir)
        corrupt = self.tmp / "corrupt.step"
        corrupt.write_bytes(b"ISO-10303-21;\nNOT A REAL STEP BODY\nEND-ISO-10303-21;\n")
        with self.assertRaises(ValueError):
            generate_drawings(corrupt, outdir)

        invalid_fields = (
            {"title": ""},
            {"title": "x" * 81},
            {"title": "BAD\nTITLE"},
            {"title": " PADDED "},
            {"title": 5},
            {"drawing_number": "../escape"},
            {"drawing_number": "AF..001"},
            {"drawing_number": ""},
            {"drawing_number": "A" * 33},
            {"revision": "A B"},
            {"revision": "TOOLONGREV"},
            {"revision": "A" * 9},
            {"material": "AL\n6061"},
            {"material": "M" * 41},
            {"project": ""},
            {"project": "P" * 41},
            {"project": "BAD\tPROJECT"},
            {"approved_by": ""},
            {"approved_by": "A" * 41},
            {"approved_by": " PADDED "},
            {"notes": ""},
            {"notes": "N" * 81},
            {"notes": "TWO\nLINES"},
            {"sheet_size": "A5"},
            {"sheet_size": " A4"},
            {"sheet_size": 3},
        )
        for change in invalid_fields:
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    generate_drawings(self.step_path, outdir, **change)
        self.assertFalse((outdir / "drawing.json").exists())

    def test_invalid_rendered_output_fails_closed_and_removes_outputs(self):
        outdir = self.tmp / "invalid-render"
        with mock.patch(
            "aeroforge_integration.drawing_adapter._render_pdf",
            return_value=b"not a pdf",
        ):
            with self.assertRaisesRegex(ValueError, "PDF has an invalid header"):
                generate_drawings(self.step_path, outdir)
        for name in ("drawing.svg", "drawing.dxf", "drawing.pdf", "drawing.json"):
            self.assertFalse((outdir / name).exists(), name)

    def test_missing_paper_space_layout_fails_closed_and_removes_outputs(self):
        outdir = self.tmp / "missing-layout"
        original_render_dxf = drawing_adapter._render_dxf

        def render_without_layout(sheet: dict, path: Path) -> None:
            original_render_dxf(sheet, path)
            doc = ezdxf.readfile(path)
            doc.layouts.delete("Sheet")
            doc.saveas(str(path))

        with mock.patch.object(drawing_adapter, "_render_dxf", side_effect=render_without_layout):
            with self.assertRaisesRegex(ValueError, "missing paper-space layout"):
                generate_drawings(self.step_path, outdir)
        for name in ("drawing.svg", "drawing.dxf", "drawing.pdf", "drawing.json"):
            self.assertFalse((outdir / name).exists(), name)

    def test_invalid_request_removes_stale_drawing_outputs(self):
        outdir = self.tmp / "stale-invalid"
        self._generate(outdir)
        for name in ("drawing.svg", "drawing.dxf", "drawing.pdf", "drawing.json"):
            self.assertTrue((outdir / name).is_file(), name)
        for change in (
            {"sheet_size": "A9"},
            {"title": ""},
            {"drawing_number": "../bad"},
        ):
            with self.subTest(change=change):
                self._generate(outdir)  # recreate valid files before each rejection
                with self.assertRaises(ValueError):
                    generate_drawings(self.step_path, outdir, **change)
                for name in ("drawing.svg", "drawing.dxf", "drawing.pdf", "drawing.json"):
                    self.assertFalse((outdir / name).exists(), name)

    def test_export_dwg_fails_closed_without_converter(self):
        outdir = self.tmp / "dwg"
        self._generate(outdir)
        env = {key: value for key, value in os.environ.items() if key != "AEROFORGE_DWG_CONVERTER"}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "DWG export requires an external converter"):
                export_dwg(outdir / "drawing.dxf", outdir)
        self.assertFalse((outdir / "drawing.dwg").exists())
        with self.assertRaisesRegex(ValueError, "missing or empty"):
            export_dwg(outdir / "missing.dxf", outdir)
        with self.assertRaisesRegex(ValueError, "reported failure"):
            export_dwg(outdir / "drawing.dxf", outdir, converter=lambda _src, _dst: False)
        self.assertFalse((outdir / "drawing.dwg").exists())

    def test_oda_backend_generates_and_wires_dwg_from_drawing(self):
        bindir = self.tmp / "oda-bin"
        self._write_fake_converter(bindir, "ODAFileConverter")
        log = self.tmp / "oda-args.json"
        outdir = self.tmp / "oda-drawing"
        env = self._fake_env(
            bindir,
            log,
            AEROFORGE_DWG_CONVERTER="oda",
            FAKE_DWG_SOURCE_DXF=str(outdir / "drawing.dxf"),
        )
        with mock.patch.dict(os.environ, env, clear=True):
            payload = self._generate(outdir)

        self.assertTrue(payload["capabilities"]["dwg"]["supported"])
        self.assertEqual(payload["capabilities"]["dwg"]["converter"], "oda")
        self.assertEqual(payload["capabilities"]["dwg"]["dwg_version"], "R2018")
        self.assertTrue(payload["capabilities"]["dwg"]["roundtrip"]["verified"])
        self.assertEqual(payload["capabilities"]["dwg"]["roundtrip"]["dimensions"], 6)
        self.assertEqual(
            payload["capabilities"]["dwg"]["roundtrip"]["method"], "oda_dwg_to_dxf"
        )
        dwg = outdir / "drawing.dwg"
        self.assertTrue(dwg.is_file())
        data = dwg.read_bytes()
        self.assertEqual(data[:6], b"AC1032")
        record = payload["exports"]["dwg"]
        self.assertEqual(record["path"], "drawing.dwg")
        self.assertEqual(record["bytes"], len(data))
        self.assertEqual(record["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(record["converter"], "oda")
        self.assertEqual(record["dwg_version"], "R2018")
        self.assertEqual(record["media_type"], "application/acad")
        self.assertTrue(record["roundtrip"]["verified"])
        recorded = json.loads((outdir / "drawing.json").read_text(encoding="utf-8"))
        self.assertEqual(recorded["exports"]["dwg"], record)
        args = json.loads(log.read_text(encoding="utf-8"))["args"]
        self.assertEqual(len(args), 7)
        self.assertEqual(args[2:], ["ACAD2018", "DWG", "0", "1", "*.dxf"])
        self.assertNotEqual(args[0], args[1])

    def test_oda_nonzero_exit_with_valid_output_is_accepted(self):
        bindir = self.tmp / "oda-crash-bin"
        self._write_fake_converter(bindir, "ODAFileConverter")
        log = self.tmp / "oda-crash-args.json"
        outdir = self.tmp / "oda-crash-drawing"
        env = self._fake_env(
            bindir,
            log,
            AEROFORGE_DWG_CONVERTER="oda",
            FAKE_DWG_EXIT="139",
            FAKE_DWG_SOURCE_DXF=str(outdir / "drawing.dxf"),
        )
        with mock.patch.dict(os.environ, env, clear=True):
            payload = self._generate(outdir)
            record = export_dwg(outdir / "drawing.dxf", outdir, converter="oda")
        self.assertTrue(payload["capabilities"]["dwg"]["supported"])
        self.assertTrue(payload["capabilities"]["dwg"]["roundtrip"]["verified"])
        self.assertEqual(record["converter"], "oda")
        self.assertTrue(record["roundtrip"]["verified"])
        self.assertEqual((outdir / "drawing.dwg").read_bytes()[:6], b"AC1032")

    def test_libredwg_backend_uses_r2000_command_and_validates_output(self):
        bindir = self.tmp / "libredwg-bin"
        self._write_fake_converter(bindir, "dxf2dwg")
        log = self.tmp / "libredwg-args.json"
        outdir = self.tmp / "libredwg-drawing"
        self._generate(outdir)
        env = self._fake_env(
            bindir,
            log,
            AEROFORGE_DWG_CONVERTER="libredwg",
            FAKE_DWG_HEADER="AC1015",
        )
        with mock.patch.dict(os.environ, env, clear=True):
            record = export_dwg(outdir / "drawing.dxf", outdir, converter="libredwg")
        self.assertEqual(record["converter"], "libredwg")
        self.assertEqual(record["dwg_version"], "R2000")
        self.assertEqual((outdir / "drawing.dwg").read_bytes()[:6], b"AC1015")
        args = json.loads(log.read_text(encoding="utf-8"))["args"]
        self.assertEqual(args[:3], ["--as", "r2000", "-o"])
        self.assertEqual(Path(args[3]).name, "drawing.dwg")
        self.assertEqual(Path(args[-1]).name, "drawing.dxf")

    def test_opencadstudio_backend_roundtrip_and_mismatch_fail_closed(self):
        bindir = self.tmp / "ocs-bin"
        self._write_fake_converter(bindir, "OpenCADStudio", body=_FAKE_OPENCADSTUDIO)
        log = self.tmp / "ocs-args.json"
        outdir = self.tmp / "ocs-drawing"
        env = self._fake_env(
            bindir,
            log,
            AEROFORGE_DWG_CONVERTER="opencadstudio",
            FAKE_OCS_LOG=str(log),
            FAKE_OCS_SOURCE_DXF=str(outdir / "drawing.dxf"),
            PATH=str(bindir),
        )
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(drawing_adapter._resolve_dwg_converter("auto").kind, "opencadstudio")
            payload = self._generate(outdir)

        self.assertEqual(payload["capabilities"]["dwg"]["converter"], "opencadstudio")
        self.assertEqual(payload["capabilities"]["dwg"]["dwg_version"], "R2018")
        self.assertTrue(payload["capabilities"]["dwg"]["roundtrip"]["verified"])
        self.assertEqual(payload["capabilities"]["dwg"]["roundtrip"]["dimensions"], 6)
        self.assertEqual(payload["capabilities"]["dwg"]["roundtrip"]["method"], "opencadstudio_dwg_to_dxf")
        record = payload["exports"]["dwg"]
        self.assertEqual(record["converter"], "opencadstudio")
        self.assertEqual(record["dwg_version"], "R2018")
        self.assertTrue(record["roundtrip"]["verified"])
        self.assertEqual((outdir / "drawing.dwg").read_bytes()[:6], b"AC1032")
        args = json.loads(log.read_text(encoding="utf-8"))["args"]
        self.assertEqual(args[0], "--export")
        self.assertEqual(args[3:], ["--target-version", "2018"])

        stale = outdir / "drawing.dwg"
        mismatch_env = self._fake_env(
            bindir,
            log,
            AEROFORGE_DWG_CONVERTER="opencadstudio",
            FAKE_OCS_LOG=str(log),
            FAKE_OCS_SOURCE_DXF=str(outdir / "drawing.dxf"),
            FAKE_OCS_MUTATE="1",
            PATH=str(bindir),
        )
        with mock.patch.dict(os.environ, mismatch_env, clear=True):
            with self.assertRaisesRegex(ValueError, "round-trip changed drawing content: texts"):
                export_dwg(outdir / "drawing.dxf", outdir, converter="opencadstudio")
        self.assertFalse(stale.exists())

        fresh = self.tmp / "ocs-mismatch-generate"
        mismatch_generate = self._fake_env(
            bindir,
            log,
            AEROFORGE_DWG_CONVERTER="opencadstudio",
            FAKE_OCS_LOG=str(log),
            FAKE_OCS_SOURCE_DXF=str(fresh / "drawing.dxf"),
            FAKE_OCS_MUTATE="1",
            PATH=str(bindir),
        )
        with mock.patch.dict(os.environ, mismatch_generate, clear=True):
            with self.assertRaisesRegex(ValueError, "round-trip changed drawing content"):
                self._generate(fresh)
        for name in (
            "drawing.svg",
            "drawing.dxf",
            "drawing.pdf",
            "drawing.dwg",
            "drawing.json",
        ):
            self.assertFalse((fresh / name).exists(), name)

    def test_oda_roundtrip_mismatch_and_missing_readback_fail_closed(self):
        bindir = self.tmp / "oda-roundtrip-bin"
        self._write_fake_converter(bindir, "ODAFileConverter")
        log = self.tmp / "oda-roundtrip-args.json"
        outdir = self.tmp / "oda-roundtrip-drawing"
        dxf = outdir / "drawing.dxf"
        env = self._fake_env(
            bindir,
            log,
            AEROFORGE_DWG_CONVERTER="oda",
            FAKE_DWG_SOURCE_DXF=str(dxf),
        )
        with mock.patch.dict(os.environ, env, clear=True):
            self._generate(outdir)
        stale = outdir / "drawing.dwg"
        self.assertTrue(stale.is_file())

        mismatch_env = self._fake_env(
            bindir,
            log,
            AEROFORGE_DWG_CONVERTER="oda",
            FAKE_DWG_SOURCE_DXF=str(dxf),
            FAKE_DWG_MUTATE="1",
        )
        with mock.patch.dict(os.environ, mismatch_env, clear=True):
            with self.assertRaisesRegex(
                ValueError, "ODA File Converter DWG round-trip changed drawing content: texts"
            ):
                export_dwg(dxf, outdir, converter="oda")
        self.assertFalse(stale.exists())

        missing_env = self._fake_env(
            bindir,
            log,
            AEROFORGE_DWG_CONVERTER="oda",
            FAKE_DWG_SOURCE_DXF=str(dxf),
            FAKE_DWG_ROUNDTRIP="0",
        )
        with mock.patch.dict(os.environ, missing_env, clear=True):
            with self.assertRaisesRegex(ValueError, "produced no DXF readback output"):
                export_dwg(dxf, outdir, converter="oda")
        self.assertFalse(stale.exists())

    def test_opencadstudio_backend_missing_fails_closed(self):
        outdir = self.tmp / "missing-ocs"
        self._generate(outdir)
        empty_bin = self.tmp / "empty-ocs-bin"
        empty_bin.mkdir()
        env = {
            "PATH": str(empty_bin),
            "AEROFORGE_DWG_CONVERTER": "opencadstudio",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertIsNone(drawing_adapter._resolve_dwg_converter("auto"))
            with self.assertRaisesRegex(ValueError, "OpenCADStudio was not found"):
                export_dwg(outdir / "drawing.dxf", outdir, converter="opencadstudio")

    def test_generic_command_contract_still_works(self):
        bindir = self.tmp / "custom-bin"
        script = self._write_fake_converter(bindir, "custom-dwg")
        log = self.tmp / "custom-args.json"
        outdir = self.tmp / "custom-drawing"
        self._generate(outdir)
        env = self._fake_env(bindir, log, AEROFORGE_DWG_CONVERTER="")
        with mock.patch.dict(os.environ, env, clear=True):
            record = export_dwg(outdir / "drawing.dxf", outdir, converter=str(script))
        self.assertEqual(record["converter"], "custom")
        self.assertEqual(record["dwg_version"], "DWG")
        self.assertEqual((outdir / "drawing.dwg").read_bytes()[:6], b"AC1032")
        args = json.loads(log.read_text(encoding="utf-8"))["args"]
        self.assertEqual(
            args,
            [str(outdir / "drawing.dxf"), str(outdir / "drawing.dwg")],
        )

    def test_dwg_converter_failures_fail_closed_and_remove_stale_output(self):
        bindir = self.tmp / "fail-bin"
        self._write_fake_converter(bindir, "ODAFileConverter")
        log = self.tmp / "fail-args.json"
        outdir = self.tmp / "fail-drawing"
        self._generate(outdir)
        dxf = outdir / "drawing.dxf"
        stale = outdir / "drawing.dwg"

        scenarios = (
            ({"FAKE_DWG_WRITE": "0"}, "produced no DWG output"),
            ({"FAKE_DWG_HEADER": "NOTDWG"}, "invalid DWG header"),
            ({"FAKE_DWG_HEADER": "AC1015"}, "expected AC1032"),
        )
        for extra, message in scenarios:
            with self.subTest(extra=extra):
                stale.write_bytes(b"stale")
                env = self._fake_env(bindir, log, AEROFORGE_DWG_CONVERTER="oda", **extra)
                with mock.patch.dict(os.environ, env, clear=True):
                    with self.assertRaisesRegex(ValueError, message):
                        export_dwg(dxf, outdir, converter="oda")
                self.assertFalse(stale.exists())

        fresh = self.tmp / "fail-generate"
        env = self._fake_env(
            bindir,
            log,
            AEROFORGE_DWG_CONVERTER="oda",
            FAKE_DWG_WRITE="0",
        )
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "produced no DWG output"):
                self._generate(fresh)
        for name in (
            "drawing.svg",
            "drawing.dxf",
            "drawing.pdf",
            "drawing.dwg",
            "drawing.json",
        ):
            self.assertFalse((fresh / name).exists(), name)

    def test_configured_backend_missing_fails_closed(self):
        outdir = self.tmp / "missing-backend"
        self._generate(outdir)
        empty_bin = self.tmp / "empty-bin"
        empty_bin.mkdir()
        env = {
            "PATH": str(empty_bin),
            "AEROFORGE_DWG_CONVERTER": "oda",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "ODA File Converter was not found"):
                export_dwg(outdir / "drawing.dxf", outdir, converter="oda")
            fresh = self.tmp / "missing-backend-generate"
            with self.assertRaisesRegex(ValueError, "ODA File Converter was not found"):
                self._generate(fresh)
        self.assertFalse((fresh / "drawing.dwg").exists())


if __name__ == "__main__":
    unittest.main()
